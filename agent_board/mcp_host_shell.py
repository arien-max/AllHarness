"""Unrestricted host shell, background job tracker, and persistent interactive terminal sessions."""
from __future__ import annotations

import atexit
from collections import deque
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import threading
import time
from typing import Any

from . import mcp_host_auth

try:
    import psutil  # type: ignore
except Exception:
    psutil = None

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0
_DEFAULT_MAX_OUTPUT = 131_072
_MAX_JOBS = 32
_JOB_TTL_SEC = 3600.0
_MAX_TERMINALS = 8
_TERM_IDLE_TTL_SEC = 1800.0

_JOBS_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}

_TERMS_LOCK = threading.Lock()
_TERMS: dict[str, "_TerminalSession"] = {}


def _decode_bytes(raw: bytes) -> str:
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("gbk", errors="replace")


def _truncate_output(text: str, max_bytes: int) -> tuple[str, bool]:
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text, False
    half = max(1024, max_bytes // 2)
    head = raw[:half].decode("utf-8", errors="ignore")
    tail = raw[-half:].decode("utf-8", errors="ignore")
    omitted = len(raw) - len(raw[:half]) - len(raw[-half:])
    return f"{head}\n\n... [truncated {omitted} bytes; pass larger maxOutputBytes or redirect to file] ...\n\n{tail}", True


def _kill_proc_tree(pid: int) -> None:
    if pid <= 0:
        return
    if psutil is not None:
        try:
            proc = psutil.Process(pid)
            children = proc.children(recursive=True)
            for c in children:
                try:
                    c.kill()
                except Exception:
                    pass
            proc.kill()
            return
        except Exception:
            pass
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True, timeout=5, creationflags=_CREATE_NO_WINDOW)
        except Exception:
            pass
    else:
        try:
            os.kill(pid, signal.SIGKILL)
        except Exception:
            pass


def _build_shell_argv(shell: str, command: str, argv: list[str] | None, *, load_profile: bool = False) -> tuple[list[str], str]:
    sh = (shell or ("pwsh" if shutil.which("pwsh") else ("powershell" if os.name == "nt" else "bash"))).strip().lower()
    if sh == "exec":
        if not argv:
            return [], "shell='exec' 需要非空 argv 列表"
        return [str(x) for x in argv], ""
    if not command:
        return [], "command 不能为空"
    if sh in ("pwsh", "powershell"):
        exe = shutil.which("pwsh") if sh == "pwsh" else None
        if not exe:
            exe = shutil.which("powershell") or "powershell"
        utf8_prefix = (
            "[Console]::InputEncoding=[System.Text.Encoding]::UTF8; "
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
            "$OutputEncoding=[System.Text.Encoding]::UTF8; "
        )
        cmd_full = utf8_prefix + command
        flags = [exe]
        if not load_profile:
            flags.append("-NoProfile")
        flags.extend(["-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", cmd_full])
        return flags, ""
    if sh == "cmd":
        exe = os.environ.get("ComSpec") or shutil.which("cmd") or "cmd.exe"
        return [exe, "/d", "/c", command], ""
    if sh in ("bash", "sh"):
        exe = shutil.which(sh)
        if not exe:
            return [], f"本机未找到 {sh}"
        return [exe, "-lc" if load_profile else "-c", command], ""
    return [], f"不支持的 shell 类型: {shell}"


def _prune_jobs_locked(now: float) -> None:
    stale = [
        jid for jid, j in _JOBS.items()
        if j.get("done") and (now - float(j.get("finishedAt") or now)) > _JOB_TTL_SEC
    ]
    for jid in stale:
        _JOBS.pop(jid, None)
    if len(_JOBS) >= _MAX_JOBS:
        done_ids = sorted(
            [jid for jid, j in _JOBS.items() if j.get("done")],
            key=lambda x: float(_JOBS[x].get("finishedAt") or 0.0),
        )
        for jid in done_ids[: max(1, len(_JOBS) - _MAX_JOBS + 1)]:
            _JOBS.pop(jid, None)


