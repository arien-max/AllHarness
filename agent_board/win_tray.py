"""Windows system-tray lifecycle shell for the standalone AllHarness gateway.

The module is deliberately stdlib-only: Win32 access uses ctypes, autostart uses
winreg, and browser/file-manager integration uses webbrowser/os.startfile.  It
must remain import-safe on non-Windows platforms because CLI dispatch imports it
before deciding whether the tray subcommand is available.
"""
from __future__ import annotations

import argparse
import ctypes
import os
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path
from types import SimpleNamespace

try:  # winreg is absent on non-Windows Python builds.
    import winreg  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - exercised by patching on Windows CI/dev boxes
    winreg = None  # type: ignore[assignment]

try:
    from . import pairing
except ImportError:  # direct source-tree execution fallback, matching server.py conventions
    from agent_board import pairing  # type: ignore[no-redef]


MUTEX_NAME = r"Local\AllHarnessGatewayTray"
RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "AllHarness"
ERROR_ALREADY_EXISTS = 183
ERROR_CLASS_ALREADY_EXISTS = 1410
MAX_TRAY_LOG_BYTES = 1024 * 1024

WM_USER = 0x0400
WM_TRAYICON = WM_USER + 1
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_COMMAND = 0x0111
WM_QUIT = 0x0012
WM_NULL = 0x0000
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
CS_DBLCLKS = 0x0008

NIM_ADD = 0x00000000
NIM_DELETE = 0x00000002
NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004

MF_STRING = 0x00000000
MF_GRAYED = 0x00000001
MF_DISABLED = 0x00000002
MF_CHECKED = 0x00000008
MF_SEPARATOR = 0x00000800
TPM_RIGHTBUTTON = 0x0002
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040
IDI_APPLICATION = 32512
CF_UNICODETEXT = 13
GMEM_MOVEABLE = 0x0002

TRAY_ICON_ID = 1
ID_OPEN_COCKPIT = 1001
ID_STATUS = 1002
ID_OPEN_STATE_DIR = 1003
ID_COPY_PASSWORD = 1004
ID_AUTOSTART = 1005
ID_RESTART = 1006
ID_EXIT = 1007

