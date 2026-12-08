"""OS listener port attribution & loopback probe for worktrees (P2-1).

Inspired by ``stablyai/orca`` (``src/shared/workspace/ports/workspace-ports.ts``):
- TTL-cached (5s) non-blocking listener scan attributing listening TCP ports
  to worktrees via process ``cwd`` / command inspection (Windows ``CREATE_NO_WINDOW``).
- Normalizes wildcard binds (``0.0.0.0`` / ``[::]`` -> ``127.0.0.1`` connectHost).
- Extracts ``advertisedUrl`` strings from PTY/log output.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any
from urllib.request import Request, urlopen

try:
    import psutil  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional runtime speedup
    psutil = None

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_CACHE_LOCK = threading.Lock()
_PORT_CACHE: tuple[float, list[dict[str, Any]]] = (0.0, [])
_PORT_CACHE_OK = False
_CACHE_TTL_SEC = 5.0
_URL_RE = re.compile(r"https?://(?:127\.0\.0\.1|localhost|0\.0\.0\.0|\[::\]):(\d{2,5})(?:/[^\s\"'<>]*)?", re.IGNORECASE)


def normalize_connect_host(bind_host: str) -> str:
    h = str(bind_host or "").strip().strip("[]").lower()
    if h in ("0.0.0.0", "::", "*"):
        return "127.0.0.1"
    return h or "127.0.0.1"


def extract_advertised_urls(text: str) -> list[dict[str, Any]]:
    seen: set[int] = set()
    out: list[dict[str, Any]] = []
    for m in _URL_RE.finditer(str(text or "")):
        port = int(m.group(1))
        if port <= 0 or port > 65535 or port in seen:
            continue
        seen.add(port)
        out.append({"port": port, "url": f"http://127.0.0.1:{port}/", "raw": m.group(0)[:200]})
    return out


class PortProbeUnavailable(RuntimeError):
    """Raised in strict mode when all OS listening-port probe backends fail."""


def _norm_port_path(p: str) -> str:
    raw = str(p or "").strip()
    if not raw:
        return ""
    try:
        resolved = os.path.realpath(raw)
    except OSError:
        resolved = raw
    return os.path.normcase(resolved).replace("\\", "/").rstrip("/")


def _scan_listeners_raw(*, strict: bool = False) -> list[dict[str, Any]]:
    listeners: list[dict[str, Any]] = []
    backend_ok = False
    if os.name == "nt":
        if psutil is not None:
            try:
                proc_cache: dict[int, tuple[str, str]] = {}
                for conn in psutil.net_connections(kind="tcp"):
                    if conn.status != psutil.CONN_LISTEN or not conn.laddr:
                        continue
                    port = int(getattr(conn.laddr, "port", 0) or 0)
                    if port <= 0:
                        continue
                    bind = str(getattr(conn.laddr, "ip", "") or "127.0.0.1")
                    pid = int(conn.pid or 0)
                    cmd_s = ""
                    cwd_s = ""
                    if pid > 0:
                        if pid not in proc_cache:
                            resolved_cmd = ""
                            resolved_cwd = ""
                            try:
                                proc = psutil.Process(pid)
                                cmdline = proc.cmdline()
                                resolved_cmd = " ".join(str(x) for x in cmdline if x) if cmdline else ""
                                if not resolved_cmd:
                                    resolved_cmd = str(proc.exe() or "")
                                try:
                                    resolved_cwd = str(proc.cwd() or "")
                                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                                    resolved_cwd = ""
                            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                                resolved_cmd = ""
                                resolved_cwd = ""
                            proc_cache[pid] = (resolved_cmd, resolved_cwd)
                        cmd_s, cwd_s = proc_cache[pid]
                    listeners.append({
                        "port": port,
                        "pid": pid,
                        "bindHost": bind,
                        "connectHost": normalize_connect_host(bind),
                        "cwd": cwd_s,
                        "command": cmd_s[:500],
                    })
                backend_ok = True
                return listeners
            except Exception:
                listeners.clear()
        ps_cmd = (
            "$c=Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | "
            "Select-Object LocalAddress,LocalPort,OwningProcess; "
            "$p=@{}; Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | "
            "ForEach-Object { $p[[string]$_.ProcessId]=@{cmd=$_.CommandLine;exe=$_.ExecutablePath} }; "
            "$c | ForEach-Object { $pi=$p[[string]$_.OwningProcess]; "
            "[pscustomobject]@{LocalAddress=$_.LocalAddress;LocalPort=$_.LocalPort;OwningProcess=$_.OwningProcess;"
            "Cmd=if($pi){$pi.cmd}else{''};Exe=if($pi){$pi.exe}else{''}} } | ConvertTo-Json -Compress"
        )
        try:
            res = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_cmd],
                capture_output=True, text=True, timeout=6,
                stdin=subprocess.DEVNULL, creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0:
                backend_ok = True
                if res.stdout.strip():
                    raw = json.loads(res.stdout)
                    rows = raw if isinstance(raw, list) else ([raw] if isinstance(raw, dict) else [])
                    for r in rows:
                        port = int(r.get("LocalPort") or 0)
                        if port <= 0:
                            continue
                        bind = str(r.get("LocalAddress") or "127.0.0.1")
                        cmd_s = str(r.get("Cmd") or r.get("Exe") or "")
                        listeners.append({
                            "port": port,
                            "pid": int(r.get("OwningProcess") or 0),
                            "bindHost": bind,
                            "connectHost": normalize_connect_host(bind),
                            "cwd": "",
                            "command": cmd_s[:500],
                        })
        except Exception:
            pass
    else:
        try:
            res = subprocess.run(
                ["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-FnTp"],
                capture_output=True, text=True, timeout=4, stdin=subprocess.DEVNULL,
            )
            if res.returncode == 0:
                backend_ok = True
                cur_pid = 0
                for ln in res.stdout.splitlines():
                    if ln.startswith("p"):
                        cur_pid = int(ln[1:] or 0)
                    elif ln.startswith("n") and ":" in ln:
                        host, _, p_s = ln[1:].rpartition(":")
                        if p_s.isdigit():
                            cwd_s = ""
                            cmd_s = ""
                            if cur_pid > 0:
                                try:
                                    cwd_s = os.readlink(f"/proc/{cur_pid}/cwd")
                                except OSError:
                                    pass
                                try:
                                    cmd_s = Path(f"/proc/{cur_pid}/cmdline").read_bytes().replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
                                except OSError:
                                    pass
                            listeners.append({
                                "port": int(p_s),
                                "pid": cur_pid,
                                "bindHost": host or "127.0.0.1",
                                "connectHost": normalize_connect_host(host),
                                "cwd": cwd_s,
                                "command": cmd_s[:500],
                            })
        except Exception:
            pass
    if strict and not backend_ok:
        raise PortProbeUnavailable("all listening port probe backends failed")
    return listeners


def _scan_listeners_with_status() -> tuple[list[dict[str, Any]], bool]:
    try:
        return _scan_listeners_raw(strict=True), True
    except PortProbeUnavailable:
        return [], False


def list_listeners(*, force: bool = False, strict: bool = False) -> list[dict[str, Any]]:
    global _PORT_CACHE, _PORT_CACHE_OK
    now = time.time()
    with _CACHE_LOCK:
        if not force and (now - _PORT_CACHE[0]) < _CACHE_TTL_SEC:
            if not strict or _PORT_CACHE_OK:
                return [dict(x) for x in _PORT_CACHE[1]]
    rows, ok = _scan_listeners_with_status()
    with _CACHE_LOCK:
        _PORT_CACHE = (time.time(), rows)
        _PORT_CACHE_OK = ok
    if strict and not ok:
        raise PortProbeUnavailable("all listening port probe backends failed")
    return [dict(x) for x in rows]


def attribute_ports_to_worktrees(
    worktrees: list[dict[str, Any]],
    listeners: list[dict[str, Any]] | None = None,
    *,
    strict: bool = False,
) -> list[dict[str, Any]]:
    """Match listening TCP ports to worktree paths by cwd/command."""
    rows = list_listeners(strict=strict) if listeners is None else list(listeners)
    wt_norms: list[tuple[str, dict[str, Any]]] = []
    for wt in worktrees or ():
        p = str(wt.get("path") or "").strip()
        if not p:
            continue
        norm = _norm_port_path(p)
        if norm:
            wt_norms.append((norm, wt))
    wt_norms.sort(key=lambda pair: len(pair[0]), reverse=True)

    attributed: list[dict[str, Any]] = []
    for item in rows:
        cwd_norm = _norm_port_path(str(item.get("cwd") or ""))
        cmd_norm = os.path.normcase(str(item.get("command") or "")).replace("\\", "/")
        matched_wt = None
        confidence = "none"
        if cwd_norm:
            for norm, wt in wt_norms:
                if cwd_norm == norm or cwd_norm.startswith(norm + "/"):
                    matched_wt = wt
                    confidence = "cwd"
                    break
        if matched_wt is None and cmd_norm:
            for norm, wt in wt_norms:
                if (norm + "/") in cmd_norm or cmd_norm.endswith(norm) or (norm + " ") in cmd_norm or (norm + '"') in cmd_norm:
                    matched_wt = wt
                    confidence = "command"
                    break
        attributed.append({
            "port": int(item.get("port") or 0),
            "pid": int(item.get("pid") or 0),
            "bindHost": str(item.get("bindHost") or "127.0.0.1"),
            "connectHost": normalize_connect_host(str(item.get("bindHost") or "127.0.0.1")),
            "kind": "workspace" if matched_wt else "external",
            "confidence": confidence,
            "worktreePath": str(matched_wt.get("path") or "") if matched_wt else "",
            "worktreeName": str(matched_wt.get("name") or "") if matched_wt else "",
        })
    return attributed


def probe_local_port(port: int, *, timeout: float = 1.0) -> dict[str, Any]:
    p = int(port or 0)
    if p <= 0 or p > 65535:
        return {"ok": False, "error": "invalid_port"}
    url = f"http://127.0.0.1:{p}/"
    try:
        req = Request(url, method="GET")
        with urlopen(req, timeout=max(0.2, min(float(timeout or 1.0), 5.0))) as resp:
            return {"ok": True, "port": p, "status": int(resp.status)}
    except Exception as exc:
        return {"ok": False, "port": p, "error": str(exc)[:180]}


def dispatch(method: str, route: str, query: dict, body: bytes, auth: dict, is_local: bool, board: Any):
    if route == "/_board/api/worktrees/ports" and method == "GET":
        if not is_local or not auth or auth.get("role") not in ("operator", "viewer"):
            err = json.dumps({"ok": False, "error": "local authenticated session required"}).encode("utf-8")
            return (
                403,
                {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(err))},
                err,
            )
        from . import gateway_turbo, worktree_mgr

        def _compute_ports() -> list[dict[str, Any]]:
            wts = worktree_mgr.list_worktrees(board.repo_root, include_stats=False) if board else []
            return attribute_ports_to_worktrees(wts)

        ports = gateway_turbo.GLOBAL_CACHE.get_or_compute(
            "worktrees",
            ("ports", id(board)),
            _compute_ports,
            ttl=8.0,
            swr=20.0,
        )
        out = json.dumps({"ok": True, "ports": ports}, ensure_ascii=False).encode("utf-8")
        return (
            200,
            {"Content-Type": "application/json; charset=utf-8", "Content-Length": str(len(out))},
            out,
        )
    return None
