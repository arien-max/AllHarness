"""Native 64-bit Win32 GUI automation: mouse, keyboard, window, UIAutomation & clipboard."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

from . import mcp_capture_win, mcp_host_auth, mcp_media, mcp_screen

try:
    from PIL import Image, ImageGrab  # type: ignore
except Exception:
    Image = None
    ImageGrab = None

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_MIDDLEDOWN = 0x0020
_MOUSEEVENTF_MIDDLEUP = 0x0040
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_HWHEEL = 0x1000
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_ABSOLUTE = 0x8000

_KEYEVENTF_EXTENDEDKEY = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004

_EXTENDED_VKS = frozenset({0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0xA3, 0xA5})

_VK_MAP: dict[str, int] = {
    "backspace": 0x08, "bs": 0x08, "tab": 0x09, "enter": 0x0D, "return": 0x0D,
    "shift": 0x10, "ctrl": 0x11, "control": 0x11, "alt": 0x12, "menu": 0x12,
    "pause": 0x13, "capslock": 0x14, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22,
    "end": 0x23, "home": 0x24, "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "printscreen": 0x2C, "prtsc": 0x2C, "insert": 0x2D, "ins": 0x2D, "delete": 0x2E, "del": 0x2E,
    "win": 0x5B, "lwin": 0x5B, "rwin": 0x5C, "apps": 0x5D,
    "f1": 0x70, "f2": 0x71, "f3": 0x72, "f4": 0x73, "f5": 0x74, "f6": 0x75,
    "f7": 0x76, "f8": 0x77, "f9": 0x78, "f10": 0x79, "f11": 0x7A, "f12": 0x7B,
    "numlock": 0x90, "scrolllock": 0x91,
    "lshift": 0xA0, "rshift": 0xA1, "lctrl": 0xA2, "rctrl": 0xA3, "lalt": 0xA4, "ralt": 0xA5,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE, "/": 0xBF, "`": 0xC0,
    "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}
for _ch in "0123456789abcdefghijklmnopqrstuvwxyz":
    _VK_MAP[_ch] = ord(_ch.upper())


def _norm_abs_coord(x: int, y: int, vx: int, vy: int, vw: int, vh: int) -> tuple[int, int]:
    """Normalize virtual-desktop coordinates (supporting negative secondary monitors) to 0..65535."""
    w = max(1, int(vw))
    h = max(1, int(vh))
    nx = int(round(((int(x) - int(vx)) * 65535.0) / max(1, w - 1))) if w > 1 else 0
    ny = int(round(((int(y) - int(vy)) * 65535.0) / max(1, h - 1))) if h > 1 else 0
    return max(0, min(65535, nx)), max(0, min(65535, ny))


def _parse_hotkey(combo: str | list[str]) -> list[int]:
    """Parse hotkey string like 'ctrl+shift+s' or ['ctrl', 'c'] into Win32 VK codes."""
    if isinstance(combo, list):
        parts = [str(x).strip().lower() for x in combo if str(x).strip()]
    else:
        parts = [p.strip().lower() for p in str(combo or "").replace("-", "+").split("+") if p.strip()]
    vks: list[int] = []
    for p in parts:
        vk = _VK_MAP.get(p)
        if vk is None and len(p) == 1:
            vk = ord(p.upper())
        if vk is None:
            raise ValueError(f"未知按键名: {p}")
        vks.append(vk)
    return vks


if sys.platform == "win32":
    ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

    class _MOUSEINPUT(ctypes.Structure):
        _fields_ = [
            ("dx", wintypes.LONG),
            ("dy", wintypes.LONG),
            ("mouseData", wintypes.DWORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _KEYBDINPUT(ctypes.Structure):
        _fields_ = [
            ("wVk", wintypes.WORD),
            ("wScan", wintypes.WORD),
            ("dwFlags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _HARDWAREINPUT(ctypes.Structure):
        _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]

    class _INPUT_UNION(ctypes.Union):
        _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]

    class _INPUT(ctypes.Structure):
        _fields_ = [("type", wintypes.DWORD), ("_pad", wintypes.DWORD), ("u", _INPUT_UNION)] if ctypes.sizeof(ctypes.c_void_p) == 8 else [("type", wintypes.DWORD), ("u", _INPUT_UNION)]

    class _POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class _RECT(ctypes.Structure):
        _fields_ = [("left", wintypes.LONG), ("top", wintypes.LONG), ("right", wintypes.LONG), ("bottom", wintypes.LONG)]

    _USER32 = ctypes.WinDLL("user32", use_last_error=True)
    _KERNEL32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _SHELL32 = ctypes.WinDLL("shell32", use_last_error=True)

    _USER32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(_INPUT), ctypes.c_int]
    _USER32.SendInput.restype = wintypes.UINT
    _USER32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _USER32.GetSystemMetrics.restype = ctypes.c_int
    _USER32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]
    _USER32.GetCursorPos.restype = wintypes.BOOL
    _USER32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(_RECT)]
    _USER32.GetWindowRect.restype = wintypes.BOOL
    _USER32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(_POINT)]
    _USER32.ClientToScreen.restype = wintypes.BOOL
    _USER32.GetForegroundWindow.argtypes = []
    _USER32.GetForegroundWindow.restype = wintypes.HWND
    _USER32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _USER32.SetForegroundWindow.restype = wintypes.BOOL
    _USER32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _USER32.ShowWindow.restype = wintypes.BOOL
    _USER32.MoveWindow.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.BOOL]
    _USER32.MoveWindow.restype = wintypes.BOOL
    _USER32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _USER32.SetWindowPos.restype = wintypes.BOOL
    _USER32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _USER32.PostMessageW.restype = wintypes.BOOL
    _USER32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    _USER32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _USER32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    _USER32.AttachThreadInput.restype = wintypes.BOOL
    _USER32.IsIconic.argtypes = [wintypes.HWND]
    _USER32.IsIconic.restype = wintypes.BOOL
    _USER32.OpenClipboard.argtypes = [wintypes.HWND]
    _USER32.OpenClipboard.restype = wintypes.BOOL
    _USER32.CloseClipboard.argtypes = []
    _USER32.CloseClipboard.restype = wintypes.BOOL
    _USER32.EmptyClipboard.argtypes = []
    _USER32.EmptyClipboard.restype = wintypes.BOOL
    _USER32.GetClipboardData.argtypes = [wintypes.UINT]
    _USER32.GetClipboardData.restype = wintypes.HANDLE
    _USER32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]
    _USER32.SetClipboardData.restype = wintypes.HANDLE
    _KERNEL32.GetCurrentThreadId.argtypes = []
    _KERNEL32.GetCurrentThreadId.restype = wintypes.DWORD
    _KERNEL32.GlobalAlloc.argtypes = [wintypes.UINT, ctypes.c_size_t]
    _KERNEL32.GlobalAlloc.restype = wintypes.HGLOBAL
    _KERNEL32.GlobalLock.argtypes = [wintypes.HGLOBAL]
    _KERNEL32.GlobalLock.restype = ctypes.c_void_p
    _KERNEL32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
    _KERNEL32.GlobalUnlock.restype = wintypes.BOOL
    _KERNEL32.GlobalFree.argtypes = [wintypes.HGLOBAL]
    _KERNEL32.GlobalFree.restype = wintypes.HGLOBAL
    _SHELL32.ShellExecuteW.argtypes = [wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
    _SHELL32.ShellExecuteW.restype = wintypes.HINSTANCE


def _send_inputs(items: list[Any]) -> int:
    if not items:
        return 0
    arr = (_INPUT * len(items))(*items)
    return int(_USER32.SendInput(len(items), arr, ctypes.sizeof(_INPUT)))


def _make_mouse_input(dx: int = 0, dy: int = 0, flags: int = 0, data: int = 0) -> Any:
    inp = _INPUT()
    inp.type = _INPUT_MOUSE
    inp.u.mi = _MOUSEINPUT(dx=dx, dy=dy, mouseData=data & 0xFFFFFFFF, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _make_key_input(vk: int = 0, scan: int = 0, flags: int = 0) -> Any:
    inp = _INPUT()
    inp.type = _INPUT_KEYBOARD
    inp.u.ki = _KEYBDINPUT(wVk=vk, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _virtual_bounds() -> tuple[int, int, int, int]:
    mcp_capture_win.ensure_dpi_aware()
    vx = int(_USER32.GetSystemMetrics(76))
    vy = int(_USER32.GetSystemMetrics(77))
    vw = int(_USER32.GetSystemMetrics(78)) or int(_USER32.GetSystemMetrics(0))
    vh = int(_USER32.GetSystemMetrics(79)) or int(_USER32.GetSystemMetrics(1))
    return vx, vy, vw, vh


def _resolve_target_hwnd(args: dict[str, Any]) -> int:
    hwnd = int(args.get("hwnd") or 0)
    if hwnd > 0:
        return hwnd
    title = str(args.get("windowTitle") or "").strip().lower()
    if not title:
        return 0
    wins = mcp_capture_win.list_windows_win32(filter_text=title, limit=10)
    if wins:
        return int(wins[0]["hwnd"])
    return 0


def _focus_hwnd(hwnd: int) -> bool:
    if hwnd <= 0:
        return False
    if _USER32.IsIconic(hwnd):
        _USER32.ShowWindow(hwnd, 9)  # SW_RESTORE
    fg = _USER32.GetForegroundWindow()
    cur_tid = _KERNEL32.GetCurrentThreadId()
    fg_tid = _USER32.GetWindowThreadProcessId(fg, None) if fg else 0
    tgt_tid = _USER32.GetWindowThreadProcessId(hwnd, None)
    att_fg = bool(fg_tid and fg_tid != cur_tid and _USER32.AttachThreadInput(cur_tid, fg_tid, True))
    att_tgt = bool(tgt_tid and tgt_tid != cur_tid and _USER32.AttachThreadInput(cur_tid, tgt_tid, True))
    ok = bool(_USER32.SetForegroundWindow(hwnd))
    if att_fg:
        _USER32.AttachThreadInput(cur_tid, fg_tid, False)
    if att_tgt:
        _USER32.AttachThreadInput(cur_tid, tgt_tid, False)
    return ok


def _get_clipboard_text() -> tuple[bool, str]:
    if sys.platform != "win32":
        return False, ""
    if not _USER32.OpenClipboard(None):
        return False, ""
    try:
        h = _USER32.GetClipboardData(13)  # CF_UNICODETEXT
        if not h:
            return True, ""
        ptr = _KERNEL32.GlobalLock(h)
        if not ptr:
            return True, ""
        try:
            return True, ctypes.wstring_at(ptr)
        finally:
            _KERNEL32.GlobalUnlock(h)
    finally:
        _USER32.CloseClipboard()


def _set_clipboard_text(text: str) -> bool:
    if sys.platform != "win32":
        return False
    data = (text + "\x00").encode("utf-16-le")
    hmem = _KERNEL32.GlobalAlloc(0x0042, len(data))  # GMEM_MOVEABLE | GMEM_ZEROINIT
    if not hmem:
        return False
    owned = True
    try:
        ptr = _KERNEL32.GlobalLock(hmem)
        if not ptr:
            return False
        try:
            ctypes.memmove(ptr, data, len(data))
        finally:
            _KERNEL32.GlobalUnlock(hmem)
        for _ in range(5):
            if _USER32.OpenClipboard(None):
                try:
                    _USER32.EmptyClipboard()
                    if _USER32.SetClipboardData(13, hmem):
                        owned = False  # System now owns hmem
                        return True
                    return False
                finally:
                    _USER32.CloseClipboard()
            time.sleep(0.03)
        return False
    finally:
        if owned:
            _KERNEL32.GlobalFree(hmem)


def _after_capture_if_requested(args: dict[str, Any], ctx: Any) -> dict[str, Any] | None:
    if not mcp_host_auth.parse_bool(args.get("afterCapture"), False):
        return None
    delay_ms = max(50, min(int(args.get("afterDelayMs") or 220), 3000))
    time.sleep(delay_ms / 1000.0)
    cap_args: dict[str, Any] = {"mode": "desktop", "preset": "agent", "format": "auto"}
    if args.get("hwnd"):
        cap_args = {"mode": "window", "hwnd": int(args["hwnd"]), "preset": "agent", "format": "auto"}
    elif args.get("windowTitle"):
        cap_args = {"mode": "window", "windowTitle": str(args["windowTitle"]), "preset": "agent", "format": "auto"}
    return mcp_screen.exec_screen_capture(cap_args, ctx)


def exec_host_mouse(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Perform native Win32 mouse move, click, drag, scroll, or read cursor position."""
    action = str(args.get("action") or "position").strip().lower()
    err = mcp_host_auth.check_host_control(ctx, tool="host_mouse", action=action)
    if err:
        return {"ok": False, "error": err}
    if sys.platform != "win32":
        return {"ok": False, "error": "host_mouse 目前仅支持 Windows"}

    def _do() -> dict[str, Any]:
        if action == "position":
            pt = _POINT()
            _USER32.GetCursorPos(ctypes.byref(pt))
            return {"ok": True, "x": pt.x, "y": pt.y}

        hwnd = _resolve_target_hwnd(args)
        vx, vy, vw, vh = _virtual_bounds()

        def _abs_from_xy(rx: int, ry: int) -> tuple[int, int, int, int]:
            sx, sy = int(rx), int(ry)
            if hwnd > 0:
                pt0 = _POINT(0, 0)
                if _USER32.ClientToScreen(hwnd, ctypes.byref(pt0)):
                    sx += pt0.x
                    sy += pt0.y
                else:
                    rc = _RECT()
                    if _USER32.GetWindowRect(hwnd, ctypes.byref(rc)):
                        sx += rc.left
                        sy += rc.top
            nx, ny = _norm_abs_coord(sx, sy, vx, vy, vw, vh)
            return sx, sy, nx, ny

        if action == "scroll":
            delta = int(args.get("delta") or 0) * 120
            horiz = mcp_host_auth.parse_bool(args.get("horizontal"), False)
            if args.get("x") is not None and args.get("y") is not None:
                _, _, nx, ny = _abs_from_xy(int(args["x"]), int(args["y"]))
                _send_inputs([_make_mouse_input(nx, ny, _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK)])
            flag = _MOUSEEVENTF_HWHEEL if horiz else _MOUSEEVENTF_WHEEL
            _send_inputs([_make_mouse_input(0, 0, flag, delta)])
            return {"ok": True, "action": "scroll", "delta": delta}

        if action == "drag":
            if None in (args.get("fromX"), args.get("fromY"), args.get("toX"), args.get("toY")):
                return {"ok": False, "error": "drag 需要 fromX, fromY, toX, toY"}
            _, _, nx1, ny1 = _abs_from_xy(int(args["fromX"]), int(args["fromY"]))
            _, _, nx2, ny2 = _abs_from_xy(int(args["toX"]), int(args["toY"]))
            btn = str(args.get("button") or "left").lower()
            df = _MOUSEEVENTF_RIGHTDOWN if btn == "right" else _MOUSEEVENTF_LEFTDOWN
            uf = _MOUSEEVENTF_RIGHTUP if btn == "right" else _MOUSEEVENTF_LEFTUP
            _send_inputs([_make_mouse_input(nx1, ny1, _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK), _make_mouse_input(0, 0, df)])
            steps = max(4, min(int(args.get("durationMs") or 180) // 20, 30))
            for i in range(1, steps + 1):
                ix = nx1 + ((nx2 - nx1) * i) // steps
                iy = ny1 + ((ny2 - ny1) * i) // steps
                _send_inputs([_make_mouse_input(ix, iy, _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK)])
                time.sleep(0.015)
            _send_inputs([_make_mouse_input(0, 0, uf)])
            return {"ok": True, "action": "drag"}

        if args.get("x") is None or args.get("y") is None:
            return {"ok": False, "error": f"{action} 需要 x 与 y 坐标"}
        sx, sy, nx, ny = _abs_from_xy(int(args["x"]), int(args["y"]))
        move_inp = _make_mouse_input(nx, ny, _MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK)
        if action == "move":
            _send_inputs([move_inp])
        elif action in ("click", "double_click", "right_click", "middle_click", "down", "up"):
            btn = "right" if action == "right_click" else ("middle" if action == "middle_click" else str(args.get("button") or "left").lower())
            df = _MOUSEEVENTF_RIGHTDOWN if btn == "right" else (_MOUSEEVENTF_MIDDLEDOWN if btn == "middle" else _MOUSEEVENTF_LEFTDOWN)
            uf = _MOUSEEVENTF_RIGHTUP if btn == "right" else (_MOUSEEVENTF_MIDDLEUP if btn == "middle" else _MOUSEEVENTF_LEFTUP)
            if action == "down":
                _send_inputs([move_inp, _make_mouse_input(0, 0, df)])
            elif action == "up":
                _send_inputs([move_inp, _make_mouse_input(0, 0, uf)])
            elif action == "double_click":
                _send_inputs([move_inp, _make_mouse_input(0, 0, df), _make_mouse_input(0, 0, uf), _make_mouse_input(0, 0, df), _make_mouse_input(0, 0, uf)])
            else:
                _send_inputs([move_inp, _make_mouse_input(0, 0, df), _make_mouse_input(0, 0, uf)])
        else:
            return {"ok": False, "error": f"未知 mouse action: {action}"}
        return {"ok": True, "action": action, "x": sx, "y": sy}

    res = mcp_capture_win.run_on_default_desktop(_do)
    if res.get("ok"):
        cap = _after_capture_if_requested(args, ctx)
        if cap:
            res["capture"] = cap
    mcp_host_auth.record_host_audit(ctx, "host_mouse", action, f"{args.get('x')},{args.get('y')}", bool(res.get("ok")), str(res.get("error") or "ok"))
    return res


def exec_host_keyboard(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Perform IME-independent Unicode typing, clipboard paste-typing, key press, or hotkeys."""
    action = str(args.get("action") or "type").strip().lower()
    err = mcp_host_auth.check_host_control(ctx, tool="host_keyboard", action=action)
    if err:
        return {"ok": False, "error": err}
    if sys.platform != "win32":
        return {"ok": False, "error": "host_keyboard 目前仅支持 Windows"}

    def _do() -> dict[str, Any]:
        hwnd = _resolve_target_hwnd(args)
        if hwnd > 0:
            _focus_hwnd(hwnd)
            time.sleep(0.06)

        if action == "type":
            text = str(args.get("text") or "")
            if not text:
                return {"ok": False, "error": "type 需要非空 text"}
            inputs = []
            for ch in text:
                for u16_pair in ch.encode("utf-16-le"):
                    pass
                # Encode each char to UTF-16 code units (handles BMP + surrogate pairs)
                b16 = ch.encode("utf-16-le")
                for i in range(0, len(b16), 2):
                    code = int.from_bytes(b16[i : i + 2], "little")
                    inputs.append(_make_key_input(0, code, _KEYEVENTF_UNICODE))
                    inputs.append(_make_key_input(0, code, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP))
            # Send in chunks of 200 events to avoid SendInput buffer limits
            for i in range(0, len(inputs), 200):
                _send_inputs(inputs[i : i + 200])
            return {"ok": True, "action": "type", "chars": len(text)}

        if action == "paste_type":
            text = str(args.get("text") or "")
            clip_ok, old_clip = _get_clipboard_text()
            if not _set_clipboard_text(text):
                return {"ok": False, "error": "写入剪贴板失败"}
            time.sleep(0.03)
            _send_inputs([
                _make_key_input(0x11, 0, 0),
                _make_key_input(ord("V"), 0, 0),
                _make_key_input(ord("V"), 0, _KEYEVENTF_KEYUP),
                _make_key_input(0x11, 0, _KEYEVENTF_KEYUP),
            ])
            time.sleep(0.08)
            if clip_ok:
                _set_clipboard_text(old_clip)
            return {"ok": True, "action": "paste_type", "chars": len(text)}

        if action in ("press", "hotkey", "down", "up"):
            combo = args.get("keys") or args.get("key") or ""
            vks = _parse_hotkey(combo)
            if not vks:
                return {"ok": False, "error": "缺少 keys/key 参数"}
            evts = []
            if action in ("press", "hotkey", "down"):
                for vk in vks:
                    fl = _KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0
                    evts.append(_make_key_input(vk, 0, fl))
            if action in ("press", "hotkey", "up"):
                for vk in reversed(vks):
                    fl = _KEYEVENTF_KEYUP | (_KEYEVENTF_EXTENDEDKEY if vk in _EXTENDED_VKS else 0)
                    evts.append(_make_key_input(vk, 0, fl))
            _send_inputs(evts)
            return {"ok": True, "action": action, "vks": vks}

        return {"ok": False, "error": f"未知 keyboard action: {action}"}

    res = mcp_capture_win.run_on_default_desktop(_do)
    if res.get("ok"):
        cap = _after_capture_if_requested(args, ctx)
        if cap:
            res["capture"] = cap
    mcp_host_auth.record_host_audit(ctx, "host_keyboard", action, str(args.get("keys") or args.get("key") or "text")[:60], bool(res.get("ok")), str(res.get("error") or "ok"))
    return res


def exec_host_window(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """List, inspect, focus, resize, minimize/maximize/close, or launch GUI applications."""
    action = str(args.get("action") or "list").strip().lower()
    err = mcp_host_auth.check_host_control(ctx, tool="host_window", action=action)
    if err:
        return {"ok": False, "error": err}
    if sys.platform != "win32":
        return {"ok": False, "error": "host_window 目前仅支持 Windows"}

    if action == "list":
        wins = mcp_capture_win.list_windows_win32(
            filter_text=str(args.get("filter") or ""),
            limit=max(1, min(int(args.get("limit") or 50), 150)),
        )
        return {"ok": True, "count": len(wins), "windows": wins}

    if action == "active":
        fg = int(_USER32.GetForegroundWindow() or 0)
        wins = [w for w in mcp_capture_win.list_windows_win32(limit=100) if int(w.get("hwnd") or 0) == fg]
        return {"ok": True, "hwnd": fg, "window": wins[0] if wins else None}

    if action == "launch":
        target = str(args.get("target") or "").strip()
        if not target:
            return {"ok": False, "error": "launch 需要 target（程序路径/命令/URL）"}
        run_as = mcp_host_auth.parse_bool(args.get("runAs"), False)
        param = str(args.get("args") or "")
        cat_reason = mcp_host_auth.is_catastrophic_shell(f"{target} {param}")
        if (run_as or cat_reason) and not mcp_host_auth.parse_bool(args.get("confirm"), False):
            return {"ok": False, "error": f"高危操作拦截：{cat_reason or '提权启动 (runAs=true)'}，请显式传入 confirm=true"}
        verb = "runas" if run_as else "open"
        cwd = str(args.get("cwd") or "") or None
        rc = int(_SHELL32.ShellExecuteW(None, verb, target, param or None, cwd, 1))
        ok = rc > 32
        mcp_host_auth.record_host_audit(ctx, "host_window", "launch", target, ok, f"rc={rc} runAs={run_as}")
        return {"ok": ok, "target": target, "shellExecuteRc": rc} if ok else {"ok": False, "error": f"ShellExecuteW 失败 (rc={rc})"}

    hwnd = _resolve_target_hwnd(args)
    if hwnd <= 0:
        return {"ok": False, "error": "未找到目标窗口（请提供有效 hwnd 或 windowTitle）"}

    if action == "focus":
        ok = _focus_hwnd(hwnd)
        mcp_host_auth.record_host_audit(ctx, "host_window", "focus", str(hwnd), ok, "ok")
        return {"ok": ok, "hwnd": hwnd}
    if action == "minimize":
        ok = bool(_USER32.ShowWindow(hwnd, 6))
        mcp_host_auth.record_host_audit(ctx, "host_window", "minimize", str(hwnd), ok, "ok")
        return {"ok": ok, "hwnd": hwnd}
    if action == "maximize":
        ok = bool(_USER32.ShowWindow(hwnd, 3))
        mcp_host_auth.record_host_audit(ctx, "host_window", "maximize", str(hwnd), ok, "ok")
        return {"ok": ok, "hwnd": hwnd}
    if action == "restore":
        ok = bool(_USER32.ShowWindow(hwnd, 9))
        mcp_host_auth.record_host_audit(ctx, "host_window", "restore", str(hwnd), ok, "ok")
        return {"ok": ok, "hwnd": hwnd}
    if action == "close":
        ok = bool(_USER32.PostMessageW(hwnd, 0x0010, 0, 0))
        mcp_host_auth.record_host_audit(ctx, "host_window", "close", str(hwnd), ok, "ok")
        return {"ok": ok, "hwnd": hwnd}
    if action == "topmost":
        on = mcp_host_auth.parse_bool(args.get("topmost"), True)
        insert_after = -1 if on else -2
        ok = bool(_USER32.SetWindowPos(hwnd, insert_after, 0, 0, 0, 0, 0x0001 | 0x0002))
        return {"ok": ok, "hwnd": hwnd, "topmost": on}
    if action == "move_resize":
        x = int(args.get("x") or 0)
        y = int(args.get("y") or 0)
        w = max(80, int(args.get("width") or 800))
        h = max(60, int(args.get("height") or 600))
        ok = bool(_USER32.MoveWindow(hwnd, x, y, w, h, True))
        return {"ok": ok, "hwnd": hwnd, "rect": {"x": x, "y": y, "width": w, "height": h}}

    return {"ok": False, "error": f"未知 window action: {action}"}


def exec_host_uia(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Inspect or interact with Windows native UIAutomation controls (zero external pip deps)."""
    action = str(args.get("action") or "tree").strip().lower()
    err = mcp_host_auth.check_host_control(ctx, tool="host_uia", action=action)
    if err:
        return {"ok": False, "error": err}
    if sys.platform != "win32":
        return {"ok": False, "error": "host_uia 目前仅支持 Windows"}

    hwnd = _resolve_target_hwnd(args)
    if hwnd <= 0:
        hwnd = int(_USER32.GetForegroundWindow() or 0)
    if hwnd <= 0:
        return {"ok": False, "error": "未找到目标窗口"}

    ps_exe = shutil.which("powershell") or shutil.which("pwsh") or "powershell"
    max_items = max(10, min(int(args.get("maxElements") or 80), 250))
    name_filter = str(args.get("name") or "").replace("'", "''")
    ctrl_filter = str(args.get("controlType") or "").replace("'", "''")
    val_text = str(args.get("value") or "").replace("'", "''")

    ps_script = f"""
[Console]::OutputEncoding=[System.Text.Encoding]::UTF8
Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes
$root = [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]{hwnd})
if (-not $root) {{ '{{"ok":false,"error":"FromHandle failed"}}'; exit 0 }}
$all = $root.FindAll([System.Windows.Automation.TreeScope]::Descendants, [System.Windows.Automation.Condition]::TrueCondition)
$nf = '{name_filter}'.ToLower()
$cf = '{ctrl_filter}'.ToLower()
$act = '{action}'
if ($act -eq 'tree') {{
  $list = New-Object System.Collections.ArrayList
  foreach ($el in $all) {{
    $n = [string]$el.Current.Name
    $ct = [string]$el.Current.ControlType.ProgrammaticName
    $aid = [string]$el.Current.AutomationId
    if ($nf -and -not $n.ToLower().Contains($nf)) {{ continue }}
    if ($cf -and -not $ct.ToLower().Contains($cf)) {{ continue }}
    $r = $el.Current.BoundingRectangle
    if ([double]::IsInfinity($r.Width) -or $r.Width -le 0 -or $r.Height -le 0) {{ continue }}
    $null = $list.Add(@{{
      name=$n; automationId=$aid; controlType=($ct -replace '^ControlType\\.','');
      x=[int]$r.X; y=[int]$r.Y; w=[int]$r.Width; h=[int]$r.Height;
      cx=[int]($r.X + $r.Width/2); cy=[int]($r.Y + $r.Height/2)
    }})
    if ($list.Count -ge {max_items}) {{ break }}
  }}
  @{{ok=$true; hwnd={hwnd}; count=$list.Count; elements=$list}} | ConvertTo-Json -Depth 4 -Compress
}} else {{
  $hit = $null
  foreach ($el in $all) {{
    $n = [string]$el.Current.Name
    $aid = [string]$el.Current.AutomationId
    $ct = [string]$el.Current.ControlType.ProgrammaticName
    if ($nf -and -not ($n.ToLower().Contains($nf) -or $aid.ToLower().Contains($nf))) {{ continue }}
    if ($cf -and -not $ct.ToLower().Contains($cf)) {{ continue }}
    $hit = $el; break
  }}
  if (-not $hit) {{ '{{"ok":false,"error":"Element not found"}}'; exit 0 }}
  $r = $hit.Current.BoundingRectangle
  if ($act -eq 'click_element') {{
    $p = $null
    if ($hit.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern, [ref]$p)) {{
      $p.Invoke()
      @{{ok=$true; invoked=$true; name=$hit.Current.Name}} | ConvertTo-Json -Compress
    }} else {{
      @{{ok=$true; invoked=$false; cx=[int]($r.X + $r.Width/2); cy=[int]($r.Y + $r.Height/2); name=$hit.Current.Name}} | ConvertTo-Json -Compress
    }}
  }} elseif ($act -eq 'set_value') {{
    $p = $null
    if ($hit.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern, [ref]$p)) {{
      $p.SetValue('{val_text}')
      @{{ok=$true; set=$true; name=$hit.Current.Name}} | ConvertTo-Json -Compress
    }} else {{
      @{{ok=$false; error='Element does not support ValuePattern'}} | ConvertTo-Json -Compress
    }}
  }}
}}
"""
    cp = subprocess.run(
        [ps_exe, "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=15, creationflags=_CREATE_NO_WINDOW,
    )
    out = (cp.stdout or "").strip()
    try:
        res = json.loads(out) if out else {"ok": False, "error": (cp.stderr or "UIA 无输出").strip()}
    except Exception:
        return {"ok": False, "error": f"UIA 解析失败: {out[:200]} {(cp.stderr or '')[:200]}"}

    # Fallback click center if element had no InvokePattern
    if res.get("ok") and action == "click_element" and not res.get("invoked") and "cx" in res:
        exec_host_mouse({"action": "click", "x": res["cx"], "y": res["cy"]}, ctx)
        res["clickedFallback"] = True
    if action in ("click_element", "set_value"):
        mcp_host_auth.record_host_audit(ctx, "host_uia", action, str(args.get("name") or hwnd), bool(res.get("ok")), str(res.get("error") or "ok"))
    return res


def exec_host_clipboard(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Read/write host clipboard text or image (with smart compression on get_image)."""
    action = str(args.get("action") or "get_text").strip().lower()
    err = mcp_host_auth.check_host_control(ctx, tool="host_clipboard", action=action)
    if err:
        return {"ok": False, "error": err}
    if sys.platform != "win32":
        return {"ok": False, "error": "host_clipboard 目前仅支持 Windows"}

    if action == "get_text":
        clip_ok, txt = _get_clipboard_text()
        if not clip_ok:
            return {"ok": False, "error": "剪贴板被其他程序占用，读取失败"}
        return {"ok": True, "text": txt, "chars": len(txt)}
    if action == "set_text":
        txt = str(args.get("text") or "")
        ok = _set_clipboard_text(txt)
        mcp_host_auth.record_host_audit(ctx, "host_clipboard", "set_text", f"chars={len(txt)}", ok, "ok" if ok else "failed")
        return {"ok": ok, "chars": len(txt)} if ok else {"ok": False, "error": "设置剪贴板文本失败"}
    if action == "clear":
        if _USER32.OpenClipboard(None):
            try:
                _USER32.EmptyClipboard()
                mcp_host_auth.record_host_audit(ctx, "host_clipboard", "clear", "clipboard", True, "cleared")
                return {"ok": True}
            finally:
                _USER32.CloseClipboard()
        return {"ok": False, "error": "清空剪贴板失败"}
    if action == "get_image":
        if ImageGrab is None or Image is None:
            return {"ok": False, "error": "缺少 Pillow ImageGrab"}
        grabbed = ImageGrab.grabclipboard()
        if not isinstance(grabbed, Image.Image):
            return {"ok": False, "error": "剪贴板当前没有图像"}
        buf = io.BytesIO()
        grabbed.save(buf, format="PNG")
        comp_b, mime, meta = mcp_media.smart_compress_image(buf.getvalue(), "image/png", preset="agent", fmt="auto", prefer_webp=True)
        return {
            "ok": True,
            "mimeType": mime,
            "bytes": len(comp_b),
            "width": meta.get("width"),
            "height": meta.get("height"),
            "base64": base64.b64encode(comp_b).decode("ascii"),
        }
    return {"ok": False, "error": f"未知 clipboard action: {action}"}