DWORD = ctypes.c_ulong
UINT = ctypes.c_uint
BOOL = ctypes.c_int
ATOM = ctypes.c_ushort
HANDLE = ctypes.c_void_p
HWND = ctypes.c_void_p
HMENU = ctypes.c_void_p
HINSTANCE = ctypes.c_void_p
HMODULE = ctypes.c_void_p
HICON = ctypes.c_void_p
HCURSOR = ctypes.c_void_p
HBRUSH = ctypes.c_void_p
HGLOBAL = ctypes.c_void_p
LPCWSTR = ctypes.c_wchar_p
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", UINT),
        ("style", UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", LPCWSTR),
        ("lpszClassName", LPCWSTR),
        ("hIconSm", HICON),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", DWORD),
        ("hWnd", HWND),
        ("uID", UINT),
        ("uFlags", UINT),
        ("uCallbackMessage", UINT),
        ("hIcon", HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", DWORD),
        ("dwStateMask", DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("uVersion", UINT),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", HICON),
    ]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", DWORD),
        ("pt", POINT),
        ("lPrivate", DWORD),
    ]


def is_windows() -> bool:
    return os.name == "nt"


def _load_win32():
    """Load and annotate Win32 DLLs lazily so non-Windows import remains safe."""
    if not is_windows():
        raise RuntimeError("AllHarness tray is only supported on Windows")
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = ATOM
    user32.UnregisterClassW.argtypes = [LPCWSTR, HINSTANCE]
    user32.UnregisterClassW.restype = BOOL
    user32.CreateWindowExW.argtypes = [
        DWORD, LPCWSTR, LPCWSTR, DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        HWND, HMENU, HINSTANCE, ctypes.c_void_p,
    ]
    user32.CreateWindowExW.restype = HWND
    user32.DestroyWindow.argtypes = [HWND]
    user32.DestroyWindow.restype = BOOL
    user32.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT
    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), HWND, UINT, UINT]
    user32.GetMessageW.restype = ctypes.c_int
    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = BOOL
    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = LRESULT
    user32.PostQuitMessage.argtypes = [ctypes.c_int]
    user32.PostQuitMessage.restype = None
    user32.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.PostMessageW.restype = BOOL
    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = BOOL
    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = HMENU
    user32.AppendMenuW.argtypes = [HMENU, UINT, ctypes.c_size_t, LPCWSTR]
    user32.AppendMenuW.restype = BOOL
    user32.TrackPopupMenu.argtypes = [HMENU, UINT, ctypes.c_int, ctypes.c_int, ctypes.c_int, HWND, ctypes.c_void_p]
    user32.TrackPopupMenu.restype = ctypes.c_int
    user32.DestroyMenu.argtypes = [HMENU]
    user32.DestroyMenu.restype = BOOL
    user32.SetForegroundWindow.argtypes = [HWND]
    user32.SetForegroundWindow.restype = BOOL
    user32.LoadImageW.argtypes = [HINSTANCE, LPCWSTR, UINT, ctypes.c_int, ctypes.c_int, UINT]
    user32.LoadImageW.restype = HANDLE
    user32.LoadIconW.argtypes = [HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = HICON
    user32.DestroyIcon.argtypes = [HICON]
    user32.DestroyIcon.restype = BOOL
    user32.OpenClipboard.argtypes = [HWND]
    user32.OpenClipboard.restype = BOOL
    user32.EmptyClipboard.argtypes = []
    user32.EmptyClipboard.restype = BOOL
    user32.SetClipboardData.argtypes = [UINT, HANDLE]
    user32.SetClipboardData.restype = HANDLE
    user32.CloseClipboard.argtypes = []
    user32.CloseClipboard.restype = BOOL

    shell32.Shell_NotifyIconW.argtypes = [DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = BOOL

    kernel32.GetModuleHandleW.argtypes = [LPCWSTR]
    kernel32.GetModuleHandleW.restype = HMODULE
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, BOOL, LPCWSTR]
    kernel32.CreateMutexW.restype = HANDLE
    kernel32.CloseHandle.argtypes = [HANDLE]
    kernel32.CloseHandle.restype = BOOL
    kernel32.GlobalAlloc.argtypes = [UINT, ctypes.c_size_t]
    kernel32.GlobalAlloc.restype = HGLOBAL
    kernel32.GlobalLock.argtypes = [HGLOBAL]
    kernel32.GlobalLock.restype = ctypes.c_void_p
    kernel32.GlobalUnlock.argtypes = [HGLOBAL]
    kernel32.GlobalUnlock.restype = BOOL
    kernel32.GlobalFree.argtypes = [HGLOBAL]
    kernel32.GlobalFree.restype = HGLOBAL

    return SimpleNamespace(user32=user32, shell32=shell32, kernel32=kernel32)


def _acquire_single_instance(api=None):
    api = api or _load_win32()
    handle = api.kernel32.CreateMutexW(None, False, MUTEX_NAME)
    err = ctypes.get_last_error()
    if not handle:
        raise OSError(err, f"CreateMutexW failed with Win32 error {err}")
    return handle, err == ERROR_ALREADY_EXISTS, api


def _release_mutex(api, handle) -> None:
    if not handle:
        return
    try:
        api.kernel32.CloseHandle(handle)
    except Exception:
        pass


def _close_reg_key(key) -> None:
    close = getattr(key, "Close", None)
    if callable(close):
        close()


def build_autostart_command(*, environ=None, executable: str | None = None, module_name: str | None = None) -> str:
    """Build the fixed HKCU Run command, preferring the installed allharnessw.exe shim."""
    env = os.environ if environ is None else environ
    install_dir = str(env.get("ALLHARNESS_INSTALL_DIR") or "").strip()
    if install_dir:
        exe = Path(install_dir).expanduser() / "allharnessw.exe"
        return f'"{exe}" --autostart'

    exe_text = str(executable or sys.executable)
    exe = Path(exe_text)
    if exe.name.lower() == "python.exe":
        pythonw = exe.with_name("pythonw.exe")
        if pythonw.is_file():
            exe = pythonw
    if module_name is None:
        module_name = "tools.agent_board.cli" if (__package__ or "").startswith("tools.") else "agent_board.cli"
    return f'"{exe}" -I -m {module_name} tray --autostart'


def read_autostart_command() -> str:
    if winreg is None:
        return ""
    key = None
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_READ)
        value, value_type = winreg.QueryValueEx(key, RUN_VALUE_NAME)
        if value_type in (winreg.REG_SZ, winreg.REG_EXPAND_SZ):
            return str(value or "")
    except OSError:
        return ""
    finally:
        if key is not None:
            _close_reg_key(key)
    return ""


