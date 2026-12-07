"""Cross-platform OS primitives for AllHarness Gateway (Windows / Linux / macOS).

Pure Python 3.11+ standard library. Distills proven patterns from:
- psutil (Win64 HANDLE restype safety, EPERM/zombie handling, macOS `ps` cmdline)
- platformdirs (XDG Base Directory on Linux, ~/Library/Application Support on macOS, APPDATA on Windows)
- systemd / launchd (service supervisor detection, unit/plist generation, non-blocking FileLock)
"""
from __future__ import annotations

import functools
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

try:
    import psutil  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - optional runtime speedup
    psutil = None

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200) if os.name == "nt" else 0
_WSL_MNT_RE = re.compile(r"^/mnt/([a-zA-Z])(?:/(.*))?$")
_WIN_DRIVE_RE = re.compile(r"^([a-zA-Z]):[\\/](.*)$")
_WSL_UNC_RE = re.compile(r"^(?:\\\\|//)wsl(?:\.localhost|\$)[\\/]([^\\/]+)[\\/](.*)$", re.IGNORECASE)


def pid_alive(pid: int | None) -> bool:
    """Return True if a process is alive (excluding POSIX zombies and handling Win64 HANDLEs)."""
    try:
        p = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if p <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            STILL_ACTIVE = 259
            ERROR_ACCESS_DENIED = 5
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD)]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = wintypes.BOOL

            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, p)
            if not handle:
                return ctypes.get_last_error() == ERROR_ACCESS_DENIED
            try:
                exit_code = wintypes.DWORD(0)
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return False
                return int(exit_code.value) == STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False

    try:
        os.waitpid(p, os.WNOHANG)
    except ChildProcessError:
        pass
    except OSError:
        pass

    try:
        os.kill(p, 0)
    except PermissionError:
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return False

    if sys.platform.startswith("linux"):
        try:
            stat_text = Path(f"/proc/{p}/stat").read_text(encoding="utf-8", errors="replace")
            rparen = stat_text.rfind(")")
            if rparen >= 0:
                after = stat_text[rparen + 1:].lstrip()
                if after and after[0] in ("Z", "X"):
                    return False
        except OSError:
            pass
    elif sys.platform == "darwin":
        try:
            res = subprocess.run(
                ["ps", "-p", str(p), "-o", "stat="],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=1.5,
                creationflags=_CREATE_NO_WINDOW,
            )
            if res.returncode == 0 and (res.stdout or "").strip().startswith("Z"):
                return False
        except Exception:
            pass
    return True


