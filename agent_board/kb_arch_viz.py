"""Interactive, zero-CDN HTML5 Architecture Diagram builder & smart spec generator."""
from __future__ import annotations

import json
from typing import Any

_KNOWN_MODULE_DESC: dict[str, tuple[str, str, str]] = {
    "frontend": ("Web 前端工作台", "UI", "前端交互界面，承接用户操作、图表与驾驶舱视图。"),
    "app": ("主业务应用入口", "App", "主服务与静态资源托管入口，聚合各业务模块。"),
    "auth": ("认证与权限中心", "Auth", "账号登录、令牌鉴权、角色权限与会话安全控制。"),
    "admin": ("后台管理与配置", "Admin", "系统设置、用户管理、审计与运维配置接口。"),
    "core": ("核心编排与任务引擎", "Core", "工作流编排、调度执行、基础服务与通用基础设施。"),
    "common": ("公共契约与基础库", "Common", "跨模块共享 DTO、异常体系、工具类与统一响应契约。"),
    "api": ("接口与服务层", "API", "REST/RPC 接口定义、请求校验与领域服务编排。"),
    "web": ("Web 服务入口", "Web", "Web 控制器、静态资源托管与路由分发。"),
    "worker": ("后台任务与队列", "Worker", "异步消费、定时调度与后台批处理执行器。"),
    "research-lab": ("研究与实验沙箱", "Research", "离线实验、评估脚本与影子账本评估。"),
    "tools": ("工程工具与自动化脚本", "Tools", "审计闸门、部署队列、E2E 冒烟与上下文索引工具链。"),
    "backend": ("后端核心服务", "Backend", "核心业务 API、领域服务与数据访问层。"),
    "packages": ("模块化子包集合", "Packages", "Monorepo 可复用子包与共享组件库。"),
    "services": ("领域微服务集合", "Services", "独立领域服务与下游适配器模块。"),
    "stock": ("资金雷达与量化策略", "Strategy", "股票行情、资金流评分、扫雷与策略回测核心业务。"),
}


def _match_module_role(mod_name: str) -> tuple[str, str, str] | None:
    low = mod_name.lower()
    if low in _KNOWN_MODULE_DESC:
        return _KNOWN_MODULE_DESC[low]
    for suffix, key in (("-app", "app"), ("-auth", "auth"), ("-admin", "admin"), ("-core", "core"), ("-common", "common"), ("-api", "api"), ("-web", "web"), ("-worker", "worker"), ("-stock", "stock")):
        if low.endswith(suffix):
            return _KNOWN_MODULE_DESC[key]
    return None


def _safe_json_for_script(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False).replace("</", "<\\/")