def is_autostart_enabled() -> bool:
    return bool(read_autostart_command())


def enable_autostart(command: str | None = None) -> bool:
    if winreg is None:
        return False
    key = None
    try:
        key = winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE)
        winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, command or build_autostart_command())
        return True
    except OSError:
        return False
    finally:
        if key is not None:
            _close_reg_key(key)


def disable_autostart() -> bool:
    if winreg is None:
        return False
    key = None
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE)
    except OSError:
        return True  # Missing Run key already means the desired disabled state.
    try:
        try:
            winreg.DeleteValue(key, RUN_VALUE_NAME)
        except FileNotFoundError:
            pass
        return True
    except OSError:
        return False
    finally:
        _close_reg_key(key)


def set_autostart_enabled(enabled: bool) -> bool:
    return enable_autostart() if enabled else disable_autostart()


class RollingLog:
    """Thread-safe single-file rolling log capped at max_bytes.

    Instead of rotating into a second file, the oldest half is discarded in-place
    when the cap would be exceeded.  This keeps `<state-dir>/tray.log` bounded
    for a pythonw.exe process that has no console streams.
    """

    def __init__(self, path: str | Path, *, max_bytes: int = MAX_TRAY_LOG_BYTES) -> None:
        self.path = Path(path)
        self.max_bytes = int(max_bytes)
        self._lock = threading.RLock()

    def _line(self, level: str, message: str) -> bytes:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        safe = str(message).replace("\r", " ").replace("\n", " ")
        return f"{stamp} [{level}] {safe}\n".encode("utf-8", "replace")

    def write(self, level: str, message: str) -> None:
        line = self._line(level, message)
        if len(line) > self.max_bytes:
            line = line[-self.max_bytes:]
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                existing = self.path.read_bytes() if self.path.exists() else b""
                if len(existing) + len(line) > self.max_bytes:
                    keep = max(0, self.max_bytes - len(line))
                    existing = existing[-keep:] if keep else b""
                    first_newline = existing.find(b"\n")
                    if 0 <= first_newline < len(existing) - 1:
                        existing = existing[first_newline + 1:]
                    elif len(existing) + len(line) > self.max_bytes:
                        existing = b""
                    self.path.write_bytes(existing + line)
                else:
                    with self.path.open("ab") as handle:
                        handle.write(line)
            except OSError:
                pass

    def info(self, message: str) -> None:
        self.write("INFO", message)

    def warning(self, message: str) -> None:
        self.write("WARN", message)

    def error(self, message: str) -> None:
        self.write("ERROR", message)

    def exception(self, message: str, exc: BaseException) -> None:
        # Exception text can carry paths, but must never carry clipboard/password material.
        self.error(f"{message}: {type(exc).__name__}: {exc}")


