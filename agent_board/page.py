"""任务板协作中枢网页（网关 `GET /_board`）。

页面模板在 `cockpit.html`：它是独立运维控制台，不依赖 Spring/Vue 构建；
网关只要活着，agent 与人就能看任务、认领、排队、接管。页面本身只在
「本机或带钥匙」时发出，因为它包含 agent 名、文件路径与后台协作信息。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import threading
import time

from . import extensions, http_fast

TEMPLATE = Path(__file__).with_name("cockpit.html")
THEME_CSS = TEMPLATE.parent / "cockpit" / "commercial-theme.css"
GLOBAL_PROJECT_JS = TEMPLATE.parent / "cockpit" / "global-project.js"
GATEWAY_TURBO_JS = TEMPLATE.parent / "cockpit" / "gateway-turbo.js"
BRAND_CSS = TEMPLATE.parent / "cockpit" / "brand-theme.css"
# 科技感覆盖层排在基础主题之后：只覆盖令牌与效果，缺失时页面退回基础主题。
TECH_CSS = TEMPLATE.parent / "cockpit" / "tech-theme.css"
TECH_FX = TEMPLATE.parent / "cockpit" / "tech-fx.js"
HARNESS_CATALOG = TEMPLATE.parent / "cockpit" / "harness-catalog.js"
CLI_SETUP = TEMPLATE.parent / "cockpit" / "cli-setup.js"
RUN_INSPECTOR = TEMPLATE.parent / "cockpit" / "run-inspector.js"
CHAT_CONSOLE = TEMPLATE.parent / "cockpit" / "chat-console.js"
CHAT_CONSOLE_EVENTS = TEMPLATE.parent / "cockpit" / "chat-console-events.js"
CHAT_PERF_JS = TEMPLATE.parent / "cockpit" / "chat-perf.js"
CLIENT_DOCK_CSS = TEMPLATE.parent / "cockpit" / "client-dock.css"
CLIENT_DOCK_JS = TEMPLATE.parent / "cockpit" / "client-dock.js"
CHAT_STREAM = TEMPLATE.parent / "cockpit" / "chat-stream.js"
CHAT_CHAIN_CSS = TEMPLATE.parent / "cockpit" / "chat-chain.css"
CHAT_CHAIN_JS = TEMPLATE.parent / "cockpit" / "chat-chain.js"
CHAT_CONTEXT = TEMPLATE.parent / "cockpit" / "chat-context.js"
WORKTREE_PANEL = TEMPLATE.parent / "cockpit" / "worktree-panel.js"
DIFF_REVIEW_JS = TEMPLATE.parent / "cockpit" / "diff-review.js"
REMOTE_APPROVAL_JS = TEMPLATE.parent / "cockpit" / "remote-approval.js"
HANDOFF_VIZ = TEMPLATE.parent / "cockpit" / "handoff-viz.js"
LIVENESS_RADAR_CSS = TEMPLATE.parent / "cockpit" / "liveness-radar.css"
LIVENESS_RADAR_JS = TEMPLATE.parent / "cockpit" / "liveness-radar.js"
CONTEXT_INDEX = TEMPLATE.parent / "cockpit" / "context-index.js"
ONBOARDING_GUIDE = TEMPLATE.parent / "cockpit" / "onboarding-guide.js"
COMPRESS_CSS = TEMPLATE.parent / "cockpit" / "context-compressor.css"
COMPRESS_JS = TEMPLATE.parent / "cockpit" / "context-compressor.js"
GATEWAY_SETTINGS_CSS = TEMPLATE.parent / "cockpit" / "gateway-settings.css"
GATEWAY_SETTINGS_JS = TEMPLATE.parent / "cockpit" / "gateway-settings.js"
SKILLS_HUB_CSS = TEMPLATE.parent / "cockpit" / "skills-hub.css"
SKILLS_HUB_JS = TEMPLATE.parent / "cockpit" / "skills-hub.js"
MCP_HUB_CSS = TEMPLATE.parent / "cockpit" / "mcp-hub.css"
MCP_HUB_JS = TEMPLATE.parent / "cockpit" / "mcp-hub.js"
MCP_TELEMETRY_JS = TEMPLATE.parent / "cockpit" / "mcp-telemetry.js"
MCP_EXTERNAL_CSS = TEMPLATE.parent / "cockpit" / "mcp-external.css"
MCP_EXTERNAL_JS = TEMPLATE.parent / "cockpit" / "mcp-external.js"
CHAT_MCP_PICKER_JS = TEMPLATE.parent / "cockpit" / "chat-mcp-picker.js"
COLLABORATION_CSS = TEMPLATE.parent / "cockpit" / "collaboration.css"
COLLABORATION_STREAM_JSON_CSS = TEMPLATE.parent / "cockpit" / "collaboration-stream-json.css"
COLLABORATION_AVATARS_CSS = TEMPLATE.parent / "cockpit" / "collaboration-avatars.css"
COLLABORATION_AVATARS_JS = TEMPLATE.parent / "cockpit" / "collaboration-avatars.js"
COLLABORATION_CONTEXT_CSS = TEMPLATE.parent / "cockpit" / "collaboration-context.css"
COLLABORATION_CONTEXT_JS = TEMPLATE.parent / "cockpit" / "collaboration-context.js"
COLLABORATION_COMPACTION_JS = TEMPLATE.parent / "cockpit" / "collaboration-compaction.js"
COLLABORATION_WEB_JS = TEMPLATE.parent / "cockpit" / "collaboration-web.js"
COLLABORATION_CONCURRENT_JS = TEMPLATE.parent / "cockpit" / "collaboration-concurrent.js"
COLLABORATION_STREAM_JSON_JS = TEMPLATE.parent / "cockpit" / "collaboration-stream-json.js"
COLLABORATION_LIVE = TEMPLATE.parent / "cockpit" / "collaboration-live.js"
COLLABORATION_JS = TEMPLATE.parent / "cockpit" / "collaboration.js"
COLLABORATION_PERF_JS = TEMPLATE.parent / "cockpit" / "collaboration-perf.js"
COLLABORATION_ROOM_MENU_CSS = TEMPLATE.parent / "cockpit" / "collaboration-room-menu.css"
COLLABORATION_ROOM_MENU_JS = TEMPLATE.parent / "cockpit" / "collaboration-room-menu.js"
COLLABORATION_WAIT_CSS = TEMPLATE.parent / "cockpit" / "collaboration-wait.css"
COLLABORATION_WAIT_JS = TEMPLATE.parent / "cockpit" / "collaboration-wait.js"
COLLABORATION_TASK_BANNER_CSS = TEMPLATE.parent / "cockpit" / "collaboration-task-banner.css"
COLLABORATION_TASK_BANNER_JS = TEMPLATE.parent / "cockpit" / "collaboration-task-banner.js"
COLLABORATION_RECOVERY_CSS = TEMPLATE.parent / "cockpit" / "collaboration-recovery.css"
COLLABORATION_RECOVERY_JS = TEMPLATE.parent / "cockpit" / "collaboration-recovery.js"
COLLABORATION_SUPERNOVA_CSS = TEMPLATE.parent / "cockpit" / "collaboration-supernova.css"
COLLABORATION_SUPERNOVA_JS = TEMPLATE.parent / "cockpit" / "collaboration-supernova.js"
RESEARCH_COCKPIT_CSS = TEMPLATE.parent / "cockpit" / "research-cockpit.css"
RESEARCH_COCKPIT_JS = TEMPLATE.parent / "cockpit" / "research-cockpit.js"
KB_HUB_CSS = TEMPLATE.parent / "cockpit" / "kb-hub.css"
KB_HUB_JS = TEMPLATE.parent / "cockpit" / "kb-hub.js"
KB_NOTEBOOK_CSS = TEMPLATE.parent / "cockpit" / "kb-notebook.css"
KB_NOTEBOOK_JS = TEMPLATE.parent / "cockpit" / "kb-notebook.js"
# 屏幕密度层排在所有主题之后：按视口算 --ui-scale（大屏等比放大）与密度档，列数随可用宽度变化。
DENSITY_CSS = TEMPLATE.parent / "cockpit" / "density.css"
DENSITY_JS = TEMPLATE.parent / "cockpit" / "density.js"
SELECT_ENHANCE_CSS = TEMPLATE.parent / "cockpit" / "select-enhance.css"
SELECT_ENHANCE_JS = TEMPLATE.parent / "cockpit" / "select-enhance.js"
MANAGED_DEPLOY_CSS = TEMPLATE.parent / "cockpit" / "managed-deploy.css"
MANAGED_DEPLOY_JS = TEMPLATE.parent / "cockpit" / "managed-deploy.js"
OPS_JOURNAL_CSS = TEMPLATE.parent / "cockpit" / "ops-journal.css"
OPS_JOURNAL_JS = TEMPLATE.parent / "cockpit" / "ops-journal.js"
USAGE_TELEMETRY_CSS = TEMPLATE.parent / "cockpit" / "usage-telemetry.css"
USAGE_TELEMETRY_JS = TEMPLATE.parent / "cockpit" / "usage-telemetry.js"
AGENT_TRACE_CSS = TEMPLATE.parent / "cockpit" / "agent-trace.css"
AGENT_TRACE_JS = TEMPLATE.parent / "cockpit" / "agent-trace.js"
NOTICES_CSS = TEMPLATE.parent / "cockpit" / "notices.css"
NOTICES_JS = TEMPLATE.parent / "cockpit" / "notices.js"
GATEWAY_RESTART_CSS = TEMPLATE.parent / "cockpit" / "gateway-restart.css"
GATEWAY_RESTART_JS = TEMPLATE.parent / "cockpit" / "gateway-restart.js"
PERF_RUNTIME_CSS = TEMPLATE.parent / "cockpit" / "perf-runtime.css"
PERF_RUNTIME_JS = TEMPLATE.parent / "cockpit" / "perf-runtime.js"
I18N_TOGGLE_CSS = TEMPLATE.parent / "cockpit" / "i18n-toggle.css"
I18N_DICT_JS = TEMPLATE.parent / "cockpit" / "i18n-dict-en.js"
I18N_RUNTIME_JS = TEMPLATE.parent / "cockpit" / "i18n-runtime.js"
MOBILE_SHELL_CSS = TEMPLATE.parent / "cockpit" / "mobile-shell.css"
MOBILE_SHELL_JS = TEMPLATE.parent / "cockpit" / "mobile-shell.js"
DIALOG_FULLSCREEN_CSS = TEMPLATE.parent / "cockpit" / "dialog-fullscreen.css"
DIALOG_FULLSCREEN_JS = TEMPLATE.parent / "cockpit" / "dialog-fullscreen.js"
DIALOG_QNAV_CSS = TEMPLATE.parent / "cockpit" / "dialog-qnav.css"
DIALOG_QNAV_JS = TEMPLATE.parent / "cockpit" / "dialog-qnav.js"
CONTEXT_PYRAMID_CSS = TEMPLATE.parent / "cockpit" / "context-pyramid.css"
CONTEXT_PYRAMID_JS = TEMPLATE.parent / "cockpit" / "context-pyramid.js"
LIQUID_SELECT_CSS = TEMPLATE.parent / "cockpit" / "liquid-select.css"  # 选中态统一覆盖，必须最后注入

FALLBACK = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<title>AllHarness Control Hub</title></head><body style="background:#0B141D;color:#EFF7F7;font:14px sans-serif">
<div style="max-width:720px;margin:80px auto;padding:24px;border:1px solid rgba(255,255,255,.12);border-radius:12px">
<h1>Control hub template missing / 协作中枢模板缺失</h1><p>tools/agent_board/cockpit.html was not deployed with the gateway. / 模板未随网关一起部署。</p>
<p>JSON API: /_board/api/cockpit</p></div></html>"""


