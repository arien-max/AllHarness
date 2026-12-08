/* AllHarness MCP Hub: 5-Workspace Gateway MCP Console, Security & RBAC, Interactive Inspector, Monitor, and Diagnostics. */
(function(){
'use strict';

var mhState = {
  data: null,
  lastSig: '',
  loading: false,
  pollTimer: null,
  activeTab: 'overview',
  clientTab: 'claude-code',
  preset: 'full',
  customToolsets: ['core', 'board', 'workflow', 'fs'],
  newToken: '',
  oauthVisible: false,
  confirmRotate: false,
  confirmRevokeId: '',
  confirmKillAll: false,
  editingTokenId: '',
  projQ: '',
  inspMode: 'tools',
  inspToolset: 'all',
  inspAccess: 'all',
  inspQ: '',
  inspSelected: '',
  inspArgsText: '{}',
  inspResVars: {},
  inspPromptArgs: {},
  inspRunning: false,
  inspResp: null,
  inspShowRaw: false,
  monCallFilter: 'all',
  monCallQ: '',
  recentPage: 1,
  recentPageSize: 10,
  auditScope: 'all',
  auditResult: 'all',
  auditQ: '',
  logsCat: 'all',
  logsItems: [],
  logsTotal: 0,
  logsPage: 1,
  logsPageSize: 20,
  logsPages: 1,
  logsQueryMs: 0,
  logsLoading: false,
  logsLoaded: false,
  logsError: '',
  logsExpandedId: 0,
  stepCache: {},
  stepLoadingId: 0,
  _logsReqSeq: 0,
  checkSteps: [],
  checking: false
};

function mhT(zh, en){
  return (typeof state !== 'undefined' && state.lang === 'zh') ? zh : en;
}

function mhUpdateNavLabel(){
  var el = document.getElementById('mh-nav-label');
  if(el) el.textContent = mhT('MCP 服务', 'MCP Server');
}

function mhIcon(name){
  // 细描边图标在 14px 下易碎成杂线，KPI/导航统一用更厚重的利落字形。
  var p = {
    mcp: '<circle cx="5" cy="9" r="2.3"/><circle cx="13" cy="5" r="2.3"/><circle cx="13" cy="13" r="2.3"/><path d="M7 8 10.7 5.9M7 10 10.7 12.1"/>',
    sessions: '<circle cx="6.8" cy="6.2" r="2.7"/><path d="M2.6 14.8a4.2 4.2 0 0 1 8.4 0"/><circle cx="13" cy="7.2" r="2.1"/><path d="M12 14.8h3.2a3 3 0 0 0-3.2-3"/>',
    catalog: '<rect x="2.8" y="2.8" width="5.4" height="5.4" rx="1.5"/><rect x="9.8" y="2.8" width="5.4" height="5.4" rx="1.5"/><rect x="2.8" y="9.8" width="5.4" height="5.4" rx="1.5"/><path d="M12.6 9.8h2.6v2.6M12.6 15.2h2.6v-2.6M9.8 12.6v2.6h2.6M15.2 12.6v2.6h-2.6"/>',
    calls: '<path d="M2.4 9.4h3.2l1.9-5.2 3.1 9.6 1.9-4.4h3.1"/>',
    latency: '<path d="M3.6 13.2a6.4 6.4 0 1 1 10.8 0"/><path d="M9 9.6 12.2 6"/><circle cx="9" cy="10" r=".9" fill="currentColor"/>',
    shield: '<path d="M9 2.6 14.5 5v4.1c0 3.2-2.3 5.5-5.5 6.3-3.2-.8-5.5-3.1-5.5-6.3V5z"/><rect x="6.9" y="7.6" width="4.2" height="3.6" rx="1"/><path d="M7.9 7.6V6.4a1.1 1.1 0 0 1 2.2 0v1.2"/>',
    overview: '<rect x="3" y="3" width="12" height="12" rx="2.2"/><path d="M6.5 7.5h5M6.5 10.5h3.5"/>',
    key: '<circle cx="6.2" cy="9" r="2.7"/><path d="M8.9 9h6.6M13 9v2.2M15 9v1.5"/>',
    inspector: '<path d="m6 6.5-3 2.5 3 2.5M12 6.5l3 2.5-3 2.5M10 4.5l-2 9"/>',
    monitor: '<path d="M3 13.5V9.5M7 13.5V6.5M11 13.5V8.5M15 13.5V4.5"/>',
    check: '<path d="m4.5 9.2 3 3 6-6.5"/>',
    search: '<circle cx="8" cy="8" r="4.6"/><path d="m11.4 11.4 3.4 3.4"/>',
    copy: '<rect x="6" y="6" width="8.5" height="9" rx="1.6"/><path d="M4.5 11.5H4a1.5 1.5 0 0 1-1.5-1.5V4A1.5 1.5 0 0 1 4 2.5h6A1.5 1.5 0 0 1 11.5 4v.5"/>',
    pause: '<path d="M6.2 4.8v8.4M11.8 4.8v8.4"/>',
    play: '<path d="M6.8 4.6v8.8l7-4.4z"/>',
    refresh: '<path d="M14.6 5.4A6.4 6.4 0 1 0 15.4 9"/><path d="M15 3.2v3h-3"/>',
    shieldcheck: '<path d="M9 2.5 14.5 5v4.2c0 3.2-2.3 5.5-5.5 6.3-3.2-.8-5.5-3.1-5.5-6.3V5z"/><path d="m6.8 8.8 1.6 1.6 3-3.4"/>',
    plug: '<path d="M7 2.5v3.5M11 2.5v3.5M5 6h8v2.5a4 4 0 0 1-8 0zM9 12.5v3"/>',
    chevron: '<path d="m7 5 4 4-4 4"/>',
    terminal: '<path d="m4.5 6 3 3-3 3"/><path d="M9 12h4.5"/>',
    braces: '<path d="M6.5 3.5c-1.2 0-1.8.6-1.8 1.8v1.9c0 .9-.4 1.5-1.2 1.8.8.3 1.2.9 1.2 1.8v1.9c0 1.2.6 1.8 1.8 1.8M11.5 3.5c1.2 0 1.8.6 1.8 1.8v1.9c0 .9.4 1.5 1.2 1.8-.8.3-1.2.9-1.2 1.8v1.9c0 1.2-.6 1.8-1.8 1.8"/>',
    file: '<path d="M4.5 2.5h6l3.5 3.5v9.5a1 1 0 0 1-1 1h-8.5a1 1 0 0 1-1-1v-12a1 1 0 0 1 1-1z"/><path d="M10.5 2.5V6H14"/>',
    wrap: '<path d="M3 5h12M3 9h9a2.5 2.5 0 0 1 0 5H9.5"/><path d="m11.2 12.3-1.7 1.7 1.7 1.7M3 13h4"/>'
  }[name] || '<circle cx="9" cy="9" r="3"/>';
  return '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + p + '</svg>';
}

// 线性比例条会被单个离群高延迟顶满整行（视觉上一条刺眼长红），统一用对数压缩，更接近观测工具的延迟分布表达。
function mhLogPct(ms, maxMs){
  var v = Math.max(0, Number(ms) || 0);
  var mx = Math.max(1, Number(maxMs) || 1);
  return Math.min(100, Math.max(4, Math.round((Math.log10(v + 1) / Math.log10(mx + 1)) * 100)));
}

function mhCount(n){
  return '<span class="mh-count">' + esc(String(n)) + '</span>';
}

function mhHelp(text){
  return '<span class="mh-help" title="' + esc(text) + '" aria-label="' + esc(text) + '">?</span>';
}

function mhCardTitle(title, count, helpText){
  return '<div class="mh-card-title-group"><h3 class="card-title">' + esc(title) + '</h3>' +
    (count !== undefined && count !== null && count !== '' ? mhCount(count) : '') +
    (helpText ? mhHelp(helpText) : '') + '</div>';
}

function mhInferCodeLang(title, code, explicitLang){
  if(explicitLang) return String(explicitLang).toLowerCase();
  var t = String(title || '').toLowerCase();
  if(t.indexOf('.json') >= 0 || t.indexOf('json') >= 0) return 'json';
  if(t.indexOf('.toml') >= 0 || t.indexOf('toml') >= 0) return 'toml';
  if(t.indexOf('nginx') >= 0) return 'nginx';
  if(t.indexOf('cli') >= 0 || t.indexOf('bash') >= 0 || t.indexOf('shell') >= 0) return 'bash';
  var s = String(code || '').trim();
  if(s && (s.charAt(0) === '{' || s.charAt(0) === '[')) return 'json';
  return 'text';
}

function mhLangLabel(lang){
  return { bash: 'SHELL', json: 'JSON', toml: 'TOML', nginx: 'NGINX', text: 'TEXT' }[lang] || String(lang || 'TEXT').toUpperCase();
}

function mhEscDecorate(raw){
  var s = String(raw || '');
  var re = /(<YOUR_TOKEN>|<WORKSPACE_ROOT>|<仅本机可见>|YOUR_VPS_IP|YOUR_FRPS_TOKEN|https?:\/\/[^\s"'<>]+)/g;
  var out = '', last = 0, m;
  while((m = re.exec(s)) !== null){
    if(m.index > last) out += esc(s.slice(last, m.index));
    var tok = m[0];
    if(tok.indexOf('http://') === 0 || tok.indexOf('https://') === 0){
      var trail = '';
      var tm = tok.match(/([,.;:!?\)\]]+)$/);
      if(tm){ trail = tm[1]; tok = tok.slice(0, tok.length - trail.length); }
      out += '<span class="mh-tok-url">' + mhEscWithPlaceholders(tok) + '</span>' + esc(trail);
    }else{
      out += '<span class="mh-tok-ph">' + esc(tok) + '</span>';
    }
    last = re.lastIndex;
  }
  if(last < s.length) out += esc(s.slice(last));
  return out;
}

function mhEscWithPlaceholders(raw){
  var s = String(raw || '');
  var re = /(<YOUR_TOKEN>|<WORKSPACE_ROOT>|<仅本机可见>|YOUR_VPS_IP|YOUR_FRPS_TOKEN)/g;
  var out = '', last = 0, m;
  while((m = re.exec(s)) !== null){
    if(m.index > last) out += esc(s.slice(last, m.index));
    out += '<span class="mh-tok-ph">' + esc(m[0]) + '</span>';
    last = re.lastIndex;
  }
  if(last < s.length) out += esc(s.slice(last));
  return out;
}

function mhHighlightJsonLine(line){
  var re = /("(?:\\.|[^"\\])*")(\s*:)?|\b(true|false|null)\b|(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)|([{}[\]:,])/g;
  var out = '', last = 0, m;
  while((m = re.exec(line)) !== null){
    if(m.index > last) out += esc(line.slice(last, m.index));
    if(m[1] !== undefined){
      if(m[2]) out += '<span class="mh-tok-key">' + esc(m[1]) + '</span><span class="mh-tok-punct">' + esc(m[2]) + '</span>';
      else out += '<span class="mh-tok-str">' + mhEscDecorate(m[1]) + '</span>';
    }else if(m[3] !== undefined || m[4] !== undefined){
      out += '<span class="mh-tok-num">' + esc(m[0]) + '</span>';
    }else{
      out += '<span class="mh-tok-punct">' + esc(m[0]) + '</span>';
    }
    last = re.lastIndex;
  }
  if(last < line.length) out += esc(line.slice(last));
  return out;
}

function mhSplitInlineComment(line){
  var inS = false, inD = false, escCh = false;
  for(var i = 0; i < line.length; i++){
    var ch = line.charAt(i);
    if(escCh){ escCh = false; continue; }
    if(ch === '\\' && inD){ escCh = true; continue; }
    if(ch === '\'' && !inD){ inS = !inS; continue; }
    if(ch === '"' && !inS){ inD = !inD; continue; }
    if(ch === '#' && !inS && !inD && (i === 0 || /\s/.test(line.charAt(i - 1)))){
      return [line.slice(0, i), line.slice(i)];
    }
  }
  return [line, ''];
}

function mhHighlightBashLine(line){
  var parts = mhSplitInlineComment(line);
  var codePart = parts[0], cmt = parts[1];
  var re = /("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')|((?:^|\s)(?:--?[A-Za-z0-9_-]+))|(\b(?:claude|mcp|add|devin|acp|export|python|npx|uvx|node)\b)/g;
  var out = '', last = 0, m;
  while((m = re.exec(codePart)) !== null){
    if(m.index > last) out += mhEscDecorate(codePart.slice(last, m.index));
    if(m[1] !== undefined){
      out += '<span class="mh-tok-str">' + mhEscDecorate(m[1]) + '</span>';
    }else if(m[2] !== undefined){
      var lead = m[2].match(/^\s*/)[0];
      out += esc(lead) + '<span class="mh-tok-flag">' + esc(m[2].slice(lead.length)) + '</span>';
    }else{
      out += '<span class="mh-tok-cmd">' + esc(m[3]) + '</span>';
    }
    last = re.lastIndex;
  }
  if(last < codePart.length) out += mhEscDecorate(codePart.slice(last));
  if(cmt) out += '<span class="mh-tok-comment">' + esc(cmt) + '</span>';
  return out;
}

function mhHighlightTomlLine(line){
  if(/^\s*#/.test(line)) return '<span class="mh-tok-comment">' + esc(line) + '</span>';
  var sec = line.match(/^(\s*)(\[\[?[^\]\r\n]+\]\]?)(.*)$/);
  if(sec) return esc(sec[1]) + '<span class="mh-tok-cmd">' + esc(sec[2]) + '</span>' + (sec[3] ? mhHighlightTomlLine(sec[3]) : '');
  var kv = line.match(/^(\s*)([A-Za-z0-9_.-]+)(\s*=\s*)(.*)$/);
  if(kv){
    return esc(kv[1]) + '<span class="mh-tok-key">' + esc(kv[2]) + '</span><span class="mh-tok-punct">' + esc(kv[3]) + '</span>' + mhHighlightJsonLine(kv[4]);
  }
  return mhEscDecorate(line);
}

function mhHighlightNginxLine(line){
  var parts = mhSplitInlineComment(line);
  var codePart = parts[0], cmt = parts[1];
  var re = /(\$[A-Za-z0-9_]+)|("(?:\\.|[^"\\])*")|(\b(?:server|listen|server_name|location|proxy_[a-z_]+|ssl|http2|off)\b)|([{};])/g;
  var out = '', last = 0, m;
  while((m = re.exec(codePart)) !== null){
    if(m.index > last) out += mhEscDecorate(codePart.slice(last, m.index));
    if(m[1] !== undefined) out += '<span class="mh-tok-flag">' + esc(m[1]) + '</span>';
    else if(m[2] !== undefined) out += '<span class="mh-tok-str">' + mhEscDecorate(m[2]) + '</span>';
    else if(m[3] !== undefined) out += '<span class="mh-tok-key">' + esc(m[3]) + '</span>';
    else out += '<span class="mh-tok-punct">' + esc(m[4]) + '</span>';
    last = re.lastIndex;
  }
  if(last < codePart.length) out += mhEscDecorate(codePart.slice(last));
  if(cmt) out += '<span class="mh-tok-comment">' + esc(cmt) + '</span>';
  return out;
}

function mhHighlightLine(line, lang){
  if(!line) return '';
  if(lang === 'json') return mhHighlightJsonLine(line);
  if(lang === 'bash') return mhHighlightBashLine(line);
  if(lang === 'toml') return mhHighlightTomlLine(line);
  if(lang === 'nginx') return mhHighlightNginxLine(line);
  var lbl = line.match(/^(\s*[^:\n]{1,36}[：:])(.*)$/);
  if(lbl) return '<span class="mh-tok-key">' + esc(lbl[1]) + '</span>' + mhEscDecorate(lbl[2]);
  return mhEscDecorate(line);
}

function mhRenderCodeLines(code, lang, showLineNumbers){
  var norm = String(code == null ? '' : code).replace(/\r\n/g, '\n');
  var lines = norm.split('\n');
  var heavy = norm.length > 30000 || lines.length > 500;
  var isSingle = lines.length === 1;
  var usePrompt = isSingle && lang === 'bash';
  var useGutter = !isSingle && showLineNumbers !== false;
  var html = '';
  for(var i = 0; i < lines.length; i++){
    var body = heavy ? esc(lines[i]) : mhHighlightLine(lines[i], lang);
    if(!body) body = ' ';
    html += '<span class="mh-code-line">';
    if(usePrompt) html += '<span class="mh-code-prompt" aria-hidden="true">$</span>';
    else if(useGutter) html += '<span class="mh-code-ln" aria-hidden="true">' + (i + 1) + '</span>';
    html += '<span class="mh-code-src">' + body + '</span></span>';
  }
  return { html: html, plainSingle: !usePrompt && !useGutter };
}

function mhCodeBlockHtml(opts){
  opts = opts || {};
  var rawCode = String(opts.code == null ? '' : opts.code);
  var lang = mhInferCodeLang(opts.title, rawCode, opts.lang);
  var icoName = lang === 'bash' ? 'terminal' : (lang === 'json' ? 'braces' : 'file');
  var wrapOn = !!opts.defaultWrap;
  var rendered = mhRenderCodeLines(rawCode, lang, opts.showLineNumbers);
  var headCls = 'mh-code-head' + (opts.badgesHtml ? ' has-badges' : '');
  var cardCls = 'mh-code-card' + (opts.nested ? ' mh-code-card-nested' : '');
  var preCls = 'mh-code' + (wrapOn ? ' is-wrap' : '') + (rendered.plainSingle ? ' is-plain-single' : '');
  var wrapLbl = mhT('自动换行', 'Wrap');
  var copyLbl = mhT('复制', 'Copy');
  return '<div class="' + cardCls + '">' +
    '<div class="' + headCls + '">' +
      '<div class="mh-code-meta">' +
        '<span class="mh-code-ico">' + mhIcon(icoName) + '</span>' +
        '<span class="mh-code-title" title="' + esc(opts.title || '') + '">' + esc(opts.title || '') + '</span>' +
        '<span class="mh-code-lang">' + esc(mhLangLabel(lang)) + '</span>' +
        (opts.badgesHtml ? '<span class="mh-code-badges">' + opts.badgesHtml + '</span>' : '') +
      '</div>' +
      '<div class="mh-code-acts">' +
        (opts.extraActsHtml || '') +
        '<button class="mh-code-btn mh-code-btn-wrap' + (wrapOn ? ' is-active' : '') + '" type="button" data-mh-act="code-wrap" aria-pressed="' + (wrapOn ? 'true' : 'false') + '" title="' + esc(wrapLbl) + '">' + mhIcon('wrap') + '<span class="mh-code-btn-lbl">' + esc(wrapLbl) + '</span></button>' +
        '<button class="mh-code-btn mh-code-btn-copy" type="button" data-mh-act="copy" data-mh-val="' + esc(rawCode) + '">' + mhIcon('copy') + '<span class="mh-code-btn-lbl">' + esc(copyLbl) + '</span></button>' +
      '</div>' +
    '</div>' +
    '<pre class="' + preCls + '"><code class="mh-code-lines">' + rendered.html + '</code></pre>' +
  '</div>';
}
window.mhRenderCodeCard = mhCodeBlockHtml;

function mhMountShell(){
  var nav = document.querySelector('nav.nav');
  if(nav && !nav.querySelector('[data-view="mcp"]')){
    var btn = document.createElement('button');
    btn.className = 'nav-item';
    btn.type = 'button';
    btn.setAttribute('data-view', 'mcp');
    btn.innerHTML =
      '<span class="nav-left"><span class="nav-ico" aria-hidden="true">' +
      '<svg viewBox="0 0 18 18"><circle cx="5" cy="9" r="2.1"/><circle cx="13" cy="5" r="2.1"/><circle cx="13" cy="13" r="2.1"/><path d="M6.9 8.1 11.1 5.9M6.9 9.9 11.1 12.1"/></svg>' +
      '</span><span class="nav-label" id="mh-nav-label"></span></span><span class="nav-badge" id="nb-mcp">MCP</span>';
    var settingsNav = nav.querySelector('[data-view="settings"]');
    if(settingsNav) nav.insertBefore(btn, settingsNav);
    else nav.appendChild(btn);
  }
  if(!document.getElementById('view-mcp')){
    var sec = document.createElement('section');
    sec.className = 'view';
    sec.id = 'view-mcp';
    sec.innerHTML = '<div id="mh-root" class="mh-wrap"><div id="mh-shell"></div><div id="mh-body"></div></div>';
    var settingsView = document.getElementById('view-settings');
    if(settingsView && settingsView.parentNode) settingsView.parentNode.insertBefore(sec, settingsView);
    else document.body.appendChild(sec);
  }
  mhUpdateNavLabel();
}

function mhIsLoopbackHost(host){
  return host === '127.0.0.1' || host === 'localhost' || host === '::1' || host === '[::1]';
}

function mhBaseOrigin(){
  var s = (mhState.data && mhState.data.settings) || {};
  if(s.publicBaseUrl) return String(s.publicBaseUrl).replace(/\/+$/, '');
  return window.location.origin;
}

function mhQuerySuffix(){
  if(mhState.preset === 'dev') return '?toolsets=dev';
  if(mhState.preset === 'lite') return '?toolsets=lite';
  if(mhState.preset === 'readonly') return '?readonly=1';
  if(mhState.preset === 'custom'){
    var list = mhState.customToolsets.length ? mhState.customToolsets : ['core'];
    return '?toolsets=' + encodeURIComponent(list.join(','));
  }
  return '';
}

function mhHttpUrl(){ return mhBaseOrigin() + '/_board/mcp' + mhQuerySuffix(); }
function mhSseUrl(){ return mhBaseOrigin() + '/_board/mcp/sse' + mhQuerySuffix(); }
function mhManifestUrl(){ return mhBaseOrigin() + '/_board/mcp/manifest'; }
function mhTokenPlaceholder(){ return mhState.newToken || '<YOUR_TOKEN>'; }

function mhConfigSnippets(){
  var url = mhHttpUrl();
  var sse = mhSseUrl();
  var tok = mhTokenPlaceholder();
  var repoRoot = (mhState.data && mhState.data.repoRoot) ? String(mhState.data.repoRoot) : '<WORKSPACE_ROOT>';
  var proxyPath = repoRoot.replace(/\\/g, '/') + '/tools/agent_board/mcp_stdio_proxy.py';
  var s = (mhState.data && mhState.data.settings) || {};
  var pubHost = 'mcp.yourdomain.com';
  try{ if(s.publicBaseUrl) pubHost = new URL(s.publicBaseUrl).host || pubHost; }catch(_e){}
  var queryUrl = url + (url.indexOf('?') >= 0 ? '&' : '?') + 'token=' + encodeURIComponent(tok);
  var oauth = (mhState.data && mhState.data.oauth) || {};

  var frpcToml = [
    'serverAddr = "YOUR_VPS_IP"',
    'serverPort = 7000',
    'auth.token = "YOUR_FRPS_TOKEN"',
    '',
    '[[proxies]]',
    'name = "allharness-mcp"',
    'type = "http"',
    'localIP = "127.0.0.1"',
    'localPort = ' + (window.location.port || '8790'),
    'customDomains = ["' + pubHost + '"]'
  ].join('\n');

  var nginxConf = [
    'server {',
    '    listen 443 ssl http2;',
    '    server_name ' + pubHost + ';',
    '    location /_board/mcp {',
    '        proxy_pass http://127.0.0.1:8080;',
    '        proxy_set_header Host $host;',
    '        proxy_set_header X-Real-IP $remote_addr;',
    '        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;',
    '        proxy_set_header X-Forwarded-Proto $scheme;',
    '        proxy_http_version 1.1;',
    '        proxy_set_header Connection "";',
    '        proxy_buffering off;',
    '        proxy_cache off;',
    '        proxy_read_timeout 3600s;',
    '    }',
    '}'
  ].join('\n');

  var oauthBlock = [
    mhT('MCP 服务器网址: ', 'MCP Server URL: ') + url,
    mhT('客户端 ID: ', 'Client ID: ') + (oauth.clientId || '<仅本机可见>'),
    mhT('客户端密钥: ', 'Client Secret: ') + (oauth.clientSecret || '<仅本机可见>'),
    '',
    mhT('授权流程：跳转 /_board/mcp/oauth/authorize 后粘贴 ahmcp_ 访问密钥完成绑定。', 'Flow: Redirects to /_board/mcp/oauth/authorize; paste an ahmcp_ token to approve.')
  ].join('\n');

  return {
    'claude-code': {
      label: 'Claude Code',
      blocks: [
        { title: mhT('CLI 一键添加', 'CLI command'), lang: 'bash', code: 'claude mcp add --transport http allharness "' + url + '" --header "Authorization: Bearer ' + tok + '"' },
        { title: '.mcp.json', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { type: 'http', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }
      ]
    },
    'codex': {
      label: 'Codex',
      blocks: [
        { title: '~/.codex/config.toml (' + mhT('直接 Header', 'inline header') + ')', lang: 'toml', code: '[mcp_servers.allharness]\nurl = "' + url + '"\nhttp_headers = { "Authorization" = "Bearer ' + tok + '" }' },
        { title: '~/.codex/config.toml (' + mhT('环境变量', 'env var') + ')', lang: 'toml', code: '# export ALLHARNESS_MCP_TOKEN="' + tok + '"\n[mcp_servers.allharness]\nurl = "' + url + '"\nbearer_token_env_var = "ALLHARNESS_MCP_TOKEN"' }
      ]
    },
    'cursor': {
      label: 'Cursor',
      blocks: [{ title: '.cursor/mcp.json', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'vscode': {
      label: 'VS Code',
      blocks: [{ title: '.vscode/mcp.json', lang: 'json', code: JSON.stringify({ servers: { allharness: { type: 'http', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'antigravity': {
      label: 'Antigravity',
      blocks: [{ title: '~/.gemini/config/mcp_config.json', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'workbuddy': {
      label: 'WorkBuddy',
      blocks: [
        { title: '~/.workbuddy/mcp.json', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { type: 'http', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) },
        { title: mhT('Pull 协作指令（发给 WorkBuddy）', 'Pull Loop Prompt (for WorkBuddy)'), lang: 'text', defaultWrap: true, code: mhT('调用 client_inbox_poll(client="workbuddy") 拉取网关指派任务与交接上下文；完成后用 task_verify + task_handoff 回传。', 'Call client_inbox_poll(client="workbuddy") to pull assigned tasks & handoffs; finish with task_verify + task_handoff.') }
      ]
    },
    'devin': {
      label: 'Devin',
      blocks: [
        { title: '.mcp.json (Devin Workspace / CLI)', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) },
        { title: mhT('原生 ACP 伴生 CLI', 'Native ACP Companion CLI'), lang: 'bash', code: 'devin acp   # ' + mhT('支持流式会话与行内审批，不改写全局 config.json', 'Native ACP streaming & inline approval without mutating global config.json') }
      ]
    },
    'codebuddy': {
      label: 'CodeBuddy',
      blocks: [{ title: '~/.codebuddy/mcp.json', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { type: 'http', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'trae': {
      label: 'Trae',
      blocks: [{ title: 'Trae MCP (Streamable HTTP)', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'windsurf': {
      label: 'Windsurf',
      blocks: [{ title: 'mcp_config.json', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { serverUrl: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'gemini': {
      label: 'Gemini CLI',
      blocks: [{ title: '~/.gemini/settings.json', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { httpUrl: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'opencode': {
      label: 'OpenCode',
      blocks: [{ title: 'opencode.json', lang: 'json', code: JSON.stringify({ mcp: { allharness: { type: 'remote', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'gemini-web': {
      label: mhT('Gemini 网页 / 穿透', 'Gemini Web / Tunnel'),
      blocks: [
        { title: mhT('OAuth 2.1 连接参数', 'OAuth 2.1 Connector'), lang: 'text', defaultWrap: true, code: oauthBlock },
        {
          title: mhT('Bearer / URL 参数方式', 'Bearer / Query Token URL'),
          lang: 'text',
          code: s.allowQueryToken
            ? (mhT('Header 方式: ', 'With Header: ') + url + '\nAuthorization: Bearer ' + tok + '\n\n' + mhT('URL 参数方式: ', 'Query Token URL: ') + queryUrl)
            : (url + '\nAuthorization: Bearer ' + tok)
        }
      ],
      folds: [
        { title: 'frpc.toml (' + mhT('本机穿透到 VPS', 'Local -> VPS tunnel') + ')', lang: 'toml', code: frpcToml },
        { title: 'Nginx (' + mhT('VPS 反代关闭缓冲', 'VPS reverse proxy') + ')', lang: 'nginx', code: nginxConf }
      ]
    },
    'stdio': {
      label: 'stdio',
      blocks: [{
        title: mhT('通用 stdio 代理 (Claude Desktop 等)', 'Universal stdio proxy'),
        lang: 'json',
        code: JSON.stringify({ mcpServers: { allharness: { command: 'python', args: [proxyPath, '--url', url], env: { ALLHARNESS_MCP_TOKEN: tok } } } }, null, 2)
      }]
    },
    'legacy-sse': {
      label: mhT('旧版 SSE', 'Legacy SSE'),
      blocks: [{ title: 'HTTP+SSE (2024-11-05)', lang: 'json', code: JSON.stringify({ mcpServers: { allharness: { url: sse, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    }
  };
}

function mhDataSig(d){
  if(!d) return '';
  var m = d.metrics || {};
  return JSON.stringify([
    d.enabled,
    d.role,
    (d.sessions || []).length,
    m.totalCalls || 0,
    m.errors || 0,
    m.activeSse || 0,
    m.rateLimited || 0,
    (d.tokens || []).length,
    d.auditTotal || (d.audit || []).length,
    d.settings || null,
    d.projects || null,
    (d.guiClients || []).map(function(g){ return [g.client, g.state, g.configured, g.pendingInbox]; })
  ]);
}

function mhLoadLogs(resetPage){
  var d = mhState.data;
  if(!d || !(d.isLocal && d.role === 'operator')) return Promise.resolve();
  if(resetPage) mhState.logsPage = 1;
  var seq = ++mhState._logsReqSeq;
  mhState.logsLoading = true;
  mhState.logsError = '';
  var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
  var qs = [
    'page=' + encodeURIComponent(mhState.logsPage || 1),
    'pageSize=' + encodeURIComponent(mhState.logsPageSize || 20),
    'scope=' + encodeURIComponent(mhState.auditScope || 'all'),
    'result=' + encodeURIComponent(mhState.auditResult || 'all')
  ];
  if(mhState.logsCat && mhState.logsCat !== 'all') qs.push('category=' + encodeURIComponent(mhState.logsCat));
  if(gp) qs.push('project=' + encodeURIComponent(gp));
  if(mhState.auditQ && mhState.auditQ.trim()) qs.push('q=' + encodeURIComponent(mhState.auditQ.trim()));
  return fetchJson('/_board/mcp/admin/logs?' + qs.join('&'), { headers: headers() }, 8000)
    .then(function(res){
      if(seq !== mhState._logsReqSeq) return;
      mhState.logsLoading = false;
      mhState.logsLoaded = true;
      if(res.ok && res.body && res.body.ok){
        mhState.logsItems = res.body.items || [];
        mhState.logsTotal = Number(res.body.total || 0);
        mhState.logsPage = Number(res.body.page || 1);
        mhState.logsPageSize = Number(res.body.pageSize || mhState.logsPageSize || 20);
        mhState.logsPages = Math.max(1, Number(res.body.pages || 1));
        mhState.logsQueryMs = Number(res.body.queryMs || 0);
      }else{
        mhState.logsError = (res.body && res.body.error) || mhT('加载日志失败', 'Failed to load logs');
      }
      mhRefreshLogsZone();
    })
    .catch(function(){
      if(seq !== mhState._logsReqSeq) return;
      mhState.logsLoading = false;
      mhState.logsLoaded = true;
      mhState.logsError = mhT('网络错误，无法加载操作日志', 'Network error loading logs');
      mhRefreshLogsZone();
    });
}

function mhToggleLogSteps(logId){
  var id = Number(logId || 0);
  if(!id) return;
  if(mhState.logsExpandedId === id){
    mhState.logsExpandedId = 0;
    mhRefreshLogsZone();
    return;
  }
  mhState.logsExpandedId = id;
  if(mhState.stepCache[id]){
    mhRefreshLogsZone();
    return;
  }
  mhState.stepLoadingId = id;
  mhRefreshLogsZone();
  fetchJson('/_board/mcp/admin/logs/detail?id=' + encodeURIComponent(id), { headers: headers() }, 8000)
    .then(function(res){
      if(mhState.stepLoadingId === id) mhState.stepLoadingId = 0;
      if(res.ok && res.body && res.body.ok){
        mhState.stepCache[id] = {
          item: res.body.item || null,
          steps: res.body.steps || [],
          queryMs: Number(res.body.queryMs || 0)
        };
      }else{
        mhState.stepCache[id] = { item: null, steps: [], error: (res.body && res.body.error) || mhT('加载步骤失败', 'Failed to load steps') };
      }
      mhRefreshLogsZone();
    })
    .catch(function(){
      if(mhState.stepLoadingId === id) mhState.stepLoadingId = 0;
      mhState.stepCache[id] = { item: null, steps: [], error: mhT('网络错误', 'Network error') };
      mhRefreshLogsZone();
    });
}

function mhRefreshStatus(force){
  if(mhState.loading) return Promise.resolve();
  mhState.loading = true;
  return fetchJson('/_board/mcp/admin/status', { headers: headers() }, 8000)
    .then(function(res){
      mhState.loading = false;
      if(res.ok && res.body){
        var prevTotal = mhState.data ? (mhState.data.auditTotal || 0) : 0;
        var sig = mhDataSig(res.body);
        var changed = force || sig !== mhState.lastSig;
        mhState.data = res.body;
        mhState.lastSig = sig;
        var nb = document.getElementById('nb-mcp');
        if(nb) nb.textContent = String((res.body.tools || []).length || 'MCP');
        if(changed) mhRender();
        if(window.MhExternal && !window.MhExternal.state.servers.length && !window.MhExternal.state.loading){
          window.MhExternal.loadServers().then(function(){ if(mhState.data) mhRenderShell(mhState.data); });
        }
        if(mhState.activeTab === 'monitor' && (force || (mhState.logsPage === 1 && !mhState.auditQ && !mhState.logsExpandedId && (res.body.auditTotal || 0) !== prevTotal))){
          mhLoadLogs(false);
        }
      }else if(force){
        mhRender();
      }
    })
    .catch(function(){ mhState.loading = false; });
}

function mhPostAdmin(path, bodyObj, okMsg, errMsg){
  return fetchJson(path, {
    method: 'POST',
    headers: headers({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(bodyObj || {})
  }, 8000).then(function(res){
    if(res.ok && res.body && res.body.ok){
      if(okMsg) toast(okMsg);
      mhRefreshStatus(true);
      return res.body;
    }
    toast((res.body && res.body.error) || errMsg || mhT('操作失败', 'Action failed'), true);
    return null;
  });
}

function mhUpdateSettings(patch){
  mhPostAdmin('/_board/mcp/admin/settings', patch, mhT('MCP 设置已保存', 'MCP settings saved'), mhT('保存设置失败', 'Failed to save settings'));
}

function mhSaveNetworkSettings(){
  var pubEl = document.getElementById('mh-pub-url');
  var oriEl = document.getElementById('mh-origins');
  mhUpdateSettings({
    publicBaseUrl: pubEl ? pubEl.value.trim() : '',
    allowedOrigins: oriEl ? oriEl.value.trim() : ''
  });
}

function mhSaveRateLimits(){
  var rpmEl = document.getElementById('mh-rate-rpm');
  var failEl = document.getElementById('mh-rate-fail');
  mhUpdateSettings({
    rateLimitRpm: rpmEl ? parseInt(rpmEl.value || '120', 10) : 120,
    authFailLimitPerMin: failEl ? parseInt(failEl.value || '30', 10) : 30
  });
}

function mhSaveCustomInstructions(){
  var el = document.getElementById('mh-custom-instructions');
  mhUpdateSettings({ customInstructions: el ? el.value : '' });
}

function mhAddOriginPreset(origin){
  var oriEl = document.getElementById('mh-origins');
  if(!oriEl) return;
  var parts = (oriEl.value || '').split(/[,\n]+/).map(function(s){ return s.trim(); }).filter(Boolean);
  if(parts.indexOf(origin) < 0) parts.push(origin);
  oriEl.value = parts.join(', ');
}

function mhCreateToken(){
  var lblEl = document.getElementById('mh-tok-label');
  var roleEl = document.getElementById('mh-tok-role');
  var projEl = document.getElementById('mh-tok-proj');
  var remEl = document.getElementById('mh-tok-remote');
  var hostEl = document.getElementById('mh-tok-host');
  var expEl = document.getElementById('mh-tok-exp');
  var payload = {
    label: lblEl ? lblEl.value.trim() : '',
    role: roleEl ? roleEl.value : 'viewer',
    projects: (projEl && projEl.value) ? [projEl.value] : [],
    allowRemote: remEl ? !!remEl.checked : false,
    allowHostControl: hostEl ? !!hostEl.checked : false,
    expiresDays: expEl ? parseInt(expEl.value || '0', 10) : 0
  };
  fetchJson('/_board/mcp/admin/tokens', {
    method: 'POST',
    headers: headers({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload)
  }, 8000).then(function(res){
    if(res.ok && res.body && res.body.ok){
      mhState.newToken = res.body.token || '';
      if(lblEl) lblEl.value = '';
      toast(mhT('MCP 令牌已生成（仅显示这一次）', 'MCP token created (shown once)'));
      mhRefreshStatus(true);
    }else{
      toast((res.body && res.body.error) || mhT('生成令牌失败', 'Failed to create token'), true);
    }
  });
}

function mhUpdateToken(id){
  var lblEl = document.getElementById('mh-tk-lbl-' + id);
  var roleEl = document.getElementById('mh-tk-role-' + id);
  var projEl = document.getElementById('mh-tk-proj-' + id);
  var remEl = document.getElementById('mh-tk-rem-' + id);
  var hostEl = document.getElementById('mh-tk-host-' + id);
  mhState.editingTokenId = '';
  mhPostAdmin('/_board/mcp/admin/tokens/update', {
    id: id,
    label: lblEl ? lblEl.value.trim() : '',
    role: roleEl ? roleEl.value : 'viewer',
    projects: (projEl && projEl.value) ? [projEl.value] : [],
    allowRemote: remEl ? !!remEl.checked : false,
    allowHostControl: hostEl ? !!hostEl.checked : false
  }, mhT('密钥权限已保存', 'Token updated'), mhT('保存密钥失败', 'Update failed'));
}

function mhRunSelfCheck(){
  if(mhState.checking) return;
  mhState.checking = true;
  mhState.checkSteps = [];
  mhState.activeTab = 'diagnostics';
  mhRender();

  var sid = '';
  var url = '/_board/mcp';

  function rpc(method, params, id){
    var t0 = performance.now();
    var h = headers({ 'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream' });
    if(sid) h['Mcp-Session-Id'] = sid;
    return fetch(url, {
      method: 'POST',
      headers: h,
      body: JSON.stringify({ jsonrpc: '2.0', id: id, method: method, params: params || {} })
    }).then(function(r){
      var newSid = r.headers.get('Mcp-Session-Id');
      if(newSid) sid = newSid;
      return r.json().then(function(body){
        return { ok: r.ok && !body.error, status: r.status, ms: Math.round(performance.now() - t0), body: body, hdrs: r.headers };
      });
    });
  }

  function timedGet(path, label, checkFn){
    var t0 = performance.now();
    return fetch(path, { headers: headers() }).then(function(r){
      return r.json().then(function(b){
        var ok = r.ok && (!checkFn || checkFn(b));
        mhState.checkSteps.push({ step: label, ok: ok, ms: Math.round(performance.now() - t0), detail: ok ? ('HTTP ' + r.status) : 'invalid payload' });
      });
    });
  }

  timedGet('/_board/mcp/manifest', 'GET /_board/mcp/manifest', function(b){ return !!(b && b.protocolVersions); })
    .then(function(){
      return timedGet('/.well-known/oauth-protected-resource', 'GET /.well-known/oauth-protected-resource', function(b){ return !!(b && b.resource); });
    })
    .then(function(){
      return rpc('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'cockpit-selfcheck', version: '2.0' } }, 1);
    })
    .then(function(r1){
      var res = (r1.body && r1.body.result) || {};
      var hasComp = !!(res.capabilities && res.capabilities.completions);
      mhState.checkSteps.push({ step: 'POST initialize (2025-11-25)', ok: r1.ok && hasComp, ms: r1.ms, detail: r1.ok ? ('proto ' + res.protocolVersion + (hasComp ? ' + completions' : '')) : 'failed' });
      var t0 = performance.now();
      var h = headers({ 'Content-Type': 'application/json' });
      if(sid) h['Mcp-Session-Id'] = sid;
      return fetch(url, { method: 'POST', headers: h, body: JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) })
        .then(function(rn){
          mhState.checkSteps.push({ step: 'POST notifications/initialized', ok: rn.status === 202, ms: Math.round(performance.now() - t0), detail: 'HTTP ' + rn.status });
        });
    })
    .then(function(){ return rpc('ping', {}, 2); })
    .then(function(rp){
      mhState.checkSteps.push({ step: 'POST ping', ok: rp.ok, ms: rp.ms, detail: rp.ok ? 'pong' : 'failed' });
      return Promise.all([rpc('tools/list', {}, 3), rpc('resources/list', {}, 4), rpc('prompts/list', {}, 5)]);
    })
    .then(function(arr){
      var tCnt = (arr[0].body && arr[0].body.result && arr[0].body.result.tools || []).length;
      var rCnt = (arr[1].body && arr[1].body.result && arr[1].body.result.resources || []).length;
      var pCnt = (arr[2].body && arr[2].body.result && arr[2].body.result.prompts || []).length;
      var ok = arr[0].ok && arr[1].ok && arr[2].ok && tCnt > 0;
      mhState.checkSteps.push({ step: 'tools/list + resources/list + prompts/list', ok: ok, ms: arr[0].ms + arr[1].ms + arr[2].ms, detail: tCnt + ' tools · ' + rCnt + ' res · ' + pCnt + ' prompts' });
      return rpc('completion/complete', { ref: { type: 'ref/prompt', name: 'remote_develop' }, argument: { name: 'project', value: '' } }, 6);
    })
    .then(function(rc){
      var vals = rc.body && rc.body.result && rc.body.result.completion && rc.body.result.completion.values;
      mhState.checkSteps.push({ step: 'POST completion/complete', ok: rc.ok && Array.isArray(vals), ms: rc.ms, detail: Array.isArray(vals) ? (vals.length + ' suggestions') : 'failed' });
      return Promise.all([
        rpc('tools/call', { name: 'gateway_overview', arguments: {} }, 7),
        rpc('tools/call', { name: 'project_info', arguments: {} }, 8)
      ]);
    })
    .then(function(calls){
      var c1 = calls[0], c2 = calls[1];
      var err1 = c1.body && c1.body.result && c1.body.result.isError;
      var err2 = c2.body && c2.body.result && c2.body.result.isError;
      var sc = c2.body && c2.body.result && c2.body.result.structuredContent;
      var detail = (err1 || err2) ? 'isError' : ((sc && sc.project) ? (sc.project + ' (' + ((sc.stacks || []).join(',') || 'generic') + ')') : 'structuredContent ok');
      mhState.checkSteps.push({ step: 'tools/call gateway_overview + project_info', ok: c1.ok && c2.ok && !err1 && !err2, ms: c1.ms + c2.ms, detail: detail });
      var t0 = performance.now();
      return fetch(url, { method: 'DELETE', headers: headers(sid ? { 'Mcp-Session-Id': sid } : {}) })
        .then(function(rd){
          mhState.checkSteps.push({ step: 'DELETE /_board/mcp session', ok: rd.status === 204, ms: Math.round(performance.now() - t0), detail: 'HTTP ' + rd.status });
        });
    })
    .catch(function(err){
      mhState.checkSteps.push({ step: 'error', ok: false, ms: 0, detail: String(err) });
    })
    .finally(function(){
      mhState.checking = false;
      mhRefreshStatus(true);
    });
}

function mhTemplateFromSchema(schema){
  var props = (schema && schema.properties) || {};
  var req = (schema && schema.required) || [];
  var out = {};
  Object.keys(props).forEach(function(k){
    if(req.indexOf(k) < 0) return;
    var p = props[k] || {};
    if(p.enum && p.enum.length) out[k] = p.enum[0];
    else if(p.type === 'integer' || p.type === 'number') out[k] = p.minimum !== undefined ? p.minimum : 1;
    else if(p.type === 'boolean') out[k] = false;
    else if(p.type === 'array') out[k] = [];
    else out[k] = '';
  });
  return JSON.stringify(out, null, 2);
}

function mhSelectInspectorItem(mode, id){
  var d = mhState.data || {};
  mhState.inspMode = mode;
  mhState.inspSelected = id;
  mhState.inspResp = null;
  if(mode === 'tools'){
    var tool = (d.tools || []).filter(function(t){ return t.name === id; })[0];
    mhState.inspArgsText = tool ? mhTemplateFromSchema(tool.inputSchema) : '{}';
  }
  mhRenderBody();
}

function mhRunInspector(){
  if(mhState.inspRunning) return;
  var d = mhState.data || {};
  var mode = mhState.inspMode;
  var sel = mhState.inspSelected;
  var reqPayload = null;

  if(mode === 'tools'){
    var ed = document.getElementById('mh-insp-json');
    var raw = ed ? ed.value : mhState.inspArgsText;
    mhState.inspArgsText = raw;
    var parsedArgs = {};
    try{ parsedArgs = raw.trim() ? JSON.parse(raw) : {}; }
    catch(e){
      mhState.inspResp = { ok: false, status: 400, ms: 0, error: 'JSON parse error: ' + e.message, req: null, raw: null };
      mhRenderBody();
      return;
    }
    reqPayload = { jsonrpc: '2.0', id: Date.now(), method: 'tools/call', params: { name: sel, arguments: parsedArgs } };
  }else if(mode === 'resources'){
    var uri = sel;
    if(uri.indexOf('{') >= 0){
      uri = uri.replace(/\{([^}]+)\}/g, function(_, vname){
        var inp = document.getElementById('mh-res-var-' + vname);
        var val = inp ? inp.value.trim() : (mhState.inspResVars[vname] || '');
        mhState.inspResVars[vname] = val;
        return encodeURIComponent(val);
      });
    }
    reqPayload = { jsonrpc: '2.0', id: Date.now(), method: 'resources/read', params: { uri: uri } };
  }else if(mode === 'prompts'){
    var prompt = (d.prompts || []).filter(function(p){ return p.name === sel; })[0] || {};
    var pargs = {};
    (prompt.arguments || []).forEach(function(a){
      var inp = document.getElementById('mh-prm-arg-' + a.name);
      var val = inp ? inp.value : (mhState.inspPromptArgs[a.name] || '');
      mhState.inspPromptArgs[a.name] = val;
      if(val !== '') pargs[a.name] = val;
    });
    reqPayload = { jsonrpc: '2.0', id: Date.now(), method: 'prompts/get', params: { name: sel, arguments: pargs } };
  }
  if(!reqPayload) return;

  mhState.inspRunning = true;
  mhRenderBody();
  var t0 = performance.now();
  fetch('/_board/mcp', {
    method: 'POST',
    headers: headers({ 'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream' }),
    body: JSON.stringify(reqPayload)
  }).then(function(r){
    return r.json().then(function(body){
      mhState.inspRunning = false;
      mhState.inspResp = {
        ok: r.ok && !body.error && !(body.result && body.result.isError),
        status: r.status,
        ms: Math.round(performance.now() - t0),
        req: reqPayload,
        raw: body
      };
      mhRenderBody();
    });
  }).catch(function(err){
    mhState.inspRunning = false;
    mhState.inspResp = { ok: false, status: 0, ms: Math.round(performance.now() - t0), error: String(err), req: reqPayload, raw: null };
    mhRenderBody();
  });
}

function mhComputeStats(d){
  var m = d.metrics || {};
  var total = m.totalCalls || 0;
  var errs = m.errors || 0;
  var errRate = total ? ((errs * 100 / total).toFixed(1) + '%') : '0%';
  var byTool = m.byTool || {};
  var avgSum = 0, p95Max = 0, callN = 0;
  Object.keys(byTool).forEach(function(k){
    var row = byTool[k];
    if(row.calls){
      avgSum += row.avgMs * row.calls;
      callN += row.calls;
      if((row.p95Ms || 0) > p95Max) p95Max = row.p95Ms;
    }
  });
  var avgMs = callN ? (avgSum / callN).toFixed(1) + 'ms' : '0ms';
  var p95Ms = p95Max ? p95Max.toFixed(1) + 'ms' : '0ms';
  return { total: total, errs: errs, errRate: errRate, avgMs: avgMs, p95Ms: p95Ms, activeSse: m.activeSse || 0, rateLimited: m.rateLimited || 0 };
}

function mhRenderShell(d){
  var shell = document.getElementById('mh-shell');
  if(!shell) return;
  var s = d.settings || {};
  var isOn = d.enabled !== false && s.enabled !== false;
  var isOp = !!(d.isLocal && d.role === 'operator');
  var st = mhComputeStats(d);
  var sec = d.security || {};
  var postureLabel = !isOn ? mhT('已暂停', 'Disabled') : (sec.remoteWriteActive ? mhT('远程可写', 'Remote Write') : (s.allowRemote ? mhT('远程只读', 'Remote RO') : mhT('仅本机', 'Local Only')));
  var postureCls = !isOn ? 'err' : (sec.remoteWriteActive ? 'warn' : 'ok');
  var postureSub = !isOn ? '503' : ('RPM ' + String(sec.rateLimitRpm || s.rateLimitRpm || 120));
  if(isOn && !s.allowRemote) postureSub = 'Loopback';
  var errPct = st.total ? (st.errs * 100 / st.total) : 0;
  var callsTone = errPct > 5 ? 'err' : (errPct > 0 ? 'warn' : 'ok');

  var fed = d.federation || {};
  var fedToolsCnt = fed.federatedToolsCount || 0;
  var html = '<div class="mh-deck"><div class="mh-deck-head">' +
    '<div class="mh-deck-id"><span class="mh-mark">' + mhIcon('mcp') + '</span><div class="mh-title-group">' +
    '<div class="mh-title-row"><h2 class="mh-title">' + esc(mhT('AllHarness MCP 网关控制台', 'AllHarness MCP Gateway Console')) + '</h2>' +
    '<span class="mh-status-pill ' + (isOn ? 'ok' : 'err') + '"><i></i>' + (isOn ? 'ONLINE' : 'DISABLED') + '</span></div>' +
    '<div class="mh-proto-bar"><span class="mh-proto-pill">MCP 2025-11-25</span><span class="mh-proto-text">Streamable HTTP · Legacy SSE · OAuth 2.1 · stdio</span></div>' +
    '</div></div><div class="mh-deck-actions">' +
    (isOp ? '<button class="btn" type="button" data-mh-act="open-add-external">' + mhIcon('plug') + '<span>' + esc(mhT('本地 MCP / Agent 聚合', 'MCP Federation')) + '</span></button>' : '') +
    (isOp ? '<button class="btn" type="button" data-mh-act="toggle-setting" data-mh-key="enabled" data-mh-next="' + (!isOn ? '1' : '0') + '">' + mhIcon(isOn ? 'pause' : 'play') + '<span>' + esc(isOn ? mhT('暂停服务', 'Disable') : mhT('开启服务', 'Enable')) + '</span></button>' : '') +
    '<button class="btn primary" type="button" data-mh-act="selfcheck"' + (mhState.checking ? ' disabled' : '') + '>' + mhIcon('shieldcheck') + '<span>' + esc(mhState.checking ? mhT('自检中…', 'Checking…') : mhT('协议自检', 'Self-Check')) + '</span></button>' +
    '<button class="btn mh-icon-btn" type="button" data-mh-act="refresh" title="' + esc(mhT('刷新', 'Refresh')) + '" aria-label="' + esc(mhT('刷新', 'Refresh')) + '">' + mhIcon('refresh') + '</button>' +
    '</div></div>';

  html += '<div class="mh-kpi-band">' +
    '<div class="mh-kpi clickable" data-tone="accent" data-mh-act="nav" data-mh-tab="monitor"><div class="mh-kpi-top"><span class="mh-kpi-lbl">' + esc(mhT('活跃会话 / SSE', 'Sessions / SSE')) + '</span><span class="mh-kpi-ico">' + mhIcon('sessions') + '</span></div><div class="mh-kpi-val"><span>' + (d.sessions || []).length + '</span><span class="mh-kpi-sub">' + st.activeSse + ' SSE</span></div></div>' +
    '<div class="mh-kpi clickable" data-tone="violet" data-mh-act="nav" data-mh-tab="inspector"><div class="mh-kpi-top"><span class="mh-kpi-lbl">' + esc(mhT('能力目录', 'Catalog')) + '</span><span class="mh-kpi-ico">' + mhIcon('catalog') + '</span></div><div class="mh-kpi-val"><span>' + (d.tools || []).length + '</span><span class="mh-kpi-sub">' + (d.resourcesCount || 0) + ' R · ' + (d.promptsCount || 0) + ' P' + (fedToolsCnt ? (' · +' + fedToolsCnt + mhT(' 聚合', ' fed')) : '') + '</span></div></div>' +
    '<div class="mh-kpi clickable" data-tone="' + callsTone + '" data-mh-act="nav" data-mh-tab="monitor"><div class="mh-kpi-top"><span class="mh-kpi-lbl">' + esc(mhT('调用 / 错误率', 'Calls / Err')) + '</span><span class="mh-kpi-ico">' + mhIcon('calls') + '</span></div><div class="mh-kpi-val"><span>' + st.total + '</span><span class="mh-kpi-sub">' + st.errRate + '</span></div></div>' +
    '<div class="mh-kpi clickable" data-tone="accent" data-mh-act="nav" data-mh-tab="monitor"><div class="mh-kpi-top"><span class="mh-kpi-lbl">' + esc(mhT('平均 / P95 耗时', 'Avg / P95')) + '</span><span class="mh-kpi-ico">' + mhIcon('latency') + '</span></div><div class="mh-kpi-val"><span>' + st.avgMs + '</span><span class="mh-kpi-sub">/ ' + st.p95Ms + '</span></div></div>' +
    '<div class="mh-kpi clickable" data-tone="' + postureCls + '" data-mh-act="nav" data-mh-tab="security"><div class="mh-kpi-top"><span class="mh-kpi-lbl">' + esc(mhT('安全态势', 'Security Posture')) + '</span><span class="mh-kpi-ico">' + mhIcon('shield') + '</span></div><div class="mh-kpi-val mh-kpi-posture"><i class="mh-posture-dot ' + postureCls + '"></i><strong>' + esc(postureLabel) + '</strong><span class="mh-kpi-sub mh-posture-sub">' + esc(postureSub) + '</span></div></div>' +
    '</div>';

  var fedExpTotal = (fed.exposedServers || 0) + (fed.exposedAgents || 0);
  var extCnt = fedExpTotal > 0 ? String(fedExpTotal) : ((window.MhExternal && window.MhExternal.state && Array.isArray(window.MhExternal.state.servers) && window.MhExternal.state.servers.length)
    ? Math.max(0, window.MhExternal.state.servers.length - 1)
    : '');
  var navTabs = [
    { id: 'overview', ico: 'overview', label: mhT('概览与接入', 'Overview & Connect') },
    { id: 'external', ico: 'plug', label: mhT('本地 MCP / Agent 聚合', 'MCP Federation'), cnt: extCnt },
    { id: 'security', ico: 'key', label: mhT('安全与权限', 'Security & Access'), cnt: isOp ? (d.tokens || []).length : '' },
    { id: 'inspector', ico: 'inspector', label: mhT('工具与调试台', 'Catalog & Inspector'), cnt: (d.tools || []).length },
    { id: 'monitor', ico: 'monitor', label: mhT('监控与审计', 'Monitor & Audit'), cnt: (d.sessions || []).length },
    { id: 'diagnostics', ico: 'check', label: mhT('协议自检', 'Diagnostics'), cnt: mhState.checkSteps.length ? (mhState.checkSteps.filter(function(x){ return x.ok; }).length + '/' + mhState.checkSteps.length) : '' }
  ];

  html += '<div class="mh-nav-bar" role="tablist">';
  navTabs.forEach(function(tb){
    var isAct = mhState.activeTab === tb.id;
    html += '<button type="button" role="tab" aria-selected="' + (isAct ? 'true' : 'false') + '" class="mh-nav-btn' + (isAct ? ' active' : '') + '" data-mh-act="nav" data-mh-tab="' + tb.id + '">' +
      '<span class="mh-nav-ico">' + mhIcon(tb.ico) + '</span><span>' + esc(tb.label) + '</span>' + (tb.cnt !== '' && tb.cnt !== undefined ? ('<span class="mh-nav-cnt">' + esc(String(tb.cnt)) + '</span>') : '') + '</button>';
  });
  html += '</div></div>';
  if(shell.__mhHtml === html) return;
  shell.__mhHtml = html;
  shell.innerHTML = html;
}

function mhRenderOverview(d){
  var s = d.settings || {};
  var isOp = !!(d.isLocal && d.role === 'operator');
  var snippets = mhConfigSnippets();
  var activeClient = snippets[mhState.clientTab] ? mhState.clientTab : 'claude-code';
  var httpUrl = mhHttpUrl(), sseUrl = mhSseUrl(), manUrl = mhManifestUrl();
  var nonLoopback = !mhIsLoopbackHost(window.location.hostname);
  var proxyTip = mhT('本机开了 HTTP 代理时请设置 NO_PROXY=127.0.0.1,localhost，避免 MCP 请求被错误代理。', 'Set NO_PROXY=127.0.0.1,localhost when a local HTTP proxy is active so MCP traffic is not proxied.');

  var left = '<div class="card mh-studio-card"><div class="card-head"><div class="mh-card-title-group"><h3 class="card-title">' + esc(mhT('客户端接入配置生成器', 'Client Connect Studio')) + '</h3>' + mhHelp(proxyTip) + '</div>' +
    '<div class="mh-tabs mh-seg mh-presets">' +
    '<button class="mh-tab' + (mhState.preset === 'full' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="full">' + esc(mhT('完整', 'Full')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'dev' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="dev">' + esc(mhT('远程开发 dev', 'Dev')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'lite' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="lite">' + esc(mhT('精简 lite', 'Lite')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'readonly' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="readonly">' + esc(mhT('只读', 'Read-only')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'custom' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="custom">' + esc(mhT('自定义', 'Custom')) + '</button>' +
    '</div></div><div class="card-body">';

  if(mhState.preset === 'custom'){
    var allSets = d.toolsets || ['core','board','workflow','runs','chat','context','worktrees','deploy','fs'];
    left += '<div class="mh-chip-bar"><span class="mh-note">' + esc(mhT('选择工具集:', 'Toolsets:')) + '</span>';
    allSets.forEach(function(ts){
      var on = mhState.customToolsets.indexOf(ts) >= 0;
      left += '<button type="button" class="mh-chip' + (on ? ' on' : '') + '" data-mh-act="toggle-ts" data-mh-val="' + esc(ts) + '">' + esc(ts) + '</button>';
    });
    left += '</div>';
  }

  left += '<div class="mh-tabs mh-seg mh-seg-scroll mh-client-tabs">';
  Object.keys(snippets).forEach(function(key){
    left += '<button class="mh-tab' + (key === activeClient ? ' active' : '') + '" type="button" data-mh-act="tab" data-mh-val="' + esc(key) + '">' + esc(snippets[key].label) + '</button>';
  });
  left += '</div>';

  var guiList = d.guiClients || [];
  var selGui = guiList.filter(function(g){ return g.client === activeClient; })[0] || null;
  if(isOp && selGui){
    var cfgBadgeCls = selGui.configured ? 'ok' : 'warn';
    var cfgBadgeLbl = selGui.configured ? mhT('已写入官方配置', 'Configured') : mhT('未配置', 'Not Configured');
    left += '<div class="mh-between" style="margin:8px 0 10px;padding:8px 10px;border:1px solid var(--line,rgba(148,163,184,.2));border-radius:8px;gap:8px;flex-wrap:wrap">' +
      '<div style="min-width:0"><div class="mh-row" style="gap:6px;align-items:center">' +
      '<span class="mh-badge ' + cfgBadgeCls + '">' + esc(cfgBadgeLbl) + '</span>' +
      '<code class="mh-ellipsis" title="' + esc(selGui.path || '') + '">' + esc(selGui.path || '') + '</code></div>' +
      '<div class="mh-note" style="margin-top:3px">' + esc(selGui.complianceNote || '') + '</div></div>' +
      '<div class="mh-row" style="gap:6px">' +
      (selGui.writable
        ? ('<button class="btn sm primary" type="button" data-mh-act="install-client-mcp" data-mh-val="' + esc(selGui.client) + '">' + esc(selGui.configured ? mhT('更新官方 MCP 配置', 'Update Official MCP') : mhT('一键写入官方配置', 'One-Click Install MCP')) + '</button>' +
          (selGui.configured ? '<button class="btn sm" type="button" data-mh-act="remove-client-mcp" data-mh-val="' + esc(selGui.client) + '">' + esc(mhT('移除网关条目', 'Remove')) + '</button>' : ''))
        : '<span class="mh-pill">' + esc(mhT('只读合规 · 请复制上方片段', 'Read-only · Use snippet')) + '</span>') +
      '</div></div>';
  }

  snippets[activeClient].blocks.forEach(function(blk){
    left += mhCodeBlockHtml({ title: blk.title, code: blk.code, lang: blk.lang, defaultWrap: !!blk.defaultWrap });
  });
  if(snippets[activeClient].folds){
    snippets[activeClient].folds.forEach(function(fld){
      left += '<details class="mh-fold"><summary>' + esc(fld.title) + '</summary>' +
        mhCodeBlockHtml({ title: fld.title, code: fld.code, lang: fld.lang, nested: true, defaultWrap: !!fld.defaultWrap }) +
        '</details>';
    });
  }
  left += '</div></div>';

  function epRow(label,url,extra){
    return '<div class="mh-ep-row"><span class="mh-ep-lbl">' + esc(label) + '</span><span class="mh-ep-url" title="' + esc(url) + '">' + esc(url) + '</span><span class="mh-ep-actions">' + (extra || '') +
      '<button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(url) + '">' + esc(mhT('复制', 'Copy')) + '</button></span></div>';
  }

  var right = '<div class="mh-stack">';
  var fedOv = d.federation || {};
  if((fedOv.exposedServers || 0) > 0 || (fedOv.exposedAgents || 0) > 0){
    right += '<div class="card"><div class="card-head">' + mhCardTitle(mhT('网关聚合就绪状态', 'Gateway Federation Active'), fedOv.federatedToolsCount || 0) +
      '<span class="mh-badge ok">' + esc(mhT('统一端点直调', 'Unified Endpoint')) + '</span></div><div class="card-body">' +
      '<div class="mh-note">' + esc(mhT('当前网关已统一聚合 ' + (fedOv.exposedServers || 0) + ' 个本地 MCP + ' + (fedOv.exposedAgents || 0) + ' 个本机 Agent（共 ' + (fedOv.federatedToolsCount || 0) + ' 个聚合工具），外部 Agent 连接左侧任意端点即可统一调用。',
        'Gateway aggregates ' + (fedOv.exposedServers || 0) + ' local MCP(s) + ' + (fedOv.exposedAgents || 0) + ' local agent(s) (' + (fedOv.federatedToolsCount || 0) + ' tools).')) + '</div>' +
      '<div class="mh-card-foot"><span class="mh-pill">' + esc(mhT('健康 ' + (fedOv.healthyCount || 0) + ' · 自愈 ' + (fedOv.totalHeals || 0), 'Healthy ' + (fedOv.healthyCount || 0) + ' · Heals ' + (fedOv.totalHeals || 0))) + '</span>' +
      '<button class="btn sm primary" type="button" data-mh-act="open-add-external">' + esc(mhT('管理聚合开放 →', 'Manage Federation →')) + '</button></div></div></div>';
  }
  var epRows = epRow('Streamable HTTP', httpUrl) + epRow('Legacy SSE', sseUrl) + epRow('Manifest', manUrl);
  if(nonLoopback || s.publicBaseUrl){
    var localLoopPort = window.location.port || '8790';
    epRows += epRow(mhT('本机直连', 'Local Loopback'), 'http://127.0.0.1:' + localLoopPort + '/_board/mcp' + mhQuerySuffix());
  }
  right += '<div class="card"><div class="card-head">' + mhCardTitle(mhT('协议端点', 'Protocol Endpoints'), 3) + '</div><div class="card-body"><div class="mh-ep-list">' + epRows + '</div></div></div>';

  if(isOp && d.oauth && d.oauth.clientId){
    var secVal = d.oauth.clientSecret || '';
    var masked = secVal ? (secVal.slice(0, 8) + '••••••••••••') : '';
    var secretActions = '<button class="btn sm" type="button" data-mh-act="toggle-oauth-vis">' + esc(mhState.oauthVisible ? mhT('隐藏', 'Hide') : mhT('显示', 'Show')) + '</button>' +
      '<button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(secVal) + '">' + esc(mhT('复制', 'Copy')) + '</button>' +
      (mhState.confirmRotate
        ? '<button class="btn sm primary" type="button" data-mh-act="rotate-oauth-confirm">' + esc(mhT('确认重置', 'Confirm')) + '</button><button class="btn sm" type="button" data-mh-act="rotate-oauth-cancel">' + esc(mhT('取消', 'Cancel')) + '</button>'
        : '<button class="btn sm" type="button" data-mh-act="rotate-oauth-ask">' + esc(mhT('重置', 'Rotate')) + '</button>');
    right += '<div class="card"><div class="card-head"><div class="mh-card-title-group"><h3 class="card-title">OAuth 2.1</h3><span class="mh-count">RFC 9728</span></div><span class="mh-badge ok">PKCE S256</span></div><div class="card-body"><div class="mh-ep-list">' +
      epRow('Client ID', d.oauth.clientId) +
      '<div class="mh-ep-row"><span class="mh-ep-lbl">Client Secret</span><span class="mh-ep-url" title="' + esc(mhState.oauthVisible ? secVal : masked) + '">' + esc(mhState.oauthVisible ? secVal : masked) + '</span><span class="mh-ep-actions">' + secretActions + '</span></div>' +
      '</div></div></div>';
  }

  if(isOp){
    var projsAll = d.projects || [];
    var toksAll = d.tokens || [];
    var writableProjs = projsAll.filter(function(p){ return p.enabled && p.writable; }).length;
    var remoteOpToks = toksAll.filter(function(tk){ return tk.role === 'operator' && tk.allowRemote; }).length;
    var checks = [
      { label: mhT('MCP 总开关已开启', 'MCP master switch enabled'), ok: d.enabled !== false && s.enabled !== false },
      { label: mhT('允许远程访问 (frpc / VPS)', 'Remote access enabled'), ok: !!s.allowRemote },
      { label: mhT('允许远程写入文件', 'Remote write enabled'), ok: !!s.allowRemoteWrite },
      { label: mhT('至少 1 个项目允许写入', 'Writable project >= 1'), ok: writableProjs > 0 },
      { label: mhT('至少 1 个远程读写密钥', 'Remote operator token >= 1'), ok: remoteOpToks > 0 }
    ];
    var readyCount = checks.filter(function(c){ return c.ok; }).length;
    var readyPct = Math.round(readyCount * 100 / checks.length);
    var allReady = readyCount === checks.length;
    right += '<div class="card"><div class="card-head">' + mhCardTitle(mhT('远程配置就绪度', 'Remote Config Readiness'), readyCount + '/5') +
      '<span class="mh-badge ' + (allReady ? 'ok' : 'warn') + '">' + esc(allReady ? mhT('全部就绪', 'Ready') : mhT('待配置', 'Setup Needed')) + '</span></div><div class="card-body">' +
      '<div class="mh-ready-meter-row"><div class="mh-ready-meter"><i style="width:' + readyPct + '%"></i></div><span class="mh-kpi-sub">' + readyCount + '/5 · ' + readyPct + '%</span></div>' +
      '<div class="mh-ready-list">';
    checks.forEach(function(c){
      right += '<div class="mh-ready-item"><span class="mh-ready-lead"><span class="mh-ready-ico ' + (c.ok ? 'ok' : 'todo') + '">' + (c.ok ? mhIcon('check') : '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="9" cy="9" r="5"/></svg>') + '</span><span>' + esc(c.label) + '</span></span><span class="mh-badge ' + (c.ok ? 'ok' : 'warn') + '">' + (c.ok ? 'OK' : 'TODO') + '</span></div>';
    });
    right += '</div>' + (!allReady ? '<div class="mh-card-foot"><span class="mh-note">' + esc(mhT('补齐远程开发最小安全链路。', 'Complete the minimum secure remote-development chain.')) + '</span><button class="btn sm primary" type="button" data-mh-act="nav" data-mh-tab="security">' + esc(mhT('前往安全配置', 'Configure Security')) + '</button></div>' : '') +
      '</div></div>';
  }
  if(isOp && d.guiClients && d.guiClients.length){
    var onlineCnt = d.guiClients.filter(function(g){ return g.processRunning; }).length;
    right += '<div class="card"><div class="card-head">' + mhCardTitle(mhT('桌面端客户端联动状态', 'GUI Clients Live Bridge'), onlineCnt + '/' + d.guiClients.length) +
      '<span class="mh-badge ok">' + esc(mhT('官方通道 + 只读观测', 'Official + RO')) + '</span></div><div class="card-body"><div class="mh-ready-list">';
    d.guiClients.forEach(function(g){
      var stCls = (g.state === 'working' || g.state === 'active') ? 'ok' : (g.state === 'idle' ? 'warn' : '');
      var sessTitle = (g.activeSession && g.activeSession.title) ? g.activeSession.title : '';
      right += '<div class="mh-ready-item" style="gap:8px">' +
        '<div style="min-width:0;flex:1"><div class="mh-row" style="gap:6px;align-items:center">' +
        '<strong>' + esc(g.label || g.client) + '</strong>' +
        '<span class="mh-badge ' + stCls + '">' + esc(g.state || 'offline') + '</span>' +
        (g.configured ? '<span class="mh-badge ok">MCP</span>' : '') +
        (g.companionCli ? '<span class="mh-pill">CLI: ' + esc(g.companionCli) + '</span>' : '') +
        (g.pendingInbox ? '<span class="mh-badge warn">Inbox ' + esc(String(g.pendingInbox)) + '</span>' : '') +
        '</div>' +
        (sessTitle ? '<div class="mh-note mh-ellipsis" title="' + esc(sessTitle) + '">' + esc(sessTitle) + '</div>' : '') +
        '</div>' +
        '<button class="btn sm" type="button" data-mh-act="tab" data-mh-val="' + esc(g.client) + '">' + esc(mhT('接入', 'Setup')) + '</button>' +
        '</div>';
    });
    right += '</div></div></div>';
  }
  right += '</div>';
  return '<div class="mh-overview-grid">' + left + right + '</div>';
}

function mhRenderSecurity(d){
  var s = d.settings || {};
  var isOp = !!(d.isLocal && d.role === 'operator');
  if(!isOp){
    var sec = d.security || {};
    return '<div class="card"><div class="card-head">' + mhCardTitle(mhT('安全策略摘要（只读视图）', 'Security Posture (Read-Only)'), '') + '</div><div class="card-body">' +
      '<div class="mh-note">' + esc(mhT('修改安全开关、项目可写权限与访问密钥需要本机 operator 权限。', 'Modifying switches, project permissions, and tokens requires a local operator session.')) + '</div>' +
      '<div class="mh-row mh-security-summary">' +
      '<span class="mh-pill">' + esc(mhT('远程限流 RPM: ', 'Rate limit RPM: ')) + esc(String(sec.rateLimitRpm || 120)) + '</span>' +
      '<span class="mh-pill">' + esc(mhT('受保护目录: ', 'Protected: ')) + esc((sec.protectedPaths || []).join(', ')) + '</span>' +
      '</div></div></div>';
  }

  var swList = [
    { key: 'enabled', val: !!s.enabled, warn: false, title: mhT('MCP 服务总开关', 'MCP Master Switch'), desc: mhT('关闭后所有外部 MCP 请求返回 503', 'Disable all /_board/mcp calls immediately') },
    { key: 'allowRemote', val: !!s.allowRemote, warn: false, title: mhT('允许远程访问 (frpc / VPS)', 'Allow Remote Access'), desc: mhT('允许经反向代理的公网请求接入', 'Allow non-loopback requests with remote token') },
    { key: 'allowRemoteWrite', val: !!s.allowRemoteWrite, warn: true, title: mhT('允许远程修改本地文件', 'Allow Remote File Write'), desc: mhT('需配合远程 operator 密钥与项目可写开关', 'Requires remote operator token + writable project') },
    { key: 'allowHostControl', val: !!s.allowHostControl, warn: true, title: mhT('允许通用远程控机 (host_*)', 'Allow Full Host Control (host_*)'), desc: mhT('开放任意 Shell / 全盘读写 / 键鼠 / 进程 / 注册表控制（需 operator 密钥另行勾选全机控制）', 'Unrestricted shell, filesystem, GUI & system control; requires per-token allowHostControl') },
    { key: 'allowQueryToken', val: !!s.allowQueryToken, warn: true, title: mhT('允许 URL 参数传密钥 (?token=)', 'Allow Query Token (?token=)'), desc: mhT('仅用于不支持自定义 Header 的网页端', 'Fallback for web clients without header support') }
  ];
  var protectedTip = mhT('永久受保护路径：.keys、secrets.local.env、.git、dist、backups。这些路径即使开启远程写入也无法通过 MCP 修改。', 'Permanently protected paths: .keys, secrets.local.env, .git, dist, backups. They remain unavailable even when remote write is enabled.');

  var html = '<div class="mh-grid-2 mh-equal">';
  html += '<div class="card"><div class="card-head">' + mhCardTitle(mhT('安全开关与限流防爆破', 'Security & Rate Limits'), swList.length) +
    '<span class="mh-badge ' + (s.allowRemoteWrite ? 'warn' : 'ok') + '">' + esc(s.allowRemoteWrite ? mhT('远程可写 ON', 'Remote Write ON') : mhT('远程只读', 'Remote RO')) + '</span></div><div class="card-body"><div class="mh-sw-group">';
  swList.forEach(function(sw){
    html += '<div class="mh-sw-item"><div class="mh-sw-copy"><div class="mh-sw-title">' + esc(sw.title) + '</div><div class="mh-sw-desc">' + esc(sw.desc) + '</div></div>' +
      '<button type="button" class="mh-toggle' + (sw.warn ? ' warn' : '') + (sw.val ? ' on' : '') + '" aria-pressed="' + (sw.val ? 'true' : 'false') + '" aria-label="' + esc(sw.title) + '" title="' + esc(sw.title) + '" data-mh-act="toggle-setting" data-mh-key="' + esc(sw.key) + '" data-mh-next="' + (!sw.val ? '1' : '0') + '"></button></div>';
  });
  html += '</div><div class="mh-form-grid mh-rate-grid">' +
    '<div class="mh-field"><label for="mh-rate-rpm">' + esc(mhT('远程请求限流 (次/分, 0=不限)', 'Remote Rate Limit (RPM, 0=off)')) + '</label><input id="mh-rate-rpm" type="number" min="0" max="30000" value="' + esc(String(s.rateLimitRpm !== undefined ? s.rateLimitRpm : 1200)) + '"></div>' +
    '<div class="mh-field"><label for="mh-rate-fail">' + esc(mhT('远程鉴权失败限流 (次/分)', 'Auth Failure Limit (/min)')) + '</label><input id="mh-rate-fail" type="number" min="0" max="600" value="' + esc(String(s.authFailLimitPerMin !== undefined ? s.authFailLimitPerMin : 30)) + '"></div>' +
    '</div><div class="mh-card-foot"><span class="mh-note">' + esc(mhT('限流立即生效，0 表示关闭。', 'Limits apply immediately; 0 disables the limiter.')) + '</span><span class="mh-foot-actions">' + mhHelp(protectedTip) + '<button class="btn sm primary" type="button" data-mh-act="save-limits">' + esc(mhT('保存限流设置', 'Save Rate Limits')) + '</button></span></div></div></div>';

  html += '<div class="card"><div class="card-head">' + mhCardTitle(mhT('公网域名与 CORS 白名单', 'Tunnel Domain & CORS Policy'), '') + '</div><div class="card-body"><div class="mh-form-grid">' +
    '<div class="mh-field mh-span-all"><label for="mh-pub-url">' + esc(mhT('公网穿透域名（含 https://）', 'Public Tunnel URL')) + '</label><input id="mh-pub-url" type="url" value="' + esc(s.publicBaseUrl || '') + '" placeholder="https://mcp.yourdomain.com"></div>' +
    '<div class="mh-field mh-span-all"><label for="mh-origins">' + esc(mhT('允许的浏览器 Origin 白名单（逗号分隔，* 放行全部）', 'Allowed Browser Origins')) + '</label><input id="mh-origins" type="text" value="' + esc((s.allowedOrigins || []).join(', ')) + '" placeholder="https://gemini.google.com, https://aistudio.google.com"></div>' +
    '</div><div class="mh-row mh-origin-presets">' +
    '<span class="mh-note">' + esc(mhT('快捷添加:', 'Quick add:')) + '</span>' +
    '<button type="button" class="mh-chip" data-mh-act="add-origin" data-mh-val="https://gemini.google.com">+ gemini.google.com</button>' +
    '<button type="button" class="mh-chip" data-mh-act="add-origin" data-mh-val="https://aistudio.google.com">+ aistudio.google.com</button>' +
    '<button type="button" class="mh-chip" data-mh-act="add-origin" data-mh-val="https://claude.ai">+ claude.ai</button>' +
    '<button type="button" class="mh-chip" data-mh-act="add-origin" data-mh-val="https://chatgpt.com">+ chatgpt.com</button>' +
    '</div><div class="mh-card-foot"><span class="mh-note">' + esc(mhT('用于 frpc / VPS 反代与浏览器跨域接入。', 'Used by tunnel reverse proxies and browser cross-origin clients.')) + '</span><button class="btn sm primary" type="button" data-mh-act="save-network">' + esc(mhT('保存域名与 CORS 设置', 'Save Domain & CORS')) + '</button></div></div></div>';
  html += '</div>';

  var autoInstrOn = s.autoInstructions !== false;
  var instrPrev = d.instructionsPreview || {};
  var customInstrVal = s.customInstructions || '';
  html += '<div class="card mh-section-card"><div class="card-head">' + mhCardTitle(mhT('自动接入说明与微调', 'Auto Instructions & Playbook'), autoInstrOn ? 'ON' : 'MIN') +
    '<span class="mh-badge ' + (autoInstrOn ? 'ok' : '') + '">' + esc(autoInstrOn ? mhT('角色自适应已启用', 'Role-Adaptive ON') : mhT('精简模式', 'Minimal Mode')) + '</span></div><div class="card-body">' +
    '<div class="mh-sw-group"><div class="mh-sw-item"><div class="mh-sw-copy"><div class="mh-sw-title">' + esc(mhT('自动下发规范与开发指南', 'Auto-Deliver Role-Aware Instructions')) + '</div>' +
    '<div class="mh-sw-desc">' + esc(mhT('连接 initialize、gateway_overview、gateway_guide 与 allharness://guide/playbook 时，自动告知当前权限、项目清单、CAS 编辑与发布规范', 'Automatically inject role, authorized projects, CAS edit & deploy workflow on initialize, gateway_overview, gateway_guide, and allharness://guide/playbook')) + '</div></div>' +
    '<button type="button" class="mh-toggle' + (autoInstrOn ? ' on' : '') + '" aria-pressed="' + (autoInstrOn ? 'true' : 'false') + '" aria-label="' + esc(mhT('自动下发规范与开发指南', 'Toggle auto instructions')) + '" data-mh-act="toggle-setting" data-mh-key="autoInstructions" data-mh-next="' + (!autoInstrOn ? '1' : '0') + '"></button></div></div>' +
    '<div class="mh-field" style="margin-top:10px"><label for="mh-custom-instructions">' + esc(mhT('自定义补充说明（微调约束，最多 4000 字符）', 'Custom Instructions Overlay (max 4000 chars)')) + '</label>' +
    '<textarea id="mh-custom-instructions" rows="4" maxlength="4000" style="width:100%;font-family:var(--mono,monospace);font-size:12px" placeholder="' + esc(mhT('例如：优先跑 pytest；修改前端后必须用 page_observe 验收；禁止改动某某目录…', 'e.g. Prefer pytest; verify UI with page_observe; do not touch legacy module X...')) + '">' + esc(customInstrVal) + '</textarea></div>' +
    '<div class="mh-card-foot"><span class="mh-note">' + esc(mhT('保存后对所有新连接及 gateway_overview / gateway_guide 实时生效。', 'Takes effect immediately for new sessions and gateway_overview / gateway_guide.')) + '</span>' +
    '<span class="mh-foot-actions"><button class="btn sm" type="button" data-mh-act="clear-instructions">' + esc(mhT('清空', 'Clear')) + '</button><button class="btn sm primary" type="button" data-mh-act="save-instructions">' + esc(mhT('保存微调说明', 'Save Instructions')) + '</button></span></div>';
  if(instrPrev.operator || instrPrev.viewer){
    html += '<div class="mh-grid-2" style="margin-top:10px">' +
      '<details class="mh-fold"><summary>' + esc(mhT('预览：读写开发模式 (operator) 接入说明', 'Preview: Operator (Read-Write) Instructions')) + '</summary>' +
      mhCodeBlockHtml({ title: 'operator', code: instrPrev.operator || '', lang: 'text', nested: true, defaultWrap: true }) + '</details>' +
      '<details class="mh-fold"><summary>' + esc(mhT('预览：只读审计模式 (viewer) 接入说明', 'Preview: Viewer (Read-Only) Instructions')) + '</summary>' +
      mhCodeBlockHtml({ title: 'viewer', code: instrPrev.viewer || '', lang: 'text', nested: true, defaultWrap: true }) + '</details>' +
      '</div>';
  }
  html += '</div></div>';

  var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
  var projs = (d.projects || []).filter(function(p){
    if(gp && p.key !== gp) return false;
    var pq = mhState.projQ.trim().toLowerCase();
    if(!pq) return true;
    return (p.key || '').toLowerCase().indexOf(pq) >= 0 || (p.name || '').toLowerCase().indexOf(pq) >= 0 || (p.root || '').toLowerCase().indexOf(pq) >= 0;
  });
  html += '<div class="card mh-section-card"><div class="card-head">' + mhCardTitle(mhT('项目权限矩阵', 'Project Permissions Matrix'), projs.length) +
    '<input id="mh-proj-q" type="search" value="' + esc(mhState.projQ) + '" placeholder="' + esc(mhT('筛选项目名或路径…', 'Filter projects…')) + '"></div><div class="card-body">';
  if(projs.length){
    html += '<div class="mh-table-wrap"><table><thead><tr><th>' + esc(mhT('项目', 'Project')) + '</th><th>' + esc(mhT('本地路径', 'Root Path')) + '</th><th class="mh-act">' + esc(mhT('允许 MCP 访问', 'MCP Enabled')) + '</th><th class="mh-act">' + esc(mhT('允许编辑写入', 'Writable')) + '</th></tr></thead><tbody>';
    projs.forEach(function(p){
      var pLabel = p.name || p.key;
      var accessLabel = mhT('切换 ' + pLabel + ' MCP 访问', 'Toggle MCP access for ' + pLabel);
      var writeLabel = mhT('切换 ' + pLabel + ' 编辑写入', 'Toggle write access for ' + pLabel);
      html += '<tr><td><div class="mh-primary-cell"><strong>' + esc(pLabel) + '</strong><code>' + esc(p.key) + '</code></div></td><td><code class="mh-ellipsis" title="' + esc(p.root) + '">' + esc(p.root) + '</code></td>' +
        '<td class="mh-act"><button type="button" class="mh-toggle' + (p.enabled ? ' on' : '') + '" aria-pressed="' + (p.enabled ? 'true' : 'false') + '" aria-label="' + esc(accessLabel) + '" title="' + esc(accessLabel) + '" data-mh-act="toggle-project" data-mh-proj="' + esc(p.key) + '" data-mh-field="enabled" data-mh-next="' + (!p.enabled ? '1' : '0') + '"></button></td>' +
        '<td class="mh-act"><button type="button" class="mh-toggle warn' + (p.writable ? ' on' : '') + '"' + (!p.enabled ? ' disabled' : '') + ' aria-pressed="' + (p.writable ? 'true' : 'false') + '" aria-label="' + esc(writeLabel) + '" title="' + esc(writeLabel) + '" data-mh-act="toggle-project" data-mh-proj="' + esc(p.key) + '" data-mh-field="writable" data-mh-next="' + (!p.writable ? '1' : '0') + '"></button></td></tr>';
    });
    html += '</tbody></table></div>';
  }else{
    html += '<div class="mh-empty">' + esc(mhT('暂无匹配项目。', 'No matching projects.')) + '</div>';
  }
  html += '</div></div>';

  var toks = (d.tokens || []).filter(function(tk){
    if(!gp) return true;
    var tp = tk.projects || [];
    return !tp.length || tp.indexOf(gp) >= 0;
  });
  var projsForSel = d.projects || [];
  var tokProjLockAttr = gp ? (' disabled data-global-locked="1" title="' + esc(gpLockTitle(gp)) + '"') : '';
  html += '<div class="card mh-section-card"><div class="card-head">' + mhCardTitle(mhT('MCP 访问密钥 (ahmcp_*)', 'MCP Access Tokens (ahmcp_*)'), toks.length) +
    '<span class="mh-badge">' + esc(mhT('项目隔离 · 远程授权 · 自动清理会话', 'Scoped · Remote-aware · Auto-evicts sessions')) + '</span></div><div class="card-body">';
  html += '<div class="mh-tok-bar">' +
    '<input id="mh-tok-label" type="text" placeholder="' + esc(mhT('密钥备注（如 gemini-web）', 'Token label (e.g. gemini-web)')) + '">' +
    '<select id="mh-tok-role"><option value="viewer">' + esc(mhT('只读 (viewer)', 'Read-only (viewer)')) + '</option><option value="operator">' + esc(mhT('读写 (operator)', 'Read-write (operator)')) + '</option></select>' +
    '<select id="mh-tok-proj"' + tokProjLockAttr + '>' + (gp ? ('<option value="' + esc(gp) + '" selected>' + esc(gp) + '</option>') : ('<option value="">' + esc(mhT('全部已授权项目', 'All projects')) + '</option>'));
  if(!gp) projsForSel.forEach(function(p){ html += '<option value="' + esc(p.key) + '">' + esc(p.key) + '</option>'; });
  html += '</select><select id="mh-tok-exp"><option value="0">' + esc(mhT('永不过期', 'Never expires')) + '</option><option value="7">7d</option><option value="30">30d</option><option value="90">90d</option></select>' +
    '<label class="mh-chk"><input id="mh-tok-remote" type="checkbox" checked> ' + esc(mhT('允许远程', 'Remote')) + '</label>' +
    '<label class="mh-chk" style="color:#f59e0b;font-weight:600" title="' + esc(mhT('高危权限：开启后该密钥可执行任意 Shell、读写全盘、控制键鼠与开关机', 'High-risk: grants full host shell, filesystem, GUI & power control')) + '"><input id="mh-tok-host" type="checkbox"> ' + esc(mhT('全机控制', 'Host Ctrl')) + '</label>' +
    '<button class="btn sm primary" type="button" data-mh-act="create-token">' + esc(mhT('生成密钥', 'Generate Token')) + '</button></div>';

  if(mhState.newToken){
    html += '<div class="mh-secret-box"><div class="mh-between"><span class="mh-kpi-lbl">' + esc(mhT('新密钥明文（仅展示这一次，请立即复制保存）：', 'New token plaintext (shown once, copy now):')) + '</span>' +
      '<button class="btn sm" type="button" data-mh-act="dismiss-token">' + esc(mhT('关闭提示', 'Dismiss')) + '</button></div>' +
      '<div class="mh-secret-val">' + esc(mhState.newToken) + '</div><div class="mh-row">' +
      '<button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(mhState.newToken) + '">' + esc(mhT('复制密钥', 'Copy Token')) + '</button>' +
      '<button class="btn sm primary" type="button" data-mh-act="use-token-connect">' + esc(mhT('填入接入配置 →', 'Use in Connect Studio →')) + '</button>' +
      '</div></div>';
  }

  if(toks.length){
    html += '<div class="mh-table-wrap mh-token-table"><table><thead><tr><th>' + esc(mhT('前缀', 'Prefix')) + '</th><th>' + esc(mhT('备注', 'Label')) + '</th><th>' + esc(mhT('角色', 'Role')) + '</th><th>' + esc(mhT('绑定项目', 'Projects')) + '</th><th>' + esc(mhT('远程', 'Remote')) + '</th><th>' + esc(mhT('过期', 'Expires')) + '</th><th class="mh-num">' + esc(mhT('次数', 'Uses')) + '</th><th class="mh-act"></th></tr></thead><tbody>';
    toks.forEach(function(tk){
      var curProj = (tk.projects && tk.projects.length) ? tk.projects[0] : '';
      var isEditing = mhState.editingTokenId === tk.id;
      var isRevoking = mhState.confirmRevokeId === tk.id;
      html += '<tr><td><code>' + esc(tk.prefix) + '…</code></td><td><strong>' + esc(tk.label) + '</strong></td>' +
        '<td><span class="mh-badge ' + (tk.role === 'operator' ? 'warn' : 'ok') + '">' + esc(tk.role) + '</span></td>' +
        '<td><code>' + esc(curProj || mhT('全部', 'All')) + '</code></td>' +
        '<td><span class="mh-badge ' + (tk.allowRemote ? 'ok' : '') + '">' + (tk.allowRemote ? 'YES' : 'LOCAL') + '</span>' + (tk.allowHostControl ? ' <span class="mh-badge warn">HOST</span>' : '') + '</td>' +
        '<td>' + esc(tk.expiresAt || mhT('永久', 'Never')) + '</td><td class="mh-num">' + (tk.uses || 0) + '</td>' +
        '<td class="mh-act"><span class="mh-row-actions">' +
        '<button class="btn sm" type="button" data-mh-act="' + (isEditing ? 'edit-token-cancel' : 'edit-token') + '" data-mh-id="' + esc(tk.id) + '">' + esc(isEditing ? mhT('收起', 'Close') : mhT('编辑', 'Edit')) + '</button>' +
        (isRevoking
          ? '<button class="btn sm primary" type="button" data-mh-act="revoke-token-confirm" data-mh-id="' + esc(tk.id) + '">' + esc(mhT('确认吊销', 'Confirm')) + '</button><button class="btn sm" type="button" data-mh-act="revoke-token-cancel">' + esc(mhT('取消', 'Cancel')) + '</button>'
          : '<button class="btn sm" type="button" data-mh-act="revoke-token-ask" data-mh-id="' + esc(tk.id) + '">' + esc(mhT('吊销', 'Revoke')) + '</button>') +
        '</span></td></tr>';
      if(isEditing){
        var projOpts = '<option value="">' + esc(mhT('全部', 'All')) + '</option>';
        projsForSel.forEach(function(p){ projOpts += '<option value="' + esc(p.key) + '"' + (curProj === p.key ? ' selected' : '') + '>' + esc(p.key) + '</option>'; });
        html += '<tr class="mh-edit-row"><td colspan="8"><div class="mh-edit-bar">' +
          '<input id="mh-tk-lbl-' + esc(tk.id) + '" type="text" value="' + esc(tk.label) + '">' +
          '<select id="mh-tk-role-' + esc(tk.id) + '"><option value="viewer"' + (tk.role === 'viewer' ? ' selected' : '') + '>viewer</option><option value="operator"' + (tk.role === 'operator' ? ' selected' : '') + '>operator</option></select>' +
          '<select id="mh-tk-proj-' + esc(tk.id) + '"' + tokProjLockAttr + '>' + (gp ? ('<option value="' + esc(gp) + '" selected>' + esc(gp) + '</option>') : projOpts) + '</select>' +
          '<label class="mh-chk"><input id="mh-tk-rem-' + esc(tk.id) + '" type="checkbox"' + (tk.allowRemote ? ' checked' : '') + '> ' + esc(mhT('允许远程', 'Allow Remote')) + '</label>' +
          '<label class="mh-chk" style="color:#f59e0b;font-weight:600" title="' + esc(mhT('高危权限：开启后可执行任意 Shell、读写全盘、控制键鼠与开关机', 'High-risk: full host control')) + '"><input id="mh-tk-host-' + esc(tk.id) + '" type="checkbox"' + (tk.allowHostControl ? ' checked' : '') + '> ' + esc(mhT('全机控制', 'Host Ctrl')) + '</label>' +
          '<button class="btn sm primary" type="button" data-mh-act="save-token" data-mh-id="' + esc(tk.id) + '">' + esc(mhT('保存更改', 'Save')) + '</button>' +
          '</div></td></tr>';
      }
    });
    html += '</tbody></table></div>';
  }else{
    html += '<div class="mh-empty">' + esc(mhT('尚未创建访问密钥。', 'No access tokens yet.')) + '</div>';
  }
  html += '</div></div>';
  return html;
}

function mhRenderInspector(d){
  var tools = d.tools || [];
  var resources = (d.resources || []).concat(d.resourceTemplates || []);
  var prompts = d.prompts || [];
  var mode = mhState.inspMode;
  var q = mhState.inspQ.trim().toLowerCase();

  var listHtml = '';
  var detailHtml = '';

  if(mode === 'tools'){
    var filtered = tools.filter(function(tl){
      if(mhState.inspToolset !== 'all' && tl.toolset !== mhState.inspToolset) return false;
      if(mhState.inspAccess === 'read' && !tl.readOnly) return false;
      if(mhState.inspAccess === 'write' && (tl.readOnly || tl.destructive)) return false;
      if(mhState.inspAccess === 'destructive' && !tl.destructive) return false;
      if(!q) return true;
      return tl.name.toLowerCase().indexOf(q) >= 0 || tl.description.toLowerCase().indexOf(q) >= 0;
    });
    var selTool = filtered.filter(function(tl){ return tl.name === mhState.inspSelected; })[0] || filtered[0] || null;
    if(selTool && selTool.name !== mhState.inspSelected){
      mhState.inspSelected = selTool.name;
      mhState.inspArgsText = mhTemplateFromSchema(selTool.inputSchema);
      mhState.inspResp = null;
    }

    var toolsets = d.toolsets || ['core','board','workflow','runs','chat','context','worktrees','deploy','fs'];
    listHtml += '<div class="mh-insp-rail-head"><div class="mh-insp-filters"><select id="mh-insp-ts"><option value="all">' + esc(mhT('全部工具集', 'All toolsets')) + '</option>';
    toolsets.forEach(function(ts){ listHtml += '<option value="' + esc(ts) + '"' + (mhState.inspToolset === ts ? ' selected' : '') + '>' + esc(ts) + '</option>'; });
    listHtml += '</select><select id="mh-insp-acc"><option value="all">' + esc(mhT('全部', 'All')) + '</option><option value="read"' + (mhState.inspAccess === 'read' ? ' selected' : '') + '>read</option><option value="write"' + (mhState.inspAccess === 'write' ? ' selected' : '') + '>write</option><option value="destructive"' + (mhState.inspAccess === 'destructive' ? ' selected' : '') + '>destructive</option></select></div></div>';
    listHtml += '<div class="mh-insp-list">';
    filtered.forEach(function(tl){
      var cls = tl.readOnly ? 'ok' : (tl.destructive ? 'err' : 'warn');
      var lbl = tl.readOnly ? 'read' : (tl.destructive ? 'destr' : 'write');
      listHtml += '<button type="button" class="mh-insp-item' + (selTool && selTool.name === tl.name ? ' active' : '') + '" data-mh-act="insp-sel" data-mh-mode="tools" data-mh-id="' + esc(tl.name) + '">' +
        '<div class="mh-between"><span class="mh-insp-name">' + esc(tl.name) + '</span><span style="display:inline-flex;gap:4px">' + (tl.federated ? '<span class="mh-pill">FED</span>' : '') + '<span class="mh-badge ' + cls + '">' + lbl + '</span></span></div>' +
        '<div class="mh-insp-sub">' + esc(tl.description) + '</div></button>';
    });
    if(!filtered.length) listHtml += '<div class="mh-note">' + esc(mhT('无匹配工具', 'No matching tools')) + '</div>';
    listHtml += '</div>';

    if(selTool){
      var props = (selTool.inputSchema && selTool.inputSchema.properties) || {};
      var reqs = (selTool.inputSchema && selTool.inputSchema.required) || [];
      detailHtml += '<div class="mh-between"><div><h3 class="card-title" style="font-family:var(--mono)">' + esc(selTool.name) + '</h3>' +
        '<div class="mh-note">' + esc(selTool.title || '') + ' · toolset: <code>' + esc(selTool.toolset) + '</code></div></div>' +
        '<div class="mh-row">' +
        '<span class="mh-badge ' + (selTool.readOnly ? 'ok' : (selTool.destructive ? 'err' : 'warn')) + '">' + (selTool.readOnly ? 'readOnly' : (selTool.destructive ? 'destructive' : 'write')) + '</span>' +
        (selTool.idempotent ? '<span class="mh-badge ok">idempotent</span>' : '') +
        (selTool.openWorld ? '<span class="mh-badge warn">openWorld</span>' : '') +
        '<span class="mh-badge">' + esc((selTool.roles || []).join('/')) + '</span>' +
        '</div></div><div class="mh-note">' + esc(selTool.description) + '</div>';

      var propKeys = Object.keys(props);
      if(propKeys.length){
        detailHtml += '<div class="mh-table-wrap"><table><thead><tr><th>' + esc(mhT('参数', 'Param')) + '</th><th>' + esc(mhT('类型', 'Type')) + '</th><th>' + esc(mhT('必填', 'Req')) + '</th><th>' + esc(mhT('说明', 'Description')) + '</th></tr></thead><tbody>';
        propKeys.forEach(function(pk){
          var pv = props[pk] || {};
          var isReq = reqs.indexOf(pk) >= 0;
          var extra = pv.enum ? (' [' + pv.enum.join('|') + ']') : '';
          detailHtml += '<tr><td><code>' + esc(pk) + '</code></td><td><code>' + esc(pv.type || 'any') + '</code></td><td>' + (isReq ? '<span class="mh-badge warn">req</span>' : '-') + '</td><td style="white-space:normal">' + esc((pv.description || '') + extra) + '</td></tr>';
        });
        detailHtml += '</tbody></table></div>';
      }
      detailHtml += '<details class="mh-fold"><summary>Raw JSON Schema</summary>' +
        mhCodeBlockHtml({ title: 'inputSchema.json', code: JSON.stringify(selTool.inputSchema || {}, null, 2), lang: 'json', nested: true }) + '</details>';
      detailHtml += '<div class="mh-between"><span class="mh-kpi-lbl">' + esc(mhT('实时参数 (JSON)', 'Live Arguments (JSON)')) + '</span><div class="mh-row">' +
        '<button class="btn sm" type="button" data-mh-act="insp-tmpl">' + esc(mhT('重置模板', 'Template')) + '</button>' +
        '<button class="btn sm primary" type="button" data-mh-act="insp-run"' + (mhState.inspRunning ? ' disabled' : '') + '>' + esc(mhState.inspRunning ? mhT('执行中…', 'Running…') : mhT('▶ 执行 tools/call', '▶ Execute tools/call')) + '</button>' +
        '</div></div><textarea id="mh-insp-json" class="mh-json-ed" spellcheck="false">' + esc(mhState.inspArgsText) + '</textarea>';
    }
  }else if(mode === 'resources'){
    var rFiltered = resources.filter(function(r){
      var key = r.uri || r.uriTemplate || '';
      return !q || key.toLowerCase().indexOf(q) >= 0 || (r.name || '').toLowerCase().indexOf(q) >= 0;
    });
    var selRes = rFiltered.filter(function(r){ return (r.uri || r.uriTemplate) === mhState.inspSelected; })[0] || rFiltered[0] || null;
    if(selRes) mhState.inspSelected = selRes.uri || selRes.uriTemplate;
    listHtml += '<div class="mh-insp-list">';
    rFiltered.forEach(function(r){
      var key = r.uri || r.uriTemplate;
      listHtml += '<button type="button" class="mh-insp-item' + (selRes && (selRes.uri || selRes.uriTemplate) === key ? ' active' : '') + '" data-mh-act="insp-sel" data-mh-mode="resources" data-mh-id="' + esc(key) + '">' +
        '<div class="mh-between"><span class="mh-insp-name">' + esc(r.name || key) + '</span><span class="mh-badge">' + (r.uriTemplate ? 'template' : 'static') + '</span></div>' +
        '<div class="mh-insp-sub"><code>' + esc(key) + '</code></div></button>';
    });
    listHtml += '</div>';
    if(selRes){
      var rKey = selRes.uri || selRes.uriTemplate;
      detailHtml += '<div class="mh-between"><div><h3 class="card-title">' + esc(selRes.name) + '</h3><div class="mh-note"><code>' + esc(rKey) + '</code> · ' + esc(selRes.mimeType || '') + '</div></div>' +
        '<button class="btn sm primary" type="button" data-mh-act="insp-run"' + (mhState.inspRunning ? ' disabled' : '') + '>' + esc(mhState.inspRunning ? mhT('读取中…', 'Reading…') : mhT('▶ 读取 resources/read', '▶ Read Resource')) + '</button></div>' +
        '<div class="mh-note">' + esc(selRes.description || '') + '</div>';
      var vars = [];
      rKey.replace(/\{([^}]+)\}/g, function(_, vn){ vars.push(vn); });
      if(vars.length){
        detailHtml += '<div class="mh-form-grid">';
        vars.forEach(function(vn){
          detailHtml += '<div class="mh-field"><label>' + esc(vn) + '</label><input id="mh-res-var-' + esc(vn) + '" type="text" value="' + esc(mhState.inspResVars[vn] || '') + '" placeholder="' + esc(vn) + '"></div>';
        });
        detailHtml += '</div>';
      }
    }
  }else if(mode === 'prompts'){
    var pFiltered = prompts.filter(function(p){
      return !q || (p.name || '').toLowerCase().indexOf(q) >= 0 || (p.description || '').toLowerCase().indexOf(q) >= 0;
    });
    var selPrm = pFiltered.filter(function(p){ return p.name === mhState.inspSelected; })[0] || pFiltered[0] || null;
    if(selPrm) mhState.inspSelected = selPrm.name;
    listHtml += '<div class="mh-insp-list">';
    pFiltered.forEach(function(p){
      listHtml += '<button type="button" class="mh-insp-item' + (selPrm && selPrm.name === p.name ? ' active' : '') + '" data-mh-act="insp-sel" data-mh-mode="prompts" data-mh-id="' + esc(p.name) + '">' +
        '<div class="mh-between"><span class="mh-insp-name">' + esc(p.name) + '</span><span class="mh-badge">' + (p.arguments || []).length + ' args</span></div>' +
        '<div class="mh-insp-sub">' + esc(p.description || '') + '</div></button>';
    });
    listHtml += '</div>';
    if(selPrm){
      detailHtml += '<div class="mh-between"><div><h3 class="card-title" style="font-family:var(--mono)">' + esc(selPrm.name) + '</h3></div>' +
        '<button class="btn sm primary" type="button" data-mh-act="insp-run"' + (mhState.inspRunning ? ' disabled' : '') + '>' + esc(mhState.inspRunning ? mhT('渲染中…', 'Rendering…') : mhT('▶ 获取 prompts/get', '▶ Get Prompt')) + '</button></div>' +
        '<div class="mh-note">' + esc(selPrm.description || '') + '</div>';
      if((selPrm.arguments || []).length){
        detailHtml += '<div class="mh-form-grid">';
        selPrm.arguments.forEach(function(a){
          detailHtml += '<div class="mh-field"><label>' + esc(a.name) + (a.required ? ' *' : '') + '</label><input id="mh-prm-arg-' + esc(a.name) + '" type="text" value="' + esc(mhState.inspPromptArgs[a.name] || '') + '" placeholder="' + esc(a.description || '') + '"></div>';
        });
        detailHtml += '</div>';
      }
    }
  }

  if(mhState.inspResp){
    var ir = mhState.inspResp;
    var dispObj = mhState.inspShowRaw ? { request: ir.req, response: ir.raw } : ((ir.raw && ir.raw.result) || ir.raw || { error: ir.error });
    var dispStr = JSON.stringify(dispObj, null, 2);
    var respBadges = '<span class="mh-badge ' + (ir.ok ? 'ok' : 'err') + '">' + (ir.ok ? 'OK' : 'ERROR') + '</span>' +
      '<span class="mh-badge">HTTP ' + ir.status + '</span><span class="mh-badge">' + ir.ms + 'ms</span>';
    var respRawBtn = '<button class="mh-code-btn" type="button" data-mh-act="insp-raw">' + esc(mhState.inspShowRaw ? mhT('查看结果', 'Result View') : mhT('原始 JSON-RPC', 'Raw JSON-RPC')) + '</button>';
    detailHtml += mhCodeBlockHtml({ title: mhState.inspShowRaw ? 'jsonrpc-raw.json' : 'response.json', code: dispStr, lang: 'json', badgesHtml: respBadges, extraActsHtml: respRawBtn });
  }

  return '<div class="card mh-inspector-card"><div class="card-head"><div class="mh-tabs mh-seg mh-insp-modes">' +
    '<button class="mh-tab' + (mode === 'tools' ? ' active' : '') + '" type="button" data-mh-act="insp-mode" data-mh-val="tools">Tools <span class="mh-count">' + tools.length + '</span></button>' +
    '<button class="mh-tab' + (mode === 'resources' ? ' active' : '') + '" type="button" data-mh-act="insp-mode" data-mh-val="resources">Resources <span class="mh-count">' + resources.length + '</span></button>' +
    '<button class="mh-tab' + (mode === 'prompts' ? ' active' : '') + '" type="button" data-mh-act="insp-mode" data-mh-val="prompts">Prompts <span class="mh-count">' + prompts.length + '</span></button>' +
    '</div><input id="mh-insp-q" type="search" value="' + esc(mhState.inspQ) + '" placeholder="' + esc(mhT('搜索能力…', 'Search catalog…')) + '"></div>' +
    '<div class="card-body"><div class="mh-insp-shell"><div class="mh-insp-rail">' + listHtml + '</div><div class="mh-insp-pane">' + (detailHtml || '<div class="mh-empty mh-insp-empty">' + esc(mhT('选择左侧能力开始调试。', 'Select an item on the left to inspect.')) + '</div>') + '</div></div></div></div>';
}

function mhRenderMonitor(d){
  var isOp = !!(d.isLocal && d.role === 'operator');
  var sessions = d.sessions || [];
  var html = '<div class="mh-stack">';

  html += '<div class="card"><div class="card-head">' + mhCardTitle(mhT('活跃会话管理', 'Active Sessions'), sessions.length);
  if(isOp){
    html += '<div class="mh-row mh-card-actions">' +
      '<button class="btn sm" type="button" data-mh-act="broadcast-tools">' + esc(mhT('广播 tools/list_changed', 'Notify list_changed')) + '</button>' +
      (sessions.length
        ? (mhState.confirmKillAll
            ? '<button class="btn sm primary" type="button" data-mh-act="kill-all-confirm">' + esc(mhT('确认断开全部', 'Confirm Disconnect All')) + '</button><button class="btn sm" type="button" data-mh-act="kill-all-cancel">' + esc(mhT('取消', 'Cancel')) + '</button>'
            : '<button class="btn sm" type="button" data-mh-act="kill-all-ask">' + esc(mhT('断开全部会话', 'Disconnect All')) + '</button>')
        : '') + '</div>';
  }
  html += '</div><div class="card-body mh-table-wrap">';
  if(sessions.length){
    html += '<table><thead><tr><th>ID</th><th>' + esc(mhT('客户端', 'Client')) + '</th><th>' + esc(mhT('协议', 'Proto')) + '</th><th>' + esc(mhT('角色', 'Role')) + '</th><th>Toolsets</th><th class="mh-num">Sub</th><th class="mh-num">' + esc(mhT('调用', 'Calls')) + '</th><th class="mh-num">' + esc(mhT('最近活跃', 'Last Seen')) + '</th>' + (isOp ? '<th class="mh-act"></th>' : '') + '</tr></thead><tbody>';
    sessions.forEach(function(ss){
      var tsText = (ss.toolsets && ss.toolsets.length) ? (ss.toolsets.length >= 9 ? 'all' : ss.toolsets.join(',')) : 'all';
      html += '<tr><td><code>' + esc(ss.id) + '</code></td><td><span class="mh-client-cell"><strong>' + esc(ss.client || '-') + '</strong>' + (ss.clientVersion ? '<span class="mh-client-ver">' + esc(ss.clientVersion) + '</span>' : '') + '</span></td>' +
        '<td><span class="mh-badge">' + esc(ss.version) + '</span></td>' +
        '<td><span class="mh-badge ' + (ss.role === 'operator' ? 'warn' : 'ok') + '">' + esc(ss.role) + (ss.readonly ? ':ro' : '') + '</span></td>' +
        '<td><code class="mh-ellipsis" title="' + esc(tsText) + '">' + esc(tsText) + '</code></td><td class="mh-num">' + (ss.subscriptions || 0) + '</td><td class="mh-num">' + ss.calls + '</td><td class="mh-num mh-muted">' + esc(ss.lastSeen || '') + '</td>' +
        (isOp ? '<td class="mh-act"><button class="btn sm" type="button" data-mh-act="kill-sess" data-mh-id="' + esc(ss.fullId || ss.id) + '">' + esc(mhT('断开', 'Kill')) + '</button></td>' : '') + '</tr>';
    });
    html += '</tbody></table>';
  }else{
    html += '<div class="mh-empty">' + esc(mhT('当前无活跃 MCP 会话。', 'No active MCP sessions.')) + '</div>';
  }
  html += '</div></div>';

  var recentAll = (d.recent || []).filter(function(r){
    if(mhState.monCallFilter === 'ok' && !r.ok) return false;
    if(mhState.monCallFilter === 'err' && r.ok) return false;
    var cq = mhState.monCallQ.trim().toLowerCase();
    return !cq || (r.tool || '').toLowerCase().indexOf(cq) >= 0 || (r.client || '').toLowerCase().indexOf(cq) >= 0;
  });
  var rSize = mhState.recentPageSize || 10;
  var rPages = Math.max(1, Math.ceil(recentAll.length / rSize));
  if(mhState.recentPage > rPages) mhState.recentPage = rPages;
  var rStart = (mhState.recentPage - 1) * rSize;
  var recent = recentAll.slice(rStart, rStart + rSize);
  var byTool = (d.metrics && d.metrics.byTool) || {};
  var toolRows = Object.keys(byTool).map(function(k){ return { name: k, calls: byTool[k].calls, errors: byTool[k].errors, avgMs: byTool[k].avgMs, p95Ms: byTool[k].p95Ms || 0, maxMs: byTool[k].maxMs }; })
    .sort(function(a, b){ return b.calls - a.calls; }).slice(0, 20);
  var maxLatency = toolRows.reduce(function(mx, r){ return Math.max(mx, r.maxMs || 1); }, 1);

  html += '<div class="mh-grid-2 mh-equal">';
  html += '<div class="card mh-flex-card"><div class="card-head">' + mhCardTitle(mhT('最近调用', 'Recent Calls'), recentAll.length) + '<div class="mh-toolbar">' +
    '<input id="mh-call-q" type="search" class="mh-q-input" value="' + esc(mhState.monCallQ) + '" placeholder="' + esc(mhT('过滤工具…', 'Filter…')) + '">' +
    '<select id="mh-call-flt"><option value="all">All</option><option value="ok"' + (mhState.monCallFilter === 'ok' ? ' selected' : '') + '>OK</option><option value="err"' + (mhState.monCallFilter === 'err' ? ' selected' : '') + '>ERR</option></select>' +
    (isOp ? '<button class="btn sm" type="button" data-mh-act="reset-metrics">' + esc(mhT('重置', 'Reset')) + '</button>' : '') +
    '</div></div><div class="card-body mh-table-wrap">';
  if(recent.length){
    html += '<table><thead><tr><th>' + esc(mhT('时间', 'Time')) + '</th><th>' + esc(mhT('工具', 'Tool')) + '</th><th>' + esc(mhT('客户端', 'Client')) + '</th><th class="mh-num">ms</th><th class="mh-act">' + esc(mhT('结果', 'Result')) + '</th></tr></thead><tbody>';
    recent.forEach(function(r){
      html += '<tr><td class="mh-muted mono">' + esc(r.ts) + '</td><td><code>' + esc(r.tool) + '</code></td><td>' + esc(r.client) + '</td><td class="mh-num">' + r.ms + '</td><td class="mh-act"><span class="mh-badge ' + (r.ok ? 'ok' : 'err') + '">' + (r.ok ? 'OK' : 'ERR') + '</span></td></tr>';
    });
    html += '</tbody></table>';
  }else{
    html += '<div class="mh-empty">' + esc(mhT('暂无调用记录。', 'No calls recorded.')) + '</div>';
  }
  html += '</div>';
  if(recentAll.length){
    html += '<div class="mh-pager"><span class="mh-pager-left">' +
      '<button class="btn sm" type="button" data-mh-act="recent-page" data-mh-val="' + (mhState.recentPage - 1) + '"' + (mhState.recentPage <= 1 ? ' disabled' : '') + '>' + esc(mhT('上一页', 'Prev')) + '</button>' +
      '<span class="mh-kpi-sub">' + esc(mhT('第 ' + mhState.recentPage + ' / ' + rPages + ' 页', 'Page ' + mhState.recentPage + ' / ' + rPages)) + '</span>' +
      '<button class="btn sm" type="button" data-mh-act="recent-page" data-mh-val="' + (mhState.recentPage + 1) + '"' + (mhState.recentPage >= rPages ? ' disabled' : '') + '>' + esc(mhT('下一页', 'Next')) + '</button>' +
      '</span></div>';
  }
  html += '</div>';

  html += '<div class="card mh-flex-card"><div class="card-head">' + mhCardTitle(mhT('工具性能排行', 'Tool Performance'), toolRows.length) + '<span class="mh-unit">ms</span></div><div class="card-body mh-table-wrap">';
  if(toolRows.length){
    html += '<table><thead><tr><th>' + esc(mhT('工具', 'Tool')) + '</th><th class="mh-num">Calls</th><th class="mh-num">Avg</th><th class="mh-num">P95</th><th class="mh-num">Max</th><th class="mh-bar-col"></th></tr></thead><tbody>';
    toolRows.forEach(function(r){
      var pct = mhLogPct(r.maxMs, maxLatency);
      var tone = (r.maxMs || 0) >= 2000 ? 'err' : ((r.maxMs || 0) >= 500 ? 'warn' : '');
      html += '<tr><td><code>' + esc(r.name) + '</code></td><td class="mh-num">' + r.calls + '</td><td class="mh-num">' + Number(r.avgMs || 0).toFixed(1) + '</td><td class="mh-num">' + Number(r.p95Ms || 0).toFixed(1) + '</td><td class="mh-num"><strong>' + Number(r.maxMs || 0).toFixed(1) + '</strong></td><td class="mh-bar-col"><span class="mh-bar-track"><span class="mh-bar-fill ' + tone + '" style="width:' + pct + '%"></span></span></td></tr>';
    });
    html += '</tbody></table>';
  }else{
    html += '<div class="mh-empty">' + esc(mhT('暂无统计数据。', 'No tool metrics yet.')) + '</div>';
  }
  html += '</div></div></div>';

  if(isOp){
    if(!mhState.logsLoaded && !mhState.logsLoading){
      setTimeout(function(){ mhLoadLogs(false); }, 0);
    }
    setTimeout(function(){
      var host = document.getElementById('mh-telemetry-host');
      if(host && window.MhTelemetry) window.MhTelemetry.mount(host);
    }, 0);
    html += '<div id="mh-telemetry-host"></div>';
    html += '<div class="card" id="mh-logs-card">' + mhRenderLogsSectionHtml(d) + '</div>';
  }
  html += '</div>';
  return html;
}

function mhRenderStepTimelineHtml(row){
  var id = Number(row.id || 0);
  if(mhState.stepLoadingId === id && !mhState.stepCache[id]){
    return '<div class="mh-step-box"><div class="mh-note">' + esc(mhT('正在加载步骤轨迹…', 'Loading step trace…')) + '</div></div>';
  }
  var cached = mhState.stepCache[id];
  if(!cached){
    return '<div class="mh-step-box"><div class="mh-note">' + esc(mhT('暂无步骤详情。', 'No step details.')) + '</div></div>';
  }
  if(cached.error){
    return '<div class="mh-step-box"><div class="mh-note">' + esc(cached.error) + '</div></div>';
  }
  var item = cached.item || row;
  var steps = cached.steps || [];
  var maxMs = steps.reduce(function(mx, s){ return Math.max(mx, Number(s.durationMs || 0)); }, 1);
  var h = '<div class="mh-step-box">';
  h += '<div class="mh-step-meta">' +
    (item.opId ? ('<span class="mh-badge">op: ' + esc(item.opId) + '</span>') : '') +
    (item.workspaceMode ? ('<span class="mh-badge">' + esc(item.workspaceMode) + '</span>') : '') +
    (item.clientName ? ('<span class="mh-badge">' + esc(item.clientName) + '</span>') : '') +
    (item.argsSummary ? ('<code class="mh-step-args">' + esc(item.argsSummary) + '</code>') : '') +
    '<span class="mh-kpi-sub" style="margin-left:auto">' + esc(mhT('详情查询 ' + (cached.queryMs || 0) + 'ms', 'Detail ' + (cached.queryMs || 0) + 'ms')) + '</span>' +
    '</div>';
  if(steps.length){
    h += '<div class="mh-step-timeline">';
    steps.forEach(function(st){
      var stTone = st.status === 'err' ? 'err' : (st.status === 'warn' ? 'warn' : (st.status === 'skip' ? '' : 'ok'));
      var pct = mhLogPct(st.durationMs, maxMs);
      h += '<div class="mh-step-item">' +
        '<span class="mh-step-seq">#' + st.seq + '</span>' +
        '<span class="mh-badge">' + esc(st.phase) + '</span>' +
        '<span class="mh-step-title">' + esc(st.title) + '</span>' +
        (st.target ? ('<code class="mh-step-target">' + esc(st.target) + '</code>') : '') +
        (st.detail ? ('<span class="mh-step-detail">' + esc(st.detail) + '</span>') : '') +
        '<span class="mh-step-right">' +
        '<span class="mh-bar-track"><span class="mh-bar-fill" style="width:' + pct + '%"></span></span>' +
        '<span class="mh-kpi-sub">' + Number(st.durationMs || 0).toFixed(1) + 'ms</span>' +
        '<span class="mh-badge ' + stTone + '">' + esc((st.status || 'ok').toUpperCase()) + '</span>' +
        '</span></div>';
    });
    h += '</div>';
  }else{
    h += '<div class="mh-note">' + esc(mhT('该记录为精简审计条目，无细分步骤。', 'Compact audit entry without sub-steps.')) + '</div>';
  }
  h += '</div>';
  return h;
}

function mhRenderLogsSectionHtml(d){
  var items = mhState.logsLoaded ? (mhState.logsItems || []) : ((d && d.audit) || []);
  var total = mhState.logsLoaded ? mhState.logsTotal : ((d && d.auditTotal) || items.length);
  var page = mhState.logsPage || 1;
  var pages = Math.max(1, mhState.logsPages || 1);
  var ps = mhState.logsPageSize || 20;
  var head = '<div class="card-head"><div class="mh-card-title-group"><h3 class="card-title">' + esc(mhT('操作步骤与审计日志', 'Operation Steps & Audit Log')) + '</h3>' + mhCount(total) +
    (mhState.logsLoaded ? ('<span class="mh-count mh-query-ms">' + Number(mhState.logsQueryMs || 0).toFixed(1) + 'ms</span>') : '') +
    '</div><div class="mh-toolbar">' +
    '<input id="mh-aud-q" type="search" class="mh-q-input" value="' + esc(mhState.auditQ) + '" placeholder="' + esc(mhT('搜索工具 / 路径 / 参数 / IP…', 'Search tool / path / args…')) + '">' +
    '<select id="mh-aud-cat">' +
      '<option value="all"' + (mhState.logsCat === 'all' ? ' selected' : '') + '>' + esc(mhT('全部分类', 'All Categories')) + '</option>' +
      '<option value="remote_dev"' + (mhState.logsCat === 'remote_dev' ? ' selected' : '') + '>' + esc(mhT('远程开发 (FS/Git/Check)', 'Remote Dev')) + '</option>' +
      '<option value="board"' + (mhState.logsCat === 'board' ? ' selected' : '') + '>' + esc(mhT('任务与协作', 'Board & Tasks')) + '</option>' +
      '<option value="auth_http"' + (mhState.logsCat === 'auth_http' ? ' selected' : '') + '>' + esc(mhT('协议与鉴权', 'HTTP & OAuth')) + '</option>' +
    '</select>' +
    '<select id="mh-aud-scope"><option value="all">' + esc(mhT('全部来源', 'All')) + '</option><option value="remote"' + (mhState.auditScope === 'remote' ? ' selected' : '') + '>' + esc(mhT('仅远程', 'Remote')) + '</option><option value="local"' + (mhState.auditScope === 'local' ? ' selected' : '') + '>' + esc(mhT('仅本机', 'Local')) + '</option></select>' +
    '<select id="mh-aud-res"><option value="all">' + esc(mhT('全部结果', 'All')) + '</option><option value="ok"' + (mhState.auditResult === 'ok' ? ' selected' : '') + '>OK</option><option value="err"' + (mhState.auditResult === 'err' ? ' selected' : '') + '>' + esc(mhT('失败/拒绝', 'ERR/DENY')) + '</option></select>' +
    '<button class="btn sm mh-icon-btn' + (mhState.logsLoading ? ' is-loading' : '') + '" type="button" data-mh-act="logs-refresh" title="' + esc(mhT('刷新日志', 'Refresh logs')) + '" aria-label="' + esc(mhT('刷新日志', 'Refresh logs')) + '">' + mhIcon('refresh') + '</button>' +
    '</div></div>';

  var body = '<div class="card-body mh-table-wrap" id="mh-logs-zone">';
  if(mhState.logsError){
    body += '<div class="mh-empty">' + esc(mhState.logsError) + '</div>';
  }else if(items.length){
    body += '<table class="mh-log-table"><thead><tr><th class="mh-chev-col"></th><th>' + esc(mhT('时间', 'Time')) + '</th><th>' + esc(mhT('工具 / 分类', 'Tool / Cat')) + '</th><th>' + esc(mhT('项目 / 路径', 'Project / Path')) + '</th><th>' + esc(mhT('来源 / 角色', 'Origin / Actor')) + '</th><th class="mh-num">' + esc(mhT('步骤', 'Steps')) + '</th><th class="mh-num">' + esc(mhT('耗时', 'ms')) + '</th><th>' + esc(mhT('结果与摘要', 'Result & Detail')) + '</th></tr></thead><tbody>';
    items.forEach(function(a){
      var lid = Number(a.id || 0);
      var expanded = lid > 0 && mhState.logsExpandedId === lid;
      var srcDom = a.clientOrigin || a.clientHost || '';
      var srcTxt = (a.clientIp || (a.isLocal ? '127.0.0.1' : '-')) + (srcDom ? (' · ' + srcDom) : '');
      var sc = Number(a.stepCount || 0);
      var dur = Number(a.durationMs || 0);
      var projPath = (a.project || '-') + ' ' + (a.path || '.');
      var detail = a.detail || a.argsSummary || '';
      body += '<tr class="mh-log-row' + (expanded ? ' open' : '') + '" data-mh-act="log-toggle" data-mh-id="' + lid + '">' +
        '<td class="mh-chev-col"><span class="mh-log-chev">' + mhIcon('chevron') + '</span></td>' +
        '<td class="mh-muted mono">' + esc(a.ts || '') + '</td>' +
        '<td><span class="mh-log-cell mh-log-tool" title="' + esc((a.tool || '-') + ' · ' + (a.category || 'tool')) + '"><code>' + esc(a.tool || '-') + '</code><span class="mh-badge">' + esc(a.category || 'tool') + '</span></span></td>' +
        '<td><span class="mh-log-cell mh-log-path" title="' + esc(projPath) + '"><code>' + esc(a.project || '-') + '</code><code>' + esc(a.path || '.') + '</code></span></td>' +
        '<td><span class="mh-log-cell mh-log-src" title="' + esc(srcTxt) + '"><span class="mh-badge ' + (a.isLocal ? 'ok' : 'warn') + '">' + esc(a.isLocal ? mhT('本机', 'Local') : mhT('远程', 'Remote')) + '</span><span>' + esc(a.tokenLabel || a.actor || a.tokenPrefix || '-') + '</span><code>' + esc(srcTxt) + '</code></span></td>' +
        '<td class="mh-num"><span class="mh-badge' + (sc > 0 ? ' ok' : '') + '">' + sc + esc(mhT(' 步', ' steps')) + '</span></td>' +
        '<td class="mh-num"><strong>' + (dur > 0 ? dur.toFixed(1) : '-') + '</strong></td>' +
        '<td><span class="mh-log-cell mh-log-detail" title="' + esc(detail) + '"><span class="mh-badge ' + (a.ok ? 'ok' : 'err') + '">' + (a.ok ? 'OK' : 'ERR') + '</span><span>' + esc(detail) + '</span></span></td></tr>';
      if(expanded){
        body += '<tr class="mh-log-expand"><td colspan="8">' + mhRenderStepTimelineHtml(a) + '</td></tr>';
      }
    });
    body += '</tbody></table>';
  }else{
    body += '<div class="mh-empty">' + esc(mhState.logsLoading ? mhT('正在加载操作日志…', 'Loading operation logs…') : mhT('暂无匹配操作记录。', 'No matching operation logs.')) + '</div>';
  }
  body += '</div>';

  var sizeOpts = [20, 50, 100].map(function(n){
    return '<option value="' + n + '"' + (ps === n ? ' selected' : '') + '>' + n + ' / ' + esc(mhT('页', 'page')) + '</option>';
  }).join('');
  var pager = '<div class="mh-pager">' +
    '<div class="mh-pager-left">' +
      '<button class="btn sm" type="button" data-mh-act="logs-page" data-mh-val="' + (page - 1) + '"' + (page <= 1 ? ' disabled' : '') + '>' + esc(mhT('上一页', 'Prev')) + '</button>' +
      '<span class="mh-kpi-sub">' + esc(mhT('第 ' + page + ' / ' + pages + ' 页 · 共 ' + total + ' 条', 'Page ' + page + ' / ' + pages + ' · ' + total + ' total')) + '</span>' +
      '<button class="btn sm" type="button" data-mh-act="logs-page" data-mh-val="' + (page + 1) + '"' + (page >= pages ? ' disabled' : '') + '>' + esc(mhT('下一页', 'Next')) + '</button>' +
    '</div>' +
    '<div class="mh-pager-right"><select id="mh-aud-ps" aria-label="PageSize">' + sizeOpts + '</select></div>' +
    '</div>';
  return head + body + pager;
}

function mhRefreshLogsZone(){
  var card = document.getElementById('mh-logs-card');
  if(!card){
    return;
  }
  var ae = document.activeElement;
  var activeId = (ae && card.contains(ae) && ae.id) ? ae.id : '';
  var selStart = (activeId && typeof ae.selectionStart === 'number') ? ae.selectionStart : null;
  card.innerHTML = mhRenderLogsSectionHtml(mhState.data);
  mhBindLogsCardInputs();
  if(activeId){
    var el2 = document.getElementById(activeId);
    if(el2){
      el2.focus();
      if(selStart !== null && typeof el2.setSelectionRange === 'function'){
        try{ el2.setSelectionRange(selStart, selStart); }catch(_e){}
      }
    }
  }
}

function mhRenderDiagnostics(){
  var steps = mhState.checkSteps || [];
  var passed = steps.filter(function(s){ return s.ok; }).length;
  var totalMs = steps.reduce(function(acc, s){ return acc + (s.ms || 0); }, 0);
  var ratio = steps.length ? Math.round(passed * 100 / steps.length) : 0;
  var coverageTip = mhT('9 项覆盖：Manifest、RFC 9728 OAuth 发现、2025-11-25 握手、Capabilities、Completions、Catalog、Resources、Prompts、Tools Call 与 DELETE 会话清理。', '9-step coverage: Manifest, RFC 9728 OAuth discovery, 2025-11-25 handshake, capabilities, completions, catalog, resources, prompts, tools/call, and DELETE session cleanup.');
  var html = '<div class="card"><div class="card-head"><div class="mh-card-title-group"><h3 class="card-title">' + esc(mhT('多协议端到端合规性自检', 'Multi-Protocol Compliance Self-Check')) + '</h3>' + mhCount('9') + mhHelp(coverageTip) + '</div>' +
    '<button class="btn primary" type="button" data-mh-act="selfcheck"' + (mhState.checking ? ' disabled' : '') + '>' + mhIcon('shieldcheck') + '<span>' + esc(mhState.checking ? mhT('检测中…', 'Checking…') : mhT('运行全套自检', 'Run 9-Step Check')) + '</span></button></div><div class="card-body">';
  if(steps.length){
    var maxStepMs = steps.reduce(function(mx, s){ return Math.max(mx, s.ms || 1); }, 1);
    html += '<div class="mh-check-summary"><span class="mh-badge ' + (passed === steps.length ? 'ok' : 'warn') + '">' + passed + '/' + steps.length + ' PASS</span>' +
      '<div class="mh-check-meter"><i style="width:' + ratio + '%"></i></div><span class="mh-pill">' + ratio + '%</span><span class="mh-pill">' + totalMs + 'ms total</span></div>';
    html += '<div class="mh-check-steps">';
    steps.forEach(function(st){
      var pct = mhLogPct(st.ms, maxStepMs);
      html += '<div class="mh-check-step"><span class="mh-check-status"><span class="mh-badge ' + (st.ok ? 'ok' : 'err') + '">' + (st.ok ? 'PASS' : 'FAIL') + '</span></span>' +
        '<span class="mh-check-name" title="' + esc(st.step) + '">' + esc(st.step) + '</span>' +
        '<span class="mh-check-detail" title="' + esc(st.detail) + '">' + esc(st.detail) + '</span>' +
        '<span class="mh-bar-track"><span class="mh-bar-fill ' + (st.ok ? '' : 'err') + '" style="width:' + pct + '%"></span></span><span class="mh-num mh-check-ms">' + st.ms + 'ms</span></div>';
    });
    html += '</div>';
  }else{
    html += '<div class="mh-empty mh-check-empty"><strong>' + esc(mhT('尚未运行协议自检', 'No protocol check run yet')) + '</strong><span>' + esc(mhT('点击右上角「运行全套自检」开始实时验证当前网关 MCP 协议栈。', 'Click "Run 9-Step Check" to verify the live gateway MCP protocol stack.')) + '</span></div>';
  }
  html += '</div></div>';
  return html;
}

function mhRenderBody(){
  var body = document.getElementById('mh-body');
  if(!body || !mhState.data) return;
  var d = mhState.data;
  var tab = mhState.activeTab;
  var html = '';
  if(tab === 'overview') html = mhRenderOverview(d);
  else if(tab === 'external') html = (window.MhExternal ? window.MhExternal.render(d) : '');
  else if(tab === 'security') html = mhRenderSecurity(d);
  else if(tab === 'inspector') html = mhRenderInspector(d);
  else if(tab === 'monitor') html = mhRenderMonitor(d);
  else html = mhRenderDiagnostics();
  body.innerHTML = html;

  var mhSearchTimers = {};
  var bindSearch = function(id, key){
    var el = document.getElementById(id);
    if(!el) return;
    el.addEventListener('input', function(){
      mhState[key] = el.value || '';
      if(mhSearchTimers[id]) clearTimeout(mhSearchTimers[id]);
      mhSearchTimers[id] = setTimeout(function(){
        mhSearchTimers[id] = null;
        mhRenderBody();
        var el2 = document.getElementById(id);
        if(el2){ el2.focus(); el2.setSelectionRange(el2.value.length, el2.value.length); }
      }, 140);
    });
  };
  bindSearch('mh-proj-q', 'projQ');
  bindSearch('mh-insp-q', 'inspQ');
  bindSearch('mh-call-q', 'monCallQ');

  var bindSel = function(id, key){
    var el = document.getElementById(id);
    if(el) el.addEventListener('change', function(){ mhState[key] = el.value; if(key === 'monCallFilter') mhState.recentPage = 1; mhRenderBody(); });
  };
  bindSel('mh-insp-ts', 'inspToolset');
  bindSel('mh-insp-acc', 'inspAccess');
  bindSel('mh-call-flt', 'monCallFilter');
  mhBindLogsCardInputs();

  var jsonEd = document.getElementById('mh-insp-json');
  if(jsonEd) jsonEd.addEventListener('input', function(){ mhState.inspArgsText = jsonEd.value; });
  if(tab === 'external' && window.MhExternal) window.MhExternal.bindEvents(body);
}

window.mhRenderBodyIfTab = function(tabName){
  if(mhState.activeTab === tabName && mhState.data){
    mhRenderShell(mhState.data);
    mhRenderBody();
  }
};

window.mhOpenExternalTab = function(){
  mhState.activeTab = 'external';
  if(mhState.data){
    mhRenderShell(mhState.data);
    mhRenderBody();
  }
  if(window.MhExternal){
    window.MhExternal.loadServers().then(function(){
      if(mhState.activeTab === 'external') mhRenderBody();
    });
  }
};

var _mhLogsSearchTimer = null;
function mhBindLogsCardInputs(){
  var qEl = document.getElementById('mh-aud-q');
  if(qEl){
    qEl.addEventListener('input', function(){
      mhState.auditQ = qEl.value || '';
      if(_mhLogsSearchTimer) clearTimeout(_mhLogsSearchTimer);
      _mhLogsSearchTimer = setTimeout(function(){
        _mhLogsSearchTimer = null;
        mhLoadLogs(true);
      }, 180);
    });
  }
  var bindLogSel = function(id, key){
    var el = document.getElementById(id);
    if(el){
      el.addEventListener('change', function(){
        mhState[key] = (key === 'logsPageSize') ? (Number(el.value) || 20) : el.value;
        mhLoadLogs(true);
      });
    }
  };
  bindLogSel('mh-aud-cat', 'logsCat');
  bindLogSel('mh-aud-scope', 'auditScope');
  bindLogSel('mh-aud-res', 'auditResult');
  bindLogSel('mh-aud-ps', 'logsPageSize');
}

function mhRender(){
  var root = document.getElementById('mh-root');
  if(!root) return;
  var d = mhState.data;
  if(!d){
    var shell = document.getElementById('mh-shell');
    if(shell){
      shell.__mhHtml = '';
      shell.innerHTML = '<div class="card"><div class="card-body">' + esc(mhT('正在加载 MCP 服务状态…', 'Loading MCP Server status…')) + '</div></div>';
    }
    return;
  }
  mhRenderShell(d);
  var body = document.getElementById('mh-body');
  var ae = document.activeElement;
  var editingInsideBody = !!(ae && body && body.contains(ae) && (ae.tagName === 'INPUT' || ae.tagName === 'SELECT' || ae.tagName === 'TEXTAREA'));
  if(editingInsideBody || (mhState.activeTab === 'inspector' && body && body.innerHTML !== '')){
    return;
  }
  mhRenderBody();
}

function mhStartPolling(){
  mhStopPolling();
  mhRefreshStatus(true);
  mhState.pollTimer = setInterval(function(){
    if(!document.hidden){
      var v = document.getElementById('view-mcp');
      if(v && v.classList.contains('active')){
        mhRefreshStatus(false);
        if(mhState.activeTab === 'external' && window.MhExternal){
          var ae2 = document.activeElement;
          var b2 = document.getElementById('mh-body');
          var editing = !!(ae2 && b2 && b2.contains(ae2) && (ae2.tagName === 'INPUT' || ae2.tagName === 'SELECT' || ae2.tagName === 'TEXTAREA'));
          var extBusy = !!(window.MhExternal.isBusyEditing && window.MhExternal.isBusyEditing());
          if(!editing && !extBusy){
            window.MhExternal.loadServers().then(function(){ if(mhState.activeTab === 'external') window.mhRenderBodyIfTab('external'); });
          }
        }
      }
    }
  }, 5000);
}

function mhStopPolling(){
  if(mhState.pollTimer){
    clearInterval(mhState.pollTimer);
    mhState.pollTimer = null;
  }
}

function mhBind(){
  mhMountShell();
  var root = document.getElementById('mh-root');
  if(root){
    root.addEventListener('click', function(ev){
      var btn = ev.target.closest('[data-mh-act]');
      if(!btn) return;
      var act = btn.getAttribute('data-mh-act');
      var val = btn.getAttribute('data-mh-val') || '';
      if(act === 'refresh') mhRefreshStatus(true);
      else if(act === 'copy'){
        copyText(val, mhT('内容', 'Value'));
        if(btn.classList.contains('mh-code-btn-copy')){
          if(btn._mhCopyTimer) clearTimeout(btn._mhCopyTimer);
          btn.classList.add('is-copied');
          btn.innerHTML = mhIcon('check') + '<span class="mh-code-btn-lbl">' + esc(mhT('已复制', 'Copied')) + '</span>';
          btn._mhCopyTimer = setTimeout(function(){
            btn.classList.remove('is-copied');
            btn.innerHTML = mhIcon('copy') + '<span class="mh-code-btn-lbl">' + esc(mhT('复制', 'Copy')) + '</span>';
            btn._mhCopyTimer = 0;
          }, 1800);
        }
      }
      else if(act === 'code-wrap'){
        var codeCard = btn.closest('.mh-code-card');
        var preEl = codeCard ? codeCard.querySelector('.mh-code') : null;
        if(preEl){
          var wrapped = preEl.classList.toggle('is-wrap');
          btn.classList.toggle('is-active', wrapped);
          btn.setAttribute('aria-pressed', wrapped ? 'true' : 'false');
        }
      }
      else if(act === 'nav'){
        mhState.activeTab = btn.getAttribute('data-mh-tab') || 'overview';
        mhRenderShell(mhState.data);
        mhRenderBody();
        if(mhState.activeTab === 'monitor') mhLoadLogs(false);
        if(mhState.activeTab === 'external' && window.MhExternal){
          window.MhExternal.loadServers().then(function(){ if(mhState.activeTab === 'external') mhRenderBody(); });
        }
      }
      else if(act === 'open-add-external'){ window.mhOpenExternalTab(); }
      else if(act === 'recent-page'){ mhState.recentPage = Math.max(1, Number(val || 1)); mhRenderBody(); }
      else if(act === 'logs-refresh'){ mhLoadLogs(false); }
      else if(act === 'logs-page'){ mhState.logsPage = Math.max(1, Number(val || 1)); mhLoadLogs(false); }
      else if(act === 'log-toggle'){ mhToggleLogSteps(btn.getAttribute('data-mh-id')); }
      else if(act === 'tab'){ mhState.clientTab = val; mhRenderBody(); }
      else if(act === 'preset'){ mhState.preset = val; mhRenderBody(); }
      else if(act === 'toggle-ts'){
        var ix = mhState.customToolsets.indexOf(val);
        if(ix >= 0 && mhState.customToolsets.length > 1) mhState.customToolsets.splice(ix, 1);
        else if(ix < 0) mhState.customToolsets.push(val);
        mhRenderBody();
      }
      else if(act === 'toggle-oauth-vis'){ mhState.oauthVisible = !mhState.oauthVisible; mhRenderBody(); }
      else if(act === 'rotate-oauth-ask'){ mhState.confirmRotate = true; mhRenderBody(); }
      else if(act === 'rotate-oauth-cancel'){ mhState.confirmRotate = false; mhRenderBody(); }
      else if(act === 'rotate-oauth-confirm'){ mhState.confirmRotate = false; mhPostAdmin('/_board/mcp/admin/oauth/rotate', {}, mhT('OAuth 客户端密钥已重置', 'OAuth credentials rotated')); }
      else if(act === 'create-token') mhCreateToken();
      else if(act === 'dismiss-token'){ mhState.newToken = ''; mhRenderBody(); }
      else if(act === 'use-token-connect'){ mhState.activeTab = 'overview'; mhRenderShell(mhState.data); mhRenderBody(); }
      else if(act === 'edit-token'){ mhState.editingTokenId = btn.getAttribute('data-mh-id') || ''; mhRenderBody(); }
      else if(act === 'edit-token-cancel'){ mhState.editingTokenId = ''; mhRenderBody(); }
      else if(act === 'save-token') mhUpdateToken(btn.getAttribute('data-mh-id') || '');
      else if(act === 'revoke-token-ask'){ mhState.confirmRevokeId = btn.getAttribute('data-mh-id') || ''; mhRenderBody(); }
      else if(act === 'revoke-token-cancel'){ mhState.confirmRevokeId = ''; mhRenderBody(); }
      else if(act === 'revoke-token-confirm'){
        var rid = btn.getAttribute('data-mh-id') || '';
        mhState.confirmRevokeId = '';
        mhPostAdmin('/_board/mcp/admin/tokens/revoke', { id: rid }, mhT('令牌已吊销并清理会话', 'Token revoked & sessions evicted'));
      }
      else if(act === 'toggle-setting'){
        var skey = btn.getAttribute('data-mh-key') || '';
        var snext = btn.getAttribute('data-mh-next') === '1';
        var patch = {};
        if(skey){ patch[skey] = snext; mhUpdateSettings(patch); }
      }
      else if(act === 'save-network') mhSaveNetworkSettings();
      else if(act === 'save-limits') mhSaveRateLimits();
      else if(act === 'save-instructions') mhSaveCustomInstructions();
      else if(act === 'clear-instructions'){ var ciEl = document.getElementById('mh-custom-instructions'); if(ciEl) ciEl.value = ''; mhUpdateSettings({ customInstructions: '' }); }
      else if(act === 'add-origin') mhAddOriginPreset(val);
      else if(act === 'toggle-project'){
        var pkey = btn.getAttribute('data-mh-proj') || '';
        var pfield = btn.getAttribute('data-mh-field') || 'enabled';
        var pnext = btn.getAttribute('data-mh-next') === '1';
        if(pkey){ var pp = { project: pkey }; pp[pfield] = pnext; mhPostAdmin('/_board/mcp/admin/projects', pp, mhT('项目权限已更新', 'Project permission updated')); }
      }
      else if(act === 'insp-mode'){ mhState.inspMode = val; mhState.inspSelected = ''; mhState.inspResp = null; mhRenderBody(); }
      else if(act === 'insp-sel'){ mhSelectInspectorItem(btn.getAttribute('data-mh-mode') || 'tools', btn.getAttribute('data-mh-id') || ''); }
      else if(act === 'insp-tmpl'){
        var t = ((mhState.data && mhState.data.tools) || []).filter(function(x){ return x.name === mhState.inspSelected; })[0];
        mhState.inspArgsText = t ? mhTemplateFromSchema(t.inputSchema) : '{}';
        mhRenderBody();
      }
      else if(act === 'insp-run') mhRunInspector();
      else if(act === 'insp-raw'){ mhState.inspShowRaw = !mhState.inspShowRaw; mhRenderBody(); }
      else if(act === 'kill-sess') mhPostAdmin('/_board/mcp/admin/sessions/terminate', { id: btn.getAttribute('data-mh-id') || '' }, mhT('会话已断开', 'Session disconnected'));
      else if(act === 'kill-all-ask'){ mhState.confirmKillAll = true; mhRenderBody(); }
      else if(act === 'kill-all-cancel'){ mhState.confirmKillAll = false; mhRenderBody(); }
      else if(act === 'kill-all-confirm'){ mhState.confirmKillAll = false; mhPostAdmin('/_board/mcp/admin/sessions/terminate', { all: true }, mhT('已断开全部会话', 'All sessions disconnected')); }
      else if(act === 'broadcast-tools') mhPostAdmin('/_board/mcp/admin/notify', { kind: 'tools' }, mhT('已广播 tools/list_changed', 'Broadcasted tools/list_changed'));
      else if(act === 'reset-metrics') mhPostAdmin('/_board/mcp/admin/metrics/reset', {}, mhT('统计已重置', 'Metrics reset'));
      else if(act === 'selfcheck') mhRunSelfCheck();
      else if(act === 'install-client-mcp'){
        mhPostAdmin('/_board/mcp/admin/clients/configure', {
          client: val,
          action: 'install',
          url: mhHttpUrl(),
          token: mhState.newToken || ''
        }, mhT('已写入官方 MCP 配置（原文件已自动备份）', 'Official MCP config written (backup created)'));
      }
      else if(act === 'remove-client-mcp'){
        mhPostAdmin('/_board/mcp/admin/clients/configure', {
          client: val,
          action: 'remove'
        }, mhT('已移除网关 MCP 条目', 'Removed AllHarness MCP entry'));
      }
    });
  }
  var viewEl = document.getElementById('view-mcp');
  if(viewEl){
    var obs = new MutationObserver(function(){
      if(viewEl.classList.contains('active')) mhStartPolling();
      else mhStopPolling();
    });
    obs.observe(viewEl, { attributes: true, attributeFilter: ['class'] });
  }
  var langObs = new MutationObserver(function(){
    mhUpdateNavLabel();
    var v = document.getElementById('view-mcp');
    if(v && v.classList.contains('active')){ mhRenderShell(mhState.data); mhRenderBody(); }
  });
  langObs.observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] });
  window.addEventListener('cockpit:projectchange', function(){
    if(mhState.data){
      mhRenderBody();
      if(mhState.activeTab === 'monitor') mhLoadLogs(true);
    }
  });
}

mhBind();
})();