def create_server_runtime(server_argv: list[str]):
    """Adapter seam for Agent 1's runtime implementation; unit tests may inject a mock."""
    try:
        from . import server as server_module
    except ImportError:  # direct source-tree execution fallback, matching server.py conventions
        from agent_board import server as server_module  # type: ignore[no-redef]
    return server_module.create_runtime(server_argv)


def open_path(path: str | Path) -> None:
    starter = getattr(os, "startfile", None)
    if callable(starter):
        starter(str(path))
    else:
        webbrowser.open(Path(path).resolve().as_uri())


def installed_client_exe(environ: dict[str, str] | None = None, executable: str | Path | None = None) -> Path | None:
    env = os.environ if environ is None else environ
    candidates: list[Path] = []
    install_dir = str(env.get("ALLHARNESS_INSTALL_DIR") or "").strip()
    if install_dir:
        candidates.append(Path(install_dir) / "allharness-client.exe")
    try:
        current = Path(executable or sys.executable).resolve()
    except OSError:
        current = Path(sys.executable)
    if current.parent.name.lower() == "runtime":
        candidates.append(current.parent.parent / "allharness-client.exe")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def launch_client_shell(argv: list[str], *, cwd: str | Path) -> bool:
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    subprocess.Popen(argv, cwd=str(cwd), creationflags=creationflags, close_fds=True)
    return True


def copy_text_to_clipboard(text: str) -> bool:
    if not text or not is_windows():
        return False
    api = _load_win32()
    user32 = api.user32
    kernel32 = api.kernel32
    if not user32.OpenClipboard(None):
        return False
    allocated = None
    try:
        if not user32.EmptyClipboard():
            return False
        data = (text + "\0").encode("utf-16-le")
        allocated = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
        if not allocated:
            return False
        ptr = kernel32.GlobalLock(allocated)
        if not ptr:
            kernel32.GlobalFree(allocated)
            allocated = None
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            kernel32.GlobalUnlock(allocated)
        if not user32.SetClipboardData(CF_UNICODETEXT, allocated):
            kernel32.GlobalFree(allocated)
            allocated = None
            return False
        allocated = None  # Clipboard now owns the memory.
        return True
    finally:
        if allocated:
            try:
                kernel32.GlobalFree(allocated)
            except Exception:
                pass
        user32.CloseClipboard()


