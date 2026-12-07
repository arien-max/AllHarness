"""Extended MCP tools for AllHarness Gateway: dev services, symbol refactor, env diagnostics, git platform & ship pipeline.

Kept in a dedicated module alongside mcp_fs.py and mcp_dev.py so every file stays
cohesive and well below the 2200-line repository budget.
"""
from __future__ import annotations

import ast
import atexit
from collections import deque
import fnmatch
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from . import mcp_dev, mcp_fast_search, mcp_fs, mcp_fs_cache, mcp_settings, mcp_tool_ergonomics

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,119}$")

# ---------------------------------------------------------------------------
# 1. Dev Service Manager (vite / springboot / npm dev)
# ---------------------------------------------------------------------------

_DEV_SERVICES_LOCK = threading.Lock()
_DEV_SERVICES: dict[str, dict[str, Any]] = {}
_VITE_PORTS = tuple(range(5173, 5191))
_PREVIEW_PORTS = tuple(range(4173, 4180))
_NODE_DEV_PORTS = tuple(range(3000, 3020))
_PYTHON_DEV_PORTS = tuple(range(8000, 8020))
_VERIFY_PORTS = tuple(range(18788, 18798))
_ASGI_APP_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.]*:[A-Za-z_][A-Za-z0-9_]*$")
_CUSTOM_NAME_RE = re.compile(r"^[A-Za-z0-9_.\-]{1,64}$")


def _service_key(project_key: str, name: str) -> str:
    return f"{project_key}:{name}"


def _tail_reader(proc: subprocess.Popen[str], buf: deque[str]) -> None:
    try:
        assert proc.stdout is not None
        for line in proc.stdout:
            buf.append(mcp_dev.redact_secrets_text(line.rstrip("\r\n")))
    except Exception:
        pass


def _terminate_process_tree(proc: subprocess.Popen[Any]) -> int | None:
    """Terminate a managed dev service and its child process tree."""
    if proc.poll() is not None:
        return proc.returncode
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                timeout=6,
                creationflags=_CREATE_NO_WINDOW,
            )
        else:
            os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            try:
                proc.wait(timeout=4)
                return proc.returncode
            except subprocess.TimeoutExpired:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
    except Exception:
        pass
    if proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
                proc.wait(timeout=2)
            except Exception:
                pass
    try:
        if proc.stdout is not None:
            proc.stdout.close()
    except Exception:
        pass
    return proc.poll()


def _cleanup_dev_services() -> None:
    with _DEV_SERVICES_LOCK:
        entries = list(_DEV_SERVICES.values())
    for entry in entries:
        proc = entry.get("proc")
        if proc is not None and proc.poll() is None:
            _terminate_process_tree(proc)


atexit.register(_cleanup_dev_services)


def is_managed_port_for_repo(port: int, project_root: str) -> bool:
    """Return True if a running dev_service on `port` belongs to `project_root`."""
    try:
        target_root = Path(project_root).resolve()
    except OSError:
        return False
    with _DEV_SERVICES_LOCK:
        entries = list(_DEV_SERVICES.values())
    for entry in entries:
        proc = entry.get("proc")
        if proc is None or proc.poll() is not None or entry.get("port") != port:
            continue
        for raw_dir in (entry.get("projectRoot"), entry.get("cwd")):
            if not raw_dir:
                continue
            try:
                cand = Path(str(raw_dir)).resolve()
            except OSError:
                continue
            if cand == target_root or target_root in cand.parents or cand in target_root.parents:
                return True
    return False


def _port_owner_hint(port: int) -> str:
    with _DEV_SERVICES_LOCK:
        for k, entry in _DEV_SERVICES.items():
            proc = entry.get("proc")
            if proc is not None and proc.poll() is None and entry.get("port") == port:
                proj_k = k.split(":", 1)[0]
                return f"（当前由项目 {proj_k} 的 {entry.get('service')} 占用，可先执行 stop）"
    return ""


def _pick_free_port(candidates: tuple[int, ...], requested: Any, label: str) -> tuple[int, str]:
    if requested is not None and requested != "":
        if type(requested) is not int or requested not in candidates:
            return 0, f"{label} 端口仅允许 {candidates[0]}–{candidates[-1]}"
        if _port_open(requested):
            return 0, f"端口 {requested} 已被占用{_port_owner_hint(requested)}，请更换端口或先停止占用进程"
        return requested, ""
    for p in candidates:
        if not _port_open(p):
            return p, ""
    return 0, f"{label} 可用隔离端口（{candidates[0]}–{candidates[-1]}）已全被占用"


def _detect_node_pm(target_dir: Path) -> tuple[str, str]:
    """Detect Node package manager from lockfiles (pnpm -> yarn -> bun -> npm)."""
    checks = [
        ("pnpm-lock.yaml", "pnpm"),
        ("yarn.lock", "yarn"),
        ("bun.lockb", "bun"),
        ("bun.lock", "bun"),
    ]
    for lock_name, pm in checks:
        if (target_dir / lock_name).is_file() or (target_dir.parent / lock_name).is_file():
            exe = shutil.which(f"{pm}.cmd" if os.name == "nt" else pm) or shutil.which(pm)
            if exe:
                return pm, exe
    npm_exe = shutil.which("npm.cmd" if os.name == "nt" else "npm") or shutil.which("npm") or ""
    return "npm", npm_exe


