"""Read-only observation of isolated local web apps for remote MCP clients."""
from __future__ import annotations

import base64
import http.client
import io
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any
from urllib.parse import urlsplit

from . import mcp_dev, mcp_fs, project_policy

_DEFAULT_POLICY = project_policy.load_project_policy()
_FORBIDDEN_PORTS = _DEFAULT_POLICY["protectedPorts"]
_PORTS = _DEFAULT_POLICY["allowedObservePorts"]
_SELECTOR_LIMIT = 12
_TEXT_LIMIT = 500
_BODY_LIMIT = 32 * 1024
_SCREENSHOT_LIMIT = 1024 * 1024
_MAX_SOURCE_IMAGE_BYTES = 10 * 1024 * 1024
_OBSERVE_SEMAPHORE = threading.BoundedSemaphore(4)

_PORT_OWNER_LOCK = threading.Lock()
_PORT_OWNER_CACHE: dict[tuple[int, str], tuple[float, bool]] = {}
_PORT_OWNER_TTL_SEC = 8.0

_DYNAMIC_ARTIFACT_LOCK = threading.Lock()
_DYNAMIC_ARTIFACT_PREFIXES: dict[str, dict[str, float]] = {}
_DYNAMIC_ARTIFACT_TTL_SEC = 3600.0

_ARTIFACT_ALLOWED_PREFIXES = (
    "test-results/",
    "frontend/test-results/",
    "playwright-report/",
    "frontend/playwright-report/",
    "work/e2e/",
    "e2e/screenshots/",
    "frontend/e2e/screenshots/",
    "screenshots/",
    "artifacts/",
)
_IMAGE_EXTS = frozenset({".png", ".jpg", ".jpeg", ".webp"})
_PW_DIR_RE = re.compile(r"""(?:outputDir|outputFolder)\s*:\s*['"]([^'"]{1,120})['"]""")

_INSPECT_JS = """(selectors) => selectors.map(selector => {
  try {
    const e = document.querySelector(selector);
    if (!e) return {selector, found: false};
    const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return {selector, found: true, text: (e.innerText || '').slice(0, 300),
      box: {x:r.x, y:r.y, width:r.width, height:r.height},
      style: {display:s.display, visibility:s.visibility, color:s.color,
        backgroundColor:s.backgroundColor, fontFamily:s.fontFamily,
        fontSize:s.fontSize, fontWeight:s.fontWeight, lineHeight:s.lineHeight,
        margin:s.margin, padding:s.padding, overflow:s.overflow, zIndex:s.zIndex}};
  } catch (err) { return {selector, error: String(err).slice(0, 160)}; }
})"""

_PAGE_HEALTH_JS = """() => ({
  title: document.title,
  documentWidth: document.documentElement.scrollWidth,
  documentHeight: document.documentElement.scrollHeight,
  viewportWidth: innerWidth,
  viewportHeight: innerHeight,
  brokenImages: Array.from(document.images).filter(i => !i.complete || i.naturalWidth === 0).slice(0, 20).map(i => i.currentSrc.slice(0, 200)),
})"""


def _target(args: dict, *, api: bool = False) -> tuple[int, str, str]:
    port = args.get("port", 5173)
    if type(port) is not int or port not in _PORTS:
        return 0, "", "端口仅允许本地开发端口（3000–3019/4173–4179/5000–5019/5173–5190/8000–8019/8080–8099）或隔离验证端口池（禁止受保护生产与网关端口）"
    path = args.get("path", "/")
    if not isinstance(path, str) or not path.startswith("/") or path.startswith("//") or "\\" in path or len(path) > 1000:
        return 0, "", "path 必须为长度不超过 1000 的站内绝对路径"
    parsed = urlsplit(path)
    if parsed.scheme or parsed.netloc or ".." in parsed.path.split("/") or any(ord(c) < 32 for c in path):
        return 0, "", "path 不得包含主机、路径穿越或控制字符"
    if api:
        if parsed.fragment:
            return 0, "", "运行态探测路径不得包含片段"
        if not parsed.path.startswith("/api/"):
            return 0, "", "运行态探测仅允许 /api/ 路径"
    elif parsed.fragment and (not parsed.fragment.startswith("/") or parsed.fragment.startswith("//") or ".." in parsed.fragment.split("/")):
        return 0, "", "页面观察仅支持以 #/ 开头的站内 Hash 路由"
    return port, path, ""


