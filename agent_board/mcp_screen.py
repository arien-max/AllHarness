"""Host screen, monitor, and application window capture for AllHarness Gateway MCP."""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import io
import os
from pathlib import Path
import sys
import time
from typing import Any

from . import mcp_fs, mcp_media

_DPI_INITIALIZED = False
_CAPTURE_BACKEND: Any = None  # Optional test hook overriding monitor/window/region capture

_PRIVACY_CLASS_TOKENS = (
    "orayprivacywnd",
    "todeskprivacy",
    "todesk_privacy",
    "privacycurtain",
    "privacymask",
    "privacyscreen",
    "sunloginprivacy",
    "awesunprivacy",
    "tv_blackscreen",
    "anydeskprivacy",
)
_PRIVACY_TITLE_TOKENS = (
    "orayprivacywnd",
    "隐私屏",
    "向日葵隐私",
    "privacy screen",
    "privacy curtain",
    "sunlogin privacy",
)
_REMOTE_CTRL_PROCS = (
    "sunloginclient.exe",
    "awesun.exe",
    "todesk.exe",
    "todesk_service.exe",
    "teamviewer.exe",
    "anydesk.exe",
    "rustdesk.exe",
)


def _is_privacy_overlay_window(title: str, class_name: str = "", process: str = "") -> tuple[bool, str]:
    t_low = str(title or "").strip().lower()
    c_low = str(class_name or "").strip().lower()
    p_low = str(process or "").strip().lower()
    is_rc_proc = p_low in _REMOTE_CTRL_PROCS
    matched = any(tok in c_low for tok in _PRIVACY_CLASS_TOKENS) or ("orayprivacywnd" in t_low)
    if not matched and is_rc_proc:
        matched = any(tok in t_low for tok in _PRIVACY_TITLE_TOKENS) or (
            "privacy" in c_low or "curtain" in c_low or "black" in c_low
        )
    if not matched:
        return False, ""
    if "oray" in c_low or "oray" in t_low or "sunlogin" in c_low or "sunlogin" in p_low or "awesun" in p_low or "向日葵" in t_low:
        return True, "Sunlogin/向日葵"
    if "todesk" in c_low or "todesk" in p_low or "todesk" in t_low:
        return True, "ToDesk"
    if "teamviewer" in p_low or "tv_" in c_low:
        return True, "TeamViewer"
    if "anydesk" in p_low or "anydesk" in c_low:
        return True, "AnyDesk"
    return True, "RemotePrivacyScreen"


def _win32_proc_name(kernel32: Any, pid: int) -> str:
    if pid <= 0:
        return ""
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


def _win32_window_class(user32: Any, hwnd: int) -> str:
    try:
        cbuf = ctypes.create_unicode_buffer(256)
        if user32.GetClassNameW(hwnd, cbuf, 256):
            return cbuf.value.strip()
    except Exception:
        pass
    return ""


def _is_blank_pil_image(img: Any) -> bool:
    try:
        extrema = img.getextrema()
        if not extrema:
            return False
        if isinstance(extrema[0], (int, float)):
            if (extrema[1] - extrema[0]) <= 4:
                return True
        elif max(hi - lo for lo, hi in extrema) <= 4:
            return True
        from PIL import Image
        gray = img.convert("L").resize((96, 96), Image.NEAREST)
        hist = gray.histogram()
        total = sum(hist)
        if total <= 0:
            return False
        win_sum = sum(hist[:9])
        max_win = win_sum
        for idx in range(9, len(hist)):
            win_sum += hist[idx] - hist[idx - 9]
            if win_sum > max_win:
                max_win = win_sum
        return (max_win / total) >= 0.985
    except Exception:
        return False


