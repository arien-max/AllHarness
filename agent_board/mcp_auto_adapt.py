"""网关外部 MCP · 多协议客户端（WebSocket RFC 6455）与智能输入解析 / 自动协议探测适配引擎。

纯 Python 标准库实现，零新增第三方依赖：
1. WebSocketMcpClient：支持 ws:// 与 wss:// 的 RFC 6455 握手、掩码帧收发与 JSON-RPC 2.0 MCP 会话。
2. parse_mcp_input：自动识别 URL / WS / npx·uvx 命令 / claude·codex·gemini mcp add / JSON (Claude·VS Code·OpenCode) / TOML。
3. auto_adapt_and_probe：主动握手探测（Streamable HTTP 2025-11-25/2025-03-26 ↔ Legacy SSE ↔ /mcp·/sse 路径嗅探 ↔ WS ↔ stdio）。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shlex
import socket
import ssl
import struct
import time
import urllib.parse
from typing import Any

from .session_discovery import _redact_secrets

SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-03-26", "2024-11-05")
_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_GENERIC_NAMES = {"", "mcp", "server", "imported-mcp", "external-mcp", "localhost", "127.0.0.1"}


def _slug_name(raw: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_.-]+", "-", str(raw or "").strip()).strip("-.")
    return clean[:64] or "external-mcp"


def _derive_name_from_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(url)
        host = (parsed.hostname or "").lower()
        parts = [p for p in (parsed.path or "").split("/") if p and p.lower() not in ("mcp", "sse", "api", "v1", "v2")]
        if parts:
            return _slug_name(parts[-1])
        if host and host not in ("127.0.0.1", "localhost", "::1"):
            return _slug_name(host.split(".")[0])
        if parsed.port:
            return _slug_name(f"mcp-{parsed.port}")
    except Exception:
        pass
    return "external-mcp"


def _derive_name_from_cmd(cmd: str, args: list[str]) -> str:
    for a in args:
        s = str(a or "").strip()
        if not s or s.startswith("-") or s in ("run", "exec"):
            continue
        if s.startswith("@") and "/" in s:
            s = s.split("/")[-1]
        elif "/" in s or "\\" in s:
            s = os.path.basename(s)
        s = re.sub(r"^(mcp-server-|server-|@[^/]+/)", "", s, flags=re.IGNORECASE)
        s = re.sub(r"\.(py|js|ts|mjs|cjs)$", "", s, flags=re.IGNORECASE)
        if s and s not in ("y", "yes"):
            return _slug_name(s)
    base = os.path.basename(cmd or "")
    base = re.sub(r"\.(cmd|bat|exe|ps1)$", "", base, flags=re.IGNORECASE)
    return _slug_name(base or "stdio-mcp")


def _split_shell_tokens(line: str) -> list[str]:
    tokens = shlex.split(line, posix=(os.name != "nt"))
    out: list[str] = []
    for tok in tokens:
        if len(tok) >= 2 and ((tok[0] == tok[-1] == '"') or (tok[0] == tok[-1] == "'")):
            tok = tok[1:-1]
        out.append(tok)
    return out


class WebSocketMcpClient:
    """纯标准库 RFC 6455 WebSocket MCP 客户端（支持 ws:// 与 wss://）。"""

    def __init__(self, server: dict[str, Any]):
        self.url = str(server.get("url") or "").strip()
        self.headers = dict(server.get("headers") or {})
        self.timeout_sec = max(5.0, min(300.0, float(server.get("timeoutSec") or 45)))
        self._sock: socket.socket | None = None
        self._buf = bytearray()
        self._req_id = 0
        self.server_info: dict[str, Any] = {}
        self.protocol_version: str = ""

    def close(self) -> None:
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                self._send_frame(0x8, b"")
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass

    def _connect(self, timeout_sec: float | None = None) -> None:
        if self._sock is not None:
            return
        parsed = urllib.parse.urlsplit(self.url)
        scheme = (parsed.scheme or "").lower()
        if scheme not in ("ws", "wss"):
            raise ValueError("WebSocket MCP URL 必须以 ws:// 或 wss:// 开头")
        host = parsed.hostname
        if not host:
            raise ValueError("WebSocket MCP URL 缺少主机名")
        port = parsed.port or (443 if scheme == "wss" else 80)
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"
        timeout = float(timeout_sec or self.timeout_sec)

        raw_sock = socket.create_connection((host, port), timeout=timeout)
        raw_sock.settimeout(timeout)
        if scheme == "wss":
            ctx = ssl.create_default_context()
            sock: socket.socket = ctx.wrap_socket(raw_sock, server_hostname=host)
        else:
            sock = raw_sock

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
            "User-Agent: AllHarness-Collab-MCP/1.0",
        ]
        for k, v in self.headers.items():
            if k and v is not None and str(k).lower() not in ("host", "upgrade", "connection", "sec-websocket-key", "sec-websocket-version"):
                req_lines.append(f"{k}: {v}")
        req_bytes = ("\r\n".join(req_lines) + "\r\n\r\n").encode("utf-8")
        sock.sendall(req_bytes)

        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = sock.recv(4096)
            if not chunk:
                sock.close()
                raise RuntimeError("WebSocket 握手失败：连接被对端关闭")
            buf.extend(chunk)
            if len(buf) > 65536:
                sock.close()
                raise RuntimeError("WebSocket 握手响应头过大")
        hdr_end = buf.index(b"\r\n\r\n")
        hdr_raw = buf[:hdr_end].decode("utf-8", errors="replace")
        self._buf = bytearray(buf[hdr_end + 4:])

        lines = hdr_raw.split("\r\n")
        status_line = lines[0] if lines else ""
        if " 101 " not in status_line:
            sock.close()
            raise RuntimeError(f"WebSocket 握手被拒绝: {status_line}")
        resp_hdrs: dict[str, str] = {}
        for ln in lines[1:]:
            if ":" in ln:
                hk, hv = ln.split(":", 1)
                resp_hdrs[hk.strip().lower()] = hv.strip()
        expected_accept = base64.b64encode(hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()).decode("ascii")
        if resp_hdrs.get("sec-websocket-accept", "") != expected_accept:
            sock.close()
            raise RuntimeError("WebSocket 握手校验 Sec-WebSocket-Accept 失败")
        self._sock = sock

    def _recv_exact(self, n: int) -> bytes:
        assert self._sock is not None
        while len(self._buf) < n:
            chunk = self._sock.recv(max(4096, n - len(self._buf)))
            if not chunk:
                raise RuntimeError("WebSocket 连接已断开")
            self._buf.extend(chunk)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._sock is None:
            raise RuntimeError("WebSocket 未连接")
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
        self._sock.sendall(bytes(header) + masked)

    def _recv_message(self) -> str:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._recv_exact(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask_key = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise RuntimeError("WebSocket 对端关闭连接")
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2, 0x0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", errors="replace")

    def rpc(self, method: str, params: dict[str, Any] | None = None, *, timeout_sec: float | None = None) -> dict[str, Any]:
        if self._sock is None:
            self._connect(timeout_sec=timeout_sec)
        if timeout_sec and self._sock is not None:
            self._sock.settimeout(float(timeout_sec))
        self._req_id += 1
        rid = self._req_id
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": rid, "method": method}
        if params is not None:
            payload["params"] = params
        self._send_frame(0x1, json.dumps(payload, ensure_ascii=False).encode("utf-8"))
        deadline = time.monotonic() + float(timeout_sec or self.timeout_sec)
        while time.monotonic() < deadline:
            raw = self._recv_message()
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if not isinstance(msg, dict) or msg.get("id") != rid:
                continue
            if msg.get("error"):
                err = msg["error"]
                emsg = err.get("message") if isinstance(err, dict) else str(err)
                raise RuntimeError(f"MCP WebSocket 错误 ({method}): {emsg}")
            res = msg.get("result")
            return res if isinstance(res, dict) else {"value": res}
        raise RuntimeError(f"MCP WebSocket 响应超时 ({method})")

    def initialize(self, *, timeout_sec: float | None = None) -> dict[str, Any]:
        self._connect(timeout_sec=timeout_sec)
        init = self.rpc(
            "initialize",
            {
                "protocolVersion": SUPPORTED_PROTOCOL_VERSIONS[0],
                "capabilities": {},
                "clientInfo": {"name": "allharness-collaboration", "version": "1.0.0"},
            },
            timeout_sec=timeout_sec,
        )
        self.protocol_version = str(init.get("protocolVersion") or SUPPORTED_PROTOCOL_VERSIONS[0])
        self.server_info = init.get("serverInfo") if isinstance(init.get("serverInfo"), dict) else {}
        try:
            self._send_frame(0x1, json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8"))
        except Exception:
            pass
        return init

    def execute_session(self, ops: list[tuple[str, dict[str, Any] | None]], *, timeout_sec: float | None = None) -> list[dict[str, Any]]:
        try:
            self.initialize(timeout_sec=timeout_sec)
            return [self.rpc(m, p, timeout_sec=timeout_sec) for m, p in ops]
        finally:
            self.close()


def _normalize_candidate(raw_name: str, cfg: dict[str, Any], *, default_source: str = "auto-adapt") -> dict[str, Any] | None:
    if not isinstance(cfg, dict):
        return None
    url = str(cfg.get("url") or cfg.get("httpUrl") or cfg.get("serverUrl") or cfg.get("wsUrl") or "").strip()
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
    if not url and not cmd:
        return None

    tr = str(cfg.get("transport") or cfg.get("type") or "").strip().lower()
    if tr in ("streamable-http", "streamable_http", "streamablehttp", "remote"):
        tr = "http"
    elif tr in ("websocket", "wss"):
        tr = "ws"
    elif tr in ("local",):
        tr = "stdio"
    if not tr:
        if url.lower().startswith(("ws://", "wss://")):
            tr = "ws"
        elif cmd and not url:
            tr = "stdio"
        else:
            tr = "auto"

    headers = cfg.get("headers") if isinstance(cfg.get("headers"), dict) else {}
    env = cfg.get("env") if isinstance(cfg.get("env"), dict) else (
        cfg.get("environment") if isinstance(cfg.get("environment"), dict) else {}
    )
    name = str(cfg.get("name") or raw_name or "").strip()[:80]
    if not name:
        name = _derive_name_from_url(url) if url else _derive_name_from_cmd(cmd, args)
    return {
        "name": name,
        "transport": tr,
        "url": url,
        "command": cmd,
        "args": args,
        "cwd": str(cfg.get("cwd") or "").strip(),
        "headers": {str(k): str(v) for k, v in headers.items() if str(k).strip()},
        "env": {str(k): str(v) for k, v in env.items() if str(k).strip()},
        "description": str(cfg.get("description") or "").strip()[:400],
        "autoAttach": cfg.get("autoAttach", True) is not False,
        "allowWrite": cfg.get("allowWrite", True) is not False,
        "timeoutSec": max(5, min(300, int(cfg.get("timeoutSec") or 45))),
        "source": str(cfg.get("source") or default_source)[:60],
    }


def _parse_cli_add_command(tokens: list[str]) -> dict[str, Any] | None:
    """解析 `claude mcp add ...` / `codex mcp add ...` / `gemini mcp add ...` 命令。"""
    if len(tokens) < 4:
        return None
    cli_bin = os.path.basename(tokens[0]).lower()
    if not any(cli_bin.startswith(p) for p in ("claude", "codex", "gemini")):
        return None
    if tokens[1].lower() != "mcp" or tokens[2].lower() != "add":
        return None

    tr = ""
    headers: dict[str, str] = {}
    env: dict[str, str] = {}
    cwd = ""
    positional: list[str] = []
    i = 3
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--":
            positional.extend(tokens[i + 1:])
            break
        if tok in ("-t", "--transport") and i + 1 < len(tokens):
            tr = tokens[i + 1].strip().lower()
            i += 2
            continue
        if tok in ("-s", "--scope") and i + 1 < len(tokens):
            i += 2
            continue
        if tok in ("-H", "--header") and i + 1 < len(tokens):
            raw_h = tokens[i + 1]
            if ":" in raw_h:
                hk, hv = raw_h.split(":", 1)
                headers[hk.strip()] = hv.strip()
            i += 2
            continue
        if tok in ("-e", "--env") and i + 1 < len(tokens):
            raw_e = tokens[i + 1]
            if "=" in raw_e:
                ek, ev = raw_e.split("=", 1)
                env[ek.strip()] = ev.strip()
            i += 2
            continue
        if tok == "--cwd" and i + 1 < len(tokens):
            cwd = tokens[i + 1].strip()
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        positional.append(tok)
        i += 1

    if len(positional) < 2:
        return None
    name = positional[0]
    rest = positional[1:]
    if len(rest) == 1 and re.match(r"^(https?|wss?)://", rest[0], re.IGNORECASE):
        url = rest[0]
        return _normalize_candidate(name, {
            "transport": tr or ("ws" if url.lower().startswith(("ws://", "wss://")) else "auto"),
            "url": url,
            "headers": headers,
            "env": env,
            "cwd": cwd,
            "source": f"{cli_bin}-cli-add",
        })
    return _normalize_candidate(name, {
        "transport": tr or "stdio",
        "command": rest[0],
        "args": rest[1:],
        "headers": headers,
        "env": env,
        "cwd": cwd,
        "source": f"{cli_bin}-cli-add",
    })


def _apply_overrides(cand: dict[str, Any], overrides: dict[str, Any] | None) -> dict[str, Any]:
    if not isinstance(overrides, dict):
        return cand
    out = dict(cand)
    if str(overrides.get("name") or "").strip():
        out["name"] = str(overrides["name"]).strip()[:80]
    ov_tr = str(overrides.get("transport") or "").strip().lower()
    if ov_tr and ov_tr != "auto":
        out["transport"] = ov_tr
    if str(overrides.get("url") or "").strip():
        out["url"] = str(overrides["url"]).strip()
    if str(overrides.get("command") or "").strip():
        out["command"] = str(overrides["command"]).strip()
    if isinstance(overrides.get("args"), list) and overrides["args"]:
        out["args"] = [str(x) for x in overrides["args"]]
    if str(overrides.get("cwd") or "").strip():
        out["cwd"] = str(overrides["cwd"]).strip()
    if isinstance(overrides.get("headers"), dict) and overrides["headers"]:
        out["headers"] = {**out.get("headers", {}), **{str(k): str(v) for k, v in overrides["headers"].items()}}
    if isinstance(overrides.get("env"), dict) and overrides["env"]:
        out["env"] = {**out.get("env", {}), **{str(k): str(v) for k, v in overrides["env"].items()}}
    if str(overrides.get("description") or "").strip():
        out["description"] = str(overrides["description"]).strip()[:400]
    if "autoAttach" in overrides:
        out["autoAttach"] = bool(overrides["autoAttach"])
    if "allowWrite" in overrides:
        out["allowWrite"] = bool(overrides["allowWrite"])
    if overrides.get("timeoutSec"):
        out["timeoutSec"] = max(5, min(300, int(overrides["timeoutSec"])))
    return out


def parse_mcp_input(raw_text: str = "", overrides: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """智能解析多种 MCP 接入输入格式，返回候选服务器配置列表。"""
    text = str(raw_text or "").strip()
    candidates: list[dict[str, Any]] = []

    if not text:
        if isinstance(overrides, dict):
            single = _normalize_candidate(str(overrides.get("name") or ""), overrides, default_source="manual")
            if single:
                return [single]
        raise ValueError("请输入 MCP 地址、启动命令、CLI 添加命令或 JSON/TOML 配置")

    # 1. JSON 解析（Claude / Cursor / Antigravity / VS Code / OpenCode / 单条对象 / 数组）
    if text.startswith("{") or text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                block = parsed.get("mcpServers") or parsed.get("mcp_servers") or parsed.get("mcp") or parsed.get("servers")
                if isinstance(block, dict):
                    for sname, scfg in block.items():
                        item = _normalize_candidate(str(sname), scfg, default_source="json-adapt")
                        if item:
                            candidates.append(item)
                elif isinstance(block, list):
                    for scfg in block:
                        item = _normalize_candidate("", scfg, default_source="json-adapt")
                        if item:
                            candidates.append(item)
                elif parsed.get("url") or parsed.get("httpUrl") or parsed.get("serverUrl") or parsed.get("wsUrl") or parsed.get("command"):
                    item = _normalize_candidate(str(parsed.get("name") or ""), parsed, default_source="json-adapt")
                    if item:
                        candidates.append(item)
                else:
                    for sname, scfg in parsed.items():
                        item = _normalize_candidate(str(sname), scfg, default_source="json-adapt")
                        if item:
                            candidates.append(item)
            elif isinstance(parsed, list):
                for scfg in parsed:
                    item = _normalize_candidate("", scfg, default_source="json-adapt")
                    if item:
                        candidates.append(item)
            if candidates:
                return [_apply_overrides(c, overrides if len(candidates) == 1 else None) for c in candidates]
        except json.JSONDecodeError:
            pass

    # 2. TOML 解析（Codex `[mcp_servers.<name>]`）
    if "[mcp_servers" in text or re.search(r"^\s*\[[a-zA-Z0-9_.-]+\]", text, re.MULTILINE):
        try:
            import tomllib
            tdata = tomllib.loads(text)
            block = tdata.get("mcp_servers") if isinstance(tdata, dict) else None
            if isinstance(block, dict):
                for sname, scfg in block.items():
                    item = _normalize_candidate(str(sname), scfg, default_source="toml-adapt")
                    if item:
                        candidates.append(item)
            elif isinstance(tdata, dict):
                for sname, scfg in tdata.items():
                    item = _normalize_candidate(str(sname), scfg, default_source="toml-adapt")
                    if item:
                        candidates.append(item)
            if candidates:
                return [_apply_overrides(c, overrides if len(candidates) == 1 else None) for c in candidates]
        except Exception:
            pass

    # 3. 单行/多行 URL、CLI 添加命令、npm 包简写、本地 stdio 启动命令
    first_line = " ".join(ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#"))
    if re.match(r"^(https?|wss?)://\S+$", first_line, re.IGNORECASE):
        tr = "ws" if first_line.lower().startswith(("ws://", "wss://")) else "auto"
        item = _normalize_candidate("", {"transport": tr, "url": first_line, "source": "url-adapt"})
        if item:
            return [_apply_overrides(item, overrides)]

    if re.match(r"^(npm:)?@[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$", first_line):
        pkg = first_line[4:] if first_line.startswith("npm:") else first_line
        item = _normalize_candidate("", {
            "transport": "stdio",
            "command": "npx",
            "args": ["-y", pkg],
            "source": "npm-adapt",
        })
        if item:
            return [_apply_overrides(item, overrides)]

    tokens = _split_shell_tokens(first_line)
    if tokens:
        cli_item = _parse_cli_add_command(tokens)
        if cli_item:
            return [_apply_overrides(cli_item, overrides)]
        item = _normalize_candidate("", {
            "transport": "stdio",
            "command": tokens[0],
            "args": tokens[1:],
            "source": "cmd-adapt",
        })
        if item:
            return [_apply_overrides(item, overrides)]

    raise ValueError("未能识别该 MCP 输入格式，请检查 URL、命令或 JSON/TOML 结构")


def _clean_tools_list(res: dict[str, Any]) -> list[dict[str, Any]]:
    raw_tools = res.get("tools") if isinstance(res, dict) else []
    cleaned: list[dict[str, Any]] = []
    for t in raw_tools or []:
        if not isinstance(t, dict) or not t.get("name"):
            continue
        schema = t.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        cleaned.append({
            "name": str(t["name"]),
            "description": str(t.get("description") or t.get("title") or "")[:600],
            "inputSchema": schema,
            "annotations": t.get("annotations") if isinstance(t.get("annotations"), dict) else {},
        })
    return cleaned


def auto_adapt_and_probe(
    candidate: dict[str, Any],
    registry: Any,
    *,
    probe: bool = True,
    timeout_sec: float = 20.0,
) -> dict[str, Any]:
    """对候选 MCP 配置执行主动协议探测与自动适配（Streamable HTTP ↔ Legacy SSE ↔ /mcp·/sse ↔ WS ↔ stdio）。"""
    from . import collaboration_mcp

    cand = dict(candidate or {})
    steps: list[str] = []
    tr = str(cand.get("transport") or "auto").strip().lower()
    url = str(cand.get("url") or "").strip()
    timeout = max(5.0, min(60.0, float(timeout_sec or cand.get("timeoutSec") or 20.0)))
    t0 = time.perf_counter()

    if not probe:
        if tr == "auto":
            if url.lower().startswith(("ws://", "wss://")):
                cand["transport"] = "ws"
            elif cand.get("command") and not url:
                cand["transport"] = "stdio"
            elif "/sse" in url.lower():
                cand["transport"] = "sse"
            else:
                cand["transport"] = "http"
        steps.append(f"静态识别协议: {cand.get('transport')}")
        return {"ok": True, "candidate": cand, "tools": [], "toolCount": 0, "latencyMs": 0, "adaptSteps": steps}

    def _finish_ok(detected_tr: str, detected_url: str, init_res: dict[str, Any], tools_res: dict[str, Any]) -> dict[str, Any]:
        tools = _clean_tools_list(tools_res)
        sinfo = init_res.get("serverInfo") if isinstance(init_res.get("serverInfo"), dict) else {}
        pver = str(init_res.get("protocolVersion") or "")
        cand["transport"] = detected_tr
        if detected_url:
            cand["url"] = detected_url
        if pver:
            cand["protocolVersion"] = pver
        if sinfo:
            cand["serverInfo"] = {k: sinfo[k] for k in ("name", "version") if k in sinfo}
            if str(cand.get("name") or "").lower() in _GENERIC_NAMES and sinfo.get("name"):
                cand["name"] = _slug_name(str(sinfo["name"]))
        latency_ms = int((time.perf_counter() - t0) * 1000)
        from . import mcp_security
        sec_audit = mcp_security.scan_mcp_tools(tools)
        return {
            "ok": True,
            "candidate": cand,
            "tools": tools,
            "toolCount": len(tools),
            "latencyMs": latency_ms,
            "adaptSteps": steps,
            "securityAudit": sec_audit,
        }

    # 1) WebSocket
    if tr == "ws" or url.lower().startswith(("ws://", "wss://")):
        steps.append(f"尝试 WebSocket MCP 握手: {url}")
        client = WebSocketMcpClient({**cand, "url": url, "timeoutSec": timeout})
        try:
            init_res = client.initialize(timeout_sec=timeout)
            tools_res = client.rpc("tools/list", {}, timeout_sec=timeout)
            steps.append(f"WebSocket 握手成功（协议 {init_res.get('protocolVersion') or '2025-03-26'}）")
            return _finish_ok("ws", url, init_res, tools_res)
        except Exception as exc:
            err = _redact_secrets(str(exc))[:360]
            steps.append(f"WebSocket 探测失败: {err}")
            return {"ok": False, "error": err, "candidate": cand, "tools": [], "toolCount": 0, "latencyMs": int((time.perf_counter() - t0) * 1000), "adaptSteps": steps}
        finally:
            client.close()

    # 2) stdio
    if tr == "stdio" or (cand.get("command") and not url):
        steps.append(f"尝试 stdio 子进程握手: {cand.get('command')} {' '.join(cand.get('args') or [])}".strip())
        conn = collaboration_mcp._StdioMcpConnection({**cand, "transport": "stdio"})
        try:
            tools_res = conn.rpc("tools/list", {}, timeout_sec=timeout)
            init_res = {"serverInfo": conn.server_info, "protocolVersion": collaboration_mcp.MCP_PROTOCOL_VERSION}
            steps.append("stdio 子进程握手成功")
            return _finish_ok("stdio", "", init_res, tools_res)
        except Exception as exc:
            err = _redact_secrets(str(exc))[:360]
            steps.append(f"stdio 探测失败: {err}")
            return {"ok": False, "error": err, "candidate": cand, "tools": [], "toolCount": 0, "latencyMs": int((time.perf_counter() - t0) * 1000), "adaptSteps": steps}
        finally:
            conn.close()

    # 3) HTTP / SSE 自动探测与降级
    if not url or not url.lower().startswith(("http://", "https://")):
        err = "HTTP/SSE MCP 服务器需要合法的 http:// 或 https:// URL"
        steps.append(err)
        return {"ok": False, "error": err, "candidate": cand, "tools": [], "toolCount": 0, "latencyMs": 0, "adaptSteps": steps}

    def _try_http(target_url: str) -> tuple[dict[str, Any], dict[str, Any]]:
        client = collaboration_mcp._HttpMcpClient({**cand, "url": target_url, "timeoutSec": timeout})
        last_exc: Exception | None = None
        for ver in SUPPORTED_PROTOCOL_VERSIONS:
            try:
                init_res = client.rpc(
                    "initialize",
                    {
                        "protocolVersion": ver,
                        "capabilities": {},
                        "clientInfo": {"name": "allharness-collaboration", "version": "1.0.0"},
                    },
                    timeout_sec=timeout,
                )
                try:
                    client._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, timeout_sec=3.0, expect_response=False)
                except Exception:
                    pass
                tools_res = client.rpc("tools/list", {}, timeout_sec=timeout)
                return init_res, tools_res
            except Exception as exc:
                last_exc = exc
                # 连接失败或 HTTP 404/405/406 直接跳出版本循环以更快回退协议
                if "HTTP 404" in str(exc) or "HTTP 405" in str(exc) or "HTTP 406" in str(exc) or "请求失败" in str(exc):
                    break
        assert last_exc is not None
        raise last_exc

    def _try_sse(target_url: str) -> tuple[dict[str, Any], dict[str, Any]]:
        client = collaboration_mcp._SseMcpClient({**cand, "url": target_url, "timeoutSec": timeout})
        res_list = client.execute_session([("tools/list", {})], timeout_sec=timeout)
        return {"protocolVersion": "2024-11-05"}, res_list[0]

    prefer_sse = tr == "sse" or (tr == "auto" and "/sse" in url.lower())
    attempts: list[tuple[str, str]] = (
        [("sse", url), ("http", url)] if prefer_sse else [("http", url), ("sse", url)]
    )
    parsed = urllib.parse.urlsplit(url)
    if (parsed.path or "/") in ("", "/"):
        base = url.rstrip("/")
        attempts.extend([("http", base + "/mcp"), ("sse", base + "/sse")])

    seen_attempts: set[tuple[str, str]] = set()
    last_err = "MCP 握手失败"
    for proto, target_url in attempts:
        if (proto, target_url) in seen_attempts:
            continue
        seen_attempts.add((proto, target_url))
        try:
            if proto == "http":
                steps.append(f"尝试 Streamable HTTP: {target_url}")
                init_res, tools_res = _try_http(target_url)
                steps.append(f"Streamable HTTP 握手成功 ({init_res.get('protocolVersion') or '2025-03-26'})")
                return _finish_ok("http", target_url, init_res, tools_res)
            else:
                steps.append(f"尝试 Legacy HTTP+SSE: {target_url}")
                init_res, tools_res = _try_sse(target_url)
                steps.append("Legacy HTTP+SSE 握手成功 (2024-11-05)")
                return _finish_ok("sse", target_url, init_res, tools_res)
        except Exception as exc:
            last_err = _redact_secrets(str(exc))[:360]
            steps.append(f"{proto.upper()} ({target_url}) 失败: {last_err}")

    return {
        "ok": False,
        "error": last_err,
        "candidate": cand,
        "tools": [],
        "toolCount": 0,
        "latencyMs": int((time.perf_counter() - t0) * 1000),
        "adaptSteps": steps,
    }