def _resolve_dev_service_spec(
    root: Path,
    name: str,
    *,
    port: int | None = None,
    proxy_port: int | None = None,
    app_target: str = "",
    sub_dir: str = "",
    custom_name: str = "",
) -> tuple[list[str] | None, str, int, dict[str, str], str]:
    """Return (cmd, cwd, chosen_port, extra_env, error) for a whitelisted dev service."""
    svc = str(name or "").strip().lower()
    if svc in ("vite", "npm_preview", "npm_dev"):
        fe_dir = root / "frontend"
        target_dir = fe_dir if (fe_dir / "package.json").is_file() else root
        if sub_dir:
            sd_path, _, sd_err = mcp_fs._resolve_safe_path(str(root), sub_dir, allow_root=True)
            if sd_err or sd_path is None or not sd_path.is_dir():
                return None, "", 0, {}, sd_err or f"目录不存在: {sub_dir}"
            target_dir = sd_path
        pm_name, pm_bin = _detect_node_pm(target_dir)
        if not pm_bin:
            return None, "", 0, {}, f"本机未找到 {pm_name} 可执行文件"
        scripts = mcp_dev._detect_npm_scripts(target_dir / "package.json")
        script_key = "preview" if svc == "npm_preview" else "dev"
        if script_key not in scripts:
            return None, "", 0, {}, f"{target_dir.name}/package.json 未定义 '{script_key}' 脚本"
        pool = _VITE_PORTS if svc == "vite" else (_PREVIEW_PORTS if svc == "npm_preview" else _NODE_DEV_PORTS)
        chosen_port, port_err = _pick_free_port(pool, port, svc)
        if port_err:
            return None, "", 0, {}, port_err
        extra_env: dict[str, str] = {}
        if proxy_port is not None:
            if type(proxy_port) is not int or proxy_port not in _VERIFY_PORTS:
                return None, "", 0, {}, "proxyPort 仅允许隔离验证端口 18788–18797"
            extra_env["VITE_PROXY_TARGET"] = f"http://127.0.0.1:{proxy_port}"
        run_prefix = [pm_bin, "run", script_key] if pm_name != "yarn" else [pm_bin, script_key]
        if svc in ("vite", "npm_preview"):
            sep = ["--"] if pm_name == "npm" else []
            cmd = [*run_prefix, *sep, "--host", "127.0.0.1", "--port", str(chosen_port), "--strictPort"]
        else:
            extra_env["PORT"] = str(chosen_port)
            extra_env["HOST"] = "127.0.0.1"
            cmd = run_prefix
        return cmd, str(target_dir), chosen_port, extra_env, ""

    if svc == "springboot":
        if not (root / "pom.xml").is_file():
            return None, "", 0, {}, "项目根目录不存在 pom.xml"
        mvn_bin = shutil.which("mvn.cmd" if os.name == "nt" else "mvn") or shutil.which("mvn")
        if not mvn_bin:
            return None, "", 0, {}, "本机未找到 mvn 可执行文件"
        chosen_port, port_err = _pick_free_port(_VERIFY_PORTS, port, "Spring Boot")
        if port_err:
            return None, "", 0, {}, port_err
        run_args = (
            f"--server.port={chosen_port} "
            f"--server.address=127.0.0.1"
        )
        cmd = [mvn_bin, "-B", "spring-boot:run", f"-Dspring-boot.run.arguments={run_args}"]
        return cmd, str(root), chosen_port, {}, ""

    if svc == "go_run":
        if not (root / "go.mod").is_file():
            return None, "", 0, {}, "项目根目录不存在 go.mod"
        go_bin = shutil.which("go")
        if not go_bin:
            return None, "", 0, {}, "本机未找到 go 可执行文件"
        pkg = str(app_target or ".").strip()
        if pkg != ".":
            _, clean_pkg, pkg_err = mcp_fs._resolve_safe_path(str(root), pkg, allow_root=True)
            if pkg_err:
                return None, "", 0, {}, pkg_err
            pkg = "./" + clean_pkg if clean_pkg else "."
        chosen_port, port_err = _pick_free_port(_PYTHON_DEV_PORTS, port, "go_run")
        if port_err:
            return None, "", 0, {}, port_err
        return [go_bin, "run", pkg], str(root), chosen_port, {"PORT": str(chosen_port), "HOST": "127.0.0.1"}, ""

    if svc == "cargo_run":
        if not (root / "Cargo.toml").is_file():
            return None, "", 0, {}, "项目根目录不存在 Cargo.toml"
        cargo_bin = shutil.which("cargo")
        if not cargo_bin:
            return None, "", 0, {}, "本机未找到 cargo 可执行文件"
        chosen_port, port_err = _pick_free_port(_PYTHON_DEV_PORTS, port, "cargo_run")
        if port_err:
            return None, "", 0, {}, port_err
        return [cargo_bin, "run"], str(root), chosen_port, {"PORT": str(chosen_port), "HOST": "127.0.0.1"}, ""

    if svc == "django":
        if not (root / "manage.py").is_file():
            return None, "", 0, {}, "项目根目录不存在 manage.py"
        chosen_port, port_err = _pick_free_port(_PYTHON_DEV_PORTS, port, "django")
        if port_err:
            return None, "", 0, {}, port_err
        return [sys.executable, "manage.py", "runserver", f"127.0.0.1:{chosen_port}"], str(root), chosen_port, {}, ""

    if svc == "flask":
        app_spec = str(app_target or "app").strip()
        if not re.match(r"^[A-Za-z_][A-Za-z0-9_.:]{0,100}$", app_spec):
            return None, "", 0, {}, "flask appTarget 格式非法"
        chosen_port, port_err = _pick_free_port(_PYTHON_DEV_PORTS, port, "flask")
        if port_err:
            return None, "", 0, {}, port_err
        return [sys.executable, "-m", "flask", "--app", app_spec, "run", "--host", "127.0.0.1", "--port", str(chosen_port)], str(root), chosen_port, {}, ""

    if svc == "python_http":
        run_dir = root
        if sub_dir:
            sd_path, _, sd_err = mcp_fs._resolve_safe_path(str(root), sub_dir, allow_root=True)
            if sd_err or sd_path is None or not sd_path.is_dir():
                return None, "", 0, {}, sd_err or f"目录不存在: {sub_dir}"
            run_dir = sd_path
        chosen_port, port_err = _pick_free_port(_PYTHON_DEV_PORTS, port, "python_http")
        if port_err:
            return None, "", 0, {}, port_err
        cmd = [sys.executable, "-m", "http.server", str(chosen_port), "--bind", "127.0.0.1"]
        return cmd, str(run_dir), chosen_port, {}, ""

    if svc == "uvicorn":
        app_spec = str(app_target or "").strip()
        if not _ASGI_APP_RE.match(app_spec):
            return None, "", 0, {}, "uvicorn 需要合法的 appTarget（如 app.main:app）"
        run_dir = root
        if sub_dir:
            sd_path, _, sd_err = mcp_fs._resolve_safe_path(str(root), sub_dir, allow_root=True)
            if sd_err or sd_path is None or not sd_path.is_dir():
                return None, "", 0, {}, sd_err or f"目录不存在: {sub_dir}"
            run_dir = sd_path
        chosen_port, port_err = _pick_free_port(_PYTHON_DEV_PORTS, port, "uvicorn")
        if port_err:
            return None, "", 0, {}, port_err
        cmd = [sys.executable, "-m", "uvicorn", app_spec, "--host", "127.0.0.1", "--port", str(chosen_port)]
        return cmd, str(run_dir), chosen_port, {}, ""

    if svc == "custom":
        cname = str(custom_name or "").strip()
        if not _CUSTOM_NAME_RE.match(cname):
            return None, "", 0, {}, "custom 服务需要合法的 customName（配置在 .allharness/dev-services.json）"
        cfg_file = root / ".allharness" / "dev-services.json"
        if not cfg_file.is_file() or cfg_file.is_symlink():
            return None, "", 0, {}, "项目未配置 .allharness/dev-services.json 白名单"
        try:
            cfg_data = json.loads(cfg_file.read_text(encoding="utf-8"))
        except Exception as exc:
            return None, "", 0, {}, f"解析 .allharness/dev-services.json 失败: {type(exc).__name__}"
        spec = (cfg_data.get("services") or {}).get(cname) if isinstance(cfg_data, dict) else None
        if not isinstance(spec, dict) or not isinstance(spec.get("cmd"), list) or not spec["cmd"]:
            return None, "", 0, {}, f".allharness/dev-services.json 中未找到 services.{cname}.cmd"
        cmd_list = [str(x) for x in spec["cmd"] if isinstance(x, (str, int, float))]
        if not cmd_list:
            return None, "", 0, {}, "custom cmd 不能为空"
        run_dir = root
        if spec.get("cwd"):
            sd_path, _, sd_err = mcp_fs._resolve_safe_path(str(root), str(spec["cwd"]), allow_root=True)
            if sd_err or sd_path is None or not sd_path.is_dir():
                return None, "", 0, {}, sd_err or "custom cwd 非法"
            run_dir = sd_path
        chosen_port, port_err = _pick_free_port(_NODE_DEV_PORTS + _PYTHON_DEV_PORTS, port or spec.get("port"), f"custom:{cname}")
        if port_err:
            return None, "", 0, {}, port_err
        cmd_list = [x.replace("{port}", str(chosen_port)) for x in cmd_list]
        return cmd_list, str(run_dir), chosen_port, {"PORT": str(chosen_port), "HOST": "127.0.0.1"}, ""

    return None, "", 0, {}, f"不支持的开发服务: {svc!r}"