class TrayApplication:
    """Runtime lifecycle and menu-action adapter used by the Win32 tray shell."""

    def __init__(
        self,
        *,
        host: str,
        port: int,
        workspace: str | Path,
        state_dir: str | Path,
        autostart: bool = False,
        no_browser: bool = False,
        runtime_factory=None,
        logger: RollingLog | None = None,
        browser_open=None,
        path_opener=None,
        clipboard_writer=None,
        client_launcher=None,
    ) -> None:
        self.host = host
        self.port = int(port)
        self.workspace = Path(workspace)
        self.state_dir = Path(state_dir)
        self.runtime_factory = runtime_factory or create_server_runtime
        self.logger = logger or RollingLog(self.state_dir / "tray.log")
        self.browser_open = browser_open or webbrowser.open
        self.path_opener = path_opener or open_path
        self.clipboard_writer = clipboard_writer or copy_text_to_clipboard
        self.client_launcher = client_launcher or launch_client_shell
        self._open_browser_on_next_start = bool(not autostart and not no_browser)
        self._runtime_lock = threading.RLock()
        self.runtime = None
        self.runtime_thread: threading.Thread | None = None

    def server_argv(self) -> list[str]:
        argv = [
            "--host", self.host,
            "--port", str(self.port),
            "--workspace", str(self.workspace),
            "--state-dir", str(self.state_dir),
        ]
        if self._open_browser_on_next_start:
            argv.append("--open-browser")
        return argv

    def _serve_runtime(self, runtime) -> None:
        try:
            runtime.serve_forever()
        except Exception as exc:
            self.logger.exception("gateway serve thread stopped unexpectedly", exc)

    def start_runtime(self) -> None:
        with self._runtime_lock:
            if self.runtime_thread is not None and self.runtime_thread.is_alive():
                return
            argv = self.server_argv()
            runtime = self.runtime_factory(argv)
            thread = threading.Thread(
                target=self._serve_runtime,
                args=(runtime,),
                name="AllHarnessGatewayRuntime",
                daemon=True,
            )
            self.runtime = runtime
            self.runtime_thread = thread
            try:
                thread.start()
            except Exception:
                try:
                    runtime.shutdown()
                finally:
                    self.runtime = None
                    self.runtime_thread = None
                raise
            self._open_browser_on_next_start = False
            try:
                if __package__:
                    from . import gateway_control
                else:
                    from agent_board import gateway_control
                gateway_control.register_controller(
                    mode="tray",
                    boot_id=getattr(runtime, "boot_id", None),
                    started_at=getattr(runtime, "started_at", None),
                    restart_fn=lambda **_kwargs: threading.Thread(
                        target=self.restart_runtime,
                        name="AllHarnessGatewayRestart",
                        daemon=True,
                    ).start(),
                )
            except Exception as exc:
                self.logger.warning(f"gateway control registration failed: {type(exc).__name__}")
            self.logger.info("gateway runtime started")

    def stop_runtime(self) -> None:
        with self._runtime_lock:
            runtime = self.runtime
            thread = self.runtime_thread
            self.runtime = None
            self.runtime_thread = None
        if runtime is not None:
            try:
                runtime.shutdown()
            except Exception as exc:
                self.logger.exception("gateway shutdown failed", exc)
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5)
            if thread.is_alive():
                self.logger.warning("gateway serve thread did not stop within 5 seconds")

    def restart_runtime(self) -> bool:
        self.logger.info("gateway restart requested")
        self.stop_runtime()
        try:
            self.start_runtime()
        except Exception as exc:
            self.logger.exception("gateway restart failed", exc)
            return False
        self.logger.info("gateway restart completed")
        return True

    def runtime_port(self) -> int:
        runtime = self.runtime
        return int(getattr(runtime, "port", self.port) or self.port)

    def runtime_host(self) -> str:
        runtime = self.runtime
        return str(getattr(runtime, "host", self.host) or self.host)

    def gateway_url(self) -> str:
        runtime = self.runtime
        url = str(getattr(runtime, "gateway_url", "") or "")
        if url:
            return url.rstrip("/")
        host = self.runtime_host()
        display = f"[{host}]" if ":" in host and not host.startswith("[") else host
        return f"http://{display}:{self.runtime_port()}"

    def runtime_running(self) -> bool:
        thread = self.runtime_thread
        return bool(self.runtime is not None and thread is not None and thread.is_alive())

    def status_text(self) -> str:
        if self.runtime_running():
            return f"状态：运行中 ({self.runtime_host()}:{self.runtime_port()})"
        return "状态：已停止"

    def tooltip_text(self) -> str:
        if self.runtime_running():
            return f"AllHarness · {self.runtime_host()}:{self.runtime_port()}"
        return "AllHarness"

    def open_cockpit(self) -> bool:
        url = f"{self.gateway_url()}/_board"
        try:
            client = installed_client_exe()
            if client is not None:
                argv = [
                    str(client),
                    "--workspace", str(self.workspace),
                    "--state-dir", str(self.state_dir),
                    "--port", str(self.runtime_port()),
                ]
                try:
                    if self.client_launcher(argv, cwd=client.parent):
                        return True
                except Exception as exc:
                    self.logger.exception("failed to launch desktop client", exc)
            self.browser_open(url)
            return True
        except Exception as exc:
            self.logger.exception("failed to open cockpit", exc)
            return False

    def open_state_dir(self) -> bool:
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            self.path_opener(self.state_dir)
            return True
        except Exception as exc:
            self.logger.exception("failed to open state directory", exc)
            return False

    def console_password(self) -> str:
        # read_private_token refuses symlinks/oversized/non-printable files and never logs content.
        return pairing.read_private_token(self.state_dir / "console-password")

    def has_console_password(self) -> bool:
        return bool(self.console_password())

    def copy_console_password(self) -> bool:
        password = self.console_password()
        if not password:
            self.logger.info("console password file is not available")
            return False
        try:
            ok = bool(self.clipboard_writer(password))
        except Exception as exc:
            self.logger.exception("failed to copy console password", exc)
            return False
        self.logger.info("console password copied to clipboard" if ok else "clipboard copy was rejected")
        return ok

    def toggle_autostart(self) -> bool:
        enabled = is_autostart_enabled()
        ok = set_autostart_enabled(not enabled)
        if ok:
            self.logger.info("autostart disabled" if enabled else "autostart enabled")
        else:
            self.logger.error("autostart registry update failed")
        return ok