def _ensure_dpi_aware() -> None:
    global _DPI_INITIALIZED
    if _DPI_INITIALIZED or sys.platform != "win32":
        return
    _DPI_INITIALIZED = True
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        return
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def list_monitors() -> list[dict[str, Any]]:
    """Enumerate physical/virtual monitors using mss."""
    if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "list_monitors"):
        return list(_CAPTURE_BACKEND.list_monitors())
    _ensure_dpi_aware()
    import mss

    out: list[dict[str, Any]] = []
    with mss.MSS() as sct:
        for idx, mon in enumerate(sct.monitors):
            if idx == 0:
                continue
            out.append({
                "index": idx,
                "left": int(mon.get("left", 0)),
                "top": int(mon.get("top", 0)),
                "width": int(mon.get("width", 0)),
                "height": int(mon.get("height", 0)),
                "isPrimary": bool(mon.get("is_primary", idx == 1)),
                "name": str(mon.get("name") or f"Monitor {idx}"),
            })
    return out


def list_windows(*, filter_text: str = "", limit: int = 40) -> list[dict[str, Any]]:
    """Enumerate visible top-level application windows (Windows Win32)."""
    if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "list_windows"):
        rows = list(_CAPTURE_BACKEND.list_windows(filter_text=filter_text, limit=limit))
        return rows[: max(1, min(100, int(limit or 40)))]
    if sys.platform != "win32":
        return []
    _ensure_dpi_aware()
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    try:
        dwmapi = ctypes.windll.dwmapi
    except Exception:
        dwmapi = None

    fg_hwnd = int(user32.GetForegroundWindow() or 0)
    filt = str(filter_text or "").strip().lower()
    lim = max(1, min(100, int(limit or 40)))
    windows: list[dict[str, Any]] = []

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title:
            return True

        rect = RECT()
        got_rect = False
        if dwmapi is not None:
            try:
                res = dwmapi.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect))
                if res == 0:
                    got_rect = True
            except Exception:
                pass
        if not got_rect:
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w < 40 or h < 40:
            return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pname = _win32_proc_name(kernel32, int(pid.value))
        cname = _win32_window_class(user32, hwnd)
        is_priv, _ = _is_privacy_overlay_window(title, cname, pname)
        if filt and filt not in title.lower() and filt not in pname.lower() and filt not in cname.lower():
            return True

        windows.append({
            "hwnd": int(hwnd),
            "title": title[:160],
            "className": cname[:120],
            "process": pname,
            "pid": int(pid.value),
            "isForeground": int(hwnd) == fg_hwnd,
            "minimized": bool(user32.IsIconic(hwnd)),
            "isPrivacyOverlay": is_priv,
            "rect": {"left": int(rect.left), "top": int(rect.top), "width": w, "height": h},
        })
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    windows.sort(key=lambda x: (not x["isForeground"], x["minimized"], -(x["rect"]["width"] * x["rect"]["height"])))
    return windows[:lim]


def detect_privacy_overlays() -> list[dict[str, Any]]:
    """Detect active remote-control privacy screen overlay windows (e.g. Sunlogin OrayPrivacyWnd, ToDesk)."""
    if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "detect_privacy_overlays"):
        return list(_CAPTURE_BACKEND.detect_privacy_overlays())
    if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "list_windows"):
        found: list[dict[str, Any]] = []
        for w in _CAPTURE_BACKEND.list_windows(filter_text="", limit=100):
            if w.get("minimized"):
                continue
            rect_w = w.get("rect")
            if isinstance(rect_w, dict) and ("width" in rect_w or "height" in rect_w):
                if int(rect_w.get("width") or 0) < 120 or int(rect_w.get("height") or 0) < 120:
                    continue
            matched, vendor = _is_privacy_overlay_window(
                str(w.get("title") or ""), str(w.get("className") or ""), str(w.get("process") or "")
            )
            if matched or w.get("isPrivacyOverlay"):
                found.append({
                    "hwnd": int(w.get("hwnd") or 0),
                    "className": str(w.get("className") or ""),
                    "title": str(w.get("title") or ""),
                    "process": str(w.get("process") or ""),
                    "vendor": vendor or "RemotePrivacyScreen",
                    "rect": rect_w or {},
                })
        return found
    if sys.platform != "win32":
        return []
    _ensure_dpi_aware()
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    class RECT(ctypes.Structure):
        _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

    overlays: list[dict[str, Any]] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd: int, _lparam: int) -> bool:
        if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
            return True
        rect = RECT()
        user32.GetWindowRect(hwnd, ctypes.byref(rect))
        rw = int(rect.right - rect.left)
        rh = int(rect.bottom - rect.top)
        if rw < 120 or rh < 120:
            return True
        cname = _win32_window_class(user32, hwnd)
        length = user32.GetWindowTextLengthW(hwnd)
        title = ""
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pname = _win32_proc_name(kernel32, int(pid.value))
        matched, vendor = _is_privacy_overlay_window(title, cname, pname)
        if not matched:
            return True
        overlays.append({
            "hwnd": int(hwnd),
            "className": cname[:120],
            "title": title[:160],
            "process": pname,
            "vendor": vendor,
            "rect": {
                "left": int(rect.left),
                "top": int(rect.top),
                "width": rw,
                "height": rh,
            },
        })
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return overlays


