"""High-Availability, Multiplexed Upstream MCP Transport Pool & Circuit Breaker.

Pure-stdlib engine providing:
- Full-duplex concurrent RPC multiplexing over persistent stdio / Streamable HTTP / SSE / WS
- Single-flight handshake & capability probe coalescing
- Cached Mcp-Session-Id reuse + transparent 404/410/-32002/broken-pipe self-healing
- Per-server 3-state circuit breaker (CLOSED -> OPEN -> HALF_OPEN) + concurrency bulkhead
- Ring-buffer latency telemetry (avg/p50/p95/max/inflight/heals)
- Loop-prevention headers (X-AllHarness-Gateway-Id / X-AllHarness-Federation-Hop)
"""
from __future__ import annotations

import atexit
import base64
from collections import deque
import gzip
import hashlib
import http.client
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.parse

MCP_PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
GATEWAY_INSTANCE_ID = secrets.token_hex(8)
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_REDACT_PATTERNS = (
    (re.compile(r"Bearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE), "Bearer ***"),
    (re.compile(r"(ahmcp_|sk-|ghp_|github_pat_|AIza)[A-Za-z0-9_\-]{6,}"), r"\1***"),
    (re.compile(r"([A-Za-z0-9_]*(?:TOKEN|KEY|SECRET|PASSWORD|AUTH)[A-Za-z0-9_]*)=([^\s&\"']{4,})", re.IGNORECASE), r"\1=***"),
)


def redact_secrets(text: str) -> str:
    out = str(text or "")
    for pat, repl in _REDACT_PATTERNS:
        out = pat.sub(repl, out)
    return out


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _is_loopback(host: str | None) -> bool:
    h = str(host or "").strip().lower()
    return h in ("127.0.0.1", "localhost", "::1", "[::1]")


def _parse_sse_json_events(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    data_lines: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.rstrip("\r")
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif not line.strip():
            if data_lines:
                blob = "\n".join(data_lines).strip()
                data_lines = []
                if blob and blob != "[DONE]":
                    try:
                        obj = json.loads(blob)
                        if isinstance(obj, dict):
                            events.append(obj)
                    except Exception:
                        pass
    if data_lines:
        blob = "\n".join(data_lines).strip()
        if blob and blob != "[DONE]":
            try:
                obj = json.loads(blob)
                if isinstance(obj, dict):
                    events.append(obj)
            except Exception:
                pass
    return events


class UpstreamTransportError(RuntimeError):
    """Typed transport/protocol error distinguishing transient transport failures from app errors."""

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = True,
        trip_circuit: bool = True,
        session_expired: bool = False,
        status_code: int = 0,
    ) -> None:
        super().__init__(message)
        self.retryable = bool(retryable)
        self.trip_circuit = bool(trip_circuit)
        self.session_expired = bool(session_expired)
        self.status_code = int(status_code or 0)


class _SingleFlight:
    """Coalesce concurrent identical operations so N callers share 1 upstream execution."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[str, tuple[threading.Event, dict[str, Any]]] = {}

    def do(self, key: str, fn: Callable[[], Any]) -> Any:
        with self._lock:
            existing = self._inflight.get(key)
            if existing is None:
                ev = threading.Event()
                box: dict[str, Any] = {}
                self._inflight[key] = (ev, box)
                leader = True
            else:
                ev, box = existing
                leader = False
        if not leader:
            ev.wait()
            if "exc" in box:
                raise box["exc"]
            return box.get("val")
        try:
            val = fn()
            box["val"] = val
            return val
        except Exception as exc:
            box["exc"] = exc
            raise
        finally:
            with self._lock:
                self._inflight.pop(key, None)
                ev.set()


class UpstreamCircuitBreaker:
    """Per-server 3-state circuit breaker with exponential cooldown."""

    def __init__(self, *, failure_threshold: int = 4, base_cooldown_sec: float = 15.0, max_cooldown_sec: float = 120.0) -> None:
        self._lock = threading.Lock()
        self.failure_threshold = max(2, int(failure_threshold))
        self.base_cooldown_sec = max(2.0, float(base_cooldown_sec))
        self.max_cooldown_sec = max(self.base_cooldown_sec, float(max_cooldown_sec))
        self.state = "closed"  # closed | open | half_open
        self.consecutive_failures = 0
        self.trips = 0
        self.opened_at = 0.0
        self.cooldown_sec = 0.0
        self.last_error = ""
        self._half_open_probing = False

    def allow_request(self) -> tuple[bool, str]:
        now = time.monotonic()
        with self._lock:
            if self.state == "closed":
                return True, ""
            if self.state == "open":
                elapsed = now - self.opened_at
                if elapsed >= self.cooldown_sec:
                    self.state = "half_open"
                    self._half_open_probing = True
                    return True, "half_open_probe"
                rem = max(0.1, self.cooldown_sec - elapsed)
                return False, f"熔断器处于 OPEN 状态，{rem:.1f}s 后尝试半开恢复 ({self.last_error or 'upstream unavailable'})"
            # half_open
            if not self._half_open_probing:
                self._half_open_probing = True
                return True, "half_open_probe"
            return False, "熔断器处于 HALF-OPEN 探测中，请稍候"

    def record_success(self) -> None:
        with self._lock:
            self.state = "closed"
            self.consecutive_failures = 0
            self.trips = 0
            self.opened_at = 0.0
            self.cooldown_sec = 0.0
            self.last_error = ""
            self._half_open_probing = False

    def record_failure(self, err: Exception | str) -> None:
        if isinstance(err, UpstreamTransportError) and not err.trip_circuit:
            return
        msg = redact_secrets(str(err))[:240]
        now = time.monotonic()
        with self._lock:
            self.last_error = msg
            if self.state == "half_open":
                self.trips += 1
                self.state = "open"
                self.opened_at = now
                self.cooldown_sec = min(self.max_cooldown_sec, self.base_cooldown_sec * (2 ** min(5, self.trips - 1)))
                self._half_open_probing = False
                return
            self.consecutive_failures += 1
            if self.consecutive_failures >= self.failure_threshold:
                self.trips += 1
                self.state = "open"
                self.opened_at = now
                self.cooldown_sec = min(self.max_cooldown_sec, self.base_cooldown_sec * (2 ** min(5, self.trips - 1)))
                self._half_open_probing = False

    def reset(self) -> None:
        self.record_success()

    def snapshot(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            rem = 0.0
            if self.state == "open":
                rem = max(0.0, self.cooldown_sec - (now - self.opened_at))
            return {
                "state": self.state,
                "consecutiveFailures": self.consecutive_failures,
                "trips": self.trips,
                "cooldownRemainingSec": round(rem, 1),
                "lastError": self.last_error,
            }


class ServerMetrics:
    """Thread-safe ring-buffer latency & self-heal telemetry per upstream server."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.calls = 0
        self.errors = 0
        self.heals = 0
        self.inflight = 0
        self.durations: deque[float] = deque(maxlen=128)
        self.last_ok_at = 0.0
        self.last_err_at = 0.0
        self.last_err = ""

    def enter(self) -> None:
        with self._lock:
            self.inflight += 1

    def exit(self, elapsed_ms: float, *, ok: bool, err: str = "") -> None:
        with self._lock:
            self.inflight = max(0, self.inflight - 1)
            self.calls += 1
            self.durations.append(max(0.0, float(elapsed_ms)))
            now = time.time()
            if ok:
                self.last_ok_at = now
            else:
                self.errors += 1
                self.last_err_at = now
                if err:
                    self.last_err = redact_secrets(err)[:240]

    def record_heal(self) -> None:
        with self._lock:
            self.heals += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            durs = sorted(self.durations)
            n = len(durs)
            avg_ms = round(sum(durs) / n, 1) if n else 0.0
            p50_ms = round(durs[int(0.50 * (n - 1))], 1) if n else 0.0
            p95_ms = round(durs[int(0.95 * (n - 1))], 1) if n else 0.0
            max_ms = round(durs[-1], 1) if n else 0.0
            return {
                "calls": self.calls,
                "errors": self.errors,
                "heals": self.heals,
                "inflight": self.inflight,
                "avgMs": avg_ms,
                "p50Ms": p50_ms,
                "p95Ms": p95_ms,
                "maxMs": max_ms,
                "lastOkAt": self.last_ok_at,
                "lastErrAt": self.last_err_at,
                "lastErr": self.last_err,
            }


def _kill_process_tree(proc: subprocess.Popen) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=1.5)
        return
    except Exception:
        pass
    if os.name == "nt" and proc.pid:
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                creationflags=_CREATE_NO_WINDOW,
            )
            return
        except Exception:
            pass
    try:
        proc.kill()
        proc.wait(timeout=1.0)
    except Exception:
        pass


