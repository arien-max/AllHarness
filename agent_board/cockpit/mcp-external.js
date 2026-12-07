/* AllHarness External MCP Studio (#view-mcp -> external tab) */
(function(){
'use strict';

var mheState = {
  servers: [],
  discovered: [],
  discOpen: false,
  loading: false,
  sniffing: false,
  discovering: false,
  importingIdx: -1,
  probingIds: {},
  probing: false,
  saving: false,
  rawInput: '',
  transport: 'auto',
  name: '',
  timeoutSec: 30,
  autoAttach: true,
  allowWrite: true,
  authMode: 'kv', // 'kv' | 'json'
  kvRows: [],     // [{ key, value, reveal }]
  kvText: '{}',
  kvJsonError: '',
  preview: null,
  previewError: '',
  editingId: '',
  confirmDelId: '',
  toolQueryBySrv: {},
  toolExpandedBySrv: {},
  callTarget: null, // { serverId, tool, schema, desc, argsText, running, respText, isError, latencyMs }
  federationSummary: null,
  localAgents: [],
  healingIds: {},
  exposingIds: {},
  fedCfgOpenBySrv: {},
  agentTestTarget: null, // { id, name, prompt, running, respText, isError, latencyMs }
  agentPage: 1,
  agentPageSize: 9,
  agentFilter: 'all', // 'all' | 'ready' | 'exposed' | 'missing'
  agentQuery: '',
  agentBusyIds: {},
  agentBatchBusy: false,
  agentCfgOpenById: {},
  agentErrMsg: '',
  batchBusy: false,
  statusMsg: '',
  errMsg: ''
};

function t(zh, en){
  return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh;
}

function h(v){
  return typeof esc === 'function' ? esc(String(v == null ? '' : v)) : String(v == null ? '' : v)
    .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}

function reportActionErr(res, fallbackZh, fallbackEn){
  var msg = (res && res.body && res.body.error)
    || (res && res.status ? ('HTTP ' + res.status + ' ' + t(fallbackZh, fallbackEn)) : t(fallbackZh, fallbackEn));
  mheState.errMsg = msg;
  mheState.statusMsg = '';
  if(typeof toast === 'function') toast(msg, 'err');
  return msg;
}

function mheIcon(name){
  var p = {
    plug: '<path d="M7 2.5v3.5M11 2.5v3.5M5 6h8v2.5a4 4 0 0 1-8 0zM9 12.5v3"/>',
    radar: '<circle cx="9" cy="9" r="6"/><circle cx="9" cy="9" r="2.6"/><path d="M9 9l4.2-4.2"/>',
    refresh: '<path d="M14.6 5.4A6.4 6.4 0 1 0 15.4 9"/><path d="M15 3.2v3h-3"/>',
    compass: '<circle cx="9" cy="9" r="6.3"/><polygon points="11.8 6.2 10.2 10.2 6.2 11.8 7.8 7.8 11.8 6.2"/>',
    bolt: '<path d="M10 2.4 4.4 10h4.2l-.6 5.6 5.6-7.6H9.4z"/>',
    plus: '<path d="M9 3.6v10.8M3.6 9h10.8"/>',
    trash: '<path d="M3.6 5h10.8M7 5V3.5h4V5M5.2 5l.7 9.5h6.2l.7-9.5"/>',
    edit: '<path d="M11.8 3.2 14.8 6.2 6.5 14.5H3.5v-3z"/>',
    copy: '<rect x="6" y="6" width="8.5" height="9" rx="1.6"/><path d="M4.5 11.5H4a1.5 1.5 0 0 1-1.5-1.5V4A1.5 1.5 0 0 1 4 2.5h6A1.5 1.5 0 0 1 11.5 4v.5"/>',
    play: '<path d="M6.2 4.6v8.8l7-4.4z"/>',
    key: '<circle cx="6.2" cy="9" r="2.7"/><path d="M8.9 9h6.6M13 9v2.2M15 9v1.5"/>',
    code: '<path d="m6 6.5-3 2.5 3 2.5M12 6.5l3 2.5-3 2.5M10 4.5l-2 9"/>',
    list: '<path d="M6 5h9M6 9h9M6 13h9M3 5h.5M3 9h.5M3 13h.5"/>',
    eye: '<path d="M2.2 9s2.5-4.4 6.8-4.4S15.8 9 15.8 9s-2.5 4.4-6.8 4.4S2.2 9 2.2 9z"/><circle cx="9" cy="9" r="1.9"/>',
    eyeOff: '<path d="M3 3l12 12M7.6 5.2A7 7 0 0 1 15.8 9s-.9 1.6-2.4 2.8M11.2 12.8A7 7 0 0 1 2.2 9s1.1-2 3-3.2"/>',
    wrench: '<path d="M11.8 3.6a3.5 3.5 0 0 0-4.4 4.4L3.2 12.2a1.4 1.4 0 0 0 2 2L9.4 10a3.5 3.5 0 0 0 4.4-4.4l-2 2-1.8-.4-.4-1.8z"/>',
    check: '<path d="m4.2 9.2 3.1 3.1 6.5-6.6"/>',
    close: '<path d="M4.5 4.5 13.5 13.5M13.5 4.5 4.5 13.5"/>',
    builtin: '<rect x="3" y="3" width="5" height="5" rx="1.2"/><rect x="10" y="3" width="5" height="5" rx="1.2"/><rect x="6.5" y="10" width="5" height="5" rx="1.2"/><path d="M5.5 8v1.2h7V8M9 9.2V10"/>',
    http: '<circle cx="9" cy="9" r="6.2"/><path d="M2.8 9h12.4M9 2.8a9 9 0 0 1 0 12.4M9 2.8a9 9 0 0 0 0 12.4"/>',
    sse: '<circle cx="9" cy="12.8" r="1.3"/><path d="M5.6 10.2a4.8 4.8 0 0 1 6.8 0M3.2 7.6a8.2 8.2 0 0 1 11.6 0"/>',
    ws: '<path d="M4.5 6.5h9l-2.5-2.5M13.5 11.5h-9l2.5 2.5"/>',
    stdio: '<rect x="2.8" y="3.5" width="12.4" height="11" rx="2"/><path d="m5.5 7.2 2.2 1.8-2.2 1.8M9 11h3.5"/>'
  }[name] || '<circle cx="9" cy="9" r="3"/>';
  return '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + p + '</svg>';
}

function icoSpan(name, spin){
  return '<span class="mhe-btn-ico' + (spin ? ' mhe-spin' : '') + '">' + mheIcon(name) + '</span>';
}

function apiHdrs(extra){
  if(typeof headers === 'function') return headers(extra || {});
  var out = Object.assign({}, extra || {});
  try{ if(typeof state !== 'undefined' && state && state.token) out['X-Maintenance-Key'] = state.token; }catch(e){}
  return out;
}

function emitServersChanged(servers, body){
  mheState.servers = Array.isArray(servers) ? servers : [];
  if(body && body.federationSummary) mheState.federationSummary = body.federationSummary;
  if(body && Array.isArray(body.localAgents)) mheState.localAgents = body.localAgents;
  try{
    window.dispatchEvent(new CustomEvent('cockpit:mcpserverschange', { detail: { servers: mheState.servers, federationSummary: mheState.federationSummary } }));
  }catch(e){}
}

function loadServers(){
  mheState.loading = true;
  return fetchJson('/_board/mcp/admin/external/servers', { headers: apiHdrs() }, 10000).then(function(res){
    mheState.loading = false;
    if(res && res.ok && res.body && res.body.ok){
      emitServersChanged(res.body.servers || [], res.body);
    }
    return mheState.servers;
  }).catch(function(){
    mheState.loading = false;
    return mheState.servers;
  });
}

function kvRowsToObject(rows){
  var obj = {};
  (rows || []).forEach(function(r){
    var k = String((r && r.key) || '').trim();
    if(k) obj[k] = String((r && r.value) != null ? r.value : '');
  });
  return obj;
}

function objectToKvRows(obj){
  if(!obj || typeof obj !== 'object' || Array.isArray(obj)) return [];
  return Object.keys(obj).map(function(k){
    return { key: String(k), value: String(obj[k] != null ? obj[k] : ''), reveal: false };
  });
}

function syncJsonFromKvRows(){
  mheState.kvText = JSON.stringify(kvRowsToObject(mheState.kvRows), null, 2);
  mheState.kvJsonError = '';
}

function syncKvRowsFromJson(){
  var raw = String(mheState.kvText || '').trim();
  if(!raw){
    mheState.kvRows = [];
    mheState.kvJsonError = '';
    return true;
  }
  try{
    var obj = JSON.parse(raw);
    if(!obj || typeof obj !== 'object' || Array.isArray(obj)){
      mheState.kvJsonError = t('必须是 JSON 对象（例如 {"Authorization":"Bearer ..."}）', 'Must be a JSON object');
      return false;
    }
    mheState.kvRows = objectToKvRows(obj);
    mheState.kvJsonError = '';
    return true;
  }catch(e){
    mheState.kvJsonError = t('JSON 语法有误: ' + (e.message || ''), 'Invalid JSON');
    return false;
  }
}

function activeKvObject(){
  if(mheState.authMode === 'json'){
    var raw = String(mheState.kvText || '').trim();
    if(!raw) return {};
    var obj = JSON.parse(raw);
    if(!obj || typeof obj !== 'object' || Array.isArray(obj)) throw new Error(t('Headers/Env 必须为 JSON 对象', 'Headers/Env must be a JSON object'));
    return obj;
  }
  return kvRowsToObject(mheState.kvRows);
}

function templateFromSchema(schema){
  var props = (schema && schema.properties && typeof schema.properties === 'object') ? schema.properties : {};
  var req = Array.isArray(schema && schema.required) ? schema.required : [];
  var out = {};
  Object.keys(props).forEach(function(k){
    var p = props[k] || {};
    var isReq = req.indexOf(k) >= 0;
    if(!isReq && Object.keys(props).length > 6) return;
    if(p.default !== undefined) out[k] = p.default;
    else if(Array.isArray(p.enum) && p.enum.length) out[k] = p.enum[0];
    else if(p.type === 'integer' || p.type === 'number') out[k] = 0;
    else if(p.type === 'boolean') out[k] = false;
    else if(p.type === 'array') out[k] = [];
    else if(p.type === 'object') out[k] = {};
    else out[k] = '';
  });
  return JSON.stringify(out, null, 2);
}

function buildAdaptPayload(saveNow){
  var kv = activeKvObject();
  var tr = mheState.transport || 'auto';
  var payload = {
    rawInput: String(mheState.rawInput || '').trim(),
    transport: tr,
    name: String(mheState.name || '').trim(),
    timeoutSec: Number(mheState.timeoutSec || 30) || 30,
    autoAttach: !!mheState.autoAttach,
    allowWrite: !!mheState.allowWrite,
    probe: true,
    save: !!saveNow
  };
  if(Object.keys(kv).length){
    if(tr === 'stdio') payload.env = kv;
    else payload.headers = kv;
  }
  return payload;
}

function runAdapt(saveNow){
  mheState.errMsg = '';
  mheState.statusMsg = '';
  mheState.previewError = '';
  var payload;
  try{
    payload = buildAdaptPayload(saveNow);
  }catch(e){
    mheState.errMsg = e.message || String(e);
    rerender();
    return;
  }
  if(!payload.rawInput && !payload.name){
    mheState.errMsg = t('请先粘贴 MCP 地址、启动命令、CLI 添加命令或 JSON/TOML 配置', 'Paste an MCP URL, command, CLI add command, or JSON/TOML config first');
    rerender();
    return;
  }
  mheState.probing = true;
  rerender();
  fetchJson('/_board/mcp/admin/external/adapt', {
    method: 'POST',
    headers: apiHdrs({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload)
  }, 35000).then(function(res){
    mheState.probing = false;
    if(!res || !res.ok || !res.body || !res.body.ok){
      mheState.errMsg = (res && res.body && res.body.error) || t('自动适配失败', 'Auto-adapt failed');
      rerender();
      return;
    }
    var cands = res.body.candidates || [];
    mheState.preview = cands[0] || null;
    if(res.body.servers) emitServersChanged(res.body.servers, res.body);
    if(saveNow && (res.body.saved || []).length){
      mheState.statusMsg = t('已自动适配并添加 ' + res.body.saved.length + ' 个 MCP 服务器', 'Adapted & added ' + res.body.saved.length + ' MCP server(s)');
      if(typeof toast === 'function') toast(mheState.statusMsg);
      resetForm();
    } else if(mheState.preview && !mheState.preview.ok){
      mheState.previewError = mheState.preview.error || t('探测未连通，可检查参数或强制保存', 'Probe failed');
    }
    rerender();
  }).catch(function(err){
    mheState.probing = false;
    mheState.errMsg = (err && err.message) || t('请求超时或网络异常', 'Request failed');
    rerender();
  });
}

function resetForm(){
  mheState.rawInput = '';
  mheState.name = '';
  mheState.transport = 'auto';
  mheState.timeoutSec = 30;
  mheState.kvRows = [];
  mheState.kvText = '{}';
  mheState.kvJsonError = '';
  mheState.editingId = '';
}

function saveCandidateDirectly(cand){
  mheState.saving = true;
  mheState.errMsg = '';
  rerender();
  var payload = Object.assign({}, cand, {
    id: mheState.editingId || '',
    autoAttach: !!mheState.autoAttach,
    allowWrite: !!mheState.allowWrite,
    timeoutSec: Number(mheState.timeoutSec || 30) || 30
  });
  fetchJson('/_board/mcp/admin/external/save', {
    method: 'POST',
    headers: apiHdrs({ 'Content-Type': 'application/json' }),
    body: JSON.stringify(payload)
  }, 25000).then(function(res){
    mheState.saving = false;
    if(!res || !res.ok || !res.body || !res.body.ok){
      mheState.errMsg = (res && res.body && res.body.error) || t('保存失败', 'Save failed');
      rerender();
      return;
    }
    emitServersChanged(res.body.servers || [], res.body);
    mheState.statusMsg = t('已添加 MCP：' + ((res.body.server && res.body.server.name) || ''), 'Added MCP: ' + ((res.body.server && res.body.server.name) || ''));
    if(typeof toast === 'function') toast(mheState.statusMsg);
    mheState.preview = null;
    resetForm();
    rerender();
  }).catch(function(err){
    mheState.saving = false;
    mheState.errMsg = (err && err.message) || t('保存失败', 'Save failed');
    rerender();
  });
}

function discoverLocal(){
  mheState.errMsg = '';
  mheState.discovering = true;
  rerender();
  fetchJson('/_board/mcp/admin/external/discover', { headers: apiHdrs() }, 10000).then(function(res){
    mheState.discovering = false;
    if(res && res.ok && res.body && res.body.ok){
      mheState.discovered = res.body.discovered || [];
      if(res.body.servers) emitServersChanged(res.body.servers, res.body);
      mheState.discOpen = true;
      rerender();
    }else{
      mheState.errMsg = (res && res.body && res.body.error) || t('发现本机配置失败', 'Discover failed');
      rerender();
    }
  }).catch(function(err){
    mheState.discovering = false;
    mheState.errMsg = (err && err.message) || t('发现本机配置失败', 'Discover failed');
    rerender();
  });
}

function sniffAndImportAll(){
  mheState.errMsg = '';
  mheState.statusMsg = '';
  mheState.sniffing = true;
  rerender();
  fetchJson('/_board/mcp/admin/external/sniff-and-import', {
    method: 'POST',
    headers: apiHdrs({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ probe: true, updateExisting: true, timeoutSec: 10 })
  }, 45000).then(function(res){
    mheState.sniffing = false;
    if(!res || !res.ok || !res.body || !res.body.ok){
      mheState.errMsg = (res && res.body && res.body.error) || t('一键嗅探接入失败', 'Sniff & import failed');
      rerender();
      return;
    }
    var b = res.body;
    if(b.servers) emitServersChanged(b.servers, b);
    var impN = (b.imported || []).length;
    var updN = (b.updated || []).length;
    var okProbes = (b.probes || []).filter(function(x){ return x && x.ok; }).length;
    mheState.statusMsg = t(
      '嗅探完成：发现 ' + (b.discoveredCount || 0) + ' 个本机配置（新增 ' + impN + '、同步密钥 ' + updN + '，' + okProbes + '/' + (b.probes || []).length + ' 连通在线）',
      'Sniff complete: ' + (b.discoveredCount || 0) + ' found (' + impN + ' added, ' + updN + ' updated, ' + okProbes + '/' + (b.probes || []).length + ' online)'
    );
    if(typeof toast === 'function') toast(mheState.statusMsg);
    if(mheState.discOpen) discoverLocal();
    else rerender();
  }).catch(function(err){
    mheState.sniffing = false;
    mheState.errMsg = (err && err.message) || t('一键嗅探超时或失败', 'Sniff failed');
    rerender();
  });
}

function importDiscovered(items, idx){
  mheState.importingIdx = typeof idx === 'number' ? idx : -2;
  rerender();
  fetchJson('/_board/mcp/admin/external/import', {
    method: 'POST',
    headers: apiHdrs({ 'Content-Type': 'application/json' }),
    body: JSON.stringify({ items: items, probe: items.length === 1 })
  }, 25000).then(function(res){
    mheState.importingIdx = -1;
    if(res && res.ok && res.body && res.body.ok){
      emitServersChanged(res.body.servers || [], res.body);
      var n = (res.body.imported || []).length;
      mheState.statusMsg = t('已导入并读取密钥 ' + n + ' 个 MCP 服务器', 'Imported ' + n + ' MCP server(s) with credentials');
      if(typeof toast === 'function') toast(mheState.statusMsg);
      discoverLocal();
    }else{
      mheState.errMsg = (res && res.body && res.body.error) || t('导入失败', 'Import failed');
      rerender();
    }
  }).catch(function(err){
    mheState.importingIdx = -1;
    mheState.errMsg = (err && err.message) || t('导入失败', 'Import failed');
    rerender();
  });
}

function renderAuthSection(){
  var isStd = mheState.transport === 'stdio';
  var title = isStd ? t('环境变量 (Env)', 'Environment Variables (Env)') : t('授权与请求头 (Headers)', 'Auth & Request Headers');
  var count = mheState.authMode === 'kv'
    ? mheState.kvRows.filter(function(r){ return String(r.key || '').trim(); }).length
    : Object.keys((function(){ try{ return JSON.parse(mheState.kvText || '{}'); }catch(e){ return {}; } })()).length;

  var bodyHtml = '';
  if(mheState.authMode === 'kv'){
    var presets = isStd
      ? '<button type="button" class="mhe-preset-btn" data-mhe-act="kv-add" data-k="API_KEY" data-v="">' + mheIcon('plus') + '<span>API_KEY</span></button>'
        + '<button type="button" class="mhe-preset-btn" data-mhe-act="kv-add" data-k="" data-v="">' + mheIcon('plus') + '<span>' + h(t('添加键值对', 'Add Variable')) + '</span></button>'
      : '<button type="button" class="mhe-preset-btn" data-mhe-act="kv-add" data-k="Authorization" data-v="Bearer ">' + mheIcon('plus') + '<span>Bearer Token</span></button>'
        + '<button type="button" class="mhe-preset-btn" data-mhe-act="kv-add" data-k="X-API-Key" data-v="">' + mheIcon('plus') + '<span>API Key</span></button>'
        + '<button type="button" class="mhe-preset-btn" data-mhe-act="kv-add" data-k="Authorization" data-v="Basic ">' + mheIcon('plus') + '<span>Basic Auth</span></button>'
        + '<button type="button" class="mhe-preset-btn" data-mhe-act="kv-add" data-k="" data-v="">' + mheIcon('plus') + '<span>' + h(t('自定义行', 'Custom Row')) + '</span></button>';

    var rowsHtml = mheState.kvRows.length
      ? '<div class="mhe-kv-list">' + mheState.kvRows.map(function(row, idx){
          var maskedOrSecret = /token|secret|key|auth|pass|bearer|cookie|credential/i.test(row.key || '') || /••••/.test(row.value || '');
          var inputType = (maskedOrSecret && !row.reveal) ? 'password' : 'text';
          return '<div class="mhe-kv-row">'
            + '<input type="text" class="mhe-kv-input" data-mhe-kv-k="' + idx + '" value="' + h(row.key) + '" placeholder="' + h(isStd ? 'ENV_NAME' : 'Header Name (e.g. Authorization)') + '">'
            + '<div class="mhe-kv-val-wrap">'
            + '<input type="' + inputType + '" class="mhe-kv-input" data-mhe-kv-v="' + idx + '" value="' + h(row.value) + '" placeholder="' + h(isStd ? 'value' : 'Bearer <token>') + '">'
            + '<button type="button" class="mhe-eye-btn" data-mhe-act="kv-eye" data-idx="' + idx + '" title="' + h(t('显示/隐藏', 'Toggle visibility')) + '">' + mheIcon(row.reveal ? 'eyeOff' : 'eye') + '</button>'
            + '</div>'
            + '<button type="button" class="btn sm mhe-kv-del" data-mhe-act="kv-del" data-idx="' + idx + '" title="' + h(t('删除此行', 'Remove row')) + '">' + mheIcon('trash') + '</button>'
            + '</div>';
        }).join('') + '</div>'
      : '<div class="mhe-kv-empty"><span>' + h(isStd ? t('尚未添加环境变量，点击上方按钮快捷添加或切换 JSON 模式。', 'No environment variables yet.') : t('无需鉴权可留空；如需 Token/API Key，点击上方预设快捷添加或切换 JSON 编辑。', 'Optional — click a preset above to add Bearer Token / API Key, or switch to JSON.')) + '</span></div>';

    bodyHtml = '<div class="mhe-kv-presets">' + presets + '</div>' + rowsHtml;
  } else {
    bodyHtml = '<div class="mhe-json-toolbar">'
      + '<span class="mh-badge ' + (mheState.kvJsonError ? 'err' : 'ok') + '">' + h(mheState.kvJsonError || t('JSON 格式合法', 'Valid JSON')) + '</span>'
      + '<button type="button" class="btn sm" data-mhe-act="kv-format">' + icoSpan('code') + '<span>' + h(t('格式化 JSON', 'Format JSON')) + '</span></button>'
      + '</div>'
      + '<textarea id="mhe-kv-json" class="mhe-raw-input" style="min-height:82px" placeholder=\'{"Authorization":"Bearer ..."}\'>' + h(mheState.kvText) + '</textarea>';
  }

  return '<div class="mhe-auth-box">'
    + '<div class="mhe-auth-head">'
    + '<div class="mhe-auth-title">' + mheIcon('key') + '<span>' + h(title) + '</span>'
    + '<span class="mh-count">' + count + '</span>'
    + '<span class="mhe-sec-tag">' + h(t('0600 加密落盘', '0600 Encrypted')) + '</span></div>'
    + '<div class="mh-seg">'
    + '<button type="button" class="mh-tab' + (mheState.authMode === 'kv' ? ' active' : '') + '" data-mhe-act="auth-mode" data-mode="kv">' + icoSpan('list') + '<span>' + h(t('键值对', 'Key-Value')) + '</span></button>'
    + '<button type="button" class="mh-tab' + (mheState.authMode === 'json' ? ' active' : '') + '" data-mhe-act="auth-mode" data-mode="json">' + icoSpan('code') + '<span>JSON</span></button>'
    + '</div></div>'
    + bodyHtml
    + '</div>';
}

function renderPreviewBox(){
  var p = mheState.preview;
  if(!p) return '';
  var c = p.candidate || {};
  var ok = !!p.ok;
  var trBadge = String(c.transport || 'http').toUpperCase() + (c.protocolVersion ? (' · ' + c.protocolVersion) : '');
  var ep = c.transport === 'stdio' ? (c.command + ' ' + (c.args || []).join(' ')) : (c.url || '');
  var steps = (p.adaptSteps || []).map(function(s){ return '<li>' + h(s) + '</li>'; }).join('');
  var toolsHtml = (p.tools && p.tools.length)
    ? '<div class="mhe-tools-grid">' + p.tools.slice(0, 12).map(function(tl){
        return '<div class="mhe-tool-card"><div class="mhe-tool-name"><i class="mhe-rw-dot"></i><span>' + h(tl.name) + '</span></div>'
          + (tl.description ? '<div class="mhe-tool-desc">' + h(tl.description) + '</div>' : '') + '</div>';
      }).join('') + '</div>'
    : '';
  return '<div class="mhe-preview' + (ok ? '' : ' err') + '">'
    + '<div class="mh-between"><div class="mh-row">'
    + '<span class="mh-badge ' + (ok ? 'ok' : 'err') + '">' + h(ok ? t('探测连通', 'ONLINE') : t('探测失败', 'FAILED')) + '</span>'
    + '<span class="mh-pill">' + h(trBadge) + '</span>'
    + '<strong>' + h(c.name || 'external-mcp') + '</strong>'
    + (ok ? '<span class="mh-muted mono">' + h((p.toolCount || 0) + ' tools · ' + (p.latencyMs || 0) + 'ms') + '</span>' : '')
    + '</div><div class="mhe-btn-group">'
    + '<button type="button" class="btn sm primary" data-mhe-act="confirm-save"' + (mheState.saving ? ' disabled' : '') + '>' + icoSpan('check') + '<span>' + h(ok ? t('确认添加进网关', 'Add to Gateway') : t('仍要强制添加', 'Save Anyway')) + '</span></button>'
    + '<button type="button" class="btn sm" data-mhe-act="clear-preview">' + icoSpan('close') + '<span>' + h(t('收起', 'Dismiss')) + '</span></button>'
    + '</div></div>'
    + (ep ? '<div class="mhe-ep-bar"><span class="mhe-ep-text" title="' + h(ep) + '">' + h(ep) + '</span></div>' : '')
    + (mheState.previewError ? '<div class="mh-badge err" style="white-space:normal">' + h(mheState.previewError) + '</div>' : '')
    + (steps ? '<ol class="mhe-steps">' + steps + '</ol>' : '')
    + toolsHtml
    + '</div>';
}

function renderToolCallDrawer(ct){
  if(!ct) return '';
  var schema = (ct.schema && typeof ct.schema === 'object') ? ct.schema : {};
  var props = (schema.properties && typeof schema.properties === 'object') ? schema.properties : {};
  var reqList = Array.isArray(schema.required) ? schema.required : [];
  var propKeys = Object.keys(props);
  var schemaTbl = propKeys.length
    ? '<table class="mhe-schema-tbl"><thead><tr><th>' + h(t('参数', 'Param')) + '</th><th>' + h(t('类型', 'Type')) + '</th><th>' + h(t('说明', 'Description')) + '</th></tr></thead><tbody>'
      + propKeys.slice(0, 10).map(function(pk){
          var pv = props[pk] || {};
          var isReq = reqList.indexOf(pk) >= 0;
          return '<tr><td class="mono">' + h(pk) + (isReq ? '<span class="mhe-req-tag">REQ</span>' : '') + '</td>'
            + '<td class="mono">' + h(pv.type || 'any') + '</td>'
            + '<td>' + h(pv.description || '—') + '</td></tr>';
        }).join('')
      + '</tbody></table>'
    : '<div class="mh-note">' + h(t('该工具无需参数或未声明 Schema。', 'No parameters declared.')) + '</div>';

  return '<div class="mhe-call-box">'
    + '<div class="mh-between"><div class="mh-row">' + icoSpan('wrench') + '<strong class="mono" style="font-size:12px">' + h(ct.tool) + '</strong></div>'
    + '<div class="mhe-btn-group">'
    + '<button type="button" class="btn sm" data-mhe-act="fill-tmpl">' + icoSpan('code') + '<span>' + h(t('填充模板', 'Template')) + '</span></button>'
    + '<button type="button" class="btn sm" data-mhe-act="close-call">' + icoSpan('close') + '<span>' + h(t('关闭', 'Close')) + '</span></button>'
    + '</div></div>'
    + (ct.desc ? '<div class="mh-note">' + h(ct.desc) + '</div>' : '')
    + schemaTbl
    + '<textarea id="mhe-call-args" class="mhe-raw-input" style="min-height:62px">' + h(ct.argsText || '{}') + '</textarea>'
    + '<div class="mhe-between">'
    + '<button type="button" class="btn sm primary" data-mhe-act="run-call"' + (ct.running ? ' disabled' : '') + '>' + icoSpan(ct.running ? 'refresh' : 'play', ct.running) + '<span>' + h(ct.running ? t('调用中…', 'Running…') : t('执行调用', 'Execute')) + '</span></button>'
    + (ct.latencyMs ? '<span class="mh-muted mono" style="font-size:11px">' + h(ct.latencyMs + 'ms') + '</span>' : '')
    + '</div>'
    + (ct.respText != null
      ? (typeof window.mhRenderCodeCard === 'function'
        ? window.mhRenderCodeCard({ title: t('调用返回', 'Tool Response'), code: String(ct.respText), lang: 'json', nested: true })
        : '<div style="position:relative"><pre class="mhe-call-out">' + h(ct.respText) + '</pre></div>')
      : '')
    + '</div>';
}

function renderFederationStrip(isOp){
  var fs = mheState.federationSummary || {};
  var srvs = (mheState.servers || []).filter(function(x){ return !x.builtin; });
  var expSrvs = fs.exposedServers != null ? fs.exposedServers : srvs.filter(function(x){ return !!x.exposeInGateway; }).length;
  var totSrvs = fs.totalServers != null ? fs.totalServers : srvs.length;
  var ags = mheState.localAgents || [];
  var expAgs = fs.exposedAgents != null ? fs.exposedAgents : ags.filter(function(x){ return !!x.exposed; }).length;
  var totAgs = fs.totalAgents != null ? fs.totalAgents : ags.length;
  var fedTools = fs.federatedToolsCount || 0;
  var healthy = fs.healthyCount || 0;
  var openCir = fs.openCircuits || 0;
  var heals = fs.totalHeals || 0;
  var p95 = fs.p95Ms ? (fs.p95Ms + 'ms') : '0ms';

  return '<div id="mhe-fed-strip">' + '<div class="mhe-fed-bar">'
    + '<div class="mhe-fed-head">'
    + '<div class="mhe-fed-title">' + mheIcon('bolt') + '<span>' + h(t('MCP 网关统一聚合开放中心 (高可用 · 自愈 · 零额外进程)', 'MCP Gateway Unified Federation Hub (HA · Self-Healing)')) + '</span></div>'
    + (isOp ? '<div class="mhe-btn-group">'
      + '<button type="button" class="btn sm primary" data-mhe-act="expose-all"' + (mheState.batchBusy ? ' disabled' : '') + '>' + icoSpan('bolt') + '<span>' + h(t('全部开放到网关', 'Expose All')) + '</span></button>'
      + '<button type="button" class="btn sm" data-mhe-act="unexpose-all"' + (mheState.batchBusy ? ' disabled' : '') + '>' + icoSpan('close') + '<span>' + h(t('全部收回', 'Unexpose All')) + '</span></button>'
      + '<button type="button" class="btn sm" data-mhe-act="heal-all"' + (mheState.batchBusy ? ' disabled' : '') + '>' + icoSpan('refresh', mheState.batchBusy) + '<span>' + h(t('全量巡检自愈', 'Heal All')) + '</span></button>'
      + '</div>' : '')
    + '</div>'
    + '<div class="mhe-fed-kpis">'
    + '<div class="mhe-fed-kpi"><span class="mhe-fed-kpi-lbl">' + h(t('已开放 MCP', 'Exposed MCPs')) + '</span><span class="mhe-fed-kpi-val ok">' + expSrvs + ' / ' + totSrvs + '</span></div>'
    + '<div class="mhe-fed-kpi"><span class="mhe-fed-kpi-lbl">' + h(t('已开放本机 Agent', 'Exposed Agents')) + '</span><span class="mhe-fed-kpi-val ok">' + expAgs + ' / ' + totAgs + '</span></div>'
    + '<div class="mhe-fed-kpi"><span class="mhe-fed-kpi-lbl">' + h(t('聚合工具总数', 'Federated Tools')) + '</span><span class="mhe-fed-kpi-val">' + fedTools + '</span></div>'
    + '<div class="mhe-fed-kpi"><span class="mhe-fed-kpi-lbl">' + h(t('健康 / 熔断', 'Healthy / Open')) + '</span><span class="mhe-fed-kpi-val ' + (openCir > 0 ? 'err' : 'ok') + '">' + healthy + ' / ' + openCir + '</span></div>'
    + '<div class="mhe-fed-kpi"><span class="mhe-fed-kpi-lbl">' + h(t('自动自愈次数', 'Auto-Heals')) + '</span><span class="mhe-fed-kpi-val ' + (heals > 0 ? 'warn' : '') + '">' + heals + '</span></div>'
    + '<div class="mhe-fed-kpi"><span class="mhe-fed-kpi-lbl">' + h(t('上游 P95 延迟', 'Upstream P95')) + '</span><span class="mhe-fed-kpi-val">' + h(p95) + '</span></div>'
    + '</div></div></div>';
}

function getFilteredLocalAgents(){
  var ags = Array.isArray(mheState.localAgents) ? mheState.localAgents : [];
  var readyCount = 0;
  var exposedCount = 0;
  var missingCount = 0;
  ags.forEach(function(a){
    var avail = !!(a.installed || a.available);
    if(avail) readyCount++;
    else missingCount++;
    if(a.exposed) exposedCount++;
  });
  var flt = mheState.agentFilter || 'all';
  var q = String(mheState.agentQuery || '').trim().toLowerCase();
  var filtered = ags.filter(function(a){
    var avail = !!(a.installed || a.available);
    if(flt === 'ready' && !avail) return false;
    if(flt === 'exposed' && !a.exposed) return false;
    if(flt === 'missing' && avail) return false;
    if(q){
      var hay = [a.id, a.name, a.alias, a.toolName, a.defaultModel, a.description]
        .map(function(x){ return String(x || ''); }).join(' ').toLowerCase();
      if(hay.indexOf(q) < 0) return false;
    }
    return true;
  });
  // Stable sort: ready agents first so common CLIs stay on page 1 without jumping on expose toggle
  var indexed = filtered.map(function(a, idx){ return { item: a, idx: idx }; });
  indexed.sort(function(x, y){
    var ax = (x.item.installed || x.item.available) ? 1 : 0;
    var ay = (y.item.installed || y.item.available) ? 1 : 0;
    if(ax !== ay) return ay - ax;
    return x.idx - y.idx;
  });
  return {
    total: ags.length,
    readyCount: readyCount,
    exposedCount: exposedCount,
    missingCount: missingCount,
    items: indexed.map(function(x){ return x.item; })
  };
}

function buildAgentPageItems(page, totalPages){
  if(totalPages <= 7){
    var all = [];
    for(var i = 1; i <= totalPages; i++) all.push(i);
    return all;
  }
  var items = [1];
  var start = Math.max(2, page - 1);
  var end = Math.min(totalPages - 1, page + 1);
  if(page <= 3){ start = 2; end = 4; }
  else if(page >= totalPages - 2){ start = totalPages - 3; end = totalPages - 1; }
  if(start > 2) items.push('...');
  for(var p = start; p <= end; p++) items.push(p);
  if(end < totalPages - 1) items.push('...');
  items.push(totalPages);
  return items;
}

function isLocalOperator(){
  try{
    if(typeof mhState !== 'undefined' && mhState && mhState.data){
      return !!(mhState.data.isLocal && mhState.data.role === 'operator');
    }
  }catch(e){}
  return true;
}

function renderLocalAgentsInner(isOp){
  var info = getFilteredLocalAgents();
  var ags = info.items;
  var ps = Number(mheState.agentPageSize) || 9;
  var totalPages = Math.max(1, Math.ceil(ags.length / ps));
  var page = Math.max(1, Math.min(totalPages, Number(mheState.agentPage) || 1));
  mheState.agentPage = page;
  var startIdx = (page - 1) * ps;
  var endIdx = Math.min(ags.length, startIdx + ps);
  var slice = ags.slice(startIdx, endIdx);
  var testTgt = mheState.agentTestTarget;
  var helpTip = t('开启后自动暴露为 agent_<alias>__ask 工具，支持 Worktree 隔离与并发熔断', 'Exposed as agent_<alias>__ask with worktree isolation & concurrency bulkhead');

  var headHtml = '<div class="card-head">'
    + '<div class="mh-card-title-group"><h3 class="card-title">' + h(t('本机已整合 Agent 一键开放（供外部 Agent 统一调用）', 'Local Integrated Agents (One-Click Gateway Exposure)')) + '</h3>'
    + '<span class="mh-count">' + info.exposedCount + ' / ' + info.total + '</span>'
    + '<span class="mh-help" title="' + h(helpTip) + '">?</span></div>'
    + (isOp && info.total ? '<div class="mhe-btn-group">'
      + '<button type="button" class="btn sm primary" data-mhe-act="agent-expose-all"' + ((mheState.agentBatchBusy || info.readyCount === 0) ? ' disabled' : '') + '>' + icoSpan(mheState.agentBatchBusy ? 'refresh' : 'bolt', mheState.agentBatchBusy) + '<span>' + h(t('全部开放(已就绪)', 'Expose Ready')) + '</span></button>'
      + '<button type="button" class="btn sm" data-mhe-act="agent-unexpose-all"' + ((mheState.agentBatchBusy || info.exposedCount === 0) ? ' disabled' : '') + '>' + icoSpan('close') + '<span>' + h(t('全部收回', 'Unexpose All')) + '</span></button>'
      + '</div>' : '')
    + '</div>';

  var flt = mheState.agentFilter || 'all';
  var toolbarHtml = info.total ? ('<div class="mhe-agent-toolbar">'
    + '<div class="mh-seg">'
    + '<button type="button" class="mh-tab' + (flt === 'all' ? ' active' : '') + '" data-mhe-act="agent-flt" data-flt="all">' + h(t('全部', 'All')) + ' <span class="mh-count">' + info.total + '</span></button>'
    + '<button type="button" class="mh-tab' + (flt === 'ready' ? ' active' : '') + '" data-mhe-act="agent-flt" data-flt="ready">' + h(t('已就绪', 'Ready')) + ' <span class="mh-count">' + info.readyCount + '</span></button>'
    + '<button type="button" class="mh-tab' + (flt === 'exposed' ? ' active' : '') + '" data-mhe-act="agent-flt" data-flt="exposed">' + h(t('已开放', 'Exposed')) + ' <span class="mh-count">' + info.exposedCount + '</span></button>'
    + '<button type="button" class="mh-tab' + (flt === 'missing' ? ' active' : '') + '" data-mhe-act="agent-flt" data-flt="missing">' + h(t('未安装', 'Missing')) + ' <span class="mh-count">' + info.missingCount + '</span></button>'
    + '</div>'
    + '<div class="mhe-agent-search-wrap">'
    + '<input id="mhe-agent-q" type="search" class="mh-q-input" value="' + h(mheState.agentQuery || '') + '" placeholder="' + h(t('搜索 Agent / 模型 / 工具名…', 'Search agent / model / tool…')) + '">'
    + (mheState.agentQuery ? '<button type="button" class="btn sm" data-mhe-act="agent-q-clear" title="' + h(t('清空搜索', 'Clear search')) + '">' + icoSpan('close') + '<span>' + h(t('清空', 'Clear')) + '</span></button>' : '')
    + '</div></div>') : '';

  var errHtml = mheState.agentErrMsg
    ? '<div class="mhe-agent-err-bar"><span class="mh-badge err" style="white-space:normal">' + h(mheState.agentErrMsg) + '</span>'
      + '<button type="button" class="btn sm" data-mhe-act="agent-err-dismiss">' + icoSpan('close') + '</button></div>'
    : '';

  var bodyContent = '';
  if(!info.total){
    bodyContent = '<div class="mh-empty"><strong>' + h(t('暂未检测到本机集成 Agent。', 'No local integrated agents detected.')) + '</strong></div>';
  } else if(!slice.length){
    bodyContent = '<div class="mh-empty"><strong>' + h(t('没有匹配的本机 Agent', 'No matching local agents')) + '</strong>'
      + '<span>' + h(t('可切换状态筛选或清空搜索关键词后重试。', 'Try resetting the filter or clearing the search query.')) + '</span>'
      + '<button type="button" class="btn sm" style="margin-top:6px" data-mhe-act="agent-reset-flt">' + icoSpan('refresh') + '<span>' + h(t('重置筛选', 'Reset Filters')) + '</span></button></div>';
  } else {
    bodyContent = '<div class="mhe-agent-grid">' + slice.map(function(ag){
      var isExp = !!ag.exposed;
      var isRem = !!ag.exposeRemote;
      var isAvail = !!(ag.installed || ag.available);
      var isBusy = !!(mheState.agentBusyIds[ag.id] || mheState.agentBatchBusy);
      var isCfg = !!mheState.agentCfgOpenById[ag.id];
      var isTest = !!(testTgt && testTgt.id === ag.id);
      var subDesc = String(ag.description || ag.id || '').trim();
      var avgHtml = ag.avgMs ? (' · ' + h(t('均耗 ', 'Avg ')) + Math.round(ag.avgMs) + 'ms') : '';
      return '<div class="mhe-agent-card' + (isExp ? ' is-exposed' : '') + (!isAvail && !isExp ? ' is-missing' : '') + '">'
        + '<div class="mhe-agent-head">'
        + '<div class="mhe-agent-title-wrap">'
        + '<div class="mhe-agent-name-row">'
        + '<strong class="mhe-agent-name" title="' + h(ag.name || ag.id) + '">' + h(ag.name || ag.id) + '</strong>'
        + '<span class="mh-badge ' + (isAvail ? 'ok' : 'warn') + '">' + h(isAvail ? t('已就绪', 'Ready') : t('未安装', 'Missing')) + '</span>'
        + '</div>'
        + '<div class="mhe-agent-sub">'
        + (ag.defaultModel ? '<span class="mh-pill mhe-agent-model" title="' + h(ag.defaultModel) + '">' + h(ag.defaultModel) + '</span>' : '')
        + '<span class="mhe-agent-desc" title="' + h(subDesc) + '">' + h(subDesc) + '</span>'
        + '</div></div>'
        + (isOp ? '<button type="button" class="mhe-expose-pill' + (isExp ? ' on' : '') + '" data-mhe-act="toggle-agent-expose" data-id="' + h(ag.id) + '"' + (isBusy ? ' disabled' : '') + '>' + icoSpan(isBusy ? 'refresh' : (isExp ? 'check' : 'plug'), isBusy) + '<span>' + h(isExp ? t('已开放 · 外部可调', 'Exposed') : t('开放到网关', 'Expose')) + '</span></button>' : '')
        + '</div>'
        + '<div class="mhe-ep-bar"><span class="mhe-ep-text" title="' + h(ag.toolName) + '">' + h(ag.toolName) + '</span>'
        + '<button type="button" class="mhe-copy-mini" data-mhe-act="copy-ep" data-val="' + h(ag.toolName) + '" data-label="' + h(t('工具名', 'Tool Name')) + '" title="' + h(t('复制工具名', 'Copy tool name')) + '">' + mheIcon('copy') + '</button></div>'
        + (isOp ? '<div class="mhe-agent-ctrl">'
          + '<div class="mhe-agent-ctrl-left">'
          + '<button type="button" class="mhe-remote-pill' + (isRem ? ' on' : '') + '" data-mhe-act="toggle-agent-remote" data-id="' + h(ag.id) + '"' + ((!isExp || isBusy) ? ' disabled' : '') + ' title="' + h(!isExp ? t('请先开放到网关后再开启远程调用', 'Expose to gateway first') : t('切换是否允许远程客户端调用', 'Toggle remote access')) + '">' + h(isRem ? t('远程可调', 'Remote ON') : t('仅本机', 'Local Only')) + '</button>'
          + '<button type="button" class="mhe-remote-pill' + (ag.allowWrite !== false ? ' on' : '') + '" data-mhe-act="toggle-agent-write" data-id="' + h(ag.id) + '"' + (isBusy ? ' disabled' : '') + '>' + h(ag.allowWrite !== false ? t('允许写入', 'RW') : t('只读模式', 'RO')) + '</button>'
          + '<span class="mhe-agent-iso-wrap"><span class="mhe-agent-iso-lbl">' + h(t('隔离', 'Iso')) + '</span><select id="mhe-agent-iso-' + h(ag.id) + '" data-mhe-agent-iso="' + h(ag.id) + '"' + (isBusy ? ' disabled' : '') + '><option value="worktree"' + (ag.defaultIsolation === 'worktree' ? ' selected' : '') + '>worktree</option><option value="shared"' + (ag.defaultIsolation === 'shared' ? ' selected' : '') + '>shared</option></select></span>'
          + '</div><div class="mhe-agent-ctrl-right">'
          + '<button type="button" class="btn sm' + (isCfg ? ' primary' : '') + '" data-mhe-act="toggle-agent-cfg" data-id="' + h(ag.id) + '" title="' + h(t('配置别名、并发与超时', 'Configure alias, concurrency & timeout')) + '">' + icoSpan('edit') + '<span>' + h(t('策略', 'Policy')) + '</span></button>'
          + '<button type="button" class="btn sm' + (isTest ? ' primary' : '') + '" data-mhe-act="open-agent-test" data-id="' + h(ag.id) + '">' + icoSpan('play') + '<span>' + h(isTest ? t('收起', 'Close') : t('试调', 'Test')) + '</span></button>'
          + '</div></div>' : '')
        + (isCfg ? ('<div class="mhe-agent-cfg-box">'
          + '<div class="mhe-agent-cfg-grid">'
          + '<div class="mhe-field"><label>' + h(t('工具别名', 'Alias')) + '</label><input id="mhe-acfg-alias-' + h(ag.id) + '" type="text" value="' + h(ag.alias || ag.id) + '"></div>'
          + '<div class="mhe-field"><label>' + h(t('并发 (1-6)', 'Conc (1-6)')) + '</label><input id="mhe-acfg-conc-' + h(ag.id) + '" type="number" min="1" max="6" value="' + h(ag.maxConcurrency || 2) + '"></div>'
          + '<div class="mhe-field"><label>' + h(t('超时 (秒)', 'Timeout (s)')) + '</label><input id="mhe-acfg-to-' + h(ag.id) + '" type="number" min="15" max="600" value="' + h(ag.timeoutSec || 180) + '"></div>'
          + '</div><div class="mhe-between">'
          + '<span class="mh-muted mono" style="font-size:10.5px">agent_' + h(ag.alias || ag.id) + '__ask</span>'
          + '<div class="mhe-btn-group">'
          + '<button type="button" class="btn sm" data-mhe-act="toggle-agent-cfg" data-id="' + h(ag.id) + '">' + h(t('取消', 'Cancel')) + '</button>'
          + '<button type="button" class="btn sm primary" data-mhe-act="save-agent-cfg" data-id="' + h(ag.id) + '"' + (isBusy ? ' disabled' : '') + '>' + icoSpan('check') + '<span>' + h(t('保存', 'Save')) + '</span></button>'
          + '</div></div></div>') : '')
        + (isTest ? ('<div class="mhe-agent-test-box">'
          + (!isAvail ? '<div class="mh-badge warn" style="white-space:normal">' + h(t('未检测到本机可用环境，试调可能返回未安装错误。', 'Agent not detected locally; test may fail.')) + '</div>' : '')
          + '<textarea id="mhe-agent-test-prompt" placeholder="' + h(t('输入发送给本机 Agent 的测试任务（Ctrl+Enter 发送）…', 'Enter prompt for local agent (Ctrl+Enter to run)…')) + '">' + h(testTgt.prompt || '') + '</textarea>'
          + '<div class="mhe-between"><div class="mhe-btn-group">'
          + '<button type="button" class="btn sm primary" data-mhe-act="run-agent-test" data-id="' + h(ag.id) + '"' + (testTgt.running ? ' disabled' : '') + '>' + icoSpan(testTgt.running ? 'refresh' : 'play', testTgt.running) + '<span>' + h(testTgt.running ? t('执行中…', 'Running…') : t('发送测试', 'Run Test')) + '</span></button>'
          + '<button type="button" class="btn sm" data-mhe-act="close-agent-test">' + h(t('关闭', 'Close')) + '</button>'
          + '</div><div class="mhe-btn-group">'
          + (testTgt.respText != null ? '<span class="mh-badge ' + (testTgt.isError ? 'err' : 'ok') + '">' + (testTgt.isError ? 'ERR' : 'OK') + '</span>' : '')
          + (testTgt.latencyMs ? '<span class="mh-badge">' + testTgt.latencyMs + 'ms</span>' : '')
          + (testTgt.respText != null ? '<button type="button" class="mhe-copy-mini" data-mhe-act="copy-ep" data-val="' + h(testTgt.respText) + '" data-label="' + h(t('返回结果', 'Response')) + '" title="' + h(t('复制返回', 'Copy response')) + '">' + mheIcon('copy') + '</button>' : '')
          + '</div></div>'
          + (testTgt.respText != null ? '<pre class="mhe-call-out">' + h(testTgt.respText) + '</pre>' : '')
          + '</div>') : '')
        + '<div class="mhe-agent-foot">'
        + '<span>' + h(t('调用 ', 'Calls ')) + (ag.calls || 0) + ' · ' + h(t('错误 ', 'Err ')) + (ag.errors || 0) + avgHtml + '</span>'
        + '<span>' + h(t('并发 ', 'Conc ')) + (ag.maxConcurrency || 2) + ' · ' + (ag.timeoutSec || 180) + 's</span>'
        + '</div>'
        + '</div>';
    }).join('') + '</div>';
  }

  var pagerHtml = '';
  if(ags.length > 0){
    var pageItems = buildAgentPageItems(page, totalPages);
    var pageBtns = pageItems.map(function(it){
      if(it === '...') return '<span class="mhe-page-ellipsis">…</span>';
      return '<button type="button" class="btn sm' + (it === page ? ' primary' : '') + '" data-mhe-act="agent-page" data-page="' + it + '">' + it + '</button>';
    }).join('');
    var sizeOpts = [6, 9, 12, 24].map(function(n){
      return '<option value="' + n + '"' + (ps === n ? ' selected' : '') + '>' + n + ' / ' + h(t('页', 'page')) + '</option>';
    }).join('');
    pagerHtml = '<div class="mh-pager mhe-agent-pager">'
      + '<div class="mh-pager-left">'
      + '<button type="button" class="btn sm" data-mhe-act="agent-page" data-page="' + (page - 1) + '"' + (page <= 1 ? ' disabled' : '') + '>' + h(t('上一页', 'Prev')) + '</button>'
      + '<div class="mhe-page-nums">' + pageBtns + '</div>'
      + '<button type="button" class="btn sm" data-mhe-act="agent-page" data-page="' + (page + 1) + '"' + (page >= totalPages ? ' disabled' : '') + '>' + h(t('下一页', 'Next')) + '</button>'
      + '<span class="mh-kpi-sub">' + h(t('第 ' + page + ' / ' + totalPages + ' 页 · 共 ' + ags.length + ' 项（' + (startIdx + 1) + '–' + endIdx + '）', 'Page ' + page + ' / ' + totalPages + ' · ' + ags.length + ' total (' + (startIdx + 1) + '–' + endIdx + ')')) + '</span>'
      + '</div>'
      + '<div class="mh-pager-right"><select id="mhe-agent-ps" aria-label="' + h(t('每页显示条数', 'Agents per page')) + '">' + sizeOpts + '</select></div>'
      + '</div>';
  }

  return headHtml + '<div class="card-body">' + toolbarHtml + errHtml + bodyContent + '</div>' + pagerHtml;
}

function renderLocalAgentsPanel(isOp){
  return '<div class="card mh-flex-card" id="mhe-local-agents-card">' + renderLocalAgentsInner(isOp) + '</div>';
}

function rerenderLocalAgents(opts){
  var card = document.getElementById('mhe-local-agents-card');
  if(!card){
    rerender();
    return;
  }
  var ae = document.activeElement;
  var activeId = (ae && card.contains(ae) && ae.id) ? ae.id : '';
  var selStart = (activeId && typeof ae.selectionStart === 'number') ? ae.selectionStart : null;
  var isOp = isLocalOperator();
  card.innerHTML = renderLocalAgentsInner(isOp);
  if(opts && opts.syncFed){
    var strip = document.getElementById('mhe-fed-strip');
    if(strip){
      var tmp = document.createElement('div');
      tmp.innerHTML = renderFederationStrip(isOp);
      if(tmp.firstChild) strip.innerHTML = tmp.firstChild.innerHTML;
    }
    try{
      window.dispatchEvent(new CustomEvent('cockpit:mcpserverschange', { detail: { servers: mheState.servers, federationSummary: mheState.federationSummary } }));
    }catch(e){}
  }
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

function renderToolsPanel(s){
  var tools = Array.isArray(s.tools) ? s.tools : [];
  if(!tools.length){
    if(s.enabled === false) return '';
    return '<div class="mhe-tools-panel"><div class="mh-between"><span class="mhe-tools-title">' + mheIcon('wrench') + '<span>' + h(t('尚未探测工具清单', 'Tools not probed yet')) + '</span></span>'
      + '<button type="button" class="btn sm" data-mhe-act="test-srv" data-id="' + h(s.id) + '">' + icoSpan('radar') + '<span>' + h(t('立即探测工具', 'Probe Tools')) + '</span></button></div></div>';
  }
  var q = String(mheState.toolQueryBySrv[s.id] || '').trim().toLowerCase();
  var filtered = q ? tools.filter(function(tl){
    return (String(tl.name || '') + ' ' + String(tl.description || '')).toLowerCase().indexOf(q) >= 0;
  }) : tools;
  var expanded = !!mheState.toolExpandedBySrv[s.id] || !!q;
  var visible = expanded ? filtered.slice(0, 60) : filtered.slice(0, 8);
  var ct = mheState.callTarget && mheState.callTarget.serverId === s.id ? mheState.callTarget : null;

  return '<div class="mhe-tools-panel">'
    + '<div class="mhe-tools-head">'
    + '<span class="mhe-tools-title">' + mheIcon('wrench') + '<span>' + h(t('可用工具', 'Tools')) + '</span><span class="mh-count">' + tools.length + '</span></span>'
    + '<div class="mhe-btn-group">'
    + (tools.length > 6 ? '<input type="search" class="mhe-tool-q" data-mhe-tool-q="' + h(s.id) + '" value="' + h(mheState.toolQueryBySrv[s.id] || '') + '" placeholder="' + h(t('过滤工具…', 'Filter tools…')) + '">' : '')
    + (filtered.length > 8 && !q ? '<button type="button" class="btn sm" data-mhe-act="toggle-tools-exp" data-id="' + h(s.id) + '">' + h(expanded ? t('收起', 'Collapse') : t('展开全部 (' + filtered.length + ')', 'Show All (' + filtered.length + ')')) + '</button>' : '')
    + '</div></div>'
    + (visible.length
      ? '<div class="mhe-tools-grid">' + visible.map(function(tl){
          var isSel = ct && ct.tool === tl.name;
          var isWrite = tl.annotations && tl.annotations.readOnlyHint === false;
          var alias = (s.federation && s.federation.alias) || s.gatewayAlias || '';
          var fedToolName = (!s.builtin && s.exposeInGateway && alias) ? ('mcp_' + alias + '__' + tl.name) : '';
          return '<button type="button" class="mhe-tool-card' + (isSel ? ' active' : '') + '" data-mhe-act="pick-tool" data-id="' + h(s.id) + '" data-tool="' + h(tl.name) + '" title="' + h(tl.description || tl.name) + '">'
            + '<div class="mhe-tool-name"><i class="mhe-rw-dot' + (isWrite ? ' write' : '') + '"></i><span>' + h(tl.name) + '</span></div>'
            + (fedToolName ? '<div class="mhe-tool-fed-name" title="' + h(fedToolName) + '">' + h(fedToolName) + '</div>' : '')
            + '<div class="mhe-tool-desc">' + h(tl.description || t('点击查看参数并试调', 'Click to inspect & test')) + '</div>'
            + '</button>';
        }).join('') + '</div>'
      : '<div class="mh-note">' + h(t('无匹配工具', 'No matching tools')) + '</div>')
    + renderToolCallDrawer(ct)
    + '</div>';
}

function renderServerCards(){
  var srvs = mheState.servers || [];
  if(mheState.loading && !srvs.length){
    return '<div class="mhe-progress-bar"></div><div class="mhe-srv-grid">'
      + '<div class="mhe-skeleton-card"><div class="mhe-skel-line sm"></div><div class="mhe-skel-line"></div><div class="mhe-skel-line lg"></div></div>'
      + '<div class="mhe-skeleton-card"><div class="mhe-skel-line sm"></div><div class="mhe-skel-line"></div><div class="mhe-skel-line lg"></div></div>'
      + '</div>';
  }
  if(!srvs.length) return '<div class="mh-empty"><strong>' + h(t('暂无外部 MCP 服务器，点击上方「一键嗅探并自动接入」快速导入', 'No external MCP servers yet')) + '</strong></div>';
  return '<div class="mhe-srv-grid">' + srvs.map(function(s){
    var isB = !!s.builtin;
    var isOn = s.enabled !== false;
    var isProbing = !!mheState.probingIds[s.id];
    var isHealing = !!mheState.healingIds[s.id];
    var isExposing = !!mheState.exposingIds[s.id];
    var isExp = !!s.exposeInGateway;
    var isRem = !!s.exposeRemote;
    var fed = s.federation || {};
    var cir = String(fed.circuit || 'closed').toLowerCase();
    var cirTone = cir === 'closed' ? 'ok' : (cir === 'open' ? 'err' : 'warn');
    var st = isProbing ? 'probing' : (!isOn ? 'disabled' : (s.probeStatus || 'idle'));
    var stTone = st === 'online' ? 'ok' : (st === 'error' ? 'err' : (st === 'probing' ? 'warn' : ''));
    var tr = String(s.transport || 'http').toLowerCase();
    var ep = isB ? 'In-Process · /_board/mcp' : (tr === 'stdio' ? (s.command + ' ' + (s.args || []).join(' ')) : (s.url || ''));
    var delBtns = !isB ? (mheState.confirmDelId === s.id
      ? '<button type="button" class="btn sm" style="border-color:var(--danger);color:var(--danger)" data-mhe-act="del-ok" data-id="' + h(s.id) + '">' + h(t('确认删除', 'Confirm')) + '</button><button type="button" class="btn sm" data-mhe-act="del-cancel">' + h(t('取消', 'Cancel')) + '</button>'
      : '<button type="button" class="btn sm" data-mhe-act="del-ask" data-id="' + h(s.id) + '" title="' + h(t('删除', 'Delete')) + '">' + icoSpan('trash') + '<span>' + h(t('删除', 'Delete')) + '</span></button>') : '';
    var diagHtml = (s.probeStderr && s.probeStderr.length)
      ? '<details class="mhe-diag-box"><summary>' + h(t('展开进程诊断日志 (' + s.probeStderr.length + ' 行)', 'Process diagnostic stderr (' + s.probeStderr.length + ' lines)')) + '</summary><pre class="mhe-diag-pre">' + h(s.probeStderr.join('\n')) + '</pre></details>'
      : '';
    var exposeStripHtml = !isB ? ('<div class="mhe-expose-strip' + (isExp ? ' is-exposed' : '') + '">'
      + '<div class="mhe-btn-group">'
      + '<button type="button" class="mhe-expose-pill' + (isExp ? ' on' : '') + '" data-mhe-act="toggle-expose" data-id="' + h(s.id) + '"' + (isExposing ? ' disabled' : '') + '>' + icoSpan(isExposing ? 'refresh' : (isExp ? 'check' : 'plug'), isExposing) + '<span>' + h(isExp ? (isRem ? t('已开放到网关 · 含远程', 'Exposed · Local + Remote') : t('已开放到网关 · 仅本机', 'Exposed · Local Only')) : t('开放到网关', 'Expose to Gateway')) + '</span></button>'
      + (isExp ? '<button type="button" class="mhe-remote-pill' + (isRem ? ' on' : '') + '" data-mhe-act="toggle-expose-remote" data-id="' + h(s.id) + '" title="' + h(t('控制公网 / frpc 远程 MCP 客户端是否可调用该服务 (exposeRemote)', 'Toggle remote MCP client access (exposeRemote)')) + '">' + h(isRem ? t('远程可调：已开 (frpc)', 'Remote: ON') : t('开启远程可调 (frpc)', 'Enable Remote')) + '</button>' : '')
      + '</div>'
      + '<div class="mhe-btn-group">'
      + (isExp && fed.alias ? '<span class="mh-pill mono">mcp_' + h(fed.alias) + '__*</span>' : '')
      + '<button type="button" class="btn sm" data-mhe-act="toggle-fed-cfg" data-id="' + h(s.id) + '">' + h(mheState.fedCfgOpenBySrv[s.id] ? t('收起策略', 'Hide Policy') : t('开放策略', 'Policy')) + '</button>'
      + '</div></div>') : '';
    var haBarHtml = !isB ? ('<div class="mhe-ha-bar">'
      + '<div class="mhe-ha-metrics">'
      + '<span class="mh-badge ' + cirTone + '">' + h('CIRCUIT ' + cir.toUpperCase()) + '</span>'
      + '<span class="mh-pill">' + h(fed.connected ? (fed.pid ? ('WARM · PID ' + fed.pid) : 'POOLED') : 'IDLE') + '</span>'
      + '<span>calls ' + (fed.calls || 0) + '</span>'
      + '<span>p95 ' + (fed.p95Ms || 0) + 'ms</span>'
      + '<span>inflight ' + (fed.inflight || 0) + '/' + (fed.maxConcurrency || s.maxConcurrency || 8) + '</span>'
      + (fed.heals ? '<span class="mh-badge warn">heals ' + fed.heals + '</span>' : '')
      + '</div>'
      + '<button type="button" class="btn sm" data-mhe-act="heal-srv" data-id="' + h(s.id) + '"' + (isHealing ? ' disabled' : '') + '>' + icoSpan('refresh', isHealing) + '<span>' + h(isHealing ? t('自愈中…', 'Healing…') : t('自愈重连', 'Self-Heal')) + '</span></button>'
      + '</div>') : '';
    var srvsTools = Array.isArray(s.tools) ? s.tools : [];
    var expToolList = Array.isArray(s.exposedTools) ? s.exposedTools : [];
    var toolChipsHtml = srvsTools.length ? ('<div style="font:600 11px/1.2 var(--sans);color:var(--dim);margin-top:2px">' + h(t('开放工具白名单（不选则开放全部 ' + srvsTools.length + ' 个）', 'Tool allowlist (none = all ' + srvsTools.length + ')')) + '</div>'
      + '<div class="mhe-fed-tool-chips">' + srvsTools.slice(0, 60).map(function(tl){
          var isSel = expToolList.indexOf(tl.name) >= 0;
          return '<button type="button" class="mhe-tool-chip' + (isSel ? ' on' : '') + '" data-mhe-act="toggle-exposed-tool" data-id="' + h(s.id) + '" data-tool="' + h(tl.name) + '">' + h(tl.name) + '</button>';
        }).join('') + '</div>') : '';
    var fedCfgHtml = (!isB && mheState.fedCfgOpenBySrv[s.id]) ? ('<div class="mhe-fed-cfg-box">'
      + '<div class="mhe-fed-cfg-grid">'
      + '<div class="mhe-field"><label>' + h(t('网关命名别名 (mcp_<alias>__*)', 'Gateway Alias')) + '</label><input id="mhe-fcfg-alias-' + h(s.id) + '" type="text" value="' + h(s.gatewayAlias || fed.alias || '') + '"></div>'
      + '<div class="mhe-field"><label>' + h(t('最大并发数', 'Max Concurrency')) + '</label><input id="mhe-fcfg-conc-' + h(s.id) + '" type="number" min="1" max="32" value="' + h(s.maxConcurrency || 8) + '"></div>'
      + '<div class="mhe-field"><label>' + h(t('健康巡检间隔 (秒)', 'Health Interval (s)')) + '</label><input id="mhe-fcfg-hc-' + h(s.id) + '" type="number" min="10" max="300" value="' + h(s.healthCheckSec || 30) + '"></div>'
      + '<div class="mhe-field"><label>' + h(t('调用超时 (秒)', 'Timeout (s)')) + '</label><input id="mhe-fcfg-to-' + h(s.id) + '" type="number" min="5" max="300" value="' + h(s.timeoutSec || 45) + '"></div>'
      + '</div>'
      + toolChipsHtml
      + '<div class="mhe-toggles-inline">'
      + '<label class="mh-chk"><input type="checkbox" id="mhe-fcfg-rem-' + h(s.id) + '"' + (isRem ? ' checked' : '') + '><span>' + h(t('允许远程调用 (frpc / 公网 MCP)', 'Allow Remote (exposeRemote)')) + '</span></label>'
      + '<label class="mh-chk"><input type="checkbox" id="mhe-fcfg-warm-' + h(s.id) + '"' + (s.keepWarm !== false ? ' checked' : '') + '><span>' + h(t('常驻预热 (Keep-Warm)', 'Keep-Warm')) + '</span></label>'
      + '<label class="mh-chk"><input type="checkbox" id="mhe-fcfg-res-' + h(s.id) + '"' + (s.exposeResources !== false ? ' checked' : '') + '><span>' + h(t('聚合 Resources', 'Expose Resources')) + '</span></label>'
      + '<label class="mh-chk"><input type="checkbox" id="mhe-fcfg-prm-' + h(s.id) + '"' + (s.exposePrompts !== false ? ' checked' : '') + '><span>' + h(t('聚合 Prompts', 'Expose Prompts')) + '</span></label>'
      + '<button type="button" class="btn sm primary" style="margin-left:auto" data-mhe-act="save-fed-cfg" data-id="' + h(s.id) + '">' + h(t('保存开放策略', 'Save Policy')) + '</button>'
      + '</div></div>') : '';

    return '<div class="mhe-srv-card' + (isB ? ' builtin' : '') + (isProbing ? ' is-probing' : '') + '">'
      + (isProbing ? '<div class="mhe-progress-bar"></div>' : '')
      + '<div class="mhe-srv-head"><div class="mhe-srv-id">'
      + '<span class="mhe-proto-ico">' + mheIcon(isB ? 'builtin' : tr) + '</span>'
      + '<div style="min-width:0"><h4 class="mhe-srv-title">' + h(s.name || s.id) + '</h4>'
      + '<div class="mhe-srv-meta">'
      + '<span class="mh-badge ' + stTone + '">' + h(st.toUpperCase()) + '</span>'
      + '<span class="mh-pill">' + h(tr.toUpperCase()) + (s.protocolVersion ? (' · ' + h(s.protocolVersion)) : '') + '</span>'
      + '<span class="mh-badge">' + h((s.toolCount || 0) + t(' 工具', ' tools')) + '</span>'
      + (s.probeLatencyMs ? '<span class="mh-muted mono" style="font-size:11px">' + h(s.probeLatencyMs + 'ms') + '</span>' : '')
      + '</div></div></div>'
      + '<div class="mhe-srv-ctrl">'
      + (isB ? '<span class="mh-badge ok">' + h(t('内置直连', 'Built-in')) + '</span>'
             : '<button type="button" class="mh-toggle' + (isOn ? ' on' : '') + '" data-mhe-act="toggle-srv" data-id="' + h(s.id) + '" title="' + h(isOn ? t('点击停用', 'Disable') : t('点击启用', 'Enable')) + '" aria-label="' + h(isOn ? t('停用', 'Disable') : t('启用', 'Enable')) + '"></button>')
      + '</div></div>'
      + (s.description ? '<div class="mh-note">' + h(s.description) + '</div>' : '')
      + '<div class="mhe-ep-bar"><span class="mhe-ep-text" title="' + h(ep) + '">' + h(ep) + '</span>'
      + '<button type="button" class="mhe-copy-mini" data-mhe-act="copy-ep" data-val="' + h(ep) + '" title="' + h(t('复制地址', 'Copy endpoint')) + '">' + mheIcon('copy') + '</button></div>'
      + exposeStripHtml
      + haBarHtml
      + fedCfgHtml
      + (s.probeError ? '<div class="mh-badge err" style="white-space:normal">' + h(s.probeError) + '</div>' : '')
      + diagHtml
      + renderToolsPanel(s)
      + '<div class="mhe-srv-acts">'
      + '<div class="mhe-btn-group">'
      + '<button type="button" class="btn sm" data-mhe-act="test-srv" data-id="' + h(s.id) + '"' + (isProbing ? ' disabled' : '') + '>' + icoSpan('refresh', isProbing) + '<span>' + h(isProbing ? t('探测中…', 'Probing…') : t('探测刷新', 'Probe')) + '</span></button>'
      + (!isB ? '<button type="button" class="btn sm" data-mhe-act="toggle-auto" data-id="' + h(s.id) + '">' + h(s.autoAttach !== false ? t('自动挂载: 开', 'AutoAttach: ON') : t('自动挂载: 关', 'AutoAttach: OFF')) + '</button>' : '')
      + '</div><div class="mhe-btn-group">'
      + (!isB ? '<button type="button" class="btn sm" data-mhe-act="edit-srv" data-id="' + h(s.id) + '">' + icoSpan('edit') + '<span>' + h(t('编辑', 'Edit')) + '</span></button>' : '')
      + delBtns
      + '</div></div></div>';
  }).join('') + '</div>';
}

function render(d){
  var isOp = !!(d && d.isLocal && d.role === 'operator');
  var discHtml = '';
  if(mheState.discOpen){
    var disc = mheState.discovered || [];
    discHtml = '<div class="card"><div class="card-head">'
      + '<div class="mh-card-title-group"><h3 class="card-title">' + h(t('本机客户端 MCP 配置自动发现', 'Local Client MCP Discovery')) + '</h3><span class="mh-count">' + disc.length + '</span></div>'
      + '<div class="mhe-btn-group">'
      + (disc.some(function(x){ return !x.alreadyRegistered; }) ? '<button type="button" class="btn sm primary" data-mhe-act="import-all-disc"' + (mheState.importingIdx === -2 ? ' disabled' : '') + '>' + icoSpan(mheState.importingIdx === -2 ? 'refresh' : 'bolt', mheState.importingIdx === -2) + '<span>' + h(mheState.importingIdx === -2 ? t('正在导入…', 'Importing…') : t('一键导入全部未添加项', 'Import All New')) + '</span></button>' : '')
      + '<button type="button" class="btn sm" data-mhe-act="close-disc">' + icoSpan('close') + '<span>' + h(t('收起', 'Close')) + '</span></button>'
      + '</div></div><div class="card-body">'
      + (disc.length
        ? '<div class="mhe-disc-grid">' + disc.map(function(item, idx){
            var ep = item.url || ((item.command || '') + ' ' + (item.args || []).join(' '));
            var isImp = mheState.importingIdx === idx;
            var secTag = item.hasSecrets
              ? '<span class="mhe-sec-tag" title="' + h((item.secretKeys || []).join(', ')) + '">' + h(t('含 ' + item.secretCount + ' 项密钥·自动读取', item.secretCount + ' secret(s)')) + '</span>'
              : '';
            return '<div class="mhe-disc-card"><div class="mhe-disc-info">'
              + '<div class="mhe-disc-top"><strong>' + h(item.name) + '</strong><span class="mh-pill">' + h(item.source + ' · ' + item.transport) + '</span>'
              + secTag
              + (item.alreadyRegistered ? '<span class="mh-badge ok">' + h(t('已接入', 'Added')) + '</span>' : '') + '</div>'
              + '<div class="mhe-disc-ep" title="' + h(ep) + '">' + h(ep) + '</div></div>'
              + '<button type="button" class="btn sm' + (item.alreadyRegistered ? '' : ' primary') + '" style="flex:0 0 auto" data-mhe-act="import-disc" data-idx="' + idx + '"' + (isImp ? ' disabled' : '') + '>'
              + (isImp ? icoSpan('refresh', true) : '') + '<span>' + h(isImp ? t('导入中…', 'Importing…') : (item.alreadyRegistered ? t('更新', 'Update') : t('导入探测', 'Import'))) + '</span></button></div>';
          }).join('') + '</div>'
        : '<div class="mh-note">' + h(t('未发现新的外部 MCP（指向本网关自身的条目已自动过滤）。', 'No additional external MCP configs found.')) + '</div>')
      + '</div></div>';
  }

  return '<div class="mhe-stack">'
    + renderFederationStrip(isOp)
    + '<div class="card"><div class="card-head">'
    + '<div class="mh-card-title-group"><h3 class="card-title">' + h(mheState.editingId ? t('编辑外部 MCP 服务器', 'Edit External MCP Server') : t('添加外部 MCP（多协议自动适配）', 'Add External MCP (Auto-Adapter)')) + '</h3>'
    + '<span class="mh-badge">HTTP · SSE · WS · stdio</span></div>'
    + '<div class="mhe-btn-group">'
    + (mheState.editingId ? '<button type="button" class="btn sm" data-mhe-act="cancel-edit">' + icoSpan('close') + '<span>' + h(t('取消编辑', 'Cancel Edit')) + '</span></button>' : '')
    + '<button type="button" class="btn sm primary" data-mhe-act="sniff-all"' + (mheState.sniffing ? ' disabled' : '') + '>' + icoSpan(mheState.sniffing ? 'refresh' : 'radar', mheState.sniffing) + '<span>' + h(mheState.sniffing ? t('正在嗅探密钥并接入…', 'Sniffing & Importing…') : t('一键嗅探并自动接入', 'Sniff & Import All')) + '</span></button>'
    + '<button type="button" class="btn sm" data-mhe-act="discover"' + (mheState.discovering ? ' disabled' : '') + '>' + icoSpan(mheState.discovering ? 'refresh' : 'list', mheState.discovering) + '<span>' + h(mheState.discovering ? t('扫描中…', 'Scanning…') : t('仅扫描预览', 'Scan Only')) + '</span></button>'
    + '<button type="button" class="btn sm" data-mhe-act="refresh-srvs"' + (mheState.loading ? ' disabled' : '') + '>' + icoSpan('refresh', mheState.loading) + '<span>' + h(t('刷新列表', 'Refresh')) + '</span></button>'
    + '</div></div><div class="card-body">'
    + (mheState.sniffing ? '<div class="mhe-sniff-banner" style="margin-bottom:10px">' + icoSpan('refresh', true) + '<span>' + h(t('正在全盘嗅探 Antigravity / Claude / Codex / Cursor / VS Code / Trae / OpenCode 等客户端 MCP 与密钥，并并发探测连通性…', 'Scanning all local AI clients, extracting credentials, and probing servers concurrently…')) + '</span></div>' : '')
    + (!isOp ? '<div class="mh-badge warn">' + h(t('添加/管理外部 MCP 需要本机 operator 权限。', 'Local operator role required to add/manage external MCPs.')) + '</div>' : (
      '<div class="mhe-form-row-top">'
      + '<div class="mhe-field"><label for="mhe-name">' + h(t('服务器名称（留空自动识别）', 'Server Name (auto if blank)')) + '</label><input id="mhe-name" type="text" value="' + h(mheState.name) + '" placeholder="e.g. allharness / github / playwright"></div>'
      + '<div class="mhe-field"><label for="mhe-tr">' + h(t('传输协议', 'Protocol')) + '</label><select id="mhe-tr">'
      + '<option value="auto"' + (mheState.transport === 'auto' ? ' selected' : '') + '>' + h(t('自动适配探测（推荐）', 'Auto-Detect (Recommended)')) + '</option>'
      + '<option value="http"' + (mheState.transport === 'http' ? ' selected' : '') + '>Streamable HTTP (2025)</option>'
      + '<option value="sse"' + (mheState.transport === 'sse' ? ' selected' : '') + '>Legacy HTTP + SSE</option>'
      + '<option value="ws"' + (mheState.transport === 'ws' ? ' selected' : '') + '>WebSocket (ws / wss)</option>'
      + '<option value="stdio"' + (mheState.transport === 'stdio' ? ' selected' : '') + '>stdio (Local Process)</option>'
      + '</select></div>'
      + '<div class="mhe-field"><label for="mhe-timeout">' + h(t('超时 (秒)', 'Timeout (s)')) + '</label><input id="mhe-timeout" type="number" min="5" max="300" value="' + h(mheState.timeoutSec) + '"></div>'
      + '</div>'
      + '<div class="mhe-field" style="margin-top:10px">'
      + '<div class="mhe-label-row"><label for="mhe-raw-input">' + h(t('接入地址 / 启动命令 / CLI 命令 / 配置片段', 'Endpoint URL / Command / CLI Add / Config Snippet')) + '</label>'
      + '<div class="mhe-fmt-pills">'
      + '<button type="button" class="mhe-fmt-pill" data-mhe-act="fmt-sample" data-sample="https://api.example.com/mcp">HTTP/SSE URL</button>'
      + '<button type="button" class="mhe-fmt-pill" data-mhe-act="fmt-sample" data-sample="ws://127.0.0.1:3001/ws">WS</button>'
      + '<button type="button" class="mhe-fmt-pill" data-mhe-act="fmt-sample" data-sample="npx -y @modelcontextprotocol/server-filesystem D:/work">npx / uvx</button>'
      + '<button type="button" class="mhe-fmt-pill" data-mhe-act="fmt-sample" data-sample=\'{"mcpServers":{"demo":{"url":"https://example.com/mcp"}}}\'>JSON / TOML</button>'
      + '</div></div>'
      + '<textarea id="mhe-raw-input" class="mhe-raw-input" placeholder="https://example.com/mcp  |  ws://127.0.0.1:3001/ws  |  npx -y @modelcontextprotocol/server-filesystem D:/work  |  {&quot;mcpServers&quot;:{...}}">' + h(mheState.rawInput) + '</textarea>'
      + '</div>'
      + renderAuthSection()
      + '<div class="mhe-actions-row">'
      + '<div class="mhe-toggles-inline">'
      + '<label class="mh-chk"><input type="checkbox" id="mhe-auto-attach"' + (mheState.autoAttach ? ' checked' : '') + '><span>' + h(t('自动挂载到多Agent协作与AI对话交接 (*)', 'Auto-attach to Collab & AI Chat (*)')) + '</span></label>'
      + '<label class="mh-chk"><input type="checkbox" id="mhe-allow-write"' + (mheState.allowWrite ? ' checked' : '') + '><span>' + h(t('允许调用写入工具', 'Allow write tools')) + '</span></label>'
      + '</div>'
      + '<div class="mhe-btn-group">'
      + '<button type="button" class="btn sm" data-mhe-act="adapt-probe"' + (mheState.probing ? ' disabled' : '') + '>' + icoSpan(mheState.probing ? 'refresh' : 'compass', mheState.probing) + '<span>' + h(mheState.probing ? t('探测适配中…', 'Probing…') : t('自动识别并探测', 'Auto-Detect & Probe')) + '</span></button>'
      + '<button type="button" class="btn sm primary" data-mhe-act="adapt-save"' + (mheState.probing ? ' disabled' : '') + '>' + icoSpan(mheState.probing ? 'refresh' : 'bolt', mheState.probing) + '<span>' + h(mheState.probing ? t('适配中…', 'Adapting…') : (mheState.editingId ? t('保存并重新探测', 'Save & Re-Probe') : t('自动适配并立即添加', 'Adapt & Add Now'))) + '</span></button>'
      + '</div></div>'
      + (mheState.errMsg ? '<div class="mh-badge err" style="margin-top:8px;white-space:normal">' + h(mheState.errMsg) + '</div>' : '')
      + (mheState.statusMsg ? '<div class="mh-badge ok" style="margin-top:8px;white-space:normal">' + h(mheState.statusMsg) + '</div>' : '')
      + renderPreviewBox()
    ))
    + '</div></div>'
    + discHtml
    + '<div class="card"><div class="card-head">'
    + '<div class="mh-card-title-group"><h3 class="card-title">' + h(t('已接入 MCP 服务器与可用工具目录', 'Registered MCP Servers & Tool Catalog')) + '</h3><span class="mh-count">' + mheState.servers.length + '</span></div>'
    + '<span class="mh-note">' + h(t('点击任意工具可查看 Schema 参数并直接在线试调', 'Click any tool to inspect schema & execute')) + '</span>'
    + '</div><div class="card-body">'
    + (mheState.errMsg ? '<div class="mh-badge err" style="margin-bottom:10px;white-space:normal;display:flex;align-items:center;justify-content:space-between;gap:8px"><span>' + h(mheState.errMsg) + '</span><button type="button" class="btn sm" data-mhe-act="err-dismiss">' + h(t('关闭', 'Dismiss')) + '</button></div>' : '')
    + renderServerCards() + '</div></div>'
    + renderLocalAgentsPanel(isOp)
    + '</div>';
}

function rerender(){
  if(typeof window.mhRenderBodyIfTab === 'function') window.mhRenderBodyIfTab('external');
}

function syncFieldsFromDom(){
  var r = document.getElementById('mhe-raw-input'); if(r) mheState.rawInput = r.value;
  var tr = document.getElementById('mhe-tr'); if(tr) mheState.transport = tr.value;
  var nm = document.getElementById('mhe-name'); if(nm) mheState.name = nm.value;
  var to = document.getElementById('mhe-timeout'); if(to) mheState.timeoutSec = Number(to.value) || 30;
  var kj = document.getElementById('mhe-kv-json'); if(kj) mheState.kvText = kj.value;
  var aa = document.getElementById('mhe-auto-attach'); if(aa) mheState.autoAttach = !!aa.checked;
  var aw = document.getElementById('mhe-allow-write'); if(aw) mheState.allowWrite = !!aw.checked;
}

function bindEvents(bodyEl){
  if(!bodyEl || bodyEl.dataset.mheBound === '1') return;
  bodyEl.dataset.mheBound = '1';
  var toolQTimer = null;
  var agentQTimer = null;
  bodyEl.addEventListener('input', function(ev){
    var target = ev.target;
    if(!target) return;
    if(target.id === 'mhe-agent-q'){
      mheState.agentQuery = target.value || '';
      mheState.agentPage = 1;
      if(agentQTimer) clearTimeout(agentQTimer);
      agentQTimer = setTimeout(function(){
        agentQTimer = null;
        rerenderLocalAgents();
      }, 120);
      return;
    }
    if(target.hasAttribute('data-mhe-kv-k')){
      var ik = Number(target.getAttribute('data-mhe-kv-k'));
      if(mheState.kvRows[ik]) mheState.kvRows[ik].key = target.value;
      return;
    }
    if(target.hasAttribute('data-mhe-kv-v')){
      var iv = Number(target.getAttribute('data-mhe-kv-v'));
      if(mheState.kvRows[iv]) mheState.kvRows[iv].value = target.value;
      return;
    }
    if(target.hasAttribute('data-mhe-tool-q')){
      var sid = target.getAttribute('data-mhe-tool-q');
      mheState.toolQueryBySrv[sid] = target.value || '';
      if(toolQTimer) clearTimeout(toolQTimer);
      toolQTimer = setTimeout(function(){
        rerender();
        var el2 = bodyEl.querySelector('[data-mhe-tool-q="' + sid + '"]');
        if(el2){ el2.focus(); el2.setSelectionRange(el2.value.length, el2.value.length); }
      }, 140);
      return;
    }
    if(target.id === 'mhe-call-args' && mheState.callTarget){
      mheState.callTarget.argsText = target.value;
      return;
    }
    if(target.id === 'mhe-agent-test-prompt' && mheState.agentTestTarget){
      mheState.agentTestTarget.prompt = target.value;
      return;
    }
    if(target.id === 'mhe-kv-json'){
      mheState.kvText = target.value;
      syncKvRowsFromJson();
      return;
    }
    if(target.id && target.id.indexOf('mhe-') === 0) syncFieldsFromDom();
  });
  bodyEl.addEventListener('keydown', function(ev){
    if(ev.target && ev.target.id === 'mhe-agent-test-prompt' && (ev.ctrlKey || ev.metaKey) && ev.key === 'Enter'){
      ev.preventDefault();
      var runBtn = bodyEl.querySelector('[data-mhe-act="run-agent-test"]');
      if(runBtn && !runBtn.disabled) runBtn.click();
    }
  });
  bodyEl.addEventListener('change', function(ev){
    if(ev.target && ev.target.id === 'mhe-agent-ps'){
      var psNext = Number(ev.target.value) || 9;
      mheState.agentPageSize = psNext;
      mheState.agentPage = 1;
      rerenderLocalAgents();
      return;
    }
    if(ev.target && ev.target.hasAttribute('data-mhe-agent-iso')){
      var aid = ev.target.getAttribute('data-mhe-agent-iso');
      var isoVal = ev.target.value;
      mheState.agentBusyIds[aid] = true;
      mheState.agentErrMsg = '';
      rerenderLocalAgents();
      fetchJson('/_board/mcp/admin/external/agents/expose', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify({ id: aid, defaultIsolation: isoVal }) }, 12000)
        .then(function(res){
          delete mheState.agentBusyIds[aid];
          if(res && res.ok && res.body && res.body.ok){
            mheState.localAgents = res.body.agents || mheState.localAgents;
            if(res.body.federationSummary) mheState.federationSummary = res.body.federationSummary;
            var msg = t('已更新默认隔离模式：' + isoVal, 'Updated isolation: ' + isoVal);
            if(typeof toast === 'function') toast(msg);
          }else{
            mheState.agentErrMsg = (res && res.body && res.body.error) || t('更新隔离模式失败', 'Failed to update isolation');
          }
          rerenderLocalAgents({ syncFed: true });
        }).catch(function(err){
          delete mheState.agentBusyIds[aid];
          mheState.agentErrMsg = (err && err.message) || t('请求超时或网络异常', 'Request failed');
          rerenderLocalAgents();
        });
      return;
    }
    if(ev.target && ev.target.id && ev.target.id.indexOf('mhe-') === 0){
      var prevTr = mheState.transport;
      syncFieldsFromDom();
      if(ev.target.id === 'mhe-tr' && prevTr !== mheState.transport) rerender();
    }
  });
  bodyEl.addEventListener('click', function(ev){
    var btn = ev.target.closest('[data-mhe-act]');
    if(!btn) return;
    var act = btn.getAttribute('data-mhe-act');
    var id = btn.getAttribute('data-id') || '';
    syncFieldsFromDom();
    if(act === 'auth-mode'){
      var nextMode = btn.getAttribute('data-mode') || 'kv';
      if(nextMode === 'json' && mheState.authMode !== 'json') syncJsonFromKvRows();
      else if(nextMode === 'kv' && mheState.authMode !== 'kv') syncKvRowsFromJson();
      mheState.authMode = nextMode;
      rerender();
    }
    else if(act === 'kv-add'){
      mheState.kvRows.push({ key: btn.getAttribute('data-k') || '', value: btn.getAttribute('data-v') || '', reveal: true });
      syncJsonFromKvRows();
      rerender();
    }
    else if(act === 'kv-del'){
      var idx = Number(btn.getAttribute('data-idx'));
      mheState.kvRows.splice(idx, 1);
      syncJsonFromKvRows();
      rerender();
    }
    else if(act === 'kv-eye'){
      var eidx = Number(btn.getAttribute('data-idx'));
      if(mheState.kvRows[eidx]) mheState.kvRows[eidx].reveal = !mheState.kvRows[eidx].reveal;
      rerender();
    }
    else if(act === 'kv-format'){
      if(syncKvRowsFromJson()) syncJsonFromKvRows();
      rerender();
    }
    else if(act === 'fmt-sample'){
      var smp = btn.getAttribute('data-sample') || '';
      var inp = document.getElementById('mhe-raw-input');
      if(inp){
        if(!inp.value.trim()){ inp.value = smp; mheState.rawInput = smp; }
        inp.focus();
      }
    }
    else if(act === 'cancel-edit'){ resetForm(); rerender(); }
    else if(act === 'adapt-probe') runAdapt(false);
    else if(act === 'adapt-save'){
      if(mheState.editingId){
        try{
          var kv = activeKvObject();
          var upd = {
            id: mheState.editingId,
            name: String(mheState.name || '').trim(),
            transport: mheState.transport || 'auto',
            autoProbe: mheState.transport === 'auto',
            timeoutSec: Number(mheState.timeoutSec || 30) || 30,
            autoAttach: !!mheState.autoAttach,
            allowWrite: !!mheState.allowWrite,
            probe: true
          };
          if(upd.transport === 'stdio'){
            var toks = String(mheState.rawInput || '').trim().split(/\s+/);
            upd.command = toks[0] || '';
            upd.args = toks.slice(1);
            upd.env = kv;
          }else{
            upd.url = String(mheState.rawInput || '').trim();
            upd.headers = kv;
          }
          saveCandidateDirectly(upd);
        }catch(e){ mheState.errMsg = e.message || String(e); rerender(); }
      }else{
        runAdapt(true);
      }
    }
    else if(act === 'confirm-save' && mheState.preview) saveCandidateDirectly(mheState.preview.candidate || {});
    else if(act === 'clear-preview'){ mheState.preview = null; mheState.previewError = ''; rerender(); }
    else if(act === 'sniff-all') sniffAndImportAll();
    else if(act === 'discover') discoverLocal();
    else if(act === 'close-disc'){ mheState.discOpen = false; rerender(); }
    else if(act === 'import-disc'){ var didx = Number(btn.getAttribute('data-idx')); var item = mheState.discovered[didx]; if(item) importDiscovered([item], didx); }
    else if(act === 'import-all-disc'){ var news = mheState.discovered.filter(function(x){ return !x.alreadyRegistered; }); if(news.length) importDiscovered(news, -2); }
    else if(act === 'refresh-srvs'){ mheState.loading = true; rerender(); loadServers().then(rerender); }
    else if(act === 'copy-ep'){ if(typeof copyText === 'function') copyText(btn.getAttribute('data-val') || '', btn.getAttribute('data-label') || t('地址', 'Endpoint')); }
    else if(act === 'toggle-tools-exp'){ mheState.toolExpandedBySrv[id] = !mheState.toolExpandedBySrv[id]; rerender(); }
    else if(act === 'err-dismiss'){ mheState.errMsg = ''; rerender(); }
    else if(act === 'test-srv'){
      mheState.probingIds[id] = true;
      mheState.errMsg = '';
      rerender();
      fetchJson('/_board/mcp/admin/external/test', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify({ id:id, force:true, autoAdapt:true }) }, 30000)
        .then(function(res){
          delete mheState.probingIds[id];
          if(res && res.ok && res.body && res.body.ok){
            emitServersChanged(res.body.servers || [], res.body);
            var pr = res.body.probe || {};
            mheState.statusMsg = pr.ok ? t('探测成功：' + (pr.tools || []).length + ' 个工具 (' + (pr.latencyMs || 0) + 'ms)', 'Online: ' + (pr.tools || []).length + ' tools') : t('探测失败：' + (pr.error || ''), 'Probe failed: ' + (pr.error || ''));
          }else{
            reportActionErr(res, '探测失败', 'Probe failed');
          }
          rerender();
        }).catch(function(err){ delete mheState.probingIds[id]; reportActionErr({ body:{ error:(err && err.message) || '' } }, '探测请求超时或失败', 'Probe request failed'); rerender(); });
    }
    else if(act === 'toggle-srv' || act === 'toggle-auto'){
      var srv = mheState.servers.find(function(x){ return x.id === id; });
      if(!srv) return;
      mheState.errMsg = '';
      var patch = act === 'toggle-srv' ? { enabled: srv.enabled === false } : { autoAttach: srv.autoAttach === false };
      fetchJson('/_board/mcp/admin/external/save', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify(Object.assign({}, srv, patch)) }, 12000)
        .then(function(res){
          if(res && res.ok && res.body && res.body.ok){ emitServersChanged(res.body.servers || []); }
          else{ reportActionErr(res, '更新服务器状态失败', 'Failed to update server'); }
          rerender();
        }).catch(function(err){ reportActionErr({ body:{ error:(err && err.message) || '' } }, '更新服务器状态失败', 'Failed to update server'); rerender(); });
    }
    else if(act === 'edit-srv'){
      var s = mheState.servers.find(function(x){ return x.id === id; });
      if(!s) return;
      mheState.editingId = s.id;
      mheState.name = s.name || s.id;
      mheState.transport = s.transport || 'http';
      mheState.rawInput = s.transport === 'stdio' ? (s.command + ' ' + (s.args || []).join(' ')).trim() : (s.url || '');
      var kvMap = s.transport === 'stdio' ? (s.env || {}) : (s.headers || {});
      mheState.kvRows = objectToKvRows(kvMap);
      mheState.kvText = JSON.stringify(kvMap, null, 2);
      mheState.kvJsonError = '';
      mheState.timeoutSec = s.timeoutSec || 30;
      mheState.autoAttach = s.autoAttach !== false;
      mheState.allowWrite = s.allowWrite !== false;
      rerender();
    }
    else if(act === 'del-ask'){ mheState.confirmDelId = id; rerender(); }
    else if(act === 'del-cancel'){ mheState.confirmDelId = ''; rerender(); }
    else if(act === 'del-ok'){
      mheState.errMsg = '';
      fetchJson('/_board/mcp/admin/external/delete', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify({ id:id }) }, 10000)
        .then(function(res){
          if(res && res.ok && res.body && res.body.ok){ mheState.confirmDelId = ''; emitServersChanged(res.body.servers || []); }
          else{ reportActionErr(res, '删除服务器失败', 'Failed to delete server'); }
          rerender();
        }).catch(function(err){ reportActionErr({ body:{ error:(err && err.message) || '' } }, '删除服务器失败', 'Failed to delete server'); rerender(); });
    }
    else if(act === 'pick-tool'){
      var tname = btn.getAttribute('data-tool') || '';
      var psrv = mheState.servers.find(function(x){ return x.id === id; }) || {};
      var tmeta = (psrv.tools || []).find(function(x){ return x.name === tname; }) || {};
      var schema = tmeta.inputSchema || { type: 'object', properties: {} };
      mheState.callTarget = {
        serverId: id,
        tool: tname,
        schema: schema,
        desc: tmeta.description || '',
        argsText: templateFromSchema(schema),
        running: false,
        respText: null,
        latencyMs: 0
      };
      rerender();
    }
    else if(act === 'fill-tmpl' && mheState.callTarget){
      mheState.callTarget.argsText = templateFromSchema(mheState.callTarget.schema);
      rerender();
    }
    else if(act === 'close-call'){ mheState.callTarget = null; rerender(); }
    else if(act === 'run-call' && mheState.callTarget){
      var ct = mheState.callTarget;
      var parsedArgs = {};
      try{ parsedArgs = JSON.parse(ct.argsText || '{}'); }catch(e){ ct.respText = t('参数 JSON 格式错误', 'Invalid JSON arguments'); rerender(); return; }
      ct.running = true;
      rerender();
      fetchJson('/_board/mcp/admin/external/call', {
        method: 'POST',
        headers: apiHdrs({ 'Content-Type': 'application/json' }),
        body: JSON.stringify({ serverId: ct.serverId, tool: ct.tool, arguments: parsedArgs })
      }, 35000).then(function(res){
        ct.running = false;
        if(res && res.ok && res.body && res.body.ok){
          ct.respText = res.body.text || '{}';
          ct.latencyMs = res.body.latencyMs || 0;
        }else{
          ct.respText = (res && res.body && res.body.error) || t('调用失败', 'Call failed');
        }
        rerender();
      }).catch(function(err){ ct.running = false; ct.respText = (err && err.message) || 'Error'; rerender(); });
    }
    else if(act === 'toggle-expose' || act === 'toggle-expose-remote'){
      var srvE = mheState.servers.find(function(x){ return x.id === id; });
      if(!srvE) return;
      mheState.exposingIds[id] = true;
      mheState.errMsg = '';
      rerender();
      var epay = act === 'toggle-expose'
        ? { id: id, exposeInGateway: !srvE.exposeInGateway }
        : { id: id, exposeInGateway: true, exposeRemote: !srvE.exposeRemote };
      fetchJson('/_board/mcp/admin/external/expose', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify(epay) }, 20000)
        .then(function(res){
          delete mheState.exposingIds[id];
          if(res && res.ok && res.body && res.body.ok){
            emitServersChanged(res.body.servers || [], res.body);
            var n = res.body.notifiedSessions || 0;
            mheState.statusMsg = t('已更新网关开放状态（已热推送给 ' + n + ' 个活跃外部会话）', 'Updated gateway exposure (notified ' + n + ' session(s))');
            if(typeof toast === 'function') toast(mheState.statusMsg);
          }else{
            reportActionErr(res, '更新网关/远程开放状态失败（管理外部 MCP 需在本机 Cockpit 操作）', 'Failed to update remote exposure');
          }
          rerender();
        }).catch(function(err){ delete mheState.exposingIds[id]; reportActionErr({ body:{ error:(err && err.message) || '' } }, '更新网关开放状态超时或失败', 'Update exposure failed'); rerender(); });
    }
    else if(act === 'expose-all' || act === 'unexpose-all'){
      mheState.batchBusy = true;
      mheState.errMsg = '';
      rerender();
      fetchJson('/_board/mcp/admin/external/expose', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify({ all: true, exposeInGateway: act === 'expose-all' }) }, 25000)
        .then(function(res){
          mheState.batchBusy = false;
          if(res && res.ok && res.body && res.body.ok){
            emitServersChanged(res.body.servers || [], res.body);
            mheState.statusMsg = act === 'expose-all' ? t('已全部开放到 MCP 网关', 'Exposed all local MCPs') : t('已全部收回', 'Unexposed all');
            if(typeof toast === 'function') toast(mheState.statusMsg);
          }else{
            reportActionErr(res, '批量更新网关开放状态失败', 'Batch expose update failed');
          }
          rerender();
        }).catch(function(err){ mheState.batchBusy = false; reportActionErr({ body:{ error:(err && err.message) || '' } }, '批量更新超时或失败', 'Batch request failed'); rerender(); });
    }
    else if(act === 'heal-srv' || act === 'heal-all'){
      if(act === 'heal-srv') mheState.healingIds[id] = true;
      else mheState.batchBusy = true;
      mheState.errMsg = '';
      rerender();
      var hbody = act === 'heal-srv' ? { id: id } : { all: true, includeUnexposed: true };
      fetchJson('/_board/mcp/admin/external/heal', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify(hbody) }, 25000)
        .then(function(res){
          if(act === 'heal-srv') delete mheState.healingIds[id];
          else mheState.batchBusy = false;
          if(res && res.ok && res.body && res.body.ok){
            emitServersChanged(res.body.servers || [], res.body);
            mheState.statusMsg = t('自愈重连完成', 'Self-heal completed');
            if(typeof toast === 'function') toast(mheState.statusMsg);
          }else{
            reportActionErr(res, '自愈重连失败', 'Self-heal failed');
          }
          rerender();
        }).catch(function(err){ if(act === 'heal-srv') delete mheState.healingIds[id]; else mheState.batchBusy = false; reportActionErr({ body:{ error:(err && err.message) || '' } }, '自愈重连超时或失败', 'Self-heal request failed'); rerender(); });
    }
    else if(act === 'toggle-fed-cfg'){ mheState.fedCfgOpenBySrv[id] = !mheState.fedCfgOpenBySrv[id]; rerender(); }
    else if(act === 'toggle-exposed-tool'){
      var srvT = mheState.servers.find(function(x){ return x.id === id; });
      if(!srvT) return;
      var tname2 = btn.getAttribute('data-tool') || '';
      var curList = Array.isArray(srvT.exposedTools) ? srvT.exposedTools.slice() : [];
      var idx2 = curList.indexOf(tname2);
      if(idx2 >= 0) curList.splice(idx2, 1);
      else curList.push(tname2);
      srvT.exposedTools = curList;
      rerender();
    }
    else if(act === 'save-fed-cfg'){
      var srvS = mheState.servers.find(function(x){ return x.id === id; }) || {};
      var alEl = document.getElementById('mhe-fcfg-alias-' + id);
      var coEl = document.getElementById('mhe-fcfg-conc-' + id);
      var hcEl = document.getElementById('mhe-fcfg-hc-' + id);
      var toEl = document.getElementById('mhe-fcfg-to-' + id);
      var remEl = document.getElementById('mhe-fcfg-rem-' + id);
      var wmEl = document.getElementById('mhe-fcfg-warm-' + id);
      var rsEl = document.getElementById('mhe-fcfg-res-' + id);
      var prEl = document.getElementById('mhe-fcfg-prm-' + id);
      var wantRem = remEl ? !!remEl.checked : !!srvS.exposeRemote;
      var fcfg = {
        id: id,
        gatewayAlias: alEl ? alEl.value.trim() : '',
        maxConcurrency: coEl ? (Number(coEl.value) || 8) : 8,
        healthCheckSec: hcEl ? (Number(hcEl.value) || 30) : 30,
        timeoutSec: toEl ? (Number(toEl.value) || 45) : 45,
        exposeRemote: wantRem,
        keepWarm: wmEl ? !!wmEl.checked : true,
        exposeResources: rsEl ? !!rsEl.checked : true,
        exposePrompts: prEl ? !!prEl.checked : true,
        exposedTools: Array.isArray(srvS.exposedTools) ? srvS.exposedTools : []
      };
      if(wantRem) fcfg.exposeInGateway = true;
      mheState.errMsg = '';
      fetchJson('/_board/mcp/admin/external/expose', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify(fcfg) }, 15000)
        .then(function(res){
          if(res && res.ok && res.body && res.body.ok){
            emitServersChanged(res.body.servers || [], res.body);
            mheState.fedCfgOpenBySrv[id] = false;
            mheState.statusMsg = t('已保存开放策略并热更新网关目录', 'Saved federation policy');
            if(typeof toast === 'function') toast(mheState.statusMsg);
          }else{
            reportActionErr(res, '保存开放策略失败', 'Failed to save policy');
          }
          rerender();
        }).catch(function(err){ reportActionErr({ body:{ error:(err && err.message) || '' } }, '保存开放策略超时或失败', 'Save policy failed'); rerender(); });
    }
    else if(act === 'agent-flt'){
      mheState.agentFilter = btn.getAttribute('data-flt') || 'all';
      mheState.agentPage = 1;
      rerenderLocalAgents();
    }
    else if(act === 'agent-q-clear'){
      mheState.agentQuery = '';
      mheState.agentPage = 1;
      rerenderLocalAgents();
      var qEl = document.getElementById('mhe-agent-q');
      if(qEl) qEl.focus();
    }
    else if(act === 'agent-reset-flt'){
      mheState.agentFilter = 'all';
      mheState.agentQuery = '';
      mheState.agentPage = 1;
      rerenderLocalAgents();
    }
    else if(act === 'agent-page'){
      var nextPg = Number(btn.getAttribute('data-page')) || 1;
      mheState.agentPage = nextPg;
      rerenderLocalAgents();
      var agCard = document.getElementById('mhe-local-agents-card');
      if(agCard && typeof agCard.getBoundingClientRect === 'function'){
        var rect = agCard.getBoundingClientRect();
        if(rect.top < 0 && typeof agCard.scrollIntoView === 'function'){
          agCard.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }
      }
    }
    else if(act === 'agent-err-dismiss'){
      mheState.agentErrMsg = '';
      rerenderLocalAgents();
    }
    else if(act === 'agent-expose-all' || act === 'agent-unexpose-all'){
      if(mheState.agentBatchBusy) return;
      var wantExp = act === 'agent-expose-all';
      mheState.agentBatchBusy = true;
      mheState.agentErrMsg = '';
      rerenderLocalAgents();
      fetchJson('/_board/mcp/admin/external/agents/expose', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify({ all: true, exposed: wantExp }) }, 20000)
        .then(function(res){
          mheState.agentBatchBusy = false;
          if(res && res.ok && res.body && res.body.ok){
            mheState.localAgents = res.body.agents || mheState.localAgents;
            if(res.body.federationSummary) mheState.federationSummary = res.body.federationSummary;
            var aff = res.body.affectedCount != null ? res.body.affectedCount : 0;
            var msg = wantExp
              ? t('已开放 ' + aff + ' 个已就绪本机 Agent 到网关', 'Exposed ' + aff + ' ready local agent(s)')
              : t('已收回 ' + aff + ' 个本机 Agent（通知 ' + (res.body.notifiedSessions || 0) + ' 个会话）', 'Unexposed ' + aff + ' local agent(s)');
            if(typeof toast === 'function') toast(msg);
          }else{
            mheState.agentErrMsg = (res && res.body && res.body.error) || t('批量更新本机 Agent 状态失败', 'Batch update failed');
          }
          rerenderLocalAgents({ syncFed: true });
        }).catch(function(err){
          mheState.agentBatchBusy = false;
          mheState.agentErrMsg = (err && err.message) || t('批量操作请求超时或失败', 'Batch request failed');
          rerenderLocalAgents();
        });
    }
    else if(act === 'toggle-agent-expose' || act === 'toggle-agent-remote' || act === 'toggle-agent-write'){
      var ag = (mheState.localAgents || []).find(function(x){ return x.id === id; });
      if(!ag || mheState.agentBusyIds[id] || mheState.agentBatchBusy) return;
      var apay = { id: id };
      if(act === 'toggle-agent-expose') apay.exposed = !ag.exposed;
      else if(act === 'toggle-agent-remote'){ apay.exposed = true; apay.exposeRemote = !ag.exposeRemote; }
      else apay.allowWrite = (ag.allowWrite === false);
      mheState.agentBusyIds[id] = true;
      mheState.agentErrMsg = '';
      rerenderLocalAgents();
      fetchJson('/_board/mcp/admin/external/agents/expose', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify(apay) }, 12000)
        .then(function(res){
          delete mheState.agentBusyIds[id];
          if(res && res.ok && res.body && res.body.ok){
            mheState.localAgents = res.body.agents || [];
            if(res.body.federationSummary) mheState.federationSummary = res.body.federationSummary;
            var msg = t('已更新本机 Agent 网关开放状态（通知 ' + (res.body.notifiedSessions || 0) + ' 个会话）', 'Updated local agent exposure');
            mheState.statusMsg = msg;
            if(typeof toast === 'function') toast(msg);
          }else{
            mheState.agentErrMsg = (res && res.body && res.body.error) || t('更新本机 Agent 状态失败', 'Failed to update agent');
          }
          rerenderLocalAgents({ syncFed: true });
        }).catch(function(err){
          delete mheState.agentBusyIds[id];
          mheState.agentErrMsg = (err && err.message) || t('请求超时或网络异常', 'Request failed');
          rerenderLocalAgents();
        });
    }
    else if(act === 'toggle-agent-cfg'){
      mheState.agentCfgOpenById[id] = !mheState.agentCfgOpenById[id];
      rerenderLocalAgents();
    }
    else if(act === 'save-agent-cfg'){
      if(mheState.agentBusyIds[id]) return;
      var aEl = document.getElementById('mhe-acfg-alias-' + id);
      var cEl = document.getElementById('mhe-acfg-conc-' + id);
      var tEl = document.getElementById('mhe-acfg-to-' + id);
      var conc = Math.max(1, Math.min(6, Number(cEl ? cEl.value : 2) || 2));
      var toSec = Math.max(15, Math.min(600, Number(tEl ? tEl.value : 180) || 180));
      var acfg = {
        id: id,
        alias: aEl ? aEl.value.trim() : '',
        maxConcurrency: conc,
        timeoutSec: toSec
      };
      mheState.agentBusyIds[id] = true;
      mheState.agentErrMsg = '';
      rerenderLocalAgents();
      fetchJson('/_board/mcp/admin/external/agents/expose', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify(acfg) }, 12000)
        .then(function(res){
          delete mheState.agentBusyIds[id];
          if(res && res.ok && res.body && res.body.ok){
            mheState.localAgents = res.body.agents || mheState.localAgents;
            if(res.body.federationSummary) mheState.federationSummary = res.body.federationSummary;
            mheState.agentCfgOpenById[id] = false;
            if(typeof toast === 'function') toast(t('已保存 Agent 策略配置', 'Saved agent policy'));
          }else{
            mheState.agentErrMsg = (res && res.body && res.body.error) || t('保存 Agent 策略失败', 'Failed to save policy');
          }
          rerenderLocalAgents({ syncFed: true });
        }).catch(function(err){
          delete mheState.agentBusyIds[id];
          mheState.agentErrMsg = (err && err.message) || t('保存超时或失败', 'Save failed');
          rerenderLocalAgents();
        });
    }
    else if(act === 'open-agent-test'){
      if(mheState.agentTestTarget && mheState.agentTestTarget.id === id){
        mheState.agentTestTarget = null;
      }else{
        var agT = (mheState.localAgents || []).find(function(x){ return x.id === id; }) || { id: id, name: id };
        mheState.agentTestTarget = { id: id, name: agT.name, prompt: '', running: false, respText: null, isError: false, latencyMs: 0 };
      }
      rerenderLocalAgents();
    }
    else if(act === 'close-agent-test'){ mheState.agentTestTarget = null; rerenderLocalAgents(); }
    else if(act === 'run-agent-test' && mheState.agentTestTarget){
      var at = mheState.agentTestTarget;
      if(!String(at.prompt || '').trim()){
        at.isError = true;
        at.respText = t('请输入测试任务内容', 'Enter a prompt first');
        rerenderLocalAgents();
        return;
      }
      at.running = true;
      at.isError = false;
      rerenderLocalAgents();
      fetchJson('/_board/mcp/admin/external/agents/test', { method:'POST', headers:apiHdrs({'Content-Type':'application/json'}), body:JSON.stringify({ id: at.id, prompt: at.prompt, wait: true, timeoutSec: 90 }) }, 95000)
        .then(function(res){
          at.running = false;
          if(res && res.ok && res.body && res.body.ok){
            at.latencyMs = res.body.latencyMs || 0;
            at.isError = !!res.body.isError;
            at.respText = JSON.stringify(res.body.result || {}, null, 2);
            if(Array.isArray(res.body.agents)) mheState.localAgents = res.body.agents;
          }else{
            at.isError = true;
            at.respText = (res && res.body && res.body.error) || t('调用失败', 'Test failed');
          }
          rerenderLocalAgents();
        }).catch(function(err){
          at.running = false;
          at.isError = true;
          at.respText = (err && err.message) || 'Error';
          rerenderLocalAgents();
        });
    }
  });
}

function isBusyEditing(){
  if(mheState.callTarget || mheState.agentTestTarget || mheState.batchBusy || mheState.agentBatchBusy) return true;
  if(Object.keys(mheState.fedCfgOpenBySrv || {}).some(function(k){ return !!mheState.fedCfgOpenBySrv[k]; })) return true;
  if(Object.keys(mheState.agentCfgOpenById || {}).some(function(k){ return !!mheState.agentCfgOpenById[k]; })) return true;
  if(Object.keys(mheState.agentBusyIds || {}).some(function(k){ return !!mheState.agentBusyIds[k]; })) return true;
  var body = document.getElementById('mh-body');
  if(body && body.querySelector('.ui-sel.is-open')) return true;
  return false;
}

window.MhExternal = {
  state: mheState,
  loadServers: loadServers,
  render: render,
  bindEvents: bindEvents,
  isBusyEditing: isBusyEditing
};
})();
