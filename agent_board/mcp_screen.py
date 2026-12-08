"""Host screen, monitor, desktop, browser, and application window capture for AllHarness Gateway MCP."""
from __future__ import annotations

import base64
import io
import json
import sys
import threading
import time
from typing import Any
from urllib.parse import urlsplit
import urllib.request

from . import mcp_browser_pool, mcp_capture_win, mcp_dev, mcp_fs, mcp_media, mcp_observe, mcp_settings

_CAPTURE_BACKEND: Any = None  # Optional test hook overriding monitor/window/region capture
_PRIVACY_CACHE_LOCK = threading.Lock()
_PRIVACY_CACHE: dict[str, Any] = {"ts": 0.0, "overlays": []}
_PRIVACY_TTL_SEC = 0.30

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
_BROWSER_PROCS = ("chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "chromium.exe")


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


def _is_blank_pil_image(img: Any) -> bool:
    return bool(mcp_capture_win.analyze_blank_frame(img).get("isBlank"))


def _ensure_dpi_aware() -> None:
    mcp_capture_win.ensure_dpi_aware()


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


def list_windows(*, filter_text: str = "", limit: int = 40, z_order: bool = False) -> list[dict[str, Any]]:
    """Enumerate visible top-level application windows (Windows Win32)."""
    if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "list_windows"):
        rows = list(_CAPTURE_BACKEND.list_windows(filter_text=filter_text, limit=limit))
        return rows[: max(1, min(100, int(limit or 40)))]
    return mcp_capture_win.run_on_default_desktop(
        lambda: mcp_capture_win.list_windows_win32(
            filter_text=filter_text,
            limit=limit,
            z_order=z_order,
            privacy_fn=_is_privacy_overlay_window,
        )
    )


def detect_privacy_overlays() -> list[dict[str, Any]]:
    """Detect active remote-control privacy screen overlay windows (with 300ms cache)."""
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

    now = time.monotonic()
    with _PRIVACY_CACHE_LOCK:
        if (now - float(_PRIVACY_CACHE["ts"])) <= _PRIVACY_TTL_SEC:
            return list(_PRIVACY_CACHE["overlays"])

    overlays: list[dict[str, Any]] = []
    for w in list_windows(filter_text="", limit=100, z_order=True):
        if w.get("minimized"):
            continue
        rw = w.get("rect") or {}
        if int(rw.get("width") or 0) < 120 or int(rw.get("height") or 0) < 120:
            continue
        if w.get("isPrivacyOverlay"):
            _, vendor = _is_privacy_overlay_window(str(w.get("title") or ""), str(w.get("className") or ""), str(w.get("process") or ""))
            overlays.append({
                "hwnd": int(w["hwnd"]),
                "className": str(w.get("className") or ""),
                "title": str(w.get("title") or ""),
                "process": str(w.get("process") or ""),
                "vendor": vendor or "RemotePrivacyScreen",
                "rect": rw,
            })

    with _PRIVACY_CACHE_LOCK:
        _PRIVACY_CACHE["ts"] = time.monotonic()
        _PRIVACY_CACHE["overlays"] = list(overlays)
    return overlays


def _capture_region_mss(rect: dict[str, int]) -> tuple[Any, dict[str, int] | None]:
    from PIL import Image
    import mss

    _ensure_dpi_aware()
    with mss.MSS() as sct:
        virt = sct.monitors[0]
        vx0, vy0 = int(virt["left"]), int(virt["top"])
        vw, vh = int(virt["width"]), int(virt["height"])
        req_l, req_t = int(rect["left"]), int(rect["top"])
        req_w, req_h = int(rect["width"]), int(rect["height"])
        x0 = max(vx0, req_l)
        y0 = max(vy0, req_t)
        x1 = min(vx0 + vw, req_l + req_w)
        y1 = min(vy0 + vh, req_t + req_h)
        w = max(1, x1 - x0)
        h = max(1, y1 - y0)
        clamped = {"left": x0, "top": y0, "width": w, "height": h} if (x0 != req_l or y0 != req_t or w != req_w or h != req_h) else None
        shot = sct.grab({"left": x0, "top": y0, "width": w, "height": h})
        return Image.frombytes("RGB", shot.size, shot.bgra, "raw", "BGRX"), clamped


