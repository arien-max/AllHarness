/* ScopeBaton MCP Hub: Gateway MCP Server console, token manager, client config generator, and self-check. */
(function(){
'use strict';

var mhState = {
  data: null,
  loading: false,
  pollTimer: null,
  clientTab: 'claude-code',
  preset: 'full',
  toolQ: '',
  newToken: '',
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
    sec.innerHTML = '<div id="mh-root" class="mh-wrap"></div>';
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
  var loc = window.location;
  if(mhIsLoopbackHost(loc.hostname)) return loc.origin;
  return loc.origin;
}

function mhQuerySuffix(){
  if(mhState.preset === 'lite') return '?toolsets=lite';
  if(mhState.preset === 'readonly') return '?readonly=1';
  return '';
}

function mhHttpUrl(){
  return mhBaseOrigin() + '/_board/mcp' + mhQuerySuffix();
}

function mhSseUrl(){
  return mhBaseOrigin() + '/_board/mcp/sse' + mhQuerySuffix();
}

function mhTokenPlaceholder(){
  return mhState.newToken || '<YOUR_TOKEN>';
}

function mhConfigSnippets(){
  var url = mhHttpUrl();
  var sse = mhSseUrl();
  var tok = mhTokenPlaceholder();
  var repoRoot = (mhState.data && mhState.data.repoRoot) ? String(mhState.data.repoRoot) : '<WORKSPACE_ROOT>';
  var proxyPath = repoRoot.replace(/\\/g, '/') + '/tools/agent_board/mcp_stdio_proxy.py';

  var jsonServer = {
    type: 'http',
    url: url,
    headers: { Authorization: 'Bearer ' + tok }
  };

  return {
    'claude-code': {
      label: 'Claude Code',
      blocks: [
        {
          title: mhT('CLI 一键添加', 'CLI command'),
          code: 'claude mcp add --transport http scopebaton "' + url + '" --header "Authorization: Bearer ' + tok + '"'
        },
        {
          title: '.mcp.json',
          code: JSON.stringify({ mcpServers: { scopebaton: jsonServer } }, null, 2)
        }
      ]
    },
    'codex': {
      label: 'Codex',
      blocks: [
        {
          title: '~/.codex/config.toml (' + mhT('直接 Header', 'inline header') + ')',
          code: '[mcp_servers.scopebaton]\nurl = "' + url + '"\nhttp_headers = { "Authorization" = "Bearer ' + tok + '" }'
        },
        {
          title: '~/.codex/config.toml (' + mhT('环境变量写法', 'bearer_token_env_var') + ')',
          code: '# export SCOPEBATON_MCP_TOKEN="' + tok + '"\n[mcp_servers.scopebaton]\nurl = "' + url + '"\nbearer_token_env_var = "SCOPEBATON_MCP_TOKEN"'
        }
      ]
    },
    'cursor': {
      label: 'Cursor',
      blocks: [{
        title: '.cursor/mcp.json',
        code: JSON.stringify({ mcpServers: { scopebaton: { url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2)
      }]
    },
    'vscode': {
      label: 'VS Code',
      blocks: [{
        title: '.vscode/mcp.json',
        code: JSON.stringify({ servers: { scopebaton: { type: 'http', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2)
      }]
    },
    'gemini': {
      label: 'Gemini CLI',
      blocks: [{
        title: '~/.gemini/settings.json',
        code: JSON.stringify({ mcpServers: { scopebaton: { httpUrl: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2)
      }]
    },
    'antigravity': {
      label: 'Antigravity',
      blocks: [{
        title: 'mcp_config.json',
        code: JSON.stringify({ mcpServers: { scopebaton: { serverUrl: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2)
      }]
    },
    'windsurf': {
      label: 'Windsurf',
      blocks: [{
        title: 'mcp_config.json',
        code: JSON.stringify({ mcpServers: { scopebaton: { serverUrl: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2)
      }]
    },
    'opencode': {
      label: 'OpenCode',
      blocks: [{
        title: 'opencode.json',
        code: JSON.stringify({ mcp: { scopebaton: { type: 'remote', url: url, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2)
      }]
    },
    'stdio': {
      label: 'Claude Desktop / stdio',
      blocks: [{
        title: mhT('通用 stdio 代理配置', 'Universal stdio proxy'),
        code: JSON.stringify({
          mcpServers: {
            scopebaton: {
              command: 'python',
              args: [proxyPath, '--url', url],
              env: { SCOPEBATON_MCP_TOKEN: tok }
            }
          }
        }, null, 2)
      }]
    },
    'legacy-sse': {
      label: mhT('旧版 SSE', 'Legacy SSE'),
      blocks: [{
        title: 'HTTP+SSE (2024-11-05)',
        code: JSON.stringify({ mcpServers: { scopebaton: { url: sse, headers: { Authorization: 'Bearer ' + tok } } } }, null, 2)
      }]
    }
  };
}

function mhRefreshStatus(){
  if(mhState.loading) return Promise.resolve();
  mhState.loading = true;
  return fetchJson('/_board/mcp/admin/status', { headers: headers() }, 8000)
    .then(function(res){
      mhState.loading = false;
      if(res.ok && res.body){
        mhState.data = res.body;
        var nb = document.getElementById('nb-mcp');
        if(nb) nb.textContent = String((res.body.tools || []).length || 'MCP');
      }
      mhRender();
    })
    .catch(function(){
      mhState.loading = false;
    });
}

function mhCreateToken(){
  var lblEl = document.getElementById('mh-tok-label');
  var roleEl = document.getElementById('mh-tok-role');
  var label = lblEl ? lblEl.value.trim() : '';
  var role = roleEl ? roleEl.value : 'viewer';
  fetchJson('/_board/mcp/admin/tokens', {
    method: 'POST',
    headers: headers({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ label: label, role: role })
  }, 8000).then(function(res){
    if(res.ok && res.body && res.body.ok){
      mhState.newToken = res.body.token || '';
      if(lblEl) lblEl.value = '';
      toast(mhT('MCP 令牌已生成（仅显示这一次）', 'MCP token created (shown once)'));
      mhRefreshStatus();
    }else{
      toast((res.body && res.body.error) || mhT('生成令牌失败', 'Failed to create token'), true);
    }
  });
}

function mhRevokeToken(id){
  fetchJson('/_board/mcp/admin/tokens/revoke', {
    method: 'POST',
    headers: headers({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ id: id })
  }, 8000).then(function(res){
    if(res.ok && res.body && res.body.ok){
      toast(mhT('令牌已吊销', 'Token revoked'));
      mhRefreshStatus();
    }else{
      toast(mhT('吊销失败', 'Revoke failed'), true);
    }
  });
}

function mhRunSelfCheck(){
  if(mhState.checking) return;
  mhState.checking = true;
  mhState.checkSteps = [];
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
        return { ok: r.ok && !body.error, status: r.status, ms: Math.round(performance.now() - t0), body: body };
      });
    });
  }

  rpc('initialize', { protocolVersion: '2025-11-25', capabilities: {}, clientInfo: { name: 'cockpit-selfcheck', version: '1.0' } }, 1)
    .then(function(r1){
      mhState.checkSteps.push({ step: 'initialize', ok: r1.ok, ms: r1.ms, detail: r1.ok ? ('proto ' + (r1.body.result && r1.body.result.protocolVersion)) : 'failed' });
      return rpc('tools/list', {}, 2);
    })
    .then(function(r2){
      var cnt = (r2.body && r2.body.result && r2.body.result.tools) ? r2.body.result.tools.length : 0;
      mhState.checkSteps.push({ step: 'tools/list', ok: r2.ok && cnt > 0, ms: r2.ms, detail: cnt + ' tools' });
      return rpc('tools/call', { name: 'gateway_overview', arguments: {} }, 3);
    })
    .then(function(r3){
      var isErr = r3.body && r3.body.result && r3.body.result.isError;
      mhState.checkSteps.push({ step: 'tools/call gateway_overview', ok: r3.ok && !isErr, ms: r3.ms, detail: isErr ? 'isError' : 'ok' });
      var t0 = performance.now();
      return fetch(url, { method: 'DELETE', headers: headers(sid ? { 'Mcp-Session-Id': sid } : {}) })
        .then(function(r4){
          mhState.checkSteps.push({ step: 'DELETE session', ok: r4.status === 204, ms: Math.round(performance.now() - t0), detail: 'HTTP ' + r4.status });
        });
    })
    .catch(function(err){
      mhState.checkSteps.push({ step: 'error', ok: false, ms: 0, detail: String(err) });
    })
    .finally(function(){
      mhState.checking = false;
      mhRefreshStatus();
    });
}

function mhRender(){
  var root = document.getElementById('mh-root');
  if(!root) return;
  var d = mhState.data;
  if(!d){
    root.innerHTML = '<div class="card"><div class="card-body">' + esc(mhT('正在加载 MCP 服务状态…', 'Loading MCP Server status…')) + '</div></div>';
    return;
  }

  var m = d.metrics || {};
  var total = m.totalCalls || 0;
  var errs = m.errors || 0;
  var errRate = total ? ((errs * 100 / total).toFixed(1) + '%') : '0%';
  var byTool = m.byTool || {};
  var avgTotal = 0, avgN = 0;
  Object.keys(byTool).forEach(function(k){
    if(byTool[k].calls){ avgTotal += byTool[k].avgMs * byTool[k].calls; avgN += byTool[k].calls; }
  });
  var avgMs = avgN ? (avgTotal / avgN).toFixed(1) + 'ms' : '0ms';

  var httpUrl = mhHttpUrl();
  var sseUrl = mhSseUrl();
  var nonLoopback = !mhIsLoopbackHost(window.location.hostname);

  var html = '';
  // 1. Status + Endpoints
  html += '<div class="card"><div class="card-head mh-head"><div><h2 class="card-title">' +
    esc(mhT('ScopeBaton MCP 共享网关', 'ScopeBaton MCP Gateway')) + '</h2>' +
    '<div class="mh-note">' + esc(mhT('通过标准 Streamable HTTP / 旧版 SSE / stdio 代理向外部 Agent 工具开放网关能力', 'Expose gateway capabilities to external harnesses via Streamable HTTP, Legacy SSE, and stdio proxy')) + '</div>' +
    '</div><button class="btn" type="button" data-mh-act="refresh">' + esc(mhT('刷新', 'Refresh')) + '</button></div><div class="card-body">';

  html += '<div class="mh-stats">' +
    '<div class="mh-stat"><div class="mh-stat-lbl">' + esc(mhT('服务状态', 'Status')) + '</div><div class="mh-stat-val"><span class="mh-badge ok">ONLINE</span></div></div>' +
    '<div class="mh-stat"><div class="mh-stat-lbl">' + esc(mhT('活跃会话', 'Sessions')) + '</div><div class="mh-stat-val">' + (d.sessions || []).length + '</div></div>' +
    '<div class="mh-stat"><div class="mh-stat-lbl">' + esc(mhT('累计调用', 'Total Calls')) + '</div><div class="mh-stat-val">' + total + '</div></div>' +
    '<div class="mh-stat"><div class="mh-stat-lbl">' + esc(mhT('错误率', 'Error Rate')) + '</div><div class="mh-stat-val">' + errRate + '</div></div>' +
    '<div class="mh-stat"><div class="mh-stat-lbl">' + esc(mhT('平均耗时', 'Avg Latency')) + '</div><div class="mh-stat-val">' + avgMs + '</div></div>' +
    '</div>';

  html += '<div class="mh-endpoints">' +
    '<div class="mh-ep-row"><span class="mh-ep-lbl">Streamable HTTP</span><span class="mh-ep-url">' + esc(httpUrl) + '</span><button class="btn btn-sm" type="button" data-mh-act="copy" data-mh-val="' + esc(httpUrl) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>' +
    '<div class="mh-ep-row"><span class="mh-ep-lbl">Legacy SSE</span><span class="mh-ep-url">' + esc(sseUrl) + '</span><button class="btn btn-sm" type="button" data-mh-act="copy" data-mh-val="' + esc(sseUrl) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>';
  if(nonLoopback){
    var localEp = 'http://127.0.0.1:8787/_board/mcp' + mhQuerySuffix();
    html += '<div class="mh-ep-row"><span class="mh-ep-lbl">' + esc(mhT('本机直连端点', 'Local Endpoint')) + '</span><span class="mh-ep-url">' + esc(localEp) + '</span><button class="btn btn-sm" type="button" data-mh-act="copy" data-mh-val="' + esc(localEp) + '">' + esc(mhT('复制', 'Copy')) + '</button></div>';
  }
  html += '</div></div></div>';

  // 2. Access Tokens (local operator only)
  if(d.isLocal && d.role === 'operator'){
    var toks = d.tokens || [];
    html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('MCP 访问令牌', 'MCP Access Tokens')) + '</h3>' +
      '<span class="mh-badge">' + esc(mhT('读写令牌仅限本机直连 · 远程请用只读令牌', 'Operator tokens are loopback-only; use viewer remotely')) + '</span></div><div class="card-body">';
    html += '<div class="mh-row">' +
      '<input id="mh-tok-label" type="text" placeholder="' + esc(mhT('令牌备注（如 codex-local）', 'Token label (e.g. codex-local)')) + '" style="flex:1 1 200px">' +
      '<select id="mh-tok-role"><option value="viewer">' + esc(mhT('只读 (viewer)', 'Read-only (viewer)')) + '</option><option value="operator">' + esc(mhT('读写 (operator, 仅本机)', 'Read-write (operator, local only)')) + '</option></select>' +
      '<button class="btn btn-primary" type="button" data-mh-act="create-token">' + esc(mhT('生成令牌', 'Generate Token')) + '</button></div>';
    if(mhState.newToken){
      html += '<div class="mh-secret-box"><div class="mh-stat-lbl">' + esc(mhT('新令牌明文（仅展示这一次，请立即复制保存）：', 'New token plaintext (shown once, copy now):')) + '</div>' +
        '<div class="mh-secret-val">' + esc(mhState.newToken) + '</div>' +
        '<button class="btn btn-sm" type="button" data-mh-act="copy" data-mh-val="' + esc(mhState.newToken) + '">' + esc(mhT('复制令牌', 'Copy Token')) + '</button></div>';
    }
    if(toks.length){
      html += '<div class="mh-table-wrap" style="margin-top:10px"><table><thead><tr><th>' + esc(mhT('前缀', 'Prefix')) + '</th><th>' + esc(mhT('备注', 'Label')) + '</th><th>' + esc(mhT('角色', 'Role')) + '</th><th>' + esc(mhT('创建时间', 'Created')) + '</th><th>' + esc(mhT('最近使用', 'Last Used')) + '</th><th>' + esc(mhT('次数', 'Uses')) + '</th><th></th></tr></thead><tbody>';
      toks.forEach(function(tk){
        html += '<tr><td><code>' + esc(tk.prefix) + '…</code></td><td>' + esc(tk.label) + '</td><td><span class="mh-badge ' + (tk.role === 'operator' ? 'warn' : 'ok') + '">' + esc(tk.role) + '</span></td><td>' + esc(tk.createdAt) + '</td><td>' + esc(tk.lastUsedAt || '-') + '</td><td>' + (tk.uses || 0) + '</td><td><button class="btn btn-sm" type="button" data-mh-act="revoke-token" data-mh-id="' + esc(tk.id) + '">' + esc(mhT('吊销', 'Revoke')) + '</button></td></tr>';
      });
      html += '</tbody></table></div>';
    }
    html += '</div></div>';
  }

  // 3. Client Config Generator + Self-Check
  var snippets = mhConfigSnippets();
  var activeTab = snippets[mhState.clientTab] ? mhState.clientTab : 'claude-code';
  html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('客户端接入配置生成器', 'Client Config Generator')) + '</h3>' +
    '<div class="mh-presets">' +
    '<button class="mh-tab' + (mhState.preset === 'full' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="full">' + esc(mhT('完整模式', 'Full')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'lite' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="lite">' + esc(mhT('精简 (?toolsets=lite)', 'Lite (?toolsets=lite)')) + '</button>' +
    '<button class="mh-tab' + (mhState.preset === 'readonly' ? ' active' : '') + '" type="button" data-mh-act="preset" data-mh-val="readonly">' + esc(mhT('只读 (?readonly=1)', 'Read-only (?readonly=1)')) + '</button>' +
    '</div></div><div class="card-body">';

  html += '<div class="mh-tabs">';
  Object.keys(snippets).forEach(function(key){
    html += '<button class="mh-tab' + (key === activeTab ? ' active' : '') + '" type="button" data-mh-act="tab" data-mh-val="' + esc(key) + '">' + esc(snippets[key].label) + '</button>';
  });
  html += '</div>';

  snippets[activeTab].blocks.forEach(function(blk){
    html += '<div class="mh-code-wrap"><div class="mh-stat-lbl">' + esc(blk.title) + '</div>' +
      '<button class="btn btn-sm mh-copy-btn" type="button" data-mh-act="copy" data-mh-val="' + esc(blk.code) + '">' + esc(mhT('复制', 'Copy')) + '</button>' +
      '<pre class="mh-code">' + esc(blk.code) + '</pre></div>';
  });
  html += '<div class="mh-note">' + esc(mhT('提示：本机开了 HTTP 代理时，请设置 NO_PROXY=127.0.0.1,localhost，避免回环请求被代理拦截。', 'Tip: Set NO_PROXY=127.0.0.1,localhost if a system HTTP proxy is enabled.')) + '</div>';
  html += '</div></div>';

  // 4. One-click Self Check
  html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('一键端到端自检', 'One-Click Self-Check')) + '</h3>' +
    '<button class="btn btn-primary" type="button" data-mh-act="selfcheck"' + (mhState.checking ? ' disabled' : '') + '>' + esc(mhState.checking ? mhT('检测中…', 'Checking…') : mhT('运行自检', 'Run Self-Check')) + '</button></div><div class="card-body">';
  if(mhState.checkSteps.length){
    html += '<div class="mh-check-steps">';
    mhState.checkSteps.forEach(function(s){
      html += '<div class="mh-check-step"><span>' + esc(s.step) + '</span><span><span class="mh-badge ' + (s.ok ? 'ok' : 'err') + '">' + (s.ok ? 'PASS' : 'FAIL') + '</span> ' + esc(s.detail) + ' (' + s.ms + 'ms)</span></div>';
    });
    html += '</div>';
  }else{
    html += '<div class="mh-note">' + esc(mhT('依次验证 initialize → tools/list → gateway_overview → DELETE 会话清理。', 'Verifies initialize -> tools/list -> gateway_overview -> DELETE session cleanup.')) + '</div>';
  }
  html += '</div></div>';

  // 5. Tools Directory
  var allTools = d.tools || [];
  var q = mhState.toolQ.trim().toLowerCase();
  var filtered = allTools.filter(function(tl){
    if(!q) return true;
    return tl.name.toLowerCase().indexOf(q) >= 0 || tl.description.toLowerCase().indexOf(q) >= 0 || tl.toolset.toLowerCase().indexOf(q) >= 0;
  });
  var groups = {};
  filtered.forEach(function(tl){
    if(!groups[tl.toolset]) groups[tl.toolset] = [];
    groups[tl.toolset].push(tl);
  });

  html += '<div class="card"><div class="card-head mh-head"><h3 class="card-title">' + esc(mhT('可用工具目录', 'Tool Catalog')) + ' (' + filtered.length + '/' + allTools.length + ')</h3>' +
    '<input id="mh-tool-q" type="search" value="' + esc(mhState.toolQ) + '" placeholder="' + esc(mhT('搜索工具名或描述…', 'Search tools…')) + '" style="min-width:220px"></div><div class="card-body">';
  Object.keys(groups).forEach(function(gname){
    html += '<div class="mh-tools-group"><div class="mh-tools-title">' + esc(gname) + ' (' + groups[gname].length + ')</div><div class="mh-tool-grid">';
    groups[gname].forEach(function(tl){
      var badges = '<span class="mh-badge ' + (tl.readOnly ? 'ok' : (tl.destructive ? 'err' : 'warn')) + '">' + (tl.readOnly ? 'read' : (tl.destructive ? 'destructive' : 'write')) + '</span>';
      html += '<div class="mh-tool-card"><div class="mh-row" style="justify-content:space-between"><span class="mh-tool-name">' + esc(tl.name) + '</span>' + badges + '</div>' +
        '<div class="mh-tool-desc">' + esc(tl.description) + '</div></div>';
    });
    html += '</div></div>';
  });
  html += '</div></div>';

  // 6. Sessions & Recent Calls
  html += '<div class="mh-grid-2">';
  html += '<div class="card"><div class="card-head"><h3 class="card-title">' + esc(mhT('活跃会话', 'Active Sessions')) + '</h3></div><div class="card-body mh-table-wrap"><table><thead><tr><th>ID</th><th>' + esc(mhT('客户端', 'Client')) + '</th><th>' + esc(mhT('角色', 'Role')) + '</th><th>' + esc(mhT('协议', 'Proto')) + '</th><th>' + esc(mhT('调用', 'Calls')) + '</th></tr></thead><tbody>';
  (d.sessions || []).forEach(function(s){
    html += '<tr><td><code>' + esc(s.id) + '</code></td><td>' + esc(s.client) + '</td><td>' + esc(s.role) + '</td><td>' + esc(s.version) + '</td><td>' + s.calls + '</td></tr>';
  });
  html += '</tbody></table></div></div>';

  html += '<div class="card"><div class="card-head"><h3 class="card-title">' + esc(mhT('最近调用', 'Recent Calls')) + '</h3></div><div class="card-body mh-table-wrap"><table><thead><tr><th>' + esc(mhT('时间', 'Time')) + '</th><th>' + esc(mhT('工具', 'Tool')) + '</th><th>' + esc(mhT('客户端', 'Client')) + '</th><th>' + esc(mhT('耗时', 'ms')) + '</th><th>' + esc(mhT('结果', 'OK')) + '</th></tr></thead><tbody>';
  (d.recent || []).forEach(function(r){
    html += '<tr><td>' + esc(r.ts) + '</td><td><code>' + esc(r.tool) + '</code></td><td>' + esc(r.client) + '</td><td>' + r.ms + '</td><td><span class="mh-badge ' + (r.ok ? 'ok' : 'err') + '">' + (r.ok ? 'OK' : 'ERR') + '</span></td></tr>';
  });
  html += '</tbody></table></div></div>';
  html += '</div>';

  root.innerHTML = html;
  var qInput = document.getElementById('mh-tool-q');
  if(qInput){
    qInput.addEventListener('input', function(){
      mhState.toolQ = qInput.value || '';
      mhRender();
      var el2 = document.getElementById('mh-tool-q');
      if(el2){ el2.focus(); el2.setSelectionRange(el2.value.length, el2.value.length); }
    });
  }
}

function mhStartPolling(){
  mhStopPolling();
  mhRefreshStatus();
  mhState.pollTimer = setInterval(function(){
    if(!document.hidden){
      var v = document.getElementById('view-mcp');
      if(v && v.classList.contains('active')) mhRefreshStatus();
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
      if(act === 'refresh') mhRefreshStatus();
      else if(act === 'copy') copyText(val, mhT('内容', 'Value'));
      else if(act === 'tab'){ mhState.clientTab = val; mhRender(); }
      else if(act === 'preset'){ mhState.preset = val; mhRender(); }
      else if(act === 'create-token') mhCreateToken();
      else if(act === 'revoke-token') mhRevokeToken(btn.getAttribute('data-mh-id') || '');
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
    if(v && v.classList.contains('active')) mhRender();
  });
  langObs.observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] });
}

mhBind();
})();
