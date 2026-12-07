"""Wait-state probes, shell command runner, project readiness monitor, and template interpolation."""
from __future__ import annotations

from collections import deque
import os
from pathlib import Path
import re
import socket
import subprocess
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.request

from .chat_chain_store import redact_text

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_TAIL_MAX_LINES = 120
_TAIL_MAX_CHARS = 12000
_TEMPLATE_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.-]+)\s*\}\}")


def _clip_tail(lines: list[str] | deque[str] | str) -> str:
    if isinstance(lines, str):
        raw_lines = lines.splitlines()[-_TAIL_MAX_LINES:]
    else:
        raw_lines = list(lines)[-_TAIL_MAX_LINES:]
    joined = "\n".join(raw_lines)
    if len(joined) > _TAIL_MAX_CHARS:
        joined = joined[-_TAIL_MAX_CHARS:]
    return redact_text(joined)


def _terminate_process_tree(proc: subprocess.Popen[Any]) -> None:
    if proc.poll() is not None:
        return
    pid = proc.pid
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=6,
                creationflags=_CREATE_NO_WINDOW,
            )
            return
        except Exception:
            pass
    try:
        proc.terminate()
        proc.wait(timeout=2.0)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def _make_result(
    ok: bool,
    summary: str,
    *,
    exit_code: int | None = None,
    stdout: str = "",
    stderr: str = "",
    tail: str = "",
    url: str = "",
    http_status: int | None = None,
    duration_ms: int = 0,
    attempts: int = 1,
    error: str = "",
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "ok": bool(ok),
        "summary": redact_text(summary)[:600],
        "exitCode": exit_code,
        "stdout": redact_text(stdout)[-_TAIL_MAX_CHARS:],
        "stderr": redact_text(stderr)[-_TAIL_MAX_CHARS:],
        "tail": redact_text(tail)[-_TAIL_MAX_CHARS:],
        "url": str(url or ""),
        "httpStatus": http_status,
        "durationMs": max(0, int(duration_ms)),
        "attempts": max(0, int(attempts)),
        "error": redact_text(error)[:1200],
        "extra": dict(extra or {}),
    }


