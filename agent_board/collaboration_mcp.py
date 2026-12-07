"""多Agent协作 · MCP 服务器注册中心、本机客户端自动发现与多协议客户端（Built-in / Streamable HTTP / SSE / stdio）。

设计原则：
1. 纯 Python 标准库实现，零新增第三方依赖，适配 Windows/macOS/Linux。
2. 网关自身内置 `allharness-gateway`（零网络开销进程内直连 119 工具），同时支持任意外部 MCP Server。
3. 凭据字段（headers / env）落盘 0600 私有文件，对前端一律脱敏回显，编辑留空/脱敏值时保留原凭据。
4. stdio 连接池复用进程并带空闲回收与退出清理，避免每次调用反复冷启动或僵尸进程泄漏。
"""
from __future__ import annotations

import atexit
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import queue
import re
import shutil
import ssl
import subprocess
import threading
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

from . import security
from .session_discovery import _redact_secrets

BUILTIN_SERVER_ID = "allharness-gateway"
MCP_PROTOCOL_VERSION = "2025-03-26"
MAX_EXTERNAL_SERVERS = 60
TOOL_CACHE_TTL_SEC = 180.0
STDIO_IDLE_TTL_SEC = 300.0
MAX_MCP_RESULT_CHARS = 18000

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SENSITIVE_KEY_RE = re.compile(r"(token|secret|key|auth|pass|cookie|credential|bearer|private)", re.IGNORECASE)


def _slug_id(raw: str) -> str:
    clean = re.sub(r"[^a-z0-9_-]+", "-", str(raw or "").strip().lower()).strip("-_")
    return clean[:48] or f"mcp-{int(time.time())}"


def _mask_secret(value: str) -> str:
    s = str(value or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return s[:2] + "••••"
    return s[:4] + "••••" + s[-4:]


def _is_masked(value: str) -> bool:
    s = str(value or "").strip()
    return "••••" in s or "***" in s


def _sanitize_kv_map(raw: dict[str, Any] | None, *, include_secrets: bool = False) -> dict[str, str]:
    out: dict[str, str] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        key = str(k or "").strip()[:120]
        if not key:
            continue
        val = str(v if v is not None else "").strip()[:2000]
        if include_secrets:
            out[key] = val
        elif _SENSITIVE_KEY_RE.search(key) or len(val) > 24 and re.search(r"[A-Za-z0-9_-]{20,}", val):
            out[key] = _mask_secret(val) if val else ""
        else:
            out[key] = _redact_secrets(val)
    return out


def _merge_secret_map(old_map: dict[str, str], new_map: dict[str, Any] | None) -> dict[str, str]:
    if new_map is None:
        return dict(old_map or {})
    if not isinstance(new_map, dict):
        return {}
    merged: dict[str, str] = {}
    for k, v in new_map.items():
        key = str(k or "").strip()[:120]
        if not key:
            continue
        val = str(v if v is not None else "").strip()[:2000]
        if (not val or _is_masked(val)) and key in (old_map or {}):
            merged[key] = old_map[key]
        else:
            merged[key] = val
    return merged


def _is_self_gateway_mcp(entry: dict[str, Any]) -> bool:
    """避免把指向本机 AllHarness Gateway 自身的配置再次作为外部 MCP 挂载，防止无限递归。"""
    url = str(entry.get("url") or "").lower()
    if "/_board/mcp" in url:
        return True
    cmd = str(entry.get("command") or "").lower()
    args_joined = " ".join(str(x) for x in (entry.get("args") or [])).lower()
    if "mcp_stdio_proxy.py" in args_joined or "mcp_server.py" in args_joined or "mcp_stdio_proxy" in cmd:
        return True
    return False


def _loads_json_lenient(raw_text: str) -> Any:
    """解析标准 JSON 或含 // / /* */ 注释与尾逗号的 JSONC（VS Code / Cursor / Trae）。"""
    try:
        return json.loads(raw_text)
    except json.JSONDecodeError:
        pass
    out: list[str] = []
    i = 0
    n = len(raw_text)
    in_str = False
    esc = False
    while i < n:
        ch = raw_text[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if ch == "/" and i + 1 < n:
            nxt = raw_text[i + 1]
            if nxt == "/":
                j = raw_text.find("\n", i + 2)
                i = n if j < 0 else j
                continue
            if nxt == "*":
                j = raw_text.find("*/", i + 2)
                i = n if j < 0 else j + 2
                continue
        out.append(ch)
        i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    return json.loads(cleaned)


def _hydrated_host_env() -> dict[str, str]:
    try:
        from . import cli_setup
        return cli_setup.hydrated_env()
    except Exception:
        return dict(os.environ)


_ENV_PLACEHOLDER_RE = re.compile(r"\$\{(?:env:)?([A-Za-z_][A-Za-z0-9_]*)\}")


def _expand_env_placeholders(val: str, host_env: dict[str, str]) -> str:
    if "${" not in val:
        return val
    return _ENV_PLACEHOLDER_RE.sub(lambda m: host_env.get(m.group(1), m.group(0)), val)


def _extract_entry_config(cfg: dict[str, Any], host_env: dict[str, str]) -> dict[str, Any]:
    """从各客户端异构配置中统一提取 url/command/args 及全部明文密钥（headers/env/bearer/env_vars）。"""
    raw_url = str(cfg.get("url") or cfg.get("httpUrl") or cfg.get("serverUrl") or cfg.get("wsUrl") or "").strip()
    url = _expand_env_placeholders(raw_url, host_env) if raw_url else ""

    raw_cmd = cfg.get("command")
    raw_args = cfg.get("args") or []
    cmd = ""
    args: list[str] = []
    if isinstance(raw_cmd, list):
        parts = [str(x) for x in raw_cmd if x is not None and str(x) != ""]
        cmd = parts[0] if parts else ""
        args = parts[1:] + ([str(x) for x in raw_args] if isinstance(raw_args, list) else [])
    elif isinstance(raw_cmd, str):
        cmd = raw_cmd.strip()
        if isinstance(raw_args, str):
            args = [x for x in raw_args.splitlines() if x.strip()]
        elif isinstance(raw_args, list):
            args = [str(x) for x in raw_args]
    args = [_expand_env_placeholders(a, host_env) for a in args]

    headers: dict[str, str] = {}
    for hk in ("headers", "http_headers"):
        hmap = cfg.get(hk)
        if isinstance(hmap, dict):
            for k, v in hmap.items():
                ks = str(k or "").strip()
                if ks and v is not None:
                    headers[ks] = _expand_env_placeholders(str(v), host_env)
    eh_map = cfg.get("env_http_headers")
    if isinstance(eh_map, dict):
        for hname, env_var in eh_map.items():
            hs = str(hname or "").strip()
            ev = str(env_var or "").strip()
            if hs and ev and host_env.get(ev):
                headers[hs] = str(host_env[ev])
    bearer_var = str(cfg.get("bearer_token_env_var") or "").strip()
    if bearer_var and host_env.get(bearer_var) and "Authorization" not in headers:
        headers["Authorization"] = f"Bearer {host_env[bearer_var]}"

    env: dict[str, str] = {}
    for ek in ("env", "environment"):
        emap = cfg.get(ek)
        if isinstance(emap, dict):
            for k, v in emap.items():
                ks = str(k or "").strip()
                if ks and v is not None:
                    env[ks] = _expand_env_placeholders(str(v), host_env)
    env_vars = cfg.get("env_vars")
    if isinstance(env_vars, list):
        for ev_name in env_vars:
            ks = str(ev_name or "").strip()
            if ks and ks not in env and host_env.get(ks):
                env[ks] = str(host_env[ks])

    raw_type = str(cfg.get("type") or cfg.get("transport") or "").strip().lower()
    if raw_type in ("websocket", "wss") or url.lower().startswith(("ws://", "wss://")):
        transport = "ws"
    elif cmd and not url:
        transport = "stdio"
    elif raw_type == "sse" or "/sse" in url.lower():
        transport = "sse"
    else:
        transport = "http"

    secret_keys = sorted(set(list(headers.keys()) + list(env.keys())))
    return {
        "transport": transport,
        "url": url,
        "command": cmd,
        "args": args,
        "cwd": _expand_env_placeholders(str(cfg.get("cwd") or "").strip(), host_env),
        "headers": headers,
        "env": env,
        "secretKeys": secret_keys,
        "hasSecrets": bool(secret_keys),
    }


_STDIO_NOISE_RE = re.compile(
    r"(proactor_events\.py|base_events\.py|Event loop is closed|Exception ignored in:|_ProactorBasePipeTransport)",
    re.IGNORECASE,
)
_STDIO_ERR_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)|SyntaxError|ImportError|ModuleNotFoundError|FileNotFoundError|AttributeError|TypeError|ValueError|RuntimeError|OSError):\s*.+"
)


