#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""网关协作中枢页面自测：模板渲染、关键面板、JS 语法与离线依赖。"""
from __future__ import annotations

import os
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

PKG_DIR = Path(__file__).resolve().parent
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
ROOT = PKG_DIR.parent.parent
if str(PKG_DIR.parent) not in sys.path:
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
    check(b"ALLHARNESS" in page.render_locked().upper() or len(page.render_locked()) > 1000, "锁定页可独立渲染")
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
    for marker in ("mh-nav-btn", "data-mh-tab=\"inspector\"", "data-mh-tab=\"security\"", "data-mh-tab=\"monitor\"", "id: 'diagnostics'", "/_board/mcp/admin/sessions/terminate", "/_board/mcp/admin/logs", "/_board/mcp/admin/logs/detail", "mh-pager", "mh-step-timeline", "id: 'external'", "/_board/mcp/admin/external/adapt", "cg-mcp-picker", "mas-mcp-picker"):
        check(marker in rendered, f"MCP 服务 5 工作区控制台与多协议接入包含 {marker}")
    for marker in ("__abOnChatDelta", "cg-interrupt-btn", "chat/steer", "chat/search"):
        check(marker in rendered, f"60fps 流式对话与跨会话秒搜包含 {marker}")
    for marker in ("cgChainMgr", "/_board/api/chat/chains", "cg-chain-live-bar", "cg-chain-quick-btn", 'data-cg-rtab="chain"'):
        check(marker in rendered, f"链路对话任务执行管理器与中间等待态包含 {marker}")
    cc_js = (PKG_DIR / "cockpit" / "chat-chain.js").read_text(encoding="utf-8")
    check("window.confirm(" not in cc_js and "window.prompt(" not in cc_js, "chat-chain.js 不使用阻塞式 window.confirm/prompt")
    cc_css = (PKG_DIR / "cockpit" / "chat-chain.css").read_text(encoding="utf-8")
    check("#fff" not in cc_css.lower() and "#000" not in cc_css.lower() and "var(--term-bg)" in cc_css and "prefers-reduced-motion" in cc_css, "chat-chain.css 使用主题变量且兼容降动效")
    for marker in ("__agentTraceLoaded", "/_board/api/traces", "data-at-filter", "data-at-page", "atOpenAdaptersModal"):
        check(marker in rendered, f"通用多项目智能体链路中心包含 {marker}")
    for marker in ("__opsJournalLoaded", "/_board/api/ops-logs", "/_board/api/ops-logs/detail", "/_board/api/ops-logs/record", "oj-pager-bar", "oj-table", "data-oj-page", "/_board/api/release-intel/runs", "/_board/api/release-intel/preflight", "md-dora-grid", "md-hist-table", "data-md-preflight", "md-svc-strip", "mdConfirmStop", "data-md-confirm-stop"):
        check(marker in rendered, f"操作审计日志 SQLite 分页与智能发布流水线包含 {marker}")
    for marker in ("__usageTelemetryLoaded", "usage-telemetry-root", "/_board/api/usage", "utTrackUi"):
        check(marker in rendered, f"网关自进化使用日志模块包含 {marker}")
    for fn_name in ("ops-journal.js", "managed-deploy.js"):
        txt = (PKG_DIR / "cockpit" / fn_name).read_text(encoding="utf-8")
        check("window.confirm(" not in txt and "window.prompt(" not in txt, f"{fn_name} 不使用阻塞式 window.confirm/prompt")
    oj_js = (PKG_DIR / "cockpit" / "ops-journal.js").read_text(encoding="utf-8")
    for marker in ("__ojRecordLogOp", "typeof logOp === 'function'", "reqSeq", "oj-page-jump", "uiSelectSync"):
        check(marker in oj_js, f"ops-journal.js 包含分页与 logOp 劫持标记 {marker}")
    oj_css = (PKG_DIR / "cockpit" / "ops-journal.css").read_text(encoding="utf-8")
    check("#fff" not in oj_css.lower() and "#000" not in oj_css.lower() and "var(--term-bg)" in oj_css, "ops-journal.css 使用主题变量且无硬编码黑白底色")
    for marker in (".oj-toolbar .ui-sel", "#view-ops #oplog.oj-mounted > .oj-shell", "oj-page-jump"):
        check(marker in oj_css, f"ops-journal.css 包含筛选框与分页布局修复标记 {marker}")
    mcp_hub_js = (PKG_DIR / "cockpit" / "mcp-hub.js").read_text(encoding="utf-8")
    check("window.confirm(" not in mcp_hub_js and "window.prompt(" not in mcp_hub_js, "mcp-hub.js 不使用阻塞式 window.confirm/prompt")
    for fn_name in ("mcp-external.js", "chat-mcp-picker.js", "collaboration-web.js"):
        txt = (PKG_DIR / "cockpit" / fn_name).read_text(encoding="utf-8")
        check("window.confirm(" not in txt and "window.prompt(" not in txt, f"{fn_name} 不使用阻塞式 window.confirm/prompt")
    rc_js = (PKG_DIR / "cockpit" / "research-cockpit.js").read_text(encoding="utf-8")
    check("window.confirm(" not in rc_js and "window.prompt(" not in rc_js, "research-cockpit.js 不使用阻塞式 window.confirm/prompt")
    rc_css = (PKG_DIR / "cockpit" / "research-cockpit.css").read_text(encoding="utf-8")
    check("#020617" not in rc_css and "#f1f5f9" not in rc_css and "var(--term-bg)" in rc_css and ":disabled" in rc_css, "research-cockpit.css 使用主题变量且包含 :disabled 样式")
    for marker in ("rc-status-line", "mas-web-toggle", "mas-web-cfg-btn", "mas-web-popover", "/web-search/config", "/web-search/test", "bolt:'<path", "data-rc=\"auto-run\"", "data-rc=\"web-search\"", "data-rc=\"quant-bt\""):
        check(marker in rendered, f"多 Agent 科研驾驶舱与联网/量化回测 UI 包含 {marker}")
    for marker in ("abm-menu-fab", "abm-drawer-sheet", "abMobileInit", "is-merged", "abm-wb-backbar", "abm-chat-side-open", "abm-mas-rooms-btn", "abm-mas-rooms-open"):
        check(marker in rendered, f"AllHarness 响应式移动端壳层与折叠抽屉包含 {marker}")
    for marker in ("cg-toggle-fullscreen", "mas-toggle-fullscreen", "data-dialog-fs-toggle", "abDialogFsToggle", "ab-dialog-fs"):
        check(marker in rendered, f"对话框浏览器区域全屏（AI交接/多Agent协作）包含 {marker}")
    for marker in ("abRunCoreRefresh", "abFetchStable", "abInitPerfMode", "abBindLifecycle", "since_rev"):
        check(marker in rendered, f"组件性能与数据加载稳定性标记包含 {marker}")
    for marker in (
        'id="nb-collab"', "mas-nav-unread", "renderRoomClusterHtml", "renderRoomStripHtml",
        "renderHeaderStackHtml", "mas-av-sprite-defs", "MasUnread", "mas-unread-badge",
        "mas-unread-divider", "mas-head-roster-host", "mas-member-pick", "patchRoomList",
        "/_board/api/collaboration", "sinceRev",
    ):
        check(marker in rendered, f"多 Agent 群成员头像簇、未读红标与增量流式性能包含 {marker}")
    collab_js_lines = len((PKG_DIR / "cockpit" / "collaboration.js").read_text(encoding="utf-8").splitlines())
    check(collab_js_lines <= 2200, f"collaboration.js 行数 {collab_js_lines} ≤ 2200")
    kb_js = (PKG_DIR / "cockpit" / "kb-hub.js").read_text(encoding="utf-8")
    kb_js_lines = len(kb_js.splitlines())
    check(kb_js_lines <= 2200, f"kb-hub.js 行数 {kb_js_lines} ≤ 2200")
    for marker in ("kbgDrawOrbVector", "hasRealSize", "imageSmoothingQuality"):
        check(marker in kb_js, f"kb-hub.js 图谱居中与矢量抗锯齿包含 {marker}")
    collab_live_js = (PKG_DIR / "cockpit" / "collaboration-live.js").read_text(encoding="utf-8")
    for marker in ("masEnhanceRichHtml", "MAS_TONE_RE", "mas-em-", "mas-bq-", "mas-tag-"):
        check(marker in collab_live_js, f"collaboration-live.js 多彩重点标注包含 {marker}")
    collab_js_txt = (PKG_DIR / "cockpit" / "collaboration.js").read_text(encoding="utf-8")
    check("mas-messages-stage" in collab_js_txt, "collaboration.js 使用 mas-messages-stage 隔离回到底部按钮")
    collab_css = (PKG_DIR / "cockpit" / "collaboration.css").read_text(encoding="utf-8")
    check(".mas-messages-stage" in collab_css and "bottom:122px" not in collab_css, "collaboration.css 回到底部按钮不再硬编码 bottom:122px")
    for marker in (".mas-em-emerald", ".mas-hl-amber", ".mas-tag-rose", ".mas-bq-emerald"):
        check(marker in collab_css, f"collaboration.css 多彩重点标注样式包含 {marker}")
    web_js = (PKG_DIR / "cockpit" / "collaboration-web.js").read_text(encoding="utf-8")
    check("'body' in r" in web_js and "window.t(" not in web_js, "collaboration-web.js 正确解包 fetchJson.body 且不误调 window.t")
    for marker in (
        "MasPersonalAvatar", "PERSONAL_CATALOG", "commander-aurora", "renderUserSvg",
        "mas-self-pill", "MasPerf", "__masRichCache", "readFullRoomCache", "content-visibility:auto",
    ):
        check(marker in rendered, f"多 Agent 精美个人头像与十倍性能加速包含 {marker}")
    chat_js_lines = len((PKG_DIR / "cockpit" / "chat-console.js").read_text(encoding="utf-8").splitlines())
    check(chat_js_lines <= 2200, f"chat-console.js 行数 {chat_js_lines} ≤ 2200")
    for marker in ("AbDialogQNav", "cgQNav", "MasQNav", "cg-qnav", "mas-qnav", "/_board/api/chat/messages", "cg-thread-stage"):
        check(marker in rendered, f"双对话窗口共用提问引导器包含 {marker}")
    qnav_js = (PKG_DIR / "cockpit" / "dialog-qnav.js").read_text(encoding="utf-8")
    check("window.confirm(" not in qnav_js and "window.prompt(" not in qnav_js, "dialog-qnav.js 不使用阻塞式 window.confirm/prompt")
    qnav_css = (PKG_DIR / "cockpit" / "dialog-qnav.css").read_text(encoding="utf-8")
    check("#fff" not in qnav_css.lower() and "#000" not in qnav_css.lower() and 'data-perf="eco"' in qnav_css, "dialog-qnav.css 使用主题变量且兼容 eco 低配档")
    chat_perf_js = (PKG_DIR / "cockpit" / "chat-perf.js").read_text(encoding="utf-8")
    check("window.confirm(" not in chat_perf_js and "window.prompt(" not in chat_perf_js, "chat-perf.js 不使用阻塞式 window.confirm/prompt")
    for marker in ("window.CgPerf", "writeSessionCache", "hydrateColdStart", "lastRenderSig"):
        check(marker in rendered, f"AI 对话交接 10x 性能优化标记包含 {marker}")
    wt_js = (PKG_DIR / "cockpit" / "worktree-panel.js").read_text(encoding="utf-8")
    check("window.confirm(" not in wt_js and "window.prompt(" not in wt_js, "worktree-panel.js 不使用阻塞式 window.confirm/prompt")
    for marker in ("allharness.wt.orphansHidden.v1", "data-wt-orphan-toggle", "data-wt-orphan-ignore", "wt-orphan-list", "data-wt-orphan-delete", "data-wt-orphan-gc", "wtIsCodexHistory"):
        check(marker in wt_js, f"worktree-panel.js 游离 Worktree 隐藏/滚动/自维护/删除标记包含 {marker}")
    sel_js = (PKG_DIR / "cockpit" / "select-enhance.js").read_text(encoding="utf-8")
    check("parent.classList.contains('ui-sel')" in sel_js, "select-enhance.js 复用克隆容器避免最大化下拉按钮重叠错位")
    chat_js_txt = (PKG_DIR / "cockpit" / "chat-console.js").read_text(encoding="utf-8")
    check("var chat = res.body.chat;" in chat_js_txt, "chat-console.js cgRefreshDetail 正确声明 var chat = res.body.chat")
    check("mode==='around'?'around':(reset?'reset':'append')" in collab_js_txt, "collaboration.js applyRoomDetail around 模式不误传 reset")
    check(collab_js_txt.count("if(!reset&&hasMoreNewer)") == 2, "collaboration.js 仅 loadRoom 保留 if(!reset&&hasMoreNewer)，不误注入其他分页函数")
    tb_css = (PKG_DIR / "cockpit" / "collaboration-task-banner.css").read_text(encoding="utf-8")
    check(".mas-tb-card::before" not in tb_css, "collaboration-task-banner.css 禁用左侧加粗边框装饰条")
    check("border-left:3px" not in collab_css, "collaboration.css 禁用 3px 左侧加粗边框装饰条")
    collab_perf_js = (PKG_DIR / "cockpit" / "collaboration-perf.js").read_text(encoding="utf-8")
    for marker in ("window.MasHistory", "VISIBLE_BATCH_SIZE", "IDLE_HIDE_MS", "fetchOlderBatch", "checkIdleAutoHide", "isNetErr"):
        check(marker in rendered, f"多 Agent 协作十条分批加载与30分钟静默收起及断连自愈包含 {marker}")
    for forbidden in ("30分钟无操作", "自动隐藏历史", "静默收起"):
        check(forbidden not in collab_js_txt and forbidden not in collab_perf_js, f"前端界面不泄露后台设计提示 {forbidden}")
    for marker in ("MasDagUi", "enhanceInspectorDom", "mas-dag-svg", "abSchedulePeriodic", "export-exp", "MasExpertsHelper", "KbHubHelpers"):
        check(marker in rendered, f"全链路审计升级标记包含 {marker}")
    room_menu_js = (PKG_DIR / "cockpit" / "collaboration-room-menu.js").read_text(encoding="utf-8")
    room_menu_css = (PKG_DIR / "cockpit" / "collaboration-room-menu.css").read_text(encoding="utf-8")
    check("window.confirm(" not in room_menu_js and "window.prompt(" not in room_menu_js, "collaboration-room-menu.js 不使用阻塞式 window.confirm/prompt")
    for marker in ("window.MasRoomMenu", "/room/duplicate", "openDuplicateModal", "openDeleteModal", "openTrashModal", "mas-ctx-menu"):
        check(marker in rendered, f"多Agent协作右键复制与回收站标记包含 {marker}")
    check(".mas-ctx-menu" in room_menu_css and ".mas-trash-bar" in room_menu_css, "collaboration-room-menu.css 包含右键菜单与回收站提示样式")
    collab_lines = len(collab_js_txt.splitlines())
    check(collab_lines <= 2200, f"collaboration.js 行数 {collab_lines} ≤ 2200")
    sjson_js_txt = (PKG_DIR / "cockpit" / "collaboration-stream-json.js").read_text(encoding="utf-8")
    sjson_css_txt = (PKG_DIR / "cockpit" / "collaboration-stream-json.css").read_text(encoding="utf-8")
    collab_live_lines = len((PKG_DIR / "cockpit" / "collaboration-live.js").read_text(encoding="utf-8").splitlines())
    check(collab_live_lines <= 2200, f"collaboration-live.js 行数 {collab_live_lines} ≤ 2200")
    check("window.confirm(" not in sjson_js_txt and "window.prompt(" not in sjson_js_txt, "collaboration-stream-json.js 不使用阻塞式 window.confirm/prompt")
    check("border-left:3px" not in sjson_css_txt and "#fff" not in sjson_css_txt.lower() and "#000" not in sjson_css_txt.lower(), "collaboration-stream-json.css 禁用左侧粗边与硬编码黑白")
    check('data-perf="eco"' in sjson_css_txt and "prefers-reduced-motion" in sjson_css_txt, "collaboration-stream-json.css 支持 eco 与 reduced-motion")
    for marker in ("MasStreamJson", ".mas-sjson-card"):
        check(marker in rendered, f"多Agent协作结构化JSON流式渲染包含 {marker}")
    mhe_js_txt = (PKG_DIR / "cockpit" / "mcp-external.js").read_text(encoding="utf-8")
    mhe_css_txt = (PKG_DIR / "cockpit" / "mcp-external.css").read_text(encoding="utf-8")
    mh_js_txt = (PKG_DIR / "cockpit" / "mcp-hub.js").read_text(encoding="utf-8")
    check("window.confirm(" not in mhe_js_txt and "window.prompt(" not in mhe_js_txt, "mcp-external.js 不使用阻塞式 window.confirm/prompt")
    check("window.confirm(" not in mh_js_txt and "window.prompt(" not in mh_js_txt, "mcp-hub.js 不使用阻塞式 window.confirm/prompt")
    for marker in (
        "exposeInGateway",
        "/_board/mcp/admin/external/expose",
        "/_board/mcp/admin/external/heal",
        "/_board/mcp/admin/external/agents/expose",
        "renderFederationStrip",
        "renderLocalAgentsPanel",
        "mhe-local-agents-card",
        "mhe-agent-toolbar",
        "mhe-agent-ps",
        "agent-expose-all",
        "agent-unexpose-all",
        "mhe-agent-pager",
        "isBusyEditing",
    ):
        check(marker in rendered, f"MCP 网关聚合开放与自愈标记包含 {marker}")
    check(".mhe-fed-bar" in mhe_css_txt and ".mhe-agent-grid" in mhe_css_txt, "mcp-external.css 包含聚合控制条与本机Agent样式")
    check(
        ".mhe-agent-toolbar" in mhe_css_txt
        and ".mhe-agent-iso-wrap .ui-sel" in mhe_css_txt
        and ".mhe-agent-foot" in mhe_css_txt
        and ".mhe-page-nums" in mhe_css_txt,
        "mcp-external.css 包含本机Agent分页、对齐与底部统计样式",
    )
    for fname, txt in (("mcp-external.js", mhe_js_txt), ("mcp-hub.js", mh_js_txt)):
        flines = len(txt.splitlines())
        check(flines <= 2200, f"{fname} 行数 {flines} ≤ 2200")
    gws_js_txt = (PKG_DIR / "cockpit" / "gateway-settings.js").read_text(encoding="utf-8")
    gws_css_txt = (PKG_DIR / "cockpit" / "gateway-settings.css").read_text(encoding="utf-8")
    gws_lines = len(gws_js_txt.splitlines())
    check(gws_lines <= 2200, f"gateway-settings.js 行数 {gws_lines} ≤ 2200")
    check("window.confirm(" not in gws_js_txt and "window.prompt(" not in gws_js_txt, "gateway-settings.js 不使用阻塞式 window.confirm/prompt")
    check("abc123" not in gws_js_txt, "gateway-settings.js 不在前端文案明文暴露初始口令")
    for marker in (
        "gws-deck",
        "gws-kpi-band",
        "gws-models-split",
        "gws-bento-2",
        "gws-search",
        "gwSanitizeSettings",
        "gwsConfirmDeleteProvider",
        "data-gws-perf",
        "gws-pwd-bars",
        "settings-deck",
    ):
        check(marker in rendered, f"网关设置控制面升级标记包含 {marker}")
    check(
        "#fff" not in gws_css_txt.lower()
        and "#000" not in gws_css_txt.lower()
        and "border-left:3px" not in gws_css_txt.lower()
        and 'data-perf="eco"' in gws_css_txt
        and "prefers-reduced-motion" in gws_css_txt,
        "gateway-settings.css 使用主题变量且支持 eco 与 reduced-motion",
    )
    start = rendered.index("<script>") + len("<script>")
    end = rendered.index("</script>", start)
    script = rendered[start:end]
    node = shutil.which("node")
    if node:
        with tempfile.TemporaryDirectory(prefix="cockpit-js-") as td:
            js = Path(td) / "cockpit.js"
            js.write_text(script, encoding="utf-8")
            proc = subprocess.run(
                [node, "--check", str(js)],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=_CREATE_NO_WINDOW,
            )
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