def _same_repo(owner_cwd: Path, project_root: Path) -> bool:
    if owner_cwd == project_root or project_root in owner_cwd.parents:
        return True
    # Isolated worktrees can live outside the registered project's directory.
    def common_dir(cwd: Path) -> str:
        proc = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=str(cwd), capture_output=True, text=True, timeout=3,
            env=mcp_dev._scrubbed_env(), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0,
        )
        return os.path.normcase(str(Path(proc.stdout.strip()).resolve())) if proc.returncode == 0 and proc.stdout.strip() else ""
    try:
        source = common_dir(owner_cwd)
        return bool(source and source == common_dir(project_root))
    except (OSError, subprocess.TimeoutExpired):
        return False


def _port_owned_by_project(port: int, project_root: str) -> bool:
    if not project_root:
        return False
    try:
        from . import mcp_ext
        if mcp_ext.is_managed_port_for_repo(port, project_root):
            return True
    except Exception:
        pass
    norm_root = os.path.normcase(str(project_root))
    now = time.monotonic()
    with _PORT_OWNER_LOCK:
        cached = _PORT_OWNER_CACHE.get((port, norm_root))
        if cached is not None and (now - cached[0]) <= _PORT_OWNER_TTL_SEC:
            return cached[1]
    result = False
    try:
        import psutil
        root = Path(project_root).resolve()
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status != "LISTEN" or not conn.pid or not conn.laddr or conn.laddr.port != port:
                continue
            proc = psutil.Process(conn.pid)
            try:
                if _same_repo(Path(proc.cwd()).resolve(), root):
                    result = True
                    break
            except (OSError, psutil.Error):
                pass
            try:
                for tok in proc.cmdline() or ():
                    if ("/" in tok or "\\" in tok) and len(tok) < 400:
                        cand = Path(tok)
                        if cand.exists() and _same_repo(cand.resolve(), root):
                            result = True
                            break
                if result:
                    break
            except (OSError, psutil.Error):
                continue
    except (ImportError, OSError, Exception):
        result = False
    with _PORT_OWNER_LOCK:
        _PORT_OWNER_CACHE[(port, norm_root)] = (time.monotonic(), result)
    return result


def register_dynamic_artifact_prefixes(project_root: str, prefixes: list[str]) -> None:
    """Register validated project-relative artifact prefixes discovered from Playwright runs."""
    if not project_root or not prefixes:
        return
    root_key = os.path.normcase(str(Path(project_root).resolve()))
    now = time.monotonic()
    with _DYNAMIC_ARTIFACT_LOCK:
        bucket = _DYNAMIC_ARTIFACT_PREFIXES.setdefault(root_key, {})
        for pfx in prefixes:
            clean = str(pfx or "").replace("\\", "/").strip().strip("/")
            if not clean or ".." in clean.split("/") or mcp_fs._is_denied_rel(clean):
                continue
            bucket[clean + "/"] = now
        # Prune expired
        for k in [k for k, ts in bucket.items() if now - ts > _DYNAMIC_ARTIFACT_TTL_SEC]:
            bucket.pop(k, None)