def resolve_state_dir(workspace: str | Path, state_dir_arg: str = "") -> Path:
    raw = str(state_dir_arg or os.environ.get("ALLHARNESS_STATE_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return pairing.default_state_dir(Path(workspace))


def open_existing_gateway(workspace: str | Path, *, state_dir: str = "", open_browser: bool = True) -> bool:
    runtime_info = pairing.discover_local_runtime(workspace, state_dir=state_dir or "")
    gateway = str(runtime_info.get("gateway") or "").strip().rstrip("/")
    if not gateway:
        return False
    if open_browser:
        webbrowser.open(f"{gateway}/_board")
    return True


class WindowsTray:
    """Small Win32 message-window + NOTIFYICON shell, implemented with ctypes."""

    def __init__(self, app: TrayApplication, *, api=None) -> None:
        self.app = app
        self.api = api or _load_win32()
        self.hwnd = None
        self.hicon = None
        self._icon_owned = False
        self._nid = None
        self._tray_added = False
        self._exiting = False
        self._wndproc = None
        self._class_name = f"AllHarnessTrayWindow_{os.getpid()}_{id(self):x}"
        self._hinstance = None

    def run(self) -> int:
        try:
            self._create_window()
            self._add_tray_icon()
            self._message_loop()
        finally:
            self._remove_tray_icon()
            self._destroy_window()
        return 0

    def _create_window(self) -> None:
        user32 = self.api.user32
        kernel32 = self.api.kernel32
        wndproc_type = ctypes.WINFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)
        self._wndproc = wndproc_type(self._window_proc)
        self._hinstance = kernel32.GetModuleHandleW(None)

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.style = CS_DBLCLKS
        wc.lpfnWndProc = ctypes.cast(self._wndproc, ctypes.c_void_p).value
        wc.cbClsExtra = 0
        wc.cbWndExtra = 0
        wc.hInstance = self._hinstance
        wc.hIcon = None
        wc.hCursor = None
        wc.hbrBackground = None
        wc.lpszMenuName = None
        wc.lpszClassName = self._class_name
        wc.hIconSm = None
        atom = user32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            if err != ERROR_CLASS_ALREADY_EXISTS:
                raise OSError(err, f"RegisterClassExW failed with Win32 error {err}")

        hwnd = user32.CreateWindowExW(
            0, self._class_name, "AllHarness Tray", 0,
            0, 0, 0, 0, None, None, self._hinstance, None,
        )
        if not hwnd:
            err = ctypes.get_last_error()
            raise OSError(err, f"CreateWindowExW failed with Win32 error {err}")
        self.hwnd = hwnd

    def _destroy_window(self) -> None:
        user32 = self.api.user32
        if self.hwnd:
            try:
                user32.DestroyWindow(self.hwnd)
            except Exception:
                pass
            self.hwnd = None
        if self._hinstance and self._class_name:
            try:
                user32.UnregisterClassW(self._class_name, self._hinstance)
            except Exception:
                pass

    def _load_tray_icon(self):
        user32 = self.api.user32
        icon_path = Path(__file__).with_name("brand") / "favicon.ico"
        if icon_path.is_file():
            icon = user32.LoadImageW(None, str(icon_path), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if icon:
                self._icon_owned = True
                return icon
        self._icon_owned = False
        return user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))

    def _add_tray_icon(self) -> None:
        if not self.hwnd:
            return
        self.hicon = self._load_tray_icon()
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = TRAY_ICON_ID
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self.hicon
        nid.szTip = self.app.tooltip_text()[:120]
        if not self.api.shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)):
            err = ctypes.get_last_error()
            raise OSError(err, f"Shell_NotifyIconW(NIM_ADD) failed with Win32 error {err}")
        self._nid = nid
        self._tray_added = True

    def _remove_tray_icon(self) -> None:
        if self._tray_added and self._nid is not None:
            try:
                self.api.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
            except Exception:
                pass
        self._tray_added = False
        if self._icon_owned and self.hicon:
            try:
                self.api.user32.DestroyIcon(self.hicon)
            except Exception:
                pass
        self.hicon = None
        self._icon_owned = False

    def _message_loop(self) -> None:
        msg = MSG()
        user32 = self.api.user32
        while True:
            result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
            if result == 0:
                break
            if result == -1:
                err = ctypes.get_last_error()
                raise OSError(err, f"GetMessageW failed with Win32 error {err}")
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def _append_menu_item(self, menu, item_id: int, text: str, *, disabled: bool = False, checked: bool = False) -> None:
        flags = MF_STRING
        if disabled:
            flags |= MF_DISABLED | MF_GRAYED
        if checked:
            flags |= MF_CHECKED
        self.api.user32.AppendMenuW(menu, flags, item_id, text)

    def _show_menu(self) -> None:
        if not self.hwnd:
            return
        user32 = self.api.user32
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            self._append_menu_item(menu, ID_OPEN_COCKPIT, "打开控制台 (Open Cockpit)")
            self._append_menu_item(menu, ID_STATUS, self.app.status_text(), disabled=True)
            self._append_menu_item(menu, ID_OPEN_STATE_DIR, "打开状态与密码目录 (State && Password Folder)")
            has_copyable_password = self.app.has_console_password()
            copy_label = "复制首次解锁密码 (Copy First-run Password)" if has_copyable_password else "首次启动时设置密码 (Password set at first launch)"
            self._append_menu_item(menu, ID_COPY_PASSWORD, copy_label, disabled=not has_copyable_password)
            user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
            self._append_menu_item(menu, ID_AUTOSTART, "开机自动启动 (Start at Login)", checked=is_autostart_enabled())
            self._append_menu_item(menu, ID_RESTART, "重启网关 (Restart Gateway)")
            self._append_menu_item(menu, ID_EXIT, "退出 AllHarness (Exit)")

            point = POINT()
            if not user32.GetCursorPos(ctypes.byref(point)):
                point.x = 0
                point.y = 0
            user32.SetForegroundWindow(self.hwnd)
            command = user32.TrackPopupMenu(
                menu,
                TPM_RETURNCMD | TPM_NONOTIFY | TPM_RIGHTBUTTON,
                point.x,
                point.y,
                0,
                self.hwnd,
                None,
            )
            user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        finally:
            user32.DestroyMenu(menu)
        if command:
            self._dispatch_menu(command)

    def _dispatch_menu(self, command: int) -> None:
        if command == ID_OPEN_COCKPIT:
            self.app.open_cockpit()
        elif command == ID_OPEN_STATE_DIR:
            self.app.open_state_dir()
        elif command == ID_COPY_PASSWORD:
            self.app.copy_console_password()
        elif command == ID_AUTOSTART:
            self.app.toggle_autostart()
        elif command == ID_RESTART:
            self.app.restart_runtime()
        elif command == ID_EXIT:
            self.request_exit()

    def request_exit(self) -> None:
        if self._exiting:
            return
        self._exiting = True
        try:
            self.app.stop_runtime()
        finally:
            if self.hwnd:
                self.api.user32.DestroyWindow(self.hwnd)

    def _window_proc(self, hwnd, message, wparam, lparam):
        try:
            if message == WM_TRAYICON:
                if lparam == WM_LBUTTONDBLCLK:
                    self.app.open_cockpit()
                    return 0
                if lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
                    self._show_menu()
                    return 0
                return 0
            if message == WM_COMMAND:
                self._dispatch_menu(int(wparam) & 0xFFFF)
                return 0
            if message == WM_CLOSE:
                self.request_exit()
                return 0
            if message == WM_DESTROY:
                self._remove_tray_icon()
                self.api.user32.PostQuitMessage(0)
                return 0
            return self.api.user32.DefWindowProcW(hwnd, message, wparam, lparam)
        except Exception as exc:
            self.app.logger.exception("tray window procedure failed", exc)
            return 0