def _capture_region_mss(rect: dict[str, int]):
    from PIL import Image
    import mss

    _ensure_dpi_aware()
    with mss.MSS() as sct:
        virt = sct.monitors[0]
        vx0, vy0 = int(virt["left"]), int(virt["top"])
        vw, vh = int(virt["width"]), int(virt["height"])
        x0 = max(vx0, int(rect["left"]))
        y0 = max(vy0, int(rect["top"]))
        x1 = min(vx0 + vw, int(rect["left"]) + int(rect["width"]))
        y1 = min(vy0 + vh, int(rect["top"]) + int(rect["height"]))
        w = max(1, x1 - x0)
        h = max(1, y1 - y0)
        shot = sct.grab({"left": x0, "top": y0, "width": w, "height": h})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX")


def _capture_window_printwindow(hwnd: int, rect: dict[str, int]):
    if sys.platform != "win32":
        return None
    from PIL import Image

    _ensure_dpi_aware()
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    w = max(1, int(rect["width"]))
    h = max(1, int(rect["height"]))

    class BITMAPINFOHEADER(ctypes.Structure):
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
        ok = user32.PrintWindow(hwnd, mem_dc, 2)  # PW_RENDERFULLCONTENT
        if not ok:
            ok = user32.PrintWindow(hwnd, mem_dc, 0)
        if not ok:
            return None

        bmi = BITMAPINFOHEADER()
        bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.biWidth = w
        bmi.biHeight = -h
        bmi.biPlanes = 1
        bmi.biBitCount = 32
        bmi.biCompression = 0  # BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        bits = gdi32.GetDIBits(mem_dc, bmp, 0, h, buf, ctypes.byref(bmi), 0)
        if not bits:
            return None
        img = Image.frombuffer("RGB", (w, h), buf.raw, "raw", "BGRX", 0, 1).copy()
        extrema = img.getextrema()
        if max(hi - lo for lo, hi in extrema) <= 4:
            return None
        return img
    except Exception:
        return None
    finally:
        if old_bmp and mem_dc:
            gdi32.SelectObject(mem_dc, old_bmp)
        if bmp:
            gdi32.DeleteObject(bmp)
        if mem_dc:
            gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, hwnd_dc)