def _summarize_stdio_stderr(lines: list[str]) -> str:
    """过滤 Windows 退出期 asyncio 噪音，优先提取真实根因异常与业务源码定位。"""
    cleaned = [ln.strip() for ln in (lines or []) if str(ln or "").strip()]
    if not cleaned:
        return ""
    non_noise = [ln for ln in cleaned if not _STDIO_NOISE_RE.search(ln)]
    pool = non_noise or cleaned
    for idx in range(len(pool) - 1, -1, -1):
        if _STDIO_ERR_RE.match(pool[idx]):
            parts = []
            # 向前找最近一条非标准库 File "..." 定位
            for j in range(idx - 1, max(-1, idx - 6), -1):
                if 'File "' in pool[j] and "\\Lib\\" not in pool[j] and "/lib/python" not in pool[j]:
                    parts.append(pool[j].lstrip("| "))
                    break
            parts.append(pool[idx].lstrip("| "))
            return " | ".join(parts)[:380]
    return " | ".join(pool[-4:])[:380]


def _ssl_context() -> ssl.SSLContext:
    return ssl.create_default_context()


def _parse_sse_json_events(raw_text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    data_lines: list[str] = []
    for line in (raw_text or "").splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        elif not line.strip() and data_lines:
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


def _extract_mcp_result_text(result: Any) -> tuple[str, bool]:
    """将标准 MCP tools/call result 转换为可读文本与 is_error 标记。"""
    if not isinstance(result, dict):
        return _redact_secrets(str(result or "")), False
    is_err = bool(result.get("isError"))
    if isinstance(result.get("structuredContent"), dict) and not result.get("content"):
        txt = json.dumps(result["structuredContent"], ensure_ascii=False)
        return _redact_secrets(txt)[:MAX_MCP_RESULT_CHARS], is_err
    parts: list[str] = []
    content = result.get("content")
    if isinstance(content, list):
        for blk in content:
            if not isinstance(blk, dict):
                parts.append(str(blk))
                continue
            btype = str(blk.get("type") or "text").lower()
            if btype == "text":
                parts.append(str(blk.get("text") or ""))
            elif btype == "image":
                mime = str(blk.get("mimeType") or "image/png")
                parts.append(f"[MCP 图片输出: {mime}, {len(str(blk.get('data') or ''))} base64 chars]")
            elif btype == "resource":
                res = blk.get("resource") if isinstance(blk.get("resource"), dict) else {}
                uri = str(res.get("uri") or "")
                txt = str(res.get("text") or "")
                parts.append(f"[Resource {uri}]\n{txt}" if txt else f"[Resource {uri}]")
            else:
                parts.append(json.dumps(blk, ensure_ascii=False))
    elif content is not None:
        parts.append(str(content))
    else:
        parts.append(json.dumps(result, ensure_ascii=False))
    joined = _redact_secrets("\n".join(p for p in parts if p).strip())
    if len(joined) > MAX_MCP_RESULT_CHARS:
        joined = joined[: MAX_MCP_RESULT_CHARS - 80] + "\n…（MCP 工具返回已按预算截断）"
    return joined or "{}", is_err


class _HttpMcpClient:
    """Streamable HTTP MCP 客户端（兼容 2025-11-25 / 2025-03-26 JSON 与 SSE 响应）。"""

    def __init__(self, server: dict[str, Any]):
        self.url = str(server.get("url") or "").strip()
        self.headers = dict(server.get("headers") or {})
        self.timeout_sec = max(5, min(300, int(server.get("timeoutSec") or 45)))
        self.session_id = ""
        self._req_id = 0

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def _post(self, payload: dict[str, Any], *, timeout_sec: float | None = None, expect_response: bool = True) -> dict[str, Any]:
        if not self.url:
            raise ValueError("HTTP MCP 服务器缺少 URL")
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "User-Agent": "AllHarness-Collab-MCP/1.0",
        }
        for k, v in self.headers.items():
            if k and v is not None:
                hdrs[str(k)] = str(v)
        if self.session_id:
            hdrs["Mcp-Session-Id"] = self.session_id
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.url, data=data, headers=hdrs, method="POST")
        timeout = float(timeout_sec or self.timeout_sec)
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
                sid = resp.headers.get("Mcp-Session-Id") or resp.headers.get("mcp-session-id")
                if sid:
                    self.session_id = str(sid).strip()
                if not expect_response or resp.status == 202:
                    return {}
                ctype = str(resp.headers.get("Content-Type") or "").lower()
                raw = resp.read().decode("utf-8", errors="replace").strip()
                if not raw:
                    return {}
                if "text/event-stream" in ctype or raw.startswith("event:") or raw.startswith("data:"):
                    events = _parse_sse_json_events(raw)
                    req_id = payload.get("id")
                    for ev in reversed(events):
                        if req_id is not None and ev.get("id") == req_id:
                            return ev
                    return events[-1] if events else {}
                parsed = json.loads(raw)
                return parsed if isinstance(parsed, dict) else {"result": parsed}
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8", errors="replace")[:400]
            except Exception:
                pass
            raise RuntimeError(f"MCP HTTP {exc.code}: {err_body or exc.reason}") from exc
        except Exception as exc:
            raise RuntimeError(f"MCP HTTP 请求失败: {exc}") from exc

    def rpc(self, method: str, params: dict[str, Any] | None = None, *, timeout_sec: float | None = None) -> dict[str, Any]:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": self._next_id(), "method": method}
        if params is not None:
            payload["params"] = params
        resp = self._post(payload, timeout_sec=timeout_sec, expect_response=True)
        if isinstance(resp, dict) and resp.get("error"):
            err = resp["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"MCP 错误 ({method}): {msg}")
        res = resp.get("result") if isinstance(resp, dict) else resp
        return res if isinstance(res, dict) else {"value": res}

    def initialize(self, *, timeout_sec: float | None = None) -> dict[str, Any]:
        init = self.rpc(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "allharness-collaboration", "version": "1.0.0"},
            },
            timeout_sec=timeout_sec,
        )
        try:
            self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout_sec=5.0, expect_response=False)
        except Exception:
            pass
        return init


class _SseMcpClient:
    """Legacy HTTP+SSE MCP 客户端（2024-11-05 协议：GET SSE 获取 endpoint，POST 发 JSON-RPC）。"""

    def __init__(self, server: dict[str, Any]):
        self.url = str(server.get("url") or "").strip()
        self.headers = dict(server.get("headers") or {})
        self.timeout_sec = max(5, min(300, int(server.get("timeoutSec") or 45)))

    def execute_session(self, ops: list[tuple[str, dict[str, Any] | None]], *, timeout_sec: float | None = None) -> list[dict[str, Any]]:
        if not self.url:
            raise ValueError("SSE MCP 服务器缺少 URL")
        timeout = float(timeout_sec or self.timeout_sec)
        hdrs = {"Accept": "text/event-stream", "User-Agent": "AllHarness-Collab-MCP/1.0"}
        for k, v in self.headers.items():
            if k and v is not None:
                hdrs[str(k)] = str(v)

        endpoint_ready = threading.Event()
        endpoint_holder: dict[str, str] = {"url": "", "error": ""}
        msg_queue: queue.Queue[dict[str, Any]] = queue.Queue()
        stop_flag = threading.Event()
        resp_holder: list[Any] = []

        def _reader():
            try:
                req = urllib.request.Request(self.url, headers=hdrs, method="GET")
                resp = urllib.request.urlopen(req, timeout=timeout, context=_ssl_context())
                resp_holder.append(resp)
                event_type = "message"
                data_lines: list[str] = []
                while not stop_flag.is_set():
                    raw_line = resp.readline()
                    if not raw_line:
                        break
                    line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    if line.startswith("event:"):
                        event_type = line[6:].strip() or "message"
                    elif line.startswith("data:"):
                        data_lines.append(line[5:].lstrip())
                    elif not line:
                        if data_lines:
                            blob = "\n".join(data_lines).strip()
                            data_lines = []
                            if event_type == "endpoint":
                                endpoint_holder["url"] = urllib.parse.urljoin(self.url, blob)
                                endpoint_ready.set()
                            else:
                                try:
                                    obj = json.loads(blob)
                                    if isinstance(obj, dict):
                                        msg_queue.put(obj)
                                except Exception:
                                    pass
                        event_type = "message"
            except Exception as exc:
                endpoint_holder["error"] = str(exc)
                endpoint_ready.set()

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        try:
            if not endpoint_ready.wait(min(15.0, timeout)):
                raise RuntimeError("等待 SSE MCP endpoint 超时")
            if endpoint_holder["error"] or not endpoint_holder["url"]:
                raise RuntimeError(f"连接 SSE MCP 失败: {endpoint_holder['error'] or '未收到 endpoint 事件'}")
            post_url = endpoint_holder["url"]
            post_hdrs = {"Content-Type": "application/json", "User-Agent": "AllHarness-Collab-MCP/1.0"}
            for k, v in self.headers.items():
                if k and v is not None:
                    post_hdrs[str(k)] = str(v)

            req_id = 0

            def _rpc(method: str, params: dict[str, Any] | None, notify_only: bool = False) -> dict[str, Any]:
                nonlocal req_id
                payload: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
                if not notify_only:
                    req_id += 1
                    payload["id"] = req_id
                if params is not None:
                    payload["params"] = params
                req = urllib.request.Request(post_url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"), headers=post_hdrs, method="POST")
                with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as presp:
                    pbody = presp.read().decode("utf-8", errors="replace").strip()
                if notify_only:
                    return {}
                if pbody:
                    try:
                        direct = json.loads(pbody)
                        if isinstance(direct, dict) and direct.get("id") == req_id:
                            if direct.get("error"):
                                raise RuntimeError(f"MCP SSE 错误 ({method}): {direct['error']}")
                            return direct.get("result") if isinstance(direct.get("result"), dict) else {"value": direct.get("result")}
                    except json.JSONDecodeError:
                        pass
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    rem = max(0.05, deadline - time.monotonic())
                    try:
                        ev = msg_queue.get(timeout=min(0.5, rem))
                    except queue.Empty:
                        if endpoint_holder["error"]:
                            raise RuntimeError(f"SSE 连接中断: {endpoint_holder['error']}")
                        continue
                    if ev.get("id") == req_id:
                        if ev.get("error"):
                            err = ev["error"]
                            msg = err.get("message") if isinstance(err, dict) else str(err)
                            raise RuntimeError(f"MCP SSE 错误 ({method}): {msg}")
                        res = ev.get("result")
                        return res if isinstance(res, dict) else {"value": res}
                raise RuntimeError(f"等待 MCP SSE 响应超时 ({method})")

            _rpc(
                "initialize",
                {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "allharness-collaboration", "version": "1.0.0"},
                },
            )
            try:
                _rpc("notifications/initialized", None, notify_only=True)
            except Exception:
                pass
            results: list[dict[str, Any]] = []
            for method, params in ops:
                results.append(_rpc(method, params))
            return results
        finally:
            stop_flag.set()
            for r in resp_holder:
                try:
                    r.close()
                except Exception:
                    pass