def _allowed_prefixes_for_root(project_root: str) -> tuple[str, ...]:
    prefixes = list(_ARTIFACT_ALLOWED_PREFIXES)
    if not project_root:
        return tuple(prefixes)
    try:
        root = Path(project_root).resolve()
        root_key = os.path.normcase(str(root))
    except OSError:
        return tuple(prefixes)

    now = time.monotonic()
    with _DYNAMIC_ARTIFACT_LOCK:
        bucket = _DYNAMIC_ARTIFACT_PREFIXES.get(root_key) or {}
        for pfx, ts in list(bucket.items()):
            if now - ts <= _DYNAMIC_ARTIFACT_TTL_SEC and pfx not in prefixes:
                prefixes.append(pfx)

    for base_rel in ("", "frontend"):
        base_dir = root / base_rel if base_rel else root
        if not base_dir.is_dir():
            continue
        for pat in ("playwright.config.*", "playwright.*.config.*"):
            for cfg in base_dir.glob(pat):
                if not cfg.is_file():
                    continue
                try:
                    txt = cfg.read_text(encoding="utf-8", errors="replace")[:16000]
                    for m in _PW_DIR_RE.finditer(txt):
                        raw_dir = m.group(1).strip().lstrip("./").replace("\\", "/").strip("/")
                        if not raw_dir or ".." in raw_dir.split("/"):
                            continue
                        rel_pfx = f"{base_rel}/{raw_dir}" if base_rel else raw_dir
                        if not mcp_fs._is_denied_rel(rel_pfx) and (rel_pfx + "/") not in prefixes:
                            prefixes.append(rel_pfx + "/")
                except OSError:
                    continue
    return tuple(prefixes)


def _project(args: dict, ctx, tool: str, path: str, port: int | None = None):
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    if ws_mode not in ("auto", "main", "worktree"):
        ws_mode = "auto"
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=False, tool=tool, rel_path=path, workspace_mode=ws_mode
    )
    if err or proj is None:
        return None, err
    if port is not None and (not getattr(ctx, "is_local", True) or getattr(ctx, "role", "operator") != "operator"):
        if not _port_owned_by_project(port, proj.get("root", "")):
            return None, "端口进程不属于授权项目或无法验证归属（未检测到该项目的托管服务或监听进程）"
    return proj, ""


def _public_url(raw: str) -> str:
    """Keep request diagnostics useful without leaking query credentials."""
    parsed = urlsplit(raw)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path[:160]}"


def _safe_step(ctx, action: str, title: str, *, target: str = "", status: str = "ok", duration_ms: float = 0.0, detail: str = "") -> None:
    try:
        mcp_fs._step(ctx, action, title, target=target, status=status, duration_ms=duration_ms, detail=detail)
    except Exception:
        pass


def _fit_image_bytes(
    raw: bytes,
    mime: str,
    *,
    max_bytes: int = _SCREENSHOT_LIMIT,
    max_width: int = 0,
    quality: int = 75,
    fmt: str = "jpeg",
    preset: str = "hd",
) -> tuple[bytes, str, dict[str, Any]]:
    """Resize/recompress oversized images cleanly via mcp_media.smart_compress_image."""
    from . import mcp_media

    return mcp_media.smart_compress_image(
        raw,
        mime,
        preset=preset,
        fmt=fmt,
        max_bytes=max_bytes,
        max_width=max_width,
        quality=quality,
        sharpen=True,
        allow_passthrough=True,
        prefer_webp=(fmt in ("auto", "webp")),
    )