def _capture_pil_image(args: dict[str, Any]) -> tuple[Any, dict[str, Any], str]:
    mode = str(args.get("mode") or "monitor").strip().lower()
    if mode not in ("monitor", "window", "region"):
        return None, {}, "mode 必须为 monitor、window 或 region"

    if mode == "monitor":
        mons = list_monitors()
        if not mons:
            return None, {}, "未检测到可用显示器"
        mon_idx = int(args.get("monitor") or 1)
        target = next((m for m in mons if int(m["index"]) == mon_idx), None)
        if target is None:
            return None, {}, f"未找到显示器 #{mon_idx}（可用: {[m['index'] for m in mons]}）"
        rect = {"left": target["left"], "top": target["top"], "width": target["width"], "height": target["height"]}
        if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "capture_monitor"):
            img = _CAPTURE_BACKEND.capture_monitor(mon_idx, rect)
        else:
            img = _capture_region_mss(rect)
        return img, {"mode": "monitor", "monitor": mon_idx, "rect": rect, "method": "mss"}, ""

    if mode == "region":
        reg = args.get("region")
        if not isinstance(reg, dict):
            return None, {}, "region 模式必须提供 region: {left, top, width, height}"
        try:
            rect = {
                "left": int(reg["left"]),
                "top": int(reg["top"]),
                "width": max(16, int(reg["width"])),
                "height": max(16, int(reg["height"])),
            }
        except Exception:
            return None, {}, "region 参数格式错误，需包含整数 left/top/width/height"
        if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "capture_region"):
            img = _CAPTURE_BACKEND.capture_region(rect)
        else:
            img = _capture_region_mss(rect)
        return img, {"mode": "region", "rect": rect, "method": "mss"}, ""

    # mode == "window"
    hwnd_arg = args.get("hwnd")
    title_q = str(args.get("windowTitle") or "").strip().lower()
    wins = list_windows(filter_text="", limit=100)
    win = None
    if hwnd_arg is not None:
        win = next((w for w in wins if int(w["hwnd"]) == int(hwnd_arg)), None)
    elif title_q:
        win = next((w for w in wins if title_q in w["title"].lower() or title_q in w.get("process", "").lower()), None)
    else:
        win = next((w for w in wins if w.get("isForeground")), None) or (wins[0] if wins else None)
    if win is None:
        return None, {}, "未找到匹配的可见窗口（可先调用 screen_windows_list 查看）"
    if win.get("minimized"):
        return None, {}, f"目标窗口当前处于最小化状态，无法截图: {win['title']}"

    rect = win["rect"]
    if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "capture_window"):
        img, method = _CAPTURE_BACKEND.capture_window(win)
    else:
        img = _capture_window_printwindow(int(win["hwnd"]), rect)
        method = "printwindow"
        if img is None:
            img = _capture_region_mss(rect)
            method = "mss_fallback"
    return img, {"mode": "window", "hwnd": win["hwnd"], "windowTitle": win["title"], "process": win.get("process", ""), "rect": rect, "method": method}, ""


def _require_operator(ctx: Any) -> str:
    role = str(getattr(ctx, "role", "viewer") or "viewer")
    readonly = bool(getattr(ctx, "readonly", False))
    if role != "operator" or readonly:
        return "屏幕/窗口截图仅限 operator 读写会话调用"
    return ""