class PooledStdioTransport:
    """Full-duplex multiplexed persistent stdio MCP transport."""

    def __init__(
        self,
        server: dict[str, Any],
        *,
        on_notification: Callable[[str, str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.server = dict(server)
        self.server_id = str(server.get("id") or "")
        self.on_notification = on_notification
        self._lifecycle_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._pending: dict[int | str, tuple[threading.Event, dict[str, Any]]] = {}
        self._stderr_tail: deque[str] = deque(maxlen=60)
        self._req_id = 0
        self._initialized = False
        self.started_at = 0.0
        self.last_used = time.monotonic()
        self.protocol_version = MCP_PROTOCOL_VERSION
        self.server_info: dict[str, Any] = {}
        self.server_instructions: str = ""

    @property
    def pid(self) -> int:
        p = self._proc
        return int(p.pid) if p is not None and p.poll() is None and p.pid else 0

    @property
    def connected(self) -> bool:
        p = self._proc
        return p is not None and p.poll() is None and self._initialized

    @property
    def stderr_tail(self) -> list[str]:
        return list(self._stderr_tail)

    def close(self) -> None:
        with self._lifecycle_lock:
            proc = self._proc
            self._proc = None
            self._initialized = False
        with self._pending_lock:
            for ev, slot in list(self._pending.values()):
                slot.setdefault("error", "MCP stdio 连接已关闭")
                ev.set()
            self._pending.clear()
        if proc is not None:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
                except Exception:
                    pass
            _kill_process_tree(proc)

    def _next_id(self) -> int:
        with self._pending_lock:
            self._req_id += 1
            return self._req_id

    def _send_raw(self, obj: dict[str, Any]) -> None:
        line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        with self._write_lock:
            proc = self._proc
            if proc is None or proc.stdin is None or proc.poll() is not None:
                raise UpstreamTransportError("MCP stdio 进程未运行", retryable=True, session_expired=True)
            try:
                proc.stdin.write(line)
                proc.stdin.flush()
            except OSError as exc:
                raise UpstreamTransportError(f"MCP stdio 写入失败: {exc}", retryable=True, session_expired=True) from exc

    def _await_rpc(
        self,
        method: str,
        params: dict[str, Any] | None,
        *,
        timeout_sec: float,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        rid = self._next_id()
        ev = threading.Event()
        slot: dict[str, Any] = {}
        with self._pending_lock:
            self._pending[rid] = (ev, slot)
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            self._send_raw(payload)
        except Exception:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise

        deadline = time.monotonic() + max(1.0, float(timeout_sec))
        try:
            while not ev.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        self._send_raw({
                            "jsonrpc": "2.0",
                            "method": "notifications/cancelled",
                            "params": {"requestId": rid, "reason": "caller cancelled"},
                        })
                    except Exception:
                        pass
                    raise UpstreamTransportError("MCP stdio 调用已取消", retryable=False, trip_circuit=False)
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise UpstreamTransportError(f"MCP stdio 调用超时 ({method}, {int(timeout_sec)}s)", retryable=True)
                ev.wait(min(0.25, rem))
        finally:
            with self._pending_lock:
                self._pending.pop(rid, None)

        if slot.get("error"):
            tail = " | ".join(list(self._stderr_tail)[-4:])
            raise UpstreamTransportError(
                f"{slot['error']}" + (f" ({tail})" if tail else ""),
                retryable=True,
                session_expired=True,
            )
        msg = slot.get("message") or {}
        if msg.get("error"):
            err = msg["error"]
            emsg = err.get("message") if isinstance(err, dict) else str(err)
            ecode = int(err.get("code") or 0) if isinstance(err, dict) else 0
            # -32601/-32602 are protocol/method errors, not transport crashes
            raise UpstreamTransportError(
                f"MCP 错误 ({method}): {emsg}",
                retryable=False,
                trip_circuit=(ecode not in (-32601, -32602)),
            )
        res = msg.get("result")
        return res if isinstance(res, dict) else {"value": res}

    def ensure_started(self, timeout_sec: float = 25.0) -> None:
        if self.connected:
            return
        with self._lifecycle_lock:
            if self.connected:
                return
            self.close()
            command = str(self.server.get("command") or "").strip()
            if not command:
                raise UpstreamTransportError("stdio MCP 服务器缺少 command", retryable=False)
            args = [str(a) for a in (self.server.get("args") or [])]
            resolved = shutil.which(command) or command
            argv = [resolved, *args]
            if os.name == "nt" and resolved.lower().endswith((".cmd", ".bat")):
                argv = ["cmd.exe", "/c", resolved, *args]
            try:
                from . import cli_setup
                env = cli_setup.hydrated_env()
            except Exception:
                env = dict(os.environ)
            env["PYTHONIOENCODING"] = "utf-8"
            for k, v in (self.server.get("env") or {}).items():
                if k:
                    env[str(k)] = str(v if v is not None else "")
            raw_cwd = str(self.server.get("cwd") or "").strip()
            cwd = raw_cwd if (raw_cwd and Path(raw_cwd).is_dir()) else None

            try:
                proc = subprocess.Popen(
                    argv,
                    cwd=cwd,
                    env=env,
                    stdin=subprocess.PIPE,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except OSError as exc:
                raise UpstreamTransportError(f"启动 stdio MCP 失败: {exc}", retryable=False) from exc

            self._proc = proc
            self.started_at = time.time()
            self._stderr_tail.clear()

            def _dispatch_line(raw_str: str) -> None:
                try:
                    msg = json.loads(raw_str)
                except Exception:
                    return
                if not isinstance(msg, dict):
                    return
                rid = msg.get("id")
                if rid is not None:
                    with self._pending_lock:
                        entry = self._pending.get(rid)
                        if entry is None and isinstance(rid, str) and rid.isdigit():
                            entry = self._pending.get(int(rid))
                    if entry is not None:
                        ev, slot = entry
                        slot["message"] = msg
                        ev.set()
                    return
                # Server-initiated notification (e.g. notifications/tools/list_changed)
                method = msg.get("method")
                if isinstance(method, str) and self.on_notification is not None:
                    try:
                        self.on_notification(self.server_id, method, msg.get("params") if isinstance(msg.get("params"), dict) else {})
                    except Exception:
                        pass

            def _read_stdout() -> None:
                try:
                    assert proc.stdout is not None
                    while True:
                        raw_line = proc.stdout.readline()
                        if not raw_line:
                            break
                        if raw_line.lower().startswith(b"content-length:"):
                            try:
                                clen = int(raw_line.split(b":", 1)[1].strip())
                            except Exception:
                                continue
                            while True:
                                hdr_line = proc.stdout.readline()
                                if not hdr_line or hdr_line in (b"\r\n", b"\n"):
                                    break
                            if clen > 0:
                                body_bytes = proc.stdout.read(clen)
                                if not body_bytes:
                                    break
                                _dispatch_line(body_bytes.decode("utf-8", errors="replace"))
                            continue
                        line = raw_line.decode("utf-8", errors="replace").strip()
                        if line:
                            _dispatch_line(line)
                finally:
                    with self._pending_lock:
                        for ev, slot in list(self._pending.values()):
                            if "message" not in slot:
                                slot["error"] = "MCP stdio 进程意外退出"
                            ev.set()

            def _read_stderr() -> None:
                try:
                    assert proc.stderr is not None
                    for raw_line in proc.stderr:
                        line = raw_line.decode("utf-8", errors="replace").rstrip()
                        if line:
                            self._stderr_tail.append(redact_secrets(line[:300]))
                except Exception:
                    pass

            threading.Thread(target=_read_stdout, daemon=True, name=f"mcp-stdio-out-{self.server_id[:12]}").start()
            threading.Thread(target=_read_stderr, daemon=True, name=f"mcp-stdio-err-{self.server_id[:12]}").start()

            init = self._await_rpc(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "allharness-gateway-federation", "version": "1.0.0"},
                },
                timeout_sec=min(25.0, float(timeout_sec)),
            )
            self.protocol_version = str(init.get("protocolVersion") or MCP_PROTOCOL_VERSION)
            self.server_info = init.get("serverInfo") if isinstance(init.get("serverInfo"), dict) else {}
            self.server_instructions = str(init.get("instructions") or "").strip()[:4000]
            self._send_raw({"jsonrpc": "2.0", "method": "notifications/initialized"})
            self._initialized = True

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_sec: float = 45.0,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        self.last_used = time.monotonic()
        self.ensure_started(timeout_sec=timeout_sec)
        return self._await_rpc(method, params, timeout_sec=timeout_sec, cancel_event=cancel_event)


class PooledHttpTransport:
    """Thread-safe Keep-Alive HTTP/HTTPS pool + cached Mcp-Session-Id + transparent 404 self-heal."""

    def __init__(self, server: dict[str, Any]) -> None:
        self.server = dict(server)
        self.url = str(server.get("url") or "").strip()
        self.headers = dict(server.get("headers") or {})
        self.timeout_sec = max(5.0, min(300.0, float(server.get("timeoutSec") or 45)))
        self._parsed = urllib.parse.urlsplit(self.url)
        self._pool: queue.LifoQueue[tuple[http.client.HTTPConnection, float]] = queue.LifoQueue(maxsize=8)
        self._session_lock = threading.Lock()
        self._init_sf = _SingleFlight()
        self.session_id = ""
        self._initialized = False
        self.protocol_version = MCP_PROTOCOL_VERSION
        self.server_info: dict[str, Any] = {}
        self.server_instructions: str = ""
        self._req_id = 0
        self._id_lock = threading.Lock()
        self.last_used = time.monotonic()

    @property
    def connected(self) -> bool:
        return bool(self._initialized or self.session_id)

    def _next_id(self) -> int:
        with self._id_lock:
            self._req_id += 1
            return self._req_id

    def _new_conn(self, timeout_sec: float) -> http.client.HTTPConnection:
        scheme = (self._parsed.scheme or "http").lower()
        host = self._parsed.hostname or ""
        if not host:
            raise UpstreamTransportError("HTTP MCP 服务器缺少主机名", retryable=False)
        port = self._parsed.port or (443 if scheme == "https" else 80)
        if scheme == "https":
            conn = http.client.HTTPSConnection(host, port, timeout=timeout_sec, context=_ssl_context())
        else:
            conn = http.client.HTTPConnection(host, port, timeout=timeout_sec)
        return conn

    def _acquire_conn(self, timeout_sec: float) -> http.client.HTTPConnection:
        now = time.monotonic()
        while True:
            try:
                conn, ts = self._pool.get_nowait()
            except queue.Empty:
                return self._new_conn(timeout_sec)
            if (now - ts) > 90.0:
                try:
                    conn.close()
                except Exception:
                    pass
                continue
            conn.timeout = timeout_sec
            if conn.sock is not None:
                try:
                    conn.sock.settimeout(timeout_sec)
                except OSError:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    continue
            return conn

    def _release_conn(self, conn: http.client.HTTPConnection, *, healthy: bool) -> None:
        if not healthy:
            try:
                conn.close()
            except Exception:
                pass
            return
        try:
            if conn.sock is not None:
                conn.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except Exception:
            pass
        try:
            self._pool.put_nowait((conn, time.monotonic()))
        except queue.Full:
            try:
                conn.close()
            except Exception:
                pass

    def close(self) -> None:
        with self._session_lock:
            self.session_id = ""
            self._initialized = False
        while True:
            try:
                conn, _ = self._pool.get_nowait()
                conn.close()
            except queue.Empty:
                break
            except Exception:
                pass

    def _post_once(
        self,
        payload: dict[str, Any],
        *,
        timeout_sec: float,
        expect_response: bool = True,
        include_session: bool = True,
    ) -> dict[str, Any]:
        if not self.url:
            raise UpstreamTransportError("HTTP MCP 服务器缺少 URL", retryable=False)
        path = self._parsed.path or "/"
        if self._parsed.query:
            path = f"{path}?{self._parsed.query}"
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
            "User-Agent": "AllHarness-Gateway-Federation/1.0",
            "X-AllHarness-Gateway-Id": GATEWAY_INSTANCE_ID,
            "X-AllHarness-Federation-Hop": "1",
        }
        for k, v in self.headers.items():
            if k and v is not None:
                hdrs[str(k)] = str(v)
        if include_session:
            with self._session_lock:
                if self.session_id:
                    hdrs["Mcp-Session-Id"] = self.session_id
                if self.protocol_version:
                    hdrs["MCP-Protocol-Version"] = self.protocol_version

        body_bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        conn = self._acquire_conn(timeout_sec)
        healthy = False
        try:
            conn.request("POST", path, body=body_bytes, headers=hdrs)
            resp = conn.getresponse()
            raw_bytes = resp.read()
            status = int(resp.status)
            resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
            healthy = (resp_hdrs.get("connection", "").lower() != "close")
        except (http.client.HTTPException, OSError, TimeoutError) as exc:
            raise UpstreamTransportError(f"MCP HTTP 连接异常: {exc}", retryable=True, session_expired=True) from exc
        finally:
            self._release_conn(conn, healthy=healthy)

        if resp_hdrs.get("content-encoding", "").lower() == "gzip" and raw_bytes:
            try:
                raw_bytes = gzip.decompress(raw_bytes)
            except Exception:
                pass

        sid = resp_hdrs.get("mcp-session-id")
        if sid:
            with self._session_lock:
                self.session_id = str(sid).strip()

        if status in (404, 410):
            raise UpstreamTransportError(
                f"MCP HTTP {status}: 会话已过期或服务已重启",
                retryable=include_session,
                session_expired=include_session,
                status_code=status,
            )
        if status >= 500:
            err_txt = raw_bytes.decode("utf-8", errors="replace")[:300]
            raise UpstreamTransportError(f"MCP HTTP {status}: {err_txt}", retryable=True, status_code=status)
        if status >= 400:
            err_txt = raw_bytes.decode("utf-8", errors="replace")[:300]
            raise UpstreamTransportError(
                f"MCP HTTP {status}: {err_txt}",
                retryable=False,
                trip_circuit=(status in (401, 403)),
                status_code=status,
            )

        if not expect_response or status == 202:
            return {}
        raw = raw_bytes.decode("utf-8", errors="replace").strip()
        if not raw:
            return {}
        ctype = resp_hdrs.get("content-type", "").lower()
        if "text/event-stream" in ctype or raw.startswith("event:") or raw.startswith("data:"):
            events = _parse_sse_json_events(raw)
            req_id = payload.get("id")
            for ev in reversed(events):
                if req_id is not None and ev.get("id") == req_id:
                    return ev
            return events[-1] if events else {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {"result": parsed}
        except json.JSONDecodeError as exc:
            raise UpstreamTransportError(f"MCP HTTP 响应 JSON 解析失败: {exc}", retryable=False) from exc

    def ensure_initialized(self, *, timeout_sec: float | None = None, force: bool = False) -> None:
        if not force and (self._initialized or self.session_id):
            return

        def _do_init() -> None:
            if force:
                with self._session_lock:
                    self.session_id = ""
                    self._initialized = False
            elif self._initialized or self.session_id:
                return
            to = float(timeout_sec or min(20.0, self.timeout_sec))
            resp = self._post_once(
                {
                    "jsonrpc": "2.0",
                    "id": self._next_id(),
                    "method": "initialize",
                    "params": {
                        "protocolVersion": MCP_PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "allharness-gateway-federation", "version": "1.0.0"},
                    },
                },
                timeout_sec=to,
                expect_response=True,
                include_session=False,
            )
            if resp.get("error"):
                err = resp["error"]
                msg = err.get("message") if isinstance(err, dict) else str(err)
                raise UpstreamTransportError(f"MCP initialize 失败: {msg}", retryable=True)
            res = resp.get("result") if isinstance(resp.get("result"), dict) else {}
            if res.get("protocolVersion"):
                self.protocol_version = str(res["protocolVersion"])
            if isinstance(res.get("serverInfo"), dict):
                self.server_info = res["serverInfo"]
            self.server_instructions = str(res.get("instructions") or "").strip()[:4000]
            self._initialized = True
            try:
                self._post_once(
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    timeout_sec=5.0,
                    expect_response=False,
                    include_session=True,
                )
            except Exception:
                pass

        self._init_sf.do("init" if not force else f"init-force-{self.url}", _do_init)

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_sec: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        del cancel_event
        self.last_used = time.monotonic()
        to = float(timeout_sec or self.timeout_sec)
        self.ensure_initialized(timeout_sec=min(20.0, to))
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id(), "method": method}
        if params is not None:
            payload["params"] = params
        resp = self._post_once(payload, timeout_sec=to, expect_response=True, include_session=True)
        if isinstance(resp, dict) and resp.get("error"):
            err = resp["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            code = int(err.get("code") or 0) if isinstance(err, dict) else 0
            expired = code == -32002 or "initialization required" in str(msg).lower() or "unknown mcp-session-id" in str(msg).lower()
            raise UpstreamTransportError(
                f"MCP 错误 ({method}): {msg}",
                retryable=expired,
                trip_circuit=(code not in (-32601, -32602)),
                session_expired=expired,
            )
        res = resp.get("result") if isinstance(resp, dict) else resp
        return res if isinstance(res, dict) else {"value": res}


class PooledSseTransport:
    """Persistent Legacy HTTP+SSE transport with pending-ID multiplexing & auto-reconnect."""

    def __init__(
        self,
        server: dict[str, Any],
        *,
        on_notification: Callable[[str, str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.server = dict(server)
        self.server_id = str(server.get("id") or "")
        self.url = str(server.get("url") or "").strip()
        self.headers = dict(server.get("headers") or {})
        self.timeout_sec = max(5.0, min(300.0, float(server.get("timeoutSec") or 45)))
        self.on_notification = on_notification
        self._lifecycle_lock = threading.RLock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int | str, tuple[threading.Event, dict[str, Any]]] = {}
        self._post_url = ""
        self._stop = threading.Event()
        self._ready = threading.Event()
        self._sse_resp: Any = None
        self._connect_error = ""
        self._initialized = False
        self._req_id = 0
        self.server_info: dict[str, Any] = {}
        self.server_instructions: str = ""
        self.last_used = time.monotonic()

    @property
    def connected(self) -> bool:
        return self._initialized and bool(self._post_url) and not self._stop.is_set()

    def close(self) -> None:
        with self._lifecycle_lock:
            self._stop.set()
            self._initialized = False
            self._post_url = ""
            resp = self._sse_resp
            self._sse_resp = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        with self._pending_lock:
            for ev, slot in list(self._pending.values()):
                slot.setdefault("error", "MCP SSE 连接已关闭")
                ev.set()
            self._pending.clear()

    def _next_id(self) -> int:
        with self._pending_lock:
            self._req_id += 1
            return self._req_id

    def ensure_started(self, timeout_sec: float = 20.0) -> None:
        if self.connected:
            return
        with self._lifecycle_lock:
            if self.connected:
                return
            self.close()
            if not self.url:
                raise UpstreamTransportError("SSE MCP 服务器缺少 URL", retryable=False)
            self._stop.clear()
            self._ready.clear()
            self._connect_error = ""
            parsed = urllib.parse.urlsplit(self.url)
            scheme = (parsed.scheme or "http").lower()
            host = parsed.hostname or ""
            port = parsed.port or (443 if scheme == "https" else 80)
            path = parsed.path or "/"
            if parsed.query:
                path = f"{path}?{parsed.query}"
            hdrs = {
                "Accept": "text/event-stream",
                "User-Agent": "AllHarness-Gateway-Federation/1.0",
                "X-AllHarness-Gateway-Id": GATEWAY_INSTANCE_ID,
                "X-AllHarness-Federation-Hop": "1",
            }
            for k, v in self.headers.items():
                if k and v is not None:
                    hdrs[str(k)] = str(v)

            def _reader() -> None:
                try:
                    conn = (
                        http.client.HTTPSConnection(host, port, timeout=max(30.0, timeout_sec), context=_ssl_context())
                        if scheme == "https"
                        else http.client.HTTPConnection(host, port, timeout=max(30.0, timeout_sec))
                    )
                    conn.request("GET", path, headers=hdrs)
                    resp = conn.getresponse()
                    self._sse_resp = resp
                    if resp.status >= 400:
                        self._connect_error = f"HTTP {resp.status}"
                        self._ready.set()
                        return
                    ev_type = "message"
                    data_lines: list[str] = []
                    while not self._stop.is_set():
                        raw_line = resp.readline()
                        if not raw_line:
                            break
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                        if line.startswith("event:"):
                            ev_type = line[6:].strip() or "message"
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
                        elif not line:
                            if data_lines:
                                blob = "\n".join(data_lines).strip()
                                data_lines = []
                                if ev_type == "endpoint":
                                    self._post_url = urllib.parse.urljoin(self.url, blob)
                                    self._ready.set()
                                else:
                                    try:
                                        msg = json.loads(blob)
                                    except Exception:
                                        msg = None
                                    if isinstance(msg, dict):
                                        rid = msg.get("id")
                                        if rid is not None:
                                            with self._pending_lock:
                                                entry = self._pending.get(rid)
                                            if entry is not None:
                                                ev, slot = entry
                                                slot["message"] = msg
                                                ev.set()
                                        elif isinstance(msg.get("method"), str) and self.on_notification is not None:
                                            try:
                                                self.on_notification(self.server_id, msg["method"], msg.get("params") or {})
                                            except Exception:
                                                pass
                            ev_type = "message"
                except Exception as exc:
                    self._connect_error = str(exc)
                    self._ready.set()
                finally:
                    self._initialized = False
                    with self._pending_lock:
                        for ev, slot in list(self._pending.values()):
                            if "message" not in slot:
                                slot["error"] = f"SSE 连接中断: {self._connect_error or 'closed'}"
                            ev.set()

            threading.Thread(target=_reader, daemon=True, name=f"mcp-sse-{self.server_id[:12]}").start()
            if not self._ready.wait(min(15.0, float(timeout_sec))):
                self.close()
                raise UpstreamTransportError("等待 SSE MCP endpoint 超时", retryable=True)
            if self._connect_error or not self._post_url:
                err = self._connect_error or "未收到 endpoint 事件"
                self.close()
                raise UpstreamTransportError(f"连接 SSE MCP 失败: {err}", retryable=True)

            init = self._rpc_post(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "allharness-gateway-federation", "version": "1.0.0"},
                },
                timeout_sec=min(20.0, float(timeout_sec)),
            )
            self.server_info = init.get("serverInfo") if isinstance(init.get("serverInfo"), dict) else {}
            self.server_instructions = str(init.get("instructions") or "").strip()[:4000]
            try:
                self._rpc_post("notifications/initialized", None, timeout_sec=5.0, notify_only=True)
            except Exception:
                pass
            self._initialized = True

    def _rpc_post(
        self,
        method: str,
        params: dict[str, Any] | None,
        *,
        timeout_sec: float,
        notify_only: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        post_url = self._post_url
        if not post_url:
            raise UpstreamTransportError("SSE endpoint 未就绪", retryable=True, session_expired=True)
        parsed = urllib.parse.urlsplit(post_url)
        scheme = (parsed.scheme or "http").lower()
        host = parsed.hostname or ""
        port = parsed.port or (443 if scheme == "https" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        rid = 0
        ev: threading.Event | None = None
        slot: dict[str, Any] = {}
        if not notify_only:
            rid = self._next_id()
            payload["id"] = rid
            ev = threading.Event()
            with self._pending_lock:
                self._pending[rid] = (ev, slot)
        if params is not None:
            payload["params"] = params

        hdrs = {
            "Content-Type": "application/json",
            "User-Agent": "AllHarness-Gateway-Federation/1.0",
            "X-AllHarness-Gateway-Id": GATEWAY_INSTANCE_ID,
            "X-AllHarness-Federation-Hop": "1",
        }
        for k, v in self.headers.items():
            if k and v is not None:
                hdrs[str(k)] = str(v)

        try:
            conn = (
                http.client.HTTPSConnection(host, port, timeout=timeout_sec, context=_ssl_context())
                if scheme == "https"
                else http.client.HTTPConnection(host, port, timeout=timeout_sec)
            )
            try:
                conn.request("POST", path, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read().decode("utf-8", errors="replace").strip()
            finally:
                conn.close()
        except Exception as exc:
            if not notify_only:
                with self._pending_lock:
                    self._pending.pop(rid, None)
            raise UpstreamTransportError(f"MCP SSE POST 失败: {exc}", retryable=True, session_expired=True) from exc

        if notify_only:
            return {}
        assert ev is not None
        if raw:
            try:
                direct = json.loads(raw)
                if isinstance(direct, dict) and direct.get("id") == rid:
                    with self._pending_lock:
                        self._pending.pop(rid, None)
                    if direct.get("error"):
                        raise UpstreamTransportError(f"MCP SSE 错误 ({method}): {direct['error']}", retryable=False)
                    res = direct.get("result")
                    return res if isinstance(res, dict) else {"value": res}
            except json.JSONDecodeError:
                pass

        deadline = time.monotonic() + float(timeout_sec)
        try:
            while not ev.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise UpstreamTransportError("MCP SSE 调用已取消", retryable=False, trip_circuit=False)
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise UpstreamTransportError(f"等待 MCP SSE 响应超时 ({method})", retryable=True)
                ev.wait(min(0.25, rem))
        finally:
            with self._pending_lock:
                self._pending.pop(rid, None)

        if slot.get("error"):
            raise UpstreamTransportError(str(slot["error"]), retryable=True, session_expired=True)
        msg = slot.get("message") or {}
        if msg.get("error"):
            err = msg["error"]
            emsg = err.get("message") if isinstance(err, dict) else str(err)
            ecode = int(err.get("code") or 0) if isinstance(err, dict) else 0
            raise UpstreamTransportError(f"MCP SSE 错误 ({method}): {emsg}", retryable=False, trip_circuit=(ecode not in (-32601, -32602)))
        res = msg.get("result")
        return res if isinstance(res, dict) else {"value": res}

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_sec: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        self.last_used = time.monotonic()
        to = float(timeout_sec or self.timeout_sec)
        self.ensure_started(timeout_sec=min(20.0, to))
        return self._rpc_post(method, params, timeout_sec=to, cancel_event=cancel_event)


class PooledWebSocketTransport:
    """Persistent RFC 6455 WebSocket MCP transport with reader thread & request multiplexing."""

    def __init__(
        self,
        server: dict[str, Any],
        *,
        on_notification: Callable[[str, str, dict[str, Any]], None] | None = None,
    ) -> None:
        self.server = dict(server)
        self.server_id = str(server.get("id") or "")
        self.url = str(server.get("url") or "").strip()
        self.headers = dict(server.get("headers") or {})
        self.timeout_sec = max(5.0, min(300.0, float(server.get("timeoutSec") or 45)))
        self.on_notification = on_notification
        self._lifecycle_lock = threading.RLock()
        self._write_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._pending: dict[int | str, tuple[threading.Event, dict[str, Any]]] = {}
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._req_id = 0
        self._initialized = False
        self.server_info: dict[str, Any] = {}
        self.server_instructions: str = ""
        self.protocol_version = MCP_PROTOCOL_VERSION
        self.last_used = time.monotonic()

    @property
    def connected(self) -> bool:
        return self._sock is not None and self._initialized

    def close(self) -> None:
        with self._lifecycle_lock:
            sock = self._sock
            self._sock = None
            self._initialized = False
        if sock is not None:
            try:
                self._send_frame(0x8, b"", sock=sock)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        with self._pending_lock:
            for ev, slot in list(self._pending.values()):
                slot.setdefault("error", "WebSocket MCP 连接已关闭")
                ev.set()
            self._pending.clear()

    def _next_id(self) -> int:
        with self._pending_lock:
            self._req_id += 1
            return self._req_id

    def _send_frame(self, opcode: int, payload: bytes, *, sock: socket.socket | None = None) -> None:
        mask = os.urandom(4)
        length = len(payload)
        header = bytearray([0x80 | (opcode & 0x0F)])
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        frame = bytes(header) + masked
        with self._write_lock:
            target = sock or self._sock
            if target is None:
                raise UpstreamTransportError("WebSocket 未连接", retryable=True, session_expired=True)
            try:
                target.sendall(frame)
            except OSError as exc:
                raise UpstreamTransportError(f"WebSocket 发送失败: {exc}", retryable=True, session_expired=True) from exc

    def _recv_exact(self, sock: socket.socket, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise UpstreamTransportError("WebSocket 连接已断开", retryable=True, session_expired=True)
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _recv_message(self, sock: socket.socket) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(sock, 2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(sock, 2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(sock, 8))[0]
            mask_key = self._recv_exact(sock, 4) if masked else b""
            payload = self._recv_exact(sock, length) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise UpstreamTransportError("WebSocket 对端关闭连接", retryable=True, session_expired=True)
            if opcode == 0x9:
                try:
                    self._send_frame(0xA, payload, sock=sock)
                except Exception:
                    pass
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2, 0x0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")

    def ensure_started(self, timeout_sec: float = 20.0) -> None:
        if self.connected:
            return
        with self._lifecycle_lock:
            if self.connected:
                return
            self.close()
            parsed = urllib.parse.urlsplit(self.url)
            scheme = (parsed.scheme or "").lower()
            if scheme not in ("ws", "wss") or not parsed.hostname:
                raise UpstreamTransportError("WebSocket MCP URL 非法", retryable=False)
            host = parsed.hostname
            port = parsed.port or (443 if scheme == "wss" else 80)
            path = parsed.path or "/"
            if parsed.query:
                path = f"{path}?{parsed.query}"
            raw_sock = socket.create_connection((host, port), timeout=float(timeout_sec))
            raw_sock.settimeout(float(timeout_sec))
            sock: socket.socket = _ssl_context().wrap_socket(raw_sock, server_hostname=host) if scheme == "wss" else raw_sock
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            host_hdr = f"{host}:{port}" if parsed.port else host
            req_lines = [
                f"GET {path} HTTP/1.1",
                f"Host: {host_hdr}",
                "Upgrade: websocket",
                "Connection: Upgrade",
                f"Sec-WebSocket-Key: {key}",
                "Sec-WebSocket-Version: 13",
                "Sec-WebSocket-Protocol: mcp",
                "User-Agent: AllHarness-Gateway-Federation/1.0",
                f"X-AllHarness-Gateway-Id: {GATEWAY_INSTANCE_ID}",
                "X-AllHarness-Federation-Hop: 1",
            ]
            for k, v in self.headers.items():
                if k and v is not None and str(k).lower() not in ("host", "upgrade", "connection", "sec-websocket-key", "sec-websocket-version"):
                    req_lines.append(f"{k}: {v}")
            sock.sendall(("\r\n".join(req_lines) + "\r\n\r\n").encode("utf-8"))
            buf = bytearray()
            while b"\r\n\r\n" not in buf:
                chunk = sock.recv(4096)
                if not chunk:
                    sock.close()
                    raise UpstreamTransportError("WebSocket 握手失败", retryable=True)
                buf.extend(chunk)
                if len(buf) > 65536:
                    sock.close()
                    raise UpstreamTransportError("WebSocket 握手响应头过大", retryable=False)
            hdr_end = buf.index(b"\r\n\r\n")
            hdr_raw = buf[:hdr_end].decode("utf-8", errors="replace")
            self._buf = bytearray(buf[hdr_end + 4:])
            lines = hdr_raw.split("\r\n")
            if " 101 " not in (lines[0] if lines else ""):
                sock.close()
                raise UpstreamTransportError(f"WebSocket 握手被拒绝: {lines[0] if lines else ''}", retryable=True)
            resp_hdrs = {ln.split(":", 1)[0].strip().lower(): ln.split(":", 1)[1].strip() for ln in lines[1:] if ":" in ln}
            expected_accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
            if resp_hdrs.get("sec-websocket-accept", "") != expected_accept:
                sock.close()
                raise UpstreamTransportError("WebSocket Sec-WebSocket-Accept 校验失败", retryable=False)
            sock.settimeout(None)
            self._sock = sock

            def _ws_reader() -> None:
                try:
                    while True:
                        raw = self._recv_message(sock)
                        try:
                            msg = json.loads(raw)
                        except Exception:
                            continue
                        if not isinstance(msg, dict):
                            continue
                        rid = msg.get("id")
                        if rid is not None:
                            with self._pending_lock:
                                entry = self._pending.get(rid)
                            if entry is not None:
                                ev, slot = entry
                                slot["message"] = msg
                                ev.set()
                        elif isinstance(msg.get("method"), str) and self.on_notification is not None:
                            try:
                                self.on_notification(self.server_id, msg["method"], msg.get("params") or {})
                            except Exception:
                                pass
                except Exception as exc:
                    self._initialized = False
                    with self._pending_lock:
                        for ev, slot in list(self._pending.values()):
                            if "message" not in slot:
                                slot["error"] = str(exc)
                            ev.set()

            threading.Thread(target=_ws_reader, daemon=True, name=f"mcp-ws-{self.server_id[:12]}").start()
            init = self._await_rpc(
                "initialize",
                {
                    "protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0],
                    "capabilities": {},
                    "clientInfo": {"name": "allharness-gateway-federation", "version": "1.0.0"},
                },
                timeout_sec=min(20.0, float(timeout_sec)),
            )
            self.protocol_version = str(init.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
            self.server_info = init.get("serverInfo") if isinstance(init.get("serverInfo"), dict) else {}
            self.server_instructions = str(init.get("instructions") or "").strip()[:4000]
            try:
                self._send_frame(0x1, json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8"))
            except Exception:
                pass
            self._initialized = True

    def _await_rpc(
        self,
        method: str,
        params: dict[str, Any] | None,
        *,
        timeout_sec: float,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        rid = self._next_id()
        ev = threading.Event()
        slot: dict[str, Any] = {}
        with self._pending_lock:
            self._pending[rid] = (ev, slot)
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            self._send_frame(0x1, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        except Exception:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise
        deadline = time.monotonic() + float(timeout_sec)
        try:
            while not ev.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise UpstreamTransportError("MCP WebSocket 调用已取消", retryable=False, trip_circuit=False)
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise UpstreamTransportError(f"MCP WebSocket 响应超时 ({method})", retryable=True)
                ev.wait(min(0.25, rem))
        finally:
            with self._pending_lock:
                self._pending.pop(rid, None)
        if slot.get("error"):
            raise UpstreamTransportError(str(slot["error"]), retryable=True, session_expired=True)
        msg = slot.get("message") or {}
        if msg.get("error"):
            err = msg["error"]
            emsg = err.get("message") if isinstance(err, dict) else str(err)
            ecode = int(err.get("code") or 0) if isinstance(err, dict) else 0
            raise UpstreamTransportError(f"MCP WebSocket 错误 ({method}): {emsg}", retryable=False, trip_circuit=(ecode not in (-32601, -32602)))
        res = msg.get("result")
        return res if isinstance(res, dict) else {"value": res}

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_sec: float | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        self.last_used = time.monotonic()
        to = float(timeout_sec or self.timeout_sec)
        self.ensure_started(timeout_sec=min(20.0, to))
        return self._await_rpc(method, params, timeout_sec=to, cancel_event=cancel_event)


class _PoolEntry:
    def __init__(
        self,
        server: dict[str, Any],
        config_sig: str,
        transport: Any,
        max_concurrency: int,
    ) -> None:
        self.server = dict(server)
        self.config_sig = config_sig
        self.transport = transport
        self.breaker = UpstreamCircuitBreaker()
        self.metrics = ServerMetrics()
        self.max_concurrency = max(1, min(32, int(max_concurrency or 8)))
        self.semaphore = threading.BoundedSemaphore(self.max_concurrency)
        self.single_flight = _SingleFlight()
        self.last_used = time.monotonic()


def _config_signature(server: dict[str, Any]) -> str:
    keys = ("transport", "url", "command", "args", "cwd", "headers", "env", "maxConcurrency")
    return json.dumps({k: server.get(k) for k in keys}, sort_keys=True, ensure_ascii=False)


class UpstreamPoolManager:
    """Unified high-availability upstream MCP connection pool, circuit breaker & self-heal manager."""

    def __init__(self, *, on_notification: Callable[[str, str, dict[str, Any]], None] | None = None) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, _PoolEntry] = {}
        self._on_notification = on_notification

    def set_notification_handler(self, handler: Callable[[str, str, dict[str, Any]], None] | None) -> None:
        self._on_notification = handler
        with self._lock:
            for entry in self._entries.values():
                if hasattr(entry.transport, "on_notification"):
                    entry.transport.on_notification = handler

    def _build_transport(self, server: dict[str, Any]) -> Any:
        tr = str(server.get("transport") or "http").lower()
        if tr == "stdio":
            return PooledStdioTransport(server, on_notification=self._on_notification)
        if tr == "http":
            return PooledHttpTransport(server)
        if tr == "sse":
            return PooledSseTransport(server, on_notification=self._on_notification)
        if tr == "ws":
            return PooledWebSocketTransport(server, on_notification=self._on_notification)
        raise UpstreamTransportError(f"不支持的传输协议: {tr}", retryable=False)

    def _get_entry(self, server: dict[str, Any]) -> _PoolEntry:
        sid = str(server.get("id") or "")
        sig = _config_signature(server)
        max_conc = max(1, min(32, int(server.get("maxConcurrency") or 8)))
        old_transport = None
        with self._lock:
            existing = self._entries.get(sid)
            if existing is not None and existing.config_sig == sig:
                existing.last_used = time.monotonic()
                existing.server = dict(server)
                return existing
            if existing is not None:
                old_transport = existing.transport
            tr = self._build_transport(server)
            entry = _PoolEntry(server, sig, tr, max_conc)
            self._entries[sid] = entry
        if old_transport is not None:
            try:
                old_transport.close()
            except Exception:
                pass
        return entry

    def invalidate_server(self, server_id: str) -> None:
        sid = str(server_id or "").strip()
        if not sid:
            return
        with self._lock:
            entry = self._entries.pop(sid, None)
        if entry is not None:
            try:
                entry.transport.close()
            except Exception:
                pass

    def close_all(self) -> None:
        with self._lock:
            entries = list(self._entries.values())
            self._entries.clear()
        for entry in entries:
            try:
                entry.transport.close()
            except Exception:
                pass

    def reap_idle(self, active_ids: set[str], *, idle_ttl_sec: float = 300.0) -> int:
        now = time.monotonic()
        reap_list: list[tuple[str, _PoolEntry]] = []
        with self._lock:
            for sid, entry in list(self._entries.items()):
                if sid in active_ids:
                    continue
                if (now - entry.last_used) > idle_ttl_sec:
                    reap_list.append((sid, self._entries.pop(sid)))
        for _, entry in reap_list:
            try:
                entry.transport.close()
            except Exception:
                pass
        return len(reap_list)

    def rpc(
        self,
        server: dict[str, Any],
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_sec: float | None = None,
        cancel_event: threading.Event | None = None,
        idempotent_retry: bool = False,
    ) -> dict[str, Any]:
        entry = self._get_entry(server)
        allowed, reason = entry.breaker.allow_request()
        if not allowed:
            raise UpstreamTransportError(reason, retryable=False, trip_circuit=False)

        to = float(timeout_sec or server.get("timeoutSec") or 45)
        acq_timeout = min(5.0, max(0.5, to))
        if not entry.semaphore.acquire(timeout=acq_timeout):
            raise UpstreamTransportError(
                f"上游 MCP '{server.get('name') or server.get('id')}' 并发已满 ({entry.max_concurrency})，请稍后重试",
                retryable=True,
                trip_circuit=False,
            )

        entry.metrics.enter()
        t0 = time.perf_counter()
        try:
            try:
                res = entry.transport.rpc(method, params, timeout_sec=to, cancel_event=cancel_event)
                entry.breaker.record_success()
                entry.metrics.exit((time.perf_counter() - t0) * 1000.0, ok=True)
                return res
            except UpstreamTransportError as exc:
                should_heal = exc.session_expired or (idempotent_retry and exc.retryable)
                if not should_heal:
                    raise
                # Transparent 1-shot self-heal: close/reset transport and retry once
                entry.metrics.record_heal()
                try:
                    entry.transport.close()
                except Exception:
                    pass
                res = entry.transport.rpc(method, params, timeout_sec=to, cancel_event=cancel_event)
                entry.breaker.record_success()
                entry.metrics.exit((time.perf_counter() - t0) * 1000.0, ok=True)
                return res
        except Exception as exc:
            entry.breaker.record_failure(exc)
            entry.metrics.exit((time.perf_counter() - t0) * 1000.0, ok=False, err=str(exc))
            raise
        finally:
            entry.semaphore.release()

    def fetch_capabilities(
        self,
        server: dict[str, Any],
        *,
        include_resources: bool = True,
        include_prompts: bool = True,
        timeout_sec: float = 20.0,
    ) -> dict[str, Any]:
        entry = self._get_entry(server)

        def _fetch() -> dict[str, Any]:
            tools: list[dict[str, Any]] = []
            cursor: str | None = None
            for _ in range(5):
                params = {"cursor": cursor} if cursor else {}
                res = self.rpc(server, "tools/list", params, timeout_sec=timeout_sec, idempotent_retry=True)
                raw_tools = res.get("tools") if isinstance(res, dict) else []
                for t in raw_tools or []:
                    if not isinstance(t, dict) or not t.get("name"):
                        continue
                    schema = t.get("inputSchema")
                    if not isinstance(schema, dict):
                        schema = {"type": "object", "properties": {}}
                    tools.append({
                        "name": str(t["name"]),
                        "description": str(t.get("description") or t.get("title") or "")[:600],
                        "inputSchema": schema,
                        "annotations": t.get("annotations") if isinstance(t.get("annotations"), dict) else {},
                    })
                cursor = res.get("nextCursor") if isinstance(res, dict) else None
                if not cursor:
                    break

            resources: list[dict[str, Any]] = []
            if include_resources:
                try:
                    r_res = self.rpc(server, "resources/list", {}, timeout_sec=min(10.0, timeout_sec), idempotent_retry=True)
                    for r in (r_res.get("resources") if isinstance(r_res, dict) else []) or []:
                        if isinstance(r, dict) and r.get("uri"):
                            resources.append({
                                "uri": str(r["uri"]),
                                "name": str(r.get("name") or r["uri"]),
                                "description": str(r.get("description") or "")[:300],
                                "mimeType": str(r.get("mimeType") or "text/plain"),
                            })
                except Exception:
                    pass

            prompts: list[dict[str, Any]] = []
            if include_prompts:
                try:
                    p_res = self.rpc(server, "prompts/list", {}, timeout_sec=min(10.0, timeout_sec), idempotent_retry=True)
                    for p in (p_res.get("prompts") if isinstance(p_res, dict) else []) or []:
                        if isinstance(p, dict) and p.get("name"):
                            prompts.append({
                                "name": str(p["name"]),
                                "description": str(p.get("description") or "")[:300],
                                "arguments": list(p.get("arguments") or []) if isinstance(p.get("arguments"), list) else [],
                            })
                except Exception:
                    pass

            return {
                "tools": tools,
                "resources": resources,
                "prompts": prompts,
                "protocolVersion": str(getattr(entry.transport, "protocol_version", "") or ""),
                "serverInfo": dict(getattr(entry.transport, "server_info", {}) or {}),
                "instructions": str(getattr(entry.transport, "server_instructions", "") or ""),
            }

        return entry.single_flight.do(f"caps:{server.get('id')}", _fetch)

    def ping(self, server: dict[str, Any], *, timeout_sec: float = 8.0) -> tuple[bool, int, str]:
        t0 = time.perf_counter()
        try:
            try:
                self.rpc(server, "ping", {}, timeout_sec=timeout_sec, idempotent_retry=True)
            except UpstreamTransportError as exc:
                if "-32601" in str(exc) or "method not found" in str(exc).lower():
                    self.rpc(server, "tools/list", {}, timeout_sec=timeout_sec, idempotent_retry=True)
                else:
                    raise
            return True, int((time.perf_counter() - t0) * 1000), ""
        except Exception as exc:
            return False, int((time.perf_counter() - t0) * 1000), redact_secrets(str(exc))[:300]

    def heal_server(self, server: dict[str, Any], *, timeout_sec: float = 20.0) -> dict[str, Any]:
        sid = str(server.get("id") or "")
        entry = self._get_entry(server)
        entry.breaker.reset()
        entry.metrics.record_heal()
        try:
            entry.transport.close()
        except Exception:
            pass
        t0 = time.perf_counter()
        try:
            caps = self.fetch_capabilities(server, timeout_sec=timeout_sec)
            return {
                "ok": True,
                "serverId": sid,
                "latencyMs": int((time.perf_counter() - t0) * 1000),
                "tools": caps["tools"],
                "resources": caps["resources"],
                "prompts": caps["prompts"],
                "protocolVersion": caps["protocolVersion"],
                "serverInfo": caps["serverInfo"],
                "instructions": caps.get("instructions") or "",
                "telemetry": self.telemetry_for(sid),
            }
        except Exception as exc:
            return {
                "ok": False,
                "serverId": sid,
                "latencyMs": int((time.perf_counter() - t0) * 1000),
                "error": redact_secrets(str(exc))[:300],
                "telemetry": self.telemetry_for(sid),
            }

    def telemetry_for(self, server_id: str) -> dict[str, Any]:
        sid = str(server_id or "")
        with self._lock:
            entry = self._entries.get(sid)
        if entry is None:
            return {
                "circuit": "closed",
                "consecutiveFailures": 0,
                "cooldownRemainingSec": 0.0,
                "connected": False,
                "pid": 0,
                "calls": 0,
                "errors": 0,
                "heals": 0,
                "inflight": 0,
                "maxConcurrency": 8,
                "avgMs": 0.0,
                "p50Ms": 0.0,
                "p95Ms": 0.0,
                "maxMs": 0.0,
                "lastOkAt": 0.0,
                "lastErrAt": 0.0,
                "lastErr": "",
            }
        brk = entry.breaker.snapshot()
        met = entry.metrics.snapshot()
        return {
            "circuit": brk["state"],
            "consecutiveFailures": brk["consecutiveFailures"],
            "cooldownRemainingSec": brk["cooldownRemainingSec"],
            "connected": bool(getattr(entry.transport, "connected", False)),
            "pid": int(getattr(entry.transport, "pid", 0) or 0),
            "maxConcurrency": entry.max_concurrency,
            **met,
        }

    def telemetry_all(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            sids = list(self._entries.keys())
        return {sid: self.telemetry_for(sid) for sid in sids}


_POOLS_LOCK = threading.Lock()
_POOLS: dict[str, UpstreamPoolManager] = {}


def get_pool(key_obj: Any) -> UpstreamPoolManager:
    key = str(getattr(key_obj, "dir", None) or getattr(key_obj, "path", None) or id(key_obj))
    with _POOLS_LOCK:
        pool = _POOLS.get(key)
        if pool is None:
            pool = UpstreamPoolManager()
            _POOLS[key] = pool
        return pool


def close_all_pools() -> None:
    with _POOLS_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for p in pools:
        try:
            p.close_all()
        except Exception:
            pass


atexit.register(close_all_pools)