def exec_local_http_probe(args: dict, ctx) -> dict:
    """Fetch one local API response without redirects, credentials, or writes."""
    port, path, err = _target(args, api=True)
    if err:
        return {"ok": False, "error": err}
    proj, err = _project(args, ctx, "local_http_probe", path, port)
    if err:
        return {"ok": False, "error": err}
    started = time.perf_counter()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
    try:
        conn.request("GET", path, headers={"Accept": "application/json", "User-Agent": "AllHarness-Observe/1"})
        response = conn.getresponse()
        raw = response.read(_BODY_LIMIT + 1)
        body = mcp_dev.redact_secrets_text(raw[:_BODY_LIMIT].decode("utf-8", "replace"))
        dur = round((time.perf_counter() - started) * 1000)
        safe_hdrs = {
            "cacheControl": response.getheader("Cache-Control", ""),
            "location": mcp_dev.redact_secrets_text((response.getheader("Location", "") or "")[:200]),
        }
        result = {
            "ok": True, "project": proj["key"], "port": port, "path": path,
            "status": response.status, "durationMs": dur,
            "contentType": response.getheader("Content-Type", ""),
            "headers": safe_hdrs,
            "body": body, "truncated": len(raw) > _BODY_LIMIT,
        }
        _safe_step(ctx, "http_probe", f"探测本地接口 {path}", target=f":{port}{path}", duration_ms=float(dur), detail=f"status={response.status}")
        mcp_fs._audit(ctx, "local_http_probe", proj["key"], path, "read", True)
        return result
    except (OSError, http.client.HTTPException) as exc:
        return {"ok": False, "error": f"本地 API 探测失败: {type(exc).__name__}"}
    finally:
        conn.close()