def exec_shell_command(
    step: dict[str, Any],
    ctx: dict[str, Any],
    *,
    cancel_event: threading.Event,
    on_progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    cfg = step.get("config") or {}
    command = str(cfg.get("command") or "").strip()
    if not command:
        return _make_result(False, "未提供要执行的命令", error="command 不能为空")

    raw_cwd = str(cfg.get("cwd") or ctx.get("cwd") or ".").strip() or "."
    cwd_path = Path(raw_cwd)
    if not cwd_path.is_dir():
        return _make_result(False, f"工作目录不存在: {raw_cwd}", error=f"工作目录不存在: {raw_cwd}")

    timeout_sec = max(5.0, min(7200.0, float(cfg.get("timeoutSec") or 300)))
    raw_expect = cfg.get("expectExitCode", 0)
    expect_code: int | None = None if raw_expect in (None, "", "*") else int(raw_expect)
    expect_regex = str(cfg.get("expectRegex") or "").strip()

    started = time.monotonic()
    out_ring: deque[str] = deque(maxlen=_TAIL_MAX_LINES)
    err_ring: deque[str] = deque(maxlen=_TAIL_MAX_LINES)
    merged_ring: deque[str] = deque(maxlen=_TAIL_MAX_LINES)
    ring_lock = threading.Lock()
    line_count = [0]

    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    env.setdefault("PYTHONUTF8", "1")

    popen_kw: dict[str, Any] = {
        "shell": True,
        "cwd": str(cwd_path),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "env": env,
    }
    if os.name == "nt":
        popen_kw["creationflags"] = _CREATE_NO_WINDOW

    try:
        proc = subprocess.Popen(command, **popen_kw)
    except Exception as exc:
        return _make_result(False, f"启动命令失败: {exc}", error=str(exc))

    def _drain(pipe: Any, target: deque[str]) -> None:
        if pipe is None:
            return
        try:
            while True:
                raw = pipe.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                with ring_lock:
                    target.append(line)
                    merged_ring.append(line)
                    line_count[0] += 1
        except Exception:
            pass
        finally:
            try:
                pipe.close()
            except Exception:
                pass

    t_out = threading.Thread(target=_drain, args=(proc.stdout, out_ring), daemon=True)
    t_err = threading.Thread(target=_drain, args=(proc.stderr, err_ring), daemon=True)
    t_out.start()
    t_err.start()

    last_report = 0.0
    timed_out = False
    cancelled = False

    while proc.poll() is None:
        elapsed = time.monotonic() - started
        if cancel_event.is_set():
            cancelled = True
            _terminate_process_tree(proc)
            break
        if elapsed >= timeout_sec:
            timed_out = True
            _terminate_process_tree(proc)
            break
        if (elapsed - last_report) >= 0.5 or last_report == 0.0:
            last_report = elapsed
            with ring_lock:
                tail_str = _clip_tail(merged_ring)
                cnt = line_count[0]
            on_progress({
                "phase": "waiting_command",
                "pid": proc.pid,
                "command": command[:240],
                "cwd": str(cwd_path),
                "elapsedSec": int(elapsed),
                "timeoutSec": int(timeout_sec),
                "lineCount": cnt,
                "tail": tail_str,
            })
        cancel_event.wait(0.15)

    t_out.join(timeout=1.5)
    t_err.join(timeout=1.5)
    rc = proc.poll()
    duration_ms = int((time.monotonic() - started) * 1000)
    with ring_lock:
        stdout_str = _clip_tail(out_ring)
        stderr_str = _clip_tail(err_ring)
        tail_str = _clip_tail(merged_ring)

    if cancelled:
        return _make_result(
            False,
            "命令执行已取消",
            exit_code=rc,
            stdout=stdout_str,
            stderr=stderr_str,
            tail=tail_str,
            duration_ms=duration_ms,
            error="用户取消或跳过当前命令",
        )
    if timed_out:
        return _make_result(
            False,
            f"命令执行超时（>{int(timeout_sec)}s）",
            exit_code=rc,
            stdout=stdout_str,
            stderr=stderr_str,
            tail=tail_str,
            duration_ms=duration_ms,
            error=f"命令在 {int(timeout_sec)}s 内未退出，已强杀进程树",
        )

    code_ok = (expect_code is None) or (rc == expect_code)
    regex_ok = True
    if expect_regex:
        try:
            regex_ok = bool(re.search(expect_regex, tail_str or stdout_str or stderr_str, re.MULTILINE))
        except re.error as exc:
            return _make_result(
                False,
                f"expectRegex 正则无效: {exc}",
                exit_code=rc,
                stdout=stdout_str,
                stderr=stderr_str,
                tail=tail_str,
                duration_ms=duration_ms,
                error=str(exc),
            )

    ok = bool(code_ok and regex_ok)
    if ok:
        summary = f"命令执行完成（exitCode={rc}, {duration_ms}ms）"
        err_msg = ""
    elif not code_ok:
        summary = f"命令退出码 {rc}（期望 {expect_code}）"
        err_msg = summary + (f"\n{tail_str[-400:]}" if tail_str else "")
    else:
        summary = f"命令输出未匹配正则 {expect_regex}"
        err_msg = summary
    return _make_result(
        ok,
        summary,
        exit_code=rc,
        stdout=stdout_str,
        stderr=stderr_str,
        tail=tail_str,
        duration_ms=duration_ms,
        error=err_msg,
    )


def _match_http_status(code: int, expect: str) -> bool:
    spec = str(expect or "200").strip().lower()
    if not spec or spec == "*":
        return 100 <= code < 600
    for part in spec.split(","):
        tok = part.strip()
        if not tok:
            continue
        if tok == "2xx" and 200 <= code < 300:
            return True
        if tok == "3xx" and 300 <= code < 400:
            return True
        if tok.isdigit() and int(tok) == code:
            return True
    return False


def wait_http_probe(
    step: dict[str, Any],
    ctx: dict[str, Any],
    *,
    cancel_event: threading.Event,
    on_progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    del ctx
    cfg = step.get("config") or {}
    url = str(cfg.get("url") or "").strip()
    if not url or not url.lower().startswith(("http://", "https://")):
        return _make_result(False, "HTTP 探活 URL 无效", error="url 必须以 http:// 或 https:// 开头")

    method = str(cfg.get("method") or "GET").strip().upper() or "GET"
    expect_status = str(cfg.get("expectStatus") or "200").strip()
    expect_regex = str(cfg.get("expectBodyRegex") or "").strip()
    req_headers = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
    interval_sec = max(0.2, min(60.0, float(cfg.get("intervalSec") or 2.0)))
    timeout_sec = max(1.0, min(7200.0, float(cfg.get("timeoutSec") or 300)))
    required_streak = max(1, min(10, int(cfg.get("successThreshold") or 1)))

    started = time.monotonic()
    attempts = 0
    streak = 0
    last_status: int | None = None
    last_err = ""
    last_tail = ""

    while not cancel_event.is_set():
        elapsed = time.monotonic() - started
        if elapsed >= timeout_sec:
            return _make_result(
                False,
                f"HTTP 探活超时（{url}）",
                url=url,
                http_status=last_status,
                tail=last_tail,
                duration_ms=int(elapsed * 1000),
                attempts=attempts,
                error=last_err or f"在 {int(timeout_sec)}s 内未就绪",
            )
        attempts += 1
        t0 = time.monotonic()
        ok_once = False
        req_timeout = min(8.0, max(1.0, timeout_sec - elapsed))
        try:
            req = urllib.request.Request(url, method=method)
            for hk, hv in req_headers.items():
                req.add_header(str(hk), str(hv))
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                last_status = int(getattr(resp, "status", 200) or 200)
                body = resp.read(16384).decode("utf-8", errors="replace")
                last_tail = _clip_tail(body)
                ok_once = _match_http_status(last_status, expect_status)
                if ok_once and expect_regex:
                    ok_once = bool(re.search(expect_regex, body))
                last_err = "" if ok_once else f"HTTP {last_status} 未满足期望条件"
        except urllib.error.HTTPError as exc:
            last_status = int(exc.code)
            try:
                body = exc.read(8192).decode("utf-8", errors="replace")
                last_tail = _clip_tail(body)
            except Exception:
                body = ""
            ok_once = _match_http_status(last_status, expect_status)
            if ok_once and expect_regex:
                ok_once = bool(re.search(expect_regex, body))
            last_err = "" if ok_once else f"HTTP {last_status}"
        except Exception as exc:
            last_status = None
            last_err = str(exc)

        latency_ms = int((time.monotonic() - t0) * 1000)
        streak = (streak + 1) if ok_once else 0
        elapsed = time.monotonic() - started

        on_progress({
            "phase": "waiting_probe",
            "probeType": "http",
            "url": url,
            "httpStatus": last_status,
            "latencyMs": latency_ms,
            "attempts": attempts,
            "healthyStreak": streak,
            "requiredStreak": required_streak,
            "elapsedSec": int(elapsed),
            "timeoutSec": int(timeout_sec),
            "tail": last_tail or last_err,
        })

        if streak >= required_streak:
            return _make_result(
                True,
                f"HTTP 探活就绪（{url} -> HTTP {last_status}, 尝试 {attempts} 次）",
                url=url,
                http_status=last_status,
                tail=last_tail,
                duration_ms=int(elapsed * 1000),
                attempts=attempts,
            )
        cancel_event.wait(min(interval_sec, max(0.1, timeout_sec - elapsed)))

    return _make_result(
        False,
        "HTTP 探活已取消",
        url=url,
        http_status=last_status,
        duration_ms=int((time.monotonic() - started) * 1000),
        attempts=attempts,
        error="用户取消或跳过",
    )


def wait_port_probe(
    step: dict[str, Any],
    ctx: dict[str, Any],
    *,
    cancel_event: threading.Event,
    on_progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    del ctx
    cfg = step.get("config") or {}
    host = str(cfg.get("host") or "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = int(cfg.get("port") or 0)
    except (TypeError, ValueError):
        port = 0
    if not (1 <= port <= 65535):
        return _make_result(False, "端口号无效", error="port 必须在 1..65535 之间")

    expect_state = str(cfg.get("expectState") or "open").strip().lower()
    if expect_state not in ("open", "closed"):
        expect_state = "open"
    interval_sec = max(0.2, min(60.0, float(cfg.get("intervalSec") or 1.5)))
    timeout_sec = max(1.0, min(7200.0, float(cfg.get("timeoutSec") or 180)))
    required_streak = max(1, min(10, int(cfg.get("successThreshold") or 1)))

    started = time.monotonic()
    attempts = 0
    streak = 0
    is_open = False

    while not cancel_event.is_set():
        elapsed = time.monotonic() - started
        if elapsed >= timeout_sec:
            return _make_result(
                False,
                f"端口 {host}:{port} 等待 {expect_state} 超时",
                duration_ms=int(elapsed * 1000),
                attempts=attempts,
                error=f"在 {int(timeout_sec)}s 内端口未达到 {expect_state}",
            )
        attempts += 1
        try:
            with socket.create_connection((host, port), timeout=1.5):
                is_open = True
        except OSError:
            is_open = False

        matched = (is_open and expect_state == "open") or ((not is_open) and expect_state == "closed")
        streak = (streak + 1) if matched else 0
        elapsed = time.monotonic() - started

        on_progress({
            "phase": "waiting_probe",
            "probeType": "port",
            "host": host,
            "port": port,
            "expectState": expect_state,
            "isOpen": is_open,
            "attempts": attempts,
            "healthyStreak": streak,
            "requiredStreak": required_streak,
            "elapsedSec": int(elapsed),
            "timeoutSec": int(timeout_sec),
        })

        if streak >= required_streak:
            return _make_result(
                True,
                f"端口 {host}:{port} 已{('开始监听' if expect_state == 'open' else '关闭释放')}（尝试 {attempts} 次）",
                duration_ms=int(elapsed * 1000),
                attempts=attempts,
                extra={"host": host, "port": port, "isOpen": is_open},
            )
        cancel_event.wait(min(interval_sec, max(0.1, timeout_sec - elapsed)))

    return _make_result(
        False,
        "端口等待已取消",
        duration_ms=int((time.monotonic() - started) * 1000),
        attempts=attempts,
        error="用户取消或跳过",
    )


def wait_file_signal(
    step: dict[str, Any],
    ctx: dict[str, Any],
    *,
    cancel_event: threading.Event,
    on_progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    cfg = step.get("config") or {}
    raw_path = str(cfg.get("path") or "").strip()
    if not raw_path:
        return _make_result(False, "监听文件路径不能为空", error="path 不能为空")

    p = Path(raw_path)
    if not p.is_absolute():
        p = Path(str(ctx.get("cwd") or ".")) / p

    mode = str(cfg.get("mode") or "exists").strip().lower()
    if mode not in ("exists", "regex", "mtime_changed"):
        mode = "exists"
    pattern = str(cfg.get("pattern") or "").strip()
    if mode == "regex" and not pattern:
        return _make_result(False, "正则模式必须提供 pattern", error="mode=regex 时 pattern 不能为空")

    interval_sec = max(0.2, min(60.0, float(cfg.get("intervalSec") or 1.5)))
    timeout_sec = max(1.0, min(7200.0, float(cfg.get("timeoutSec") or 300)))
    baseline_mtime = p.stat().st_mtime_ns if (mode == "mtime_changed" and p.exists()) else None

    started = time.monotonic()
    attempts = 0
    tail_str = ""

    while not cancel_event.is_set():
        elapsed = time.monotonic() - started
        if elapsed >= timeout_sec:
            return _make_result(
                False,
                f"文件/日志信号等待超时: {p}",
                tail=tail_str,
                duration_ms=int(elapsed * 1000),
                attempts=attempts,
                error=f"在 {int(timeout_sec)}s 内未命中 {mode}",
            )
        attempts += 1
        matched = False
        if p.exists():
            if mode == "exists":
                matched = True
            elif mode == "mtime_changed":
                cur_m = p.stat().st_mtime_ns
                matched = baseline_mtime is None or cur_m != baseline_mtime
            elif mode == "regex" and p.is_file():
                try:
                    raw = p.read_text(encoding="utf-8", errors="replace")[-32768:]
                    tail_str = _clip_tail(raw)
                    matched = bool(re.search(pattern, raw, re.MULTILINE))
                except OSError:
                    matched = False

        elapsed = time.monotonic() - started
        on_progress({
            "phase": "waiting_probe",
            "probeType": "file",
            "path": str(p),
            "mode": mode,
            "pattern": pattern,
            "matched": matched,
            "attempts": attempts,
            "elapsedSec": int(elapsed),
            "timeoutSec": int(timeout_sec),
            "tail": tail_str,
        })

        if matched:
            return _make_result(
                True,
                f"文件信号已命中（{p.name} · {mode}）",
                tail=tail_str,
                duration_ms=int(elapsed * 1000),
                attempts=attempts,
                extra={"path": str(p), "mode": mode},
            )
        cancel_event.wait(min(interval_sec, max(0.1, timeout_sec - elapsed)))

    return _make_result(
        False,
        "文件监听已取消",
        tail=tail_str,
        duration_ms=int((time.monotonic() - started) * 1000),
        attempts=attempts,
        error="用户取消或跳过",
    )


def wait_timer_delay(
    step: dict[str, Any],
    ctx: dict[str, Any],
    *,
    cancel_event: threading.Event,
    on_progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    del ctx
    cfg = step.get("config") or {}
    delay_sec = max(0.1, min(86400.0, float(cfg.get("delaySec") or 10)))
    reason = str(cfg.get("reason") or "").strip()
    started = time.monotonic()
    last_tick = -1.0

    while not cancel_event.is_set():
        elapsed = time.monotonic() - started
        rem = max(0.0, delay_sec - elapsed)
        if elapsed >= delay_sec:
            return _make_result(
                True,
                f"定时等待完成（{round(delay_sec, 1)}s）",
                duration_ms=int(elapsed * 1000),
                extra={"delaySec": delay_sec, "reason": reason},
            )
        if last_tick < 0 or (elapsed - last_tick) >= 0.8:
            last_tick = elapsed
            on_progress({
                "phase": "waiting_timer",
                "elapsedSec": int(elapsed),
                "targetSec": int(delay_sec),
                "remainingSec": int(rem + 0.9),
                "reason": reason,
            })
        cancel_event.wait(min(0.25, rem))

    return _make_result(
        False,
        "定时等待已取消",
        duration_ms=int((time.monotonic() - started) * 1000),
        error="用户取消或跳过",
    )


def wait_project_ready(
    step: dict[str, Any],
    ctx: dict[str, Any],
    *,
    cancel_event: threading.Event,
    on_progress: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    cfg = step.get("config") or {}
    board = ctx.get("board")
    proj_key = str(cfg.get("projectKey") or ctx.get("projectKey") or "").strip()
    action = str(cfg.get("action") or "monitor").strip().lower()
    if action not in ("monitor", "start", "restart", "deploy"):
        action = "monitor"
    health_url = str(cfg.get("healthUrl") or "").strip()
    port_override = int(cfg.get("port") or 0) if str(cfg.get("port") or "").isdigit() else 0
    interval_sec = max(0.3, min(30.0, float(cfg.get("intervalSec") or 2.0)))
    timeout_sec = max(1.0, min(7200.0, float(cfg.get("timeoutSec") or 300)))
    required_streak = max(1, min(10, int(cfg.get("successThreshold") or 1)))

    managed = ctx.get("managed")
    if managed is None:
        try:
            from deploy_queue import get_managed_manager
            managed = get_managed_manager(board=board)
        except Exception:
            managed = None

    if not proj_key and not health_url and port_override <= 0:
        return _make_result(False, "未指定目标项目或健康检查地址", error="请指定 projectKey、healthUrl 或 port")

    started = time.monotonic()
    action_note = ""
    if action in ("start", "restart", "deploy"):
        if managed is None or not proj_key:
            return _make_result(False, "托管发布管理器不可用或未指定项目", error="无法执行项目启停/部署动作")
        try:
            if action == "start":
                res = managed.start_project(proj_key, actor=str(ctx.get("actor") or "chain"))
            elif action == "restart":
                res = managed.restart_project(proj_key, actor=str(ctx.get("actor") or "chain"))
            else:
                res = managed.trigger(proj_key, actor=str(ctx.get("actor") or "chain"), reason="chat-chain")
            if isinstance(res, dict) and res.get("ok") is False:
                return _make_result(False, f"项目 {action} 触发失败: {res.get('error')}", error=str(res.get("error") or ""))
            action_note = f"已触发 {action}"
        except Exception as exc:
            return _make_result(False, f"项目 {action} 异常: {exc}", error=str(exc))

    attempts = 0
    streak = 0
    last_url = health_url
    last_http: int | None = None
    last_tail = action_note

    while not cancel_event.is_set():
        elapsed = time.monotonic() - started
        if elapsed >= timeout_sec:
            return _make_result(
                False,
                f"等待项目 {proj_key or last_url} 就绪超时",
                url=last_url,
                http_status=last_http,
                tail=last_tail,
                duration_ms=int(elapsed * 1000),
                attempts=attempts,
                error=f"在 {int(timeout_sec)}s 内项目未达到 healthy",
            )
        attempts += 1
        deploy_status = ""
        deploy_stage = ""
        healthy_now = False

        if managed is not None and proj_key:
            try:
                snap = managed.runtime_snapshot(proj_key, force=True) or {}
                item = snap.get("project") if isinstance(snap.get("project"), dict) else snap
                if isinstance(item, dict):
                    last_url = last_url or str(item.get("healthUrl") or item.get("url") or "")
                    if item.get("httpStatus") is not None:
                        last_http = int(item["httpStatus"])
                    running_flag = bool(item.get("running"))
                    healthy_flag = item.get("healthy")
                    if running_flag and (healthy_flag is True or (healthy_flag is None and not health_url and port_override <= 0)):
                        healthy_now = True
                op_st = managed.operator_status(proj_key) if hasattr(managed, "operator_status") else {}
                cur_run = (op_st or {}).get("currentRun") if isinstance(op_st, dict) else None
                if isinstance(cur_run, dict):
                    deploy_status = str(cur_run.get("status") or "")
                    for stg in cur_run.get("stages") or []:
                        if stg.get("status") == "running":
                            deploy_stage = str(stg.get("label") or stg.get("name") or "")
                            break
                    if deploy_status in ("queued", "running"):
                        healthy_now = False
            except Exception as exc:
                last_tail = f"runtime_snapshot 探测异常: {exc}"

        if health_url:
            try:
                req = urllib.request.Request(health_url, method="GET")
                with urllib.request.urlopen(req, timeout=4.0) as resp:
                    last_http = int(getattr(resp, "status", 200) or 200)
                    healthy_now = 200 <= last_http < 400
                    last_tail = f"GET {health_url} -> {last_http}"
            except urllib.error.HTTPError as exc:
                last_http = int(exc.code)
                healthy_now = False
                last_tail = f"GET {health_url} -> HTTP {last_http}"
            except Exception as exc:
                last_http = None
                healthy_now = False
                last_tail = f"GET {health_url} -> {exc}"
        elif port_override > 0 and not healthy_now:
            try:
                with socket.create_connection(("127.0.0.1", port_override), timeout=1.5):
                    healthy_now = True
                    last_tail = f"127.0.0.1:{port_override} open"
            except OSError:
                healthy_now = False
                last_tail = f"127.0.0.1:{port_override} closed"

        streak = (streak + 1) if healthy_now else 0
        elapsed = time.monotonic() - started
        on_progress({
            "phase": "waiting_project",
            "projectKey": proj_key,
            "action": action,
            "url": last_url,
            "httpStatus": last_http,
            "deployStatus": deploy_status,
            "deployStage": deploy_stage,
            "healthyStreak": streak,
            "requiredStreak": required_streak,
            "attempts": attempts,
            "elapsedSec": int(elapsed),
            "timeoutSec": int(timeout_sec),
            "tail": last_tail,
        })

        if streak >= required_streak:
            return _make_result(
                True,
                f"项目 {proj_key or last_url} 已启动并健康就绪（尝试 {attempts} 次）",
                url=last_url,
                http_status=last_http,
                tail=last_tail,
                duration_ms=int(elapsed * 1000),
                attempts=attempts,
                extra={"projectKey": proj_key, "action": action},
            )
        cancel_event.wait(min(interval_sec, max(0.1, timeout_sec - elapsed)))

    return _make_result(
        False,
        "项目启动等待已取消",
        url=last_url,
        http_status=last_http,
        duration_ms=int((time.monotonic() - started) * 1000),
        attempts=attempts,
        error="用户取消或跳过",
    )


def _lookup_var(path: str, ctx: dict[str, Any]) -> Any:
    parts = [p for p in str(path or "").split(".") if p]
    if not parts:
        return None
    if parts[0] == "prev":
        cur: Any = ctx.get("prev") or {}
        parts = parts[1:]
    elif parts[0] == "steps" and len(parts) >= 2:
        steps_map = ctx.get("stepsByKey") or {}
        cur = steps_map.get(parts[1]) or {}
        parts = parts[2:]
    elif parts[0] == "chat":
        cur = ctx.get("chat") or {}
        parts = parts[1:]
    elif parts[0] == "project":
        cur = {"key": ctx.get("projectKey") or ""}
        parts = parts[1:]
    else:
        return None

    for key in parts:
        if isinstance(cur, dict) and key in cur:
            cur = cur[key]
        else:
            return None
    return cur


def render_template(text: str, ctx: dict[str, Any]) -> str:
    raw = str(text or "")
    if "{{" not in raw:
        return raw

    def _repl(match: re.Match[str]) -> str:
        val = _lookup_var(match.group(1), ctx)
        if val is None:
            return ""
        if isinstance(val, (dict, list)):
            return str(val)
        return str(val)

    return _TEMPLATE_VAR_RE.sub(_repl, raw)


def build_auto_context_prefix(prev_step: dict[str, Any] | None) -> str:
    if not isinstance(prev_step, dict):
        return ""
    if str(prev_step.get("kind") or "") == "ai_turn":
        return ""
    out = prev_step.get("output") if isinstance(prev_step.get("output"), dict) else {}
    cfg = prev_step.get("config") if isinstance(prev_step.get("config"), dict) else {}
    title = str(prev_step.get("title") or prev_step.get("kind") or "前序步骤")
    lines = [
        f"### 链路前序步骤结果（{title} · {prev_step.get('status') or 'succeeded'}）",
    ]
    if out.get("summary"):
        lines.append(f"- 摘要: {out['summary']}")
    if cfg.get("command"):
        lines.append(f"- 命令: `{cfg['command']}`")
    if out.get("url") or cfg.get("url"):
        lines.append(f"- 地址: `{out.get('url') or cfg.get('url')}`")
    if out.get("exitCode") is not None:
        lines.append(f"- 退出码: `{out['exitCode']}`")
    if out.get("httpStatus") is not None:
        lines.append(f"- HTTP 状态: `{out['httpStatus']}`")
    extra = out.get("extra") if isinstance(out.get("extra"), dict) else {}
    if extra.get("joinMode") or extra.get("waitMode"):
        lines.append(f"- 汇合模式: `{extra.get('joinMode') or extra.get('waitMode')}`")
    if extra.get("dispatchIds"):
        lines.append(f"- 子 Agent 派发 ID: `{', '.join(str(x) for x in extra['dispatchIds'])}`")
    if out.get("durationMs"):
        lines.append(f"- 耗时: `{out['durationMs']} ms`")
    tail = str(out.get("tail") or out.get("stdout") or out.get("stderr") or "").strip()
    if tail:
        lines.append("```text\n" + tail[-4000:] + "\n```")
    return "\n".join(lines)
