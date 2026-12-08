"""Interactive browser debugging, authenticated observation, visual diff, and E2E diagnosis for AllHarness MCP."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import re
import time
from typing import Any
from urllib.parse import urlsplit

from . import mcp_dev, mcp_fs, mcp_media, mcp_observe, mcp_screen

_KEY_RE = re.compile(r"^[A-Za-z0-9_+\- ]{1,32}$")
_KEY_MOD_ALIASES = {
    "control": "ctrl", "ctrl": "ctrl",
    "meta": "meta", "win": "meta", "windows": "meta", "super": "meta", "cmd": "meta", "command": "meta",
    "alt": "alt", "option": "alt",
    "shift": "shift",
}
_BLOCKED_KEY_COMBOS = frozenset((
    "alt+f4",
    "meta+l",
    "meta+q",
    "ctrl+meta+q",
    "meta+shift+backspace",
    "ctrl+shift+escape",
    "ctrl+shift+esc",
    "ctrl+alt+delete",
    "ctrl+alt+del",
))


def normalize_key_combo(raw_key: str) -> str:
    """Normalize modifier+key chord to canonical lowercase form (Orca blocked-key-combos pattern)."""
    parts = [p.strip().lower() for p in str(raw_key or "").split("+") if p.strip()]
    if not parts:
        return ""
    mods: set[str] = set()
    keys: list[str] = []
    for p in parts:
        alias = _KEY_MOD_ALIASES.get(p)
        if alias:
            mods.add(alias)
        else:
            keys.append(p)
    order = [m for m in ("ctrl", "alt", "meta", "shift") if m in mods]
    return "+".join([*order, *keys])


def is_blocked_key_combo(raw_key: str) -> bool:
    return normalize_key_combo(raw_key) in _BLOCKED_KEY_COMBOS
_STEP_ACTIONS = frozenset({
    "goto", "click", "dblclick", "hover", "fill", "type", "press", "select",
    "check", "uncheck", "upload", "wait_selector", "wait_ms", "scroll",
    "set_viewport", "set_color_scheme", "assert_text", "assert_visible",
    "assert_value", "assert_count", "assert_url", "assert_no_console_error",
    "assert_no_horizontal_overflow", "inspect", "screenshot",
})
_MASK_PWD_CSS = (
    "input[type='password']{filter:blur(8px)!important;color:transparent!important;"
    "text-shadow:0 0 8px #000!important}"
)


def _redact(text: str, extra_secrets: list[str] | None = None) -> str:
    out = mcp_dev.redact_secrets_text(str(text or ""))
    for sec in extra_secrets or ():
        if sec and len(sec) >= 3:
            out = out.replace(sec, "<redacted-secret>")
    return out


def _detect_image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    return ""


def _check_allharness_gitignored(project_root: Path) -> bool:
    gi = project_root / ".gitignore"
    if not gi.is_file():
        return False
    try:
        txt = gi.read_text(encoding="utf-8", errors="replace")
        return any(
            ln.strip().rstrip("/") in (".allharness", "/.allharness", ".allharness/*", ".allharness/**")
            for ln in txt.splitlines()
        )
    except OSError:
        return False


def _resolve_storage_state_path(project_root: Path, rel_val: str) -> tuple[Path | None, str]:
    raw = str(rel_val or "").strip().replace("\\", "/").lstrip("./")
    if not raw or raw.startswith("/") or ".." in raw.split("/"):
        return None, "storageStateFile 必须为 .allharness/ 下的相对文件名"
    if raw.startswith(".allharness/"):
        raw = raw[len(".allharness/"):]
    ah_dir = (project_root / ".allharness").resolve()
    cand = (ah_dir / raw).resolve()
    if cand != ah_dir and ah_dir not in cand.parents:
        return None, "storageStateFile 越界：只允许位于 .allharness/ 目录内"
    if not cand.is_file() or cand.is_symlink():
        return None, f"storageStateFile 不存在或为符号链接: .allharness/{raw}"
    return cand, ""


def _load_auth_profile(project_root: Path, profile_name: str) -> tuple[dict[str, Any] | None, str, str]:
    """Load declarative test auth profile from `.allharness/e2e-auth.json` (never executes project code)."""
    name = str(profile_name or "").strip()
    if not name or len(name) > 64:
        return None, "", "authProfile 必须为 1–64 字符"
    cfg_path = project_root / ".allharness" / "e2e-auth.json"
    if not cfg_path.is_file() or cfg_path.is_symlink():
        return None, "", f"未找到认证配置 '{name}'（请在项目 .allharness/e2e-auth.json 中配置 profiles.{name}）"
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, "", f"读取 .allharness/e2e-auth.json 失败: {type(exc).__name__}"
    profiles = data.get("profiles") if isinstance(data, dict) else None
    if not isinstance(profiles, dict) or not isinstance(profiles.get(name), dict):
        return None, "", f".allharness/e2e-auth.json 中未找到认证配置 '{name}'"
    warn = "" if _check_allharness_gitignored(project_root) else "检测到 .gitignore 未忽略 .allharness/，请确保测试凭据文件不会被提交到 Git。"
    return dict(profiles[name]), warn, ""


def _save_baseline_image(ctx, proj: dict[str, str], rel_path: str, raw: bytes) -> tuple[str, str]:
    target, clean_rel, err = mcp_fs._resolve_safe_path(proj["root"], rel_path, allow_root=False)
    if err or target is None:
        return "", err
    allowed = mcp_observe._allowed_prefixes_for_root(proj["root"])
    if not clean_rel.startswith(allowed):
        return "", f"saveBaseline 仅允许保存到测试产物目录（允许前缀: {', '.join(allowed[:8])}）"
    if getattr(ctx, "token_meta", None):
        if not mcp_fs._claim_coverage(ctx, proj["key"], clean_rel):
            return "", f"CLAIM_REQUIRED: saveBaseline 路径 '{clean_rel}' 不在你当前活跃任务的 scope 内"
    if Path(clean_rel).suffix.lower() not in mcp_observe._IMAGE_EXTS:
        return "", "saveBaseline 仅支持 .png/.jpg/.jpeg/.webp 文件"
    if target.exists() and target.is_symlink():
        return "", "禁止覆盖符号链接文件"
    target.parent.mkdir(parents=True, exist_ok=True)
    mcp_fs._atomic_write_bytes(target, raw)
    return clean_rel, ""


def _poll_until(fn, timeout_ms: int) -> tuple[bool, Any]:
    deadline = time.monotonic() + (timeout_ms / 1000.0)
    last_val: Any = None
    while True:
        try:
            ok, last_val = fn()
            if ok:
                return True, last_val
        except Exception as exc:
            last_val = str(exc)
        if time.monotonic() >= deadline:
            return False, last_val
        time.sleep(0.1)


def exec_page_interact(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Run declarative browser interactions, optional test auth, assertions, and multi-frame screenshots."""
    port, path, err = mcp_observe._target(args)
    if err:
        return {"ok": False, "error": err}

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    if ws_mode not in ("auto", "main", "worktree"):
        ws_mode = "auto"
    proj, err = mcp_fs._resolve_project(
        ctx, args.get("project", ""), write=True, tool="page_interact", allow_shared_root=True, workspace_mode=ws_mode
    )
    if err or proj is None:
        return {"ok": False, "error": err}
    if not getattr(ctx, "is_local", True) or getattr(ctx, "role", "operator") != "operator":
        if not mcp_observe._port_owned_by_project(port, proj.get("root", "")):
            return {"ok": False, "error": "端口进程不属于授权项目或无法验证归属（未检测到该项目的托管服务或监听进程）"}

    steps = args.get("steps")
    if not isinstance(steps, list) or not 1 <= len(steps) <= 40:
        return {"ok": False, "error": "steps 必须为 1–40 个交互步骤对象的数组"}

    width = args.get("width", 1440)
    height = args.get("height", 900)
    if type(width) is not int or not 320 <= width <= 1920 or type(height) is not int or not 320 <= height <= 1200:
        return {"ok": False, "error": "视口范围为宽 320–1920、高 320–1200"}

    wait_until = str(args.get("waitUntil") or "domcontentloaded").strip().lower()
    if wait_until not in ("domcontentloaded", "load", "networkidle"):
        return {"ok": False, "error": "waitUntil 仅支持 domcontentloaded、load 或 networkidle"}

    wait_ms = args.get("waitMs", 600)
    if type(wait_ms) is not int or not 0 <= wait_ms <= 5000:
        return {"ok": False, "error": "waitMs 范围为 0–5000"}

    timeout_ms = args.get("timeoutMs", 15000)
    if type(timeout_ms) is not int or not 3000 <= timeout_ms <= 30000:
        return {"ok": False, "error": "timeoutMs 范围为 3000–30000"}

    color_scheme = args.get("colorScheme")
    if color_scheme is not None:
        color_scheme = str(color_scheme).strip().lower()
        if color_scheme not in ("light", "dark"):
            return {"ok": False, "error": "colorScheme 仅支持 light 或 dark"}

    dpr = args.get("deviceScaleFactor", 1)
    if type(dpr) is not int or dpr not in (1, 2):
        return {"ok": False, "error": "deviceScaleFactor 仅支持 1 或 2"}

    allow_post = bool(args.get("allowSameOriginPost", True))
    continue_on_err = bool(args.get("continueOnError", False))

    proj_root_path = Path(proj["root"]).resolve()
    secret_vals: list[str] = []
    auth_prof: dict[str, Any] | None = None
    auth_warn = ""
    if args.get("authProfile"):
        auth_prof, auth_warn, auth_err = _load_auth_profile(proj_root_path, str(args["authProfile"]))
        if auth_err or auth_prof is None:
            return {"ok": False, "error": auth_err}
        if auth_prof.get("password"):
            secret_vals.append(str(auth_prof["password"]))
        for ck in auth_prof.get("cookies") or []:
            if isinstance(ck, dict) and ck.get("value"):
                secret_vals.append(str(ck["value"]))

    state_file_arg = args.get("storageStateFile") or (auth_prof.get("storageStateFile") if auth_prof else None)
    storage_state_path: Path | None = None
    if state_file_arg:
        storage_state_path, st_err = _resolve_storage_state_path(proj_root_path, str(state_file_arg))
        if st_err:
            return {"ok": False, "error": st_err}

    if auth_prof and auth_prof.get("username") and auth_prof.get("password") and not auth_prof.get("loginPath"):
        return {"ok": False, "error": "authProfile 配置了账密登录时必须显式提供 loginPath"}

    for idx, st in enumerate(steps):
        if not isinstance(st, dict):
            return {"ok": False, "error": f"steps[{idx}] 必须为对象"}
        act = str(st.get("action") or "").strip().lower()
        if act not in _STEP_ACTIONS:
            return {"ok": False, "error": f"steps[{idx}] 不支持的 action: {act!r}"}
        if act == "goto":
            _, _, g_err = mcp_observe._target({"port": port, "path": st.get("path", "/")})
            if g_err:
                return {"ok": False, "error": f"steps[{idx}] goto {g_err}"}
        if act == "press" and not _KEY_RE.match(str(st.get("key") or "")):
            return {"ok": False, "error": f"steps[{idx}] press.key 非法"}
        if act == "upload":
            raw_paths = st.get("paths") or ([st["path"]] if st.get("path") else [])
            if not isinstance(raw_paths, list) or not 1 <= len(raw_paths) <= 5:
                return {"ok": False, "error": f"steps[{idx}] upload 需要 1–5 个相对文件路径"}
            for up in raw_paths:
                up_t, _, up_err = mcp_fs._resolve_safe_path(proj["root"], str(up), allow_root=False)
                if up_err or up_t is None or not up_t.is_file():
                    return {"ok": False, "error": up_err or f"steps[{idx}] upload 文件不存在: {up}"}

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return {"ok": False, "error": "缺少 playwright Python 包；请安装 Playwright 与 Chromium 浏览器"}

    if not mcp_observe._OBSERVE_SEMAPHORE.acquire(timeout=15):
        return {"ok": False, "error": "当前页面观察并发任务已满（最多 4 个），请稍后重试"}

    console: list[str] = []
    failed: list[dict[str, Any]] = []
    blocked: list[dict[str, str]] = []
    blocked_truncated = False
    mutation_blocked_hit = False
    step_results: list[dict[str, Any]] = []
    screenshots_meta: list[dict[str, Any]] = []
    captured_raw: list[tuple[str, bytes, str, str]] = []
    all_assertions_passed = True
    in_auth_step = False
    started = time.perf_counter()

    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True, env=mcp_dev._scrubbed_env())
            try:
                ctx_kwargs: dict[str, Any] = {
                    "viewport": {"width": width, "height": height},
                    "device_scale_factor": dpr,
                }
                if color_scheme:
                    ctx_kwargs["color_scheme"] = color_scheme
                if storage_state_path is not None:
                    ctx_kwargs["storage_state"] = str(storage_state_path)
                context = browser.new_context(**ctx_kwargs)
                context.add_init_script(
                    "window.WebSocket = class { constructor() { throw Error('WebSocket blocked by observer') } }; "
                    "navigator.sendBeacon = () => false"
                )
                if auth_prof and isinstance(auth_prof.get("localStorage"), dict):
                    ls_json = json.dumps({str(k): str(v) for k, v in auth_prof["localStorage"].items()})
                    context.add_init_script(
                        "(() => { if (sessionStorage.getItem('__ah_ls_seeded')) return; "
                        f"const d = {ls_json}; for (const [k, v] of Object.entries(d)) localStorage.setItem(k, v); "
                        "sessionStorage.setItem('__ah_ls_seeded', '1'); })();"
                    )
                if auth_prof and isinstance(auth_prof.get("cookies"), list):
                    c_items = []
                    for ck in auth_prof["cookies"][:30]:
                        if not isinstance(ck, dict) or not ck.get("name") or ck.get("value") is None:
                            continue
                        c_obj: dict[str, Any] = {"name": str(ck["name"]), "value": str(ck["value"])}
                        if ck.get("domain"):
                            c_obj["domain"] = str(ck["domain"])
                            c_obj["path"] = str(ck.get("path") or "/")
                        else:
                            c_obj["url"] = f"http://127.0.0.1:{port}{ck.get('path') or '/'}"
                        for opt_k in ("secure", "httpOnly"):
                            if opt_k in ck:
                                c_obj[opt_k] = bool(ck[opt_k])
                        if ck.get("sameSite") in ("Strict", "Lax", "None"):
                            c_obj["sameSite"] = ck["sameSite"]
                        c_items.append(c_obj)
                    if c_items:
                        context.add_cookies(c_items)

                def route_request(route):
                    nonlocal blocked_truncated, mutation_blocked_hit
                    req = route.request
                    tgt = urlsplit(req.url)
                    if tgt.scheme in ("data", "blob", "about"):
                        route.continue_()
                        return
                    same_origin = tgt.scheme == "http" and tgt.hostname in ("127.0.0.1", "localhost") and tgt.port == port
                    method_ok = req.method in ("GET", "HEAD") or (
                        (allow_post or in_auth_step) and req.method in ("POST", "PUT", "PATCH", "DELETE")
                    )
                    if same_origin and method_ok:
                        route.continue_()
                    else:
                        reason = "cross_origin" if not same_origin else "mutation_blocked"
                        if reason == "mutation_blocked":
                            mutation_blocked_hit = True
                        if len(blocked) < 20:
                            blocked.append({
                                "url": mcp_observe._public_url(req.url),
                                "method": req.method,
                                "reason": reason,
                                "resourceType": req.resource_type,
                            })
                        else:
                            blocked_truncated = True
                        route.abort()

                context.route("**/*", route_request)
                page = context.new_page()
                page.on(
                    "console",
                    lambda msg: console.append(_redact(msg.text[:mcp_observe._TEXT_LIMIT], secret_vals))
                    if msg.type == "error" and "WebSocket blocked by observer" not in (msg.text or "") and len(console) < 20
                    else None,
                )
                page.on(
                    "pageerror",
                    lambda exc: console.append(_redact(str(exc)[:mcp_observe._TEXT_LIMIT], secret_vals))
                    if "WebSocket blocked by observer" not in str(exc) and len(console) < 20
                    else None,
                )
                page.on(
                    "response",
                    lambda res: failed.append({"url": mcp_observe._public_url(res.url), "status": res.status})
                    if res.status >= 400 and len(failed) < 20
                    else None,
                )

                def _capture(label: str, *, full_page: bool = False, elem_sel: str = "", quality: int = 70, save_rel: str = "") -> None:
                    if len(captured_raw) >= 4:
                        raise ValueError("单次最多采集 4 张截图")
                    fmt = "png" if save_rel.lower().endswith(".png") else "jpeg"
                    shot_kw: dict[str, Any] = {"type": fmt, "animations": "disabled", "timeout": 10000}
                    if fmt == "jpeg":
                        shot_kw["quality"] = max(30, min(90, int(quality)))
                    try:
                        page.add_style_tag(content=_MASK_PWD_CSS)
                    except Exception:
                        pass
                    try:
                        if elem_sel:
                            loc = page.locator(elem_sel).first
                            if loc.count() == 0:
                                raise ValueError(f"elementSelector 未匹配到元素: {elem_sel}")
                            raw_bytes = loc.screenshot(**shot_kw)
                        else:
                            raw_bytes = page.screenshot(full_page=full_page, **shot_kw)
                    finally:
                        try:
                            page.evaluate("() => document.querySelectorAll('style').forEach(s => { if (s.textContent.includes('blur(8px)')) s.remove(); })")
                        except Exception:
                            pass
                    saved_path = ""
                    if save_rel:
                        saved_path, save_err = _save_baseline_image(ctx, proj, save_rel, raw_bytes)
                        if save_err:
                            raise ValueError(save_err)
                    mime = "image/png" if fmt == "png" else "image/jpeg"
                    captured_raw.append((label, raw_bytes, mime, saved_path))

                if auth_prof and auth_prof.get("username") and auth_prof.get("password") and auth_prof.get("loginPath"):
                    in_auth_step = True
                    try:
                        login_path = str(auth_prof["loginPath"])
                        login_url = f"http://127.0.0.1:{port}{login_path}"
                        page.goto(login_url, wait_until="domcontentloaded", timeout=timeout_ms)
                        u_sel = str(auth_prof.get("usernameSelector") or "input[type='text']")
                        p_sel = str(auth_prof.get("passwordSelector") or "input[type='password']")
                        s_sel = str(auth_prof.get("submitSelector") or "button[type='submit']")
                        page.locator(u_sel).first.fill(str(auth_prof["username"]), timeout=min(timeout_ms, 8000))
                        page.locator(p_sel).first.fill(str(auth_prof["password"]), timeout=min(timeout_ms, 8000))
                        page.locator(s_sel).first.click(timeout=min(timeout_ms, 8000))
                        login_ok = True
                        if auth_prof.get("waitForSelector"):
                            try:
                                page.wait_for_selector(str(auth_prof["waitForSelector"]), timeout=min(timeout_ms, 10000))
                            except Exception:
                                login_ok = False
                        else:
                            w_ms = max(200, min(int(auth_prof.get("waitAfterMs") or 800), 5000))
                            page.wait_for_timeout(w_ms)
                            if (page.url or "").endswith(login_path):
                                login_ok = False
                        if not login_ok:
                            _capture("login-failed", quality=60)
                            fit_b, fit_m, _ = mcp_observe._fit_image_bytes(captured_raw[0][1], captured_raw[0][2], max_bytes=mcp_observe._SCREENSHOT_LIMIT, quality=60)
                            return {
                                "ok": False,
                                "loginFailed": True,
                                "error": "测试账号登录验证失败（未跳转离开登录页或未出现目标元素），已中止后续交互步骤",
                                "_images": [{"data": base64.b64encode(fit_b).decode("ascii"), "mimeType": fit_m}] if fit_b else [],
                            }
                    finally:
                        in_auth_step = False

                if not (auth_prof and not args.get("path")):
                    page.goto(f"http://127.0.0.1:{port}{path}", wait_until=wait_until, timeout=timeout_ms)
                if args.get("waitForSelector"):
                    page.wait_for_selector(str(args["waitForSelector"]), timeout=min(timeout_ms, 10000))
                if wait_ms > 0:
                    page.wait_for_timeout(wait_ms)

                for idx, st in enumerate(steps):
                    act = str(st.get("action") or "").strip().lower()
                    t_st = time.perf_counter()
                    entry: dict[str, Any] = {"index": idx, "action": act, "ok": True}
                    step_to = max(100, min(int(st.get("timeoutMs") or 5000), 15000))
                    try:
                        if act == "goto":
                            page.goto(f"http://127.0.0.1:{port}{st.get('path', '/')}", wait_until=wait_until, timeout=timeout_ms)
                        elif act == "click":
                            page.locator(str(st.get("selector") or "")).first.click(timeout=step_to)
                        elif act == "dblclick":
                            page.locator(str(st.get("selector") or "")).first.dblclick(timeout=step_to)
                        elif act == "hover":
                            page.locator(str(st.get("selector") or "")).first.hover(timeout=step_to)
                        elif act == "fill":
                            raw_v = st.get("value")
                            val = ("" if raw_v is None else str(raw_v))[:1000]
                            page.locator(str(st.get("selector") or "")).first.fill(val, timeout=step_to)
                        elif act == "type":
                            raw_v = st.get("value")
                            val = ("" if raw_v is None else str(raw_v))[:1000]
                            delay = max(0, min(int(st.get("delay") or 20), 200))
                            page.locator(str(st.get("selector") or "")).first.type(val, delay=delay, timeout=step_to)
                        elif act == "press":
                            key = str(st.get("key") or "")
                            if is_blocked_key_combo(key):
                                raise ValueError(f"blocked_os_key_combo: {normalize_key_combo(key)}")
                            if st.get("selector"):
                                page.locator(str(st["selector"])).first.press(key, timeout=step_to)
                            else:
                                page.keyboard.press(key)
                        elif act == "select":
                            raw_v = st.get("value")
                            val = "" if raw_v is None else str(raw_v)
                            page.locator(str(st.get("selector") or "")).first.select_option(val, timeout=step_to)
                        elif act == "check":
                            page.locator(str(st.get("selector") or "")).first.check(timeout=step_to)
                        elif act == "uncheck":
                            page.locator(str(st.get("selector") or "")).first.uncheck(timeout=step_to)
                        elif act == "upload":
                            raw_paths = st.get("paths") or ([st["path"]] if st.get("path") else [])
                            abs_files = [str(mcp_fs._resolve_safe_path(proj["root"], str(p), allow_root=False)[0]) for p in raw_paths]
                            page.locator(str(st.get("selector") or "")).first.set_input_files(abs_files, timeout=step_to)
                        elif act == "wait_selector":
                            page.wait_for_selector(str(st.get("selector") or ""), timeout=step_to)
                        elif act == "wait_ms":
                            page.wait_for_timeout(max(0, min(int(st.get("ms") or 300), 5000)))
                        elif act == "scroll":
                            sy = max(0, min(int(st.get("y") or 0), 20000))
                            if st.get("selector"):
                                page.locator(str(st["selector"])).first.evaluate("(e, y) => { e.scrollTop = y; }", sy)
                            else:
                                page.evaluate("y => window.scrollTo(0, y)", sy)
                        elif act == "set_viewport":
                            nw = max(320, min(int(st.get("width") or width), 1920))
                            nh = max(320, min(int(st.get("height") or height), 1200))
                            page.set_viewport_size({"width": nw, "height": nh})
                        elif act == "set_color_scheme":
                            cs = str(st.get("colorScheme") or "light").strip().lower()
                            if cs not in ("light", "dark"):
                                raise ValueError("colorScheme 仅支持 light 或 dark")
                            page.emulate_media(color_scheme=cs)
                        elif act == "assert_text":
                            sel = str(st.get("selector") or "body")
                            def _chk_txt():
                                txt = page.locator(sel).first.inner_text(timeout=800)
                                ok_c = True
                                if st.get("contains") is not None and str(st["contains"]) not in txt:
                                    ok_c = False
                                if st.get("notContains") is not None and str(st["notContains"]) in txt:
                                    ok_c = False
                                return ok_c, txt
                            passed, last_txt = _poll_until(_chk_txt, step_to)
                            entry["passed"] = passed
                            if not passed:
                                all_assertions_passed = False
                                entry["ok"] = False
                                entry["detail"] = _redact(f"文本断言未匹配 ({sel}): {str(last_txt)[:160]}", secret_vals)
                        elif act == "assert_visible":
                            sel = str(st.get("selector") or "")
                            passed, _ = _poll_until(lambda: (bool(page.locator(sel).first.is_visible()), None), step_to)
                            entry["passed"] = passed
                            if not passed:
                                all_assertions_passed = False
                                entry["ok"] = False
                                entry["detail"] = f"元素不可见或不存在: {sel}"
                        elif act == "assert_value":
                            sel = str(st.get("selector") or "")
                            raw_v = st.get("value")
                            exp = "" if raw_v is None else str(raw_v)
                            passed, got = _poll_until(lambda: ((v := page.locator(sel).first.input_value(timeout=800)) == exp, v), step_to)
                            entry["passed"] = passed
                            if not passed:
                                all_assertions_passed = False
                                entry["ok"] = False
                                entry["detail"] = _redact(f"输入值不匹配 ({sel}): 期望={exp!r} 实际={str(got)[:100]!r}", secret_vals)
                        elif act == "assert_count":
                            sel = str(st.get("selector") or "")
                            def _chk_cnt():
                                c = page.locator(sel).count()
                                ok_c = True
                                if st.get("equals") is not None and c != int(st["equals"]):
                                    ok_c = False
                                if st.get("min") is not None and c < int(st["min"]):
                                    ok_c = False
                                if st.get("max") is not None and c > int(st["max"]):
                                    ok_c = False
                                return ok_c, c
                            passed, got_cnt = _poll_until(_chk_cnt, step_to)
                            entry["passed"] = passed
                            entry["count"] = got_cnt
                            if not passed:
                                all_assertions_passed = False
                                entry["ok"] = False
                                entry["detail"] = f"元素数量断言失败 ({sel}): count={got_cnt}"
                        elif act == "assert_url":
                            def _chk_url():
                                u = page.url or ""
                                ok_u = True
                                if st.get("contains") is not None and str(st["contains"]) not in u:
                                    ok_u = False
                                if st.get("notContains") is not None and str(st["notContains"]) in u:
                                    ok_u = False
                                return ok_u, u
                            passed, got_u = _poll_until(_chk_url, step_to)
                            entry["passed"] = passed
                            if not passed:
                                all_assertions_passed = False
                                entry["ok"] = False
                                entry["detail"] = f"URL 断言未匹配: {mcp_observe._public_url(str(got_u))}"
                        elif act == "assert_no_console_error":
                            passed = len(console) == 0
                            entry["passed"] = passed
                            if not passed:
                                all_assertions_passed = False
                                entry["ok"] = False
                                entry["detail"] = f"检测到 {len(console)} 条控制台错误"
                        elif act == "assert_no_horizontal_overflow":
                            h = page.evaluate(mcp_observe._PAGE_HEALTH_JS)
                            passed = h["documentWidth"] <= h["viewportWidth"]
                            entry["passed"] = passed
                            if not passed:
                                all_assertions_passed = False
                                entry["ok"] = False
                                entry["detail"] = f"存在横向溢出: documentWidth={h['documentWidth']} > viewportWidth={h['viewportWidth']}"
                        elif act == "inspect":
                            sels = [str(s) for s in (st.get("selectors") or [])[:12] if isinstance(s, str) and s]
                            elems = page.evaluate(mcp_observe._INSPECT_JS, sels)
                            for el in elems:
                                if "text" in el:
                                    el["text"] = _redact(el["text"], secret_vals)
                            entry["elements"] = elems
                        elif act == "screenshot":
                            lbl = str(st.get("label") or f"step-{idx}")[:60]
                            _capture(
                                lbl,
                                full_page=bool(st.get("fullPage", False)),
                                elem_sel=str(st.get("elementSelector") or ""),
                                quality=int(st.get("quality") or 70),
                                save_rel=str(st.get("saveBaseline") or ""),
                            )
                    except Exception as exc:
                        entry["ok"] = False
                        entry["detail"] = _redact(f"{type(exc).__name__}: {str(exc)[:220]}", secret_vals)
                    entry["durationMs"] = round((time.perf_counter() - t_st) * 1000.0, 1)
                    step_results.append(entry)
                    if not entry["ok"] and not continue_on_err:
                        break

                if not captured_raw:
                    _capture("final", full_page=False, quality=65)

                health = page.evaluate(mcp_observe._PAGE_HEALTH_JS)
                per_img_limit = mcp_observe._SCREENSHOT_LIMIT if len(captured_raw) <= 1 else 512 * 1024
                images_payload: list[dict[str, str]] = []
                for lbl, raw_b, mime, saved_p in captured_raw:
                    fit_b, fit_mime, meta = mcp_observe._fit_image_bytes(raw_b, mime, max_bytes=per_img_limit, quality=70)
                    if fit_b:
                        images_payload.append({"data": base64.b64encode(fit_b).decode("ascii"), "mimeType": fit_mime})
                        s_info: dict[str, Any] = {
                            "label": lbl,
                            "bytes": len(fit_b),
                            "compressed": bool(meta.get("compressed")),
                        }
                        if saved_p:
                            s_info["savedPath"] = saved_p
                        screenshots_meta.append(s_info)

                final_parsed = urlsplit(page.url or f"http://127.0.0.1:{port}{path}")
                final_pub = f"{final_parsed.path or '/'}{'#' + final_parsed.fragment if final_parsed.fragment else ''}"
                overall_ok = all(r["ok"] for r in step_results) and all_assertions_passed
                dur = round((time.perf_counter() - started) * 1000)
                mcp_observe._safe_step(ctx, "page_interact", f"交互调试 {path}", target=f":{port}{path}", status="ok" if overall_ok else "err", duration_ms=float(dur), detail=f"steps={len(step_results)} shots={len(images_payload)}")
                mcp_fs._audit(ctx, "page_interact", proj["key"], path, "write", overall_ok, f"steps={len(step_results)}")
                res_obj: dict[str, Any] = {
                    "ok": overall_ok,
                    "project": proj["key"],
                    "finalUrl": final_pub,
                    "allAssertionsPassed": all_assertions_passed,
                    "durationMs": dur,
                    "horizontalOverflow": health["documentWidth"] > health["viewportWidth"],
                    "documentWidth": health["documentWidth"],
                    "documentHeight": health["documentHeight"],
                    "brokenImages": health["brokenImages"],
                    "steps": step_results,
                    "screenshots": screenshots_meta,
                    "consoleErrors": console,
                    "httpErrors": failed,
                    "blockedRequests": blocked,
                    "blockedTruncated": blocked_truncated,
                    "_images": images_payload,
                }
                if auth_warn:
                    res_obj["authSecurityWarning"] = auth_warn
                if mutation_blocked_hit:
                    res_obj["hint"] = "检测到同源写请求被拦截，页面数据可能为空或不完整；请传 allowSameOriginPost=true。"
                return res_obj
            finally:
                browser.close()
    except Exception as exc:
        return {"ok": False, "error": _redact(f"交互调试失败: {type(exc).__name__}: {str(exc)[:280]}", secret_vals)}
    finally:
        mcp_observe._OBSERVE_SEMAPHORE.release()