def exec_page_observe(args: dict, ctx) -> dict:
    """Render one isolated local page and return compact DOM, CSS, and runtime evidence."""
    port, path, err = _target(args)
    if err:
        return {"ok": False, "error": err}
    proj, err = _project(args, ctx, "page_observe", path, port)
    if err:
        return {"ok": False, "error": err}
    selectors = args.get("selectors") or []
    if not isinstance(selectors, list) or len(selectors) > _SELECTOR_LIMIT or any(
        not isinstance(s, str) or not s or len(s) > 180 for s in selectors
    ):
        return {"ok": False, "error": "selectors 最多 12 个，每项 1–180 字符"}
    width = args.get("width", 1440)
    height = args.get("height", 900)
    if type(width) is not int or not 320 <= width <= 1920 or type(height) is not int or not 320 <= height <= 1200:
        return {"ok": False, "error": "视口范围为宽 320–1920、高 320–1200"}

    wait_until = str(args.get("waitUntil") or "domcontentloaded").strip().lower()
    if wait_until not in ("domcontentloaded", "load", "networkidle"):
        return {"ok": False, "error": "waitUntil 仅支持 domcontentloaded、load 或 networkidle"}

    wait_for_sel = args.get("waitForSelector")
    if wait_for_sel is not None:
        if not isinstance(wait_for_sel, str) or not wait_for_sel.strip() or len(wait_for_sel) > 180:
            return {"ok": False, "error": "waitForSelector 须为 1–180 字符的非空 CSS 选择器"}
        wait_for_sel = wait_for_sel.strip()

    elem_sel = args.get("elementSelector")
    if elem_sel is not None:
        if not isinstance(elem_sel, str) or not elem_sel.strip() or len(elem_sel) > 180:
            return {"ok": False, "error": "elementSelector 须为 1–180 字符的非空 CSS 选择器"}
        elem_sel = elem_sel.strip()

    wait_ms = args.get("waitMs", 600)
    if type(wait_ms) is not int or not 0 <= wait_ms <= 5000:
        return {"ok": False, "error": "waitMs 范围为 0–5000"}

    timeout_ms = args.get("timeoutMs", 15000)
    if type(timeout_ms) is not int or not 3000 <= timeout_ms <= 30000:
        return {"ok": False, "error": "timeoutMs 范围为 3000–30000"}

    full_page = bool(args.get("fullPage", False))
    color_scheme = args.get("colorScheme")
    if color_scheme is not None:
        color_scheme = str(color_scheme).strip().lower()
        if color_scheme not in ("light", "dark"):
            return {"ok": False, "error": "colorScheme 仅支持 light 或 dark"}

    dpr = args.get("deviceScaleFactor", 1)
    if type(dpr) is not int or dpr not in (1, 2):
        return {"ok": False, "error": "deviceScaleFactor 仅支持 1 或 2"}

    img_fmt = str(args.get("imageFormat") or "jpeg").strip().lower()
    if img_fmt not in ("jpeg", "png", "webp", "auto"):
        return {"ok": False, "error": "imageFormat 仅支持 jpeg、png、webp 或 auto"}

    quality = args.get("quality", 60)
    if type(quality) is not int or not 30 <= quality <= 90:
        return {"ok": False, "error": "quality 范围为 30–90"}

    scroll_y = args.get("scrollY", 0)
    if type(scroll_y) is not int or not 0 <= scroll_y <= 20000:
        return {"ok": False, "error": "scrollY 范围为 0–20000"}

    include_warnings = bool(args.get("includeWarnings", False))

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"ok": False, "error": "缺少 playwright Python 包；请安装 Playwright 与 Chromium 浏览器"}

    if not _OBSERVE_SEMAPHORE.acquire(timeout=15):
        return {"ok": False, "error": "当前页面观察并发任务已满（最多 4 个），请稍后重试"}

    console: list[str] = []
    warnings: list[str] = []
    failed: list[dict] = []
    blocked: list[str] = []
    blocked_details: list[dict[str, str]] = []
    blocked_truncated = False
    url = f"http://127.0.0.1:{port}{path}"
    started = time.perf_counter()
    try:
        from . import mcp_browser_pool
        ctx_kwargs: dict[str, Any] = {
            "viewport": {"width": width, "height": height},
            "device_scale_factor": dpr,
        }
        if color_scheme:
            ctx_kwargs["color_scheme"] = color_scheme

        def _run_with_context(context) -> dict[str, Any]:
            context.add_init_script(
                "window.WebSocket = class { constructor() { throw Error('WebSocket blocked by observer') } }; "
                "navigator.sendBeacon = () => false"
            )

            def route_request(route):
                nonlocal blocked_truncated
                request = route.request
                target = urlsplit(request.url)
                if target.scheme in ("data", "blob", "about"):
                    route.continue_()
                    return
                same_origin = target.scheme == "http" and target.hostname in ("127.0.0.1", "localhost") and target.port == port
                if not same_origin or request.method not in ("GET", "HEAD"):
                    reason = "cross_origin" if not same_origin else "mutation_blocked"
                    pub = _public_url(request.url)
                    if len(blocked) < 20:
                        blocked.append(f"{request.method} {pub} [{reason}]")
                        blocked_details.append({"url": pub, "method": request.method, "reason": reason, "resourceType": request.resource_type})
                    else:
                        blocked_truncated = True
                    route.abort()
                else:
                    route.continue_()

            context.route("**/*", route_request)
            page = context.new_page()

            def on_console(msg):
                txt = msg.text or ""
                if "WebSocket blocked by observer" in txt:
                    return
                if msg.type == "error" and len(console) < 20:
                    console.append(mcp_dev.redact_secrets_text(txt[:_TEXT_LIMIT]))
                elif include_warnings and msg.type == "warning" and len(warnings) < 20:
                    warnings.append(mcp_dev.redact_secrets_text(txt[:_TEXT_LIMIT]))

            page.on("console", on_console)
            page.on(
                "pageerror",
                lambda exc: console.append(mcp_dev.redact_secrets_text(str(exc)[:_TEXT_LIMIT]))
                if "WebSocket blocked by observer" not in str(exc) and len(console) < 20
                else None,
            )
            page.on(
                "response",
                lambda res: failed.append({"url": _public_url(res.url), "status": res.status})
                if res.status >= 400 and len(failed) < 20
                else None,
            )
            response = page.goto(url, wait_until=wait_until, timeout=timeout_ms)

            wait_sel_timed_out = False
            if wait_for_sel:
                try:
                    page.wait_for_selector(wait_for_sel, timeout=min(timeout_ms, 10000))
                except Exception:
                    wait_sel_timed_out = True

            if scroll_y > 0:
                page.evaluate("y => window.scrollTo(0, y)", scroll_y)
            if wait_ms > 0:
                page.wait_for_timeout(wait_ms)

            health = page.evaluate(_PAGE_HEALTH_JS)
            elements = page.evaluate(_INSPECT_JS, selectors) if selectors else []

            cap_type = "png" if img_fmt in ("png", "webp", "auto") else "jpeg"
            shot_kw: dict[str, Any] = {"type": cap_type, "animations": "disabled", "timeout": 10000}
            if cap_type == "jpeg":
                shot_kw["quality"] = quality
            if elem_sel:
                loc = page.locator(elem_sel).first
                if loc.count() == 0:
                    return {"ok": False, "error": f"elementSelector 未匹配到元素: {elem_sel}"}
                shot = loc.screenshot(**shot_kw)
            else:
                shot = page.screenshot(full_page=full_page, **shot_kw)
                if cap_type == "jpeg" and len(shot) > _SCREENSHOT_LIMIT and quality > 42:
                    shot = page.screenshot(type="jpeg", quality=42, full_page=full_page, animations="disabled", timeout=10000)

            out_mime = "image/png" if cap_type == "png" else "image/jpeg"
            fit_meta: dict[str, Any] = {"originalBytes": len(shot), "compressed": False}
            if img_fmt in ("webp", "auto") or (len(shot) > _SCREENSHOT_LIMIT and cap_type == "jpeg"):
                shot, out_mime, fit_meta = _fit_image_bytes(
                    shot,
                    out_mime,
                    max_bytes=220 * 1024 if img_fmt in ("webp", "auto") else _SCREENSHOT_LIMIT,
                    quality=quality if img_fmt in ("webp", "auto") else 42,
                    fmt=img_fmt,
                    preset="agent" if img_fmt in ("webp", "auto") else "hd",
                )
                if not shot:
                    return {"ok": False, "error": fit_meta.get("error") or "截图超过 1MB；请缩小视口"}

            for element in elements:
                if "text" in element:
                    element["text"] = mcp_dev.redact_secrets_text(element["text"])

            final_url = page.url or url
            final_parsed = urlsplit(final_url)
            final_public = f"{final_parsed.path or '/'}{'#' + final_parsed.fragment if final_parsed.fragment else ''}"
            redirected_login = "/login" in final_url.lower() and "/login" not in path.lower()
            dur = round((time.perf_counter() - started) * 1000)

            result: dict[str, Any] = {
                "ok": True,
                "project": proj["key"],
                "url": url,
                "finalUrl": final_public,
                "redirectedToLogin": redirected_login,
                "status": response.status if response else None,
                "durationMs": dur,
                "title": mcp_dev.redact_secrets_text(health["title"]),
                "horizontalOverflow": health["documentWidth"] > health["viewportWidth"],
                "documentWidth": health["documentWidth"],
                "documentHeight": health.get("documentHeight", 0),
                "viewportHeight": health.get("viewportHeight", height),
                "elements": elements,
                "brokenImages": health["brokenImages"],
                "consoleErrors": console,
                "httpErrors": failed,
                "blockedRequests": blocked,
                "blockedDetails": blocked_details,
                "blockedTruncated": blocked_truncated,
                "screenshotBytes": len(shot),
                "compressed": bool(fit_meta.get("compressed")),
                "_imageMime": out_mime,
                "_image": base64.b64encode(shot).decode("ascii"),
            }
            if include_warnings:
                result["consoleWarnings"] = warnings
            if wait_for_sel:
                result["waitForSelectorTimedOut"] = wait_sel_timed_out
            if redirected_login:
                result["hint"] = "页面被重定向至登录页；公开壳层可直接观察，登录态业务页请使用 page_interact(authProfile=...)。"
            elif wait_sel_timed_out:
                result["hint"] = "waitForSelector 超时，当前截图可能处于未完全渲染状态，建议增大 timeoutMs 或检查选择器。"
            _safe_step(ctx, "page_observe", f"页面渲染观察 {path}", target=f":{port}{path}", duration_ms=float(dur), detail=f"bytes={len(shot)} errors={len(console)}")
            mcp_fs._audit(ctx, "page_observe", proj["key"], path, "read", True)
            return result

        use_pool = getattr(sync_playwright, "__module__", "").startswith("playwright")
        if use_pool:
            try:
                return mcp_browser_pool.get_pool().run(
                    _run_with_context,
                    ctx_kwargs=ctx_kwargs,
                    timeout_sec=min(40.0, (timeout_ms / 1000.0) + 12.0),
                )
            except mcp_browser_pool.BrowserPoolBusyError as exc:
                return {"ok": False, "error": str(exc), "errorCode": "browser_busy", "retryAfterMs": 1500}

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, env=mcp_dev._scrubbed_env())
            try:
                context = browser.new_context(**ctx_kwargs)
                return _run_with_context(context)
            finally:
                browser.close()
    except Exception as exc:
        return {"ok": False, "error": f"页面观察失败: {type(exc).__name__}: {mcp_dev.redact_secrets_text(str(exc)[:300])}"}
    finally:
        _OBSERVE_SEMAPHORE.release()