def _with_brand(html: str) -> str:
    head = [
        '<link rel="icon" type="image/svg+xml" href="/_board/allharness-logo.svg?v=allharness3">',
        '<link rel="icon" type="image/x-icon" href="/_board/favicon.ico?v=allharness3">',
    ]
    try:
        head.append(f"<style>{BRAND_CSS.read_text(encoding='utf-8')}</style>")
    except OSError:
        pass  # 独立部署缺少可选样式时仍能打开控制台。
    return html.replace("</head>", "\n".join(head) + "\n</head>", 1)


def _stat_mtime(p: Path) -> int:
    try:
        return p.stat().st_mtime_ns
    except OSError:
        return 0


_RENDER_CACHE: dict[str, object] = {"sig": None, "base_html": ""}
_SHELL_CACHE: dict[str, object] = {"sig": None, "shell_html": "", "manifest": {}}
_SIG_CACHE: dict[str, object] = {"at": 0.0, "sig": None}
_SIG_CHECK_TTL = 2.0
_CACHE_LOCK = threading.Lock()
_HTTP_PAGE_CACHE = http_fast.PrecompressedPageCache(maxsize=8)
_HTTP_LOCKED_CACHE = http_fast.PrecompressedPageCache(maxsize=2)
_ASSET_STORE = http_fast.PrecompressedAssetStore(maxsize=64)