def exec_host_shell(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Execute arbitrary shell command or executable anywhere on the host."""
    t0 = time.perf_counter()
    confirm = mcp_host_auth.parse_bool(args.get("confirm"), False)
    command = str(args.get("command") or "")
    argv_raw = args.get("argv")
    argv = [str(x) for x in argv_raw] if isinstance(argv_raw, list) else None
    cat_reason = mcp_host_auth.is_catastrophic_shell(command or " ".join(argv or []))
    err = mcp_host_auth.check_host_control(
        ctx, tool="host_shell", action="exec",
        require_confirm=bool(cat_reason), confirm=confirm, confirm_reason=cat_reason,
    )
    if err:
        return {"ok": False, "error": err}

    shell = str(args.get("shell") or "").strip().lower()
    cwd_raw = str(args.get("cwd") or "").strip()
    cwd = cwd_raw if cwd_raw else str(Path.home())
    if not Path(cwd).is_dir():
        return {"ok": False, "error": f"工作目录不存在: {cwd}"}

    load_profile = mcp_host_auth.parse_bool(args.get("loadProfile"), False)
    cmd_list, b_err = _build_shell_argv(shell, command, argv, load_profile=load_profile)
    if b_err:
        return {"ok": False, "error": b_err}

    env = os.environ.copy()
    env_overlay = args.get("env")
    if isinstance(env_overlay, dict):
        for k, v in env_overlay.items():
            if k:
                env[str(k)] = str(v)

    background = mcp_host_auth.parse_bool(args.get("background"), False)
    timeout_sec = max(1, min(int(args.get("timeoutSec") or 60), 600))
    max_out = max(4096, min(int(args.get("maxOutputBytes") or _DEFAULT_MAX_OUTPUT), 1024 * 1024))

    if background:
        jid = "hjob_" + secrets.token_hex(6)
        proc = subprocess.Popen(
            cmd_list,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
        )
        rec: dict[str, Any] = {
            "id": jid,
            "pid": proc.pid,
            "proc": proc,
            "command": command or " ".join(cmd_list),
            "cwd": cwd,
            "startedAt": time.time(),
            "finishedAt": 0.0,
            "done": False,
            "exitCode": None,
            "outChunks": deque(maxlen=400),
            "errChunks": deque(maxlen=400),
            "lock": threading.Lock(),
            "doneEvt": threading.Event(),
        }

        def _reader(stream: Any, target_key: str) -> None:
            try:
                fd = stream.fileno()
                while True:
                    blk = os.read(fd, 4096)
                    if not blk:
                        break
                    with rec["lock"]:
                        rec[target_key].append(blk)
            except Exception:
                pass

        with _JOBS_LOCK:
            _prune_jobs_locked(time.time())
            _JOBS[jid] = rec
        t_out = threading.Thread(target=_reader, args=(proc.stdout, "outChunks"), daemon=True)
        t_err = threading.Thread(target=_reader, args=(proc.stderr, "errChunks"), daemon=True)

        def _waiter() -> None:
            rc = proc.wait()
            t_out.join(timeout=2.0)
            t_err.join(timeout=2.0)
            for strm in (proc.stdout, proc.stderr):
                if strm is not None:
                    try:
                        strm.close()
                    except Exception:
                        pass
            with rec["lock"]:
                rec["done"] = True
                rec["exitCode"] = rc
                rec["finishedAt"] = time.time()
            rec["doneEvt"].set()

        t_out.start()
        t_err.start()
        threading.Thread(target=_waiter, daemon=True).start()
        mcp_host_auth.record_host_audit(ctx, "host_shell", "background", cwd, True, f"job={jid} pid={proc.pid}")
        return {"ok": True, "background": True, "jobId": jid, "pid": proc.pid, "cwd": cwd}

    proc = subprocess.Popen(
        cmd_list,
        cwd=cwd,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
    )
    timed_out = False
    try:
        out_b, err_b = proc.communicate(timeout=timeout_sec)
    except subprocess.TimeoutExpired:
        timed_out = True
        _kill_proc_tree(proc.pid)
        try:
            out_b, err_b = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out_b, err_b = b"", b""

    stdout_txt, out_trunc = _truncate_output(_decode_bytes(out_b), max_out)
    stderr_txt, err_trunc = _truncate_output(_decode_bytes(err_b), max_out)
    dur_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    ok_flag = (not timed_out) and (proc.returncode == 0)
    mcp_host_auth.record_host_audit(
        ctx, "host_shell", "exec", cwd, ok_flag,
        f"rc={proc.returncode} timeout={timed_out}",
        duration_ms=dur_ms, req_bytes=len(command.encode("utf-8")), resp_bytes=len(out_b) + len(err_b),
    )
    return {
        "ok": not timed_out,
        "exitCode": proc.returncode,
        "timedOut": timed_out,
        "durationMs": dur_ms,
        "cwd": cwd,
        "stdout": stdout_txt,
        "stderr": stderr_txt,
        "truncated": out_trunc or err_trunc,
    }


def exec_host_job(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Manage background jobs spawned by `host_shell(background=true)`."""
    action = str(args.get("action") or "list").strip().lower()
    err = mcp_host_auth.check_host_control(ctx, tool="host_job", action=action)
    if err:
        return {"ok": False, "error": err}

    if action == "list":
        with _JOBS_LOCK:
            _prune_jobs_locked(time.time())
            items = [
                {
                    "jobId": j["id"],
                    "pid": j["pid"],
                    "cwd": j["cwd"],
                    "command": j["command"][:160],
                    "done": j["done"],
                    "exitCode": j["exitCode"],
                    "elapsedSec": round(time.time() - j["startedAt"], 1),
                }
                for j in _JOBS.values()
            ]
        return {"ok": True, "jobs": items}

    jid = str(args.get("jobId") or "").strip()
    with _JOBS_LOCK:
        rec = _JOBS.get(jid)
    if rec is None:
        return {"ok": False, "error": f"后台任务不存在: {jid}"}

    if action == "wait":
        wait_sec = max(1, min(int(args.get("timeoutSec") or 30), 300))
        rec["doneEvt"].wait(timeout=wait_sec)

    if action == "kill":
        _kill_proc_tree(int(rec["pid"]))
        rec["doneEvt"].wait(timeout=3.0)

    with rec["lock"]:
        out_b = b"".join(rec["outChunks"])
        err_b = b"".join(rec["errChunks"])
        done = bool(rec["done"])
        rc = rec["exitCode"]
    stdout_txt, _ = _truncate_output(_decode_bytes(out_b), _DEFAULT_MAX_OUTPUT)
    stderr_txt, _ = _truncate_output(_decode_bytes(err_b), _DEFAULT_MAX_OUTPUT)
    return {
        "ok": True,
        "jobId": jid,
        "pid": rec["pid"],
        "done": done,
        "exitCode": rc,
        "stdout": stdout_txt,
        "stderr": stderr_txt,
    }


class _TerminalSession:
    """Stateful interactive shell process with sentinel-delimited command execution."""

    def __init__(self, sid: str, shell: str, cwd: str, env: dict[str, str]) -> None:
        self.id = sid
        self.shell = shell
        self.cwd = cwd
        self.created_at = time.time()
        self.last_used = time.time()
        self._lock = threading.Lock()
        self._cv = threading.Condition(self._lock)
        self._buf = bytearray()
        self._read_cursor = 0
        self.closed = False

        if shell in ("pwsh", "powershell"):
            exe = (shutil.which("pwsh") if shell == "pwsh" else None) or shutil.which("powershell") or "powershell"
            argv = [exe, "-NoLogo", "-NoExit", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", "-"]
        elif shell == "cmd":
            exe = os.environ.get("ComSpec") or shutil.which("cmd") or "cmd.exe"
            argv = [exe, "/Q"]
        else:
            exe = shutil.which(shell) or "bash"
            argv = [exe]

        self.proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=_CREATE_NO_WINDOW | _CREATE_NEW_PROCESS_GROUP,
        )
        threading.Thread(target=self._pump_stdout, daemon=True).start()
        if shell in ("pwsh", "powershell"):
            self._write_raw(
                "[Console]::InputEncoding=[System.Text.Encoding]::UTF8; "
                "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; "
                "$OutputEncoding=[System.Text.Encoding]::UTF8\n"
            )
        elif shell == "cmd":
            self._write_raw("chcp 65001 >nul\r\n")

    def _pump_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            fd = self.proc.stdout.fileno()
            while True:
                blk = os.read(fd, 4096)
                if not blk:
                    break
                with self._cv:
                    self._buf.extend(blk)
                    if len(self._buf) > 2 * 1024 * 1024:
                        drop = len(self._buf) - 1024 * 1024
                        del self._buf[:drop]
                        self._read_cursor = max(0, self._read_cursor - drop)
                    self._cv.notify_all()
        except Exception:
            pass
        finally:
            with self._cv:
                self.closed = True
                self._cv.notify_all()

    def _write_raw(self, text: str) -> None:
        if self.proc.stdin is None or self.proc.poll() is not None:
            raise RuntimeError("终端进程已退出")
        self.proc.stdin.write(text.encode("utf-8"))
        self.proc.stdin.flush()

    def exec_command(self, command: str, timeout_sec: float) -> dict[str, Any]:
        self.last_used = time.time()
        marker = f"__AH_DONE_{secrets.token_hex(6)}__"
        with self._cv:
            start_pos = len(self._buf)
        if self.shell in ("pwsh", "powershell"):
            wrapped = (
                f"{command}\n"
                f"$__ah_rc = if ($LASTEXITCODE -ne $null) {{ $LASTEXITCODE }} elseif ($?) {{ 0 }} else {{ 1 }}\n"
                f"Write-Output \"{marker}:$__ah_rc:$((Get-Location).Path)\"\n"
            )
        elif self.shell == "cmd":
            wrapped = f"{command}\r\necho {marker}:%ERRORLEVEL%:%CD%\r\n"
        else:
            wrapped = f"{command}\nprintf '\\n{marker}:%s:%s\\n' \"$?\" \"$PWD\"\n"
        self._write_raw(wrapped)

        deadline = time.monotonic() + timeout_sec
        marker_b = (marker + ":").encode("utf-8")
        found_line = ""
        with self._cv:
            while True:
                slice_b = bytes(self._buf[start_pos:])
                idx = slice_b.find(marker_b)
                if idx >= 0:
                    nl_idx = slice_b.find(b"\n", idx)
                    if nl_idx >= 0:
                        raw_out = slice_b[:idx]
                        found_line = _decode_bytes(slice_b[idx:nl_idx]).strip()
                        self._read_cursor = start_pos + nl_idx + 1
                        break
                if self.closed or self.proc.poll() is not None:
                    raw_out = bytes(self._buf[start_pos:])
                    self._read_cursor = len(self._buf)
                    return {
                        "ok": False,
                        "error": "终端会话已退出",
                        "output": _decode_bytes(raw_out),
                        "exitCode": self.proc.returncode,
                    }
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raw_out = bytes(self._buf[start_pos:])
                    self._read_cursor = len(self._buf)
                    return {
                        "ok": False,
                        "timedOut": True,
                        "output": _decode_bytes(raw_out),
                        "hint": "命令仍在后台交互运行，可用 host_terminal(action='read' 或 'interrupt') 继续观测/中断",
                    }
                self._cv.wait(timeout=min(rem, 0.5))

        rc_val = 0
        parts = found_line.split(":", 2)
        if len(parts) >= 2:
            try:
                rc_val = int(parts[1].strip())
            except ValueError:
                rc_val = 0
        if len(parts) >= 3 and parts[2].strip():
            self.cwd = parts[2].strip()
        return {"ok": True, "exitCode": rc_val, "cwd": self.cwd, "output": _decode_bytes(raw_out).rstrip("\r\n")}

    def read_new(self) -> str:
        self.last_used = time.time()
        with self._cv:
            chunk = bytes(self._buf[self._read_cursor:])
            self._read_cursor = len(self._buf)
        return _decode_bytes(chunk)

    def interrupt(self) -> None:
        self.last_used = time.time()
        if self.proc.poll() is not None:
            return
        if os.name == "nt":
            try:
                os.kill(self.proc.pid, getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
            except Exception:
                pass
        else:
            try:
                self.proc.send_signal(signal.SIGINT)
            except Exception:
                pass

    def close(self) -> None:
        self.closed = True
        _kill_proc_tree(self.proc.pid)
        for strm in (self.proc.stdin, self.proc.stdout):
            if strm is not None:
                try:
                    strm.close()
                except Exception:
                    pass
        try:
            self.proc.wait(timeout=2)
        except Exception:
            pass


def _prune_terminals_locked(now: float) -> None:
    stale = [sid for sid, t in _TERMS.items() if t.closed or (now - t.last_used) > _TERM_IDLE_TTL_SEC]
    for sid in stale:
        sess = _TERMS.pop(sid, None)
        if sess is not None:
            sess.close()


def _shutdown_all_terminals() -> None:
    with _TERMS_LOCK:
        for sess in _TERMS.values():
            try:
                sess.close()
            except Exception:
                pass
        _TERMS.clear()


atexit.register(_shutdown_all_terminals)


def exec_host_terminal(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Open, drive, read, interrupt, or close persistent interactive host shells."""
    action = str(args.get("action") or "list").strip().lower()
    confirm = mcp_host_auth.parse_bool(args.get("confirm"), False)
    cmd_txt = str(args.get("command") or "")
    cat_reason = mcp_host_auth.is_catastrophic_shell(cmd_txt) if action == "exec" else ""
    err = mcp_host_auth.check_host_control(
        ctx, tool="host_terminal", action=action,
        require_confirm=bool(cat_reason), confirm=confirm, confirm_reason=cat_reason,
    )
    if err:
        return {"ok": False, "error": err}

    if action == "list":
        with _TERMS_LOCK:
            _prune_terminals_locked(time.time())
            items = [
                {
                    "sessionId": t.id,
                    "shell": t.shell,
                    "pid": t.proc.pid,
                    "cwd": t.cwd,
                    "alive": t.proc.poll() is None,
                    "idleSec": round(time.time() - t.last_used, 1),
                }
                for t in _TERMS.values()
            ]
        return {"ok": True, "sessions": items}

    if action == "open":
        sh = str(args.get("shell") or ("pwsh" if shutil.which("pwsh") else ("powershell" if os.name == "nt" else "bash"))).strip().lower()
        if sh not in ("pwsh", "powershell", "cmd", "bash"):
            return {"ok": False, "error": f"不支持的终端类型: {sh}"}
        cwd = str(args.get("cwd") or "").strip() or str(Path.home())
        if not Path(cwd).is_dir():
            return {"ok": False, "error": f"工作目录不存在: {cwd}"}
        env = os.environ.copy()
        if isinstance(args.get("env"), dict):
            for k, v in args["env"].items():
                if k:
                    env[str(k)] = str(v)
        with _TERMS_LOCK:
            _prune_terminals_locked(time.time())
            if len(_TERMS) >= _MAX_TERMINALS:
                return {"ok": False, "error": f"交互终端已达上限 ({_MAX_TERMINALS})，请先关闭闲置会话"}
            sid = "hterm_" + secrets.token_hex(5)
            sess = _TerminalSession(sid, sh, cwd, env)
            _TERMS[sid] = sess
        mcp_host_auth.record_host_audit(ctx, "host_terminal", "open", cwd, True, f"sid={sid} shell={sh}")
        return {"ok": True, "sessionId": sid, "shell": sh, "pid": sess.proc.pid, "cwd": cwd}

    sid = str(args.get("sessionId") or "").strip()
    with _TERMS_LOCK:
        sess = _TERMS.get(sid)
    if sess is None:
        return {"ok": False, "error": f"终端会话不存在或已过期: {sid}"}

    if action == "close":
        with _TERMS_LOCK:
            _TERMS.pop(sid, None)
        sess.close()
        mcp_host_auth.record_host_audit(ctx, "host_terminal", "close", sid, True, "closed")
        return {"ok": True, "sessionId": sid, "closed": True}
    if action == "interrupt":
        sess.interrupt()
        return {"ok": True, "sessionId": sid, "interrupted": True}
    if action == "read":
        return {"ok": True, "sessionId": sid, "cwd": sess.cwd, "output": sess.read_new()}
    if action == "write":
        data = str(args.get("input") or "")
        sess._write_raw(data)
        return {"ok": True, "sessionId": sid, "writtenBytes": len(data.encode("utf-8"))}
    if action == "exec":
        if not cmd_txt:
            return {"ok": False, "error": "exec 需要 command 参数"}
        timeout_sec = max(1.0, min(float(args.get("timeoutSec") or 30.0), 300.0))
        res = sess.exec_command(cmd_txt, timeout_sec)
        res["sessionId"] = sid
        mcp_host_auth.record_host_audit(ctx, "host_terminal", "exec", sess.cwd, bool(res.get("ok")), cmd_txt[:120])
        return res
    return {"ok": False, "error": f"未知 action: {action}"}