class _StdioMcpConnection:
    """长驻 stdio MCP 子进程连接（线程安全，支持空闲回收与自动重连）。"""

    def __init__(self, server: dict[str, Any]):
        self.server = dict(server)
        self.config_sig = json.dumps(
            {k: server.get(k) for k in ("command", "args", "env", "cwd")},
            sort_keys=True,
            ensure_ascii=False,
        )
        self._lock = threading.RLock()
        self._pending_lock = threading.Lock()
        self._proc: subprocess.Popen | None = None
        self._pending: dict[int, tuple[threading.Event, dict[str, Any]]] = {}
        self._stderr_tail: deque[str] = deque(maxlen=60)
        self._req_id = 0
        self._initialized = False
        self.last_used = time.monotonic()
        self.server_info: dict[str, Any] = {}

    def _alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def close(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
            self._initialized = False
        with self._pending_lock:
            for ev, slot in list(self._pending.values()):
                slot["error"] = "MCP stdio 连接已关闭"
                ev.set()
            self._pending.clear()
        if proc is not None:
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                try:
                    if stream:
                        stream.close()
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

    def _ensure_started(self, timeout_sec: float = 25.0) -> None:
        if self._alive() and self._initialized:
            return
        self.close()
        command = str(self.server.get("command") or "").strip()
        if not command:
            raise ValueError("stdio MCP 服务器缺少 command")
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

        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_CREATE_NO_WINDOW,
        )
        self._proc = proc
        self._stderr_tail.clear()

        def _dispatch_stdio_line(raw_json_str: str) -> None:
            try:
                msg = json.loads(raw_json_str)
            except Exception:
                return
            if not isinstance(msg, dict):
                return
            rid = msg.get("id")
            if rid is not None:
                with self._pending_lock:
                    entry = self._pending.get(int(rid)) if str(rid).isdigit() else self._pending.get(rid)
                if entry is not None:
                    ev, slot = entry
                    slot["message"] = msg
                    ev.set()

        def _read_stdout():
            try:
                assert proc.stdout is not None
                while True:
                    raw_line = proc.stdout.readline()
                    if not raw_line:
                        break
                    # 兼容 LSP Content-Length 帧与逐行 NDJSON 两种 stdio MCP 协议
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
                            _dispatch_stdio_line(body_bytes.decode("utf-8", errors="replace"))
                        continue
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line:
                        _dispatch_stdio_line(line)
            finally:
                with self._pending_lock:
                    for ev, slot in list(self._pending.values()):
                        if "message" not in slot:
                            slot["error"] = "MCP stdio 进程意外退出"
                        ev.set()

        def _read_stderr():
            try:
                assert proc.stderr is not None
                for raw_line in proc.stderr:
                    line = raw_line.decode("utf-8", errors="replace").rstrip()
                    if line:
                        self._stderr_tail.append(_redact_secrets(line[:300]))
            except Exception:
                pass

        threading.Thread(target=_read_stdout, daemon=True, name="collab-mcp-stdout").start()
        threading.Thread(target=_read_stderr, daemon=True, name="collab-mcp-stderr").start()

        init = self._rpc_locked(
            "initialize",
            {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "allharness-collaboration", "version": "1.0.0"},
            },
            timeout_sec=min(25.0, timeout_sec),
        )
        self.server_info = init.get("serverInfo") if isinstance(init.get("serverInfo"), dict) else {}
        self._send_locked({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self._initialized = True

    def _send_locked(self, obj: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise RuntimeError("MCP stdio 进程未运行")
        line = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        proc.stdin.write(line)
        proc.stdin.flush()

    def _rpc_locked(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_sec: float = 45.0,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        self._req_id += 1
        rid = self._req_id
        ev = threading.Event()
        slot: dict[str, Any] = {}
        with self._pending_lock:
            self._pending[rid] = (ev, slot)
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            self._send_locked(payload)
        except Exception:
            with self._pending_lock:
                self._pending.pop(rid, None)
            raise
        deadline = time.monotonic() + max(1.0, float(timeout_sec))
        try:
            while not ev.is_set():
                if cancel_event is not None and cancel_event.is_set():
                    raise RuntimeError("MCP stdio 调用已取消")
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise RuntimeError(f"MCP stdio 调用超时 ({method}, {int(timeout_sec)}s)")
                ev.wait(min(0.25, rem))
        finally:
            with self._pending_lock:
                self._pending.pop(rid, None)
        if slot.get("error"):
            tail = _summarize_stdio_stderr(list(self._stderr_tail))
            raise RuntimeError(f"{slot['error']}" + (f" ({tail})" if tail else ""))
        msg = slot.get("message") or {}
        if msg.get("error"):
            err = msg["error"]
            emsg = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"MCP 错误 ({method}): {emsg}")
        res = msg.get("result")
        return res if isinstance(res, dict) else {"value": res}

    def rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_sec: float = 45.0,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self.last_used = time.monotonic()
            self._ensure_started(timeout_sec=timeout_sec)
            try:
                return self._rpc_locked(method, params, timeout_sec=timeout_sec, cancel_event=cancel_event)
            except Exception:
                if not self._alive():
                    self._initialized = False
                raise


class CollabMcpRegistry:
    """多Agent协作 MCP 服务器持久化注册表、连接池与本机客户端自动发现。"""

    def __init__(self, board_dir: Path | str):
        self.dir = Path(board_dir)
        self.path = self.dir / "collab-mcp-servers.json"
        self._lock = threading.RLock()
        self._mtime_ns = -1
        self._servers: dict[str, dict[str, Any]] = {}
        self._tool_cache: dict[str, dict[str, Any]] = {}
        self._stdio_pool: dict[str, _StdioMcpConnection] = {}

    def _stat_mtime_ns(self) -> int:
        try:
            return self.path.stat().st_mtime_ns
        except OSError:
            return -1

    def _load_locked(self) -> None:
        mtime = self._stat_mtime_ns()
        if mtime == self._mtime_ns:
            return
        if mtime < 0:
            self._servers = {}
            self._mtime_ns = -1
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            items = raw.get("servers") if isinstance(raw, dict) else (raw if isinstance(raw, list) else [])
            loaded: dict[str, dict[str, Any]] = {}
            for row in items or []:
                if not isinstance(row, dict):
                    continue
                sid = str(row.get("id") or "").strip()
                if not sid or sid == BUILTIN_SERVER_ID:
                    continue
                loaded[sid] = row
            self._servers = loaded
        except Exception:
            self._servers = {}
        self._mtime_ns = mtime

    def _save_locked(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"version": 1, "servers": list(self._servers.values())}, ensure_ascii=False, indent=2) + "\n"
        security.write_private_text(self.path, payload, encoding="utf-8")
        self._mtime_ns = self._stat_mtime_ns()

    def _public_server(self, row: dict[str, Any], *, include_secrets: bool = False) -> dict[str, Any]:
        sid = str(row.get("id") or "")
        cached = self._tool_cache.get(sid) or {}
        out = {
            "id": sid,
            "name": str(row.get("name") or sid),
            "description": str(row.get("description") or ""),
            "transport": str(row.get("transport") or "http"),
            "url": str(row.get("url") or ""),
            "command": str(row.get("command") or ""),
            "args": [str(a) for a in (row.get("args") or [])],
            "cwd": str(row.get("cwd") or ""),
            "headers": _sanitize_kv_map(row.get("headers"), include_secrets=include_secrets),
            "env": _sanitize_kv_map(row.get("env"), include_secrets=include_secrets),
            "enabled": row.get("enabled", True) is not False,
            "autoAttach": row.get("autoAttach", True) is not False,
            "allowWrite": row.get("allowWrite", True) is not False,
            "timeoutSec": max(5, min(300, int(row.get("timeoutSec") or 45))),
            "exposeInGateway": bool(row.get("exposeInGateway", False)),
            "exposeRemote": bool(row.get("exposeRemote", False)),
            "gatewayAlias": str(row.get("gatewayAlias") or ""),
            "exposedTools": [str(x) for x in (row.get("exposedTools") or []) if str(x).strip()],
            "blockedTools": [str(x) for x in (row.get("blockedTools") or []) if str(x).strip()],
            "exposeResources": row.get("exposeResources", True) is not False,
            "exposePrompts": row.get("exposePrompts", True) is not False,
            "keepWarm": row.get("keepWarm", True) is not False,
            "maxConcurrency": max(1, min(32, int(row.get("maxConcurrency") or 8))),
            "healthCheckSec": max(10, min(300, int(row.get("healthCheckSec") or 30))),
            "source": str(row.get("source") or "manual"),
            "protocolVersion": str(row.get("protocolVersion") or ""),
            "serverInfo": row.get("serverInfo") if isinstance(row.get("serverInfo"), dict) else {},
            "adaptSteps": list(row.get("adaptSteps") or [])[:12],
            "builtin": False,
            "updatedAt": str(row.get("updatedAt") or ""),
            "toolCount": len(cached.get("tools") or []),
            "tools": [
                {
                    "name": t.get("name", ""),
                    "description": str(t.get("description") or "")[:240],
                    "inputSchema": t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {"type": "object", "properties": {}},
                    "annotations": t.get("annotations") if isinstance(t.get("annotations"), dict) else {},
                }
                for t in (cached.get("tools") or [])[:120]
            ],
            "probeStatus": str(cached.get("status") or ("idle" if row.get("enabled", True) else "disabled")),
            "probeError": str(cached.get("error") or ""),
            "probeStderr": list(cached.get("stderr") or [])[:14],
            "probeLatencyMs": int(cached.get("latencyMs") or 0),
            "probedAt": float(cached.get("at") or 0),
        }
        return out

    @staticmethod
    def builtin_server_entry() -> dict[str, Any]:
        from . import mcp_catalog
        tools = mcp_catalog.TOOLS
        return {
            "id": BUILTIN_SERVER_ID,
            "name": "AllHarness 网关内置 MCP",
            "description": "进程内零开销直连网关全量工具（文件读写/Git/符号重构/代码检查/任务板/知识库/网页观测/量化门禁/全部 Skills）",
            "transport": "builtin",
            "url": "/_board/mcp",
            "command": "",
            "args": [],
            "cwd": "",
            "headers": {},
            "env": {},
            "enabled": True,
            "autoAttach": True,
            "allowWrite": True,
            "timeoutSec": 90,
            "source": "builtin",
            "builtin": True,
            "toolCount": len(tools),
            "tools": [
                {
                    "name": t.name,
                    "description": str(t.description or "")[:240],
                    "inputSchema": t.schema if isinstance(t.schema, dict) else {"type": "object", "properties": {}},
                    "annotations": {"readOnlyHint": not bool(getattr(t, "writes", False))},
                }
                for t in tools[:120]
            ],
            "toolsets": list(mcp_catalog.ALL_TOOLSETS),
            "probeStatus": "online",
            "probeError": "",
            "probeLatencyMs": 0,
        }

    def list_servers(self, *, include_builtin: bool = True, include_secrets: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            self._load_locked()
            out: list[dict[str, Any]] = []
            if include_builtin:
                out.append(self.builtin_server_entry())
            for sid in sorted(self._servers.keys()):
                out.append(self._public_server(self._servers[sid], include_secrets=include_secrets))
            return out

    def get_server(self, server_id: str, *, include_secrets: bool = False) -> dict[str, Any] | None:
        sid = str(server_id or "").strip()
        if sid == BUILTIN_SERVER_ID:
            return self.builtin_server_entry()
        with self._lock:
            self._load_locked()
            row = self._servers.get(sid)
            return self._public_server(row, include_secrets=include_secrets) if row else None

    def save_server(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ValueError("MCP 服务器配置必须为 JSON 对象")
        raw_id = str(payload.get("id") or "").strip()
        name = str(payload.get("name") or raw_id or "").strip()[:80]
        if not name:
            raise ValueError("MCP 服务器名称必填")
        sid = _slug_id(raw_id or name)
        if sid == BUILTIN_SERVER_ID:
            raise ValueError("内置网关 MCP 服务器不可覆盖，请使用其他名称")
        transport = str(payload.get("transport") or payload.get("type") or "").strip().lower()
        url = str(payload.get("url") or payload.get("httpUrl") or payload.get("serverUrl") or payload.get("wsUrl") or "").strip()
        raw_cmd = payload.get("command")
        raw_args = payload.get("args") or []
        if isinstance(raw_cmd, list):
            parts = [str(x) for x in raw_cmd if x is not None and str(x) != ""]
            command = parts[0] if parts else ""
            args = parts[1:] + ([str(x) for x in raw_args] if isinstance(raw_args, list) else [])
        else:
            command = str(raw_cmd or "").strip()
            if isinstance(raw_args, str):
                args = [x for x in raw_args.splitlines() if x.strip()]
            elif isinstance(raw_args, list):
                args = [str(x) for x in raw_args][:64]
            else:
                raise ValueError("args 必须为字符串数组")

        if transport in ("streamable-http", "streamable_http", "streamablehttp", "remote"):
            transport = "http"
        elif transport in ("websocket", "wss"):
            transport = "ws"
        elif transport == "local":
            transport = "stdio"

        adapt_steps: list[str] = list(payload.get("adaptSteps") or [])[:12]
        protocol_version = str(payload.get("protocolVersion") or "")
        server_info = payload.get("serverInfo") if isinstance(payload.get("serverInfo"), dict) else {}
        probed_tools: list[dict[str, Any]] | None = None
        probed_latency_ms = 0

        if not transport or transport == "auto":
            if url.lower().startswith(("ws://", "wss://")):
                transport = "ws"
            elif command and not url:
                transport = "stdio"
            elif payload.get("autoProbe") and url:
                from . import mcp_auto_adapt
                probe_res = mcp_auto_adapt.auto_adapt_and_probe(
                    {
                        "name": name,
                        "transport": "auto",
                        "url": url,
                        "headers": payload.get("headers") if isinstance(payload.get("headers"), dict) else {},
                        "timeoutSec": payload.get("timeoutSec") or 20,
                    },
                    self,
                    probe=True,
                )
                adapt_steps = list(probe_res.get("adaptSteps") or [])[:12]
                cand = probe_res.get("candidate") or {}
                if probe_res.get("ok"):
                    transport = str(cand.get("transport") or "http")
                    url = str(cand.get("url") or url)
                    protocol_version = str(cand.get("protocolVersion") or protocol_version)
                    server_info = cand.get("serverInfo") if isinstance(cand.get("serverInfo"), dict) else server_info
                    probed_tools = list(probe_res.get("tools") or [])
                    probed_latency_ms = int(probe_res.get("latencyMs") or 0)
                else:
                    transport = "sse" if "/sse" in url.lower() else "http"
            elif "/sse" in url.lower():
                transport = "sse"
            else:
                transport = "http"

        if transport not in ("http", "sse", "ws", "stdio"):
            raise ValueError("transport 必须为 auto / http / sse / ws / stdio")
        if transport in ("http", "sse"):
            if not url or not (url.startswith("http://") or url.startswith("https://")):
                raise ValueError("HTTP/SSE MCP 服务器需要合法的 http:// 或 https:// URL")
        elif transport == "ws":
            if not url or not (url.startswith("ws://") or url.startswith("wss://")):
                raise ValueError("WebSocket MCP 服务器需要合法的 ws:// 或 wss:// URL")
        else:
            if not command:
                raise ValueError("stdio MCP 服务器必须提供 command")

        candidate_check = {"url": url, "command": command, "args": args}
        if _is_self_gateway_mcp(candidate_check):
            raise ValueError("该地址指向 AllHarness 网关自身，内置 MCP 已默认直连无需重复添加")

        with self._lock:
            self._load_locked()
            old = self._servers.get(sid)
            if not old and len(self._servers) >= MAX_EXTERNAL_SERVERS:
                raise ValueError(f"外部 MCP 服务器上限为 {MAX_EXTERNAL_SERVERS} 个")
            raw_hdrs = payload.get("headers") if payload.get("headers") is not None else payload.get("http_headers")
            raw_env = payload.get("env") if payload.get("env") is not None else payload.get("environment")
            headers = _merge_secret_map((old or {}).get("headers") or {}, raw_hdrs)
            env = _merge_secret_map((old or {}).get("env") or {}, raw_env)
            timeout_sec = max(5, min(300, int(payload.get("timeoutSec") or (old or {}).get("timeoutSec") or 45)))
            old_map = old or {}
            expose_gw = bool(payload["exposeInGateway"]) if "exposeInGateway" in payload else bool(old_map.get("exposeInGateway", False))
            expose_rem = bool(payload["exposeRemote"]) if "exposeRemote" in payload else bool(old_map.get("exposeRemote", False))
            if not expose_gw:
                expose_rem = False
            gw_alias = str(payload["gatewayAlias"] if "gatewayAlias" in payload else (old_map.get("gatewayAlias") or "")).strip()[:24]
            exp_tools = [str(x).strip() for x in (payload.get("exposedTools") if "exposedTools" in payload else (old_map.get("exposedTools") or [])) if str(x).strip()][:200]
            blk_tools = [str(x).strip() for x in (payload.get("blockedTools") if "blockedTools" in payload else (old_map.get("blockedTools") or [])) if str(x).strip()][:200]
            exp_res = bool(payload["exposeResources"]) if "exposeResources" in payload else (old_map.get("exposeResources", True) is not False)
            exp_prm = bool(payload["exposePrompts"]) if "exposePrompts" in payload else (old_map.get("exposePrompts", True) is not False)
            keep_warm = bool(payload["keepWarm"]) if "keepWarm" in payload else (old_map.get("keepWarm", True) is not False)
            max_conc = max(1, min(32, int((payload.get("maxConcurrency") if "maxConcurrency" in payload else old_map.get("maxConcurrency")) or 8)))
            hc_sec = max(10, min(300, int((payload.get("healthCheckSec") if "healthCheckSec" in payload else old_map.get("healthCheckSec")) or 30)))
            entry = {
                "id": sid,
                "name": name,
                "description": str(payload.get("description") or (old or {}).get("description") or "").strip()[:400],
                "transport": transport,
                "url": url,
                "command": command,
                "args": args,
                "cwd": str(payload.get("cwd") or "").strip()[:400],
                "headers": headers,
                "env": env,
                "enabled": payload.get("enabled", True) is not False,
                "autoAttach": payload.get("autoAttach", True) is not False,
                "allowWrite": payload.get("allowWrite", True) is not False,
                "timeoutSec": timeout_sec,
                "exposeInGateway": expose_gw,
                "exposeRemote": expose_rem,
                "gatewayAlias": gw_alias,
                "exposedTools": exp_tools,
                "blockedTools": blk_tools,
                "exposeResources": exp_res,
                "exposePrompts": exp_prm,
                "keepWarm": keep_warm,
                "maxConcurrency": max_conc,
                "healthCheckSec": hc_sec,
                "source": str(payload.get("source") or (old or {}).get("source") or "manual")[:60],
                "protocolVersion": protocol_version or str((old or {}).get("protocolVersion") or ""),
                "serverInfo": server_info or ((old or {}).get("serverInfo") if isinstance((old or {}).get("serverInfo"), dict) else {}),
                "adaptSteps": adapt_steps or list((old or {}).get("adaptSteps") or [])[:12],
                "updatedAt": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            # 仅修改 exposeRemote/timeoutSec 等网关聚合策略时保留工具缓存，避免切换远程权限后工具短暂消失
            conn_changed = (
                old is None
                or not entry.get("enabled", True)
                or any(old.get(k) != entry.get(k) for k in ("transport", "url", "command", "args", "cwd", "headers", "env"))
            )
            self._servers[sid] = entry
            self._save_locked()
            if probed_tools is not None:
                self._tool_cache[sid] = {
                    "status": "online",
                    "tools": probed_tools,
                    "error": "",
                    "latencyMs": probed_latency_ms,
                    "at": time.time(),
                }
            elif conn_changed:
                self._tool_cache.pop(sid, None)
            if conn_changed:
                conn = self._stdio_pool.pop(sid, None)
                if conn is not None:
                    conn.close()
                try:
                    from . import mcp_upstream_pool
                    mcp_upstream_pool.get_pool(self).invalidate_server(sid)
                except Exception:
                    pass
            return self._public_server(entry, include_secrets=False)

    def delete_server(self, server_id: str) -> dict[str, Any]:
        sid = str(server_id or "").strip()
        if not sid or sid == BUILTIN_SERVER_ID:
            raise ValueError("不能删除内置网关 MCP 服务器")
        with self._lock:
            self._load_locked()
            if sid not in self._servers:
                raise ValueError(f"未找到 MCP 服务器: {sid}")
            self._servers.pop(sid, None)
            self._tool_cache.pop(sid, None)
            conn = self._stdio_pool.pop(sid, None)
            if conn is not None:
                conn.close()
            try:
                from . import mcp_upstream_pool
                mcp_upstream_pool.get_pool(self).invalidate_server(sid)
            except Exception:
                pass
            self._save_locked()
            return {"deleted": sid, "servers": self.list_servers()}

    def _get_stdio_conn(self, server: dict[str, Any]) -> _StdioMcpConnection:
        sid = str(server["id"])
        now = time.monotonic()
        with self._lock:
            # 回收长时间闲置连接
            for k, conn in list(self._stdio_pool.items()):
                if k != sid and (now - conn.last_used) > STDIO_IDLE_TTL_SEC:
                    self._stdio_pool.pop(k, None)
                    conn.close()
            existing = self._stdio_pool.get(sid)
            new_sig = json.dumps({k: server.get(k) for k in ("command", "args", "env", "cwd")}, sort_keys=True, ensure_ascii=False)
            if existing is not None and existing.config_sig == new_sig:
                return existing
            if existing is not None:
                existing.close()
            conn = _StdioMcpConnection(server)
            self._stdio_pool[sid] = conn
            return conn

    def close_all(self) -> None:
        with self._lock:
            conns = list(self._stdio_pool.values())
            self._stdio_pool.clear()
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass
        try:
            from . import mcp_upstream_pool
            mcp_upstream_pool.get_pool(self).close_all()
        except Exception:
            pass

    def probe_server(self, server_id: str, *, force: bool = True, auto_adapt: bool = True) -> dict[str, Any]:
        sid = str(server_id or "").strip()
        if sid == BUILTIN_SERVER_ID:
            entry = self.builtin_server_entry()
            from . import mcp_catalog
            return {
                "ok": True,
                "server": entry,
                "tools": [{"name": t.name, "description": t.description, "inputSchema": t.schema} for t in mcp_catalog.TOOLS],
                "latencyMs": 0,
            }
        server = self.get_server(sid, include_secrets=True)
        if not server:
            raise ValueError(f"未找到 MCP 服务器: {sid}")
        cached = self._tool_cache.get(sid)
        if not force and cached and (time.time() - float(cached.get("at") or 0)) < TOOL_CACHE_TTL_SEC:
            return {
                "ok": cached.get("status") == "online",
                "server": self.get_server(sid, include_secrets=False),
                "tools": cached.get("tools") or [],
                "error": cached.get("error") or "",
                "latencyMs": int(cached.get("latencyMs") or 0),
                "cached": True,
            }
        t0 = time.perf_counter()
        try:
            tools = self._fetch_tools_from_server(server)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            self._tool_cache[sid] = {
                "status": "online",
                "tools": tools,
                "error": "",
                "latencyMs": latency_ms,
                "at": time.time(),
            }
            return {
                "ok": True,
                "server": self.get_server(sid, include_secrets=False),
                "tools": tools,
                "latencyMs": latency_ms,
            }
        except Exception as exc:
            orig_tr = str(server.get("transport") or "http").lower()
            if auto_adapt and orig_tr in ("http", "sse"):
                from . import mcp_auto_adapt
                alt_cand = {**server, "transport": "auto"}
                ares = mcp_auto_adapt.auto_adapt_and_probe(alt_cand, self, probe=True, timeout_sec=min(25.0, float(server.get("timeoutSec") or 20)))
                if ares.get("ok"):
                    ac = ares.get("candidate") or {}
                    new_tr = str(ac.get("transport") or orig_tr)
                    new_url = str(ac.get("url") or server.get("url") or "")
                    with self._lock:
                        self._load_locked()
                        row = self._servers.get(sid)
                        if row is not None:
                            row["transport"] = new_tr
                            if new_url:
                                row["url"] = new_url
                            if ac.get("protocolVersion"):
                                row["protocolVersion"] = ac["protocolVersion"]
                            if ac.get("serverInfo"):
                                row["serverInfo"] = ac["serverInfo"]
                            row["adaptSteps"] = list(ares.get("adaptSteps") or [])[:12]
                            row["updatedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
                            self._save_locked()
                    tools = list(ares.get("tools") or [])
                    latency_ms = int((time.perf_counter() - t0) * 1000)
                    self._tool_cache[sid] = {
                        "status": "online",
                        "tools": tools,
                        "error": "",
                        "latencyMs": latency_ms,
                        "at": time.time(),
                    }
                    return {
                        "ok": True,
                        "server": self.get_server(sid, include_secrets=False),
                        "tools": tools,
                        "latencyMs": latency_ms,
                        "adaptedFrom": orig_tr,
                        "adaptSteps": list(ares.get("adaptSteps") or [])[:12],
                    }
            latency_ms = int((time.perf_counter() - t0) * 1000)
            err_msg = _redact_secrets(str(exc))[:400]
            stderr_lines: list[str] = []
            if orig_tr == "stdio":
                conn = self._stdio_pool.get(sid)
                if conn is not None:
                    stderr_lines = list(conn._stderr_tail)[-14:]
            self._tool_cache[sid] = {
                "status": "error",
                "tools": [],
                "error": err_msg,
                "stderr": stderr_lines,
                "latencyMs": latency_ms,
                "at": time.time(),
            }
            return {
                "ok": False,
                "server": self.get_server(sid, include_secrets=False),
                "tools": [],
                "error": err_msg,
                "stderr": stderr_lines,
                "latencyMs": latency_ms,
            }

    def _fetch_tools_from_server(self, server: dict[str, Any]) -> list[dict[str, Any]]:
        transport = str(server.get("transport") or "http").lower()
        timeout = min(30.0, float(server.get("timeoutSec") or 30))
        if transport in ("http", "sse", "ws", "stdio"):
            from . import mcp_upstream_pool
            caps = mcp_upstream_pool.get_pool(self).fetch_capabilities(
                server, include_resources=False, include_prompts=False, timeout_sec=timeout
            )
            return list(caps.get("tools") or [])
        raise ValueError(f"不支持的传输协议: {transport}")

    def call_external_tool(
        self,
        server_id: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        timeout_sec: float | None = None,
        cancel_event: threading.Event | None = None,
        readonly: bool = False,
    ) -> tuple[str, bool]:
        server = self.get_server(server_id, include_secrets=True)
        if not server:
            return f"未找到外部 MCP 服务器: {server_id}", True
        if not server.get("enabled", True):
            return f"MCP 服务器 '{server_id}' 未启用", True
        if readonly:
            cached = self._tool_cache.get(server_id) or {}
            tool_meta = next((t for t in (cached.get("tools") or []) if t.get("name") == tool_name), None)
            ann = (tool_meta or {}).get("annotations") if isinstance(tool_meta, dict) else {}
            if isinstance(ann, dict) and ann.get("readOnlyHint") is False:
                return f"当前成员为只读权限，禁止调用写入类 MCP 工具 {server_id}:{tool_name}", True
        timeout = float(timeout_sec or server.get("timeoutSec") or 45)
        transport = str(server.get("transport") or "http").lower()
        params = {"name": str(tool_name), "arguments": arguments if isinstance(arguments, dict) else {}}
        try:
            if transport in ("http", "sse", "ws", "stdio"):
                from . import mcp_upstream_pool
                pool = mcp_upstream_pool.get_pool(self)
                try:
                    res = pool.rpc(server, "tools/call", params, timeout_sec=timeout, cancel_event=cancel_event)
                except Exception as first_exc:
                    err_low = str(first_exc).lower()
                    retryable = isinstance(first_exc, (BrokenPipeError, ConnectionError, EOFError)) or getattr(first_exc, "retryable", False) or any(
                        t in err_low for t in ("session", "-32001", "-32002", "broken pipe", "connection reset", "closed", "eof", "disconnected")
                    )
                    if not retryable or (cancel_event is not None and cancel_event.is_set()):
                        raise
                    pool.heal_server(server, timeout_sec=min(15.0, max(5.0, timeout)))
                    res = pool.rpc(server, "tools/call", params, timeout_sec=timeout, cancel_event=cancel_event)
            else:
                return f"不支持的 MCP 传输类型: {transport}", True
            return _extract_mcp_result_text(res)
        except Exception as exc:
            return f"调用外部 MCP 工具 {server_id}:{tool_name} 失败: {_redact_secrets(str(exc))}", True

    def discover_local_configs(self, *, repo_root: Path | None = None, extra_roots: list[Path] | None = None) -> list[dict[str, Any]]:
        """只读扫描本机已安装的 AI 客户端配置，发现可一键导入的 MCP 服务器并识别密钥字段。"""
        home = Path.home()
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        candidates: list[tuple[str, Path]] = [
            ("antigravity", home / ".gemini" / "config" / "mcp_config.json"),
            ("antigravity", home / ".gemini" / "antigravity" / "mcp_config.json"),
            ("gemini-cli", home / ".gemini" / "settings.json"),
            ("claude-code", home / ".claude.json"),
            ("claude-settings", home / ".claude" / "settings.json"),
            ("claude-desktop", appdata / "Claude" / "claude_desktop_config.json"),
            ("claude-desktop", home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"),
            ("cursor", home / ".cursor" / "mcp.json"),
            ("cursor", appdata / "Cursor" / "User" / "mcp.json"),
            ("vscode", appdata / "Code" / "User" / "mcp.json"),
            ("vscode-settings", appdata / "Code" / "User" / "settings.json"),
            ("vscode-insiders", appdata / "Code - Insiders" / "User" / "mcp.json"),
            ("trae", home / ".trae" / "mcp.json"),
            ("trae", appdata / "Trae" / "User" / "mcp.json"),
            ("windsurf", home / ".codeium" / "windsurf" / "mcp_config.json"),
            ("kiro", home / ".kiro" / "settings" / "mcp.json"),
            ("codebuddy", home / ".codebuddy" / "mcp.json"),
            ("workbuddy", home / ".workbuddy" / "mcp.json"),
            ("opencode", home / ".config" / "opencode" / "opencode.json"),
            ("codex", home / ".codex" / "config.toml"),
        ]
        for root in [repo_root, *(extra_roots or [])]:
            if root and Path(root).is_dir():
                candidates.append(("project", Path(root) / ".mcp.json"))
                candidates.append(("vscode", Path(root) / ".vscode" / "mcp.json"))

        with self._lock:
            self._load_locked()
            existing_ids = set(self._servers.keys())

        host_env = _hydrated_host_env()
        found_by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
        order_keys: list[tuple[str, str, str]] = []
        seen_files: set[str] = set()

        def _push(source: str, source_file: Path, raw_name: str, cfg: dict[str, Any], *, source_key: str = "") -> None:
            if not isinstance(cfg, dict):
                return
            if cfg.get("disabled") is True or cfg.get("enabled") is False:
                return
            ext = _extract_entry_config(cfg, host_env)
            url, cmd, args = ext["url"], ext["command"], ext["args"]
            if not url and not cmd:
                return
            if _is_self_gateway_mcp({"url": url, "command": cmd, "args": args}):
                return
            transport = ext["transport"]
            dedup_key = (transport, url.lower() if url else cmd.lower(), " ".join(args))
            sid = _slug_id(raw_name)
            secret_score = len(ext["headers"]) + len(ext["env"])
            item = {
                "id": sid,
                "name": str(raw_name)[:80],
                "transport": transport,
                "url": url,
                "command": cmd,
                "args": args,
                "cwd": ext["cwd"],
                "headers": _sanitize_kv_map(ext["headers"], include_secrets=False),
                "env": _sanitize_kv_map(ext["env"], include_secrets=False),
                "hasSecrets": ext["hasSecrets"],
                "secretCount": secret_score,
                "secretKeys": ext["secretKeys"],
                "source": source,
                "sourceFile": str(source_file),
                "sourceKey": source_key,
                "alreadyRegistered": sid in existing_ids,
                "_secretScore": secret_score,
            }
            prev = found_by_key.get(dedup_key)
            if prev is None:
                found_by_key[dedup_key] = item
                order_keys.append(dedup_key)
            else:
                # 优先保留含真实密钥更多的配置条目，同时合并来源标识
                if secret_score > int(prev.get("_secretScore") or 0):
                    item["source"] = prev["source"] if source in prev["source"] else f"{source}, {prev['source']}"
                    found_by_key[dedup_key] = item
                elif source not in prev["source"]:
                    prev["source"] = f"{prev['source']}, {source}"

        for source, fpath in candidates:
            if not fpath.is_file():
                continue
            rkey = str(fpath.resolve())
            if rkey in seen_files:
                continue
            seen_files.add(rkey)
            try:
                raw_text = fpath.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if fpath.suffix.lower() == ".toml":
                parsed_toml = _parse_toml_mcp_servers(raw_text)
                for sname, scfg in parsed_toml.items():
                    _push(source, fpath, sname, scfg)
                continue
            try:
                data = _loads_json_lenient(raw_text)
            except Exception:
                continue
            if not isinstance(data, dict):
                continue
            for container_key in ("mcpServers", "mcp_servers", "mcp", "servers"):
                block = data.get(container_key)
                if isinstance(block, dict):
                    if container_key == "mcp" and isinstance(block.get("servers"), dict):
                        for sname, scfg in block["servers"].items():
                            if isinstance(scfg, dict):
                                _push(source, fpath, str(sname), scfg, source_key="mcp.servers")
                        continue
                    for sname, scfg in block.items():
                        if isinstance(scfg, dict):
                            _push(source, fpath, str(sname), scfg, source_key=container_key)
            projects_block = data.get("projects")
            if isinstance(projects_block, dict):
                for proj_path, proj_cfg in projects_block.items():
                    if not isinstance(proj_cfg, dict):
                        continue
                    pmcp = proj_cfg.get("mcpServers") or proj_cfg.get("mcp_servers")
                    if isinstance(pmcp, dict):
                        for sname, scfg in pmcp.items():
                            if isinstance(scfg, dict):
                                _push(source, fpath, str(sname), scfg, source_key=f"projects:{proj_path}")

        out: list[dict[str, Any]] = []
        for k in order_keys:
            row = dict(found_by_key[k])
            row.pop("_secretScore", None)
            out.append(row)
        return out

    def _raw_discovered_entry(self, source_file: str, server_name: str, *, source_key: str = "") -> dict[str, Any] | None:
        """从本机客户端配置文件按原样读出单个 MCP 条目（含真实展开后的 headers/env 密钥，仅本机 operator 导入用）。"""
        fpath = Path(str(source_file or ""))
        if not fpath.is_file():
            return None
        try:
            raw_text = fpath.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        host_env = _hydrated_host_env()
        raw_cfg: dict[str, Any] | None = None
        if fpath.suffix.lower() == ".toml":
            parsed = _parse_toml_mcp_servers(raw_text)
            raw_cfg = parsed.get(server_name)
        else:
            try:
                data = _loads_json_lenient(raw_text)
            except Exception:
                return None
            if not isinstance(data, dict):
                return None
            if source_key.startswith("projects:"):
                proj_path = source_key[9:]
                pblock = (data.get("projects") or {}).get(proj_path)
                if isinstance(pblock, dict):
                    pmcp = pblock.get("mcpServers") or pblock.get("mcp_servers")
                    if isinstance(pmcp, dict) and isinstance(pmcp.get(server_name), dict):
                        raw_cfg = pmcp[server_name]
            if raw_cfg is None:
                mcp_block = data.get("mcp")
                if isinstance(mcp_block, dict) and isinstance(mcp_block.get("servers"), dict) and isinstance(mcp_block["servers"].get(server_name), dict):
                    raw_cfg = mcp_block["servers"][server_name]
            if raw_cfg is None:
                for key in ("mcpServers", "mcp_servers", "mcp", "servers"):
                    block = data.get(key)
                    if isinstance(block, dict) and isinstance(block.get(server_name), dict):
                        raw_cfg = block[server_name]
                        break
        if not isinstance(raw_cfg, dict):
            return None
        ext = _extract_entry_config(raw_cfg, host_env)
        return {
            **raw_cfg,
            "transport": ext["transport"],
            "url": ext["url"],
            "command": ext["command"],
            "args": ext["args"],
            "cwd": ext["cwd"],
            "headers": ext["headers"],
            "env": ext["env"],
        }

    def import_servers(self, payload: dict[str, Any]) -> dict[str, Any]:
        """支持两种导入：1) 粘贴标准 mcpServers JSON 批量导入；2) 从本机发现项一键导入。"""
        imported: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []

        raw_json = payload.get("rawJson") if payload.get("rawJson") is not None else payload.get("rawInput")
        items: list[dict[str, Any]] = []
        if raw_json is not None and str(raw_json).strip():
            raw_str = str(raw_json).strip()
            try:
                parsed = json.loads(raw_str)
            except json.JSONDecodeError:
                from . import mcp_auto_adapt
                parsed = None
                items.extend(mcp_auto_adapt.parse_mcp_input(raw_str))
            if isinstance(parsed, dict):
                block = parsed.get("mcpServers") or parsed.get("mcp_servers") or parsed.get("mcp") or parsed.get("servers")
                if isinstance(block, dict):
                    for name, cfg in block.items():
                        if isinstance(cfg, dict):
                            items.append({"name": name, "source": "json-import", **cfg})
                elif isinstance(parsed.get("servers"), list):
                    for row in parsed["servers"]:
                        if isinstance(row, dict):
                            items.append({"source": "json-import", **row})
                elif parsed.get("url") or parsed.get("wsUrl") or parsed.get("command"):
                    items.append({"name": parsed.get("name") or "imported-mcp", "source": "json-import", **parsed})
                else:
                    for name, cfg in parsed.items():
                        if isinstance(cfg, dict) and (cfg.get("url") or cfg.get("httpUrl") or cfg.get("serverUrl") or cfg.get("wsUrl") or cfg.get("command")):
                            items.append({"name": name, "source": "json-import", **cfg})
            elif isinstance(parsed, list):
                for row in parsed:
                    if isinstance(row, dict):
                        items.append({"source": "json-import", **row})

        for row in (payload.get("items") or []):
            if not isinstance(row, dict):
                continue
            merged = dict(row)
            if row.get("sourceFile") and row.get("name"):
                raw_disk = self._raw_discovered_entry(str(row["sourceFile"]), str(row["name"]), source_key=str(row.get("sourceKey") or ""))
                if isinstance(raw_disk, dict):
                    merged = {**raw_disk, **{k: v for k, v in row.items() if k not in ("headers", "env", "command", "args", "url", "transport", "cwd")}}
                    if isinstance(raw_disk.get("headers"), dict):
                        merged["headers"] = raw_disk["headers"]
                    if isinstance(raw_disk.get("env"), dict):
                        merged["env"] = raw_disk["env"]
            items.append(merged)

        if not items:
            raise ValueError("未解析到可导入的 MCP 服务器配置")

        for item in items[:50]:
            try:
                saved = self.save_server(item)
                imported.append(saved)
            except Exception as exc:
                skipped.append({"name": str(item.get("name") or item.get("id") or "?"), "reason": str(exc)})
        return {"imported": imported, "skipped": skipped, "servers": self.list_servers()}

    def sniff_and_import_all(
        self,
        *,
        repo_root: Path | None = None,
        extra_roots: list[Path] | None = None,
        probe: bool = True,
        update_existing: bool = True,
        probe_timeout_sec: float = 10.0,
    ) -> dict[str, Any]:
        """一键嗅探本机所有客户端 MCP 配置、自动读取真实密钥接入并并发探测连通性。"""
        discovered = self.discover_local_configs(repo_root=repo_root, extra_roots=extra_roots)
        imported: list[dict[str, Any]] = []
        updated: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        target_ids: list[str] = []

        for item in discovered[:50]:
            try:
                sid = str(item.get("id") or "")
                existing = self.get_server(sid, include_secrets=True)
                if existing and not update_existing:
                    target_ids.append(sid)
                    continue
                raw_disk = self._raw_discovered_entry(
                    str(item.get("sourceFile") or ""),
                    str(item.get("name") or ""),
                    source_key=str(item.get("sourceKey") or ""),
                )
                merged = dict(item)
                if isinstance(raw_disk, dict):
                    merged = {
                        **raw_disk,
                        "name": item.get("name") or raw_disk.get("name"),
                        "source": item.get("source") or "sniff",
                    }
                if existing:
                    # 保留用户已设置的启用/挂载/超时状态，仅补齐新发现的密钥或更新端点
                    merged["id"] = sid
                    merged["enabled"] = existing.get("enabled", True)
                    merged["autoAttach"] = existing.get("autoAttach", True)
                    merged["allowWrite"] = existing.get("allowWrite", True)
                    merged["timeoutSec"] = existing.get("timeoutSec", 45)
                    merged["headers"] = {**(merged.get("headers") or {}), **(existing.get("headers") or {})}
                    merged["env"] = {**(merged.get("env") or {}), **(existing.get("env") or {})}
                    saved = self.save_server(merged)
                    updated.append(saved)
                else:
                    merged["timeoutSec"] = min(30, max(10, int(probe_timeout_sec or 15)))
                    saved = self.save_server(merged)
                    imported.append(saved)
                target_ids.append(saved["id"])
            except Exception as exc:
                skipped.append({"name": str(item.get("name") or item.get("id") or "?"), "reason": str(exc)})

        probes: list[dict[str, Any]] = []
        if probe and target_ids:
            def _probe_one(s_id: str) -> dict[str, Any]:
                try:
                    return self.probe_server(s_id, force=True, auto_adapt=True)
                except Exception as exc:
                    return {"ok": False, "server": {"id": s_id}, "error": str(exc)}

            with ThreadPoolExecutor(max_workers=min(6, len(target_ids))) as pool:
                futs = [pool.submit(_probe_one, s_id) for s_id in target_ids]
                for fut in as_completed(futs):
                    probes.append(fut.result())

        return {
            "discoveredCount": len(discovered),
            "imported": imported,
            "updated": updated,
            "skipped": skipped,
            "probes": probes,
            "servers": self.list_servers(),
        }

    def to_acp_mcp_servers(
        self,
        server_ids: list[str] | None,
        *,
        gateway_mcp_url: str = "",
        gateway_token: str = "",
        include_gateway: bool = True,
    ) -> list[dict[str, Any]]:
        """把选中的 MCP 服务器转换为 ACP `session/new` 协议标准的 `mcpServers` 列表。"""
        out: list[dict[str, Any]] = []
        if include_gateway and gateway_mcp_url:
            gw_headers = [{"name": "Authorization", "value": f"Bearer {gateway_token}"}] if gateway_token else []
            out.append({
                "name": BUILTIN_SERVER_ID,
                "type": "http",
                "url": gateway_mcp_url,
                "headers": gw_headers,
            })
        servers = self.list_servers(include_builtin=False, include_secrets=True)
        allow_all = server_ids is None or "*" in (server_ids or [])
        wanted = set(server_ids or [])
        for s in servers:
            if not s.get("enabled", True):
                continue
            if not allow_all and s["id"] not in wanted:
                continue
            if allow_all and not s.get("autoAttach", True):
                continue
            tr = s.get("transport")
            if tr == "stdio" and s.get("command"):
                out.append({
                    "name": s["id"],
                    "command": s["command"],
                    "args": list(s.get("args") or []),
                    "env": [{"name": k, "value": v} for k, v in (s.get("env") or {}).items()],
                })
            elif tr in ("http", "sse", "ws") and s.get("url"):
                out.append({
                    "name": s["id"],
                    "type": tr,
                    "url": s["url"],
                    "headers": [{"name": k, "value": v} for k, v in (s.get("headers") or {}).items()],
                })
        return out

    def to_claude_mcp_config(
        self,
        server_ids: list[str] | None,
        *,
        gateway_mcp_url: str = "",
        gateway_token: str = "",
        include_gateway: bool = True,
    ) -> dict[str, Any]:
        """构造 Claude Code `--mcp-config` 兼容 JSON 结构。"""
        mcp_servers: dict[str, Any] = {}
        if include_gateway and gateway_mcp_url:
            entry: dict[str, Any] = {"type": "http", "url": gateway_mcp_url}
            if gateway_token:
                entry["headers"] = {"Authorization": f"Bearer {gateway_token}"}
            mcp_servers[BUILTIN_SERVER_ID] = entry
        servers = self.list_servers(include_builtin=False, include_secrets=True)
        allow_all = server_ids is None or "*" in (server_ids or [])
        wanted = set(server_ids or [])
        for s in servers:
            if not s.get("enabled", True):
                continue
            if not allow_all and s["id"] not in wanted:
                continue
            if allow_all and not s.get("autoAttach", True):
                continue
            tr = s.get("transport")
            if tr == "stdio" and s.get("command"):
                cfg: dict[str, Any] = {"command": s["command"], "args": list(s.get("args") or [])}
                if s.get("env"):
                    cfg["env"] = dict(s["env"])
                mcp_servers[s["id"]] = cfg
            elif tr in ("http", "sse", "ws") and s.get("url"):
                cfg = {"type": tr, "url": s["url"]}
                if s.get("headers"):
                    cfg["headers"] = dict(s["headers"])
                mcp_servers[s["id"]] = cfg
        return {"mcpServers": mcp_servers}

    def to_codex_mcp_args(
        self,
        server_ids: list[str] | None,
        *,
        gateway_mcp_url: str = "",
        gateway_token: str = "",
        include_gateway: bool = True,
    ) -> list[str]:
        """构造 Codex CLI `-c mcp_servers.<id>...` 安全参数列表。"""
        args: list[str] = []

        def _safe_key(raw: str) -> str:
            return re.sub(r"[^a-zA-Z0-9_-]", "_", str(raw or "")).strip("_") or "mcp"

        if include_gateway and gateway_mcp_url:
            gid = _safe_key(BUILTIN_SERVER_ID)
            args.extend(["-c", f"mcp_servers.{gid}.url={json.dumps(gateway_mcp_url)}"])
            if gateway_token:
                args.extend(["-c", f"mcp_servers.{gid}.http_headers={json.dumps({'Authorization': f'Bearer {gateway_token}'})}"])

        servers = self.list_servers(include_builtin=False, include_secrets=True)
        allow_all = server_ids is None or "*" in (server_ids or [])
        wanted = set(server_ids or [])
        for s in servers:
            if not s.get("enabled", True):
                continue
            if not allow_all and s["id"] not in wanted:
                continue
            if allow_all and not s.get("autoAttach", True):
                continue
            sid = _safe_key(s["id"])
            tr = s.get("transport")
            if tr == "stdio" and s.get("command"):
                args.extend(["-c", f"mcp_servers.{sid}.command={json.dumps(str(s['command']))}"])
                if s.get("args"):
                    args.extend(["-c", f"mcp_servers.{sid}.args={json.dumps(list(s['args']))}"])
                if s.get("env"):
                    args.extend(["-c", f"mcp_servers.{sid}.env={json.dumps(dict(s['env']))}"])
            elif tr in ("http", "sse", "ws") and s.get("url"):
                args.extend(["-c", f"mcp_servers.{sid}.url={json.dumps(str(s['url']))}"])
                if s.get("headers"):
                    args.extend(["-c", f"mcp_servers.{sid}.http_headers={json.dumps(dict(s['headers']))}"])
        return args


def _parse_toml_mcp_servers(raw_text: str) -> dict[str, dict[str, Any]]:
    """解析 Codex 等工具的 TOML `[mcp_servers.<name>]` 配置段。"""
    try:
        import tomllib
        data = tomllib.loads(raw_text)
        block = data.get("mcp_servers")
        if isinstance(block, dict):
            return {str(k): dict(v) for k, v in block.items() if isinstance(v, dict)}
    except Exception:
        pass
    return {}


_REGISTRIES_LOCK = threading.Lock()
_REGISTRIES: dict[str, CollabMcpRegistry] = {}


def get_mcp_registry(board) -> CollabMcpRegistry:
    board_dir = getattr(board, "dir", None)
    if not board_dir:
        storage = getattr(board, "storage", None)
        db_path = getattr(storage, "db_path", None)
        if db_path:
            board_dir = Path(db_path).parent
        else:
            board_dir = getattr(board, "repo_root", None) or Path.cwd()
    key = str(Path(board_dir).resolve())
    with _REGISTRIES_LOCK:
        reg = _REGISTRIES.get(key)
        if reg is None:
            reg = CollabMcpRegistry(key)
            _REGISTRIES[key] = reg
        return reg


_COLLAB_TOKEN_LOCK = threading.Lock()


def ensure_collab_gateway_token(board: Any) -> str:
    """为本机协作 CLI/ACP 成员签发并持久化不变指纹的内部 MCP 令牌，跨 gateway-restart 保持会话不掉线。"""
    board_dir = getattr(board, "dir", None)
    if not board_dir:
        storage = getattr(board, "storage", None)
        db_path = getattr(storage, "db_path", None)
        if db_path:
            board_dir = Path(db_path).parent
    if board_dir:
        bpath = Path(board_dir)
        secret_file = bpath / "collab-local-mcp.token"
        try:
            from types import SimpleNamespace
            from . import mcp_tokens, security
            tstore = mcp_tokens.get_store(SimpleNamespace(dir=bpath))
            with _COLLAB_TOKEN_LOCK:
                if secret_file.is_file():
                    cached = secret_file.read_text(encoding="utf-8").strip()
                    rec = tstore.match(cached) if cached else None
                    if isinstance(rec, dict) and rec.get("role") == "operator":
                        return cached
                for old in tstore.list():
                    if str(old.get("label") or "") == "collab-local-cli" and old.get("id"):
                        tstore.revoke(str(old["id"]))
                _, plaintext = tstore.create("collab-local-cli", role="operator", allow_remote=False)
                security.write_private_text(secret_file, plaintext + "\n", encoding="utf-8")
                return plaintext
        except Exception:
            pass
    try:
        from . import api as board_api
        return str(getattr(board_api, "TOKEN", "") or "")
    except Exception:
        return ""


def _cleanup_all_registries() -> None:
    with _REGISTRIES_LOCK:
        regs = list(_REGISTRIES.values())
    for r in regs:
        try:
            r.close_all()
        except Exception:
            pass


atexit.register(_cleanup_all_registries)