def invalidate_cache() -> None:
    """Force re-stat and rebuild of cockpit HTML & hashed asset bundles."""
    with _CACHE_LOCK:
        _SIG_CACHE["at"] = 0.0
        _SIG_CACHE["sig"] = None
        _RENDER_CACHE["sig"] = None
        _RENDER_CACHE["base_html"] = ""
        _SHELL_CACHE["sig"] = None
        _SHELL_CACHE["shell_html"] = ""
        _SHELL_CACHE["manifest"] = {}
        _ASSET_STORE.clear()


def _asset_enabled(path: Path) -> bool:
    name = path.name
    if name.startswith("collaboration"):
        return extensions.is_enabled("collaboration")
    if name.startswith("kb-"):
        return extensions.is_enabled("kb")
    if name.startswith("research-"):
        return extensions.is_enabled("research")
    return True


def _all_assets() -> tuple[Path, ...]:
    return (
        TEMPLATE, THEME_CSS, TECH_CSS, BRAND_CSS, CLIENT_DOCK_CSS, COMPRESS_CSS, GATEWAY_SETTINGS_CSS,
        SKILLS_HUB_CSS, MCP_HUB_CSS, MCP_EXTERNAL_CSS, COLLABORATION_CSS, COLLABORATION_STREAM_JSON_CSS,
        COLLABORATION_ROOM_MENU_CSS, COLLABORATION_AVATARS_CSS, COLLABORATION_CONTEXT_CSS,
        COLLABORATION_WAIT_CSS, COLLABORATION_TASK_BANNER_CSS, COLLABORATION_RECOVERY_CSS,
        COLLABORATION_SUPERNOVA_CSS, RESEARCH_COCKPIT_CSS, KB_HUB_CSS, KB_NOTEBOOK_CSS,
        DENSITY_CSS, SELECT_ENHANCE_CSS, MANAGED_DEPLOY_CSS, OPS_JOURNAL_CSS, USAGE_TELEMETRY_CSS,
        AGENT_TRACE_CSS, NOTICES_CSS, GATEWAY_RESTART_CSS, PERF_RUNTIME_CSS, LIVENESS_RADAR_CSS,
        CONTEXT_PYRAMID_CSS, MOBILE_SHELL_CSS, DIALOG_FULLSCREEN_CSS, DIALOG_QNAV_CSS,
        LIQUID_SELECT_CSS, I18N_TOGGLE_CSS, CHAT_CHAIN_CSS,
        GATEWAY_TURBO_JS, PERF_RUNTIME_JS, I18N_DICT_JS, I18N_RUNTIME_JS, GLOBAL_PROJECT_JS,
        HARNESS_CATALOG, CLI_SETUP, RUN_INSPECTOR, CHAT_CONSOLE, CHAT_CONSOLE_EVENTS, DIALOG_QNAV_JS,
        CHAT_MCP_PICKER_JS, CLIENT_DOCK_JS, CHAT_STREAM, CHAT_CHAIN_JS, CHAT_CONTEXT, CHAT_PERF_JS,
        WORKTREE_PANEL, DIFF_REVIEW_JS, REMOTE_APPROVAL_JS, HANDOFF_VIZ, LIVENESS_RADAR_JS,
        CONTEXT_PYRAMID_JS, CONTEXT_INDEX, TECH_FX, ONBOARDING_GUIDE, COMPRESS_JS, GATEWAY_SETTINGS_JS,
        SKILLS_HUB_JS, MCP_HUB_JS, MCP_TELEMETRY_JS, MCP_EXTERNAL_JS, COLLABORATION_AVATARS_JS,
        COLLABORATION_CONTEXT_JS, COLLABORATION_COMPACTION_JS, COLLABORATION_WEB_JS,
        COLLABORATION_CONCURRENT_JS, COLLABORATION_RECOVERY_JS, COLLABORATION_STREAM_JSON_JS,
        COLLABORATION_LIVE, COLLABORATION_JS, COLLABORATION_PERF_JS, COLLABORATION_ROOM_MENU_JS,
        COLLABORATION_WAIT_JS, COLLABORATION_TASK_BANNER_JS, COLLABORATION_SUPERNOVA_JS,
        RESEARCH_COCKPIT_JS, KB_HUB_JS, KB_NOTEBOOK_JS, DENSITY_JS, SELECT_ENHANCE_JS,
        MANAGED_DEPLOY_JS, OPS_JOURNAL_JS, USAGE_TELEMETRY_JS, AGENT_TRACE_JS, NOTICES_JS,
        GATEWAY_RESTART_JS, MOBILE_SHELL_JS, DIALOG_FULLSCREEN_JS,
    )


