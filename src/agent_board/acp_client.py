"""Minimal Agent Client Protocol (ACP v1) client used by the board gateway.

The gateway is the ACP *client*: it launches a CLI agent process (for example
`devin acp`) and exposes the interactive session to the cockpit as a chat UI.
The implementation intentionally uses only the Python standard library because
maintenance-gateway must stay deployable without a frontend or pip install step.
"""
from __future__ import annotations

import codecs
import json
import os
import queue
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0


class RpcError(Exception):
    def __init__(self, code: int, message: str, data: Any = None):
        super().__init__(message)
        self.code = int(code)
        self.message = str(message)
        self.data = data


class AcpProcessError(RuntimeError):
    pass


def _json_line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


def _norm_path(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(path)))


def _inside_root(path: str | Path, root: str | Path) -> bool:
    try:
        p = os.path.abspath(os.path.normpath(str(path)))
        r = os.path.abspath(os.path.normpath(str(root)))
        return os.path.commonpath([_norm_path(p), _norm_path(r)]) == _norm_path(r)
    except Exception:
        return False


class TerminalHandle:
    """One client-side terminal created at the agent's request."""

    def __init__(self, terminal_id: str, argv: list[str], cwd: str, env: dict[str, str], output_limit: int):
        self.id = terminal_id
        self.argv = argv
        self.cwd = cwd
        self.output_limit = max(4096, int(output_limit or 262144))
        self._lock = threading.RLock()
        self._out = ""
        self._truncated = False
        self._released = False
        popen_kwargs: dict[str, Any] = {
            "cwd": cwd,
            "env": env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
        }
        if os.name == "nt":
            popen_kwargs["creationflags"] = _CREATE_NO_WINDOW
        else:
            popen_kwargs["start_new_session"] = True
        self.proc = subprocess.Popen(argv, **popen_kwargs)
        self._reader = threading.Thread(target=self._read_output, name=f"acp-term-{terminal_id}-reader", daemon=True)
        self._reader.start()

    def _append(self, text: str) -> None:
        if not text:
            return
        with self._lock:
            self._out += text
            byte_len = len(self._out.encode("utf-8", errors="replace"))
            if byte_len > self.output_limit:
                # Character-boundary-safe approximation: trim by characters, then verify bytes.
                excess_chars = max(1, int(len(self._out) * 0.25))
                self._out = self._out[excess_chars:]
                while len(self._out.encode("utf-8", errors="replace")) > self.output_limit and self._out:
                    self._out = self._out[max(1, len(self._out) // 10):]
                self._truncated = True

    def _read_output(self) -> None:
        assert self.proc.stdout is not None
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        try:
            while True:
                try:
                    chunk = self.proc.stdout.read1(4096)  # type: ignore[attr-defined]
                except AttributeError:
                    chunk = self.proc.stdout.read(4096)
                if not chunk:
                    break
                self._append(decoder.decode(chunk))
            tail = decoder.decode(b"", final=True)
            self._append(tail)
        except Exception:
            pass

    def output(self) -> dict[str, Any]:
        code = self.proc.poll()
        with self._lock:
            out = self._out
            truncated = self._truncated
        result: dict[str, Any] = {"output": out, "truncated": bool(truncated)}
        if code is not None:
            result["exitStatus"] = {"exitCode": int(code), "signal": None}
        return result

    def wait(self) -> dict[str, Any]:
        code = self.proc.wait()
        return {"exitCode": int(code), "signal": None}

    def kill(self) -> None:
        if self.proc.poll() is not None:
            return
        if os.name != "nt":
            import signal
            try:
                os.killpg(os.getpgid(self.proc.pid), signal.SIGTERM)
            except (ProcessLookupError, OSError):
                try:
                    self.proc.terminate()
                except Exception:
                    pass
            def _hard_kill_posix() -> None:
                time.sleep(1.0)
                if self.proc.poll() is None:
                    try:
                        os.killpg(os.getpgid(self.proc.pid), signal.SIGKILL)
                    except (ProcessLookupError, OSError):
                        try:
                            self.proc.kill()
                        except Exception:
                            pass
            threading.Thread(target=_hard_kill_posix, daemon=True).start()
            return
        try:
            self.proc.terminate()
        except Exception:
            pass
        def _hard_kill() -> None:
            time.sleep(1.0)
            if self.proc.poll() is None:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        threading.Thread(target=_hard_kill, daemon=True).start()

    def release(self) -> None:
        with self._lock:
            self._released = True
        self.kill()


class AcpTerminalManager:
    """Terminal factory rooted at one ACP session workspace."""

    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self._lock = threading.RLock()
        self._items: dict[str, TerminalHandle] = {}

    def _checked_cwd(self, cwd: str | None) -> str:
        candidate = os.path.abspath(cwd or self.root)
        if not _inside_root(candidate, self.root):
            raise RpcError(-32602, f"terminal cwd is outside the session workspace: {candidate}")
        if not os.path.isdir(candidate):
            raise RpcError(-32602, f"terminal cwd does not exist: {candidate}")
        return candidate

    def create(self, params: dict[str, Any]) -> dict[str, Any]:
        command = str(params.get("command") or "").strip()
        if not command:
            raise RpcError(-32602, "terminal/create requires command")
        args = [str(x) for x in (params.get("args") or [])]
        cwd = self._checked_cwd(str(params.get("cwd") or "") or self.root)
        env = dict(os.environ)
        for item in params.get("env") or []:
            if isinstance(item, dict) and item.get("name"):
                env[str(item["name"])] = str(item.get("value") or "")
        argv = [command, *args]
        if os.name == "nt" and command.lower().endswith((".cmd", ".bat")):
            argv = ["cmd.exe", "/c", command, *args]
        terminal_id = "term_" + uuid.uuid4().hex[:16]
        try:
            handle = TerminalHandle(
                terminal_id,
                argv,
                cwd,
                env,
                int(params.get("outputByteLimit") or 262144),
            )
        except OSError as exc:
            raise RpcError(-32000, f"failed to start terminal command: {exc}") from exc
        with self._lock:
            self._items[terminal_id] = handle
        return {"terminalId": terminal_id}

    def _get(self, terminal_id: str) -> TerminalHandle:
        with self._lock:
            item = self._items.get(str(terminal_id or ""))
        if not item:
            raise RpcError(-32002, f"unknown terminal: {terminal_id}")
        return item

    def output(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._get(str(params.get("terminalId") or "")).output()

    def wait_for_exit(self, params: dict[str, Any]) -> dict[str, Any]:
        return self._get(str(params.get("terminalId") or "")).wait()

    def kill(self, params: dict[str, Any]) -> dict[str, Any]:
        self._get(str(params.get("terminalId") or "")).kill()
        return {}

    def release(self, params: dict[str, Any]) -> dict[str, Any]:
        tid = str(params.get("terminalId") or "")
        item = self._get(tid)
        item.release()
        with self._lock:
            self._items.pop(tid, None)
        return {}

    def close_all(self) -> None:
        with self._lock:
            items = list(self._items.values())
            self._items.clear()
        for item in items:
            item.release()


class AcpClient:
    """JSON-RPC-over-stdio client for one `devin acp`-compatible process."""

    def __init__(
        self,
        argv: list[str],
        cwd: str,
        *,
        on_update: Callable[[dict[str, Any]], None] | None = None,
        on_permission: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        on_elicitation: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        on_inbound_cancel: Callable[[Any], None] | None = None,
        on_log: Callable[[str], None] | None = None,
        on_exit: Callable[[int | None], None] | None = None,
        env_overlay: dict[str, str] | None = None,
    ):
        self.argv = [str(x) for x in argv]
        self.cwd = os.path.abspath(cwd)
        self.env_overlay = dict(env_overlay or {})
        self.on_update = on_update
        self.on_permission = on_permission
        self.on_elicitation = on_elicitation
        self.on_inbound_cancel = on_inbound_cancel
        self.on_log = on_log
        self.on_exit = on_exit
        self.proc: subprocess.Popen | None = None
        self.terminals = AcpTerminalManager(self.cwd)
        self._write_lock = threading.RLock()
        self._pending_lock = threading.RLock()
        self._pending: dict[Any, tuple[threading.Event, dict[str, Any]]] = {}
        self._next_id = 1
        self._closed = threading.Event()
        self._intentional_close = False
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self.init_result: dict[str, Any] = {}

    def start_process(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        env = None
        if self.env_overlay:
            env = dict(os.environ)
            env.update(self.env_overlay)
        try:
            popen_kwargs: dict[str, Any] = {
                "cwd": self.cwd,
                "env": env,
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
                "bufsize": 1,
            }
            if os.name == "nt":
                popen_kwargs["creationflags"] = _CREATE_NO_WINDOW
            else:
                popen_kwargs["start_new_session"] = True
            self.proc = subprocess.Popen(self.argv, **popen_kwargs)
        except OSError as exc:
            raise AcpProcessError(f"failed to launch ACP agent: {exc}") from exc
        self._reader_thread = threading.Thread(target=self._read_loop, name="acp-jsonrpc-reader", daemon=True)
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(target=self._stderr_loop, name="acp-stderr-reader", daemon=True)
        self._stderr_thread.start()

    def _log(self, text: str) -> None:
        if self.on_log:
            try:
                self.on_log(text)
            except Exception:
                pass

    def _stderr_loop(self) -> None:
        assert self.proc is not None and self.proc.stderr is not None
        try:
            for line in self.proc.stderr:
                self._log(line.rstrip("\n"))
        except Exception:
            pass

    def _read_loop(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        exit_code: int | None = None
        try:
            for raw in self.proc.stdout:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    self._log("non-json ACP stdout: " + line[:500])
                    continue
                self._dispatch_message(msg)
        except Exception as exc:
            self._log(f"ACP reader error: {exc}")
        finally:
            if self.proc:
                exit_code = self.proc.poll()
                if exit_code is None:
                    try:
                        exit_code = self.proc.wait(timeout=1)
                    except Exception:
                        exit_code = None
            self._closed.set()
            self._fail_all_pending("ACP process exited")
            self.terminals.close_all()
            if self.on_exit and not self._intentional_close:
                try:
                    self.on_exit(exit_code)
                except Exception:
                    pass

    def _dispatch_message(self, msg: dict[str, Any]) -> None:
        if not isinstance(msg, dict):
            return
        if "method" in msg and msg.get("id") is not None:
            threading.Thread(target=self._answer_inbound_request, args=(msg,), daemon=True).start()
            return
        if "method" in msg:
            self._handle_notification(msg)
            return
        if "id" in msg and ("result" in msg or "error" in msg):
            with self._pending_lock:
                item = self._pending.pop(msg.get("id"), None)
            if item:
                event, slot = item
                slot.update(msg)
                event.set()

    def _handle_notification(self, msg: dict[str, Any]) -> None:
        method = str(msg.get("method") or "")
        params = msg.get("params") or {}
        if method == "session/update" and self.on_update:
            try:
                self.on_update(params if isinstance(params, dict) else {})
            except Exception as exc:
                self._log(f"session update callback error: {exc}")
        elif method == "$/cancel_request" and self.on_inbound_cancel:
            try:
                self.on_inbound_cancel((params or {}).get("id") if isinstance(params, dict) else None)
            except Exception:
                pass
        elif method.startswith("_cognition.ai/"):
            text = ""
            if isinstance(params, dict):
                text = str(params.get("message") or "")
            if text:
                self._log(text)

    def _answer_inbound_request(self, msg: dict[str, Any]) -> None:
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        try:
            if method == "session/request_permission":
                if not self.on_permission:
                    result = {"outcome": {"outcome": "cancelled"}}
                else:
                    callback_params = dict(params)
                    callback_params["_requestId"] = req_id
                    result = self.on_permission(callback_params)
            elif method == "elicitation/create":
                if not self.on_elicitation:
                    result = {"action": "cancel"}
                else:
                    callback_params = dict(params)
                    callback_params["_requestId"] = req_id
                    result = self.on_elicitation(callback_params)
            elif method == "fs/read_text_file":
                result = self._fs_read(params)
            elif method == "fs/write_text_file":
                result = self._fs_write(params)
            elif method == "terminal/create":
                result = self.terminals.create(params)
            elif method == "terminal/output":
                result = self.terminals.output(params)
            elif method == "terminal/wait_for_exit":
                result = self.terminals.wait_for_exit(params)
            elif method == "terminal/kill":
                result = self.terminals.kill(params)
            elif method == "terminal/release":
                result = self.terminals.release(params)
            else:
                raise RpcError(-32601, f"method not found: {method}")
            response = {"jsonrpc": "2.0", "id": req_id, "result": result if result is not None else {}}
        except RpcError as exc:
            err: dict[str, Any] = {"code": exc.code, "message": exc.message}
            if exc.data is not None:
                err["data"] = exc.data
            response = {"jsonrpc": "2.0", "id": req_id, "error": err}
        except Exception as exc:
            response = {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32000, "message": str(exc)}}
        try:
            self._write(response)
        except Exception:
            pass

    def _check_file_path(self, raw_path: str) -> str:
        if not raw_path:
            raise RpcError(-32602, "path is required")
        path = os.path.abspath(raw_path)
        if not _inside_root(path, self.cwd):
            raise RpcError(-32602, f"path is outside the session workspace: {path}")
        return path

    def _fs_read(self, params: dict[str, Any]) -> dict[str, Any]:
        path = self._check_file_path(str(params.get("path") or ""))
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            raise RpcError(-32000, f"failed to read file: {exc}") from exc
        line = params.get("line")
        limit = params.get("limit")
        if line or limit:
            rows = text.splitlines(keepends=True)
            start = max(0, int(line or 1) - 1)
            end = None if not limit else start + max(0, int(limit))
            text = "".join(rows[start:end])
        return {"content": text}

    def _fs_write(self, params: dict[str, Any]) -> dict[str, Any]:
        path = self._check_file_path(str(params.get("path") or ""))
        content = str(params.get("content") or "")
        try:
            p = Path(path)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content, encoding="utf-8")
        except OSError as exc:
            raise RpcError(-32000, f"failed to write file: {exc}") from exc
        return {}

    def _write(self, obj: dict[str, Any]) -> None:
        if not self.proc or not self.proc.stdin or self.proc.poll() is not None:
            raise AcpProcessError("ACP process is not running")
        with self._write_lock:
            self.proc.stdin.write(_json_line(obj))
            self.proc.stdin.flush()

    def _fail_all_pending(self, message: str) -> None:
        with self._pending_lock:
            items = list(self._pending.values())
            self._pending.clear()
        for event, slot in items:
            slot.update({"error": {"code": -32000, "message": message}})
            event.set()

    def request(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        self.start_process()
        with self._pending_lock:
            req_id = self._next_id
            self._next_id += 1
            event = threading.Event()
            slot: dict[str, Any] = {}
            self._pending[req_id] = (event, slot)
        try:
            self._write({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params or {}})
        except Exception:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise
        if not event.wait(timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            raise TimeoutError(f"ACP request timed out: {method}")
        if "error" in slot:
            err = slot.get("error") or {}
            raise RpcError(int(err.get("code") or -32000), str(err.get("message") or "ACP error"), err.get("data"))
        result = slot.get("result")
        return result if isinstance(result, dict) else {}

    def initialize(self) -> dict[str, Any]:
        params = {
            "protocolVersion": 1,
            "clientCapabilities": {
                "auth": {"terminal": False},
                "fs": {"readTextFile": True, "writeTextFile": True},
                "terminal": True,
                "elicitation": {"url": {}},
                "plan": {},
                "session": {"notices": {}, "compaction": {}, "configOptions": {"boolean": {}}},
            },
            "clientInfo": {"name": "flowops-agent-board", "title": "FlowOps Agent Board", "version": "1.0"},
        }
        self.init_result = self.request("initialize", params, timeout=20)
        version = int(self.init_result.get("protocolVersion") or 0)
        if version != 1:
            raise AcpProcessError(f"unsupported ACP protocol version: {version}")
        return self.init_result

    def new_session(self, timeout: float = 75) -> dict[str, Any]:
        return self.request("session/new", {"cwd": self.cwd, "mcpServers": []}, timeout=timeout)

    def load_session(self, session_id: str, timeout: float = 120) -> dict[str, Any]:
        return self.request(
            "session/load",
            {"sessionId": session_id, "cwd": self.cwd, "mcpServers": []},
            timeout=timeout,
        )

    def close_session(self, session_id: str, timeout: float = 8) -> dict[str, Any]:
        try:
            return self.request("session/close", {"sessionId": session_id}, timeout=timeout)
        except Exception:
            return {}

    def authenticate(self, method_id: str, timeout: float | None = None) -> dict[str, Any]:
        return self.request("authenticate", {"methodId": method_id}, timeout=timeout)

    def set_config_option(self, session_id: str, config_id: str, value: Any, timeout: float = 10) -> dict[str, Any]:
        return self.request(
            "session/set_config_option",
            {"sessionId": session_id, "configId": config_id, "value": value},
            timeout=timeout,
        )

    def prompt(self, session_id: str, text: str) -> dict[str, Any]:
        return self.request(
            "session/prompt",
            {"sessionId": session_id, "prompt": [{"type": "text", "text": text}]},
            timeout=None,
        )

    def cancel(self, session_id: str) -> None:
        self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})

    def close(self) -> None:
        self._intentional_close = True
        self._closed.set()
        try:
            if self.proc and self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=2)
            except Exception:
                try:
                    self.proc.terminate()
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=2)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
        self.terminals.close_all()
        self._fail_all_pending("ACP client closed")

    def alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def pid(self) -> int | None:
        return int(self.proc.pid) if self.proc and self.proc.poll() is None else None