def _capture_window_printwindow(hwnd: int, rect: dict[str, int], window_rect: dict[str, int] | None = None):
    return mcp_capture_win.run_on_default_desktop(
        lambda: mcp_capture_win.capture_window_printwindow(hwnd, window_rect or rect, rect)
    )


def _capture_desktop_offscreen(
    mon_rect: dict[str, int],
    *,
    allow_hwnds: set[int] | None = None,
) -> tuple[Any, dict[str, Any]]:
    wins = list_windows(filter_text="", limit=80, z_order=True)
    if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "capture_window"):
        cap_fn = lambda w: _CAPTURE_BACKEND.capture_window(w)[0]
    else:
        cap_fn = None
    return mcp_capture_win.run_on_default_desktop(
        lambda: mcp_capture_win.composite_desktop_offscreen(
            mon_rect,
            wins,
            capture_fn=cap_fn,
            exclude_sensitive=True,
            allow_hwnds=allow_hwnds,
        )
    )


def _capture_browser_url_pooled(url: str, width: int, height: int) -> tuple[Any, dict[str, Any], str]:
    from PIL import Image

    def _run(context) -> bytes:
        page = context.new_page()
        page.goto(url, wait_until="domcontentloaded", timeout=12000)
        page.wait_for_timeout(450)
        return page.screenshot(type="png", animations="disabled", timeout=10000)

    try:
        png_bytes = mcp_browser_pool.get_pool().run(
            _run,
            ctx_kwargs={"viewport": {"width": width, "height": height}, "device_scale_factor": 1},
            timeout_sec=18.0,
        )
        img = Image.open(io.BytesIO(png_bytes)).convert("RGB")
        return img, {"mode": "browser", "url": url, "method": "playwright_warm_pool"}, ""
    except mcp_browser_pool.BrowserPoolBusyError as exc:
        return None, {}, str(exc)
    except Exception as exc:
        return None, {}, f"浏览器截图失败: {type(exc).__name__}: {exc}"


def _capture_browser_cdp_readonly() -> tuple[Any, dict[str, Any], str]:
    """Read-only localhost 127.0.0.1:9222 CDP screenshot (strictly gated by allowLocalCdpCapture)."""
    from PIL import Image
    import websockets.sync.client as ws_sync  # type: ignore

    try:
        with urllib.request.urlopen("http://127.0.0.1:9222/json/version", timeout=2.0) as resp:
            ver = json.loads(resp.read(8192).decode("utf-8", "replace"))
        browser_str = str(ver.get("Browser") or "")
        if "chrome" not in browser_str.lower() and "edge" not in browser_str.lower():
            return None, {}, "本机 CDP 9222 仅支持 Chrome/Edge"
        with urllib.request.urlopen("http://127.0.0.1:9222/json/list", timeout=2.0) as resp:
            tabs = json.loads(resp.read(65536).decode("utf-8", "replace"))
        page_tab = next((t for t in tabs if isinstance(t, dict) and t.get("type") == "page" and str(t.get("webSocketDebuggerUrl") or "").startswith("ws://127.0.0.1:9222/")), None)
        if page_tab is None:
            return None, {}, "本机 CDP 9222 未找到可截图的活动标签页"
        ws_url = str(page_tab["webSocketDebuggerUrl"])
        with ws_sync.connect(ws_url, open_timeout=2.0, close_timeout=2.0) as ws:
            ws.send(json.dumps({"id": 1, "method": "Page.captureScreenshot", "params": {"format": "png"}}))
            for _ in range(10):
                msg = json.loads(ws.recv(timeout=5.0))
                if msg.get("id") == 1:
                    if msg.get("error"):
                        return None, {}, f"CDP 截图失败: {msg['error']}"
                    b64 = ((msg.get("result") or {}).get("data")) or ""
                    img = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
                    return img, {
                        "mode": "browser",
                        "method": "cdp_readonly",
                        "tabTitle": str(page_tab.get("title") or "")[:120],
                        "tabUrl": mcp_observe._public_url(str(page_tab.get("url") or "")),
                    }, ""
        return None, {}, "CDP 截图响应超时"
    except Exception as exc:
        return None, {}, f"本机 CDP 9222 连接失败: {type(exc).__name__}: {exc}"