def run_windows_tray(app: TrayApplication, *, api=None) -> int:
    """Small seam so tests can replace the real message loop in headless automation."""
    return WindowsTray(app, api=api).run()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="AllHarness Windows system tray")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8790)
    parser.add_argument("--workspace", default=str(Path.cwd()))
    parser.add_argument("--state-dir", default="")
    parser.add_argument("--autostart", action="store_true", help="Started by Windows logon autostart; stay silent")
    parser.add_argument("--no-browser", action="store_true", help="Do not open the Cockpit browser page")
    return parser


def main(argv: list[str] | None = None) -> int:
    if not is_windows():
        print("AllHarness system tray is only supported on Windows.", file=sys.stderr)
        return 2
    args = _parser().parse_args(argv)

    try:
        workspace = Path(args.workspace).expanduser().resolve()
    except OSError as exc:
        print(f"[allharness-tray] invalid --workspace: {exc}", file=sys.stderr)
        return 2
    if not workspace.is_dir():
        print(f"[allharness-tray] invalid --workspace: not an existing directory: {workspace}", file=sys.stderr)
        return 2

    try:
        state_dir = resolve_state_dir(workspace, args.state_dir)
    except OSError as exc:
        print(f"[allharness-tray] invalid --state-dir: {exc}", file=sys.stderr)
        return 2
    logger = RollingLog(state_dir / "tray.log")

    try:
        mutex_handle, already_running, api = _acquire_single_instance()
    except Exception as exc:
        logger.exception("single-instance mutex acquisition failed", exc)
        return 2

    if already_running:
        try:
            try:
                opened = open_existing_gateway(
                    workspace,
                    state_dir=args.state_dir or os.environ.get("ALLHARNESS_STATE_DIR", ""),
                    open_browser=not args.no_browser and not args.autostart,
                )
            except Exception as exc:
                logger.exception("existing gateway discovery/open failed", exc)
                opened = False
            if not opened:
                logger.warning("existing AllHarness instance found, but no runtime descriptor was discoverable")
        finally:
            _release_mutex(api, mutex_handle)
        return 0

    app = TrayApplication(
        host=args.host,
        port=args.port,
        workspace=workspace,
        state_dir=state_dir,
        autostart=args.autostart,
        no_browser=args.no_browser,
        logger=logger,
    )
    rc = 0
    try:
        app.start_runtime()
    except Exception as exc:
        logger.exception("gateway startup failed", exc)
        _release_mutex(api, mutex_handle)
        return 2

    try:
        rc = int(run_windows_tray(app, api=api) or 0)
    except KeyboardInterrupt:
        rc = 0
    except Exception as exc:
        logger.exception("tray message loop failed", exc)
        rc = 2
    finally:
        app.stop_runtime()
        _release_mutex(api, mutex_handle)
    return rc


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