def _resolve_artifact_target(args: dict, ctx, rel: str, tool: str) -> tuple[dict | None, Path | None, str, str]:
    proj, err = _project(args, ctx, tool, rel)
    if err or proj is None:
        return None, None, "", err
    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    if ws_mode != "main" and getattr(ctx, "board", None) is not None and proj.get("root"):
        try:
            wt_proj, wt_err = mcp_fs._agent_worktree(ctx, proj, "", write=False)
            if not wt_err and wt_proj.get("root") and wt_proj["root"] != proj["root"]:
                wt_target, wt_clean, wt_p_err = mcp_fs._resolve_safe_path(wt_proj["root"], rel)
                if not wt_p_err and wt_target is not None and wt_target.exists():
                    return wt_proj, wt_target, wt_clean, ""
        except Exception:
            pass
    target, clean_rel, err = mcp_fs._resolve_safe_path(proj["root"], rel)
    if err or target is None:
        return proj, None, clean_rel, err
    return proj, target, clean_rel, ""


def exec_artifact_image_read(args: dict, ctx) -> dict:
    """Return a bounded test screenshot as a native MCP image block (auto-compressing oversized PNGs)."""
    rel = args.get("path", "")
    if not isinstance(rel, str) or not rel:
        return {"ok": False, "error": "请提供测试截图相对路径"}
    max_width = args.get("maxWidth", 0)
    if max_width not in (0, None):
        if type(max_width) is not int or not 320 <= max_width <= 1920:
            return {"ok": False, "error": "maxWidth 范围为 320–1920"}
    else:
        max_width = 0
    quality = args.get("quality", 75)
    if type(quality) is not int or not 30 <= quality <= 90:
        return {"ok": False, "error": "quality 范围为 30–90"}

    proj, target, clean_rel, err = _resolve_artifact_target(args, ctx, rel, "artifact_image_read")
    if err or proj is None or target is None:
        return {"ok": False, "error": err}
    allowed = _allowed_prefixes_for_root(proj.get("root", ""))
    if not clean_rel.startswith(allowed) or not target.is_file() or target.is_symlink():
        return {"ok": False, "error": f"仅允许读取测试产物目录中的截图文件（当前允许前缀: {', '.join(allowed[:8])}）"}
    size = target.stat().st_size
    if size > _MAX_SOURCE_IMAGE_BYTES:
        return {"ok": False, "error": "源截图文件超过 10MB 上限"}
    raw = target.read_bytes()
    mime = ""
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        mime = "image/png"
    elif raw.startswith(b"\xff\xd8\xff"):
        mime = "image/jpeg"
    elif raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        mime = "image/webp"
    if not mime or Path(clean_rel).suffix.lower() not in _IMAGE_EXTS:
        return {"ok": False, "error": "仅支持 PNG、JPEG、WebP 截图"}

    out_bytes, out_mime, meta = _fit_image_bytes(
        raw, mime, max_bytes=_SCREENSHOT_LIMIT, max_width=max_width, quality=quality
    )
    if not out_bytes:
        return {"ok": False, "error": meta.get("error") or "截图超过 1MB"}

    _safe_step(ctx, "artifact_read", "读取测试截图产物", target=clean_rel, detail=f"bytes={len(out_bytes)} compressed={meta.get('compressed', False)}")
    mcp_fs._audit(ctx, "artifact_image_read", proj["key"], clean_rel, "read", True)
    res: dict[str, Any] = {
        "ok": True,
        "project": proj["key"],
        "path": clean_rel,
        "bytes": len(out_bytes),
        "originalBytes": meta.get("originalBytes", len(raw)),
        "compressed": bool(meta.get("compressed")),
        "_imageMime": out_mime,
        "_image": base64.b64encode(out_bytes).decode("ascii"),
    }
    if "width" in meta:
        res["width"] = meta["width"]
        res["height"] = meta["height"]
    return res