def build_default_arch_spec(scan: dict[str, Any]) -> dict[str, Any]:
    """Generate a rich, repository-grounded architecture spec from project scan output."""
    proj = str(scan.get("projectKey") or "project")
    stacks = list(scan.get("stacks") or [])
    raw_mods = list(scan.get("modules") or [])
    top_dirs = {d["name"]: int(d.get("files") or 0) for d in (scan.get("topDirs") or []) if isinstance(d, dict)}
    hot_mods = {m: int(c) for m, c in (scan.get("hotModules") or [])}
    hot_files = [f for f, _ in (scan.get("hotFiles") or [])]

    def _files_for(prefix: str, fallback: list[str] | None = None) -> list[str]:
        matched = [f for f in hot_files if f == prefix or f.startswith(prefix + "/")]
        if matched:
            return matched[:5]
        return list(fallback or [])[:5]

    def _heat_for(mod_name: str) -> int:
        total = 0
        for hm, cnt in hot_mods.items():
            if hm == mod_name or hm.startswith(mod_name + "/"):
                total += cnt
        return total

    nodes: list[dict[str, Any]] = []
    flows: list[dict[str, Any]] = []

    # Layer 1: Entry / Clients
    has_frontend = "frontend" in top_dirs or any(s in stacks for s in ("Vue 3", "React", "Vite"))
    if has_frontend:
        fe_stack = " / ".join([s for s in stacks if s in ("Vue 3", "React", "Vite", "Node.js")] or ["Web UI"])
        nodes.append({
            "id": "ui-web",
            "layer": "entry",
            "icon": "browser",
            "title": "Web 前端工作台",
            "code": "frontend",
            "subtitle": f"{fe_stack} · {top_dirs.get('frontend', 0)} 文件" if top_dirs.get("frontend") else fe_stack,
            "badge": "Web UI",
            "files": _files_for("frontend", ["frontend/package.json"]),
            "desc": _KNOWN_MODULE_DESC["frontend"][2],
        })
    nodes.append({
        "id": "ui-clients",
        "layer": "entry",
        "icon": "terminal",
        "title": "多 Harness / CLI 客户端",
        "code": "CLI / MCP",
        "subtitle": "Codex · Devin · Claude · Gemini · MCP",
        "badge": "Clients",
        "files": [f for f in ("AGENTS.md", "CLAUDE.md", "GEMINI.md") if f in (scan.get("entryDocs") or {})][:4],
        "desc": "通过规则注入、MCP 与 CLI 接入网关的各类 AI 编码客户端与开发者终端。",
    })

    # Layer 2: Gateway & Orchestration
    has_agent_board = any("agent_board" in f for f in hot_files)
    nodes.append({
        "id": "gw-hub",
        "layer": "gateway",
        "icon": "hub",
        "title": "AllHarness 协作网关" if has_agent_board else "API 网关与路由层",
        "code": "agent_board" if has_agent_board else "gateway",
        "subtitle": "任务板 · 锁队列 · 知识库 · 部署门禁" if has_agent_board else "请求路由 · 鉴权 · 限流",
        "badge": "Gateway",
        "files": _files_for("tools/agent_board", ["tools/agent_board/server.py", "tools/agent_board/kb_wiki.py"]),
        "desc": "统一调度多 Agent 协作、文件作用域防冲突、知识库检索与安全发布队列。",
    })
    app_mods = [m for m in raw_mods if m.lower() in ("app", "auth") or m.lower().endswith(("-app", "-auth"))]
    if app_mods:
        app_files: list[str] = []
        for am in app_mods:
            app_files.extend(_files_for(am))
        nodes.append({
            "id": "gw-app",
            "layer": "gateway",
            "icon": "shield",
            "title": "业务应用与鉴权入口",
            "code": " · ".join(app_mods[:3]),
            "subtitle": "主服务路由 · 登录鉴权 · REST API",
            "badge": "App API",
            "files": app_files[:5] or ["pom.xml"],
            "desc": "主应用与认证鉴权入口，承接前端业务请求并分发至领域服务。",
        })

    # Layer 3: Core Domain & Engine Modules
    skip_dirs = {"docs", "doc", "work", "data", "tmp", "runs", "reports", "demos", "frontend", *app_mods}
    candidate_mods: list[str] = []
    for m in raw_mods:
        if m not in skip_dirs and m not in candidate_mods:
            candidate_mods.append(m)
    for dname in ("research-lab", "tools", "backend"):
        if dname in top_dirs and dname not in candidate_mods:
            candidate_mods.append(dname)
    if not candidate_mods:
        for dname in top_dirs:
            if dname not in skip_dirs and dname not in candidate_mods:
                candidate_mods.append(dname)
    core_mods = candidate_mods[:5] or ["core-engine"]

    core_ids: list[str] = []
    for idx, m in enumerate(core_mods):
        nid = f"core-{idx}"
        core_ids.append(nid)
        known = _match_module_role(m)
        heat = _heat_for(m)
        fcount = top_dirs.get(m, 0)
        if heat:
            sub_text = f"近30天 {heat} 次变更"
        elif fcount:
            sub_text = f"{fcount} 个文件"
        else:
            sub_text = "核心业务与引擎模块"
        nodes.append({
            "id": nid,
            "layer": "core",
            "icon": "cpu" if "stock" in m or "research" in m else "cube",
            "title": known[0] if known else m,
            "code": m,
            "subtitle": sub_text,
            "badge": known[1] if known else ("Hot" if heat >= 5 else "Module"),
            "files": _files_for(m),
            "desc": known[2] if known else f"项目 `{proj}` 核心业务/工程模块 `{m}`。",
        })

    # Layer 4: Persistence, Knowledge Base & Data Stores
    nodes.append({
        "id": "data-kb",
        "layer": "data",
        "icon": "book",
        "title": "轻量知识库与 Wiki",
        "code": "kb_store · FTS5",
        "subtitle": "Markdown 真相源 + SQLite 全文检索",
        "badge": "KB / Wiki",
        "files": ["tools/agent_board/kb_store.py", "tools/agent_board/kb_engine.py", "tools/agent_board/kb_wiki.py"],
        "desc": "按项目隔离的原子知识卡、Wiki 笔记与双语混合检索索引，支持夜间自治理。",
    })
    nodes.append({
        "id": "data-store",
        "layer": "data",
        "icon": "database",
        "title": "业务数据与状态存储",
        "code": "SQLite WAL",
        "subtitle": "任务板状态 · 行情/回测 · 审计日志",
        "badge": "Storage",
        "files": _files_for("data", ["tools/agent_board/storage.py"]),
        "desc": "持久化任务板状态、审计日志、业务数据与实验产物。",
    })

    # Flows with clear labels & kinds
    if has_frontend:
        if any(n["id"] == "gw-app" for n in nodes):
            flows.append({"from": "ui-web", "to": "gw-app", "label": "REST 业务请求", "kind": "request"})
            flows.append({"from": "ui-web", "to": "gw-hub", "label": "驾驶舱 / SSE", "kind": "request"})
        else:
            flows.append({"from": "ui-web", "to": "gw-hub", "label": "UI / API 请求", "kind": "request"})
    flows.append({"from": "ui-clients", "to": "gw-hub", "label": "MCP / 协作调度", "kind": "request"})

    has_gw_app = any(n["id"] == "gw-app" for n in nodes)
    for nid, m in zip(core_ids, core_mods):
        if has_gw_app and m.startswith("ops-"):
            flows.append({"from": "gw-app", "to": nid, "label": "领域调用", "kind": "request"})
        else:
            flows.append({"from": "gw-hub", "to": nid, "label": "任务编排/校验", "kind": "request"})
        if m == "tools":
            flows.append({"from": nid, "to": "data-kb", "label": "知识沉淀/索引", "kind": "data"})
        else:
            flows.append({"from": nid, "to": "data-store", "label": "数据读写/落库", "kind": "data"})

    flows.append({"from": "gw-hub", "to": "data-kb", "label": "L0/L1 检索注入", "kind": "data"})
    flows.append({"from": "data-kb", "to": "gw-hub", "label": "夜间治理/漂移体检", "kind": "event"})
    flows.append({"from": "data-store", "to": "gw-hub", "label": "状态同步/审计", "kind": "event"})

    return {
        "title": f"{proj} 系统架构与数据流全景图",
        "subtitle": " · ".join(stacks[:5]) if stacks else "Multi-Module Architecture",
        "layers": [
            {"id": "entry", "label": "① 接入入口", "desc": "用户与客户端从这里进入"},
            {"id": "gateway", "label": "② 网关与调度", "desc": "统一鉴权、协作与路由中枢"},
            {"id": "core", "label": "③ 核心引擎", "desc": "各业务领域与工程执行模块"},
            {"id": "data", "label": "④ 数据与知识库", "desc": "状态存储、检索与长期沉淀"},
        ],
        "nodes": nodes,
        "flows": flows,
    }


