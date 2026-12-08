"""Hardened 64-bit Win32 offscreen window capture, desktop inspection & Z-order compositor.

Key safety guarantees:
- Private ctypes.WinDLL instances with explicit argtypes/restype on EVERY Win32 API
  (prevents 64-bit HWND/HDC/HBITMAP/HGDIOBJ truncation AccessViolations).
- NEVER calls SetThreadDesktop on the caller/HTTP worker thread; uses an ephemeral
  one-shot thread when running on a non-Default desktop.
- Filters DWMWA_CLOAKED hidden windows and strips invisible Win11 shadow borders via
  DWMWA_EXTENDED_FRAME_BOUNDS after capturing the full GetWindowRect.
- Flags sensitive windows (password managers, credential prompts) so offscreen
  desktop compositing never leaks secrets unless explicitly whitelisted.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from pathlib import Path
import sys
import threading
from typing import Any, Callable

_DPI_INITIALIZED = False
_WIN32_LOCK = threading.Lock()
_APIS: dict[str, Any] | None = None

_HGDI_ERROR = ctypes.c_void_p(-1).value
_PW_RENDERFULLCONTENT = 0x00000002
_PW_CLIENTONLY_RENDERFULL = 0x00000003
_GW_HWNDNEXT = 2
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_UOI_NAME = 2
_DESKTOP_CAPTURE_RIGHTS = 0x01FF  # READOBJECTS | CREATEWINDOW | HOOKCONTROL | ENUMERATE | WRITEOBJECTS

_SENSITIVE_PROC_TOKENS = (
    "keepass", "1password", "bitwarden", "enpass", "lastpass", "dashlane", "roboform",
    "credentialuibroker", "consent.exe", "mstsc.exe",
)
_SENSITIVE_TITLE_TOKENS = (
    "1password", "bitwarden", "keepass", "lastpass", "password", "密码", "凭据",
    "secrets.local.env", "windows security", "windows 安全",
)


class _RECT(ctypes.Structure):
    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", ctypes.c_long),
        ("biHeight", ctypes.c_long),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", ctypes.c_long),
        ("biYPelsPerMeter", ctypes.c_long),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


def _get_apis() -> dict[str, Any]:
    global _APIS
    if _APIS is not None:
        return _APIS
    with _WIN32_LOCK:
        if _APIS is not None:
            return _APIS
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        try:
            dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
        except Exception:
            dwmapi = None

        HGDIOBJ = getattr(wintypes, "HGDIOBJ", ctypes.c_void_p)
        HDESK = getattr(wintypes, "HDESK", ctypes.c_void_p)
        HWINSTA = getattr(wintypes, "HWINSTA", ctypes.c_void_p)

        # user32 declarations
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetTopWindow.argtypes = [wintypes.HWND]
        user32.GetTopWindow.restype = wintypes.HWND
        user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetWindow.restype = wintypes.HWND
        user32.IsWindowVisible.argtypes = [wintypes.HWND]
        user32.IsWindowVisible.restype = wintypes.BOOL
        user32.IsIconic.argtypes = [wintypes.HWND]
        user32.IsIconic.restype = wintypes.BOOL
        user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
        user32.GetWindowTextLengthW.restype = ctypes.c_int
        user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetWindowTextW.restype = ctypes.c_int
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        user32.GetClassNameW.restype = ctypes.c_int
        user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
        user32.GetWindowRect.restype = wintypes.BOOL
        user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.GetWindowDC.argtypes = [wintypes.HWND]
        user32.GetWindowDC.restype = wintypes.HDC
        user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        user32.ReleaseDC.restype = ctypes.c_int
        user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
        user32.PrintWindow.restype = wintypes.BOOL
        user32.GetProcessWindowStation.argtypes = []
        user32.GetProcessWindowStation.restype = HWINSTA
        user32.GetThreadDesktop.argtypes = [wintypes.DWORD]
        user32.GetThreadDesktop.restype = HDESK
        user32.OpenInputDesktop.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenInputDesktop.restype = HDESK
        user32.OpenDesktopW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        user32.OpenDesktopW.restype = HDESK
        user32.SetThreadDesktop.argtypes = [HDESK]
        user32.SetThreadDesktop.restype = wintypes.BOOL
        user32.CloseDesktop.argtypes = [HDESK]
        user32.CloseDesktop.restype = wintypes.BOOL
        user32.GetUserObjectInformationW.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)
        ]
        user32.GetUserObjectInformationW.restype = wintypes.BOOL

        # gdi32 declarations
        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.SelectObject.argtypes = [wintypes.HDC, HGDIOBJ]
        gdi32.SelectObject.restype = HGDIOBJ
        gdi32.DeleteObject.argtypes = [HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.GetDIBits.argtypes = [
            wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
            ctypes.c_void_p, ctypes.POINTER(_BITMAPINFOHEADER), wintypes.UINT,
        ]
        gdi32.GetDIBits.restype = ctypes.c_int

        # kernel32 declarations
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.GetCurrentProcessId.argtypes = []
        kernel32.GetCurrentProcessId.restype = wintypes.DWORD
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        kernel32.ProcessIdToSessionId.restype = wintypes.BOOL

        if dwmapi is not None:
            dwmapi.DwmGetWindowAttribute.argtypes = [
                wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD
            ]
            dwmapi.DwmGetWindowAttribute.restype = ctypes.c_long

        _APIS = {"user32": user32, "gdi32": gdi32, "kernel32": kernel32, "dwmapi": dwmapi}
        return _APIS


def ensure_dpi_aware() -> None:
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED or sys.platform != "win32":
        return
    _DPI_INITIALIZED = True
    try:
        user32 = _get_apis()["user32"]
        user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _user_obj_name(user32: Any, handle: Any) -> str:
    if not handle:
        return ""
    buf = ctypes.create_unicode_buffer(256)
    needed = wintypes.DWORD(0)
    try:
        if user32.GetUserObjectInformationW(handle, _UOI_NAME, buf, ctypes.sizeof(buf), ctypes.byref(needed)):
            return str(buf.value or "").strip()
    except Exception:
        pass
    return ""


def get_desktop_state() -> dict[str, Any]:
    """Inspect current Windows Session, WindowStation, ThreadDesktop, and InputDesktop."""
    if sys.platform != "win32":
        return {"platform": sys.platform, "isInteractive": True, "isSameDesktop": True, "isLocked": False}
    apis = _get_apis()
    user32, kernel32 = apis["user32"], apis["kernel32"]
    sid = wintypes.DWORD(0)
    kernel32.ProcessIdToSessionId(kernel32.GetCurrentProcessId(), ctypes.byref(sid))
    winsta = _user_obj_name(user32, user32.GetProcessWindowStation())
    tdesk = _user_obj_name(user32, user32.GetThreadDesktop(kernel32.GetCurrentThreadId()))
    idesk = ""
    h_inp = user32.OpenInputDesktop(0, False, 0x0001)
    if h_inp:
        try:
            idesk = _user_obj_name(user32, h_inp)
        finally:
            user32.CloseDesktop(h_inp)
    is_locked = idesk.lower() in ("winlogon", "screen-saver")
    is_interactive = winsta.lower() == "winsta0" and int(sid.value) > 0
    return {
        "sessionId": int(sid.value),
        "windowStation": winsta,
        "threadDesktop": tdesk,
        "inputDesktop": idesk or "unknown",
        "isSameDesktop": bool(tdesk and idesk and tdesk.lower() == idesk.lower()),
        "isLocked": is_locked,
        "isInteractive": is_interactive,
    }


def run_on_default_desktop(fn: Callable[[], Any]) -> Any:
    """Execute `fn()` on WinSta0\\Default using an ephemeral thread if current thread is elsewhere.

    Never mutates the caller/HTTP worker thread's desktop binding.
    """
    if sys.platform != "win32":
        return fn()
    apis = _get_apis()
    user32, kernel32 = apis["user32"], apis["kernel32"]
    tdesk = _user_obj_name(user32, user32.GetThreadDesktop(kernel32.GetCurrentThreadId()))
    if tdesk.lower() == "default":
        return fn()

    result_box: dict[str, Any] = {}
    err_box: list[BaseException] = []

    def _worker() -> None:
        orig_hdesk = user32.GetThreadDesktop(kernel32.GetCurrentThreadId())
        hdesk = user32.OpenDesktopW("Default", 0, False, _DESKTOP_CAPTURE_RIGHTS)
        if hdesk:
            try:
                user32.SetThreadDesktop(hdesk)
                result_box["val"] = fn()
            except BaseException as exc:
                err_box.append(exc)
            finally:
                if orig_hdesk:
                    user32.SetThreadDesktop(orig_hdesk)
                user32.CloseDesktop(hdesk)
        else:
            try:
                result_box["val"] = fn()
            except BaseException as exc:
                err_box.append(exc)

    t = threading.Thread(target=_worker, name="ah-win32-desktop", daemon=True)
    t.start()
    t.join(timeout=15.0)
    if err_box:
        raise err_box[0]
    if "val" not in result_box:
        raise TimeoutError("Win32 ephemeral desktop thread timed out")
    return result_box["val"]


def win32_proc_name(pid: int) -> str:
    if sys.platform != "win32" or pid <= 0:
        return ""
    apis = _get_apis()
    kernel32 = apis["kernel32"]
    hproc = kernel32.OpenProcess(0x1000, False, pid)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(260)
        sz = wintypes.DWORD(260)
        if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
            return Path(buf.value).name
    except Exception:
        pass
    finally:
        kernel32.CloseHandle(hproc)
    return ""


def win32_window_class(hwnd: int) -> str:
    if sys.platform != "win32" or not hwnd:
        return ""
    user32 = _get_apis()["user32"]
    try:
        cbuf = ctypes.create_unicode_buffer(256)
        if user32.GetClassNameW(hwnd, cbuf, 256):
            return cbuf.value.strip()
    except Exception:
        pass
    return ""


def is_sensitive_window(title: str, process: str = "") -> bool:
    t_low = str(title or "").strip().lower()
    p_low = str(process or "").strip().lower()
    return any(tok in p_low for tok in _SENSITIVE_PROC_TOKENS) or any(tok in t_low for tok in _SENSITIVE_TITLE_TOKENS)


def list_windows_win32(
    *,
    filter_text: str = "",
    limit: int = 40,
    z_order: bool = False,
    privacy_fn: Callable[[str, str, str], tuple[bool, str]] | None = None,
) -> list[dict[str, Any]]:
    """Enumerate visible top-level windows via hardened 64-bit Win32 APIs."""
    if sys.platform != "win32":
        return []
    ensure_dpi_aware()
    apis = _get_apis()
    user32, dwmapi = apis["user32"], apis["dwmapi"]

    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    filt = str(filter_text or "").strip().lower()
    lim = max(1, min(100, int(limit or 40)))
    windows: list[dict[str, Any]] = []

    hwnds: list[int] = []
    cur = int(user32.GetTopWindow(0) or 0)
    seen: set[int] = set()
    while cur and cur not in seen and len(hwnds) < 512:
        seen.add(cur)
        hwnds.append(cur)
        cur = int(user32.GetWindow(cur, _GW_HWNDNEXT) or 0)

    for z_idx, hwnd in enumerate(hwnds):
        if not user32.IsWindowVisible(hwnd):
            continue
        if dwmapi is not None:
            cloaked = ctypes.c_int(0)
            try:
                if dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
                    if cloaked.value != 0:
                        continue
            except Exception:
                pass

        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            continue
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            continue

        win_rect = _RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(win_rect)):
            continue
        vis_rect = _RECT()
        got_vis = False
        if dwmapi is not None:
            try:
                if dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(vis_rect), ctypes.sizeof(vis_rect)) == 0:
                    got_vis = True
            except Exception:
                pass
        if not got_vis:
            vis_rect = win_rect

        w = int(vis_rect.right - vis_rect.left)
        h = int(vis_rect.bottom - vis_rect.top)
        if w < 40 or h < 40:
            continue

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pname = win32_proc_name(int(pid.value))
        cname = win32_window_class(hwnd)
        is_priv = bool(privacy_fn(title, cname, pname)[0]) if privacy_fn is not None else False
        if filt and filt not in title.lower() and filt not in pname.lower() and filt not in cname.lower():
            continue

        windows.append({
            "hwnd": int(hwnd),
            "title": title[:160],
            "className": cname[:120],
            "process": pname,
            "pid": int(pid.value),
            "zOrder": z_idx,
            "isForeground": int(hwnd) == fg_hwnd,
            "minimized": bool(user32.IsIconic(hwnd)),
            "isPrivacyOverlay": is_priv,
            "isSensitive": is_sensitive_window(title, pname),
            "rect": {
                "left": int(vis_rect.left),
                "top": int(vis_rect.top),
                "width": w,
                "height": h,
            },
            "windowRect": {
                "left": int(win_rect.left),
                "top": int(win_rect.top),
                "width": max(1, int(win_rect.right - win_rect.left)),
                "height": max(1, int(win_rect.bottom - win_rect.top)),
            },
        })

    if not z_order:
        windows.sort(key=lambda x: (not x["isForeground"], x["minimized"], -(x["rect"]["width"] * x["rect"]["height"])))
    return windows[:lim]


def analyze_blank_frame(img: Any) -> dict[str, Any]:
    """Multi-signal blank/black frame detector distinguishing dark IDEs from pure-black GPU/privacy failures."""
    try:
        from PIL import Image, ImageFilter

        extrema = img.getextrema()
        if not extrema:
            return {"isBlank": False, "isPureBlack": False, "blankKind": "none", "blankScore": 0.0}
        if isinstance(extrema[0], (int, float)):
            max_span = float(extrema[1] - extrema[0])
            max_hi = float(extrema[1])
        else:
            max_span = float(max(hi - lo for lo, hi in extrema))
            max_hi = float(max(hi for _, hi in extrema))

        if max_hi <= 8 and max_span <= 8:
            return {"isBlank": True, "isPureBlack": True, "blankKind": "pure_black", "blankScore": 1.0}
        if max_span <= 4:
            return {"isBlank": True, "isPureBlack": False, "blankKind": "uniform_solid", "blankScore": 0.98}

        small = img.convert("L").resize((96, 96), Image.Resampling.NEAREST)
        hist = small.histogram()
        total = max(1, sum(hist))
        black_ratio = sum(hist[:12]) / total
        edges = small.filter(ImageFilter.FIND_EDGES)
        edge_vals = list(getattr(edges, "get_flattened_data", edges.getdata)())
        edge_ratio = sum(1 for v in edge_vals if v > 18) / max(1, len(edge_vals))

        if black_ratio >= 0.985 and edge_ratio < 0.005:
            return {"isBlank": True, "isPureBlack": True, "blankKind": "pure_black", "blankScore": round(black_ratio, 3)}

        win_sum = sum(hist[:9])
        max_win = win_sum
        for idx in range(9, len(hist)):
            win_sum += hist[idx] - hist[idx - 9]
            if win_sum > max_win:
                max_win = win_sum
        dom_ratio = max_win / total
        if dom_ratio >= 0.992 and edge_ratio < 0.003:
            return {"isBlank": True, "isPureBlack": False, "blankKind": "uniform_solid", "blankScore": round(dom_ratio, 3)}
        return {"isBlank": False, "isPureBlack": False, "blankKind": "none", "blankScore": round(dom_ratio, 3)}
    except Exception:
        return {"isBlank": False, "isPureBlack": False, "blankKind": "none", "blankScore": 0.0}


def capture_window_printwindow(
    hwnd: int,
    window_rect: dict[str, int],
    visible_rect: dict[str, int] | None = None,
):
    """Capture a window offscreen using hardened 64-bit Win32 PrintWindow + DWM shadow crop."""
    if sys.platform != "win32":
        return None
    from PIL import Image

    ensure_dpi_aware()
    apis = _get_apis()
    user32, gdi32 = apis["user32"], apis["gdi32"]
    w = max(1, int(window_rect["width"]))
    h = max(1, int(window_rect["height"]))

    hwnd_dc = user32.GetWindowDC(hwnd)
    if not hwnd_dc:
        return None
    mem_dc = 0
    bmp = 0
    old_bmp = 0
    try:
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        bmp = gdi32.CreateCompatibleBitmap(hwnd_dc, w, h)
        if not mem_dc or not bmp:
            return None
        old_bmp = gdi32.SelectObject(mem_dc, bmp)
        if not old_bmp or old_bmp == _HGDI_ERROR:
            return None

        bmi = _BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        best_img = None
        for flag in (_PW_RENDERFULLCONTENT, _PW_CLIENTONLY_RENDERFULL, 0):
            if not user32.PrintWindow(hwnd, mem_dc, flag):
                continue
            buf = ctypes.create_string_buffer(w * h * 4)
            bits = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
            if not bits:
                continue
            img = Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1).copy()
            if visible_rect:
                dx = max(0, int(visible_rect["left"]) - int(window_rect["left"]))
                dy = max(0, int(visible_rect["top"]) - int(window_rect["top"]))
                cw = min(w - dx, max(1, int(visible_rect["width"])))
                ch = min(h - dy, max(1, int(visible_rect["height"])))
                if cw >= 16 and ch >= 16 and (dx > 0 or dy > 0 or cw < w or ch < h):
                    img = img.crop((dx, dy, dx + cw, dy + ch))
            blank = analyze_blank_frame(img)
            if not blank["isPureBlack"]:
                return img
            if best_img is None:
                best_img = img
        return best_img
    except Exception:
        return None
    finally:
        if old_bmp and old_bmp != _HGDI_ERROR and mem_dc:
            gdi32.SelectObject(mem_dc, old_bmp)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def composite_desktop_offscreen(
    monitor_rect: dict[str, int],
    windows: list[dict[str, Any]],
    *,
    capture_fn: Callable[[dict[str, Any]], Any] | None = None,
    exclude_sensitive: bool = True,
    allow_hwnds: set[int] | None = None,
) -> tuple[Any, dict[str, Any]]:
    """Composite visible non-privacy windows back-to-front in Z-order onto a virtual monitor canvas."""
    from PIL import Image

    mw = max(1, int(monitor_rect["width"]))
    mh = max(1, int(monitor_rect["height"]))
    m_left = int(monitor_rect["left"])
    m_top = int(monitor_rect["top"])
    m_right = m_left + mw
    m_bottom = m_top + mh

    canvas = Image.new("RGB", (mw, mh), (18, 22, 30))
    captured_titles: list[str] = []
    captured_hwnds: list[int] = []
    excluded_sensitive: list[str] = []

    ordered = sorted(windows, key=lambda x: -int(x.get("zOrder", 0)))  # back-to-front
    for w in ordered:
        if w.get("minimized") or w.get("isPrivacyOverlay"):
            continue
        hwnd = int(w.get("hwnd") or 0)
        if allow_hwnds is not None and hwnd not in allow_hwnds:
            continue
        if exclude_sensitive and (w.get("isSensitive") or is_sensitive_window(str(w.get("title") or ""), str(w.get("process") or ""))):
            if allow_hwnds is None or hwnd not in allow_hwnds:
                excluded_sensitive.append(str(w.get("title") or w.get("process") or hwnd)[:60])
                continue
        rect = w.get("rect") or {}
        rl = int(rect.get("left", 0))
        rt = int(rect.get("top", 0))
        rw = int(rect.get("width", 0))
        rh = int(rect.get("height", 0))
        if rw < 16 or rh < 16:
            continue
        if rl + rw <= m_left or rl >= m_right or rt + rh <= m_top or rt >= m_bottom:
            continue

        if capture_fn is not None:
            w_img = capture_fn(w)
        else:
            w_rect = w.get("windowRect") or rect
            w_img = capture_window_printwindow(hwnd, w_rect, rect)
        if w_img is None:
            continue
        if w_img.size != (rw, rh):
            w_img = w_img.resize((rw, rh), Image.Resampling.BILINEAR)
        canvas.paste(w_img, (rl - m_left, rt - m_top))
        captured_titles.append(str(w.get("title") or "")[:80])
        captured_hwnds.append(hwnd)

    return canvas, {
        "method": "offscreen_zorder_composite",
        "capturedCount": len(captured_hwnds),
        "capturedHwnds": captured_hwnds,
        "capturedWindowTitles": captured_titles,
        "excludedSensitiveWindows": excluded_sensitive,
    }
