/* AI 对话交接 (#view-chat) · 页面级 MCP 能力勾选器 (window.cgMcpPicker) */
(function(){
'use strict';

var STORAGE_KEY = 'allharness.chat.mcp.default.v1';

var pickerState = {
  servers: [],
  loaded: false,
  open: false,
  config: loadDefaultConfig()
};

function t(zh, en){
  return (typeof acpText === 'function') ? acpText(zh, en) : ((typeof state !== 'undefined' && state.lang === 'en') ? en : zh);
}

function h(v){
  return typeof esc === 'function' ? esc(String(v == null ? '' : v)) : String(v == null ? '' : v)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function normalizeCfg(raw){
  var base = { enabled: true, useGatewayMcp: true, serverIds: ['*'] };
  if(!raw || typeof raw !== 'object') return base;
  return {
    enabled: raw.enabled !== false,
    useGatewayMcp: raw.useGatewayMcp !== false,
    serverIds: Array.isArray(raw.serverIds) ? raw.serverIds.map(function(x){ return String(x); }).filter(Boolean) : ['*']
  };
}

function loadDefaultConfig(){
  try{
    var raw = localStorage.getItem(STORAGE_KEY);
    return raw ? normalizeCfg(JSON.parse(raw)) : normalizeCfg(null);
  }catch(e){
    return normalizeCfg(null);
  }
}

function saveDefaultConfig(cfg){
  try{ localStorage.setItem(STORAGE_KEY, JSON.stringify(cfg)); }catch(e){}
}

function refreshServers(){
  var hdrs = (typeof headers === 'function') ? headers() : {};
  return fetchJson('/_board/mcp/admin/external/servers', { headers: hdrs }, 8000).then(function(res){
    if(res && res.ok && res.body && res.body.ok && Array.isArray(res.body.servers)){
      pickerState.servers = res.body.servers;
      pickerState.loaded = true;
      syncBadge();
      if(pickerState.open) renderPopover();
    }
    return pickerState.servers;
  }).catch(function(){ return pickerState.servers; });
}

function syncBadge(){
  var btn = document.getElementById('cg-mcp-picker-btn');
  if(!btn) return;
  var cfg = pickerState.config || normalizeCfg(null);
  var on = cfg.enabled !== false;
  var sids = Array.isArray(cfg.serverIds) ? cfg.serverIds : ['*'];
  var extN = (pickerState.servers || []).filter(function(s){ return !s.builtin && s.enabled !== false; }).length;
  var lbl = !on ? t('关', 'OFF') : (sids.indexOf('*') >= 0 ? (cfg.useGatewayMcp !== false ? t('全量', 'All') : String(extN)) : String((cfg.useGatewayMcp !== false ? 1 : 0) + sids.length));
  btn.classList.toggle('is-on', on);
  var b = btn.querySelector('.ab-mcp-picker-badge');
  if(b) b.textContent = lbl;
}

function harnessInjectHint(){
  var hid = (typeof cgState !== 'undefined' && cgState && cgState.harness) ? String(cgState.harness).toLowerCase() : '';
  if(hid === 'claude-code' || hid === 'codebuddy') return t('原生注入：--mcp-config 临时挂载', 'Native: --mcp-config');
  if(hid === 'codex') return t('原生注入：-c mcp_servers 参数', 'Native: -c mcp_servers');
  if(hid === 'devin') return t('ACP 协议：session/new mcpServers', 'ACP: session/new mcpServers');
  if(hid === 'openai-api' || (typeof cgState !== 'undefined' && cgState && cgState.detail && cgState.detail.chatEngine === 'openai-api')) return t('内置直调：API Function Calling', 'Native: API Function Calling');
  return t('网关共享：MCP 注册中心同步', 'Gateway Shared MCP Registry');
}

function plugSvg(){
  return '<span class="ab-mcp-picker-ico"><svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 2.5v3.5M11 2.5v3.5M5 6h8v2.5a4 4 0 0 1-8 0zM9 12.5v3"/></svg></span>';
}

function renderPopover(){
  var pop = document.getElementById('cg-mcp-popover');
  if(!pop) return;
  var cfg = pickerState.config || normalizeCfg(null);
  var on = cfg.enabled !== false;
  var gw = cfg.useGatewayMcp !== false;
  var sids = Array.isArray(cfg.serverIds) ? cfg.serverIds : ['*'];
  var allExt = sids.indexOf('*') >= 0;
  var exts = (pickerState.servers || []).filter(function(s){ return !s.builtin; });
  var extHtml = exts.length
    ? exts.map(function(s){
        var checked = allExt || sids.indexOf(s.id) >= 0;
        var dis = !on || allExt || s.enabled === false;
        return '<label class="ab-mcp-pop-item"><input type="checkbox" data-cg-mcp-srv="' + h(s.id) + '"' + (checked ? ' checked' : '') + (dis ? ' disabled' : '') + '>'
          + '<i class="ab-mcp-st-dot ' + h(s.probeStatus || 'idle') + '"></i>'
          + '<span>' + h(s.name || s.id) + '</span>'
          + '<span class="ab-mcp-item-meta">' + h(String(s.transport || 'http').toUpperCase()) + (s.toolCount ? (' · ' + s.toolCount + t(' 工具', ' tools')) : '') + '</span></label>';
      }).join('')
    : '<div class="ab-mcp-pop-hint">' + h(t('暂无外部 MCP，点击左下角添加/自动适配', 'No external MCPs yet — add below')) + '</div>';

  pop.innerHTML = '<div class="ab-mcp-pop-head"><strong>' + plugSvg() + '<span>' + h(t('对话交接 MCP 能力勾选', 'Chat Handoff MCPs')) + '</span></strong><span class="ab-mcp-pop-hint">' + h(harnessInjectHint()) + '</span></div>'
    + '<div class="ab-mcp-pop-list">'
    + '<label class="ab-mcp-pop-item"><input type="checkbox" id="cg-pop-mcp-en"' + (on ? ' checked' : '') + '><span>' + h(t('启用 MCP 工具能力', 'Enable MCP tools')) + '</span></label>'
    + '<label class="ab-mcp-pop-item"><input type="checkbox" id="cg-pop-mcp-gw"' + (gw ? ' checked' : '') + (!on ? ' disabled' : '') + '><span>' + h(t('AllHarness 网关内置 MCP', 'AllHarness Gateway MCP')) + '</span><span class="ab-mcp-item-meta">BUILTIN</span></label>'
    + '<label class="ab-mcp-pop-item"><input type="checkbox" id="cg-pop-mcp-all"' + (allExt ? ' checked' : '') + (!on ? ' disabled' : '') + '><span>' + h(t('自动挂载全部已启用外部 MCP (*)', 'All enabled external MCPs (*)')) + '</span></label>'
    + extHtml
    + '</div>'
    + '<div class="ab-mcp-pop-foot">'
    + '<button type="button" class="btn sm" id="cg-pop-mcp-manage">' + h(t('+ 添加 / 管理 MCP', '+ Add / Manage MCP')) + '</button>'
    + '<button type="button" class="btn sm" id="cg-pop-mcp-close">' + h(t('完成', 'Done')) + '</button>'
    + '</div>';
}

function applyPopoverChange(){
  var enEl = document.getElementById('cg-pop-mcp-en');
  var gwEl = document.getElementById('cg-pop-mcp-gw');
  var allEl = document.getElementById('cg-pop-mcp-all');
  if(!enEl) return;
  var next = {
    enabled: !!enEl.checked,
    useGatewayMcp: !!(gwEl && gwEl.checked),
    serverIds: (allEl && allEl.checked)
      ? ['*']
      : Array.from(document.querySelectorAll('#cg-mcp-popover input[data-cg-mcp-srv]:checked')).map(function(n){ return n.getAttribute('data-cg-mcp-srv'); }).filter(Boolean)
  };
  pickerState.config = next;
  saveDefaultConfig(next);
  syncBadge();
  renderPopover();

  if(typeof cgState !== 'undefined' && cgState && cgState.chatId && typeof acpPost === 'function'){
    acpPost('chat/update', { chatId: cgState.chatId, mcpConfig: next }, 10000).then(function(res){
      if(res && res.ok && res.body && res.body.chat){
        cgState.detail = res.body.chat;
        if(res.body.chat.mcpPendingReconnect && typeof logOp === 'function'){
          logOp(t('MCP 勾选已更新（ACP 会话请点右上角「重连」生效）', 'MCP updated (click Reconnect for active ACP session)'));
        }
      }
    });
  }
}

function mount(){
  var controls = document.querySelector('#view-chat .cg-controls');
  if(!controls) return;
  if(!document.getElementById('cg-mcp-picker')){
    var wrap = document.createElement('div');
    wrap.id = 'cg-mcp-picker';
    wrap.className = 'ab-mcp-picker-wrap';
    wrap.innerHTML = '<button type="button" class="btn sm ab-mcp-picker-btn" id="cg-mcp-picker-btn" title="' + h(t('勾选本次对话可使用的 MCP 能力', 'Select MCP capabilities for this chat')) + '">' + plugSvg() + '<span>MCP</span><span class="ab-mcp-picker-badge">…</span></button>'
      + '<div class="ab-mcp-popover" id="cg-mcp-popover" hidden></div>';
    controls.appendChild(wrap);
    if(!pickerState.loaded) refreshServers();
  }
  syncBadge();
}

function syncFromChat(chat){
  if(chat && chat.mcpConfig){
    pickerState.config = normalizeCfg(chat.mcpConfig);
  }else if(!chat){
    pickerState.config = loadDefaultConfig();
  }
  syncBadge();
  if(pickerState.open) renderPopover();
}

function getConfig(){
  return normalizeCfg(pickerState.config);
}

document.addEventListener('click', function(ev){
  var wrap = document.getElementById('cg-mcp-picker');
  var pop = document.getElementById('cg-mcp-popover');
  if(!wrap || !pop) return;
  if(ev.target && ev.target.closest && ev.target.closest('#cg-mcp-picker-btn')){
    ev.preventDefault();
    ev.stopPropagation();
    pickerState.open = !pickerState.open;
    pop.hidden = !pickerState.open;
    if(pickerState.open){
      refreshServers().then(renderPopover);
    }
    return;
  }
  if(ev.target && ev.target.id === 'cg-pop-mcp-close'){
    pickerState.open = false;
    pop.hidden = true;
    return;
  }
  if(ev.target && ev.target.id === 'cg-pop-mcp-manage'){
    pickerState.open = false;
    pop.hidden = true;
    if(typeof switchView === 'function') switchView('mcp');
    if(typeof window.mhOpenExternalTab === 'function') window.mhOpenExternalTab();
    return;
  }
  if(pickerState.open && !wrap.contains(ev.target)){
    pickerState.open = false;
    pop.hidden = true;
  }
});

document.addEventListener('change', function(ev){
  var pop = document.getElementById('cg-mcp-popover');
  if(pop && ev.target && pop.contains(ev.target) && ev.target.type === 'checkbox'){
    applyPopoverChange();
  }
});

window.addEventListener('cockpit:mcpserverschange', function(ev){
  if(ev && ev.detail && Array.isArray(ev.detail.servers)){
    pickerState.servers = ev.detail.servers;
    pickerState.loaded = true;
    syncBadge();
    if(pickerState.open) renderPopover();
  }else{
    refreshServers();
  }
});

window.cgMcpPicker = {
  mount: mount,
  getConfig: getConfig,
  syncFromChat: syncFromChat,
  refreshServers: refreshServers
};
})();