def _capture_pil_image(args: dict[str, Any], ctx: Any, privacy_overlays: list[dict[str, Any]]) -> tuple[Any, dict[str, Any], str]:
    mode = str(args.get("mode") or "monitor").strip().lower()
    if mode not in ("monitor", "window", "region", "desktop", "browser"):
        return None, {}, "mode 必须为 monitor、desktop、window、browser 或 region"

    if mode == "browser":
        raw_url = str(args.get("url") or "").strip()
        port_arg = args.get("port")
        if raw_url or port_arg is not None:
            if raw_url:
                parsed = urlsplit(raw_url)
                if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost") or not parsed.port:
                    return None, {}, "browser mode url 仅支持本地 http://127.0.0.1:<port> 或 localhost:<port>"
                target_port = parsed.port
                target_path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
            else:
                target_port = port_arg
                target_path = str(args.get("path") or "/")
            p_num, p_path, p_err = mcp_observe._target({"port": target_port, "path": target_path})
            if p_err:
                return None, {}, p_err
            w = max(320, min(1920, int(args.get("width") or 1440)))
            h = max(320, min(1200, int(args.get("height") or 900)))
            return _capture_browser_url_pooled(f"http://127.0.0.1:{p_num}{p_path}", w, h)

        if bool(args.get("useCdp", False)):
            board = getattr(ctx, "board", None)
            cfg = mcp_settings.get_store(board).get() if board is not None and getattr(board, "dir", None) else {}
            if not cfg.get("allowLocalCdpCapture", False):
                return None, {}, "安全策略拦截：本机 CDP 9222 截图默认关闭，请在网关设置开启 allowLocalCdpCapture 后重试"
            return _capture_browser_cdp_readonly()

        # Default zero-config browser capture: find visible browser window and capture offscreen via PrintWindow
        wins = list_windows(filter_text="", limit=80)
        b_win = next(
            (w for w in wins if not w.get("minimized") and str(w.get("process") or "").lower() in _BROWSER_PROCS),
            None,
        )
        if b_win is None:
            return None, {}, "未找到可见的本地浏览器窗口（可传入本地 url/port 参数通过无头池抓取）"
        rect = b_win["rect"]
        if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "capture_window"):
            img, method = _CAPTURE_BACKEND.capture_window(b_win)
        else:
            img = _capture_window_printwindow(int(b_win["hwnd"]), rect, b_win.get("windowRect"))
            method = "printwindow"
            if img is None:
                img, _ = _capture_region_mss(rect)
                method = "mss_fallback"
        return img, {
            "mode": "browser",
            "hwnd": b_win["hwnd"],
            "windowTitle": b_win["title"],
            "process": b_win.get("process", ""),
            "rect": rect,
            "method": method,
        }, ""

    if mode in ("monitor", "desktop"):
        mons = list_monitors()
        if not mons:
            return None, {}, "未检测到可用显示器"
        mon_idx = int(args.get("monitor") or 1)
        target = next((m for m in mons if int(m["index"]) == mon_idx), None)
        if target is None:
            return None, {}, f"未找到显示器 #{mon_idx}（可用: {[m['index'] for m in mons]}）"
        rect = {"left": target["left"], "top": target["top"], "width": target["width"], "height": target["height"]}
        raw_hwnds = args.get("hwnds")
        allow_hwnds = {int(x) for x in raw_hwnds if isinstance(x, int)} if isinstance(raw_hwnds, list) and raw_hwnds else None

        if mode == "desktop" or (privacy_overlays and bool(args.get("allowPrivacyBypass", False))):
            img, comp_meta = _capture_desktop_offscreen(rect, allow_hwnds=allow_hwnds)
            return img, {
                "mode": mode,
                "monitor": mon_idx,
                "rect": rect,
                "privacyBypassed": bool(privacy_overlays),
                **comp_meta,
            }, ""

        if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "capture_monitor"):
            img = _CAPTURE_BACKEND.capture_monitor(mon_idx, rect)
            return img, {"mode": "monitor", "monitor": mon_idx, "rect": rect, "method": "mss"}, ""

        try:
            img, _ = _capture_region_mss(rect)
            return img, {"mode": "monitor", "monitor": mon_idx, "rect": rect, "method": "mss"}, ""
        except Exception:
            # Non-default desktop BitBlt error -> safe offscreen Z-order fallback
            img, comp_meta = _capture_desktop_offscreen(rect, allow_hwnds=allow_hwnds)
            return img, {
                "mode": "monitor",
                "monitor": mon_idx,
                "rect": rect,
                "mssFallback": True,
                **comp_meta,
            }, ""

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
            clamped = None
        else:
            img, clamped = _capture_region_mss(rect)
        meta = {"mode": "region", "rect": rect, "method": "mss"}
        if clamped:
            meta["clampedRect"] = clamped
        return img, meta, ""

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
        win = next((w for w in wins if w.get("isForeground") and not w.get("isPrivacyOverlay")), None) or (wins[0] if wins else None)
    if win is None:
        return None, {}, "未找到匹配的可见窗口（可先调用 screen_windows_list 查看）"
    if win.get("minimized"):
        return None, {}, f"目标窗口当前处于最小化状态，无法截图: {win['title']}"

    rect = win["rect"]
    if _CAPTURE_BACKEND is not None and hasattr(_CAPTURE_BACKEND, "capture_window"):
        img, method = _CAPTURE_BACKEND.capture_window(win)
    else:
        img = _capture_window_printwindow(int(win["hwnd"]), rect, win.get("windowRect"))
        method = "printwindow"
        if img is None:
            img, _ = _capture_region_mss(rect)
            method = "mss_fallback"
    return img, {
        "mode": "window",
        "hwnd": win["hwnd"],
        "windowTitle": win["title"],
        "process": win.get("process", ""),
        "rect": rect,
        "method": method,
    }, ""


