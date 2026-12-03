"""Minimal Agent Client Protocol (ACP v1) client used by the board gateway.

The gateway is the ACP *client*: it launches a CLI agent process (for example
`devin acp`) and exposes the interactive session to the cockpit as a chat UI.
The implementation intentionally uses only the Python standard library because
maintenance-gateway must stay deployable without a frontend or pip install step.
"""
from __future__ import annotations

import codecs
from concurrent.futures import ThreadPoolExecutor
import json
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable

from .acp_config import kill_process_tree

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_INIT_TIMEOUT_SEC = float(os.environ.get("FLOWOPS_ACP_INIT_TIMEOUT") or 45.0)
_TERM_IDLE_TIMEOUT_SEC = float(os.environ.get("FLOWOPS_ACP_TERM_IDLE_TIMEOUT") or 240.0)


def _noninteractive_env(base_env: dict[str, str] | None = None, overlay: dict[str, str] | None = None) -> dict[str, str]:
    """注入非交互防卡死环境变量（屏蔽 git 弹窗/分页器/交互提示）。"""
    env = dict(base_env if base_env is not None else os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_PAGER"] = "cat"
    env["PAGER"] = "cat"
    env["LESS"] = "-FRX"
    env["GCM_INTERACTIVE"] = "never"
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("CI", "1")
    env.setdefault("NO_COLOR", "1")
    env.setdefault("TERM", "dumb")
    if overlay:
        env.update(overlay)
    return env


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

    def __init__(self, terminal_id: str, argv: list[str] | str, cwd: str, env: dict[str, str], output_limit: int, *, shell: bool = False, idle_timeout_sec: float = _TERM_IDLE_TIMEOUT_SEC):
        self.id = terminal_id
        self.argv = argv
        self.cwd = cwd
        self.output_limit = max(4096, int(output_limit or 262144))
        self.idle_timeout_sec = max(30.0, float(idle_timeout_sec or _TERM_IDLE_TIMEOUT_SEC))
        self.last_output_at = time.time()
        self._lock = threading.RLock()
        self._out = ""
        self._truncated = False
        self._released = False
        popen_kwargs: dict[str, Any] = {
            "cwd": cwd,
            "env": env,
            "shell": shell,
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
            self.last_output_at = time.time()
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
        finally:
            try:
                if self.proc.stdout:
                    self.proc.stdout.close()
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
        while True:
            code = self.proc.poll()
            if code is not None:
                return {"exitCode": int(code), "signal": None}
            with self._lock:
                released = self._released
                last_out = self.last_output_at
            if released:
                return {"exitCode": -1, "signal": "released"}
            if (time.time() - last_out) > self.idle_timeout_sec:
                self._append(f"\n[AllHarness: command exceeded {int(self.idle_timeout_sec)}s idle limit and was terminated]\n")
                self.kill()
                return {"exitCode": 124, "signal": "timeout"}
            try:
                code = self.proc.wait(timeout=0.25)
                return {"exitCode": int(code), "signal": None}
            except subprocess.TimeoutExpired:
                continue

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
        else:
            try:
                self.proc.terminate()
            except Exception:
                pass
        pid = self.proc.pid
        def _hard_kill() -> None:
            time.sleep(0.8)
            if self.proc.poll() is None:
                kill_process_tree(pid)
        threading.Thread(target=_hard_kill, daemon=True).start()

    def release(self) -> None:
        with self._lock:
            self._released = True
        self.kill()


_SHELL_SYNTAX_RE = re.compile(r"[\s|&><;^%$\"'`]")
_WIN_BUILTINS = frozenset({"pwd", "echo", "dir", "cd", "set", "type", "cls", "ver", "copy", "move", "del", "mkdir", "rmdir"})


class AcpTerminalManager:
    """Terminal factory rooted at one ACP session workspace."""

    _MAX_TERMINALS = 24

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

    def _build_argv(self, command: str, args: list[str], env: dict[str, str]) -> tuple[list[str] | str, bool]:
        has_sep = (os.sep in command) or ("/" in command)
        resolved = command if (has_sep and os.path.exists(command)) else shutil.which(command, path=env.get("PATH"))
        if not args and (
            resolved is None
            or _SHELL_SYNTAX_RE.search(command)
            or command.strip().lower() in _WIN_BUILTINS
        ):
            if os.name == "nt":
                if command.strip().lower() == "pwd":
                    return "cd", True
                return command, True
            return ["/bin/sh", "-c", command], False
        target = resolved or command
        if os.name == "nt":
            low = target.lower()
            if low.endswith((".cmd", ".bat")):
                return ["cmd.exe", "/d", "/c", target, *args], False
            if low.endswith(".ps1"):
                return ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", target, *args], False
        return [target, *args], False

    def _reap_finished_locked(self) -> None:
        if len(self._items) < self._MAX_TERMINALS:
            return
        finished = [tid for tid, h in self._items.items() if h.proc.poll() is not None]
        for tid in finished:
            self._items.pop(tid, None)

    def create(self, params: dict[str, Any]) -> dict[str, Any]:
        command = str(params.get("command") or "").strip()
        if not command:
            raise RpcError(-32602, "terminal/create requires command")
        args = [str(x) for x in (params.get("args") or [])]
        cwd = self._checked_cwd(str(params.get("cwd") or "") or self.root)
        env = _noninteractive_env()
        for item in params.get("env") or []:
            if isinstance(item, dict) and item.get("name"):
                env[str(item["name"])] = str(item.get("value") or "")
        argv, use_shell = self._build_argv(command, args, env)
        terminal_id = "term_" + uuid.uuid4().hex[:16]
        with self._lock:
            self._reap_finished_locked()
            if len(self._items) >= self._MAX_TERMINALS:
                raise RpcError(-32000, f"too many active terminals (limit {self._MAX_TERMINALS})")
        try:
            idle_limit = float(params.get("timeoutMs") or 0) / 1000.0 if params.get("timeoutMs") else _TERM_IDLE_TIMEOUT_SEC
            handle = TerminalHandle(
                terminal_id,
                argv,
                cwd,
                env,
                int(params.get("outputByteLimit") or 262144),
                shell=use_shell,
                idle_timeout_sec=idle_limit,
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
        self.extra_read_roots = [
            os.path.abspath(tempfile.gettempdir()),
            os.path.abspath(str(Path(__file__).resolve().parents[2] / "var" / "board" / "chat_files")),
        ]
        self._write_lock = threading.RLock()
        self._pending_lock = threading.RLock()
        self._pending: dict[Any, tuple[threading.Event, dict[str, Any]]] = {}
        self._next_id = 1
        self._closed = threading.Event()
        self._intentional_close = False
        self._reader_thread: threading.Thread | None = None
        self._stderr_thread: threading.Thread | None = None
        self._inbound_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix="acp-inbound")
        self._active_session_id = ""
        self.init_result: dict[str, Any] = {}

    def start_process(self) -> None:
        if self.proc and self.proc.poll() is None:
            return
        env = _noninteractive_env(overlay=self.env_overlay or None)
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
        finally:
            try:
                self.proc.stderr.close()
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
            try:
                self.proc.stdout.close()
            except Exception:
                pass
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
            try:
                self._inbound_pool.submit(self._answer_inbound_request, msg)
            except RuntimeError:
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

    def _check_file_path(self, raw_path: str, *, allow_extra_read: bool = False) -> str:
        if not raw_path:
            raise RpcError(-32602, "path is required")
        path = os.path.abspath(raw_path)
        if _inside_root(path, self.cwd):
            return path
        if allow_extra_read and any(_inside_root(path, r) for r in getattr(self, "extra_read_roots", ())):
            return path
        raise RpcError(-32602, f"path is outside the session workspace: {path}")

    def _fs_read(self, params: dict[str, Any]) -> dict[str, Any]:
        path = self._check_file_path(str(params.get("path") or ""), allow_extra_read=True)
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

    def force_abort_pending(self, message: str = "ACP request aborted") -> None:
        self._fail_all_pending(message)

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
        deadline = None if timeout is None else (time.time() + float(timeout))
        while True:
            step = 0.5 if deadline is None else max(0.05, min(0.5, deadline - time.time()))
            if event.wait(step):
                break
            if self._closed.is_set() or (self.proc is not None and self.proc.poll() is not None):
                with self._pending_lock:
                    self._pending.pop(req_id, None)
                if "error" in slot or "result" in slot:
                    break
                raise AcpProcessError(f"ACP process exited while waiting for {method}")
            if deadline is not None and time.time() >= deadline:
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
        self.init_result = self.request("initialize", params, timeout=_INIT_TIMEOUT_SEC)
        raw_ver = self.init_result.get("protocolVersion")
        try:
            version = int(str(raw_ver).split(".", 1)[0])
        except Exception:
            version = 0
        if version < 1:
            raise AcpProcessError(f"unsupported ACP protocol version: {raw_ver}")
        return self.init_result

    def new_session(self, timeout: float = 75) -> dict[str, Any]:
        res = self.request("session/new", {"cwd": self.cwd, "mcpServers": []}, timeout=timeout)
        if res.get("sessionId"):
            self._active_session_id = str(res["sessionId"])
        return res

    def load_session(self, session_id: str, timeout: float = 120) -> dict[str, Any]:
        res = self.request(
            "session/load",
            {"sessionId": session_id, "cwd": self.cwd, "mcpServers": []},
            timeout=timeout,
        )
        self._active_session_id = str(res.get("sessionId") or session_id or "")
        return res

    def resume_session(self, session_id: str, timeout: float = 120) -> dict[str, Any]:
        res = self.request(
            "session/resume",
            {"sessionId": session_id, "cwd": self.cwd, "mcpServers": []},
            timeout=timeout,
        )
        self._active_session_id = str(res.get("sessionId") or session_id or "")
        return res

    def set_mode(self, session_id: str, mode_id: str, timeout: float = 10) -> dict[str, Any]:
        return self.request(
            "session/set_mode",
            {"sessionId": session_id, "modeId": mode_id},
            timeout=timeout,
        )

    def close_session(self, session_id: str, timeout: float = 4.0, *, force: bool = False) -> dict[str, Any]:
        params: dict[str, Any] = {"sessionId": session_id}
        if force:
            params["_meta"] = {"cognition.ai/force": True}
        if session_id and session_id == self._active_session_id:
            self._active_session_id = ""
        try:
            return self.request("session/close", params, timeout=timeout)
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

    def prompt(self, session_id: str, text: str, blocks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        prompt: list[dict[str, Any]] = [{"type": "text", "text": text}]
        for block in blocks or []:
            if isinstance(block, dict) and block.get("type"):
                prompt.append(block)
        return self.request(
            "session/prompt",
            {"sessionId": session_id, "prompt": prompt},
            timeout=None,
        )

    def cancel(self, session_id: str) -> None:
        self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": session_id}})

    def close(self) -> None:
        self._intentional_close = True
        sid = self._active_session_id
        self._active_session_id = ""
        if sid and self.alive():
            try:
                self.close_session(sid, timeout=0.6)
            except Exception:
                pass
        self._closed.set()
        try:
            if self.proc and self.proc.stdin:
                self.proc.stdin.close()
        except Exception:
            pass
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.wait(timeout=0.6)
            except Exception:
                try:
                    self.proc.terminate()
                except Exception:
                    pass
                try:
                    self.proc.wait(timeout=0.6)
                except Exception:
                    kill_process_tree(self.proc.pid)
                    try:
                        self.proc.wait(timeout=0.5)
                    except Exception:
                        pass
        for stream_name in ("stdout", "stderr"):
            try:
                stream = getattr(self.proc, stream_name, None) if self.proc else None
                if stream:
                    stream.close()
            except Exception:
                pass
        self.terminals.close_all()
        self._fail_all_pending("ACP client closed")
        try:
            self._inbound_pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass

    def alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def pid(self) -> int | None:
        return int(self.proc.pid) if self.proc and self.proc.poll() is None else None