def _current_sig() -> tuple:
    now = time.monotonic()
    with _CACHE_LOCK:
        if _SIG_CACHE["sig"] is not None and (now - float(_SIG_CACHE["at"] or 0.0)) < _SIG_CHECK_TTL:
            return _SIG_CACHE["sig"]  # type: ignore[return-value]
    ext_sig = tuple(sorted(extensions.enabled_extensions()))
    sig = (ext_sig, tuple(_stat_mtime(p) if _asset_enabled(p) else -1 for p in _all_assets()))
    with _CACHE_LOCK:
        _SIG_CACHE["at"] = now
        _SIG_CACHE["sig"] = sig
    return sig


def _read_joined(paths: tuple[Path, ...]) -> bytes:
    parts: list[str] = []
    for asset in paths:
        if not _asset_enabled(asset):
            continue
        try:
            parts.append(asset.read_text(encoding="utf-8"))
        except OSError:
            pass
    return "\n".join(parts).encode("utf-8")


def _core_css_assets() -> tuple[Path, ...]:
    return (
        THEME_CSS, TECH_CSS, CLIENT_DOCK_CSS, COMPRESS_CSS, GATEWAY_SETTINGS_CSS,
        SKILLS_HUB_CSS, DENSITY_CSS, SELECT_ENHANCE_CSS, NOTICES_CSS, GATEWAY_RESTART_CSS,
        PERF_RUNTIME_CSS, LIVENESS_RADAR_CSS, CONTEXT_PYRAMID_CSS, MOBILE_SHELL_CSS,
        DIALOG_FULLSCREEN_CSS, DIALOG_QNAV_CSS, LIQUID_SELECT_CSS, I18N_TOGGLE_CSS,
    )


def _ext_css_assets() -> tuple[Path, ...]:
    return (
        CHAT_CHAIN_CSS, MANAGED_DEPLOY_CSS, OPS_JOURNAL_CSS, USAGE_TELEMETRY_CSS,
        MCP_HUB_CSS, MCP_EXTERNAL_CSS, COLLABORATION_CSS, COLLABORATION_STREAM_JSON_CSS,
        COLLABORATION_ROOM_MENU_CSS, COLLABORATION_AVATARS_CSS, COLLABORATION_CONTEXT_CSS,
        COLLABORATION_WAIT_CSS, COLLABORATION_TASK_BANNER_CSS, COLLABORATION_RECOVERY_CSS,
        COLLABORATION_SUPERNOVA_CSS, RESEARCH_COCKPIT_CSS, KB_HUB_CSS, KB_NOTEBOOK_CSS,
        AGENT_TRACE_CSS,
    )