def build_animated_architecture_html(project_key: str, arch_spec: dict[str, Any]) -> str:
    """Render an offline, zero-CDN interactive 2D node-card & connector flowchart."""
    spec_json = _safe_json_for_script(arch_spec)
    safe_proj = _safe_json_for_script(project_key)
    safe_title = (
        str(project_key or "Project")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{safe_title} · 系统架构全景图</title>
<style>
:root{{
  --bg:#070d1a;--grid:rgba(148,163,184,.14);--panel:rgba(15,23,42,.9);--panel-solid:#0f172a;
  --card:rgba(20,30,54,.96);--card-hover:rgba(28,42,74,.99);--line:rgba(148,163,184,.2);
  --ink:#f1f5f9;--dim:#94a3b8;--accent:#60a5fa;
  --req:#38bdf8;--data:#34d399;--evt:#c084fc;
  --c-entry:#38bdf8;--c-gateway:#818cf8;--c-core:#34d399;--c-data:#f59e0b;--c-other:#c084fc;
  --pill-bg:rgba(15,23,42,.95);--shadow:0 14px 34px -14px rgba(2,6,23,.8);
}}
html[data-theme="light"]{{
  --bg:#f4f7fb;--grid:rgba(100,116,139,.18);--panel:rgba(255,255,255,.94);--panel-solid:#ffffff;
  --card:#ffffff;--card-hover:#ffffff;--line:rgba(15,23,42,.13);
  --ink:#0f172a;--dim:#475569;--accent:#2563eb;
  --req:#0284c7;--data:#059669;--evt:#7c3aed;
  --c-entry:#0284c7;--c-gateway:#4f46e5;--c-core:#059669;--c-data:#d97706;--c-other:#7c3aed;
  --pill-bg:rgba(255,255,255,.98);--shadow:0 10px 26px -12px rgba(15,23,42,.16);
}}
*{{box-sizing:border-box}}
html,body{{margin:0;padding:0;width:100%;height:100%;overflow:hidden;background:var(--bg);color:var(--ink);font:13px/1.45 "Inter","PingFang SC","Microsoft YaHei",system-ui,sans-serif}}
body{{display:flex;flex-direction:column}}
.topbar{{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;padding:10px 14px;background:var(--panel);backdrop-filter:blur(10px);border-bottom:1px solid var(--line);z-index:20}}
.brand{{display:flex;align-items:center;gap:10px;min-width:0}}
.brand-dot{{width:10px;height:10px;border-radius:50%;background:linear-gradient(135deg,var(--req),var(--evt));box-shadow:0 0 12px var(--req);flex:none}}
.title-wrap{{min-width:0}}
.title{{font-weight:750;font-size:14px;letter-spacing:-.01em;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.subtitle{{font-size:11px;color:var(--dim);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.controls{{display:flex;flex-wrap:wrap;align-items:center;gap:8px}}
.pills{{display:flex;gap:4px;padding:3px;border-radius:10px;background:color-mix(in srgb,var(--line) 40%,transparent);border:1px solid var(--line)}}
.pill{{display:inline-flex;align-items:center;gap:5px;padding:4px 9px;border-radius:7px;border:1px solid transparent;background:transparent;color:var(--dim);font:inherit;font-size:11.5px;font-weight:600;cursor:pointer;transition:all .15s}}
.pill:hover{{color:var(--ink);background:color-mix(in srgb,var(--accent) 10%,transparent)}}
.pill.active{{background:var(--card);border-color:color-mix(in srgb,var(--accent) 45%,var(--line));color:var(--ink);box-shadow:0 2px 8px rgba(0,0,0,.12)}}
.dot{{width:7px;height:7px;border-radius:50%;display:inline-block}}
.search{{width:148px;padding:5px 9px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink);font:inherit;font-size:12px;outline:none;transition:border-color .15s,width .15s}}
.search:focus{{border-color:var(--accent);width:182px}}
.zoom-box{{display:flex;align-items:center;gap:3px;padding:2px 4px;border-radius:8px;border:1px solid var(--line);background:var(--card)}}
.zbtn{{border:none;background:transparent;color:var(--dim);font:inherit;font-size:12px;font-weight:700;padding:3px 7px;border-radius:6px;cursor:pointer;white-space:nowrap}}
.zbtn:hover{{color:var(--ink);background:color-mix(in srgb,var(--accent) 14%,transparent)}}
.zval{{font-size:11px;font-family:ui-monospace,Consolas,monospace;color:var(--dim);min-width:38px;text-align:center}}
.viewport{{position:relative;flex:1;overflow:hidden;cursor:grab;background-image:radial-gradient(var(--grid) 1.25px,transparent 1.25px);background-size:22px 22px}}
.viewport.panning{{cursor:grabbing}}
.world{{position:absolute;left:0;top:0;transform-origin:0 0;will-change:transform;padding:24px}}
.canvas{{position:relative}}
svg.wires{{position:absolute;inset:0;width:100%;height:100%;overflow:visible;pointer-events:none;z-index:4}}
.stage-guide{{position:absolute;pointer-events:none;z-index:1;border-color:color-mix(in srgb,var(--line) 70%,transparent)}}
.stage-guide.v{{top:14px;bottom:14px;width:0;border-left:1px dashed color-mix(in srgb,var(--line) 75%,transparent)}}
.stage-guide.h{{left:14px;right:14px;height:0;border-top:1px dashed color-mix(in srgb,var(--line) 75%,transparent)}}
.stage-header{{position:absolute;z-index:3;pointer-events:none;display:flex;flex-direction:column;gap:3px;max-width:228px}}
.stage-pill{{display:inline-flex;align-items:center;gap:6px;align-self:flex-start;padding:3px 10px;border-radius:999px;font-size:11px;font-weight:750;letter-spacing:.02em;color:var(--lc,var(--accent));background:color-mix(in srgb,var(--lc,var(--accent)) 13%,var(--panel-solid));border:1px solid color-mix(in srgb,var(--lc,var(--accent)) 36%,transparent);box-shadow:0 4px 12px -6px rgba(0,0,0,.35)}}
.stage-desc{{font-size:11px;color:var(--dim);padding-left:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.node-card{{position:absolute;width:228px;z-index:6;padding:12px 13px 10px;border-radius:13px;border:1px solid color-mix(in srgb,var(--lc,var(--accent)) 28%,var(--line));background:var(--card);box-shadow:var(--shadow);cursor:grab;user-select:none;transition:border-color .16s ease,box-shadow .16s ease,opacity .18s ease,background .16s ease}}
.node-card::before{{content:"";position:absolute;left:12px;right:12px;top:0;height:3px;border-radius:0 0 4px 4px;background:var(--lc,var(--accent))}}
.node-card:hover{{background:var(--card-hover);border-color:var(--lc,var(--accent));box-shadow:0 16px 32px -14px color-mix(in srgb,var(--lc,var(--accent)) 55%,transparent)}}
.node-card.dragging{{cursor:grabbing;z-index:15;box-shadow:0 22px 42px -14px rgba(0,0,0,.55)}}
.node-card.sel{{border-color:var(--lc,var(--accent));box-shadow:0 0 0 2px color-mix(in srgb,var(--lc,var(--accent)) 38%,transparent),0 18px 34px -14px var(--lc,var(--accent));z-index:10}}
.node-card.rel{{border-color:color-mix(in srgb,var(--lc,var(--accent)) 68%,var(--line));z-index:8}}
.node-card.dim{{opacity:.24;filter:saturate(.45)}}
.node-card.match{{box-shadow:0 0 0 2px #f59e0b,0 12px 26px -10px #f59e0b}}
.node-top{{display:flex;align-items:flex-start;justify-content:space-between;gap:8px;margin-bottom:6px;margin-top:2px}}
.node-id-row{{display:flex;align-items:center;gap:8px;min-width:0}}
.nico{{width:28px;height:28px;border-radius:9px;display:grid;place-items:center;flex:none;color:var(--lc,var(--accent));background:color-mix(in srgb,var(--lc,var(--accent)) 15%,transparent);border:1px solid color-mix(in srgb,var(--lc,var(--accent)) 30%,transparent)}}
.nico svg{{width:15px;height:15px;stroke:currentColor;fill:none;stroke-width:1.85;stroke-linecap:round;stroke-linejoin:round}}
.node-title-wrap{{min-width:0}}
.node-title{{font-weight:740;font-size:13px;line-height:1.25;word-break:break-word;color:var(--ink)}}
.node-code{{font-family:ui-monospace,Consolas,monospace;font-size:10.5px;color:var(--dim);margin-top:1px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.badge{{flex:none;font-size:10px;font-weight:680;padding:2px 7px;border-radius:999px;border:1px solid color-mix(in srgb,var(--lc,var(--accent)) 35%,var(--line));color:var(--lc,var(--accent));background:color-mix(in srgb,var(--lc,var(--accent)) 10%,transparent)}}
.node-sub{{font-size:11.5px;color:var(--dim);line-height:1.4;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}}
.node-foot{{display:flex;align-items:center;justify-content:space-between;margin-top:9px;padding-top:6px;border-top:1px dashed var(--line);font-size:10.5px;color:var(--dim)}}
.port{{position:absolute;width:10px;height:10px;border-radius:50%;background:var(--card);border:2px solid var(--lc,var(--accent));box-shadow:0 0 0 2px var(--bg);pointer-events:none;z-index:7}}
.canvas[data-layout="LR"] .port.in{{left:-5px;top:50%;transform:translateY(-50%)}}
.canvas[data-layout="LR"] .port.out{{right:-5px;top:50%;transform:translateY(-50%)}}
.canvas[data-layout="TB"] .port.in{{top:-5px;left:50%;transform:translateX(-50%)}}
.canvas[data-layout="TB"] .port.out{{bottom:-5px;left:50%;transform:translateX(-50%)}}
.wire{{fill:none;stroke-width:2.1;opacity:.82;transition:opacity .18s,stroke-width .18s}}
.wire.hi{{stroke-width:3;opacity:1;filter:drop-shadow(0 0 7px currentColor)}}
.wire.dim{{opacity:.11}}
.wire.anim{{stroke-dasharray:7 5;animation:flow 1.3s linear infinite}}
.wlabel{{transition:opacity .18s}}
.wlabel.dim{{opacity:.12}}
.wlabel rect{{fill:var(--pill-bg);stroke-width:1.1}}
.wlabel text{{fill:var(--ink);font-size:10.5px;font-weight:620;font-family:"Inter","PingFang SC","Microsoft YaHei",sans-serif}}
html[data-eco="1"] .wire.anim,html[data-paused="1"] .wire.anim{{animation:none;stroke-dasharray:none}}
@media(prefers-reduced-motion:reduce){{.wire.anim{{animation:none;stroke-dasharray:none}}}}
@keyframes flow{{to{{stroke-dashoffset:-24}}}}
.drawer{{position:fixed;right:16px;top:64px;bottom:16px;width:min(360px,calc(100vw - 32px));overflow:auto;padding:16px;border-radius:14px;border:1px solid color-mix(in srgb,var(--accent) 45%,var(--line));background:var(--panel);backdrop-filter:blur(14px);box-shadow:0 20px 50px rgba(0,0,0,.42);z-index:30;display:none;flex-direction:column;gap:12px}}
.drawer.open{{display:flex}}
.dr-head{{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;padding-bottom:10px;border-bottom:1px solid var(--line)}}
.dr-title{{font-size:15px;font-weight:760}}
.dr-sec-title{{font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;color:var(--dim);margin-bottom:6px}}
.ref{{display:inline-block;margin:0 5px 5px 0;padding:3px 7px;border-radius:6px;background:var(--card);border:1px solid var(--line);font-family:ui-monospace,Consolas,monospace;font-size:11px;color:var(--ink)}}
.rel-list{{display:flex;flex-direction:column;gap:5px}}
.rel-btn{{display:flex;align-items:center;justify-content:space-between;gap:8px;width:100%;text-align:left;padding:6px 9px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink);font:inherit;font-size:12px;cursor:pointer}}
.rel-btn:hover{{border-color:var(--accent)}}
.hint-bar{{position:fixed;left:16px;bottom:14px;padding:5px 11px;border-radius:999px;background:var(--panel);border:1px solid var(--line);font-size:11px;color:var(--dim);z-index:15;pointer-events:none}}
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <span class="brand-dot"></span>
    <div class="title-wrap">
      <div class="title" id="hdr"></div>
      <div class="subtitle" id="subhdr"></div>
    </div>
  </div>
  <div class="controls">
    <div class="pills" id="filters">
      <button class="pill active" data-kind="all">全部流向</button>
      <button class="pill" data-kind="request"><span class="dot" style="background:var(--req)"></span>请求主链</button>
      <button class="pill" data-kind="data"><span class="dot" style="background:var(--data)"></span>数据/知识</button>
      <button class="pill" data-kind="event"><span class="dot" style="background:var(--evt)"></span>后台/治理</button>
    </div>
    <input class="search" id="search" type="search" placeholder="定位模块/文件…">
    <div class="zoom-box">
      <button class="zbtn" id="z-layout" title="切换横向/纵向连线布局">横向</button>
      <button class="zbtn" id="z-reset" title="恢复自动排版">重排</button>
      <button class="zbtn" id="z-out" title="缩小">−</button>
      <span class="zval" id="z-val">100%</span>
      <button class="zbtn" id="z-in" title="放大">+</button>
      <button class="zbtn" id="z-fit" title="适应画布">适应</button>
      <button class="zbtn" id="z-anim" title="暂停/开启动画">动效</button>
    </div>
  </div>
</header>
<main class="viewport" id="viewport">
  <div class="world" id="world">
    <div class="canvas" id="canvas" data-layout="LR"><svg class="wires" id="wires"></svg></div>
  </div>
</main>
<aside class="drawer" id="drawer"></aside>
<div class="hint-bar">拖动卡片自由排布 · 滚轮缩放 · 拖拽空白平移 · 点击节点高亮上下游链路</div>
<script>
(function(){{
var PROJ = {safe_proj};
var SPEC = {spec_json};
var kindFilter = 'all', selectedId = '', searchQ = '', paused = false;
var layoutMode = 'LR';
var nodePos = {{}};
var scale = 1, tx = 0, ty = 0, panning = false, startX = 0, startY = 0;
var dragState = null;

var ICONS = {{
  browser: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18"/><circle cx="7" cy="6.5" r=".7"/><circle cx="10" cy="6.5" r=".7"/></svg>',
  terminal: '<svg viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M7 10l3 2.5L7 15"/><path d="M12.5 15H17"/></svg>',
  hub: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="3"/><circle cx="5" cy="6" r="2"/><circle cx="19" cy="6" r="2"/><circle cx="5" cy="18" r="2"/><circle cx="19" cy="18" r="2"/><path d="M9.8 10.2L6.6 7.4M14.2 10.2l3.2-2.8M9.8 13.8l-3.2 2.8M14.2 13.8l3.2 2.8"/></svg>',
  shield: '<svg viewBox="0 0 24 24"><path d="M12 3l7 3v5c0 4.5-3 8.2-7 10-4-1.8-7-5.5-7-10V6l7-3z"/><path d="M9.5 12l1.8 1.8 3.5-3.8"/></svg>',
  cpu: '<svg viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/><rect x="9.5" y="9.5" width="5" height="5" rx="1"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>',
  book: '<svg viewBox="0 0 24 24"><path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v16H6.5A2.5 2.5 0 0 0 4 21.5z"/><path d="M4 18.5A2.5 2.5 0 0 1 6.5 16H20"/></svg>',
  database: '<svg viewBox="0 0 24 24"><ellipse cx="12" cy="5.5" rx="7.5" ry="3"/><path d="M4.5 5.5v13c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3v-13"/><path d="M4.5 12c0 1.7 3.4 3 7.5 3s7.5-1.3 7.5-3"/></svg>',
  cube: '<svg viewBox="0 0 24 24"><path d="M12 3l8 4.5v9L12 21l-8-4.5v-9L12 3z"/><path d="M12 12l8-4.5M12 12v9M12 12L4 7.5"/></svg>'
}};

function layerColor(id){{
  var m = {{entry:'var(--c-entry)', gateway:'var(--c-gateway)', core:'var(--c-core)', data:'var(--c-data)'}};
  return m[id] || 'var(--c-other)';
}}
function esc(s){{return String(s==null?'':s).replace(/[&<>"]/g,function(c){{return {{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]}});}}

document.getElementById('hdr').textContent = SPEC.title || (PROJ + ' · 系统架构全景图');
document.getElementById('subhdr').textContent = (SPEC.subtitle ? SPEC.subtitle + ' · ' : '') + ((SPEC.nodes||[]).length + ' 节点 · ' + (SPEC.flows||[]).length + ' 条连线');
if(window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) document.documentElement.dataset.theme = 'light';
window.addEventListener('message', function(ev){{
  if(!ev.data || ev.data.type !== 'kb-theme') return;
  document.documentElement.dataset.theme = ev.data.theme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.eco = ev.data.eco ? '1' : '0';
}});

function applyTransform(){{
  var w = document.getElementById('world');
  w.style.transform = 'translate(' + tx + 'px,' + ty + 'px) scale(' + scale + ')';
  document.getElementById('z-val').textContent = Math.round(scale * 100) + '%';
}}

function fitToView(){{
  var vp = document.getElementById('viewport');
  var world = document.getElementById('world');
  var vw = vp.clientWidth || 800, vh = vp.clientHeight || 520;
  var ww = world.offsetWidth || 1200, wh = world.offsetHeight || 680;
  scale = Math.max(0.35, Math.min(1.06, Math.min((vw - 24) / ww, (vh - 24) / wh)));
  tx = Math.max(12, (vw - ww * scale) / 2);
  ty = Math.max(12, (vh - wh * scale) / 2);
  applyTransform();
}}

function relatedSet(nid){{
  var s = {{}};
  if(!nid) return s;
  s[nid] = true;
  (SPEC.flows || []).forEach(function(f){{
    if(kindFilter !== 'all' && f.kind !== kindFilter) return;
    if(f.from === nid) s[f.to] = true;
    if(f.to === nid) s[f.from] = true;
  }});
  return s;
}}

function orderedGroups(){{
  var groups = [];
  var seen = {{}};
  var allNodes = SPEC.nodes || [];
  (SPEC.layers || []).forEach(function(layer){{
    var lNodes = allNodes.filter(function(n){{return n.layer === layer.id;}});
    if(lNodes.length){{
      groups.push({{layer: layer, nodes: lNodes}});
      seen[layer.id] = true;
    }}
  }});
  allNodes.forEach(function(n){{
    if(!seen[n.layer]){{
      seen[n.layer] = true;
      groups.push({{
        layer: {{id: n.layer || 'other', label: n.layer || '其他模块', desc: ''}},
        nodes: allNodes.filter(function(x){{return x.layer === n.layer;}})
      }});
    }}
  }});
  return groups;
}}

function computeLayout(groups, cardHeights){{
  var cardW = 228, headerH = 54, padX = 28, padY = 24;
  var positions = {{}}, headers = [], guides = [];
  var maxW = 640, maxH = 420;

  if(layoutMode === 'LR'){{
    var colGap = 118, rowGap = 24;
    var colHeights = groups.map(function(g){{
      var h = 0;
      g.nodes.forEach(function(n, idx){{
        h += (cardHeights[n.id] || 114) + (idx > 0 ? rowGap : 0);
      }});
      return h;
    }});
    var tallest = Math.max.apply(null, colHeights.concat([240]));
    var curX = padX;
    groups.forEach(function(g, gi){{
      var ch = colHeights[gi];
      var startY = padY + headerH + Math.max(0, (tallest - ch) / 2);
      headers.push({{
        x: curX, y: padY, layer: g.layer
      }});
      if(gi > 0){{
        guides.push({{dir: 'v', pos: curX - colGap / 2}});
      }}
      var y = startY;
      g.nodes.forEach(function(n){{
        var chNode = cardHeights[n.id] || 114;
        positions[n.id] = nodePos[n.id] ? {{x: nodePos[n.id].x, y: nodePos[n.id].y}} : {{x: curX, y: y}};
        y += chNode + rowGap;
      }});
      curX += cardW + colGap;
    }});
    maxW = curX - colGap + padX;
    maxH = padY + headerH + tallest + 72;
  }} else {{
    var hGap = 32, tierGap = 94, labelColW = 160;
    var rowWidths = groups.map(function(g){{
      return g.nodes.length * cardW + Math.max(0, g.nodes.length - 1) * hGap;
    }});
    var widest = Math.max.apply(null, rowWidths.concat([480]));
    var curY = padY;
    groups.forEach(function(g, gi){{
      var rw = rowWidths[gi];
      var maxRowH = 0;
      g.nodes.forEach(function(n){{
        maxRowH = Math.max(maxRowH, cardHeights[n.id] || 114);
      }});
      var startX = padX + labelColW + Math.max(0, (widest - rw) / 2);
      headers.push({{
        x: padX, y: curY + 8, layer: g.layer
      }});
      if(gi > 0){{
        guides.push({{dir: 'h', pos: curY - tierGap / 2}});
      }}
      var x = startX;
      g.nodes.forEach(function(n){{
        positions[n.id] = nodePos[n.id] ? {{x: nodePos[n.id].x, y: nodePos[n.id].y}} : {{x: x, y: curY}};
        x += cardW + hGap;
      }});
      curY += maxRowH + tierGap;
    }});
    maxW = padX + labelColW + widest + padX + 40;
    maxH = curY - tierGap + padY + 40;
  }}

  Object.keys(positions).forEach(function(nid){{
    var p = positions[nid];
    var h = cardHeights[nid] || 114;
    if(p.x + cardW + 32 > maxW) maxW = p.x + cardW + 32;
    if(p.y + h + 56 > maxH) maxH = p.y + h + 56;
  }});

  return {{positions: positions, headers: headers, guides: guides, width: maxW, height: maxH}};
}}

function renderNodes(){{
  var canvas = document.getElementById('canvas');
  canvas.setAttribute('data-layout', layoutMode);
  canvas.querySelectorAll('.node-card,.stage-header,.stage-guide').forEach(function(x){{x.remove()}});

  var rel = relatedSet(selectedId);
  var q = searchQ.trim().toLowerCase();
  var flowCounts = {{}};
  (SPEC.flows || []).forEach(function(f){{
    flowCounts[f.from] = (flowCounts[f.from] || 0) + 1;
    flowCounts[f.to] = (flowCounts[f.to] || 0) + 1;
  }});

  var groups = orderedGroups();
  var cardEls = {{}};
  groups.forEach(function(g){{
    var lc = layerColor(g.layer.id);
    g.nodes.forEach(function(n){{
      var hit = q && (
        (n.title||'').toLowerCase().indexOf(q)>=0 ||
        (n.code||'').toLowerCase().indexOf(q)>=0 ||
        (n.subtitle||'').toLowerCase().indexOf(q)>=0 ||
        (n.files||[]).join(' ').toLowerCase().indexOf(q)>=0
      );
      var cls = 'node-card' + (selectedId===n.id ? ' sel' : (selectedId ? (rel[n.id] ? ' rel' : ' dim') : '')) + (hit ? ' match' : '');
      var ico = ICONS[n.icon] || ICONS[g.layer.id === 'data' ? 'database' : (g.layer.id === 'gateway' ? 'hub' : (g.layer.id === 'entry' ? 'browser' : 'cube'))];
      var fcnt = (n.files || []).length;
      var lcnt = flowCounts[n.id] || 0;
      var showCode = n.code && n.code !== n.title;

      var card = document.createElement('div');
      card.className = cls;
      card.setAttribute('data-nid', n.id);
      card.style.setProperty('--lc', lc);
      card.innerHTML =
        '<span class="port in"></span>' +
        '<span class="port out"></span>' +
        '<div class="node-top">' +
          '<div class="node-id-row">' +
            '<span class="nico">' + ico + '</span>' +
            '<div class="node-title-wrap">' +
              '<div class="node-title">' + esc(n.title) + '</div>' +
              (showCode ? '<div class="node-code">' + esc(n.code) + '</div>' : '') +
            '</div>' +
          '</div>' +
          (n.badge ? '<span class="badge">' + esc(n.badge) + '</span>' : '') +
        '</div>' +
        '<div class="node-sub">' + esc(n.subtitle || '') + '</div>' +
        '<div class="node-foot"><span>' + lcnt + ' 条连线</span><span>' + (fcnt ? (fcnt + ' 个文件') : '点击看详情') + '</span></div>';
      canvas.appendChild(card);
      cardEls[n.id] = card;
    }});
  }});

  var heights = {{}};
  Object.keys(cardEls).forEach(function(nid){{
    heights[nid] = cardEls[nid].offsetHeight || 114;
  }});

  var layout = computeLayout(groups, heights);
  canvas.style.width = layout.width + 'px';
  canvas.style.height = layout.height + 'px';

  layout.guides.forEach(function(gd){{
    var gEl = document.createElement('div');
    gEl.className = 'stage-guide ' + gd.dir;
    if(gd.dir === 'v') gEl.style.left = gd.pos + 'px';
    else gEl.style.top = gd.pos + 'px';
    canvas.appendChild(gEl);
  }});

  layout.headers.forEach(function(hd){{
    var hEl = document.createElement('div');
    hEl.className = 'stage-header';
    hEl.style.left = hd.x + 'px';
    hEl.style.top = hd.y + 'px';
    hEl.style.setProperty('--lc', layerColor(hd.layer.id));
    hEl.innerHTML =
      '<span class="stage-pill">' + esc(hd.layer.label) + '</span>' +
      (hd.layer.desc ? '<span class="stage-desc">' + esc(hd.layer.desc) + '</span>' : '');
    canvas.appendChild(hEl);
  }});

  Object.keys(cardEls).forEach(function(nid){{
    var p = layout.positions[nid] || {{x: 24, y: 80}};
    cardEls[nid].style.left = p.x + 'px';
    cardEls[nid].style.top = p.y + 'px';
  }});

  requestAnimationFrame(drawWires);
}}

function cardRect(el){{
  var x = parseFloat(el.style.left || el.offsetLeft || 0);
  var y = parseFloat(el.style.top || el.offsetTop || 0);
  var w = el.offsetWidth || 228;
  var h = el.offsetHeight || 114;
  return {{left: x, top: y, width: w, height: h, right: x + w, bottom: y + h, cx: x + w / 2, cy: y + h / 2}};
}}

function drawWires(){{
  var svg = document.getElementById('wires');
  var canvas = document.getElementById('canvas');
  var cw = parseFloat(canvas.style.width) || canvas.offsetWidth || 1100;
  var ch = parseFloat(canvas.style.height) || canvas.offsetHeight || 620;
  svg.setAttribute('viewBox', '0 0 ' + cw + ' ' + ch);

  var colors = {{request:'var(--req)', data:'var(--data)', event:'var(--evt)'}};
  var visibleFlows = (SPEC.flows || []).filter(function(f){{return kindFilter === 'all' || f.kind === kindFilter;}});

  var outGroups = {{}}, inGroups = {{}};
  visibleFlows.forEach(function(f, i){{
    (outGroups[f.from] = outGroups[f.from] || []).push(i);
    (inGroups[f.to] = inGroups[f.to] || []).push(i);
  }});

  var defs = '<defs>' +
    '<marker id="arr-req" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse"><path d="M0 1.5L9 5L0 8.5z" fill="var(--req)"/></marker>' +
    '<marker id="arr-data" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse"><path d="M0 1.5L9 5L0 8.5z" fill="var(--data)"/></marker>' +
    '<marker id="arr-evt" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6.5" markerHeight="6.5" orient="auto-start-reverse"><path d="M0 1.5L9 5L0 8.5z" fill="var(--evt)"/></marker>' +
  '</defs>';

  var paths = '', labels = '';
  var labelBins = {{}};
  var reverseIdx = 0;

  visibleFlows.forEach(function(f, idx){{
    var a = canvas.querySelector('[data-nid="' + f.from + '"]');
    var b = canvas.querySelector('[data-nid="' + f.to + '"]');
    if(!a || !b) return;
    var ra = cardRect(a), rb = cardRect(b);
    var og = outGroups[f.from] || [idx], ig = inGroups[f.to] || [idx];
    var oi = og.indexOf(idx), ii = ig.indexOf(idx);
    var oSpread = og.length === 1 ? 0 : (oi - (og.length - 1) / 2) * 10;
    var iSpread = ig.length === 1 ? 0 : (ii - (ig.length - 1) / 2) * 10;

    var d = '', lx = 0, ly = 0;
    if(layoutMode === 'LR'){{
      var forward = ra.right + 16 < rb.left;
      var sameCol = Math.abs(ra.cx - rb.cx) < 60;
      if(sameCol){{
        var down = ra.cy < rb.cy;
        var sx = ra.right, ex = rb.right;
        var sy = ra.cy + oSpread * 0.5, ey = rb.cy + iSpread * 0.5;
        var bulge = Math.max(sx, ex) + 46;
        d = 'M ' + sx + ' ' + sy + ' C ' + bulge + ' ' + sy + ', ' + bulge + ' ' + ey + ', ' + ex + ' ' + ey;
        lx = bulge - 10;
        ly = (sy + ey) / 2;
      }} else if(forward){{
        var x1 = ra.right, y1 = ra.cy + oSpread;
        var x2 = rb.left, y2 = rb.cy + iSpread;
        var dx = Math.max(40, (x2 - x1) * 0.48);
        d = 'M ' + x1 + ' ' + y1 + ' C ' + (x1 + dx) + ' ' + y1 + ', ' + (x2 - dx) + ' ' + y2 + ', ' + x2 + ' ' + y2;
        lx = (x1 + x2) / 2;
        ly = (y1 + y2) / 2;
      }} else {{
        var rIdx = reverseIdx++;
        var rx1 = ra.cx + oSpread, ry1 = ra.bottom;
        var rx2 = rb.cx + iSpread, ry2 = rb.bottom;
        var arcY = Math.max(ra.bottom, rb.bottom, ch - 68) + 22 + rIdx * 22;
        if(arcY + 24 > ch){{
          ch = arcY + 34;
          canvas.style.height = ch + 'px';
          svg.setAttribute('viewBox', '0 0 ' + cw + ' ' + ch);
        }}
        d = 'M ' + rx1 + ' ' + ry1 + ' C ' + rx1 + ' ' + arcY + ', ' + rx2 + ' ' + arcY + ', ' + rx2 + ' ' + ry2;
        lx = (rx1 + rx2) / 2;
        ly = Math.max(ry1, ry2) + (arcY - Math.max(ry1, ry2)) * 0.72;
      }}
    }} else {{
      var downFlow = ra.bottom + 16 < rb.top;
      var sameTier = Math.abs(ra.cy - rb.cy) < 48;
      if(sameTier){{
        var ltr = ra.left < rb.left;
        var sxT = ltr ? ra.right : ra.left, exT = ltr ? rb.left : rb.right;
        var syT = ra.cy + oSpread * 0.5, eyT = rb.cy + iSpread * 0.5;
        var arcT = ltr ? -26 : 26;
        d = 'M ' + sxT + ' ' + syT + ' Q ' + ((sxT + exT) / 2) + ' ' + (syT + arcT) + ', ' + exT + ' ' + eyT;
        lx = (sxT + exT) / 2;
        ly = syT + arcT * 0.65;
      }} else if(downFlow){{
        var tx1 = ra.cx + oSpread, ty1 = ra.bottom;
        var tx2 = rb.cx + iSpread, ty2 = rb.top;
        var dy = Math.max(32, (ty2 - ty1) * 0.48);
        d = 'M ' + tx1 + ' ' + ty1 + ' C ' + tx1 + ' ' + (ty1 + dy) + ', ' + tx2 + ' ' + (ty2 - dy) + ', ' + tx2 + ' ' + ty2;
        lx = (tx1 + tx2) / 2;
        ly = (ty1 + ty2) / 2;
      }} else {{
        var rIdxT = reverseIdx++;
        var sideX = Math.max(ra.right, rb.right, cw - 72) + 34 + rIdxT * 26;
        if(sideX + 40 > cw){{
          cw = sideX + 54;
          canvas.style.width = cw + 'px';
          svg.setAttribute('viewBox', '0 0 ' + cw + ' ' + ch);
        }}
        var sxR = ra.right, syR = ra.cy + oSpread * 0.5;
        var exR = rb.right, eyR = rb.cy + iSpread * 0.5;
        d = 'M ' + sxR + ' ' + syR + ' C ' + sideX + ' ' + syR + ', ' + sideX + ' ' + eyR + ', ' + exR + ' ' + eyR;
        lx = sideX - 18;
        ly = (syR + eyR) / 2;
      }}
    }}

    var active = selectedId && (f.from === selectedId || f.to === selectedId);
    var dim = selectedId && !active;
    var kind = f.kind === 'data' ? 'data' : (f.kind === 'event' ? 'evt' : 'req');
    var col = colors[f.kind] || 'var(--req)';
    paths += '<path class="wire anim' + (active ? ' hi' : (dim ? ' dim' : '')) + '" style="stroke:' + col + ';color:' + col + '" marker-end="url(#arr-' + kind + ')" d="' + d + '"/>';

    if(f.label){{
      var binKey = Math.round(lx / 86) + '_' + Math.round(ly / 24);
      var bump = labelBins[binKey] || 0;
      labelBins[binKey] = bump + 1;
      var py = ly + (bump % 2 === 0 ? 1 : -1) * Math.ceil(bump / 2) * 19;
      var txt = String(f.label).slice(0, 14);
      var pw = Math.max(46, txt.length * 10.5 + 16);
      labels += '<g class="wlabel' + (dim ? ' dim' : '') + '">' +
        '<rect x="' + (lx - pw/2) + '" y="' + (py - 10) + '" width="' + pw + '" height="20" rx="10" style="stroke:' + col + '"/>' +
        '<text x="' + lx + '" y="' + (py + 3.5) + '" text-anchor="middle">' + esc(txt) + '</text>' +
      '</g>';
    }}
  }});
  svg.innerHTML = defs + paths + labels;
}}

function openDrawer(nid){{
  var dr = document.getElementById('drawer');
  var n = (SPEC.nodes || []).find(function(x){{return x.id === nid;}});
  if(!n){{ selectedId = ''; dr.classList.remove('open'); renderNodes(); return; }}
  var nodeMap = {{}};
  (SPEC.nodes || []).forEach(function(x){{nodeMap[x.id] = x;}});
  var ins = (SPEC.flows || []).filter(function(f){{return f.to === nid;}});
  var outs = (SPEC.flows || []).filter(function(f){{return f.from === nid;}});

  dr.innerHTML =
    '<div class="dr-head">' +
      '<div><div class="dr-title">' + esc(n.title) + '</div><div class="subtitle">' + esc((n.code ? n.code + ' · ' : '') + (n.subtitle || '')) + '</div></div>' +
      '<button class="pill" id="dr-close">关闭 ✕</button>' +
    '</div>' +
    '<div style="color:var(--dim);font-size:12.5px;line-height:1.6">' + esc(n.desc || n.subtitle || '暂无详细说明') + '</div>' +
    (ins.length ? '<div><div class="dr-sec-title">上游输入 (' + ins.length + ')</div><div class="rel-list">' +
      ins.map(function(f){{
        var src = nodeMap[f.from];
        return '<button class="rel-btn" data-jump="' + esc(f.from) + '"><span>← ' + esc(src ? src.title : f.from) + '</span><span class="subtitle">' + esc(f.label || f.kind) + '</span></button>';
      }}).join('') + '</div></div>' : '') +
    (outs.length ? '<div><div class="dr-sec-title">下游输出 (' + outs.length + ')</div><div class="rel-list">' +
      outs.map(function(f){{
        var dst = nodeMap[f.to];
        return '<button class="rel-btn" data-jump="' + esc(f.to) + '"><span>→ ' + esc(dst ? dst.title : f.to) + '</span><span class="subtitle">' + esc(f.label || f.kind) + '</span></button>';
      }}).join('') + '</div></div>' : '') +
    (n.files && n.files.length ? '<div><div class="dr-sec-title">关联文件</div><div>' +
      n.files.map(function(f){{return '<span class="ref">' + esc(f) + '</span>';}}).join('') + '</div></div>' : '');
  dr.classList.add('open');
}}

function toggleLayout(){{
  layoutMode = layoutMode === 'LR' ? 'TB' : 'LR';
  nodePos = {{}};
  document.getElementById('z-layout').textContent = layoutMode === 'LR' ? '横向' : '纵向';
  renderNodes();
  requestAnimationFrame(function(){{ fitToView(); drawWires(); }});
}}

document.getElementById('filters').addEventListener('click', function(ev){{
  var btn = ev.target.closest('[data-kind]');
  if(!btn) return;
  kindFilter = btn.getAttribute('data-kind');
  document.querySelectorAll('#filters .pill').forEach(function(p){{p.classList.toggle('active', p === btn);}});
  renderNodes();
}});
document.getElementById('search').addEventListener('input', function(ev){{
  searchQ = ev.target.value || '';
  renderNodes();
}});
document.getElementById('z-layout').addEventListener('click', toggleLayout);
document.getElementById('z-reset').addEventListener('click', function(){{
  nodePos = {{}};
  renderNodes();
  requestAnimationFrame(function(){{ fitToView(); drawWires(); }});
}});
document.getElementById('z-in').addEventListener('click', function(){{ scale = Math.min(2.0, scale * 1.15); applyTransform(); }});
document.getElementById('z-out').addEventListener('click', function(){{ scale = Math.max(0.35, scale / 1.15); applyTransform(); }});
document.getElementById('z-fit').addEventListener('click', fitToView);
document.getElementById('z-anim').addEventListener('click', function(ev){{
  paused = !paused;
  document.documentElement.dataset.paused = paused ? '1' : '0';
  ev.target.textContent = paused ? '已停' : '动效';
}});
document.getElementById('drawer').addEventListener('click', function(ev){{
  if(ev.target.id === 'dr-close'){{
    selectedId = '';
    document.getElementById('drawer').classList.remove('open');
    renderNodes();
    return;
  }}
  var j = ev.target.closest('[data-jump]');
  if(j){{
    selectedId = j.getAttribute('data-jump');
    openDrawer(selectedId);
    renderNodes();
  }}
}});

var vp = document.getElementById('viewport');
vp.addEventListener('wheel', function(ev){{
  ev.preventDefault();
  var rect = vp.getBoundingClientRect();
  var mx = ev.clientX - rect.left, my = ev.clientY - rect.top;
  var prev = scale;
  scale = Math.max(0.35, Math.min(2.0, scale * (ev.deltaY < 0 ? 1.1 : 0.91)));
  tx = mx - (mx - tx) * (scale / prev);
  ty = my - (my - ty) * (scale / prev);
  applyTransform();
}}, {{passive: false}});

vp.addEventListener('pointerdown', function(ev){{
  var card = ev.target.closest('[data-nid]');
  if(card){{
    ev.stopPropagation();
    var nid = card.getAttribute('data-nid');
    dragState = {{
      nid: nid,
      el: card,
      startClientX: ev.clientX,
      startClientY: ev.clientY,
      origX: parseFloat(card.style.left || 0),
      origY: parseFloat(card.style.top || 0),
      moved: false
    }};
    card.classList.add('dragging');
    return;
  }}
  panning = true;
  startX = ev.clientX - tx;
  startY = ev.clientY - ty;
  vp.classList.add('panning');
}});

window.addEventListener('pointermove', function(ev){{
  if(dragState){{
    var dx = (ev.clientX - dragState.startClientX) / scale;
    var dy = (ev.clientY - dragState.startClientY) / scale;
    if(Math.hypot(ev.clientX - dragState.startClientX, ev.clientY - dragState.startClientY) > 5){{
      dragState.moved = true;
    }}
    if(dragState.moved){{
      var nx = Math.max(12, Math.round(dragState.origX + dx));
      var ny = Math.max(12, Math.round(dragState.origY + dy));
      dragState.el.style.left = nx + 'px';
      dragState.el.style.top = ny + 'px';
      nodePos[dragState.nid] = {{x: nx, y: ny}};
      drawWires();
    }}
    return;
  }}
  if(!panning) return;
  tx = ev.clientX - startX;
  ty = ev.clientY - startY;
  applyTransform();
}});

window.addEventListener('pointerup', function(ev){{
  if(dragState){{
    var d = dragState;
    dragState = null;
    d.el.classList.remove('dragging');
    if(!d.moved){{
      selectedId = d.nid;
      openDrawer(selectedId);
      renderNodes();
    }}
    return;
  }}
  panning = false;
  vp.classList.remove('panning');
}});

vp.addEventListener('dblclick', function(ev){{
  if(!ev.target.closest('[data-nid]')) fitToView();
}});
document.getElementById('canvas').addEventListener('click', function(ev){{
  if(!ev.target.closest('[data-nid]') && !panning){{
    if(selectedId){{
      selectedId = '';
      document.getElementById('drawer').classList.remove('open');
      renderNodes();
    }}
  }}
}});
window.addEventListener('resize', function(){{ drawWires(); }});
document.addEventListener('keydown', function(ev){{
  if(ev.key !== 'Escape') return;
  var dr = document.getElementById('drawer');
  if(dr && dr.classList.contains('open')){{
    selectedId = '';
    dr.classList.remove('open');
    renderNodes();
    return;
  }}
  try{{ window.parent.postMessage({{type: 'kb-exit-fullscreen'}}, '*'); }}catch(e){{}}
}});

renderNodes();
requestAnimationFrame(function(){{ fitToView(); drawWires(); }});
}})();
</script>
</body>
</html>"""