def read_process_cmdline(pid: int | None) -> str:
    """Read full command line for `pid` across Windows, Linux (/proc), and macOS (ps)."""
    try:
        p = int(pid or 0)
    except (TypeError, ValueError):
        return ""
    if p <= 0:
        return ""
    if os.name == "nt":
        if psutil is not None:
            try:
                proc = psutil.Process(p)
                cmdline = proc.cmdline()
                if cmdline:
                    return " ".join(str(x) for x in cmdline if x).strip()
                return str(proc.exe() or "").strip()
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, OSError):
                return ""
            except Exception:
                pass
        try:
            res = subprocess.run(
                [
                    "powershell",
                    "-NoProfile",
                    "-Command",
                    f"(Get-CimInstance Win32_Process -Filter 'ProcessId={p}').CommandLine",
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=3.0,
                creationflags=_CREATE_NO_WINDOW,
            )
            return str(res.stdout or "").strip() if res.returncode == 0 else ""
        except Exception:
            return ""
    if sys.platform.startswith("linux"):
        try:
            raw = Path(f"/proc/{p}/cmdline").read_bytes()
            return raw.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
        except OSError:
            return ""
    try:
        res = subprocess.run(
            ["ps", "-p", str(p), "-o", "command="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=2.0,
            creationflags=_CREATE_NO_WINDOW,
        )
        return str(res.stdout or "").strip() if res.returncode == 0 else ""
    except Exception:
        return ""


def popen_creationflags(*, windowless: bool = True) -> int:
    """Return Windows creationflags (0 on POSIX so Popen accepts it everywhere)."""
    if os.name == "nt":
        flags = _CREATE_NEW_PROCESS_GROUP
        if windowless:
            flags |= _CREATE_NO_WINDOW
        return flags
    return 0


def popen_session_kwargs(*, windowless: bool = True) -> dict[str, Any]:
    """Return OS-appropriate Popen kwargs for isolated process-group lifetime."""
    if os.name == "nt":
        return {"creationflags": popen_creationflags(windowless=windowless)}
    return {"start_new_session": True}


def _posix_descendants(pid: int) -> list[int]:
    """Collect descendant PIDs on Linux (/proc) or macOS/BSD (pgrep -P) without raising."""
    out: list[int] = []
    seen: set[int] = {pid}
    queue = [pid]
    while queue:
        cur = queue.pop(0)
        children: list[int] = []
        if sys.platform.startswith("linux"):
            task_dir = Path(f"/proc/{cur}/task")
            try:
                for tid_dir in task_dir.iterdir():
                    cfile = tid_dir / "children"
                    if cfile.is_file():
                        for tok in cfile.read_text(encoding="utf-8", errors="replace").split():
                            if tok.isdigit():
                                children.append(int(tok))
            except OSError:
                pass
        else:
            try:
                res = subprocess.run(
                    ["pgrep", "-P", str(cur)],
                    stdin=subprocess.DEVNULL,
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                    creationflags=_CREATE_NO_WINDOW,
                )
                if res.returncode == 0:
                    for tok in (res.stdout or "").split():
                        if tok.isdigit():
                            children.append(int(tok))
            except Exception:
                pass
        for ch in children:
            if ch > 1 and ch not in seen:
                seen.add(ch)
                out.append(ch)
                queue.append(ch)
    return out


def kill_process_tree(pid: int | None, grace_sec: float = 0.25) -> bool:
    """Terminate a process and all descendants across Windows, Linux, and macOS."""
    try:
        p = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if p <= 0 or p == os.getpid():
        return False
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(p)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_CREATE_NO_WINDOW,
                timeout=5,
            )
            return True
        except Exception:
            pass
        try:
            os.kill(p, signal.SIGTERM)
            return True
        except OSError:
            return False

    pgid = 0
    try:
        pgid = os.getpgid(p)
    except OSError:
        pgid = 0

    own_pgid = os.getpgrp()
    if pgid > 1 and pgid != own_pgid:
        try:
            os.killpg(pgid, signal.SIGTERM)
        except OSError:
            pass
        deadline = time.monotonic() + max(0.0, float(grace_sec))
        while time.monotonic() < deadline and pid_alive(p):
            time.sleep(0.03)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass
        return True

    descendants = _posix_descendants(p)
    for child in reversed(descendants):
        try:
            os.kill(child, signal.SIGTERM)
        except OSError:
            pass
    try:
        os.kill(p, signal.SIGTERM)
    except OSError:
        pass
    deadline = time.monotonic() + max(0.0, float(grace_sec))
    while time.monotonic() < deadline and pid_alive(p):
        time.sleep(0.03)
    for child in reversed(descendants):
        try:
            os.kill(child, signal.SIGKILL)
        except OSError:
            pass
    try:
        os.kill(p, signal.SIGKILL)
    except OSError:
        pass
    return True


@functools.lru_cache(maxsize=1)
def is_case_sensitive_fs() -> bool:
    """Detect whether the host filesystem is case-sensitive (Linux True, Win/macOS APFS False)."""
    if os.name == "nt":
        return False
    if sys.platform == "darwin":
        try:
            me = Path(__file__).resolve()
            swapped = me.with_name(me.name.swapcase())
            if swapped.exists():
                return not os.path.samefile(me, swapped)
            return True
        except OSError:
            return False
    return True


def canonical_path_key(path: str | Path, *, resolve_symlinks: bool = True) -> str:
    """Normalize a path for cross-platform equality (realpath + OS-aware case folding)."""
    raw = str(path or "").strip()
    if not raw:
        return ""
    try:
        norm = os.path.realpath(raw) if resolve_symlinks else os.path.abspath(os.path.normpath(raw))
    except OSError:
        norm = os.path.normpath(raw)
    unified = norm.replace("\\", "/").rstrip("/") or "/"
    return unified if is_case_sensitive_fs() else unified.casefold()


def wsl_path_variants(path: str | Path) -> list[str]:
    """Generate Windows <-> WSL2 path equivalents for cross-environment project matching."""
    raw = str(path or "").strip()
    if not raw:
        return []
    slash = raw.replace("\\", "/")
    out = [slash]
    m_mnt = _WSL_MNT_RE.match(slash)
    if m_mnt:
        drv = m_mnt.group(1).upper()
        rest = (m_mnt.group(2) or "").lstrip("/")
        out.append(f"{drv}:/{rest}" if rest else f"{drv}:/")
    m_win = _WIN_DRIVE_RE.match(slash)
    if m_win:
        drv = m_win.group(1).lower()
        rest = m_win.group(2).lstrip("/")
        out.append(f"/mnt/{drv}/{rest}" if rest else f"/mnt/{drv}")
    m_unc = _WSL_UNC_RE.match(raw)
    if m_unc:
        inner = "/" + m_unc.group(2).replace("\\", "/").lstrip("/")
        out.append(inner)
    return list(dict.fromkeys(out))


def user_config_dirs(home: Path | None = None) -> list[Path]:
    """Return ordered OS-native user application config roots."""
    h = Path(home) if home else Path.home()
    dirs: list[Path] = []
    if os.name == "nt":
        for env_k, rel in (("APPDATA", Path("AppData") / "Roaming"), ("LOCALAPPDATA", Path("AppData") / "Local")):
            val = "" if home else os.environ.get(env_k, "")
            dirs.append(Path(val) if val else (h / rel))
    elif sys.platform == "darwin":
        dirs.append(h / "Library" / "Application Support")
    xdg_cfg = "" if home else os.environ.get("XDG_CONFIG_HOME", "")
    dirs.append(Path(xdg_cfg) if xdg_cfg else (h / ".config"))
    return list(dict.fromkeys(dirs))


def user_data_dirs(home: Path | None = None) -> list[Path]:
    """Return ordered OS-native user application data roots."""
    h = Path(home) if home else Path.home()
    dirs: list[Path] = []
    if os.name == "nt":
        for env_k, rel in (("LOCALAPPDATA", Path("AppData") / "Local"), ("APPDATA", Path("AppData") / "Roaming")):
            val = "" if home else os.environ.get(env_k, "")
            dirs.append(Path(val) if val else (h / rel))
    elif sys.platform == "darwin":
        dirs.append(h / "Library" / "Application Support")
    xdg_data = "" if home else os.environ.get("XDG_DATA_HOME", "")
    dirs.append(Path(xdg_data) if xdg_data else (h / ".local" / "share"))
    return list(dict.fromkeys(dirs))


def extra_cli_search_dirs(
    home: Path | None = None,
    *,
    os_name: str | None = None,
    sys_platform: str | None = None,
) -> list[Path]:
    """Return common per-user & package-manager CLI bin directories across Win11, macOS, and Linux."""
    h = home if isinstance(home, Path) else (Path(home) if home else Path.home())
    eff_os = os_name or os.name
    eff_plat = sys_platform or sys.platform
    candidates: list[Path] = []
    if eff_os == "nt":
        appdata = Path(os.environ["APPDATA"]) if (not home and os.environ.get("APPDATA")) else (h / "AppData" / "Roaming")
        localapp = Path(os.environ["LOCALAPPDATA"]) if (not home and os.environ.get("LOCALAPPDATA")) else (h / "AppData" / "Local")
        candidates.extend([
            appdata / "npm",
            localapp / "Microsoft" / "WinGet" / "Links",
            localapp / "Programs" / "claude-code",
            h / ".local" / "bin",
            h / "scoop" / "shims",
            h / ".cargo" / "bin",
            h / ".bun" / "bin",
        ])
    elif eff_plat == "darwin":
        candidates.extend([
            Path("/opt/homebrew/bin"),
            Path("/usr/local/bin"),
            h / ".local" / "bin",
            h / ".npm-global" / "bin",
            h / ".cargo" / "bin",
            h / ".bun" / "bin",
        ])
    else:
        candidates.extend([
            h / ".local" / "bin",
            Path("/usr/local/bin"),
            h / ".npm-global" / "bin",
            Path("/snap/bin"),
            h / ".cargo" / "bin",
            h / ".bun" / "bin",
        ])
    return list(dict.fromkeys(candidates))


def resolve_cli_binary(
    name: str,
    *,
    home: Path | None = None,
    os_name: str | None = None,
    sys_platform: str | None = None,
) -> str:
    """Resolve an external CLI binary across PATH and OS-standard user tool directories (Win11 .cmd/.exe, macOS Homebrew, Linux ~/.local/bin)."""
    cmd = str(name or "").strip()
    if not cmd:
        return ""
    eff_os = os_name or os.name
    eff_plat = sys_platform or sys.platform
    if home is None and os_name is None and sys_platform is None:
        direct = shutil.which(cmd)
        if direct:
            return direct
    exts: tuple[str, ...]
    if eff_os == "nt":
        raw_ext = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD")
        parsed = [e.strip().lower() for e in raw_ext.split(";") if e.strip()]
        exts = tuple(dict.fromkeys(["", *parsed, ".exe", ".cmd", ".bat", ".ps1"]))
    else:
        exts = ("",)
    for d in extra_cli_search_dirs(home=home, os_name=eff_os, sys_platform=eff_plat):
        if not d.is_dir():
            continue
        for ext in exts:
            cand = d / (cmd + ext if ext and not cmd.lower().endswith(ext) else cmd)
            if cand.is_file() and (eff_os == "nt" or os.name == "nt" or os.access(cand, os.X_OK)):
                return str(cand)
    return ""


def decode_hyphenated_proj_dir(name: str) -> str:
    """Greedily reconstruct an on-disk path from hyphen-encoded folder names (Windows & POSIX)."""
    raw = str(name or "").strip()
    if not raw:
        return ""
    if len(raw) > 2 and raw[0].isalpha() and raw[1] == "-":
        drive = raw[0].upper() + ":"
        rest = [p for p in raw[2:].split("-") if p]
        cur = Path(drive + "/")
        idx = 0
        while idx < len(rest):
            matched = ""
            for end in range(len(rest), idx, -1):
                cand = "-".join(rest[idx:end])
                if (cur / cand).exists():
                    matched = cand
                    idx = end
                    break
            if matched:
                cur = cur / matched
            else:
                cur = cur / "-".join(rest[idx:])
                break
        return str(cur).replace("\\", "/")

    trimmed = raw.lstrip("-")
    parts = [p for p in trimmed.split("-") if p]
    if not parts:
        return "/"
    cur = Path("/")
    idx = 0
    while idx < len(parts):
        matched = ""
        for end in range(len(parts), idx, -1):
            cand = "-".join(parts[idx:end])
            if (cur / cand).exists():
                matched = cand
                idx = end
                break
        if matched:
            cur = cur / matched
        else:
            cur = cur / parts[idx]
            idx += 1
    return str(cur).replace("\\", "/")


class FileLock:
    """Non-blocking cross-platform advisory/mandatory file lock (msvcrt / fcntl)."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._fh: Any = None

    def acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._fh = fh
            return True
        except OSError:
            try:
                fh.close()
            except OSError:
                pass
            return False

    def release(self) -> None:
        fh = self._fh
        self._fh = None
        if fh is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                fh.close()
            except OSError:
                pass

    def __enter__(self) -> "FileLock":
        if not self.acquire():
            raise OSError(f"lock busy: {self.path}")
        return self

    def __exit__(self, *_exc) -> None:
        self.release()


def detect_service_supervisor() -> str:
    """Return 'systemd', 'launchd', or '' if running unmanaged."""
    if os.environ.get("INVOCATION_ID") or os.environ.get("NOTIFY_SOCKET"):
        return "systemd"
    if sys.platform == "darwin":
        xpc = str(os.environ.get("XPC_SERVICE_NAME") or "").strip()
        if xpc and xpc != "0" and "allharness" in xpc.lower():
            return "launchd"
    return ""


def _daemon_paths(state_dir: Path) -> tuple[Path, Path]:
    return state_dir / "server.pid", state_dir / "server.lock"


def _read_pid(pid_file: Path) -> int:
    try:
        return int(pid_file.read_text(encoding="ascii").strip())
    except Exception:
        return 0


def _server_argv(host: str, port: int, workspace: Path, state_dir: Path, pid_file: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        base = [sys.executable, "serve"]
    else:
        base = [sys.executable, "-m", "agent_board.server"]
        if not (Path(__file__).resolve().parent / "__init__.py").exists():
            base = [sys.executable, str(Path(__file__).resolve().with_name("server.py"))]
    return [
        *base,
        "--host", str(host),
        "--port", str(int(port)),
        "--workspace", str(workspace),
        "--state-dir", str(state_dir),
        "--pid-file", str(pid_file),
    ]


def _windows_startup_script_path(home: Path | None = None) -> Path:
    h = Path(home) if home else Path.home()
    appdata = Path(os.environ["APPDATA"]) if (not home and os.environ.get("APPDATA")) else (h / "AppData" / "Roaming")
    return appdata / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "allharness-gateway.cmd"


def manage_daemon(
    action: str,
    *,
    host: str = "127.0.0.1",
    port: int = 8790,
    workspace: str | Path = ".",
    state_dir: str | Path = "",
    home: Path | None = None,
    dry_run: bool = False,
    os_name: str | None = None,
    sys_platform: str | None = None,
) -> dict[str, Any]:
    """Cross-platform background daemon & OS service lifecycle manager."""
    from . import pairing

    eff_os = os_name or os.name
    eff_plat = sys_platform or sys.platform
    ws = workspace if isinstance(workspace, Path) else Path(workspace).expanduser()
    ws = ws.resolve()
    sdir = (state_dir if isinstance(state_dir, Path) else Path(state_dir).expanduser()).resolve() if state_dir else pairing.default_state_dir(ws)
    pid_file, lock_file = _daemon_paths(sdir)
    act = str(action or "status").strip().lower()

    if act == "status":
        pid = _read_pid(pid_file)
        alive = pid_alive(pid)
        rt = pairing.discover_local_runtime(ws, state_dir=sdir) or {}
        return {
            "ok": True,
            "action": "status",
            "platform": sys.platform,
            "running": alive,
            "pid": pid if alive else 0,
            "stateDir": str(sdir),
            "pidFile": str(pid_file),
            "gateway": rt.get("gateway") or "",
        }

    if act == "stop":
        pid = _read_pid(pid_file)
        if not pid or not pid_alive(pid):
            pid_file.unlink(missing_ok=True)
            return {"ok": True, "action": "stop", "stopped": False, "message": "not running"}
        if os.name == "nt":
            kill_process_tree(pid, grace_sec=2.0)
        else:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and pid_alive(pid):
                time.sleep(0.1)
            if pid_alive(pid):
                kill_process_tree(pid, grace_sec=0.5)
        pid_file.unlink(missing_ok=True)
        return {"ok": True, "action": "stop", "stopped": True, "pid": pid}

    if act == "restart":
        manage_daemon("stop", host=host, port=port, workspace=ws, state_dir=sdir)
        return manage_daemon("start", host=host, port=port, workspace=ws, state_dir=sdir)

    if act == "start":
        cur_pid = _read_pid(pid_file)
        if cur_pid and pid_alive(cur_pid):
            return {"ok": True, "action": "start", "alreadyRunning": True, "pid": cur_pid, "stateDir": str(sdir)}
        sdir.mkdir(parents=True, exist_ok=True)
        log_path = sdir / "daemon.log"
        argv = _server_argv(host, port, ws, sdir, pid_file)
        if os.name == "nt" and not getattr(sys, "frozen", False):
            pyw = Path(sys.executable).with_name("pythonw.exe")
            if pyw.is_file():
                argv[0] = str(pyw)
        with log_path.open("ab") as log_fh:
            proc = subprocess.Popen(
                argv,
                cwd=str(ws),
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=subprocess.STDOUT,
                creationflags=popen_creationflags(windowless=True),
                start_new_session=(os.name != "nt"),
            )
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            if pid_alive(_read_pid(pid_file)):
                break
            if proc.poll() is not None:
                return {"ok": False, "action": "start", "error": f"daemon exited early ({proc.returncode})", "log": str(log_path)}
            time.sleep(0.1)
        return {"ok": True, "action": "start", "pid": _read_pid(pid_file) or proc.pid, "stateDir": str(sdir), "log": str(log_path)}

    if act == "install-service":
        h_root = home if isinstance(home, Path) else (Path(home) if home else Path.home())
        argv = _server_argv(host, port, ws, sdir, pid_file)
        if eff_plat.startswith("linux"):
            unit_dir = h_root / ".config" / "systemd" / "user"
            unit_path = unit_dir / "allharness.service"
            exec_line = shlex.join(argv)
            content = (
                "[Unit]\nDescription=AllHarness Multi-Agent Gateway\nAfter=network-online.target\n\n"
                "[Service]\nType=simple\n"
                f"WorkingDirectory={ws}\n"
                f"ExecStart={exec_line}\n"
                "Restart=on-failure\nRestartSec=2\n\n"
                "[Install]\nWantedBy=default.target\n"
            )
            if not dry_run:
                unit_dir.mkdir(parents=True, exist_ok=True)
                unit_path.write_text(content, encoding="utf-8")
                if home is None and shutil.which("systemctl"):
                    subprocess.run(["systemctl", "--user", "daemon-reload"], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, creationflags=_CREATE_NO_WINDOW)
                    subprocess.run(["systemctl", "--user", "enable", "--now", "allharness.service"], stdin=subprocess.DEVNULL, capture_output=True, timeout=10, creationflags=_CREATE_NO_WINDOW)
            return {"ok": True, "action": "install-service", "platform": "linux", "serviceFile": str(unit_path), "dryRun": dry_run}
        if eff_plat == "darwin":
            agents_dir = h_root / "Library" / "LaunchAgents"
            plist_path = agents_dir / "dev.allharness.gateway.plist"
            args_xml = "\n".join(f"    <string>{a}</string>" for a in argv)
            content = (
                '<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                '<plist version="1.0">\n<dict>\n'
                '  <key>Label</key><string>dev.allharness.gateway</string>\n'
                '  <key>ProgramArguments</key>\n  <array>\n' + args_xml + '\n  </array>\n'
                f'  <key>WorkingDirectory</key><string>{ws}</string>\n'
                '  <key>RunAtLoad</key><true/>\n'
                '  <key>KeepAlive</key><true/>\n'
                f'  <key>StandardOutPath</key><string>{sdir / "daemon.log"}</string>\n'
                f'  <key>StandardErrorPath</key><string>{sdir / "daemon.log"}</string>\n'
                '</dict>\n</plist>\n'
            )
            if not dry_run:
                agents_dir.mkdir(parents=True, exist_ok=True)
                plist_path.write_text(content, encoding="utf-8")
                if home is None and shutil.which("launchctl"):
                    uid = os.getuid() if hasattr(os, "getuid") else 501
                    subprocess.run(["launchctl", "bootstrap", f"gui/{uid}", str(plist_path)], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, creationflags=_CREATE_NO_WINDOW)
            return {"ok": True, "action": "install-service", "platform": "darwin", "serviceFile": str(plist_path), "dryRun": dry_run}
        if eff_os == "nt":
            win_argv = list(argv)
            if not getattr(sys, "frozen", False):
                pyw = Path(sys.executable).with_name("pythonw.exe")
                if pyw.is_file():
                    win_argv[0] = str(pyw)
            startup_cmd = _windows_startup_script_path(home=h_root)
            quoted = subprocess.list2cmdline(win_argv)
            cmd_text = f'@echo off\r\ncd /d "{ws}"\r\nstart "" /b {quoted}\r\n'
            if not dry_run:
                startup_cmd.parent.mkdir(parents=True, exist_ok=True)
                startup_cmd.write_text(cmd_text, encoding="utf-8")
            return {"ok": True, "action": "install-service", "platform": "win32", "serviceFile": str(startup_cmd), "dryRun": dry_run}
        return {"ok": True, "action": "install-service", "platform": eff_plat, "dryRun": dry_run}

    if act == "uninstall-service":
        h_root = home if isinstance(home, Path) else (Path(home) if home else Path.home())
        if eff_plat.startswith("linux"):
            unit_path = h_root / ".config" / "systemd" / "user" / "allharness.service"
            if not dry_run:
                if home is None and shutil.which("systemctl"):
                    subprocess.run(["systemctl", "--user", "disable", "--now", "allharness.service"], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, creationflags=_CREATE_NO_WINDOW)
                unit_path.unlink(missing_ok=True)
            return {"ok": True, "action": "uninstall-service", "removed": str(unit_path), "dryRun": dry_run}
        if eff_plat == "darwin":
            plist_path = h_root / "Library" / "LaunchAgents" / "dev.allharness.gateway.plist"
            if not dry_run:
                if home is None and shutil.which("launchctl"):
                    uid = os.getuid() if hasattr(os, "getuid") else 501
                    subprocess.run(["launchctl", "bootout", f"gui/{uid}", str(plist_path)], stdin=subprocess.DEVNULL, capture_output=True, timeout=5, creationflags=_CREATE_NO_WINDOW)
                plist_path.unlink(missing_ok=True)
            return {"ok": True, "action": "uninstall-service", "removed": str(plist_path), "dryRun": dry_run}
        if eff_os == "nt":
            startup_cmd = _windows_startup_script_path(home=h_root)
            if not dry_run:
                startup_cmd.unlink(missing_ok=True)
            return {"ok": True, "action": "uninstall-service", "removed": str(startup_cmd), "dryRun": dry_run}
        return {"ok": True, "action": "uninstall-service", "platform": eff_os, "dryRun": dry_run}

    return {"ok": False, "error": f"unsupported daemon action: {act}"}