def exec_screen_windows_list(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """List available monitors and visible application windows."""
    err = _require_operator(ctx)
    if err:
        return {"ok": False, "error": err}
    filt = str(args.get("filter") or "").strip()
    lim = int(args.get("limit") or 40)
    try:
        mons = list_monitors()
        wins = list_windows(filter_text=filt, limit=lim)
        overlays = detect_privacy_overlays()
    except Exception as exc:
        return {"ok": False, "error": f"枚举屏幕与窗口失败: {type(exc).__name__}: {exc}"}
    out: dict[str, Any] = {
        "ok": True,
        "monitors": mons,
        "windows": wins,
        "count": len(wins),
        "privacyScreenActive": bool(overlays),
        "privacyOverlays": overlays,
    }
    if overlays:
        vendors = ", ".join(dict.fromkeys(str(o.get("vendor") or o.get("className") or "PrivacyScreen") for o in overlays))
        out["warning"] = (
            f"检测到远控隐私屏遮罩 ({vendors})：mode='monitor' 整屏抓取将拍回黑屏遮罩，"
            "请改用 screen_capture(mode='window', hwnd=<目标窗口句柄>) 进行离屏窗口抓取。"
        )
    return out


def exec_screen_capture(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Capture host monitor, window, or region, compress sharply, and publish signed HTTPS URL."""
    err = _require_operator(ctx)
    if err:
        return {"ok": False, "error": err}

    t0 = time.perf_counter()
    mode = str(args.get("mode") or "monitor").strip().lower()
    privacy_overlays: list[dict[str, Any]] = []
    try:
        privacy_overlays = detect_privacy_overlays()
    except Exception:
        privacy_overlays = []
    try:
        img, cap_meta, cap_err = _capture_pil_image(args)
    except Exception as exc:
        return {"ok": False, "error": f"屏幕截图异常: {type(exc).__name__}: {exc}"}
    if cap_err or img is None:
        return {"ok": False, "error": cap_err or "截图失败"}

    blank_frame = _is_blank_pil_image(img)
    raw_buf = io.BytesIO()
    img.save(raw_buf, format="PNG")
    raw_png = raw_buf.getvalue()

    crop_info: dict[str, int] | None = None
    if isinstance(args.get("crop"), dict):
        try:
            raw_png, crop_info = mcp_media.crop_image_bytes(raw_png, args["crop"])
        except Exception as exc:
            return {"ok": False, "error": f"crop 裁剪失败: {exc}"}

    preset = str(args.get("preset") or "review").strip().lower()
    fmt = str(args.get("format") or "jpeg").strip().lower()
    max_w = int(args.get("maxWidth") or 0)
    quality = int(args["quality"]) if args.get("quality") is not None else None
    sharpen = bool(args.get("sharpen", True))

    comp_b, comp_mime, comp_meta = mcp_media.smart_compress_image(
        raw_png,
        "image/png",
        preset=preset,
        fmt=fmt,
        max_width=max_w,
        quality=quality,
        sharpen=sharpen,
    )
    if not comp_b:
        return {"ok": False, "error": comp_meta.get("error") or "截图压缩失败"}

    saved_path = ""
    save_spec = args.get("saveToProject")
    if isinstance(save_spec, dict) and save_spec.get("path"):
        proj, p_err = mcp_fs._resolve_project(
            ctx, str(save_spec.get("project") or ""), write=True, tool="screen_capture", rel_path=str(save_spec["path"])
        )
        if p_err or proj is None:
            return {"ok": False, "error": p_err}
        target, clean_rel, s_err = mcp_fs._resolve_safe_path(proj["root"], str(save_spec["path"]), allow_root=False)
        if s_err or target is None:
            return {"ok": False, "error": s_err}
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw_png if target.suffix.lower() == ".png" else comp_b)
        saved_path = f"{proj['key']}/{clean_rel}"

    title = str(args.get("title") or cap_meta.get("windowTitle") or f"Screen Capture ({cap_meta['mode']})").strip()
    caption = str(args.get("caption") or "").strip()
    media_info: dict[str, Any] | None = None
    board = getattr(ctx, "board", None)
    if bool(args.get("publish", True)) and board is not None and getattr(board, "dir", None):
        store = mcp_media.get_store(board)
        base_url = mcp_media.resolve_public_base_url(board, ctx)
        pub = store.publish_image(
            comp_b,
            comp_mime,
            hd_bytes=raw_png,
            hd_mime="image/png",
            title=title,
            caption=caption,
            source="screen_capture",
            project=str(getattr(ctx, "project", "") or ""),
            meta=comp_meta,
            ttl_sec=int(args.get("ttlSec") or 7200),
            actor=str(getattr(ctx, "agent", "") or ""),
            base_url=base_url,
        )
        gallery = store.create_gallery(
            [pub["mediaId"]],
            title=title,
            description=caption,
            project=str(getattr(ctx, "project", "") or ""),
            actor=str(getattr(ctx, "agent", "") or ""),
            ttl_sec=int(args.get("ttlSec") or 7200),
            base_url=base_url,
        )
        media_info = {
            **pub,
            "galleryId": gallery["galleryId"],
            "galleryUrl": gallery["galleryUrl"],
            "localGalleryUrl": gallery["localGalleryUrl"],
            "markdownBundle": f"{pub['markdown']}\n\n[打开交互式高清审阅画廊]({gallery['galleryUrl']})",
            "userDeliveryHint": "可直接将 markdown 或 galleryUrl 嵌入回复中发送给用户查看。",
        }

    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    if hasattr(ctx, "record_step"):
        ctx.record_step("screen_capture", "捕获主机屏幕截图", target=title, duration_ms=elapsed_ms, detail=f"bytes={len(comp_b)} method={cap_meta.get('method')}")
    mcp_fs._audit(ctx, "screen_capture", str(getattr(ctx, "project", "") or ""), title, "read", True)

    inline_img = mcp_media.should_inline_image(args, ctx, has_signed_media=media_info is not None)
    res: dict[str, Any] = {
        "ok": True,
        "capture": {**cap_meta, "elapsedMs": elapsed_ms, **({"cropRect": crop_info} if crop_info else {})},
        "compression": comp_meta,
        "media": media_info,
        "inlineImage": inline_img,
        "privacyScreenDetected": bool(privacy_overlays),
        "blankFrameDetected": blank_frame,
    }
    if privacy_overlays and (mode in ("monitor", "region") or cap_meta.get("method") == "mss_fallback"):
        overlay_names = ", ".join(
            dict.fromkeys(
                f"{o.get('vendor') or 'PrivacyScreen'}({o.get('className') or o.get('title') or 'mask'})"
                for o in privacy_overlays
            )
        )
        candidates: list[dict[str, Any]] = []
        try:
            for w in list_windows(filter_text="", limit=25):
                if w.get("minimized") or w.get("isPrivacyOverlay"):
                    continue
                if _is_privacy_overlay_window(str(w.get("title") or ""), str(w.get("className") or ""), str(w.get("process") or ""))[0]:
                    continue
                candidates.append({
                    "hwnd": w["hwnd"],
                    "title": w["title"],
                    "process": w.get("process", ""),
                    "isForeground": bool(w.get("isForeground")),
                })
                if len(candidates) >= 5:
                    break
        except Exception:
            candidates = []
        if cap_meta.get("method") == "mss_fallback":
            warn_msg = (
                f"检测到远控隐私屏遮罩 [{overlay_names}]，且当前窗口 PrintWindow 失败已回退到桌面区域抓图 (mss_fallback)，"
                "画面可能为黑屏遮罩；请改用应用内截图（如 Blender 内执行 bpy.ops.screen.screenshot）或先关闭隐私屏。"
            )
        else:
            warn_msg = (
                f"检测到远控隐私屏遮罩 [{overlay_names}]，mode='{mode}' 抓图将拍回黑屏遮罩；"
                "请改用 screen_capture(mode='window', hwnd=<目标窗口句柄>) 进行 Win32 PrintWindow 离屏抓取。"
            )
        res["privacyOverlays"] = privacy_overlays
        res["warning"] = warn_msg
        res["warnings"] = [warn_msg]
        if cap_meta.get("method") == "mss_fallback":
            failed_hwnd = cap_meta.get("hwnd")
            res["recommendedAction"] = {
                "tool": "media_publish",
                "note": "当前窗口 PrintWindow 离屏抓取失败并已回退 mss_fallback（可能拍到黑屏遮罩），请改用应用内截图（如 Blender 内执行 bpy.ops.screen.screenshot）后调用 media_publish 发布，或先关闭远控隐私屏。",
                "candidateWindows": [c for c in candidates if c.get("hwnd") != failed_hwnd],
            }
        elif candidates:
            res["recommendedAction"] = {
                "tool": "screen_capture",
                "arguments": {"mode": "window", "hwnd": candidates[0]["hwnd"], "includeImage": False},
                "candidateWindows": candidates,
            }
        else:
            res["recommendedAction"] = {
                "tool": "screen_windows_list",
                "arguments": {},
                "candidateWindows": [],
            }
    elif blank_frame and mode in ("monitor", "region"):
        warn_msg = "捕获图像近似纯色/黑屏，可能受远控隐私屏、锁屏或硬件加速遮挡影响；建议改用 mode='window' 指定 hwnd 抓取。"
        res["warning"] = warn_msg
        res["warnings"] = [warn_msg]
    if saved_path:
        res["savedPath"] = saved_path
    if inline_img:
        res["_image"] = base64.b64encode(comp_b).decode("ascii")
        res["_imageMime"] = comp_mime
    else:
        reason = mcp_media.inline_image_omitted_reason(args, ctx, has_signed_media=media_info is not None)
        if reason:
            res["inlineImageOmittedReason"] = reason
    return res