def _load_artifact_bytes(args: dict[str, Any], ctx, rel_path: str, tool: str) -> tuple[dict | None, bytes, str, str]:
    proj, target, clean_rel, err = mcp_observe._resolve_artifact_target(args, ctx, rel_path, tool)
    if err or proj is None or target is None:
        return proj, b"", "", err
    allowed = mcp_observe._allowed_prefixes_for_root(proj.get("root", ""))
    if not clean_rel.startswith(allowed) or not target.is_file() or target.is_symlink():
        return proj, b"", "", f"仅允许读取测试产物目录中的图片: {clean_rel or rel_path}（允许前缀: {', '.join(allowed[:8])}）"
    if target.stat().st_size > mcp_observe._MAX_SOURCE_IMAGE_BYTES:
        return proj, b"", "", "源图片超过 10MB 上限"
    raw = target.read_bytes()
    mime = _detect_image_mime(raw)
    if not mime or Path(clean_rel).suffix.lower() not in mcp_observe._IMAGE_EXTS:
        return proj, b"", "", "仅支持 PNG、JPEG、WebP 图片"
    return proj, raw, mime, ""


def exec_visual_diff(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Compare a baseline artifact image against another artifact image or a lossless live PNG."""
    baseline_rel = str(args.get("baselinePath") or "").strip()
    if not baseline_rel:
        return {"ok": False, "error": "请提供 baselinePath"}
    cand_rel = str(args.get("candidatePath") or "").strip()
    has_port = args.get("port") is not None
    if bool(cand_rel) == bool(has_port):
        return {"ok": False, "error": "candidatePath 与 port 二选一，不能同时提供或同时省略"}

    threshold = args.get("threshold", 16)
    if type(threshold) is not int or not 0 <= threshold <= 255:
        return {"ok": False, "error": "threshold 范围为 0–255"}
    max_diff_pct = float(args.get("maxDiffPercent", 1.0))
    if not 0.0 <= max_diff_pct <= 100.0:
        return {"ok": False, "error": "maxDiffPercent 范围为 0–100"}
    max_diff_pixels = args.get("maxDiffPixels")
    if max_diff_pixels is not None and (type(max_diff_pixels) is not int or max_diff_pixels < 0):
        return {"ok": False, "error": "maxDiffPixels 必须为非负整数"}
    include_sources = bool(args.get("includeSourceImages", False))
    allow_size_mismatch = bool(args.get("allowSizeMismatch", False))
    anti_alias = bool(args.get("antiAlias", False))
    ignore_areas = args.get("ignoreAreas") or []

    try:
        from PIL import Image, ImageChops, ImageDraw, ImageFilter
    except ImportError:
        return {"ok": False, "error": "缺少 Pillow (PIL) 包，无法执行像素级视觉对比"}

    proj, base_raw, base_mime, b_err = _load_artifact_bytes(args, ctx, baseline_rel, "visual_diff")
    if b_err or proj is None:
        return {"ok": False, "error": b_err}

    cand_source = ""
    if cand_rel:
        _, cand_raw, cand_mime, c_err = _load_artifact_bytes(args, ctx, cand_rel, "visual_diff")
        if c_err:
            return {"ok": False, "error": c_err}
        cand_source = cand_rel
    else:
        obs_args = {
            k: args[k]
            for k in ("project", "port", "path", "width", "height", "fullPage", "elementSelector", "colorScheme", "waitForSelector", "waitMs", "waitUntil")
            if k in args and args[k] is not None
        }
        obs_args["imageFormat"] = "png"
        obs_res = mcp_observe.exec_page_observe(obs_args, ctx)
        if not obs_res.get("ok") or not obs_res.get("_image"):
            return {"ok": False, "error": obs_res.get("error") or "实时页面截图失败"}
        cand_raw = base64.b64decode(obs_res["_image"])
        cand_mime = str(obs_res.get("_imageMime") or "image/png")
        cand_source = str(obs_res.get("finalUrl") or obs_res.get("url") or f":{args.get('port')}")

    with Image.open(io.BytesIO(base_raw)) as b_img_raw, Image.open(io.BytesIO(cand_raw)) as c_img_raw:
        max_pixels = 25_000_000
        if (b_img_raw.width * b_img_raw.height) > max_pixels or (c_img_raw.width * c_img_raw.height) > max_pixels:
            return {"ok": False, "error": f"图片像素超过安全上限 ({max_pixels} pixels)"}
        b_rgb = b_img_raw.convert("RGB")
        c_rgb = c_img_raw.convert("RGB")
        b_size = {"width": b_rgb.width, "height": b_rgb.height}
        c_size = {"width": c_rgb.width, "height": c_rgb.height}
        size_mismatch = (b_rgb.size != c_rgb.size)
        cw = max(b_rgb.width, c_rgb.width)
        ch = max(b_rgb.height, c_rgb.height)
        if size_mismatch:
            b_canvas = Image.new("RGB", (cw, ch), (255, 255, 255))
            b_canvas.paste(b_rgb, (0, 0))
            c_canvas = Image.new("RGB", (cw, ch), (255, 255, 255))
            c_canvas.paste(c_rgb, (0, 0))
            b_rgb, c_rgb = b_canvas, c_canvas

        b_cmp = b_rgb.filter(ImageFilter.BoxBlur(1)) if anti_alias else b_rgb
        c_cmp = c_rgb.filter(ImageFilter.BoxBlur(1)) if anti_alias else c_rgb
        diff_rgb = ImageChops.difference(b_cmp, c_cmp)
        r_ch, g_ch, b_ch = diff_rgb.split()
        max_ch = ImageChops.lighter(ImageChops.lighter(r_ch, g_ch), b_ch)
        mask = max_ch.point(lambda p: 255 if p > threshold else 0)
        if isinstance(ignore_areas, list) and ignore_areas:
            m_draw = ImageDraw.Draw(mask)
            for area in ignore_areas[:20]:
                if isinstance(area, dict):
                    ax = max(0, int(area.get("x") or 0))
                    ay = max(0, int(area.get("y") or 0))
                    aw = max(0, int(area.get("width") or 0))
                    ah = max(0, int(area.get("height") or 0))
                    if aw > 0 and ah > 0:
                        m_draw.rectangle((ax, ay, ax + aw, ay + ah), fill=0)

        bbox_raw = mask.getbbox()
        hist = mask.histogram()
        diff_pixels = int(hist[255]) if len(hist) > 255 else 0
        total_pixels = cw * ch
        diff_pct = round((diff_pixels / float(total_pixels)) * 100.0, 4) if total_pixels else 0.0

        fail_reason = ""
        if size_mismatch and not allow_size_mismatch:
            passed = False
            fail_reason = "size_mismatch"
        elif max_diff_pixels is not None and diff_pixels > max_diff_pixels:
            passed = False
            fail_reason = "max_diff_pixels_exceeded"
        elif diff_pct > max_diff_pct:
            passed = False
            fail_reason = "max_diff_percent_exceeded"
        else:
            passed = True

        dimmed = Image.blend(c_rgb, Image.new("RGB", (cw, ch), (15, 23, 42)), 0.55)
        highlight = Image.new("RGB", (cw, ch), (255, 40, 120))
        overlay = Image.composite(highlight, dimmed, mask)
        if bbox_raw is not None:
            draw = ImageDraw.Draw(overlay)
            draw.rectangle(bbox_raw, outline=(34, 211, 238), width=2)
        buf = io.BytesIO()
        overlay.save(buf, format="PNG")
        overlay_raw = buf.getvalue()

    img_limit = 450 * 1024 if include_sources else mcp_observe._SCREENSHOT_LIMIT
    ov_bytes, ov_mime, _ = mcp_observe._fit_image_bytes(overlay_raw, "image/png", max_bytes=img_limit, quality=75)
    images_out: list[dict[str, str]] = []
    if include_sources:
        b_fit, b_fit_m, _ = mcp_observe._fit_image_bytes(base_raw, base_mime, max_bytes=img_limit, quality=70)
        c_fit, c_fit_m, _ = mcp_observe._fit_image_bytes(cand_raw, cand_mime, max_bytes=img_limit, quality=70)
        if b_fit:
            images_out.append({"data": base64.b64encode(b_fit).decode("ascii"), "mimeType": b_fit_m})
        if c_fit:
            images_out.append({"data": base64.b64encode(c_fit).decode("ascii"), "mimeType": c_fit_m})
    if ov_bytes:
        images_out.append({"data": base64.b64encode(ov_bytes).decode("ascii"), "mimeType": ov_mime})

    bbox_dict = None
    if bbox_raw is not None:
        bbox_dict = {"x": bbox_raw[0], "y": bbox_raw[1], "width": bbox_raw[2] - bbox_raw[0], "height": bbox_raw[3] - bbox_raw[1]}

    mcp_observe._safe_step(ctx, "visual_diff", f"视觉基线对比 ({diff_pct}%)", target=baseline_rel, status="ok" if passed else "err")
    mcp_fs._audit(ctx, "visual_diff", proj["key"], baseline_rel, "read", True, f"diff={diff_pct}%")
    res_obj: dict[str, Any] = {
        "ok": True,
        "project": proj["key"],
        "baselinePath": baseline_rel,
        "candidateSource": cand_source,
        "baselineSize": b_size,
        "candidateSize": c_size,
        "sizeMismatch": size_mismatch,
        "threshold": threshold,
        "diffPixels": diff_pixels,
        "totalPixels": total_pixels,
        "diffPercent": diff_pct,
        "maxDiffPercent": max_diff_pct,
        "passed": passed,
        "diffBoundingBox": bbox_dict,
        "_images": images_out,
    }
    if fail_reason:
        res_obj["failReason"] = fail_reason
    return res_obj


def exec_e2e_diagnose(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Bundle newest Playwright error contexts and compressed failure screenshots in one call."""
    listed = mcp_observe.exec_artifact_list({
        "project": args.get("project", ""),
        "workspace": args.get("workspace", "auto"),
        "limit": 80,
    }, ctx)
    if not listed.get("ok"):
        return listed

    flt = str(args.get("filter") or "").strip().lower()
    max_imgs = max(1, min(int(args.get("maxImages") or 2), 4))
    max_ctxs = max(1, min(int(args.get("maxContexts") or 2), 3))
    items = [it for it in (listed.get("items") or []) if not flt or flt in str(it.get("path") or "").lower()]

    contexts: list[dict[str, Any]] = []
    for it in [x for x in items if x.get("kind") == "context"][:max_ctxs]:
        ctx_args = {**args, "workspace": it.get("source") or args.get("workspace", "auto")}
        _, target, clean_rel, err = mcp_observe._resolve_artifact_target(ctx_args, ctx, str(it["path"]), "e2e_diagnose")
        if err or target is None or not target.is_file() or target.is_symlink():
            continue
        raw_txt = target.read_text(encoding="utf-8", errors="replace")
        contexts.append({
            "path": clean_rel,
            "source": it.get("source", "main"),
            "truncated": len(raw_txt) > 8000,
            "content": mcp_dev.redact_secrets_text(raw_txt[:8000]),
        })

    screenshots: list[dict[str, Any]] = []
    images_out: list[dict[str, str]] = []
    for it in [x for x in items if x.get("kind") == "image"][:max_imgs]:
        img_args = {**args, "workspace": it.get("source") or args.get("workspace", "auto")}
        _, raw, mime, err = _load_artifact_bytes(img_args, ctx, str(it["path"]), "e2e_diagnose")
        if err or not raw:
            continue
        fit_b, fit_mime, meta = mcp_observe._fit_image_bytes(raw, mime, max_bytes=450 * 1024, quality=70)
        if not fit_b:
            continue
        images_out.append({"data": base64.b64encode(fit_b).decode("ascii"), "mimeType": fit_mime})
        screenshots.append({
            "path": it["path"],
            "source": it.get("source", "main"),
            "bytes": len(fit_b),
            "originalBytes": meta.get("originalBytes", len(raw)),
            "compressed": bool(meta.get("compressed")),
        })

    return {
        "ok": True,
        "project": listed["project"],
        "summary": {
            "totalMatched": len(items),
            "contextsIncluded": len(contexts),
            "screenshotsIncluded": len(screenshots),
        },
        "contexts": contexts,
        "screenshots": screenshots,
        "_images": images_out,
    }


def exec_project_image_read(args: dict[str, Any], ctx) -> dict[str, Any]:
    """Read a safe project image asset (PNG/JPEG/WebP) as a native MCP image block."""
    rel = str(args.get("path") or "").strip()
    if not rel:
        return {"ok": False, "error": "请提供图片相对路径"}
    max_width = args.get("maxWidth", 0)
    if max_width not in (0, None):
        if type(max_width) is not int or not 320 <= max_width <= 1920:
            return {"ok": False, "error": "maxWidth 范围为 320–1920"}
    else:
        max_width = 0
    quality = args.get("quality", 75)
    if type(quality) is not int or not 30 <= quality <= 90:
        return {"ok": False, "error": "quality 范围为 30–90"}

    ws_mode = str(args.get("workspace") or "auto").strip().lower()
    if ws_mode not in ("auto", "main", "worktree"):
        ws_mode = "auto"
    proj, err = mcp_fs._resolve_project(ctx, args.get("project", ""), write=False, tool="project_image_read", rel_path=rel, workspace_mode=ws_mode)
    if err or proj is None:
        return {"ok": False, "error": err}
    target, clean_rel, err = mcp_fs._resolve_safe_path(proj["root"], rel, allow_root=False)
    if err or target is None:
        return {"ok": False, "error": err}
    if not target.is_file() or target.is_symlink():
        return {"ok": False, "error": f"图片文件不存在或为符号链接: {clean_rel}"}
    if target.stat().st_size > mcp_observe._MAX_SOURCE_IMAGE_BYTES:
        return {"ok": False, "error": "源图片超过 10MB 上限"}
    raw = target.read_bytes()
    mime = _detect_image_mime(raw)
    if not mime or Path(clean_rel).suffix.lower() not in mcp_observe._IMAGE_EXTS:
        return {"ok": False, "error": "仅支持 PNG、JPEG、WebP 图片文件"}

    out_b, out_mime, meta = mcp_observe._fit_image_bytes(
        raw, mime, max_bytes=mcp_observe._SCREENSHOT_LIMIT, max_width=max_width, quality=quality
    )
    if not out_b:
        return {"ok": False, "error": meta.get("error") or "图片超过 1MB"}

    mcp_observe._safe_step(ctx, "project_image_read", "读取项目图片资源", target=clean_rel, detail=f"bytes={len(out_b)}")
    mcp_fs._audit(ctx, "project_image_read", proj["key"], clean_rel, "read", True)
    res: dict[str, Any] = {
        "ok": True,
        "project": proj["key"],
        "path": clean_rel,
        "bytes": len(out_b),
        "originalBytes": meta.get("originalBytes", len(raw)),
        "compressed": bool(meta.get("compressed")),
        "_imageMime": out_mime,
        "_image": base64.b64encode(out_b).decode("ascii"),
    }
    if "width" in meta:
        res["width"] = meta["width"]
        res["height"] = meta["height"]
    return res


def build_observe_tools(Tool, R, W, _schema, _str, _int, _bool, _arr, _ann) -> list[Any]:
    """Return all visual/browser observation & artifact MCP Tool definitions."""
    return [
        Tool("page_observe", "Observe Local Page Layout", "fs",
             "Render an isolated local page and return a JPEG/PNG screenshot, DOM computed styles, overflow, broken images, console and HTTP errors.",
             _schema({
                 "project": _str(max_len=80), "port": _int(minimum=1, maximum=65535),
                 "path": _str(max_len=1000), "width": _int(minimum=320, maximum=1920),
                 "height": _int(minimum=320, maximum=1200),
                 "selectors": _arr(_str(min_len=1, max_len=180), max_items=12),
                 "waitUntil": _str(enum=["domcontentloaded", "load", "networkidle"]),
                 "waitForSelector": _str(min_len=1, max_len=180),
                 "waitMs": _int(minimum=0, maximum=5000),
                 "timeoutMs": _int(minimum=3000, maximum=30000),
                 "fullPage": _bool(),
                 "elementSelector": _str(min_len=1, max_len=180),
                 "colorScheme": _str(enum=["light", "dark"]),
                 "deviceScaleFactor": _int(minimum=1, maximum=2),
                 "imageFormat": _str(enum=["jpeg", "png", "webp", "auto"]),
                 "quality": _int(minimum=30, maximum=90),
                 "scrollY": _int(minimum=0, maximum=20000),
                 "includeWarnings": _bool(),
             }),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_observe.exec_page_observe(a, c)), not bool(r.get("ok"))))),
        Tool("page_interact", "Interactive Page Debug & Test Auth", "fs",
             "Execute declarative browser steps (click, dblclick, fill, type, press, select, check/uncheck, upload, scroll, set_viewport, set_color_scheme, retry assertions, inspect, screenshot/saveBaseline) with optional authProfile/storageStateFile.",
             _schema({
                 "project": _str(max_len=80), "port": _int(minimum=1, maximum=65535),
                 "path": _str(max_len=1000), "width": _int(minimum=320, maximum=1920),
                 "height": _int(minimum=320, maximum=1200),
                 "waitUntil": _str(enum=["domcontentloaded", "load", "networkidle"]),
                 "waitForSelector": _str(min_len=1, max_len=180),
                 "waitMs": _int(minimum=0, maximum=5000),
                 "timeoutMs": _int(minimum=3000, maximum=30000),
                 "colorScheme": _str(enum=["light", "dark"]),
                 "deviceScaleFactor": _int(minimum=1, maximum=2),
                 "authProfile": _str(min_len=1, max_len=64),
                 "storageStateFile": _str(min_len=1, max_len=160),
                 "allowSameOriginPost": _bool(),
                 "continueOnError": _bool(),
                 "workspace": _str(enum=["auto", "main", "worktree"]),
                 "steps": _arr({"type": "object"}, min_items=1, max_items=40),
             }, "steps"),
             W, _ann(idempotent=False), ("custom", lambda a, c: ((r := exec_page_interact(a, c)), not bool(r.get("ok"))))),
        Tool("visual_diff", "Visual Regression Pixel Diff", "fs",
             "Compare a baseline screenshot artifact against a candidate screenshot or lossless live PNG page, returning diffPercent, boundingBox, and a highlighted diff overlay image.",
             _schema({
                 "project": _str(max_len=80),
                 "baselinePath": _str(min_len=1, max_len=300),
                 "candidatePath": _str(min_len=1, max_len=300),
                 "port": _int(minimum=1, maximum=65535),
                 "path": _str(max_len=1000),
                 "width": _int(minimum=320, maximum=1920),
                 "height": _int(minimum=320, maximum=1200),
                 "fullPage": _bool(),
                 "elementSelector": _str(min_len=1, max_len=180),
                 "colorScheme": _str(enum=["light", "dark"]),
                 "waitForSelector": _str(min_len=1, max_len=180),
                 "waitMs": _int(minimum=0, maximum=5000),
                 "waitUntil": _str(enum=["domcontentloaded", "load", "networkidle"]),
                 "threshold": _int(minimum=0, maximum=255),
                 "maxDiffPercent": {"type": "number", "minimum": 0, "maximum": 100},
                 "maxDiffPixels": _int(minimum=0),
                 "allowSizeMismatch": _bool(),
                 "antiAlias": _bool(),
                 "ignoreAreas": _arr({"type": "object"}, max_items=20),
                 "includeSourceImages": _bool(),
                 "workspace": _str(enum=["auto", "main", "worktree"]),
             }, "baselinePath"),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := exec_visual_diff(a, c)), not bool(r.get("ok"))))),
        Tool("e2e_diagnose", "Bundle E2E Failure Context & Screenshots", "fs",
             "Collect latest Playwright error-context.md and compressed failure screenshots as MCP image blocks in a single call.",
             _schema({
                 "project": _str(max_len=80),
                 "workspace": _str(enum=["auto", "main", "worktree"]),
                 "filter": _str(max_len=120),
                 "maxImages": _int(minimum=1, maximum=4),
                 "maxContexts": _int(minimum=1, maximum=3),
             }),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := exec_e2e_diagnose(a, c)), not bool(r.get("ok"))))),
        Tool("local_http_probe", "Probe Isolated Local API", "fs",
             "GET a local /api/ endpoint on a dev or isolated verification port, returning status, latency and a bounded redacted response. No redirects or credentials.",
             _schema({
                 "project": _str(max_len=80), "port": _int(minimum=1, maximum=65535),
                 "path": _str(max_len=1000),
             }, "port", "path"),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_observe.exec_local_http_probe(a, c)), not bool(r.get("ok"))))),
        Tool("artifact_image_read", "Read Test Screenshot", "fs",
             "Read a bounded PNG, JPEG, or WebP screenshot from a test-results or playwright-report directory as an MCP image block (auto-compressing oversized images).",
             _schema({
                 "project": _str(max_len=80), "path": _str(min_len=1, max_len=300),
                 "workspace": _str(enum=["auto", "main", "worktree"]),
                 "maxWidth": _int(minimum=320, maximum=1920), "quality": _int(minimum=30, maximum=90),
             }, "path"),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_observe.exec_artifact_image_read(a, c)), not bool(r.get("ok"))))),
        Tool("artifact_list", "List Test Artifacts", "fs",
             "List recent E2E screenshots, traces, and error contexts in allowlisted test artifact directories (worktree-first).",
             _schema({"project": _str(max_len=80), "workspace": _str(enum=["auto", "main", "worktree"]), "limit": _int(minimum=1, maximum=100)}),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_observe.exec_artifact_list(a, c)), not bool(r.get("ok"))))),
        Tool("project_image_read", "Read Project Image Asset", "fs",
             "Read a bounded PNG, JPEG, or WebP image asset inside an authorized project as an MCP image block.",
             _schema({
                 "project": _str(max_len=80), "path": _str(min_len=1, max_len=300),
                 "workspace": _str(enum=["auto", "main", "worktree"]),
                 "maxWidth": _int(minimum=320, maximum=1920), "quality": _int(minimum=30, maximum=90),
             }, "path"),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := exec_project_image_read(a, c)), not bool(r.get("ok"))))),
        Tool("screen_windows_list", "List Monitors & Windows", "fs",
             "List host monitors and visible application windows (hwnd, title, process, rect) before capturing a screen or window.",
             _schema({"filter": _str(max_len=120), "limit": _int(minimum=1, maximum=100)}),
             W, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_screen.exec_screen_windows_list(a, c)), not bool(r.get("ok"))))),
        Tool("screen_capture", "Capture Host Screen, Desktop, Browser or Window", "fs",
             "Capture host monitor, offscreen Z-order desktop (bypasses Sunlogin OrayPrivacyWnd), specific window, live local browser/URL, or screen region, compress sharply (agent/review/chat/hd/thumb, auto/webp/jpeg/png), and publish signed HTTPS URLs (auto-inlines for verified CLI clients within budget).",
             _schema({
                 "mode": _str(enum=["monitor", "desktop", "window", "browser", "region"]),
                 "monitor": _int(minimum=1, maximum=16),
                 "windowTitle": _str(max_len=160),
                 "hwnd": _int(minimum=1),
                 "hwnds": _arr(_int(minimum=1), max_items=30),
                 "allowPrivacyBypass": _bool(),
                 "url": _str(max_len=500),
                 "port": _int(minimum=1, maximum=65535),
                 "path": _str(max_len=500),
                 "useCdp": _bool(),
                 "width": _int(minimum=320, maximum=1920),
                 "height": _int(minimum=320, maximum=1200),
                 "region": {"type": "object"},
                 "crop": {"type": "object"},
                 "preset": _str(enum=["agent", "review", "chat", "hd", "thumb", "original"]),
                 "format": _str(enum=["auto", "webp", "jpeg", "png"]),
                 "maxWidth": _int(minimum=320, maximum=3840),
                 "quality": _int(minimum=30, maximum=95),
                 "sharpen": _bool(),
                 "title": _str(max_len=140),
                 "caption": _str(max_len=400),
                 "publish": _bool(),
                 "keepHd": _bool(),
                 "ttlSec": _int(minimum=60, maximum=86400),
                 "includeImage": _bool(),
                 "saveToProject": {"type": "object"},
             }),
             W, _ann(read_only=True), ("custom", lambda a, c: ((r := mcp_screen.exec_screen_capture(a, c)), not bool(r.get("ok"))))),
        Tool("media_publish", "Publish Images & Interactive Gallery", "fs",
             "Compress and publish 1..12 project images, a directory of renders/screenshots, or base64 image data into signed HTTPS Markdown links, optional contact sheet, and an interactive HD review gallery (includeImage defaults to false on remote sessions and true locally).",
             _schema({
                 "project": _str(max_len=80),
                 "path": _str(max_len=300),
                 "paths": _arr(_str(min_len=1, max_len=300), max_items=12),
                 "glob": _str(max_len=80),
                 "mediaIds": _arr(_str(min_len=8, max_len=48), max_items=12),
                 "base64Data": _str(max_len=16000000),
                 "mimeType": _str(max_len=40),
                 "preset": _str(enum=["review", "chat", "hd", "thumb", "original"]),
                 "format": _str(enum=["auto", "jpeg", "webp", "png"]),
                 "contactSheet": _bool(),
                 "gallery": _bool(),
                 "title": _str(max_len=140),
                 "caption": _str(max_len=400),
                 "ttlSec": _int(minimum=60, maximum=86400),
                 "includeImage": _bool(),
                 "workspace": _str(enum=["auto", "main", "worktree"]),
             }),
             R, _ann(), ("custom", lambda a, c: ((r := mcp_media.exec_media_publish(a, c)), not bool(r.get("ok"))))),
        Tool("media_inspect_crop", "Zoom/Crop HD Detail Region", "fs",
             "Crop a 1:1 HD detail region (normalized 0..1 or pixel rect) from a previously published mediaId or project image and publish a sharp signed preview (includeImage defaults to false on remote sessions and true locally).",
             _schema({
                 "mediaId": _str(min_len=8, max_len=48),
                 "project": _str(max_len=80),
                 "path": _str(max_len=300),
                 "crop": {"type": "object"},
                 "preset": _str(enum=["review", "chat", "hd", "thumb"]),
                 "format": _str(enum=["auto", "jpeg", "webp", "png"]),
                 "title": _str(max_len=140),
                 "ttlSec": _int(minimum=60, maximum=86400),
                 "includeImage": _bool(),
             }, "crop"),
             R, _ann(read_only=True, idempotent=True), ("custom", lambda a, c: ((r := mcp_media.exec_media_inspect_crop(a, c)), not bool(r.get("ok"))))),
        Tool("media_gallery_feedback", "Read/Wait/Revoke Review Gallery", "fs",
             "Get, wait (blocking long-poll) for human review feedback submitted in an interactive gallery, list recent media/galleries, or revoke signed links.",
             _schema({
                 "action": _str(enum=["get", "wait", "list", "revoke"]),
                 "galleryId": _str(min_len=8, max_len=48),
                 "mediaId": _str(min_len=8, max_len=48),
                 "sinceEpoch": {"type": "number", "minimum": 0},
                 "timeoutSec": _int(minimum=1, maximum=60),
                 "limit": _int(minimum=1, maximum=100),
             }, "action"),
             R, _ann(), ("custom", lambda a, c: ((r := mcp_media.exec_media_gallery_feedback(a, c)), not bool(r.get("ok"))))),
    ]