def _all_js_assets() -> tuple[Path, ...]:
    return (
        GATEWAY_TURBO_JS, PERF_RUNTIME_JS, I18N_DICT_JS, I18N_RUNTIME_JS, GLOBAL_PROJECT_JS,
        HARNESS_CATALOG, CLI_SETUP, RUN_INSPECTOR, CHAT_CONSOLE, CHAT_CONSOLE_EVENTS,
        DIALOG_QNAV_JS, CHAT_MCP_PICKER_JS, CLIENT_DOCK_JS, CHAT_STREAM, CHAT_CHAIN_JS,
        CHAT_CONTEXT, CHAT_PERF_JS, WORKTREE_PANEL, DIFF_REVIEW_JS, REMOTE_APPROVAL_JS,
        HANDOFF_VIZ, LIVENESS_RADAR_JS, CONTEXT_PYRAMID_JS, CONTEXT_INDEX, TECH_FX,
        ONBOARDING_GUIDE, COMPRESS_JS, GATEWAY_SETTINGS_JS, SKILLS_HUB_JS, MCP_HUB_JS,
        MCP_TELEMETRY_JS, MCP_EXTERNAL_JS, COLLABORATION_AVATARS_JS, COLLABORATION_CONTEXT_JS,
        COLLABORATION_COMPACTION_JS, COLLABORATION_WEB_JS, COLLABORATION_CONCURRENT_JS,
        COLLABORATION_RECOVERY_JS, COLLABORATION_STREAM_JSON_JS, COLLABORATION_LIVE,
        COLLABORATION_JS, COLLABORATION_PERF_JS, COLLABORATION_ROOM_MENU_JS,
        COLLABORATION_WAIT_JS, COLLABORATION_TASK_BANNER_JS, COLLABORATION_SUPERNOVA_JS,
        RESEARCH_COCKPIT_JS, KB_HUB_JS, KB_NOTEBOOK_JS, SELECT_ENHANCE_JS, MANAGED_DEPLOY_JS,
        OPS_JOURNAL_JS, USAGE_TELEMETRY_JS, AGENT_TRACE_JS, NOTICES_JS, GATEWAY_RESTART_JS,
        MOBILE_SHELL_JS, DIALOG_FULLSCREEN_JS,
    )


def _read_joined_str(paths: tuple[Path, ...]) -> str:
    parts: list[str] = []
    for asset in paths:
        if not _asset_enabled(asset):
            continue
        try:
            parts.append(asset.read_text(encoding="utf-8"))
        except OSError:
            pass
    return "\n".join(parts)


def _build_base_html() -> str:
    sig = _current_sig()
    if _RENDER_CACHE["sig"] == sig and _RENDER_CACHE["base_html"]:
        return str(_RENDER_CACHE["base_html"])
    try:
        html = TEMPLATE.read_text(encoding="utf-8")
    except OSError:
        html = FALLBACK
    if "/*__THEME_CSS__*/" in html:
        css_text = _read_joined_str(_core_css_assets() + _ext_css_assets())
        if css_text:
            html = html.replace("/*__THEME_CSS__*/", css_text)
    if "/*__CLI_SETUP_JS__*/" in html:
        js_text = _read_joined_str(_all_js_assets())
        if js_text:
            html = html.replace("/*__CLI_SETUP_JS__*/", js_text)
    try:
        # 必须内联在 <head>：首帧前写好 --ui-scale，否则大屏会先按 1 倍绘制再跳变。
        density_js = DENSITY_JS.read_text(encoding="utf-8")
        ext_js = f"window.__ALLHARNESS_EXTENSIONS__={json.dumps(extensions.describe(), ensure_ascii=False)};"
        html = html.replace("</head>", f"<script>{ext_js}\n{density_js}</script>\n</head>", 1)
    except OSError:
        pass
    base = _with_brand(html)
    _RENDER_CACHE["sig"] = sig
    _RENDER_CACHE["base_html"] = base
    return base


