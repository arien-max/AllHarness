"""Host system inspection, process control, Windows services, network & power tools."""
from __future__ import annotations

import ctypes
import getpass
import json
import locale
import os
from pathlib import Path
import platform
import shutil
import socket
import subprocess
import time
from typing import Any
import urllib.request

from . import mcp_capture_win, mcp_host_auth

try:
    import psutil  # type: ignore
except Exception:
    psutil = None

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_PROTECTED_PROCESS_NAMES = frozenset({
    "system idle process", "system", "registry", "smss.exe", "csrss.exe",
    "wininit.exe", "services.exe", "lsass.exe", "winlogon.exe", "svchost.exe",
})
_REMOTE_LINK_PROCESS_HINTS = ("frpc", "maintenance-gateway", "allharness")
_CRITICAL_SERVICE_HINTS = ("frpc", "allharness", "lanmanserver", "rpcss", "dnscache", "dhcp", "netman", "bfe", "mpssvc")


def _is_admin() -> bool:
    if os.name == "nt":
        try:
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except Exception:
            return False
    return os.geteuid() == 0 if hasattr(os, "geteuid") else False


def exec_host_sysinfo(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Return host hardware, OS, CPU/RAM/disk/GPU/network/monitor/desktop posture."""
    err = mcp_host_auth.check_host_control(ctx, tool="host_sysinfo", action="read")
    if err:
        return {"ok": False, "error": err}

    info: dict[str, Any] = {
        "ok": True,
        "hostname": socket.gethostname(),
        "username": getpass.getuser(),
        "isAdmin": _is_admin(),
        "os": platform.platform(),
        "arch": platform.machine(),
        "python": platform.python_version(),
        "desktopState": mcp_capture_win.get_desktop_state(),
    }
    if psutil is not None:
        vm = psutil.virtual_memory()
        sm = psutil.swap_memory()
        info["cpu"] = {
            "physicalCores": psutil.cpu_count(logical=False),
            "logicalCores": psutil.cpu_count(logical=True),
            "percent": psutil.cpu_percent(interval=0.1),
        }
        info["memory"] = {
            "totalMB": round(vm.total / 1048576, 1),
            "availableMB": round(vm.available / 1048576, 1),
            "usedPercent": vm.percent,
            "swapTotalMB": round(sm.total / 1048576, 1),
        }
        info["uptimeSec"] = round(time.time() - psutil.boot_time(), 1)
        disks = []
        for p in psutil.disk_partitions(all=False):
            try:
                u = psutil.disk_usage(p.mountpoint)
                disks.append({"mount": p.mountpoint, "totalGB": round(u.total / (1024 ** 3), 2), "freeGB": round(u.free / (1024 ** 3), 2), "percent": u.percent})
            except OSError:
                pass
        info["disks"] = disks

    nvsmi = shutil.which("nvidia-smi")
    if nvsmi:
        try:
            cp = subprocess.run(
                [nvsmi, "--query-gpu=name,memory.total,memory.used,utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
                capture_output=True, text=True, timeout=4, creationflags=_CREATE_NO_WINDOW,
            )
            if cp.returncode == 0 and (cp.stdout or "").strip():
                gpus: list[dict[str, Any]] = []
                for ln in cp.stdout.splitlines():
                    if not ln.strip():
                        continue
                    cols = [c.strip() for c in ln.split(",")]
                    if len(cols) >= 5:
                        gpus.append({
                            "name": cols[0],
                            "memoryTotalMB": cols[1],
                            "memoryUsedMB": cols[2],
                            "utilizationPct": cols[3],
                            "temperatureC": cols[4],
                        })
                    else:
                        gpus.append({"raw": ln.strip()})
                info["gpus"] = gpus
        except Exception:
            pass
    return info


def exec_host_process(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """List, inspect, kill, suspend/resume, or spawn host processes."""
    action = str(args.get("action") or "list").strip().lower()
    err = mcp_host_auth.check_host_control(ctx, tool="host_process", action=action)
    if err:
        return {"ok": False, "error": err}
    if psutil is None:
        return {"ok": False, "error": "缺少 psutil 依赖"}

    if action == "list":
        sort_by = str(args.get("sortBy") or "memory").strip().lower()
        name_q = str(args.get("name") or "").strip().lower()
        pid_q = int(args.get("pid") or 0)
        port_q = int(args.get("port") or 0)
        port_pids: set[int] = set()
        if port_q > 0:
            try:
                for c in psutil.net_connections(kind="inet"):
                    if c.laddr and c.laddr.port == port_q and c.pid:
                        port_pids.add(int(c.pid))
            except psutil.AccessDenied:
                pass
        if sort_by == "cpu":
            for _p in psutil.process_iter():
                try:
                    _p.cpu_percent(None)
                except Exception:
                    pass
            time.sleep(0.1)
        rows: list[dict[str, Any]] = []
        for proc in psutil.process_iter(["pid", "name", "username", "memory_info", "cmdline"]):
            try:
                pi = proc.info
                pid = int(pi["pid"])
                pname = str(pi.get("name") or "")
                if pid_q and pid != pid_q:
                    continue
                if port_q and pid not in port_pids:
                    continue
                if name_q and name_q not in pname.lower():
                    continue
                mem_mb = round((pi["memory_info"].rss / 1048576.0), 1) if pi.get("memory_info") else 0.0
                cpu_val = round(proc.cpu_percent(None), 1) if sort_by == "cpu" else 0.0
                cmd = " ".join(pi.get("cmdline") or [])[:160]
                rows.append({"pid": pid, "name": pname, "memMB": mem_mb, "cpu": cpu_val, "cmd": cmd})
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        if sort_by == "pid":
            rows.sort(key=lambda r: r["pid"])
        elif sort_by == "cpu":
            rows.sort(key=lambda r: -r["cpu"])
        else:
            rows.sort(key=lambda r: -r["memMB"])
        lim = max(1, min(int(args.get("limit") or 60), 200))
        return {"ok": True, "count": len(rows), "processes": rows[:lim]}

    if action == "spawn":
        argv = args.get("argv")
        cmd = str(args.get("command") or "").strip()
        if not argv and not cmd:
            return {"ok": False, "error": "spawn 需要 argv 或 command"}
        cat_reason = mcp_host_auth.is_catastrophic_shell(cmd or " ".join(str(x) for x in (argv or [])))
        if cat_reason and not mcp_host_auth.parse_bool(args.get("confirm"), False):
            return {"ok": False, "error": f"高危不可逆操作拦截：{cat_reason}。如确认执行，请显式传入 confirm=true"}
        cwd = str(args.get("cwd") or "").strip() or str(Path.home())
        popen_args: Any = [str(x) for x in argv] if isinstance(argv, list) and argv else cmd
        proc = subprocess.Popen(
            popen_args,
            cwd=cwd,
            shell=not (isinstance(argv, list) and argv),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW | getattr(subprocess, "DETACHED_PROCESS", 0),
        )
        mcp_host_auth.record_host_audit(ctx, "host_process", "spawn", str(popen_args)[:120], True, f"pid={proc.pid}")
        return {"ok": True, "pid": proc.pid, "cwd": cwd}

    pid = int(args.get("pid") or 0)
    if pid <= 0:
        return {"ok": False, "error": f"{action} 需要有效 pid"}
    try:
        proc = psutil.Process(pid)
        if action == "detail":
            return {
                "ok": True,
                "pid": pid,
                "name": proc.name(),
                "exe": proc.exe(),
                "cwd": proc.cwd(),
                "status": proc.status(),
                "memMB": round(proc.memory_info().rss / 1048576.0, 1),
                "cmdline": proc.cmdline(),
                "threads": proc.num_threads(),
            }
        if action in ("kill", "terminate"):
            pname_low = proc.name().lower()
            if pid in (0, 4) or pname_low in _PROTECTED_PROCESS_NAMES:
                return {"ok": False, "error": f"安全策略拒绝终止核心系统进程: {proc.name()} (pid={pid})"}
            tree = mcp_host_auth.parse_bool(args.get("tree"), False)
            targets = proc.children(recursive=True) if tree else []
            targets.append(proc)
            self_pid = os.getpid()
            for p in targets:
                try:
                    p_cmd = " ".join(p.cmdline() or []).lower()
                    p_name = p.name().lower()
                    if p.pid == self_pid or any(h in p_name or h in p_cmd for h in _REMOTE_LINK_PROCESS_HINTS):
                        if not mcp_host_auth.parse_bool(args.get("confirm"), False):
                            return {"ok": False, "error": f"防失联拦截：目标包含远程控制/穿透进程 {p.name()} (pid={p.pid})，终止将导致远程失联。如确认请传 confirm=true"}
                except Exception:
                    pass
            for p in targets:
                try:
                    p.kill() if action == "kill" else p.terminate()
                except Exception:
                    pass
            mcp_host_auth.record_host_audit(ctx, "host_process", action, f"{proc.name()}(pid={pid})", True, f"tree={tree}")
            return {"ok": True, "pid": pid, "name": proc.name(), "action": action, "tree": tree}
        if action == "suspend":
            proc.suspend()
            mcp_host_auth.record_host_audit(ctx, "host_process", "suspend", f"pid={pid}", True, "suspended")
            return {"ok": True, "pid": pid, "suspended": True}
        if action == "resume":
            proc.resume()
            mcp_host_auth.record_host_audit(ctx, "host_process", "resume", f"pid={pid}", True, "resumed")
            return {"ok": True, "pid": pid, "resumed": True}
    except psutil.NoSuchProcess:
        return {"ok": False, "error": f"进程不存在: {pid}"}
    except psutil.AccessDenied as exc:
        return {"ok": False, "error": f"权限不足（可能需要管理员权限）: {exc}"}
    return {"ok": False, "error": f"未知 process action: {action}"}


def exec_host_service(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """List or control Windows Services and Scheduled Tasks."""
    action = str(args.get("action") or "list").strip().lower()
    confirm = mcp_host_auth.parse_bool(args.get("confirm"), False)
    name = str(args.get("name") or "").strip()
    need_conf = action in ("stop", "restart", "task_run")
    crit_hint = "（警告：该服务疑似影响远程连接/网络，停止后可能失联）" if (need_conf and any(h in name.lower() for h in _CRITICAL_SERVICE_HINTS)) else ""
    err = mcp_host_auth.check_host_control(
        ctx, tool="host_service", action=action,
        require_confirm=need_conf, confirm=confirm, confirm_reason=f"服务/任务控制 {action} {name}{crit_hint}",
    )
    if err:
        return {"ok": False, "error": err}
    if os.name != "nt":
        return {"ok": False, "error": "host_service 目前仅支持 Windows"}

    if action == "list" and psutil is not None:
        flt = str(args.get("filter") or "").strip().lower()
        svcs = []
        for s in psutil.win_service_iter():
            try:
                d = s.as_dict()
                if flt and flt not in str(d.get("name", "")).lower() and flt not in str(d.get("display_name", "")).lower():
                    continue
                svcs.append({"name": d.get("name"), "displayName": d.get("display_name"), "status": d.get("status"), "startType": d.get("start_type")})
            except Exception:
                continue
        return {"ok": True, "count": len(svcs), "services": svcs[:150]}

    if action in ("status", "start", "stop", "restart"):
        if not name:
            return {"ok": False, "error": f"{action} 需要服务 name"}
        ps_exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
        verb = {"status": "Get-Service", "start": "Start-Service", "stop": "Stop-Service", "restart": "Restart-Service"}[action]
        safe_n = name.replace("'", "''")
        cp = subprocess.run(
            [ps_exe, "-NoProfile", "-Command", f"{verb} -Name '{safe_n}' -PassThru | Select-Object Name,Status,StartType | ConvertTo-Json -Compress"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20, creationflags=_CREATE_NO_WINDOW,
        )
        ok = cp.returncode == 0
        mcp_host_auth.record_host_audit(ctx, "host_service", action, name, ok, (cp.stderr or "ok")[:120])
        return {"ok": ok, "output": (cp.stdout or "").strip(), "error": (cp.stderr or "").strip() if not ok else ""}

    if action in ("tasks_list", "task_run"):
        if action == "tasks_list":
            cp = subprocess.run(["schtasks", "/Query", "/FO", "CSV", "/NH"], capture_output=True, timeout=15, creationflags=_CREATE_NO_WINDOW)
            pref_enc = locale.getpreferredencoding(False) or "gbk"
            raw_b = cp.stdout or b""
            try:
                txt = raw_b.decode("utf-8")
            except UnicodeDecodeError:
                txt = raw_b.decode(pref_enc, errors="replace")
            lines = [ln for ln in txt.splitlines() if ln.strip()][:100]
            return {"ok": cp.returncode == 0, "tasks": lines}
        if not name:
            return {"ok": False, "error": "task_run 需要计划任务 name"}
        cp = subprocess.run(["schtasks", "/Run", "/TN", name], capture_output=True, timeout=15, creationflags=_CREATE_NO_WINDOW)
        mcp_host_auth.record_host_audit(ctx, "host_service", "task_run", name, cp.returncode == 0, f"rc={cp.returncode}")
        return {"ok": cp.returncode == 0, "task": name}

    return {"ok": False, "error": f"未知 service action: {action}"}


def exec_host_network(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Inspect listening ports with PID/process mapping, interfaces, proxy, or run TCP/HTTP probes."""
    action = str(args.get("action") or "ports").strip().lower()
    err = mcp_host_auth.check_host_control(ctx, tool="host_network", action=action)
    if err:
        return {"ok": False, "error": err}

    if action == "ports" and psutil is not None:
        port_flt = int(args.get("port") or 0)
        rows = []
        pid_names: dict[int, str] = {}
        try:
            conns = psutil.net_connections(kind="inet")
        except psutil.AccessDenied:
            return {"ok": False, "error": "权限不足，无法枚举全部网络连接（需管理员或本机权限）"}
        for c in conns:
            if not c.laddr:
                continue
            is_udp = c.type == socket.SOCK_DGRAM
            if not is_udp and c.status != "LISTEN":
                continue
            if port_flt and c.laddr.port != port_flt:
                continue
            pid = int(c.pid or 0)
            if pid and pid not in pid_names:
                try:
                    pid_names[pid] = psutil.Process(pid).name()
                except Exception:
                    pid_names[pid] = ""
            rows.append({"proto": "udp" if is_udp else "tcp", "ip": c.laddr.ip, "port": c.laddr.port, "pid": pid, "process": pid_names.get(pid, "")})
        rows.sort(key=lambda r: (r["port"], r["proto"]))
        return {"ok": True, "count": len(rows), "listening": rows[:200]}

    if action == "interfaces" and psutil is not None:
        ifaces = {}
        for name, addrs in psutil.net_if_addrs().items():
            ifaces[name] = [a.address for a in addrs if a.family in (socket.AF_INET, socket.AF_INET6)]
        return {"ok": True, "interfaces": ifaces}

    if action == "proxy":
        return {"ok": True, "proxies": urllib.request.getproxies()}

    if action == "probe":
        host = str(args.get("host") or "127.0.0.1").strip()
        port = int(args.get("port") or 0)
        url = str(args.get("url") or "").strip()
        t0 = time.perf_counter()
        if url:
            try:
                with urllib.request.urlopen(url, timeout=float(args.get("timeoutSec") or 5.0)) as r:
                    return {"ok": True, "url": url, "status": r.status, "latencyMs": round((time.perf_counter() - t0) * 1000.0, 2)}
            except Exception as exc:
                return {"ok": False, "url": url, "error": str(exc)}
        if port <= 0:
            return {"ok": False, "error": "probe 需要 url 或 host + port"}
        try:
            with socket.create_connection((host, port), timeout=float(args.get("timeoutSec") or 3.0)):
                return {"ok": True, "host": host, "port": port, "latencyMs": round((time.perf_counter() - t0) * 1000.0, 2)}
        except Exception as exc:
            return {"ok": False, "host": host, "port": port, "error": str(exc)}

    return {"ok": False, "error": f"未知 network action: {action}"}


def exec_host_power(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Host desktop notifications, display wake, lock, sleep/restart/shutdown (confirm=true gated)."""
    action = str(args.get("action") or "notify").strip().lower()
    confirm = mcp_host_auth.parse_bool(args.get("confirm"), False)
    dangerous = action in ("lock", "sleep", "hibernate", "restart", "shutdown")
    err = mcp_host_auth.check_host_control(
        ctx, tool="host_power", action=action,
        require_confirm=dangerous, confirm=confirm, confirm_reason=f"电源/锁屏操作 {action}",
    )
    if err:
        return {"ok": False, "error": err}
    if os.name != "nt":
        return {"ok": False, "error": "host_power 目前仅支持 Windows"}

    if action == "notify":
        title = str(args.get("title") or "AllHarness").replace("'", "''")
        msg = str(args.get("message") or "").replace("'", "''")
        ps = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
        script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            "$n.Visible = $true; "
            f"$n.ShowBalloonTip(4000, '{title}', '{msg}', [System.Windows.Forms.ToolTipIcon]::Info); "
            "Start-Sleep -Milliseconds 300; $n.Dispose()"
        )
        cp = subprocess.run([ps, "-NoProfile", "-Command", script], capture_output=True, text=True, timeout=8, creationflags=_CREATE_NO_WINDOW)
        ok = cp.returncode == 0
        mcp_host_auth.record_host_audit(ctx, "host_power", "notify", title[:60], ok, (cp.stderr or "ok")[:120])
        return {"ok": ok, "notified": ok, "error": (cp.stderr or "").strip() if not ok else ""}

    if action == "wake_display":
        ctypes.windll.user32.PostMessageW(0xFFFF, 0x0112, 0xF170, -1)
        mcp_host_auth.record_host_audit(ctx, "host_power", "wake_display", "display", True, "ok")
        return {"ok": True, "wokeDisplay": True}

    if action == "lock":
        ok = bool(ctypes.windll.user32.LockWorkStation())
        mcp_host_auth.record_host_audit(ctx, "host_power", "lock", "workstation", ok, f"locked={ok}")
        return {"ok": ok, "locked": ok}

    if action == "cancel_shutdown":
        cp = subprocess.run(["shutdown", "/a"], capture_output=True, creationflags=_CREATE_NO_WINDOW)
        mcp_host_auth.record_host_audit(ctx, "host_power", "cancel_shutdown", "host", cp.returncode == 0, f"rc={cp.returncode}")
        return {"ok": cp.returncode == 0}

    delay = max(0, min(int(args.get("delaySec") or 5), 3600))
    if action == "shutdown":
        cp = subprocess.run(["shutdown", "/s", "/t", str(delay)], capture_output=True, creationflags=_CREATE_NO_WINDOW)
        mcp_host_auth.record_host_audit(ctx, "host_power", "shutdown", "host", cp.returncode == 0, f"delay={delay}")
        return {"ok": cp.returncode == 0, "action": "shutdown", "delaySec": delay}
    if action == "restart":
        cp = subprocess.run(["shutdown", "/r", "/t", str(delay)], capture_output=True, creationflags=_CREATE_NO_WINDOW)
        mcp_host_auth.record_host_audit(ctx, "host_power", "restart", "host", cp.returncode == 0, f"delay={delay}")
        return {"ok": cp.returncode == 0, "action": "restart", "delaySec": delay}
    if action == "sleep":
        ok = bool(ctypes.windll.powrprof.SetSuspendState(0, 1, 0))
        mcp_host_auth.record_host_audit(ctx, "host_power", "sleep", "host", ok, f"suspend={ok}")
        return {"ok": ok, "action": "sleep"}
    if action == "hibernate":
        ok = bool(ctypes.windll.powrprof.SetSuspendState(1, 1, 0))
        mcp_host_auth.record_host_audit(ctx, "host_power", "hibernate", "host", ok, f"hibernate={ok}")
        return {"ok": ok, "action": "hibernate"}

    return {"ok": False, "error": f"未知 power action: {action}"}