def exec_artifact_list(args: dict, ctx) -> dict:
    """List recent E2E screenshots, traces, and error contexts (worktree-first)."""
    proj, err = _project(args, ctx, "artifact_list", ".")
    if err or proj is None:
        return {"ok": False, "error": err}
    limit = args.get("limit", 40)
    if type(limit) is not int or not 1 <= limit <= 100:
        limit = 40

    root = Path(proj["root"]).resolve()
    items: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()

    def _scan_dir(base_root: Path, source_tag: str) -> None:
        for prefix in _allowed_prefixes_for_root(str(base_root)):
            d = base_root / prefix.rstrip("/")
            if not d.is_dir() or d.is_symlink():
                continue
            for cur, dirs, files in os.walk(d):
                dirs[:] = [dn for dn in dirs if not (Path(cur) / dn).is_symlink()]
                for fn in files:
                    fp = Path(cur) / fn
                    if fp.is_symlink():
                        continue
                    ext = fp.suffix.lower()
                    if ext in _IMAGE_EXTS:
                        kind = "image"
                    elif ext == ".zip":
                        kind = "trace"
                    elif fn == "error-context.md" or ext == ".md":
                        kind = "context"
                    else:
                        continue
                    try:
                        rel = fp.relative_to(base_root).as_posix()
                        if mcp_fs._is_denied_rel(rel) or (source_tag, rel) in seen_keys:
                            continue
                        st = fp.stat()
                    except (OSError, ValueError):
                        continue
                    seen_keys.add((source_tag, rel))
                    items.append({
                        "path": rel,
                        "source": source_tag,
                        "kind": kind,
                        "bytes": st.st_size,
                        "mtime": int(st.st_mtime),
                    })

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    if ws_mode != "main" and getattr(ctx, "board", None) is not None:
        try:
            wt_proj, wt_err = mcp_fs._agent_worktree(ctx, proj, "", write=False)
            if not wt_err and wt_proj.get("root") and Path(wt_proj["root"]).resolve() != root:
                _scan_dir(Path(wt_proj["root"]).resolve(), "worktree")
        except Exception:
            pass

    _scan_dir(root, "main")

    items.sort(key=lambda x: (-x["mtime"], 0 if x["source"] == "worktree" else 1, x["path"]))
    sliced = items[:limit]
    _safe_step(ctx, "artifact_list", "扫描测试产物目录", target=proj["key"], detail=f"count={len(sliced)}")
    mcp_fs._audit(ctx, "artifact_list", proj["key"], ".", "read", True)
    return {"ok": True, "project": proj["key"], "total": len(items), "items": sliced}