def _build_shell_html() -> tuple[tuple, str]:
    sig = _current_sig()
    with _CACHE_LOCK:
        if _SHELL_CACHE["sig"] == sig and _SHELL_CACHE["shell_html"]:
            return sig, str(_SHELL_CACHE["shell_html"])

    core_css_bytes = _read_joined_str(_core_css_assets()).encode("utf-8")
    ext_css_bytes = _read_joined_str(_ext_css_assets()).encode("utf-8")

    core_css_url = ""
    ext_css_url = ""
    if core_css_bytes:
        ch = hashlib.blake2b(core_css_bytes, digest_size=6).hexdigest()
        core_css_url = f"/_board/assets/cockpit-core.{ch}.css"
        _ASSET_STORE.put(core_css_url, "text/css; charset=utf-8", core_css_bytes)
    if ext_css_bytes:
        eh = hashlib.blake2b(ext_css_bytes, digest_size=6).hexdigest()
        ext_css_url = f"/_board/assets/cockpit-ext.{eh}.css"
        _ASSET_STORE.put(ext_css_url, "text/css; charset=utf-8", ext_css_bytes)

    try:
        html = TEMPLATE.read_text(encoding="utf-8")
    except OSError:
        html = FALLBACK

    # Replace /*__THEME_CSS__*/ inside <style> without dropping inline rules that follow it
    css_links = []
    if core_css_url:
        css_links.append(f'<link rel="stylesheet" href="{core_css_url}">')
    if ext_css_url:
        css_links.append(
            f'<link rel="stylesheet" href="{ext_css_url}" media="print" onload="this.media=\'all\'">'
            f'<noscript><link rel="stylesheet" href="{ext_css_url}"></noscript>'
        )
    css_prefix = "\n".join(css_links) + "\n<style>" if css_links else "<style>"
    for marker in ("<style>\r\n/*__THEME_CSS__*/", "<style>\n/*__THEME_CSS__*/", "<style>/*__THEME_CSS__*/"):
        if marker in html:
            html = html.replace(marker, css_prefix, 1)
            break

    # Extract full closure IIFE (<script>\n(function(){ ... })();\n</script>) into immutable cached JS asset
    app_js_url = ""
    start_idx = -1
    start_offset = 0
    for start_marker in ("<script>\r\n(function(){", "<script>\n(function(){"):
        pos = html.find(start_marker)
        if pos >= 0:
            start_idx = pos
            start_offset = len("<script>\r\n") if "\r\n" in start_marker else len("<script>\n")
            break
    end_idx = html.rfind("</script>") if start_idx >= 0 else -1

    if start_idx >= 0 and end_idx > start_idx:
        iife_js = html[start_idx + start_offset : end_idx]
        iife_js = iife_js.replace("var KEY = __KEY_JS__;", 'var KEY = window.__ALLHARNESS_KEY__ || "";', 1)
        all_js = _read_joined_str(_all_js_assets())
        if "/*__CLI_SETUP_JS__*/" in iife_js:
            iife_js = iife_js.replace("/*__CLI_SETUP_JS__*/", all_js, 1)
        app_bytes = iife_js.encode("utf-8")
        jh = hashlib.blake2b(app_bytes, digest_size=6).hexdigest()
        app_js_url = f"/_board/assets/cockpit-app.{jh}.js"
        _ASSET_STORE.put(app_js_url, "application/javascript; charset=utf-8", app_bytes)
        replacement = (
            '<script>window.__ALLHARNESS_KEY__=__KEY_JS__;</script>\n'
            f'<script src="{app_js_url}"></script>'
        )
        html = html[:start_idx] + replacement + html[end_idx + len("</script>") :]

    preload_tags = []
    if core_css_url:
        preload_tags.append(f'<link rel="preload" as="style" href="{core_css_url}">')
    if ext_css_url:
        preload_tags.append(f'<link rel="preload" as="style" href="{ext_css_url}">')
    if app_js_url:
        preload_tags.append(f'<link rel="preload" as="script" href="{app_js_url}">')
    try:
        density_js = DENSITY_JS.read_text(encoding="utf-8")
    except OSError:
        density_js = ""
    ext_js = f"window.__ALLHARNESS_EXTENSIONS__={json.dumps(extensions.describe(), ensure_ascii=False)};"
    head_inject = "\n".join(preload_tags) + f"\n<script>{ext_js}\n{density_js}</script>"
    html = html.replace("</head>", head_inject + "\n</head>", 1)
    shell = _with_brand(html)

    with _CACHE_LOCK:
        _SHELL_CACHE["sig"] = sig
        _SHELL_CACHE["shell_html"] = shell
        _SHELL_CACHE["manifest"] = {
            "coreCss": core_css_url,
            "extCss": ext_css_url,
            "appJs": app_js_url,
        }
    return sig, shell


def serve_asset(
    route: str,
    accept_encoding: str = "",
    if_none_match: str = "",
) -> tuple[int, dict[str, str], bytes] | None:
    """Serve precompressed immutable hashed CSS/JS bundles with 304 support."""
    _build_shell_html()
    return _ASSET_STORE.serve(
        route,
        accept_encoding=accept_encoding,
        if_none_match=if_none_match,
    )


def prewarm_bundles() -> None:
    """Pre-build and pre-compress cockpit shell, asset bundles, and locked page."""
    _build_shell_html()
    render_locked_http(accept_encoding="zstd, gzip")


def render(key: str) -> bytes:
    """Embed only the signed, expiring session ticket, never the master key."""
    encoded_key = json.dumps(str(key or ""), ensure_ascii=False)
    return _build_base_html().replace("__KEY_JS__", encoded_key).encode("utf-8")


