"""任务板协作中枢网页（网关 `GET /_board`）。

页面模板在 `cockpit.html`：它是独立运维控制台，不依赖 Spring/Vue 构建；
网关只要活着，agent 与人就能看任务、认领、排队、接管。页面本身只在
「本机或带钥匙」时发出，因为它包含 agent 名、文件路径与后台协作信息。
"""
from __future__ import annotations

import json
from pathlib import Path

TEMPLATE = Path(__file__).with_name("cockpit.html")
THEME_CSS = TEMPLATE.parent / "cockpit" / "commercial-theme.css"
BRAND_CSS = TEMPLATE.parent / "cockpit" / "brand-theme.css"
# 科技感覆盖层排在基础主题之后：只覆盖令牌与效果，缺失时页面退回基础主题。
TECH_CSS = TEMPLATE.parent / "cockpit" / "tech-theme.css"
TECH_FX = TEMPLATE.parent / "cockpit" / "tech-fx.js"
HARNESS_CATALOG = TEMPLATE.parent / "cockpit" / "harness-catalog.js"
CLI_SETUP = TEMPLATE.parent / "cockpit" / "cli-setup.js"
RUN_INSPECTOR = TEMPLATE.parent / "cockpit" / "run-inspector.js"
CHAT_CONSOLE = TEMPLATE.parent / "cockpit" / "chat-console.js"
CHAT_CONTEXT = TEMPLATE.parent / "cockpit" / "chat-context.js"
WORKTREE_PANEL = TEMPLATE.parent / "cockpit" / "worktree-panel.js"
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
# 屏幕密度层排在所有主题之后：按视口算 --ui-scale（大屏等比放大）与密度档，列数随可用宽度变化。
DENSITY_CSS = TEMPLATE.parent / "cockpit" / "density.css"
DENSITY_JS = TEMPLATE.parent / "cockpit" / "density.js"