def exec_dev_service(args: dict[str, Any], ctx) -> dict[str, Any]:
    """List, inspect, start, stop, wait_ready, or read logs of whitelisted local dev services."""
    action = str(args.get("action") or "status").strip().lower()
    if action not in ("list", "status", "start", "stop", "logs", "wait_ready"):
        return {"ok": False, "error": f"不支持的 dev_service 动作: {action!r}"}

    is_write = action in ("start", "stop")
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=is_write, tool="dev_service", workspace_mode=ws_mode, task_id=task_id
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    if is_write and (ctx.readonly or ctx.role != "operator"):
        return {"ok": False, "error": "当前会话为只读权限，无法启停开发服务"}

    cfg = mcp_settings.get_store(ctx.board).get()
    if is_write and not ctx.is_local and not (cfg.get("allowRemote") and cfg.get("allowRemoteWrite")):
        return {"ok": False, "error": "网关未开启「允许远程修改本地文件」，无法远程启停开发服务"}

    root = Path(proj["root"]).resolve()
    if action == "list":
        available: list[str] = ["python_http"]
        for pkg_dir in (root / "frontend", root):
            if (pkg_dir / "package.json").is_file():
                sc = mcp_dev._detect_npm_scripts(pkg_dir / "package.json")
                if "dev" in sc:
                    for s in ("vite", "npm_dev"):
                        if s not in available:
                            available.append(s)
                if "preview" in sc and "npm_preview" not in available:
                    available.append("npm_preview")
        if (root / "pom.xml").is_file():
            available.append("springboot")
        if (root / "go.mod").is_file():
            available.append("go_run")
        if (root / "Cargo.toml").is_file():
            available.append("cargo_run")
        if (root / "manage.py").is_file():
            available.append("django")
        if (root / "pyproject.toml").is_file() or (root / "requirements.txt").is_file():
            available.extend(["uvicorn", "flask"])
        if (root / ".allharness" / "dev-services.json").is_file():
            available.append("custom")
        with _DEV_SERVICES_LOCK:
            running = []
            for k, entry in list(_DEV_SERVICES.items()):
                if not k.startswith(proj["key"] + ":"):
                    continue
                proc = entry["proc"]
                alive = proc.poll() is None
                port_val = entry.get("port")
                running.append({
                    "service": entry["service"],
                    "pid": proc.pid,
                    "port": port_val,
                    "url": f"http://127.0.0.1:{port_val}" if port_val else "",
                    "running": alive,
                    "exitCode": None if alive else proc.returncode,
                    "cwd": entry["cwd"],
                    "startedAt": entry["startedAt"],
                })
        return {"ok": True, "project": proj["key"], "available": available, "services": running}

    svc_name = str(args.get("service") or "vite").strip().lower()
    key = _service_key(proj["key"], svc_name)

    if action == "wait_ready":
        from . import mcp_observe

        health_path = str(args.get("healthPath") or "/").strip()
        if not health_path.startswith("/") or health_path.startswith("//") or ".." in health_path or any(ord(c) < 32 for c in health_path) or len(health_path) > 300:
            return {"ok": False, "error": "healthPath 必须为合法站内绝对路径"}
        timeout_sec = max(1, min(int(args.get("timeoutSec") or 30), 180))
        with _DEV_SERVICES_LOCK:
            entry = _DEV_SERVICES.get(key)
        target_port = entry.get("port") if entry else args.get("port")
        if type(target_port) is not int or target_port not in mcp_observe._PORTS:
            return {"ok": False, "error": f"请先启动 '{svc_name}' 或指定合法的开发端口"}
        if not entry and (not getattr(ctx, "is_local", True) or getattr(ctx, "role", "operator") != "operator"):
            if not mcp_observe._port_owned_by_project(target_port, str(root)):
                return {"ok": False, "error": "端口进程不属于授权项目，或无法验证其归属"}

        deadline = time.monotonic() + timeout_sec
        t0 = time.perf_counter()
        while True:
            if entry is not None:
                proc = entry["proc"]
                if proc.poll() is not None:
                    return {
                        "ok": False,
                        "ready": False,
                        "exited": True,
                        "exitCode": proc.returncode,
                        "port": target_port,
                        "tailLogs": list(entry["logs"])[-30:],
                        "error": f"服务 '{svc_name}' 在就绪前已退出 (exit={proc.returncode})",
                    }
            try:
                conn = http.client.HTTPConnection("127.0.0.1", target_port, timeout=1.5)
                try:
                    conn.request("GET", health_path, headers={"User-Agent": "AllHarness-Ready/1"})
                    resp = conn.getresponse()
                    resp.read(1024)
                    if resp.status < 500:
                        waited_ms = round((time.perf_counter() - t0) * 1000)
                        mcp_fs._step(ctx, "service_ready", f"服务就绪 ({svc_name})", target=f":{target_port}{health_path}", duration_ms=float(waited_ms), detail=f"status={resp.status}")
                        return {
                            "ok": True,
                            "ready": True,
                            "project": proj["key"],
                            "service": svc_name,
                            "port": target_port,
                            "url": f"http://127.0.0.1:{target_port}{health_path}",
                            "status": resp.status,
                            "waitedMs": waited_ms,
                        }
                finally:
                    conn.close()
            except Exception:
                pass
            if time.monotonic() >= deadline:
                break
            time.sleep(0.25)

        waited_ms = round((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "ready": False,
            "port": target_port,
            "waitedMs": waited_ms,
            "tailLogs": list(entry["logs"])[-20:] if entry is not None else [],
            "error": f"等待服务就绪超时（>{timeout_sec}s）",
        }

    if action == "status":
        with _DEV_SERVICES_LOCK:
            entry = _DEV_SERVICES.get(key)
            if not entry:
                return {"ok": True, "project": proj["key"], "service": svc_name, "running": False, "pid": None, "port": None, "url": ""}
            proc = entry["proc"]
            alive = proc.poll() is None
            port_val = entry.get("port")
            return {
                "ok": True,
                "project": proj["key"],
                "service": svc_name,
                "running": alive,
                "pid": proc.pid,
                "port": port_val,
                "url": f"http://127.0.0.1:{port_val}" if port_val else "",
                "exitCode": None if alive else proc.returncode,
                "cwd": entry["cwd"],
                "startedAt": entry["startedAt"],
                "logLines": len(entry["logs"]),
            }

    if action == "logs":
        tail = max(10, min(int(args.get("tailLines") or 80), 400))
        with _DEV_SERVICES_LOCK:
            entry = _DEV_SERVICES.get(key)
            if not entry:
                return {"ok": False, "error": f"服务 '{svc_name}' 尚未通过 dev_service 启动"}
            lines = list(entry["logs"])[-tail:]
            proc = entry["proc"]
            alive = proc.poll() is None
            port_val = entry.get("port")
        return {
            "ok": True,
            "project": proj["key"],
            "service": svc_name,
            "running": alive,
            "port": port_val,
            "lines": lines,
        }

    if action == "stop":
        with _DEV_SERVICES_LOCK:
            entry = _DEV_SERVICES.get(key)
            if not entry:
                return {"ok": True, "project": proj["key"], "service": svc_name, "stopped": False, "message": "服务未运行"}
            proc = entry["proc"]
        code = _terminate_process_tree(proc)
        with _DEV_SERVICES_LOCK:
            _DEV_SERVICES.pop(key, None)
        mcp_fs._step(ctx, "service_action", f"停止开发服务 ({svc_name})", target=svc_name, detail=f"exit={code}")
        mcp_fs._audit(ctx, "dev_service", proj["key"], f"stop:{svc_name}", "write", True, f"exit={code}")
        return {"ok": True, "project": proj["key"], "service": svc_name, "stopped": True, "exitCode": code}

    # action == "start"
    with _DEV_SERVICES_LOCK:
        existing = _DEV_SERVICES.get(key)
        if existing and existing["proc"].poll() is None:
            port_val = existing.get("port")
            return {
                "ok": True,
                "project": proj["key"],
                "service": svc_name,
                "alreadyRunning": True,
                "pid": existing["proc"].pid,
                "port": port_val,
                "url": f"http://127.0.0.1:{port_val}" if port_val else "",
            }

    cmd, run_cwd, chosen_port, extra_env, spec_err = _resolve_dev_service_spec(
        root,
        svc_name,
        port=args.get("port"),
        proxy_port=args.get("proxyPort"),
        app_target=str(args.get("appTarget") or ""),
        sub_dir=str(args.get("subDir") or ""),
        custom_name=str(args.get("customName") or ""),
    )
    if spec_err or cmd is None:
        return {"ok": False, "error": spec_err}

    env = mcp_dev._scrubbed_env()
    if extra_env:
        env.update(extra_env)
    win_flags = (_CREATE_NO_WINDOW | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)) if os.name == "nt" else 0
    with _DEV_SERVICES_LOCK:
        existing = _DEV_SERVICES.get(key)
        if existing and existing["proc"].poll() is None:
            port_val = existing.get("port")
            return {
                "ok": True,
                "project": proj["key"],
                "service": svc_name,
                "alreadyRunning": True,
                "pid": existing["proc"].pid,
                "port": port_val,
                "url": f"http://127.0.0.1:{port_val}" if port_val else "",
            }
        buf: deque[str] = deque(maxlen=500)
        proc = subprocess.Popen(
            cmd,
            cwd=run_cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=win_flags,
            start_new_session=(os.name != "nt"),
        )
        t = threading.Thread(target=_tail_reader, args=(proc, buf), daemon=True)
        t.start()
        _DEV_SERVICES[key] = {
            "service": svc_name,
            "proc": proc,
            "logs": buf,
            "cwd": run_cwd,
            "projectRoot": str(root),
            "port": chosen_port,
            "startedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
    mcp_fs._step(ctx, "service_action", f"启动开发服务 ({svc_name})", target=svc_name, detail=f"pid={proc.pid} port={chosen_port}")
    mcp_fs._audit(ctx, "dev_service", proj["key"], f"start:{svc_name}", "write", True, f"pid={proc.pid} port={chosen_port}")
    return {
        "ok": True,
        "project": proj["key"],
        "service": svc_name,
        "pid": proc.pid,
        "port": chosen_port,
        "url": f"http://127.0.0.1:{chosen_port}",
        "cwd": run_cwd,
    }


# ---------------------------------------------------------------------------
# 2. Symbol Intelligence & Safe Multi-File Rename
# ---------------------------------------------------------------------------

_JS_DEF_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\s+([A-Za-z_$][A-Za-z0-9_$]*)|class\s+([A-Za-z_$][A-Za-z0-9_$]*)|(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?(?:\(|[A-Za-z_$][A-Za-z0-9_$]*\s*=>|function))"
)
_JAVA_DEF_RE = re.compile(
    r"^\s*(?:public|protected|private|static|final|abstract|synchronized|\s)*"
    r"(?:class|interface|enum|record)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
_JAVA_METHOD_RE = re.compile(
    r"^\s*(?:public|protected|private|static|final|synchronized|abstract)\s+[\w<>?\[\],\s]+\s+([A-Za-z_][A-Za-z0-9_]*)\s*\("
)
_SKIP_DIRS = frozenset({".git", "node_modules", "target", "dist", "build", "__pycache__", ".venv", "venv", "work", "logs", "var"})
_CODE_EXTS = frozenset({".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".java"})


def _outline_file(file_path: Path, rel_posix: str) -> list[dict[str, Any]]:
    return mcp_fast_search.cached_outline_file(file_path, rel_posix)


def _parse_task_id(args: dict[str, Any]) -> int:
    try:
        return max(0, int(args.get("taskId") or 0))
    except (TypeError, ValueError):
        return 0


def _iter_code_files(base_dir: Path, root: Path, limit: int = 5000):
    count = 0
    if base_dir.is_file():
        if base_dir.suffix.lower() in _CODE_EXTS:
            rel = base_dir.relative_to(root).as_posix()
            if not mcp_fs._is_denied_rel(rel):
                yield base_dir, rel
        return
    for cur, dirs, files in os.walk(base_dir):
        dirs[:] = [d for d in dirs if d not in _SKIP_DIRS and not d.startswith(".")]
        for fn in files:
            p = Path(cur) / fn
            if p.suffix.lower() not in _CODE_EXTS:
                continue
            rel = p.relative_to(root).as_posix()
            if mcp_fs._is_denied_rel(rel):
                continue
            yield p, rel
            count += 1
            if count >= limit:
                return


def _candidate_code_files(
    target: Path, root: Path, rel_posix: str, sym_name: str, fallback_limit: int = 5000
) -> tuple[list[tuple[Path, str]], bool]:
    if target.is_file():
        if target.suffix.lower() in _CODE_EXTS and not mcp_fs._is_denied_rel(rel_posix):
            return [(target, rel_posix)], False
        return [], False

    rg_bin = shutil.which("rg")
    if rg_bin:
        rel_target = rel_posix if (rel_posix and rel_posix != ".") else "."
        cmd = [
            rg_bin,
            "--files-with-matches",
            "--color",
            "never",
            "-w",
            "--no-messages",
            "--no-ignore-parent",
        ]
        for d in sorted(_SKIP_DIRS):
            cmd.extend(["--glob", f"!{d}/**"])
        for p in mcp_fs.DENY_PATH_PREFIXES:
            cmd.extend(["--glob", f"!{p}/**"])
        cmd.extend(["--", sym_name, rel_target])
        try:
            proc = mcp_dev._run_proc(cmd, cwd=str(root), timeout=15)
            if proc.returncode in (0, 1):
                cands: list[tuple[Path, str]] = []
                seen: set[str] = set()
                for raw_ln in (proc.stdout or "").splitlines():
                    norm = raw_ln.strip().replace("\\", "/")
                    while norm.startswith("./"):
                        norm = norm[2:]
                    if not norm or norm in seen:
                        continue
                    seen.add(norm)
                    if Path(norm).suffix.lower() not in _CODE_EXTS:
                        continue
                    if mcp_fs._is_denied_rel(norm):
                        continue
                    fp = (root / norm).resolve()
                    if (fp == root or root in fp.parents) and fp.is_file():
                        cands.append((fp, fp.relative_to(root).as_posix()))
                cands.sort(key=lambda item: item[1])
                return cands, False
        except Exception:
            pass

    items = list(_iter_code_files(target, root, limit=fallback_limit + 1))
    if len(items) > fallback_limit:
        return items[:fallback_limit], True
    return items, False


def exec_code_symbols(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Read-only symbol intelligence: outline a file, find definitions, or find references."""
    action = str(args.get("action") or "outline").strip().lower()
    if action not in ("outline", "definition", "references"):
        return {"ok": False, "error": f"不支持的 code_symbols 动作: {action!r}"}

    rel_arg, eff_proj, conflict_err = mcp_tool_ergonomics.resolve_project_path_arg(
        str(args.get("path") or ".").strip(), str(args.get("project") or ""), ctx
    )
    if conflict_err:
        return {"ok": False, "error": conflict_err}
    workspace_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx,
        eff_proj,
        write=False,
        tool="code_symbols",
        rel_path=rel_arg,
        workspace_mode=workspace_mode,
        task_id=task_id,
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    root = Path(proj["root"]).resolve()
    rel_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], rel_arg)
    target, rel_posix, path_err = mcp_fs._resolve_safe_path(proj["root"], rel_norm, allow_root=True)
    if path_err or target is None or not target.exists():
        return {"ok": False, "error": path_err or f"路径不存在: {rel_arg}"}

    if action == "outline":
        if not target.is_file():
            return {"ok": False, "error": "outline 需要指定单个代码文件路径"}
        syms = _outline_file(target, rel_posix)
        mcp_fs._step(ctx, "scan_symbols", "提取文件符号大纲", target=rel_posix, detail=f"symbols={len(syms)}")
        mcp_fs._audit(ctx, "code_symbols", proj["key"], rel_posix, "read", True, f"outline={len(syms)}")
        return {"ok": True, "project": proj["key"], "path": rel_posix, "symbols": syms[:300]}

    sym_name = str(args.get("symbol") or "").strip()
    if not sym_name or not _IDENT_RE.match(sym_name):
        return {"ok": False, "error": "symbol 必须为合法标识符"}
    max_results = max(1, min(int(args.get("maxResults") or 100), 300))

    candidates, scan_truncated = _candidate_code_files(target, root, rel_posix, sym_name)

    if action == "definition":
        hits: list[dict[str, Any]] = []
        hit_cap = False
        for fp, rpos in candidates:
            for s in _outline_file(fp, rpos):
                if s["name"] == sym_name:
                    if len(hits) >= max_results:
                        hit_cap = True
                        break
                    hits.append(s)
            if hit_cap:
                break
        truncated = bool(scan_truncated or hit_cap)
        mcp_fs._step(ctx, "scan_symbols", "查找符号定义", target=sym_name, detail=f"hits={len(hits)} files={len(candidates)}")
        mcp_fs._audit(ctx, "code_symbols", proj["key"], sym_name, "read", True, f"def={len(hits)}")
        return {"ok": True, "project": proj["key"], "symbol": sym_name, "truncated": truncated, "definitions": hits}

    # references
    refs, hit_cap = mcp_fast_search.fast_code_references(
        target, root, rel_posix, sym_name, max_results, skip_dirs=_SKIP_DIRS, code_exts=_CODE_EXTS
    )
    truncated = bool(hit_cap)
    mcp_fs._step(ctx, "scan_symbols", "查找符号引用", target=sym_name, detail=f"refs={len(refs)}")
    mcp_fs._audit(ctx, "code_symbols", proj["key"], sym_name, "read", True, f"refs={len(refs)}")
    return {"ok": True, "project": proj["key"], "symbol": sym_name, "truncated": truncated, "references": refs}


def exec_code_rename_symbol(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Word-boundary-safe multi-file symbol rename (dryRun defaults to True)."""
    old_name = str(args.get("oldName") or "").strip()
    new_name = str(args.get("newName") or "").strip()
    if not _IDENT_RE.match(old_name) or not _IDENT_RE.match(new_name):
        return {"ok": False, "error": "oldName 与 newName 必须为合法标识符"}
    if old_name == new_name:
        return {"ok": False, "error": "oldName 与 newName 不能相同"}

    dry_run = bool(args.get("dryRun", True))
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    verify_syntax = args.get("verifySyntax")
    raw_paths = args.get("paths")
    str_paths: list[str] = []
    eff_proj = str(args.get("project") or "")
    if isinstance(raw_paths, list):
        for x in raw_paths:
            if isinstance(x, str) and str(x).strip():
                rp, ep, ce = mcp_tool_ergonomics.resolve_project_path_arg(str(x), eff_proj, ctx)
                if ce:
                    return {"ok": False, "error": ce}
                if ep and not eff_proj:
                    eff_proj = ep
                str_paths.append(rp)

    if not str_paths:
        scope_arg, ep_sc, ce_sc = mcp_tool_ergonomics.resolve_project_path_arg(
            str(args.get("path") or ".").strip(), eff_proj, ctx
        )
        if ce_sc:
            return {"ok": False, "error": ce_sc}
        if ep_sc and not eff_proj:
            eff_proj = ep_sc
        glob_pat = str(args.get("glob") or "").strip().lower()
        proj_ro, err_ro = mcp_fs._resolve_project(
            ctx, eff_proj, write=False, tool="code_rename_symbol",
            rel_path=scope_arg, workspace_mode=ws_mode, task_id=task_id,
        )
        if err_ro or proj_ro is None:
            return {"ok": False, "error": err_ro}
        root_ro = Path(proj_ro["root"]).resolve()
        scope_norm = mcp_tool_ergonomics.normalize_rel_path_for_root(proj_ro["root"], scope_arg)
        tgt_ro, rel_ro, perr_ro = mcp_fs._resolve_safe_path(proj_ro["root"], scope_norm, allow_root=True)
        if perr_ro or tgt_ro is None or not tgt_ro.exists():
            return {"ok": False, "error": perr_ro or f"路径不存在: {scope_arg}"}
        cands, _ = _candidate_code_files(tgt_ro, root_ro, rel_ro, old_name)
        for _, rpos in cands:
            if glob_pat and not (fnmatch.fnmatch(rpos.lower(), glob_pat) or fnmatch.fnmatch(Path(rpos).name.lower(), glob_pat)):
                continue
            str_paths.append(rpos)
            if len(str_paths) >= 50:
                break
        if not str_paths:
            return {"ok": True, "project": proj_ro["key"], "dryRun": dry_run, "oldName": old_name, "newName": new_name, "filesChanged": 0, "totalReplacements": 0, "changes": []}

    proj, err = mcp_dev._resolve_paths_with_task(
        mcp_fs, ctx, eff_proj, str_paths, write=not dry_run, tool="code_rename_symbol", workspace_mode=ws_mode, task_id=task_id
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    norm_str_paths = [mcp_tool_ergonomics.normalize_rel_path_for_root(proj["root"], p) for p in str_paths]
    safe_paths, p_err = mcp_dev._validate_check_paths(proj["root"], norm_str_paths, allow_root=False, max_items=50)
    if p_err or not safe_paths:
        return {"ok": False, "error": p_err or "paths 非法"}

    root = Path(proj["root"]).resolve()
    rx = re.compile(rf"\b{re.escape(old_name)}\b")
    changes: list[dict[str, Any]] = []
    total_replacements = 0
    pending_writes: list[tuple[Path, str, str, str, int]] = []

    t_ren = time.perf_counter()
    for rel in safe_paths:
        fp = (root / rel).resolve()
        if not fp.is_file():
            continue
        raw_bytes = fp.read_bytes()
        text = raw_bytes.decode("utf-8", errors="replace")
        new_text, count = rx.subn(new_name, text)
        if count == 0:
            continue
        lf_before = text.replace("\r\n", "\n")
        lf_after = new_text.replace("\r\n", "\n")
        syn_ok, syn_err, _ = mcp_tool_ergonomics.check_write_syntax_gate(rel, lf_before, lf_after, verify_syntax)
        if not syn_ok and syn_err is not None:
            return {"ok": False, "error": f"重命名导致 {rel} 语法错误: {syn_err.get('message')}", "syntaxError": syn_err}
        total_replacements += count
        changes.append({"path": rel, "replacements": count, "diffPreview": mcp_fs._build_diff_preview(lf_before, lf_after)})
        pending_writes.append((fp, rel, lf_before, new_text, count))

    if not dry_run and pending_writes:
        for fp, _, lf_before, new_text, _ in pending_writes:
            new_bytes = new_text.encode("utf-8")
            with mcp_fs._serialize_file_mutation(fp):
                mcp_fs._atomic_write_bytes(fp, new_bytes)
                mcp_fs_cache.FILE_CACHE.invalidate(fp)
                new_sha = mcp_fs._file_sha256(new_bytes)
                mcp_fs_cache.VERSION_RING.record(fp, new_sha, new_text.replace("\r\n", "\n"))
        mcp_fast_search.DIR_TREE_CACHE.invalidate(root)

    mcp_fs._step(
        ctx,
        "apply_rename" if not dry_run else "scan_symbols",
        f"跨文件符号重命名 ({old_name} -> {new_name})" + (" [dry-run]" if dry_run else ""),
        target=f"{len(changes)} file(s)",
        duration_ms=(time.perf_counter() - t_ren) * 1000.0,
        detail=f"replacements={total_replacements}",
    )
    mcp_fs._audit(
        ctx,
        "code_rename_symbol",
        proj["key"],
        f"{old_name}->{new_name}",
        "read" if dry_run else "write",
        True,
        f"files={len(changes)} count={total_replacements}",
    )
    return {
        "ok": True,
        "project": proj["key"],
        "dryRun": dry_run,
        "oldName": old_name,
        "newName": new_name,
        "filesChanged": len(changes),
        "totalReplacements": total_replacements,
        "changes": changes,
    }


# ---------------------------------------------------------------------------
# 3. Environment & Toolchain Diagnostics
# ---------------------------------------------------------------------------

def _probe_version(cmd: list[str], cwd: str) -> dict[str, Any]:
    try:
        proc = mcp_dev._run_proc(cmd, cwd=cwd, timeout=8)
        out = (proc.stdout or proc.stderr or "").strip().splitlines()
        return {"available": proc.returncode == 0, "version": out[0][:160] if out else ""}
    except Exception as exc:
        return {"available": False, "version": str(exc)[:120]}


def _port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def exec_env_diagnose(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Read-only host build/runtime environment and port diagnostics."""
    workspace_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    proj, err = mcp_fs._resolve_project(
        ctx,
        args.get("project", ""),
        write=False,
        tool="env_diagnose",
        workspace_mode=workspace_mode,
        task_id=task_id,
    )
    if err or proj is None:
        return {"ok": False, "error": err}

    root = Path(proj["root"]).resolve()
    cwd = str(root)
    toolchains: dict[str, Any] = {
        "python": {
            "available": True,
            "executable": sys.executable,
            "version": sys.version.split()[0],
            "venv": os.environ.get("VIRTUAL_ENV") or "",
        },
        "git": _probe_version(["git", "--version"], cwd),
    }
    if shutil.which("node"):
        toolchains["node"] = _probe_version(["node", "-v"], cwd)
    if shutil.which("npm.cmd" if os.name == "nt" else "npm"):
        npm_bin = shutil.which("npm.cmd" if os.name == "nt" else "npm") or "npm"
        toolchains["npm"] = _probe_version([npm_bin, "-v"], cwd)
    if shutil.which("java"):
        toolchains["java"] = _probe_version(["java", "-version"], cwd)
    if shutil.which("mvn.cmd" if os.name == "nt" else "mvn"):
        mvn_bin = shutil.which("mvn.cmd" if os.name == "nt" else "mvn") or "mvn"
        toolchains["maven"] = _probe_version([mvn_bin, "-v"], cwd)
    if shutil.which("gh"):
        toolchains["gh"] = _probe_version(["gh", "--version"], cwd)

    ports_arg = args.get("ports")
    port_list = [int(p) for p in ports_arg if isinstance(p, int) and 1 <= p <= 65535][:12] if isinstance(ports_arg, list) else [8790, 8080, 5173, 3000]
    ports = {str(p): _port_open(p) for p in port_list}

    mcp_fs._step(ctx, "probe_toolchains", "探测本机编译/运行工具链", target=proj["key"], detail=f"tools={','.join(toolchains.keys())}")
    mcp_fs._step(ctx, "probe_ports", "探测本地服务端口", target=",".join(str(p) for p in port_list), detail=f"open={sum(1 for v in ports.values() if v)}/{len(ports)}")
    mcp_fs._audit(ctx, "env_diagnose", proj["key"], ".", "read", True)
    return {
        "ok": True,
        "project": proj["key"],
        "os": os.name,
        "toolchains": toolchains,
        "ports": ports,
        "manifests": {
            "pomXml": (root / "pom.xml").is_file(),
            "packageJson": (root / "package.json").is_file(),
            "frontendPackageJson": (root / "frontend" / "package.json").is_file(),
            "pyprojectToml": (root / "pyproject.toml").is_file(),
        },
    }


# ---------------------------------------------------------------------------
# 4. Git Platform Integration (GitHub / Gitee) & Ship Pipeline
# ---------------------------------------------------------------------------

_REMOTE_HOST_RE = re.compile(r"(github\.com|gitee\.com)[:/]([^/\s]+)/([^/\s.]+?)(?:\.git)?$", re.IGNORECASE)


def _parse_git_remotes(cwd: str) -> list[dict[str, str]]:
    proc = mcp_dev._run_proc(["git", "remote", "-v"], cwd=cwd, timeout=6)
    if proc.returncode != 0:
        return []
    seen: set[str] = set()
    remotes: list[dict[str, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        name, url = parts[0], parts[1]
        if name in seen:
            continue
        seen.add(name)
        clean_url = re.sub(r"https?://[^/@]+@", "https://", url)
        m = _REMOTE_HOST_RE.search(clean_url)
        provider = ""
        owner = ""
        repo = ""
        if m:
            host = m.group(1).lower()
            provider = "github" if "github" in host else "gitee"
            owner = m.group(2)
            repo = m.group(3)
        remotes.append({"name": name, "url": clean_url, "provider": provider, "owner": owner, "repo": repo})
    return remotes


def _http_json(url: str, *, method: str = "GET", headers: dict[str, str] | None = None, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Accept": "application/json", "User-Agent": "AllHarness-Gateway-MCP", **(headers or {})}
    if data is not None:
        req_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"message": raw[:400]}


def exec_git_platform(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Interact with GitHub or Gitee (remotes, PRs, CI status, issues, issue_sync)."""
    action = str(args.get("action") or "remotes").strip().lower()
    if action not in ("remotes", "pr_list", "pr_create", "pr_comments", "ci_status", "issue_list", "issue_sync"):
        return {"ok": False, "error": f"不支持的 git_platform 动作: {action!r}"}

    is_write = action in ("pr_create", "issue_sync")
    proj, err = mcp_fs._resolve_project(ctx, args.get("project", ""), write=is_write, tool="git_platform")
    if err or proj is None:
        return {"ok": False, "error": err}

    remotes = _parse_git_remotes(proj["root"])
    if action == "remotes":
        return {"ok": True, "project": proj["key"], "remotes": remotes}

    remote_name = str(args.get("remote") or "origin").strip()
    target_remote = next((r for r in remotes if r["name"] == remote_name), remotes[0] if remotes else None)
    if not target_remote or not target_remote.get("provider"):
        return {"ok": False, "error": f"未识别到 GitHub/Gitee 远程仓库（remote={remote_name!r}）"}

    provider = target_remote["provider"]
    owner = target_remote["owner"]
    repo = target_remote["repo"]
    mcp_fs._step(ctx, "detect_remote", f"识别远端平台 ({provider})", target=f"{owner}/{repo}", detail=action)

    if provider == "github":
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        gh_bin = shutil.which("gh")
        if not token and not gh_bin:
            return {"ok": False, "error": "未配置 GITHUB_TOKEN/GH_TOKEN 且本机未安装 gh CLI"}

        if gh_bin and not token and action in ("pr_list", "pr_create", "ci_status", "issue_list"):
            if action == "pr_list":
                cmd = [gh_bin, "pr", "list", "--json", "number,title,state,url,headRefName,baseRefName", "--limit", "20"]
            elif action == "issue_list":
                cmd = [gh_bin, "issue", "list", "--json", "number,title,state,url", "--limit", "20"]
            elif action == "ci_status":
                cmd = [gh_bin, "run", "list", "--json", "databaseId,displayTitle,status,conclusion,url", "--limit", "10"]
            else:
                title = str(args.get("title") or "").strip()
                base = str(args.get("base") or "main").strip()
                head = str(args.get("head") or "").strip()
                if not title:
                    return {"ok": False, "error": "pr_create 需要提供 title"}
                cmd = [gh_bin, "pr", "create", "--title", title, "--body", str(args.get("body") or ""), "--base", base]
                if head:
                    cmd.extend(["--head", head])
            p = mcp_dev._run_proc(cmd, cwd=proj["root"], timeout=20)
            if p.returncode != 0:
                return {"ok": False, "error": mcp_dev.redact_secrets_text((p.stderr or p.stdout).strip()) or "gh 命令失败"}
            try:
                return {"ok": True, "provider": "github", "action": action, "data": json.loads(p.stdout)}
            except Exception:
                return {"ok": True, "provider": "github", "action": action, "output": p.stdout.strip()}

        hdrs = {"Authorization": f"Bearer {token}"} if token else {}
        base_api = f"https://api.github.com/repos/{owner}/{repo}"
        if action == "pr_list":
            st, data = _http_json(f"{base_api}/pulls?state=open&per_page=20", headers=hdrs)
            return {"ok": st < 400, "provider": "github", "data": data}
        if action == "pr_comments":
            pr_num = int(args.get("prNumber") or 0)
            if pr_num <= 0:
                return {"ok": False, "error": "pr_comments 需要提供 prNumber"}
            st, data = _http_json(f"{base_api}/issues/{pr_num}/comments?per_page=30", headers=hdrs)
            return {"ok": st < 400, "provider": "github", "data": data}
        if action == "ci_status":
            st, data = _http_json(f"{base_api}/actions/runs?per_page=10", headers=hdrs)
            return {"ok": st < 400, "provider": "github", "data": data}
        if action == "pr_create":
            title = str(args.get("title") or "").strip()
            head = str(args.get("head") or "").strip()
            base = str(args.get("base") or "main").strip()
            if not title or not head:
                return {"ok": False, "error": "pr_create 需要提供 title 与 head 分支"}
            st, data = _http_json(f"{base_api}/pulls", method="POST", headers=hdrs, body={"title": title, "head": head, "base": base, "body": str(args.get("body") or "")})
            return {"ok": st < 400, "provider": "github", "data": data}
        # issue_list / issue_sync
        st, data = _http_json(f"{base_api}/issues?state=open&per_page=20", headers=hdrs)
        if st >= 400 or not isinstance(data, list):
            return {"ok": False, "provider": "github", "error": str(data)}
        issues = [{"number": x.get("number"), "title": x.get("title"), "url": x.get("html_url")} for x in data if "pull_request" not in x]
        if action == "issue_list":
            return {"ok": True, "provider": "github", "issues": issues}
        created = []
        for iss in issues[:5]:
            t_res = ctx.board.claim_task(
                title=f"[GH#{iss['number']}] {iss['title']}",
                agent=ctx.agent or "mcp",
                project=proj["key"],
                intent="discuss",
                scope=[],
                note=str(iss.get("url") or ""),
            )
            if t_res.get("ok"):
                created.append(t_res.get("id") or (t_res.get("task") or {}).get("id"))
        return {"ok": True, "provider": "github", "syncedTaskIds": created, "issues": issues[:5]}

    # Gitee provider
    token = os.environ.get("GITEE_TOKEN") or ""
    if not token:
        return {"ok": False, "error": "未配置 GITEE_TOKEN 环境变量，无法调用 Gitee API"}
    base_api = f"https://gitee.com/api/v5/repos/{owner}/{repo}"
    q_tok = urllib.parse.urlencode({"access_token": token})
    if action == "pr_list":
        st, data = _http_json(f"{base_api}/pulls?state=open&per_page=20&{q_tok}")
        return {"ok": st < 400, "provider": "gitee", "data": data}
    if action == "pr_comments":
        pr_num = int(args.get("prNumber") or 0)
        if pr_num <= 0:
            return {"ok": False, "error": "pr_comments 需要提供 prNumber"}
        st, data = _http_json(f"{base_api}/pulls/{pr_num}/comments?per_page=30&{q_tok}")
        return {"ok": st < 400, "provider": "gitee", "data": data}
    if action == "ci_status":
        return {"ok": True, "provider": "gitee", "note": "Gitee 公开 v5 API 暂无通用 Actions 状态接口，请结合 pr_list 查看可合并状态"}
    if action == "pr_create":
        title = str(args.get("title") or "").strip()
        head = str(args.get("head") or "").strip()
        base = str(args.get("base") or "master").strip()
        if not title or not head:
            return {"ok": False, "error": "pr_create 需要提供 title 与 head 分支"}
        st, data = _http_json(f"{base_api}/pulls", method="POST", body={"access_token": token, "title": title, "head": head, "base": base, "body": str(args.get("body") or "")})
        return {"ok": st < 400, "provider": "gitee", "data": data}
    st, data = _http_json(f"{base_api}/issues?state=open&per_page=20&{q_tok}")
    if st >= 400 or not isinstance(data, list):
        return {"ok": False, "provider": "gitee", "error": str(data)}
    issues = [{"number": x.get("number"), "title": x.get("title"), "url": x.get("html_url")} for x in data]
    if action == "issue_list":
        return {"ok": True, "provider": "gitee", "issues": issues}
    created = []
    for iss in issues[:5]:
        t_res = ctx.board.claim_task(
            title=f"[Gitee#{iss['number']}] {iss['title']}",
            agent=ctx.agent or "mcp",
            project=proj["key"],
            intent="discuss",
            scope=[],
            note=str(iss.get("url") or ""),
        )
        if t_res.get("ok"):
            created.append(t_res.get("id") or (t_res.get("task") or {}).get("id"))
    return {"ok": True, "provider": "gitee", "syncedTaskIds": created, "issues": issues[:5]}


def _lookup_task_worktree(board: Any, task_id: int) -> str:
    if board is None or task_id <= 0:
        return ""
    storage = getattr(board, "storage", None)
    if storage is not None and hasattr(storage, "get_task_full"):
        try:
            row, _, _ = storage.get_task_full(task_id)
            wt = str((row or {}).get("worktree") or "").strip()
            if wt:
                return wt
        except Exception:
            pass
    find_fn = getattr(board, "_find", None)
    if callable(find_fn):
        try:
            row = find_fn(task_id)
            wt = str((row or {}).get("worktree") or "").strip()
            if wt:
                return wt
        except Exception:
            pass
    get_task_fn = getattr(board, "get_task", None)
    if callable(get_task_fn):
        try:
            row = get_task_fn(task_id)
            if isinstance(row, dict):
                t_obj = row.get("task") if isinstance(row.get("task"), dict) else row
                wt = str((t_obj or {}).get("worktree") or "").strip()
                if wt:
                    return wt
        except Exception:
            pass
    return ""


def exec_git_ship(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Atomic preflight-check + commit + optional push + optional worktree integrate & release pipeline."""
    dry_run = bool(args.get("dryRun", False))
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    task_id = _parse_task_id(args)
    do_integrate = bool(args.get("integrate", False))
    cleanup_wt = bool(args.get("cleanupWorktree", True))
    release_task = bool(args.get("releaseTask", False))
    checks_raw = args.get("checks")
    checks = [str(c).strip().lower() for c in checks_raw if str(c).strip()] if isinstance(checks_raw, list) else ["audit_gate"]

    check_results: list[dict[str, Any]] = []
    for chk in checks[:5]:
        t_chk = time.perf_counter()
        chk_payload: dict[str, Any] = {
            "project": args.get("project", ""),
            "action": chk,
            "scope": args.get("paths") or [],
            "workspace": ws_mode,
        }
        if task_id > 0:
            chk_payload["taskId"] = task_id
        chk_res = mcp_dev.exec_project_check(chk_payload, ctx)
        chk_ok = bool(chk_res.get("ok"))
        mcp_fs._step(
            ctx,
            "ship_preflight",
            f"发布前预检: {chk}",
            target=chk,
            status="ok" if chk_ok else "err",
            duration_ms=(time.perf_counter() - t_chk) * 1000.0,
            detail=str(chk_res.get("error") or ("PASS" if chk_ok else "FAIL")),
        )
        check_results.append({"action": chk, "ok": chk_ok, "error": chk_res.get("error", "")})
        if not chk_ok:
            return {"ok": False, "stage": "preflight", "checks": check_results, "error": f"预检 {chk} 未通过: {chk_res.get('error')}"}

    if dry_run:
        return {"ok": True, "dryRun": True, "stage": "preflight", "checks": check_results}

    t_cmt = time.perf_counter()
    commit_args = dict(args)
    if task_id > 0:
        commit_args["taskId"] = task_id
    commit_res = exec_git_commit_proxy(commit_args, ctx)
    cmt_ok = bool(commit_res.get("ok"))
    mcp_fs._step(
        ctx,
        "ship_commit",
        "交付流水线: Git 提交",
        target=str(commit_res.get("shortHash") or ""),
        status="ok" if cmt_ok else "err",
        duration_ms=(time.perf_counter() - t_cmt) * 1000.0,
        detail=str(commit_res.get("error") or commit_res.get("shortHash") or ""),
    )
    if not cmt_ok:
        return {"ok": False, "stage": "commit", "checks": check_results, "commit": commit_res, "error": commit_res.get("error", "")}

    push_res: dict[str, Any] | None = None
    if bool(args.get("push", False)):
        t_push = time.perf_counter()
        push_payload: dict[str, Any] = {
            "project": args.get("project", ""),
            "remote": args.get("remote") or "origin",
            "branch": args.get("branch") or "",
            "setUpstream": bool(args.get("setUpstream", False)),
            "workspace": ws_mode,
        }
        if task_id > 0:
            push_payload["taskId"] = task_id
        push_res = mcp_dev.exec_git_push(push_payload, ctx)
        push_ok = bool(push_res.get("ok"))
        mcp_fs._step(
            ctx,
            "ship_push",
            "交付流水线: 推送远端",
            target=f"{args.get('remote') or 'origin'}/{args.get('branch') or ''}".rstrip("/"),
            status="ok" if push_ok else "err",
            duration_ms=(time.perf_counter() - t_push) * 1000.0,
            detail=str(push_res.get("error") or "pushed"),
        )
        if not push_ok:
            return {
                "ok": False,
                "stage": "push",
                "checks": check_results,
                "commit": commit_res,
                "push": push_res,
                "error": push_res.get("error", ""),
            }

    actor_name = getattr(ctx, "agent", None) or "mcp"
    short_hash = str(commit_res.get("shortHash") or "")
    integration_res: dict[str, Any] | None = None
    if do_integrate and task_id > 0:
        wt_path = _lookup_task_worktree(getattr(ctx, "board", None), task_id)
        if wt_path:
            from . import worktree_auto, worktree_mgr

            t_int = time.perf_counter()
            repo_root = str(worktree_auto.resolve_repo_root(ctx.board, task_id=task_id, worktree_path=wt_path))
            integration_res = worktree_mgr.integrate_worktree(
                repo_root,
                wt_path,
                mode="auto",
                cleanup=cleanup_wt,
                dry_run=False,
            )
            int_ok = bool(integration_res.get("ok"))
            mcp_fs._step(
                ctx,
                "ship_integrate",
                "交付流水线: 合入任务 Worktree",
                target=f"task#{task_id}",
                status="ok" if int_ok else "err",
                duration_ms=(time.perf_counter() - t_int) * 1000.0,
                detail=str(integration_res.get("error") or integration_res.get("mode") or "auto"),
            )
            if not int_ok:
                return {
                    "ok": False,
                    "stage": "integrate",
                    "checks": check_results,
                    "commit": commit_res,
                    "push": push_res,
                    "integration": integration_res,
                    "error": integration_res.get("error", "worktree 合入失败"),
                }
            if integration_res.get("cleanedUp") and callable(getattr(ctx.board, "set_task_worktree", None)):
                ctx.board.set_task_worktree(
                    task_id,
                    "",
                    actor=actor_name,
                    note=f"git_ship 已合入并清理 Worktree ({short_hash})",
                )
            mcp_fs.invalidate_worktree_cache(repo_root)
        else:
            integration_res = {"ok": True, "noop": True, "skipped": True, "message": "任务未绑定独立 worktree"}

    released_res: dict[str, Any] | None = None
    if release_task and task_id > 0:
        try:
            storage = getattr(ctx.board, "storage", None)
            cmd_summary = f"git_ship ({','.join(checks[:5])})" if checks else "git_ship"
            if storage is not None:
                from . import evidence_ledger

                evidence_ledger.record_self_reported_verification(
                    storage,
                    task_id=task_id,
                    actor=actor_name,
                    command=cmd_summary,
                    passed=True,
                    summary=f"git_ship preflight passed, shipped {short_hash}".strip(),
                    git_head=str(commit_res.get("commitHash") or short_hash),
                )
            elif callable(getattr(ctx.board, "verify", None)):
                ctx.board.verify(task_id, actor=actor_name, command=cmd_summary, passed=True)
        except Exception:
            pass

        rel_note = f"git_ship shipped {short_hash}"
        release_fn = getattr(ctx.board, "release", None)
        if callable(release_fn):
            released_res = release_fn(task_id, actor=actor_name, note=rel_note)
        elif callable(getattr(ctx.board, "close", None)):
            released_res = ctx.board.close(task_id, agent=actor_name, result="done", note=rel_note)
        else:
            released_res = {"ok": False, "error": "board 未实现 release/close"}

    result: dict[str, Any] = {
        "ok": True,
        "stage": "shipped",
        "checks": check_results,
        "commit": commit_res,
        "push": push_res,
    }
    if integration_res is not None:
        result["integration"] = integration_res
    if released_res is not None:
        result["released"] = released_res
    return result


def exec_git_commit_proxy(args: dict[str, Any], ctx) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "project": args.get("project", ""),
        "paths": args.get("paths"),
        "message": args.get("message"),
        "workspace": args.get("workspace") or "auto",
        "noVerify": bool(args.get("noVerify", False)),
    }
    task_id = _parse_task_id(args)
    if task_id > 0:
        payload["taskId"] = task_id
    return mcp_dev.exec_git_commit(payload, ctx)