def render_http(
    key: str,
    accept_encoding: str = "",
    if_none_match: str = "",
    *,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Return pre-compressed cached lightweight cockpit shell HTML with ETag 304 support."""
    sig, shell = _build_shell_html()
    ticket_key = str(key or "")
    return _HTTP_PAGE_CACHE.get_or_build(
        ("cockpit-shell", sig, ticket_key),
        lambda: shell.replace("__KEY_JS__", json.dumps(ticket_key, ensure_ascii=False)).encode("utf-8"),
        accept_encoding=accept_encoding,
        if_none_match=if_none_match,
        extra_headers=extra_headers,
    )


LOCKED = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>AllHarness · Unlock</title><link rel="icon" type="image/svg+xml" href="/_board/allharness-logo.svg?v=allharness3"><link rel="icon" type="image/x-icon" href="/_board/favicon.ico?v=allharness3"><script>
var storedTheme='';try{storedTheme=localStorage.getItem('allharness.cockpit.theme')||localStorage.getItem('flow'+'ops.cockpit.theme')||''}catch(e){}
document.documentElement.dataset.theme=storedTheme==='light'||storedTheme==='dark'?storedTheme:(matchMedia('(prefers-color-scheme: light)').matches?'light':'dark');
</script><style>
*{box-sizing:border-box}
:root{color-scheme:dark;--bg:var(--brand-graphite,#070a14);--card:#0f1422eb;--line:#e2e8f024;--ink:var(--brand-chalk,#f5f7ff);--dim:#94a3b8;--accent:var(--brand-mint,#818cf8);--err:#ff9a9a;--input:#0a0e1a;--grid:#e2e8f012;--glow:#6366f142}
html[data-theme="light"]{color-scheme:light;--bg:var(--brand-chalk,#f4f6fc);--card:#fffffff5;--line:#0f172a1c;--ink:var(--brand-graphite,#070a14);--dim:#52637a;--accent:var(--brand-teal,#4f46e5);--err:#b91c1c;--input:#ffffff;--grid:#4f46e512;--glow:#4f46e52e}
body{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;padding:20px;font-family:"Inter","Segoe UI Variable Text","Segoe UI",-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei",sans-serif;color:var(--ink);background:radial-gradient(900px 520px at 20% -10%,var(--glow),transparent 66%),var(--bg);-webkit-font-smoothing:antialiased}
body::before{content:"";position:fixed;inset:0;pointer-events:none;background-image:linear-gradient(var(--grid) 1px,transparent 1px),linear-gradient(90deg,var(--grid) 1px,transparent 1px);background-size:32px 32px;-webkit-mask-image:radial-gradient(ellipse 70% 60% at 50% 45%,#000 20%,transparent 100%);mask-image:radial-gradient(ellipse 70% 60% at 50% 45%,#000 20%,transparent 100%)}
.card{position:relative;width:min(440px,100%);padding:30px;border-radius:14px;border:1px solid var(--line);background:var(--card);backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px);box-shadow:0 30px 70px -30px rgba(0,0,0,.55),0 0 0 1px color-mix(in srgb,var(--accent) 18%,transparent),0 0 60px -30px var(--glow);animation:in .6s cubic-bezier(.16,1,.3,1) both}
.card::after{content:"";position:absolute;inset:6px;pointer-events:none;--t:color-mix(in srgb,var(--accent) 60%,transparent);background:linear-gradient(var(--t),var(--t)) top left/12px 1px no-repeat,linear-gradient(var(--t),var(--t)) top left/1px 12px no-repeat,linear-gradient(var(--t),var(--t)) bottom right/12px 1px no-repeat,linear-gradient(var(--t),var(--t)) bottom right/1px 12px no-repeat}
@keyframes in{from{opacity:.2;transform:translateY(10px);filter:blur(6px)}to{opacity:1;transform:none;filter:none}}
@media(prefers-reduced-motion:reduce){.card{animation:none}}
.top{display:flex;align-items:center;justify-content:space-between;gap:10px;margin-bottom:20px}
.brand{display:flex;align-items:center;gap:8px;font-size:15px;font-weight:750;letter-spacing:-.02em}
.brand img{display:block;width:36px;height:36px}
h1{margin:0 0 8px;font-size:25px;font-weight:750;letter-spacing:-.025em}
p{margin:0 0 22px;color:var(--dim);font-size:13px;line-height:1.65}
input,button{width:100%;border-radius:14px;padding:12px 14px;font:inherit;font-size:14px}
input{color:var(--ink);background:var(--input);border:1px solid var(--line);outline:none;caret-color:var(--accent);transition:border-color .15s,box-shadow .15s}
input::placeholder{color:var(--dim)}
input+input{margin-top:10px}
input:focus{border-color:var(--accent);box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 20%,transparent),0 0 24px -8px var(--glow)}
button{margin-top:12px;border:1px solid var(--brand-action-edge,rgba(199,210,254,.46));color:var(--brand-action-ink,#eef2ff);font-weight:700;background:var(--brand-action-fill);backdrop-filter:blur(14px) saturate(170%);-webkit-backdrop-filter:blur(14px) saturate(170%);cursor:pointer;box-shadow:var(--brand-action-shadow);transition:filter .14s,transform .14s,box-shadow .2s}
button:active{transform:translateY(1px) scale(.985)}
button:hover{filter:brightness(1.045)}
button:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.lang{display:inline-flex;align-items:center;gap:5px;width:auto;min-height:36px;padding:6px 10px;margin:0;border:1px solid var(--line);border-radius:999px;color:var(--ink);background:linear-gradient(var(--brand-glass-sheen,transparent),transparent),var(--card);box-shadow:none;font-size:12px}
.lang svg{width:14px;height:14px;stroke:currentColor;fill:none;stroke-width:1.7;flex-shrink:0}
.lang b{font-size:10.5px;padding:1px 5px;border-radius:5px;background:color-mix(in srgb,var(--accent) 16%,transparent);color:var(--accent)}
@media(max-width:480px){.card{padding:22px}.lang{min-height:44px}}
@media(prefers-reduced-motion:reduce){button{transition:none}button:active{transform:none}}
@media(prefers-reduced-transparency:reduce){.card,.lang{background:var(--bg);backdrop-filter:none;-webkit-backdrop-filter:none}}
.err{min-height:20px;margin-top:10px;color:var(--err);font-size:12.5px}
.foot{margin-top:18px;padding-top:14px;border-top:1px solid var(--line);font-size:11.5px;color:var(--dim);line-height:1.5}
</style></head><body><main class="card"><div class="top"><div class="brand"><img src="/_board/allharness-logo.svg?v=allharness3" width="36" height="36" alt="">AllHarness</div><button class="lang" id="lang" type="button" title="Switch language" aria-label="Switch language"><svg viewBox="0 0 18 18" aria-hidden="true"><circle cx="9" cy="9" r="6.6"/><path d="M2.6 9h12.8M9 2.4c1.9 2 2.9 4.2 2.9 6.6S10.9 13.6 9 15.6C7.1 13.6 6.1 11.4 6.1 9S7.1 4.4 9 2.4Z"/></svg><b id="lang-badge">EN</b></button></div><h1 id="title">Control plane locked</h1><p id="desc">Enter the access password to unlock the multi-agent control plane.</p><form id="f"><input id="pwd" type="password" autocomplete="current-password" placeholder="Enter access password" aria-label="Enter access password" autofocus><input id="pwd2" type="password" autocomplete="new-password" placeholder="Confirm access password" aria-label="Confirm access password" style="display:none"><button type="submit" id="submit">Unlock console</button><div class="err" id="err"></div></form><div class="foot" id="foot">Protected by server-side authentication. Contact your administrator if you need access.</div><script>
(function(){
var base={
 en:{title:'Control plane locked',desc:'Enter the access password to unlock the multi-agent control plane.',setupTitle:'Create local access password',setupDesc:'First launch on this machine: create the password that will protect this AllHarness control plane.',ph:'Enter access password',createPh:'Create access password',confirmPh:'Confirm access password',submit:'Unlock console',setupSubmit:'Create password and continue',foot:'Use the access password created on this machine. It is stored only as a server-side hash.',setupFoot:'This password is local to this machine and is never written into the installer. Store it somewhere safe.',failed:'Unlock failed',setupFailed:'Setup failed',mismatch:'Passwords do not match',lang:'en'},
 zh:{title:'协作中枢已锁定',desc:'输入访问密码解锁多 Agent 调度中枢。',setupTitle:'创建本机访问密码',setupDesc:'首次在这台机器上启动：请创建用于保护本机 AllHarness 控制台的访问密码。',ph:'输入访问密码',createPh:'创建访问密码',confirmPh:'再次输入访问密码',submit:'解锁控制台',setupSubmit:'创建密码并进入',foot:'请输入在这台机器上创建的访问密码。服务端只保存哈希，不保存明文。',setupFoot:'该密码仅属于这台机器，不会写入安装包。请妥善记住或保存。',failed:'解锁失败',setupFailed:'设置失败',mismatch:'两次输入的密码不一致',lang:'zh-CN'}
};
var lang='en',setup=false;
try{lang=localStorage.getItem('allharness.cockpit.lang')||localStorage.getItem('allharness.lang')||localStorage.getItem('flow'+'ops.cockpit.lang')||localStorage.getItem('flow'+'ops.lang')||''}catch(e){}
if(!lang&&typeof navigator!=='undefined'&&/^zh/i.test(navigator.language||''))lang='zh';
if(lang!=='zh'&&lang!=='both')lang='en';
function txt(k){var z=base.zh[k],e=base.en[k];return lang==='both'&&z!==e?z+' / '+e:(base[lang]&&base[lang][k])||e}
function apply(l){
 lang=(l==='zh'||l==='both')?l:'en';document.documentElement.lang=lang==='en'?'en':'zh-CN';
 title.textContent=txt(setup?'setupTitle':'title');desc.textContent=txt(setup?'setupDesc':'desc');
 pwd.placeholder=txt(setup?'createPh':'ph');pwd.setAttribute('aria-label',pwd.placeholder);pwd.autocomplete=setup?'new-password':'current-password';
 pwd2.style.display=setup?'block':'none';pwd2.required=setup;pwd2.placeholder=txt('confirmPh');pwd2.setAttribute('aria-label',pwd2.placeholder);
 submit.textContent=txt(setup?'setupSubmit':'submit');foot.textContent=txt(setup?'setupFoot':'foot');
 var lb=document.getElementById('lang'),badge=document.getElementById('lang-badge');
 if(badge)badge.textContent=lang==='zh'?'中':'EN';
 if(lb){var tip=lang==='zh'?'Switch to English':'切换为中文';lb.title=tip;lb.setAttribute('aria-label',tip);}
 try{localStorage.setItem('allharness.cockpit.lang',lang);localStorage.setItem('allharness.lang',lang==='zh'?'zh':'en');}catch(e){}
}
document.getElementById('lang').onclick=function(){apply(lang==='zh'?'en':'zh')};
apply(lang);
fetch('/_board/api/auth/setup-status',{cache:'no-store'}).then(function(r){return r.ok?r.json():{}}).then(function(d){setup=!!(d&&d.setupRequired);apply(lang)}).catch(function(){});
document.getElementById('f').onsubmit=async e=>{
 e.preventDefault();err.textContent='';
 if(setup&&pwd.value!==pwd2.value){err.textContent=txt('mismatch');return}
 var target=setup?'/_board/api/auth/setup':'/_board/api/unlock';
 var payload=setup?{newPassword:pwd.value}:{password:pwd.value};
 let r=await fetch(target,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
 let d=await r.json().catch(()=>({}));
 if(r.ok&&d.ok){location.reload()}else{err.textContent=d.error||txt(setup?'setupFailed':'failed')}
};
})();
</script></main></body></html>"""


def render_locked() -> bytes:
    return _with_brand(LOCKED).encode("utf-8")


def render_locked_http(
    accept_encoding: str = "",
    if_none_match: str = "",
    *,
    extra_headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Return pre-compressed cached locked page with ETag 304 support."""
    return _HTTP_LOCKED_CACHE.get_or_build(
        ("locked", _stat_mtime(BRAND_CSS)),
        render_locked,
        accept_encoding=accept_encoding,
        if_none_match=if_none_match,
        extra_headers=extra_headers,
    )