def _require_operator(ctx: Any) -> str:
    role = str(getattr(ctx, "role", "viewer") or "viewer")
    readonly = bool(getattr(ctx, "readonly", False))
    if role != "operator" or readonly:
        return "屏幕/窗口截图仅限 operator 读写会话调用"
    return ""


def exec_screen_windows_list(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """List available monitors, desktop state, and visible application windows."""
    err = _require_operator(ctx)
    if err:
        return {"ok": False, "error": err}
    filt = str(args.get("filter") or "").strip()
    lim = int(args.get("limit") or 40)
    try:
        mons = list_monitors()
        wins = list_windows(filter_text=filt, limit=lim)
        overlays = detect_privacy_overlays()
        dstate = mcp_capture_win.get_desktop_state()
    except Exception as exc:
        return {"ok": False, "error": f"枚举屏幕与窗口失败: {type(exc).__name__}: {exc}"}
    out: dict[str, Any] = {
        "ok": True,
        "monitors": mons,
        "windows": wins,
        "count": len(wins),
        "desktopState": dstate,
        "privacyScreenActive": bool(overlays),
        "privacyOverlays": overlays,
    }
    if overlays:
        vendors = ", ".join(dict.fromkeys(str(o.get("vendor") or o.get("className") or "PrivacyScreen") for o in overlays))
        out["warning"] = (
            f"检测到远控隐私屏遮罩 ({vendors})：mode='monitor' 整屏抓取将拍回黑屏遮罩，"
            "请改用 screen_capture(mode='window', hwnd=<目标窗口句柄>) 或 mode='desktop' 进行离屏抓取。"
        )
    return out


def exec_screen_capture(args: dict[str, Any], ctx: Any) -> dict[str, Any]:
    """Capture host monitor, offscreen desktop, window, browser, or region with clarity-first compression."""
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
        img, cap_meta, cap_err = _capture_pil_image(args, ctx, privacy_overlays)
    except Exception as exc:
        return {"ok": False, "error": f"屏幕截图异常: {type(exc).__name__}: {exc}"}
    if cap_err or img is None:
        return {"ok": False, "error": cap_err or "截图失败"}

    blank_info = mcp_capture_win.analyze_blank_frame(img)
    blank_frame = bool(blank_info.get("isBlank"))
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
    fmt = str(args.get("format") or ("auto" if preset == "agent" else "jpeg")).strip().lower()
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
        prefer_webp=(preset == "agent" or fmt == "webp"),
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

    default_ttl = 900 if preset == "agent" else 7200
    ttl_sec = int(args.get("ttlSec") or default_ttl)
    keep_hd = bool(args["keepHd"]) if args.get("keepHd") is not None else (preset != "agent")

    title = str(args.get("title") or cap_meta.get("windowTitle") or f"Screen Capture ({cap_meta['mode']})").strip()
    caption = str(args.get("caption") or "").strip()
    media_info: dict[str, Any] | None = None
    board = getattr(ctx, "board", None)
    base_url = ""
    if bool(args.get("publish", True)) and board is not None and getattr(board, "dir", None):
        store = mcp_media.get_store(board)
        base_url = mcp_media.resolve_public_base_url(board, ctx)
        pub = store.publish_image(
            comp_b,
            comp_mime,
            hd_bytes=raw_png if keep_hd else None,
            hd_mime="image/png" if keep_hd else "",
            title=title,
            caption=caption,
            source="screen_capture",
            project=str(getattr(ctx, "project", "") or ""),
            meta=comp_meta,
            ttl_sec=ttl_sec,
            actor=str(getattr(ctx, "agent", "") or ""),
            base_url=base_url,
        )
        gallery = store.create_gallery(
            [pub["mediaId"]],
            title=title,
            description=caption,
            project=str(getattr(ctx, "project", "") or ""),
            actor=str(getattr(ctx, "agent", "") or ""),
            ttl_sec=ttl_sec,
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
        ctx.record_step(
            "screen_capture", "捕获主机屏幕截图", target=title, duration_ms=elapsed_ms,
            detail=f"bytes={len(comp_b)} fmt={comp_meta.get('format')} method={cap_meta.get('method')}",
        )
    mcp_fs._audit(ctx, "screen_capture", str(getattr(ctx, "project", "") or ""), title, "read", True)

    inline_img = mcp_media.should_inline_image(args, ctx, has_signed_media=media_info is not None, image_bytes=len(comp_b))
    res: dict[str, Any] = {
        "ok": True,
        "capture": {**cap_meta, "elapsedMs": elapsed_ms, **({"cropRect": crop_info} if crop_info else {})},
        "compression": comp_meta,
        "media": media_info,
        "inlineImage": inline_img,
        "inlineImageBytes": len(comp_b) if inline_img else 0,
        "privacyScreenDetected": bool(privacy_overlays),
        "blankFrameDetected": blank_frame,
        "blankKind": blank_info.get("blankKind", "none"),
        "blankScore": blank_info.get("blankScore", 0.0),
        "desktopState": mcp_capture_win.get_desktop_state() if _CAPTURE_BACKEND is None else {"isInteractive": True},
        "publicReachable": bool(base_url and not base_url.startswith("http://127.0.0.1")),
    }
    if cap_meta.get("clampedRect"):
        res.setdefault("warnings", []).append("截图区域超出虚拟桌面边界，已自动裁剪到 clampedRect。")
    if privacy_overlays and (
        (mode in ("monitor", "region") and not cap_meta.get("privacyBypassed"))
        or cap_meta.get("method") == "mss_fallback"
    ):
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
                "画面可能为黑屏遮罩；请改用 mode='desktop' 或应用内截图后调用 media_publish 发布。"
            )
        else:
            warn_msg = (
                f"检测到远控隐私屏遮罩 [{overlay_names}]，mode='{mode}' 抓图将拍回黑屏遮罩；"
                "请改用 screen_capture(mode='window', hwnd=<目标窗口句柄>) 或 mode='desktop' 进行离屏抓取。"
            )
        res["privacyOverlays"] = privacy_overlays
        res["warning"] = warn_msg
        res["warnings"] = [warn_msg]
        if cap_meta.get("method") == "mss_fallback":
            failed_hwnd = cap_meta.get("hwnd")
            res["recommendedAction"] = {
                "tool": "media_publish",
                "note": "当前窗口 PrintWindow 离屏抓取失败并已回退 mss_fallback，请改用应用内截图或 mode='desktop'。",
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
    elif blank_frame:
        warn_msg = f"捕获图像疑似纯色/黑屏 ({blank_info.get('blankKind')})；建议使用 mode='window'、mode='desktop' 或 mode='browser'。"
        res["warning"] = warn_msg
        res["warnings"] = [*res.get("warnings", []), warn_msg]
    if saved_path:
        res["savedPath"] = saved_path
    if inline_img:
        res["_image"] = base64.b64encode(comp_b).decode("ascii")
        res["_imageMime"] = comp_mime
    else:
        reason = mcp_media.inline_image_omitted_reason(args, ctx, has_signed_media=media_info is not None, image_bytes=len(comp_b))
        if reason:
            res["inlineImageOmittedReason"] = reason
    return res
