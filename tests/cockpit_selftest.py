#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""网关协作中枢页面自测：模板渲染、关键面板、JS 语法与离线依赖。"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

for _stream in (sys.stdout, sys.stderr):
    try:
        if hasattr(_stream, "reconfigure"):
            _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

_THIS_DIR = Path(__file__).resolve().parent
if _THIS_DIR.name == "tests" and (_THIS_DIR.parent / "src" / "agent_board").is_dir():
    ROOT = _THIS_DIR.parent
    PKG_DIR = ROOT / "src" / "agent_board"
    sys.path.insert(0, str(ROOT / "src"))
else:
    PKG_DIR = _THIS_DIR
    ROOT = PKG_DIR.parent.parent
    if PKG_DIR.parent.name == "tools":
        sys.path.insert(0, str(PKG_DIR.parent))

from agent_board import page  # noqa: E402

failures: list[str] = []


def check(cond, label):
    if cond:
        print(f"  ok   {label}")
    else:
        print(f"  FAIL {label}")
        failures.append(label)


def main() -> int:
    html_path = PKG_DIR / "cockpit.html"
    html = html_path.read_text(encoding="utf-8")
    rendered = page.render('mock"key').decode("utf-8")

    print("[1] 模板渲染与钥匙注入")
    check("__KEY_JS__" not in rendered, "render 后没有模板占位符")
    check('mock\\"key' in rendered, "钥匙按 JSON 字符串注入，防引号断裂")
    check(len(rendered) > 20_000, f"页面完整渲染（{len(rendered)} bytes）")
    head = rendered.split("</head>", 1)[0]
    check("window.__abDensity" in head and "html[data-ui-zoom]" in head, "density 脚本与样式在 <head> 内先于首帧生效")
    check(b"FLOWOPS" in page.render_locked().upper() or len(page.render_locked()) > 1000, "锁定页可独立渲染")
    gw_path = PKG_DIR.parents[1] / "maintenance-gateway.py" if PKG_DIR.parent.name == "tools" else PKG_DIR / "maintenance-gateway.py"
    if gw_path.is_file():
        gateway = gw_path.read_text(encoding="utf-8")
        check('if key.lower() != "content-type":' in gateway, "gzip 页面响应保留压缩后的 Content-Length")

    print("[2] 关键控制台结构")
    for marker in (
        "id=\"task-list\"", "id=\"queue-list\"", "id=\"handoff-list\"", "id=\"active-list\"",
        "id=\"topology\"", "id=\"project-list\"", "id=\"claim-form\"",
        "id=\"deploy-panel\"", "id=\"skills-panel\"", "id=\"engine-panel\"",
        "/_board/api/cockpit", "/_deploy/api/status", "/api/ccp/admin/status",
    ):
        check(marker in html, f"包含 {marker}")
    check("script src=" not in html.lower(), "无外部 JS 依赖")
    check("rel=\"stylesheet\"" not in html.lower(), "无外部 CSS 依赖")
    check("SPRING ADAPTER · OPTIONAL" in html and "authHeaders" in html, "包含可选 Spring 适配器鉴权通道")
    for marker in ("flt-q", "flt-harness", "flt-project", "page-label", "perm-matrix", "data-act=\"assign\"", "contextPackage", "theme-toggle", "prefers-color-scheme"):
        check(marker in html, f"包含协作检索/权限标记 {marker}")
    for marker in ("/_board/api/tasks", "/_board/api/events", "runs/log", "workbench-card", "claim-drawer", "pin-bar", "renderActiveOverview", "clientLineHtml"):
        check(marker in html, f"包含 v1.0 调度台与异步标记 {marker}")
    check("window.prompt(" not in html and "window.confirm(" not in html, "不使用阻塞式 window.prompt/confirm")
    for marker in ("id=\"view-projects\"", "id=\"hub-projects\"", "id=\"hub-clients\"", "id=\"hub-skills\"", "id=\"hub-mcp-errors\"", "id=\"hub-browse\"", "id=\"hub-discovery\"", "/_board/api/projects", "/_board/api/skills/local", "/_board/api/fs/browse", "/_board/api/mcp-errors", "projects/import", "projects/inject", "mcp-errors/report", "mcp-errors/share", "openFolderPicker"):
        check(marker in html, f"包含网关项目/规则/共享中枢标记 {marker}")

    print("[3] 文件预算与 JS 语法")
    lines = len(page.TEMPLATE.read_text(encoding="utf-8").splitlines())
    check(lines <= 2200, f"cockpit.html 行数 {lines} ≤ 2200")
    check("__CLI_SETUP_JS__" not in rendered and "wb-model-list" in rendered and "harnesses/install" in rendered,
          "本地 CLI 接入交互随页面发布")
    for marker in ("renderHarnessCatalog", "harnessCatalogBind", "data-harness-sel", "hc-tabs", "hc-detail", "harnessSelEnsure"):
        check(marker in rendered, f"Harness 中心顶部选择条/详情面板包含 {marker}")
    for marker in ("share-item", "share-check", "skill-group-head", "hub.skillAgentHint", "skills/share", "skillRoots", "sh-workspace", "sh-rail", "skills/dirs/import", "skills/detail"):
        check(marker in rendered, f"共享勾选对齐/分组/agent 调用提示包含 {marker}")
    check("cliSelectedModel()" in rendered and "保存为默认模型" in rendered, "模型下拉支持保存为默认")
    for marker in ("tasks/switch-harness", "openRunInspector", "runs/detail", "runs/open-terminal", "harnesses/open-ide"):
        check(marker in rendered, f"包含执行详情与客户端拉起标记 {marker}")
    for marker in ("openTaskContextStudio", "riBuildTaskContextPackage", "data-context-harness", "data-open-client-harness", "tc-instruction", "data-tc-open-client", "复制完成交接包", "复制未完成交接包"):
        check(marker in rendered, f"包含上下文交接模态框标记 {marker}")
    for marker in ("data-open-chat-harness", "chat/open", "chat/send", "chat/cancel", "chat/permission", "chat/context", "acp-shell", "acpPermissionHtml", "data-acp-start-transfer", "ccRenderWorkbench", "真实客户端对话"):
        check(marker in rendered, f"包含 ACP 多轮对话标记 {marker}")
    for marker in ("harnessBadgeHtml", "harnessIconSvg", "eventHarness", "actorHarness", "harness-ico", "deepseek-harness", "mimo-harness", "console", "unknown"):
        check(marker in rendered, f"包含客户端图标/来源徽标标记 {marker}")
    for marker in ("uiModalBackHtml", "data-ui-modal-back", "cg-context-shell", "cg-context-message", "cg-assign-card", "acp-transfer-shell", "rd-actions", "tc-actions-head"):
        check(marker in rendered, f"交接 UI 层级导航与卡片布局包含 {marker}")
    for marker in ("data-cg-rtab=\"compress\"", "cg-rpanel-compress", "openai-providers", "chat/compress/stream", "openOpenAiProviderModal", "cg-cmp-handoff-go", "cg-cmp-handoff-raw"):
        check(marker in rendered, f"上下文压缩与 OpenAI API 配置包含 {marker}")
    for marker in ("data-cg-edit-msg", "data-cg-resend-msg", "data-cg-fill-input", "data-cg-copy-src", "cg-send-progress", "cgRollbackAndResend", "chat/resend"):
        check(marker in rendered, f"AI 对话交接消息编辑回退重发与上下文复制包含 {marker}")
    for marker in ("cgExtractMessageContextInfo", "cgSentContextCardHtml", "cgOpenMessageContextModal", "data-cg-open-ctx-modal", "cg-mctx-search"):
        check(marker in rendered, f"AI 对话交接续接上下文折叠卡片与可检索模态框包含 {marker}")
    for marker in ("data-view=\"settings\"", "id=\"view-settings\"", "gw-settings-root", "gwSettingsRender", "gwGetSettings", "gws-oai-save", "gws-pwd-save", "gws-pwd-logout", "gws-top-logout", "gws-session-logout", "gws-session-logout-all", "postBoard('auth/password'", "fetchJson('/_board/api/auth/status'", "postBoard('logout'"):
        check(marker in rendered, f"左侧网关设置页面与模型/压缩/密码配置包含 {marker}")
    for marker in ("allharness.cockpit.guide.v2", "cockpit:viewchange", "getTours", "resetOnboardingGuide", "ob-page-tag", "ob-dots", "ob-dismiss-all"):
        check(marker in rendered, f"按页面上下文新手引导包含 {marker}")
    check("api('/_board/" not in rendered and 'api("/_board/' not in rendered, "设置页不再调用未定义的 api() 函数")
    for marker in ("roleCoverage", "暂无已启用的主理人", "暂无已启用的审计者", "e.enabled!==false"):
        check(marker in rendered, f"多 Agent 建群角色缺失提示与 legacy 启用兼容包含 {marker}")
    for marker in ("mas-bubble", "mas-process-fold", "mas-thought-fold", "splitThoughtText", "执行过程", "思考过程"):
        check(marker in rendered, f"多 Agent 微信气泡与过程折叠包含 {marker}")
    for marker in ("mas-quick-project", "mas-head-project", "quick-project-browse", "/room/project", "mas-project-path-preview"):
        check(marker in rendered, f"多 Agent 协作项目快捷绑定与路径预览包含 {marker}")
    for marker in ("__uiSelectEnhanceLoaded", "ui-sel-trigger", "ui-sel-menu", "ui-sel-opt"):
        check(marker in rendered, f"全局精致下拉框增强包含 {marker}")
    for marker in ("mh-subnav", "data-mh-tab=\"inspector\"", "data-mh-tab=\"security\"", "data-mh-tab=\"monitor\"", "id: 'diagnostics'", "/_board/mcp/admin/sessions/terminate"):
        check(marker in rendered, f"MCP 服务 5 工作区控制台包含 {marker}")
    for marker in ("__agentTraceLoaded", "/_board/api/traces", "data-at-filter", "data-at-page", "atOpenAdaptersModal"):
        check(marker in rendered, f"通用多项目智能体链路中心包含 {marker}")
    mcp_hub_js = (PKG_DIR / "cockpit" / "mcp-hub.js").read_text(encoding="utf-8")
    check("window.confirm(" not in mcp_hub_js and "window.prompt(" not in mcp_hub_js, "mcp-hub.js 不使用阻塞式 window.confirm/prompt")
    start = rendered.index("<script>") + len("<script>")
    end = rendered.index("</script>", start)
    script = rendered[start:end]
    node = shutil.which("node")
    if node:
        with tempfile.TemporaryDirectory(prefix="cockpit-js-") as td:
            js = Path(td) / "cockpit.js"
            js.write_text(script, encoding="utf-8")
            proc = subprocess.run([node, "--check", str(js)], capture_output=True, text=True, timeout=15)
            check(proc.returncode == 0, "node --check cockpit JS")
    else:
        print("  skip node 不存在，跳过 JS 语法检查")

    print()
    if failures:
        print(f"FAILED {len(failures)} 项")
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