FALLBACK = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<title>AllHarness 协作中枢</title></head><body style="background:#0B141D;color:#EFF7F7;font:14px sans-serif">
<div style="max-width:720px;margin:80px auto;padding:24px;border:1px solid rgba(255,255,255,.12);border-radius:12px">
<h1>协作中枢模板缺失</h1><p>tools/agent_board/cockpit.html 没有随网关一起部署。</p>
<p>JSON 接口仍可用：/_board/api/cockpit</p></div></html>"""


def _with_brand(html: str) -> str:
    head = ['<link rel="icon" type="image/x-icon" href="/_board/favicon.ico?v=allharness2">']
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


def _build_base_html() -> str:
    assets = (
        TEMPLATE, THEME_CSS, TECH_CSS, BRAND_CSS, COMPRESS_CSS, GATEWAY_SETTINGS_CSS, SKILLS_HUB_CSS, MCP_HUB_CSS,
        HARNESS_CATALOG, CLI_SETUP, RUN_INSPECTOR, CHAT_CONSOLE, CHAT_CONTEXT, WORKTREE_PANEL, CONTEXT_INDEX, TECH_FX, ONBOARDING_GUIDE, COMPRESS_JS, GATEWAY_SETTINGS_JS, SKILLS_HUB_JS, MCP_HUB_JS,
        DENSITY_CSS, DENSITY_JS,
    )
    sig = tuple(_stat_mtime(p) for p in assets)
    if _RENDER_CACHE["sig"] == sig and _RENDER_CACHE["base_html"]:
        return str(_RENDER_CACHE["base_html"])
    try:
        html = TEMPLATE.read_text(encoding="utf-8")
    except OSError:
        html = FALLBACK
    if "/*__THEME_CSS__*/" in html:
        css = []
        for asset in (THEME_CSS, TECH_CSS, COMPRESS_CSS, GATEWAY_SETTINGS_CSS, SKILLS_HUB_CSS, MCP_HUB_CSS, DENSITY_CSS):
            try:
                css.append(asset.read_text(encoding="utf-8"))
            except OSError:
                pass
        if css:
            html = html.replace("/*__THEME_CSS__*/", "\n".join(css))
    if "/*__CLI_SETUP_JS__*/" in html:
        parts = []
        for asset in (HARNESS_CATALOG, CLI_SETUP, RUN_INSPECTOR, CHAT_CONSOLE, CHAT_CONTEXT, WORKTREE_PANEL, CONTEXT_INDEX, TECH_FX, ONBOARDING_GUIDE, COMPRESS_JS, GATEWAY_SETTINGS_JS, SKILLS_HUB_JS, MCP_HUB_JS):
            try:
                parts.append(asset.read_text(encoding="utf-8"))
            except OSError:
                # The inline template stays usable if a deployment omits an optional asset.
                pass
        if parts:
            html = html.replace("/*__CLI_SETUP_JS__*/", "\n".join(parts))
    try:
        # 必须内联在 <head>：首帧前写好 --ui-scale，否则大屏会先按 1 倍绘制再跳变。
        density_js = DENSITY_JS.read_text(encoding="utf-8")
        html = html.replace("</head>", f"<script>{density_js}</script>\n</head>", 1)
    except OSError:
        pass
    base = _with_brand(html)
    _RENDER_CACHE["sig"] = sig
    _RENDER_CACHE["base_html"] = base
    return base


def render(key: str) -> bytes:
    """Embed only the signed, expiring session ticket, never the master key."""
    encoded_key = json.dumps(str(key or ""), ensure_ascii=False)
    return _build_base_html().replace("__KEY_JS__", encoded_key).encode("utf-8")


LOCKED = """<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>AllHarness · Unlock</title><link rel="icon" type="image/x-icon" href="/_board/favicon.ico?v=allharness2"><script>
var storedTheme='';try{storedTheme=localStorage.getItem('flowops.cockpit.theme')||''}catch(e){}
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
input:focus{border-color:var(--accent);box-shadow:0 0 0 3px color-mix(in srgb,var(--accent) 20%,transparent),0 0 24px -8px var(--glow)}
button{margin-top:12px;border:1px solid var(--brand-action-edge,rgba(199,210,254,.46));color:var(--brand-action-ink,#eef2ff);font-weight:700;background:var(--brand-action-fill);backdrop-filter:blur(14px) saturate(170%);-webkit-backdrop-filter:blur(14px) saturate(170%);cursor:pointer;box-shadow:var(--brand-action-shadow);transition:filter .14s,transform .14s,box-shadow .2s}
button:active{transform:translateY(1px) scale(.985)}
button:hover{filter:brightness(1.045)}
button:focus-visible{outline:2px solid var(--accent);outline-offset:3px}
.lang{width:auto;min-height:36px;padding:7px 11px;margin:0;border:1px solid var(--line);border-radius:999px;color:var(--ink);background:linear-gradient(var(--brand-glass-sheen,transparent),transparent),var(--card);box-shadow:none;font-size:12px}
@media(max-width:480px){.card{padding:22px}.lang{min-height:44px}}
@media(prefers-reduced-motion:reduce){button{transition:none}button:active{transform:none}}
@media(prefers-reduced-transparency:reduce){.card,.lang{background:var(--bg);backdrop-filter:none;-webkit-backdrop-filter:none}}
.err{min-height:20px;margin-top:10px;color:var(--err);font-size:12.5px}
.foot{margin-top:18px;padding-top:14px;border-top:1px solid var(--line);font-size:11.5px;color:var(--dim);line-height:1.5}
</style></head><body><main class="card"><div class="top"><div class="brand"><img src="/_board/agentboard-mark.png?v=allharness2" width="36" height="36" alt="">AllHarness</div><button class="lang" id="lang" type="button">中文</button></div><h1 id="title">Control plane locked</h1><p id="desc">Enter the access password to unlock the multi-agent control plane.</p><form id="f"><input id="pwd" type="password" autocomplete="current-password" placeholder="Enter access password" aria-label="Enter access password" autofocus><button type="submit" id="submit">Unlock console</button><div class="err" id="err"></div></form><div class="foot" id="foot">Protected by server-side authentication. Contact your administrator if you need access.</div><script>
(function(){
var dict={
 en:{title:'Control plane locked',desc:'Enter the access password to unlock the multi-agent control plane.',ph:'Enter access password',submit:'Unlock console',foot:'Protected by server-side authentication. Contact your administrator if you need access.',failed:'Unlock failed',btn:'中文',lang:'en'},
 zh:{title:'协作中枢已锁定',desc:'输入访问密码解锁多 Agent 调度中枢。',ph:'输入访问密码',submit:'解锁控制台',foot:'受服务端鉴权保护，如需访问权限请联系管理员。',failed:'解锁失败',btn:'EN',lang:'zh-CN'}
};
var lang='en';try{lang=localStorage.getItem('flowops.cockpit.lang')==='zh'?'zh':'en'}catch(e){}
function apply(l){lang=l==='zh'?'zh':'en';var x=dict[lang];document.documentElement.lang=x.lang;title.textContent=x.title;desc.textContent=x.desc;pwd.placeholder=x.ph;pwd.setAttribute('aria-label',x.ph);submit.textContent=x.submit;foot.textContent=x.foot;document.getElementById('lang').textContent=x.btn;try{localStorage.setItem('flowops.cockpit.lang',lang)}catch(e){}}
document.getElementById('lang').onclick=function(){apply(lang==='zh'?'en':'zh')};
apply(lang);
document.getElementById('f').onsubmit=async e=>{e.preventDefault();err.textContent='';let r=await fetch('/_board/api/unlock',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:pwd.value})});let d=await r.json().catch(()=>({}));if(r.ok&&d.ok){location.reload()}else{err.textContent=d.error||dict[lang].failed}};
})();
</script></main></body></html>"""


def render_locked() -> bytes:
    return _with_brand(LOCKED).encode("utf-8")
