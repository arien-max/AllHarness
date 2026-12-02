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
  auditScope: 'all',
  auditResult: 'all',
  auditQ: '',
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
  var p = {
    mcp: '<circle cx="5" cy="9" r="2.1"/><circle cx="13" cy="5" r="2.1"/><circle cx="13" cy="13" r="2.1"/><path d="M6.9 8.1 11.1 5.9M6.9 9.9 11.1 12.1"/>',
    sessions: '<circle cx="6.5" cy="6.5" r="2.3"/><path d="M2.5 14.5a4 4 0 0 1 8 0"/><circle cx="12.5" cy="7.5" r="1.8"/><path d="M11 14.5h4.5a3 3 0 0 0-3-3"/>',
    catalog: '<rect x="3" y="3" width="5" height="5" rx="1.2"/><rect x="10" y="3" width="5" height="5" rx="1.2"/><rect x="3" y="10" width="5" height="5" rx="1.2"/><rect x="10" y="10" width="5" height="5" rx="1.2"/>',
    calls: '<path d="M2.5 9.5h3l2-5 3 9 2-4h3"/>',
    latency: '<circle cx="9" cy="9.5" r="5.5"/><path d="M9 6.5v3l2 1.5M7 2.5h4"/>',
    shield: '<path d="M9 2.5 14.5 5v4.2c0 3.2-2.3 5.5-5.5 6.3-3.2-.8-5.5-3.1-5.5-6.3V5z"/>',
    overview: '<rect x="3" y="3" width="12" height="12" rx="2.2"/><path d="M6.5 7.5h5M6.5 10.5h3.5"/>',
    key: '<circle cx="6.2" cy="9" r="2.7"/><path d="M8.9 9h6.6M13 9v2.2M15 9v1.5"/>',
    inspector: '<path d="m6 6.5-3 2.5 3 2.5M12 6.5l3 2.5-3 2.5M10 4.5l-2 9"/>',
    monitor: '<path d="M3 13.5V9.5M7 13.5V6.5M11 13.5V8.5M15 13.5V4.5"/>',
    check: '<path d="m4.5 9.2 3 3 6-6.5"/>',
    copy: '<rect x="6" y="6" width="8.5" height="9" rx="1.6"/><path d="M4.5 11.5H4a1.5 1.5 0 0 1-1.5-1.5V4A1.5 1.5 0 0 1 4 2.5h6A1.5 1.5 0 0 1 11.5 4v.5"/>'
  }[name] || '<circle cx="9" cy="9" r="3"/>';
  return '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + p + '</svg>';
}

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
    'name = "flowops-mcp"',
    'type = "http"',
    'localIP = "127.0.0.1"',
    'localPort = 8787',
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
        { title: mhT('CLI 一键添加', 'CLI command'), code: 'claude mcp add --transport http allharness "' + url + '" --header "Authorization: Bearer ' + tok + '"' },
        { title: '.mcp.json', code: JSON.stringify({ mcpServers: { allharness: { type: 'http', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }
      ]
    },
    'codex': {
      label: 'Codex',
      blocks: [
        { title: '~/.codex/config.toml (' + mhT('直接 Header', 'inline header') + ')', code: '[mcp_servers.allharness]\nurl = "' + url + '"\nhttp_headers = { "Authorization" = "Bearer ' + tok + '" }' },
        { title: '~/.codex/config.toml (' + mhT('环境变量', 'env var') + ')', code: '# export ALLHARNESS_MCP_TOKEN="' + tok + '"\n[mcp_servers.allharness]\nurl = "' + url + '"\nbearer_token_env_var = "ALLHARNESS_MCP_TOKEN"' }
      ]
    },
    'cursor': {
      label: 'Cursor',
      blocks: [{ title: '.cursor/mcp.json', code: JSON.stringify({ mcpServers: { allharness: { url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'vscode': {
      label: 'VS Code',
      blocks: [{ title: '.vscode/mcp.json', code: JSON.stringify({ servers: { allharness: { type: 'http', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'antigravity': {
      label: 'Antigravity',
      blocks: [{ title: 'mcp_config.json', code: JSON.stringify({ mcpServers: { allharness: { serverUrl: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'windsurf': {
      label: 'Windsurf',
      blocks: [{ title: 'mcp_config.json', code: JSON.stringify({ mcpServers: { allharness: { serverUrl: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'gemini': {
      label: 'Gemini CLI',
      blocks: [{ title: '~/.gemini/settings.json', code: JSON.stringify({ mcpServers: { allharness: { httpUrl: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'opencode': {
      label: 'OpenCode',
      blocks: [{ title: 'opencode.json', code: JSON.stringify({ mcp: { allharness: { type: 'remote', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
    },
    'gemini-web': {
      label: mhT('Gemini 网页 / 穿透', 'Gemini Web / Tunnel'),
      blocks: [
        { title: mhT('OAuth 2.1 连接参数', 'OAuth 2.1 Connector'), code: oauthBlock },
        {
          title: mhT('Bearer / URL 参数方式', 'Bearer / Query Token URL'),
          code: s.allowQueryToken
            ? (mhT('Header 方式: ', 'With Header: ') + url + '\nAuthorization: Bearer ' + tok + '\n\n' + mhT('URL 参数方式: ', 'Query Token URL: ') + queryUrl)
            : (url + '\nAuthorization: Bearer ' + tok)
        }
      ],
      folds: [
        { title: 'frpc.toml (' + mhT('本机穿透到 VPS', 'Local -> VPS tunnel') + ')', code: frpcToml },
        { title: 'Nginx (' + mhT('VPS 反代关闭缓冲', 'VPS reverse proxy') + ')', code: nginxConf }
      ]
    },
    'stdio': {
      label: 'stdio',
      blocks: [{
        title: mhT('通用 stdio 代理 (Claude Desktop 等)', 'Universal stdio proxy'),
        code: JSON.stringify({ mcpServers: { allharness: { command: 'python', args: [proxyPath, '--url', url], env: { ALLHARNESS_MCP_TOKEN: tok } } } }, null, 2)
      }]
    },
    'legacy-sse': {
      label: mhT('旧版 SSE', 'Legacy SSE'),
      blocks: [{ title: 'HTTP+SSE (2024-11-05)', code: JSON.stringify({ mcpServers: { allharness: { url: sse, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2) }]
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
    (d.audit || []).length,
    d.settings || null,
    d.projects || null
  ]);
}

function mhRefreshStatus(force){
  if(mhState.loading) return Promise.resolve();
  mhState.loading = true;
  return fetchJson('/_board/mcp/admin/status', { headers: headers() }, 8000)
    .then(function(res){
      mhState.loading = false;
      if(res.ok && res.body){
        var sig = mhDataSig(res.body);
        var changed = force || sig !== mhState.lastSig;
        mhState.data = res.body;
        mhState.lastSig = sig;
        var nb = document.getElementById('nb-mcp');
        if(nb) nb.textContent = String((res.body.tools || []).length || 'MCP');
        if(changed) mhRender();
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
  var expEl = document.getElementById('mh-tok-exp');
  var payload = {
    label: lblEl ? lblEl.value.trim() : '',
    role: roleEl ? roleEl.value : 'viewer',
    projects: (projEl && projEl.value) ? [projEl.value] : [],
    allowRemote: remEl ? !!remEl.checked : false,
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
  mhState.editingTokenId = '';
  mhPostAdmin('/_board/mcp/admin/tokens/update', {
    id: id,
    label: lblEl ? lblEl.value.trim() : '',
    role: roleEl ? roleEl.value : 'viewer',
    projects: (projEl && projEl.value) ? [projEl.value] : [],
    allowRemote: remEl ? !!remEl.checked : false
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
  var postureLabel = !isOn ? mhT('服务已暂停', 'Disabled') : (sec.remoteWriteActive ? mhT('远程可写', 'Remote Write') : (s.allowRemote ? mhT('远程只读', 'Remote RO') : mhT('仅本机', 'Local Only')));
  var postureCls = !isOn ? 'err' : (sec.remoteWriteActive ? 'warn' : 'ok');
  var errPct = st.total ? (st.errs * 100 / st.total) : 0;
  var callsTone = errPct > 5 ? 'err' : (errPct > 0 ? 'warn' : 'ok');

  var html = '<div class="mh-hero"><div class="mh-hero-top">' +
    '<div class="mh-hero-id"><span class="mh-mark">' + mhIcon('mcp') + '</span><div>' +
    '<div class="mh-eyebrow">GATEWAY · MCP SERVER</div>' +
    '<div class="mh-cmd-title"><h2 class="mh-title">' + esc(mhT('AllHarness MCP 网关控制台', 'AllHarness MCP Gateway Console')) + '</h2>' +
    '<span class="mh-pill ' + (isOn ? 'ok' : 'err') + '">' + (isOn ? 'ONLINE' : 'DISABLED') + '</span></div>' +
    '<div class="mh-proto-pills">' +
    '<span class="mh-pill accent">MCP 2025-11-25</span>' +
    '<span class="mh-pill">Streamable HTTP</span>' +
    '<span class="mh-pill">Legacy SSE</span>' +
    '<span class="mh-pill">OAuth 2.1</span>' +
    '<span class="mh-pill">stdio</span>' +
    '</div></div></div><div class="mh-row mh-hero-actions">' +
    (isOp ? '<button class="btn ' + (isOn ? '' : 'primary') + '" type="button" data-mh-act="toggle-setting" data-mh-key="enabled" data-mh-next="' + (!isOn ? '1' : '0') + '">' + esc(isOn ? mhT('暂停服务', 'Disable') : mhT('开启服务', 'Enable')) + '</button>' : '') +
    '<button class="btn primary" type="button" data-mh-act="selfcheck"' + (mhState.checking ? ' disabled' : '') + '>' + esc(mhState.checking ? mhT('自检中…', 'Checking…') : mhT('协议自检', 'Self-Check')) + '</button>' +
    '<button class="btn" type="button" data-mh-act="refresh">' + esc(mhT('刷新', 'Refresh')) + '</button>' +
    '</div></div>';

  html += '<div class="mh-kpi-strip">' +
    '<div class="mh-kpi clickable" data-tone="accent" data-mh-act="nav" data-mh-tab="monitor"><div class="mh-kpi-top"><span class="mh-kpi-ico">' + mhIcon('sessions') + '</span><span class="mh-kpi-lbl">' + esc(mhT('活跃会话 / SSE', 'Sessions / SSE')) + '</span></div><div class="mh-kpi-val">' + (d.sessions || []).length + ' <span class="mh-kpi-sub">(' + st.activeSse + ' SSE)</span></div></div>' +
    '<div class="mh-kpi clickable" data-tone="violet" data-mh-act="nav" data-mh-tab="inspector"><div class="mh-kpi-top"><span class="mh-kpi-ico">' + mhIcon('catalog') + '</span><span class="mh-kpi-lbl">' + esc(mhT('能力目录', 'Catalog')) + '</span></div><div class="mh-kpi-val">' + (d.tools || []).length + ' <span class="mh-kpi-sub">T · ' + (d.resourcesCount || 0) + ' R · ' + (d.promptsCount || 0) + ' P</span></div></div>' +
    '<div class="mh-kpi clickable" data-tone="' + callsTone + '" data-mh-act="nav" data-mh-tab="monitor"><div class="mh-kpi-top"><span class="mh-kpi-ico">' + mhIcon('calls') + '</span><span class="mh-kpi-lbl">' + esc(mhT('调用 / 错误率', 'Calls / Err')) + '</span></div><div class="mh-kpi-val">' + st.total + ' <span class="mh-kpi-sub">(' + st.errRate + ')</span></div></div>' +
    '<div class="mh-kpi clickable" data-tone="accent" data-mh-act="nav" data-mh-tab="monitor"><div class="mh-kpi-top"><span class="mh-kpi-ico">' + mhIcon('latency') + '</span><span class="mh-kpi-lbl">' + esc(mhT('平均 / P95 耗时', 'Avg / P95')) + '</span></div><div class="mh-kpi-val">' + st.avgMs + ' <span class="mh-kpi-sub">/ ' + st.p95Ms + '</span></div></div>' +
    '<div class="mh-kpi clickable" data-tone="' + postureCls + '" data-mh-act="nav" data-mh-tab="security"><div class="mh-kpi-top"><span class="mh-kpi-ico">' + mhIcon('shield') + '</span><span class="mh-kpi-lbl">' + esc(mhT('安全态势', 'Security Posture')) + '</span></div><div class="mh-kpi-val"><span class="mh-pill ' + postureCls + '">' + esc(postureLabel) + '</span></div></div>' +
    '</div>';

  var navTabs = [
    { id: 'overview', ico: 'overview', label: mhT('概览与接入', 'Overview & Connect') },
    { id: 'security', ico: 'key', label: mhT('安全与权限', 'Security & Access'), cnt: isOp ? (d.tokens || []).length : '' },
    { id: 'inspector', ico: 'inspector', label: mhT('工具与调试台', 'Catalog & Inspector'), cnt: (d.tools || []).length },
    { id: 'monitor', ico: 'monitor', label: mhT('监控与审计', 'Monitor & Audit'), cnt: (d.sessions || []).length },
    { id: 'diagnostics', ico: 'check', label: mhT('协议自检', 'Diagnostics'), cnt: mhState.checkSteps.length ? (mhState.checkSteps.filter(function(x){ return x.ok; }).length + '/' + mhState.checkSteps.length) : '' }
  ];

  html += '<div class="mh-subnav mh-seg" role="tablist">';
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

  var left = '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('客户端接入配置生成器', 'Client Connect Studio')) + '</h3>' +
    '<div class="mh-tabs mh-seg" style="margin:0">' +
    '<button class="mh-tab' + (mhState.preset === 'full' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="full">' + esc(mhT('完整', 'Full')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'dev' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="dev">' + esc(mhT('远程开发 dev', 'Dev')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'lite' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="lite">' + esc(mhT('精简 lite', 'Lite')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'readonly' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="readonly">' + esc(mhT('只读', 'Read-only')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'custom' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="custom">' + esc(mhT('自定义', 'Custom')) + '</button>' +
    '</div></div><div class="card-body">';

  if(mhState.preset === 'custom'){
    var allSets = d.toolsets || ['core','board','workflow','runs','chat','context','worktrees','deploy','fs'];
    left += '<div class="mh-chip-bar"><span class="mh-note" style="margin-right:4px">' + esc(mhT('选择工具集:', 'Toolsets:')) + '</span>';
    allSets.forEach(function(ts){
      var on = mhState.customToolsets.indexOf(ts) >= 0;
      left += '<button type="button" class="mh-chip' + (on ? ' on' : '') + '" data-mh-act="toggle-ts" data-mh-val="' + esc(ts) + '">' + esc(ts) + '</button>';
    });
    left += '</div>';
  }

  left += '<div class="mh-tabs mh-seg mh-seg-scroll">';
  Object.keys(snippets).forEach(function(key){
    left += '<button class="mh-tab' + (key === activeClient ? ' active' : '') + '" type="button" data-mh-act="tab" data-mh-val="' + esc(key) + '">' + esc(snippets[key].label) + '</button>';
  });
  left += '</div>';

  snippets[activeClient].blocks.forEach(function(blk){
    left += '<div class="mh-code-card"><div class="mh-code-head"><span>' + esc(blk.title) + '</span>' +
      '<button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(blk.code) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>' +
      '<pre class="mh-code">' + esc(blk.code) + '</pre></div>';
  });
  if(snippets[activeClient].folds){
    snippets[activeClient].folds.forEach(function(fld){
      left += '<details class="mh-fold"><summary>' + esc(fld.title) + '</summary>' +
        '<div class="mh-code-card" style="margin-top:6px"><div class="mh-code-head"><span>' + esc(fld.title) + '</span>' +
        '<button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(fld.code) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>' +
        '<pre class="mh-code">' + esc(fld.code) + '</pre></div></details>';
    });
  }
  left += '<div class="mh-note" style="margin-top:8px">' + esc(mhT('提示：本机开了 HTTP 代理时请设置 NO_PROXY=127.0.0.1,localhost。', 'Tip: Set NO_PROXY=127.0.0.1,localhost if a local HTTP proxy is active.')) + '</div></div></div>';

  // Right stack: Endpoints + OAuth + Readiness
  var right = '<div class="mh-stack">';
  right += '<div class="card"><div class="card-head"><h3 class="card-title">' + esc(mhT('协议端点', 'Protocol Endpoints')) + '</h3></div><div class="card-body"><div class="mh-endpoints">' +
    '<div class="mh-ep-row"><span class="mh-ep-lbl">Streamable HTTP</span><span class="mh-ep-url" title="' + esc(httpUrl) + '">' + esc(httpUrl) + '</span><button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(httpUrl) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>' +
    '<div class="mh-ep-row"><span class="mh-ep-lbl">Legacy SSE</span><span class="mh-ep-url" title="' + esc(sseUrl) + '">' + esc(sseUrl) + '</span><button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(sseUrl) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>' +
    '<div class="mh-ep-row"><span class="mh-ep-lbl">Manifest</span><span class="mh-ep-url" title="' + esc(manUrl) + '">' + esc(manUrl) + '</span><button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(manUrl) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>';
  if(nonLoopback || s.publicBaseUrl){
    var localEp = 'http://127.0.0.1:8787/_board/mcp' + mhQuerySuffix();
    right += '<div class="mh-ep-row"><span class="mh-ep-lbl">' + esc(mhT('本机直连', 'Local Loopback')) + '</span><span class="mh-ep-url" title="' + esc(localEp) + '">' + esc(localEp) + '</span><button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(localEp) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>';
  }
  right += '</div></div></div>';

  if(isOp && d.oauth && d.oauth.clientId){
    var secVal = d.oauth.clientSecret || '';
    var masked = secVal ? (secVal.slice(0, 8) + '••••••••••••') : '';
    right += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">OAuth 2.1 (RFC 9728 / 8414)</h3><span class="mh-badge ok">PKCE S256</span></div><div class="card-body"><div class="mh-endpoints">' +
      '<div class="mh-ep-row"><span class="mh-ep-lbl">Client ID</span><span class="mh-ep-url" title="' + esc(d.oauth.clientId) + '">' + esc(d.oauth.clientId) + '</span><button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(d.oauth.clientId) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>' +
      '<div class="mh-ep-row"><span class="mh-ep-lbl">Client Secret</span><span class="mh-ep-url">' + esc(mhState.oauthVisible ? secVal : masked) + '</span>' +
      '<button class="btn sm" type="button" data-mh-act="toggle-oauth-vis">' + esc(mhState.oauthVisible ? mhT('隐藏', 'Hide') : mhT('显示', 'Show')) + '</button>' +
      '<button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(secVal) + '">' + esc(mhT('复制', 'Copy')) + '</button>' +
      (mhState.confirmRotate
        ? '<button class="btn sm primary" type="button" data-mh-act="rotate-oauth-confirm">' + esc(mhT('确认重置', 'Confirm')) + '</button><button class="btn sm" type="button" data-mh-act="rotate-oauth-cancel">' + esc(mhT('取消', 'Cancel')) + '</button>'
        : '<button class="btn sm" type="button" data-mh-act="rotate-oauth-ask">' + esc(mhT('重置', 'Rotate')) + '</button>') +
      '</div></div></div></div>';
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
    right += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('远程开发就绪度', 'Remote Dev Readiness')) + '</h3>' +
      '<span class="mh-badge ' + (allReady ? 'ok' : 'warn') + '">' + readyCount + '/5 · ' + esc(allReady ? mhT('全部就绪', 'Ready') : mhT('待配置', 'Setup Needed')) + '</span></div><div class="card-body">' +
      '<div class="mh-ready-meter-row"><div class="mh-ready-meter"><i style="width:' + readyPct + '%"></i></div><span class="mh-kpi-sub">' + readyCount + '/5</span></div>' +
      '<div class="mh-ready-list">';
    checks.forEach(function(c){
      right += '<div class="mh-ready-item"><span class="mh-ready-lead"><span class="mh-ready-ico ' + (c.ok ? 'ok' : 'todo') + '">' + (c.ok ? mhIcon('check') : '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="9" cy="9" r="5"/></svg>') + '</span><span>' + esc(c.label) + '</span></span><span class="mh-badge ' + (c.ok ? 'ok' : 'warn') + '">' + (c.ok ? 'OK' : 'TODO') + '</span></div>';
    });
    right += '</div>' + (!allReady ? '<div style="margin-top:10px"><button class="btn sm primary" type="button" data-mh-act="nav" data-mh-tab="security">' + esc(mhT('前往安全与权限配置 →', 'Configure in Security →')) + '</button></div>' : '') +
      '</div></div>';
  }
  right += '</div>';
  return '<div class="mh-overview-grid">' + left + right + '</div>';
}

function mhRenderSecurity(d){
  var s = d.settings || {};
  var isOp = !!(d.isLocal && d.role === 'operator');
  if(!isOp){
    var sec = d.security || {};
    return '<div class="card"><div class="card-head"><h3 class="card-title">' + esc(mhT('安全策略摘要（只读视图）', 'Security Posture (Read-Only)')) + '</h3></div><div class="card-body">' +
      '<div class="mh-note">' + esc(mhT('修改安全开关、项目可写权限与访问密钥需要本机 operator 权限。', 'Modifying switches, project permissions, and tokens requires a local operator session.')) + '</div>' +
      '<div class="mh-row" style="margin-top:10px">' +
      '<span class="mh-pill">' + esc(mhT('远程限流 RPM: ', 'Rate limit RPM: ')) + esc(String(sec.rateLimitRpm || 120)) + '</span>' +
      '<span class="mh-pill">' + esc(mhT('受保护目录: ', 'Protected: ')) + esc((sec.protectedPaths || []).join(', ')) + '</span>' +
      '</div></div></div>';
  }

  var swList = [
    { key: 'enabled', val: !!s.enabled, warn: false, title: mhT('MCP 服务总开关', 'MCP Master Switch'), desc: mhT('关闭后所有外部 MCP 请求返回 503', 'Disable all /_board/mcp calls immediately') },
    { key: 'allowRemote', val: !!s.allowRemote, warn: false, title: mhT('允许远程访问 (frpc / VPS)', 'Allow Remote Access'), desc: mhT('允许经反向代理的公网请求接入', 'Allow non-loopback requests with remote token') },
    { key: 'allowRemoteWrite', val: !!s.allowRemoteWrite, warn: true, title: mhT('允许远程修改本地文件', 'Allow Remote File Write'), desc: mhT('需配合远程 operator 密钥与项目可写开关', 'Requires remote operator token + writable project') },
    { key: 'allowQueryToken', val: !!s.allowQueryToken, warn: true, title: mhT('允许 URL 参数传密钥 (?token=)', 'Allow Query Token (?token=)'), desc: mhT('仅用于不支持自定义 Header 的网页端', 'Fallback for web clients without header support') }
  ];

  var html = '<div class="mh-grid-2">';
  // Switches + Rate limits
  html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('安全开关与限流防爆破', 'Security & Rate Limits')) + '</h3>' +
    '<span class="mh-badge ' + (s.allowRemoteWrite ? 'warn' : 'ok') + '">' + esc(s.allowRemoteWrite ? mhT('远程可写 ON', 'Remote Write ON') : mhT('远程只读', 'Remote RO')) + '</span></div><div class="card-body"><div class="mh-switches">';
  swList.forEach(function(sw){
    html += '<div class="mh-sw-item"><div><div class="mh-sw-title">' + esc(sw.title) + '</div><div class="mh-sw-desc">' + esc(sw.desc) + '</div></div>' +
      '<button type="button" class="mh-toggle' + (sw.warn ? ' warn' : '') + (sw.val ? ' on' : '') + '" aria-pressed="' + (sw.val ? 'true' : 'false') + '" data-mh-act="toggle-setting" data-mh-key="' + esc(sw.key) + '" data-mh-next="' + (!sw.val ? '1' : '0') + '"></button></div>';
  });
  html += '</div><div class="mh-form-grid" style="margin-top:10px">' +
    '<div class="mh-field"><label for="mh-rate-rpm">' + esc(mhT('远程请求限流 (次/分, 0=不限)', 'Remote Rate Limit (RPM, 0=off)')) + '</label><input id="mh-rate-rpm" type="number" min="0" max="6000" value="' + esc(String(s.rateLimitRpm !== undefined ? s.rateLimitRpm : 120)) + '"></div>' +
    '<div class="mh-field"><label for="mh-rate-fail">' + esc(mhT('远程鉴权失败限流 (次/分)', 'Auth Failure Limit (/min)')) + '</label><input id="mh-rate-fail" type="number" min="0" max="600" value="' + esc(String(s.authFailLimitPerMin !== undefined ? s.authFailLimitPerMin : 30)) + '"></div>' +
    '</div><div class="mh-between" style="margin-top:8px"><button class="btn sm primary" type="button" data-mh-act="save-limits">' + esc(mhT('保存限流设置', 'Save Rate Limits')) + '</button>' +
    '<span class="mh-note">' + esc(mhT('永久受保护: .keys / secrets.local.env / .git / dist / backups', 'Protected: .keys, secrets.local.env, .git, dist, backups')) + '</span></div></div></div>';

  // Network & CORS
  html += '<div class="card"><div class="card-head"><h3 class="card-title">' + esc(mhT('公网域名与 CORS 白名单', 'Tunnel Domain & CORS Policy')) + '</h3></div><div class="card-body"><div class="mh-form-grid">' +
    '<div class="mh-field" style="grid-column:1/-1"><label for="mh-pub-url">' + esc(mhT('公网穿透域名（含 https://）', 'Public Tunnel URL')) + '</label><input id="mh-pub-url" type="url" value="' + esc(s.publicBaseUrl || '') + '" placeholder="https://mcp.yourdomain.com"></div>' +
    '<div class="mh-field" style="grid-column:1/-1"><label for="mh-origins">' + esc(mhT('允许的浏览器 Origin 白名单（逗号分隔，* 放行全部）', 'Allowed Browser Origins')) + '</label><input id="mh-origins" type="text" value="' + esc((s.allowedOrigins || []).join(', ')) + '" placeholder="https://gemini.google.com, https://aistudio.google.com"></div>' +
    '</div><div class="mh-row" style="margin-top:8px">' +
    '<span class="mh-note">' + esc(mhT('快捷添加:', 'Quick add:')) + '</span>' +
    '<button type="button" class="mh-chip" data-mh-act="add-origin" data-mh-val="https://gemini.google.com">+ gemini.google.com</button>' +
    '<button type="button" class="mh-chip" data-mh-act="add-origin" data-mh-val="https://aistudio.google.com">+ aistudio.google.com</button>' +
    '<button type="button" class="mh-chip" data-mh-act="add-origin" data-mh-val="https://claude.ai">+ claude.ai</button>' +
    '<button type="button" class="mh-chip" data-mh-act="add-origin" data-mh-val="https://chatgpt.com">+ chatgpt.com</button>' +
    '</div><div style="margin-top:10px"><button class="btn primary" type="button" data-mh-act="save-network">' + esc(mhT('保存域名与 CORS 设置', 'Save Domain & CORS')) + '</button></div></div></div>';
  html += '</div>';

  // Project Permissions
  var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
  var projs = (d.projects || []).filter(function(p){
    if(gp && p.key !== gp) return false;
    var pq = mhState.projQ.trim().toLowerCase();
    if(!pq) return true;
    return (p.key || '').toLowerCase().indexOf(pq) >= 0 || (p.name || '').toLowerCase().indexOf(pq) >= 0 || (p.root || '').toLowerCase().indexOf(pq) >= 0;
  });
  html += '<div class="card" style="margin-top:12px"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('项目权限矩阵', 'Project Permissions Matrix')) + ' (' + projs.length + ')</h3>' +
    '<input id="mh-proj-q" type="search" value="' + esc(mhState.projQ) + '" placeholder="' + esc(mhT('筛选项目名或路径…', 'Filter projects…')) + '" style="min-width:210px"></div><div class="card-body">';
  if(projs.length){
    html += '<div class="mh-table-wrap"><table><thead><tr><th>' + esc(mhT('项目', 'Project')) + '</th><th>' + esc(mhT('本地路径', 'Root Path')) + '</th><th>' + esc(mhT('允许 MCP 访问', 'MCP Enabled')) + '</th><th>' + esc(mhT('允许编辑写入', 'Writable')) + '</th></tr></thead><tbody>';
    projs.forEach(function(p){
      html += '<tr><td><strong>' + esc(p.name || p.key) + '</strong> <code>' + esc(p.key) + '</code></td><td><code>' + esc(p.root) + '</code></td>' +
        '<td><button type="button" class="mh-toggle' + (p.enabled ? ' on' : '') + '" data-mh-act="toggle-project" data-mh-proj="' + esc(p.key) + '" data-mh-field="enabled" data-mh-next="' + (!p.enabled ? '1' : '0') + '"></button></td>' +
        '<td><button type="button" class="mh-toggle warn' + (p.writable ? ' on' : '') + '"' + (!p.enabled ? ' disabled' : '') + ' data-mh-act="toggle-project" data-mh-proj="' + esc(p.key) + '" data-mh-field="writable" data-mh-next="' + (!p.writable ? '1' : '0') + '"></button></td></tr>';
    });
    html += '</tbody></table></div>';
  }else{
    html += '<div class="mh-note">' + esc(mhT('暂无匹配项目。', 'No matching projects.')) + '</div>';
  }
  html += '</div></div>';

  // Access Tokens
  var toks = (d.tokens || []).filter(function(tk){
    if(!gp) return true;
    var tp = tk.projects || [];
    return !tp.length || tp.indexOf(gp) >= 0;
  });
  var projsForSel = d.projects || [];
  var tokProjLockAttr = gp ? (' disabled data-global-locked="1" title="' + esc(gpLockTitle(gp)) + '"') : '';
  html += '<div class="card" style="margin-top:12px"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('MCP 访问密钥 (ahmcp_*)', 'MCP Access Tokens (ahmcp_*)')) + '</h3>' +
    '<span class="mh-badge">' + esc(mhT('支持项目隔离、远程授权与自动吊销会话', 'Scoped, revocable & auto-evicts sessions')) + '</span></div><div class="card-body">';
  html += '<div class="mh-row">' +
    '<input id="mh-tok-label" type="text" placeholder="' + esc(mhT('密钥备注（如 gemini-web）', 'Token label (e.g. gemini-web)')) + '" style="flex:1 1 170px">' +
    '<select id="mh-tok-role"><option value="viewer">' + esc(mhT('只读 (viewer)', 'Read-only (viewer)')) + '</option><option value="operator">' + esc(mhT('读写 (operator)', 'Read-write (operator)')) + '</option></select>' +
    '<select id="mh-tok-proj"' + tokProjLockAttr + '>' + (gp ? ('<option value="' + esc(gp) + '" selected>' + esc(gp) + '</option>') : ('<option value="">' + esc(mhT('全部已授权项目', 'All projects')) + '</option>'));
  if(!gp) projsForSel.forEach(function(p){ html += '<option value="' + esc(p.key) + '">' + esc(p.key) + '</option>'; });
  html += '</select><select id="mh-tok-exp"><option value="0">' + esc(mhT('永不过期', 'Never expires')) + '</option><option value="7">7d</option><option value="30">30d</option><option value="90">90d</option></select>' +
    '<label class="mh-chk"><input id="mh-tok-remote" type="checkbox" checked> ' + esc(mhT('允许远程', 'Remote')) + '</label>' +
    '<button class="btn primary" type="button" data-mh-act="create-token">' + esc(mhT('生成密钥', 'Generate Token')) + '</button></div>';

  if(mhState.newToken){
    html += '<div class="mh-secret-box"><div class="mh-between"><span class="mh-kpi-lbl">' + esc(mhT('新密钥明文（仅展示这一次，请立即复制保存）：', 'New token plaintext (shown once, copy now):')) + '</span>' +
      '<button class="btn sm" type="button" data-mh-act="dismiss-token">' + esc(mhT('关闭提示', 'Dismiss')) + '</button></div>' +
      '<div class="mh-secret-val">' + esc(mhState.newToken) + '</div><div class="mh-row">' +
      '<button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(mhState.newToken) + '">' + esc(mhT('复制密钥', 'Copy Token')) + '</button>' +
      '<button class="btn sm primary" type="button" data-mh-act="use-token-connect">' + esc(mhT('填入接入配置 →', 'Use in Connect Studio →')) + '</button>' +
      '</div></div>';
  }

  if(toks.length){
    html += '<div class="mh-table-wrap" style="margin-top:10px"><table><thead><tr><th>' + esc(mhT('前缀', 'Prefix')) + '</th><th>' + esc(mhT('备注', 'Label')) + '</th><th>' + esc(mhT('角色', 'Role')) + '</th><th>' + esc(mhT('绑定项目', 'Projects')) + '</th><th>' + esc(mhT('远程', 'Remote')) + '</th><th>' + esc(mhT('过期', 'Expires')) + '</th><th>' + esc(mhT('次数', 'Uses')) + '</th><th></th></tr></thead><tbody>';
    toks.forEach(function(tk){
      var curProj = (tk.projects && tk.projects.length) ? tk.projects[0] : '';
      var isEditing = mhState.editingTokenId === tk.id;
      var isRevoking = mhState.confirmRevokeId === tk.id;
      html += '<tr><td><code>' + esc(tk.prefix) + '…</code></td><td><strong>' + esc(tk.label) + '</strong></td>' +
        '<td><span class="mh-badge ' + (tk.role === 'operator' ? 'warn' : 'ok') + '">' + esc(tk.role) + '</span></td>' +
        '<td><code>' + esc(curProj || mhT('全部', 'All')) + '</code></td>' +
        '<td><span class="mh-badge ' + (tk.allowRemote ? 'ok' : '') + '">' + (tk.allowRemote ? 'YES' : 'LOCAL') + '</span></td>' +
        '<td>' + esc(tk.expiresAt || mhT('永久', 'Never')) + '</td><td>' + (tk.uses || 0) + '</td>' +
        '<td class="mh-row" style="flex-wrap:nowrap">' +
        '<button class="btn sm" type="button" data-mh-act="' + (isEditing ? 'edit-token-cancel' : 'edit-token') + '" data-mh-id="' + esc(tk.id) + '">' + esc(isEditing ? mhT('收起', 'Close') : mhT('编辑', 'Edit')) + '</button>' +
        (isRevoking
          ? '<button class="btn sm primary" type="button" data-mh-act="revoke-token-confirm" data-mh-id="' + esc(tk.id) + '">' + esc(mhT('确认吊销', 'Confirm')) + '</button><button class="btn sm" type="button" data-mh-act="revoke-token-cancel">' + esc(mhT('取消', 'Cancel')) + '</button>'
          : '<button class="btn sm" type="button" data-mh-act="revoke-token-ask" data-mh-id="' + esc(tk.id) + '">' + esc(mhT('吊销', 'Revoke')) + '</button>') +
        '</td></tr>';
      if(isEditing){
        var projOpts = '<option value="">' + esc(mhT('全部', 'All')) + '</option>';
        projsForSel.forEach(function(p){ projOpts += '<option value="' + esc(p.key) + '"' + (curProj === p.key ? ' selected' : '') + '>' + esc(p.key) + '</option>'; });
        html += '<tr class="mh-edit-row"><td colspan="8"><div class="mh-row">' +
          '<input id="mh-tk-lbl-' + esc(tk.id) + '" type="text" value="' + esc(tk.label) + '" style="width:150px">' +
          '<select id="mh-tk-role-' + esc(tk.id) + '"><option value="viewer"' + (tk.role === 'viewer' ? ' selected' : '') + '>viewer</option><option value="operator"' + (tk.role === 'operator' ? ' selected' : '') + '>operator</option></select>' +
          '<select id="mh-tk-proj-' + esc(tk.id) + '"' + tokProjLockAttr + '>' + (gp ? ('<option value="' + esc(gp) + '" selected>' + esc(gp) + '</option>') : projOpts) + '</select>' +
          '<label class="mh-chk"><input id="mh-tk-rem-' + esc(tk.id) + '" type="checkbox"' + (tk.allowRemote ? ' checked' : '') + '> ' + esc(mhT('允许远程', 'Allow Remote')) + '</label>' +
          '<button class="btn sm primary" type="button" data-mh-act="save-token" data-mh-id="' + esc(tk.id) + '">' + esc(mhT('保存更改', 'Save')) + '</button>' +
          '</div></td></tr>';
      }
    });
    html += '</tbody></table></div>';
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
    listHtml += '<div class="mh-insp-rail-head"><div class="mh-row"><select id="mh-insp-ts" style="flex:1"><option value="all">' + esc(mhT('全部工具集', 'All toolsets')) + '</option>';
    toolsets.forEach(function(ts){ listHtml += '<option value="' + esc(ts) + '"' + (mhState.inspToolset === ts ? ' selected' : '') + '>' + esc(ts) + '</option>'; });
    listHtml += '</select><select id="mh-insp-acc"><option value="all">' + esc(mhT('全部', 'All')) + '</option><option value="read"' + (mhState.inspAccess === 'read' ? ' selected' : '') + '>read</option><option value="write"' + (mhState.inspAccess === 'write' ? ' selected' : '') + '>write</option><option value="destructive"' + (mhState.inspAccess === 'destructive' ? ' selected' : '') + '>destructive</option></select></div></div>';
    listHtml += '<div class="mh-insp-list">';
    filtered.forEach(function(tl){
      var cls = tl.readOnly ? 'ok' : (tl.destructive ? 'err' : 'warn');
      var lbl = tl.readOnly ? 'read' : (tl.destructive ? 'destr' : 'write');
      listHtml += '<button type="button" class="mh-insp-item' + (selTool && selTool.name === tl.name ? ' active' : '') + '" data-mh-act="insp-sel" data-mh-mode="tools" data-mh-id="' + esc(tl.name) + '">' +
        '<div class="mh-between"><span class="mh-insp-name">' + esc(tl.name) + '</span><span class="mh-badge ' + cls + '">' + lbl + '</span></div>' +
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
      detailHtml += '<details class="mh-fold"><summary>Raw JSON Schema</summary><pre class="mh-code">' + esc(JSON.stringify(selTool.inputSchema || {}, null, 2)) + '</pre></details>';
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
    detailHtml += '<div class="mh-resp-box"><div class="mh-between"><div class="mh-row">' +
      '<span class="mh-badge ' + (ir.ok ? 'ok' : 'err') + '">' + (ir.ok ? 'OK' : 'ERROR') + '</span>' +
      '<span class="mh-badge">HTTP ' + ir.status + '</span><span class="mh-badge">' + ir.ms + 'ms</span>' +
      '</div><div class="mh-row">' +
      '<button class="btn sm" type="button" data-mh-act="insp-raw">' + esc(mhState.inspShowRaw ? mhT('查看结果', 'Result View') : mhT('原始 JSON-RPC', 'Raw JSON-RPC')) + '</button>' +
      '<button class="btn sm" type="button" data-mh-act="copy" data-mh-val="' + esc(dispStr) + '">' + esc(mhT('复制', 'Copy')) + '</button>' +
      '</div></div><pre class="mh-code">' + esc(dispStr) + '</pre></div>';
  }

  return '<div class="card"><div class="card-head mh-head"><div class="mh-tabs mh-seg" style="margin:0">' +
    '<button class="mh-tab' + (mode === 'tools' ? ' active' : '') + '" type="button" data-mh-act="insp-mode" data-mh-val="tools">Tools (' + tools.length + ')</button>' +
    '<button class="mh-tab' + (mode === 'resources' ? ' active' : '') + '" type="button" data-mh-act="insp-mode" data-mh-val="resources">Resources (' + resources.length + ')</button>' +
    '<button class="mh-tab' + (mode === 'prompts' ? ' active' : '') + '" type="button" data-mh-act="insp-mode" data-mh-val="prompts">Prompts (' + prompts.length + ')</button>' +
    '</div><input id="mh-insp-q" type="search" value="' + esc(mhState.inspQ) + '" placeholder="' + esc(mhT('搜索能力…', 'Search catalog…')) + '" style="min-width:220px"></div>' +
    '<div class="card-body"><div class="mh-insp-shell"><div class="mh-insp-rail">' + listHtml + '</div><div class="mh-insp-pane">' + (detailHtml || '<div class="mh-note">Select an item</div>') + '</div></div></div></div>';
}

function mhRenderMonitor(d){
  var isOp = !!(d.isLocal && d.role === 'operator');
  var sessions = d.sessions || [];
  var html = '<div class="mh-stack">';

  // Sessions card
  html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('活跃会话管理', 'Active Sessions')) + ' (' + sessions.length + ')</h3>';
  if(isOp){
    html += '<div class="mh-row">' +
      '<button class="btn sm" type="button" data-mh-act="broadcast-tools">' + esc(mhT('广播 tools/list_changed', 'Notify list_changed')) + '</button>' +
      (sessions.length
        ? (mhState.confirmKillAll
            ? '<button class="btn sm primary" type="button" data-mh-act="kill-all-confirm">' + esc(mhT('确认断开全部', 'Confirm Disconnect All')) + '</button><button class="btn sm" type="button" data-mh-act="kill-all-cancel">' + esc(mhT('取消', 'Cancel')) + '</button>'
            : '<button class="btn sm" type="button" data-mh-act="kill-all-ask">' + esc(mhT('断开全部会话', 'Disconnect All')) + '</button>')
        : '') + '</div>';
  }
  html += '</div><div class="card-body mh-table-wrap">';
  if(sessions.length){
    html += '<table><thead><tr><th>ID</th><th>' + esc(mhT('客户端', 'Client')) + '</th><th>' + esc(mhT('协议', 'Proto')) + '</th><th>' + esc(mhT('角色', 'Role')) + '</th><th>Toolsets</th><th>Sub</th><th>' + esc(mhT('调用', 'Calls')) + '</th><th>' + esc(mhT('最近活跃', 'Last Seen')) + '</th>' + (isOp ? '<th></th>' : '') + '</tr></thead><tbody>';
    sessions.forEach(function(ss){
      var tsText = (ss.toolsets && ss.toolsets.length) ? (ss.toolsets.length >= 9 ? 'all' : ss.toolsets.join(',')) : 'all';
      html += '<tr><td><code>' + esc(ss.id) + '</code></td><td>' + esc(ss.client + (ss.clientVersion ? (' ' + ss.clientVersion) : '')) + '</td>' +
        '<td><span class="mh-badge">' + esc(ss.version) + '</span></td>' +
        '<td><span class="mh-badge ' + (ss.role === 'operator' ? 'warn' : 'ok') + '">' + esc(ss.role) + (ss.readonly ? ':ro' : '') + '</span></td>' +
        '<td><code>' + esc(tsText) + '</code></td><td>' + (ss.subscriptions || 0) + '</td><td>' + ss.calls + '</td><td>' + esc(ss.lastSeen || '') + '</td>' +
        (isOp ? '<td><button class="btn sm" type="button" data-mh-act="kill-sess" data-mh-id="' + esc(ss.fullId || ss.id) + '">' + esc(mhT('断开', 'Kill')) + '</button></td>' : '') + '</tr>';
    });
    html += '</tbody></table>';
  }else{
    html += '<div class="mh-note">' + esc(mhT('当前无活跃 MCP 会话。', 'No active MCP sessions.')) + '</div>';
  }
  html += '</div></div>';

  // Recent Calls + By-Tool Leaderboard
  var recent = (d.recent || []).filter(function(r){
    if(mhState.monCallFilter === 'ok' && !r.ok) return false;
    if(mhState.monCallFilter === 'err' && r.ok) return false;
    var cq = mhState.monCallQ.trim().toLowerCase();
    return !cq || (r.tool || '').toLowerCase().indexOf(cq) >= 0 || (r.client || '').toLowerCase().indexOf(cq) >= 0;
  });
  var byTool = (d.metrics && d.metrics.byTool) || {};
  var toolRows = Object.keys(byTool).map(function(k){ return { name: k, calls: byTool[k].calls, errors: byTool[k].errors, avgMs: byTool[k].avgMs, p95Ms: byTool[k].p95Ms || 0, maxMs: byTool[k].maxMs }; })
    .sort(function(a, b){ return b.calls - a.calls; }).slice(0, 20);
  var maxLatency = toolRows.reduce(function(mx, r){ return Math.max(mx, r.maxMs || 1); }, 1);

  html += '<div class="mh-grid-2">';
  html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('最近调用', 'Recent Calls')) + '</h3><div class="mh-row">' +
    '<input id="mh-call-q" type="search" value="' + esc(mhState.monCallQ) + '" placeholder="' + esc(mhT('过滤工具…', 'Filter…')) + '" style="width:120px">' +
    '<select id="mh-call-flt"><option value="all">All</option><option value="ok"' + (mhState.monCallFilter === 'ok' ? ' selected' : '') + '>OK</option><option value="err"' + (mhState.monCallFilter === 'err' ? ' selected' : '') + '>ERR</option></select>' +
    (isOp ? '<button class="btn sm" type="button" data-mh-act="reset-metrics">' + esc(mhT('重置', 'Reset')) + '</button>' : '') +
    '</div></div><div class="card-body mh-table-wrap">';
  if(recent.length){
    html += '<table><thead><tr><th>' + esc(mhT('时间', 'Time')) + '</th><th>' + esc(mhT('工具', 'Tool')) + '</th><th>' + esc(mhT('客户端', 'Client')) + '</th><th>ms</th><th>' + esc(mhT('结果', 'OK')) + '</th></tr></thead><tbody>';
    recent.forEach(function(r){
      html += '<tr><td>' + esc(r.ts) + '</td><td><code>' + esc(r.tool) + '</code></td><td>' + esc(r.client) + '</td><td>' + r.ms + '</td><td><span class="mh-badge ' + (r.ok ? 'ok' : 'err') + '">' + (r.ok ? 'OK' : 'ERR') + '</span></td></tr>';
    });
    html += '</tbody></table>';
  }else{
    html += '<div class="mh-note">' + esc(mhT('暂无调用记录。', 'No calls recorded.')) + '</div>';
  }
  html += '</div></div>';

  html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('工具性能排行', 'Tool Latency Leaderboard')) + '</h3></div><div class="card-body mh-table-wrap">';
  if(toolRows.length){
    html += '<table><thead><tr><th>' + esc(mhT('工具', 'Tool')) + '</th><th>Calls</th><th>Avg</th><th>P95</th><th>Max</th><th></th></tr></thead><tbody>';
    toolRows.forEach(function(tr){
      var pct = Math.min(100, Math.max(4, Math.round((tr.maxMs / maxLatency) * 100)));
      html += '<tr><td><code>' + esc(tr.name) + '</code></td><td>' + tr.calls + (tr.errors ? (' <span class="mh-badge err">' + tr.errors + 'e</span>') : '') + '</td><td>' + tr.avgMs + '</td><td>' + tr.p95Ms + '</td><td>' + tr.maxMs + '</td>' +
        '<td><span class="mh-bar-track"><span class="mh-bar-fill" style="width:' + pct + '%"></span></span></td></tr>';
    });
    html += '</tbody></table>';
  }else{
    html += '<div class="mh-note">' + esc(mhT('暂无统计数据。', 'No tool metrics yet.')) + '</div>';
  }
  html += '</div></div></div>';

  // Audit log (local operator)
  if(isOp){
    var gpMon = typeof gpGetProject === 'function' ? gpGetProject() : '';
    var aq = mhState.auditQ.trim().toLowerCase();
    var audits = (d.audit || []).filter(function(a){
      if(gpMon && a.project && a.project !== gpMon) return false;
      if(mhState.auditScope === 'remote' && a.isLocal) return false;
      if(mhState.auditScope === 'local' && !a.isLocal) return false;
      if(mhState.auditResult === 'ok' && !a.ok) return false;
      if(mhState.auditResult === 'deny' && a.ok) return false;
      if(!aq) return true;
      return (a.tool || '').toLowerCase().indexOf(aq) >= 0 || (a.path || '').toLowerCase().indexOf(aq) >= 0 || (a.clientIp || '').toLowerCase().indexOf(aq) >= 0 || (a.detail || '').toLowerCase().indexOf(aq) >= 0;
    });
    html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('安全与文件操作审计日志', 'Security & File Audit Log')) + ' (' + audits.length + ')</h3><div class="mh-row">' +
      '<input id="mh-aud-q" type="search" value="' + esc(mhState.auditQ) + '" placeholder="' + esc(mhT('搜索 IP / 工具 / 路径…', 'Search audit…')) + '" style="width:160px">' +
      '<select id="mh-aud-scope"><option value="all">' + esc(mhT('全部来源', 'All')) + '</option><option value="remote"' + (mhState.auditScope === 'remote' ? ' selected' : '') + '>' + esc(mhT('仅远程', 'Remote')) + '</option><option value="local"' + (mhState.auditScope === 'local' ? ' selected' : '') + '>' + esc(mhT('仅本机', 'Local')) + '</option></select>' +
      '<select id="mh-aud-res"><option value="all">' + esc(mhT('全部结果', 'All')) + '</option><option value="ok"' + (mhState.auditResult === 'ok' ? ' selected' : '') + '>OK</option><option value="deny"' + (mhState.auditResult === 'deny' ? ' selected' : '') + '>DENY</option></select>' +
      '</div></div><div class="card-body mh-table-wrap">';
    if(audits.length){
      html += '<table><thead><tr><th>' + esc(mhT('时间', 'Time')) + '</th><th>' + esc(mhT('密钥', 'Actor')) + '</th><th>' + esc(mhT('来源 IP / 域名', 'Origin')) + '</th><th>' + esc(mhT('项目', 'Project')) + '</th><th>' + esc(mhT('工具', 'Tool')) + '</th><th>' + esc(mhT('路径', 'Path')) + '</th><th>' + esc(mhT('结果', 'Result')) + '</th></tr></thead><tbody>';
      audits.forEach(function(a){
        var srcDom = a.clientOrigin || a.clientHost || '';
        var srcTxt = (a.clientIp || (a.isLocal ? '127.0.0.1' : '-')) + (srcDom ? (' · ' + srcDom) : '');
        html += '<tr><td>' + esc(a.ts) + '</td><td>' + esc(a.tokenLabel || a.tokenPrefix || '-') + '</td>' +
          '<td><span class="mh-badge ' + (a.isLocal ? '' : 'warn') + '">' + esc(a.isLocal ? mhT('本机', 'Local') : mhT('远程', 'Remote')) + '</span> <code>' + esc(srcTxt) + '</code></td>' +
          '<td><code>' + esc(a.project || '-') + '</code></td><td><code>' + esc(a.tool) + '</code></td><td><code>' + esc(a.path || '.') + '</code></td>' +
          '<td><span class="mh-badge ' + (a.ok ? 'ok' : 'err') + '">' + (a.ok ? 'OK' : 'DENY') + '</span> ' + esc(a.detail || '') + '</td></tr>';
      });
      html += '</tbody></table>';
    }else{
      html += '<div class="mh-note">' + esc(mhT('暂无匹配审计记录。', 'No matching audit records.')) + '</div>';
    }
    html += '</div></div>';
  }
  html += '</div>';
  return html;
}

function mhRenderDiagnostics(){
  var steps = mhState.checkSteps || [];
  var passed = steps.filter(function(s){ return s.ok; }).length;
  var totalMs = steps.reduce(function(acc, s){ return acc + (s.ms || 0); }, 0);
  var html = '<div class="card"><div class="card-head mh-head"><div><h3 class="card-title">' + esc(mhT('多协议端到端合规性自检 (9 项)', 'Multi-Protocol Compliance Self-Check (9 Steps)')) + '</h3>' +
    '<div class="mh-note">' + esc(mhT('覆盖 Manifest、RFC 9728 OAuth 发现、2025-11-25 握手、Capabilities、Completions、Catalog、Tools Call 与 DELETE 会话清理。', 'Verifies Manifest, RFC 9728 OAuth discovery, 2025-11-25 handshake, completions, catalog, structuredContent calls, and DELETE cleanup.')) + '</div></div>' +
    '<button class="btn primary" type="button" data-mh-act="selfcheck"' + (mhState.checking ? ' disabled' : '') + '>' + esc(mhState.checking ? mhT('检测中…', 'Checking…') : mhT('运行全套自检', 'Run 9-Step Check')) + '</button></div><div class="card-body">';
  if(steps.length){
    var maxStepMs = steps.reduce(function(mx, s){ return Math.max(mx, s.ms || 1); }, 1);
    html += '<div class="mh-row" style="margin-bottom:10px"><span class="mh-pill ' + (passed === steps.length ? 'ok' : 'warn') + '">' + passed + '/' + steps.length + ' PASS</span><span class="mh-pill">' + totalMs + 'ms total</span></div>';
    html += '<div class="mh-check-steps">';
    steps.forEach(function(st){
      var pct = Math.min(100, Math.max(4, Math.round(((st.ms || 0) / maxStepMs) * 100)));
      html += '<div class="mh-check-step"><div class="mh-check-lead"><span class="mh-badge ' + (st.ok ? 'ok' : 'err') + '">' + (st.ok ? 'PASS' : 'FAIL') + '</span><span class="mh-check-name">' + esc(st.step) + '</span></div>' +
        '<div class="mh-check-meta"><span class="mh-note">' + esc(st.detail) + '</span><span class="mh-bar-track"><span class="mh-bar-fill" style="width:' + pct + '%"></span></span><span class="mh-kpi-sub">' + st.ms + 'ms</span></div></div>';
    });
    html += '</div>';
  }else{
    html += '<div class="mh-note">' + esc(mhT('点击右上角「运行全套自检」开始实时验证当前网关 MCP 协议栈。', 'Click "Run 9-Step Check" to verify the live gateway MCP protocol stack.')) + '</div>';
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
  bindSearch('mh-aud-q', 'auditQ');

  var bindSel = function(id, key){
    var el = document.getElementById(id);
    if(el) el.addEventListener('change', function(){ mhState[key] = el.value; mhRenderBody(); });
  };
  bindSel('mh-insp-ts', 'inspToolset');
  bindSel('mh-insp-acc', 'inspAccess');
  bindSel('mh-call-flt', 'monCallFilter');
  bindSel('mh-aud-scope', 'auditScope');
  bindSel('mh-aud-res', 'auditResult');

  var jsonEd = document.getElementById('mh-insp-json');
  if(jsonEd) jsonEd.addEventListener('input', function(){ mhState.inspArgsText = jsonEd.value; });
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
      if(v && v.classList.contains('active')) mhRefreshStatus(false);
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
      else if(act === 'copy') copyText(val, mhT('内容', 'Value'));
      else if(act === 'nav'){ mhState.activeTab = btn.getAttribute('data-mh-tab') || 'overview'; mhRenderShell(mhState.data); mhRenderBody(); }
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
    if(mhState.data) mhRenderBody();
  });
}

mhBind();
})();
