/* 网关左侧「设置」页面：模型配置、置顶/默认压缩策略（CLI vs API）与常用工作台偏好 */
(function() {
'use strict';

var SETTINGS_KEY = 'allharness.cockpit.settings';
var LEGACY_COCKPIT_PFX = 'flow' + 'ops.cockpit.';
var DEFAULT_SETTINGS = {
  pinnedBackend: 'auto',       // 'auto' | 'api' | 'cli'
  pinnedCliHarness: '',        // '' = 自动首个可用 CLI，否则指定 harness id
  compressKind: 'handoff',     // 'handoff' | 'full'
  compressMode: 'balanced',    // 'compact' | 'balanced' | 'detailed'
  chatCompressBackend: 'api',  // 'api' | 'instant'
  includeCurrentChat: true,
  includeAttachments: true,
  includeIntent: true,
  defaultView: 'tasks',
  defaultTaskFilter: '',
  pollMs: 10000
};

var TOKEN_DEFAULTS = {
  output: 25000,
  outputMax: 1048576,
  context: 1048576,
  contextMax: 4194304
};

var MODEL_PRESETS = [
  { label: 'DeepSeek', name: 'DeepSeek V4.1 Flash', model: 'deepseek-flash', baseUrl: 'https://api.deepseek.com/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 1048576, temperature: 0.2 },
  { label: 'OpenAI', name: 'GPT-6.2 Sol', model: 'gpt-6.2-sol', baseUrl: 'https://api.openai.com/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 1050000, temperature: 1.0 },
  { label: 'Kimi / Moonshot', name: 'Kimi K3.1 Pro', model: 'kimi-k3.1-pro', baseUrl: 'https://api.moonshot.ai/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 1048576, temperature: 1.0 },
  { label: '智谱 GLM', name: 'GLM-5.3', model: 'glm-5.3', baseUrl: 'https://open.bigmodel.cn/api/paas/v4', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 1048576, temperature: 1.0 },
  { label: 'Ollama 本地', name: 'Ollama Local', model: 'qwen2.5:14b', baseUrl: 'http://127.0.0.1:11434/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 131072, temperature: 0.2 },
  { label: '本机代理 / vLLM', name: 'Local OpenAI Proxy', model: 'gpt-4o', baseUrl: 'http://127.0.0.1:8000/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: TOKEN_DEFAULTS.context, temperature: 0.2 }
];

function gwsCompactTokens(value) {
  var n = Math.max(0, Number(value) || 0);
  if (n && n % 1048576 === 0) return String(n / 1048576) + 'M';
  if (n && n % 1024 === 0) return String(n / 1024) + 'K';
  if (n >= 1000000) return String(parseFloat((n / 1000000).toFixed(2))) + 'M';
  if (n >= 1000) return String(parseFloat((n / 1000).toFixed(1))) + 'K';
  return String(n);
}

function gwsTokenMeta(p) {
  return gwsText('输出 ', 'out ') + gwsCompactTokens(p && p.maxTokens) + ' · ' + gwsText('上下文 ', 'ctx ') + gwsCompactTokens(p && p.contextTokens);
}

var gwsEditProviderId = '';
var gwsTestStatus = { id: '', ok: null, text: '' };
var gwsProviders = [];
var gwsRecognizedProjects = [];
var gwsProvidersLoading = false;
var gwsProvidersLoadedOnce = false;
var gwsProvidersError = '';
var gwsProvidersForbidden = false;
var gwsOaiDraft = null;
var gwsOaiFormReset = false;
var gwsActiveTab = (function() { try { return localStorage.getItem('allharness.cockpit.settingsTab') || localStorage.getItem(LEGACY_COCKPIT_PFX + 'settingsTab') || 'models'; } catch (e) { return 'models'; } })();
var gwsAuthStatus = null;
var gwsAuthLoading = false;
var gwsPwdFeedback = { ok: null, text: '' };
var gwsLogoutBusy = false;

function gwsText(zh, en) {
  return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh;
}

function gwGetSettings() {
  var raw = {};
  try {
    raw = JSON.parse(localStorage.getItem(SETTINGS_KEY) || localStorage.getItem(LEGACY_COCKPIT_PFX + 'settings') || '{}') || {};
  } catch (e) {
    raw = {};
  }
  return Object.assign({}, DEFAULT_SETTINGS, raw);
}

function gwSaveSettings(patch) {
  var next = Object.assign(gwGetSettings(), patch || {});
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
  } catch (e) {}
  gwSyncCmpState(next);
  gwUpdateNavBadge();
  return next;
}

function gwSyncCmpState(s) {
  if (typeof cmpState === 'undefined') return;
  s = s || gwGetSettings();
  cmpState.mode = s.compressMode || 'balanced';
  cmpState.includeCurrentChat = s.includeCurrentChat !== false;
  cmpState.includeAttachments = s.includeAttachments !== false;
  cmpState.includeIntent = s.includeIntent !== false;
  if (typeof cmpRenderPanel === 'function') cmpRenderPanel();
}

function gwUpdateNavBadge() {
  var nb = document.getElementById('nb-settings');
  if (!nb) return;
  var s = gwGetSettings();
  var count = gwsProviderList().length;
  var tag = s.pinnedBackend === 'cli' ? 'CLI' : (s.pinnedBackend === 'api' ? 'API' : 'AUTO');
  nb.textContent = count > 0 ? (tag + '·' + count) : tag;
}

function gwsCliHarnesses() {
  var items = (typeof state !== 'undefined' && state.harnesses && Array.isArray(state.harnesses.items)) ? state.harnesses.items : [];
  return items.filter(function(h) { return h && h.kind === 'cli'; });
}

function gwsProviderList() {
  return (typeof cmpState !== 'undefined' && Array.isArray(cmpState.providers)) ? cmpState.providers : gwsProviders;
}


function gwsKeyMeta(p) {
  if (p && p.hasApiKey) {
    var masked = p.apiKeyMasked || 'Key';
    return masked + ' · ' + gwsText('永久保存', 'stored permanently');
  }
  if (p && p.apiKeyExpired) return gwsText('密钥需重新输入', 'key must be re-entered');
  return 'No Key';
}

function gwsApplyProviders(items) {
  gwsProviders = items || [];
  gwsProvidersLoadedOnce = true;
  gwsProvidersError = '';
  gwsProvidersForbidden = false;
  if (typeof cmpState !== 'undefined') {
    cmpState.providers = gwsProviders;
    cmpState.loaded = true;
    var compList = gwsProviders.filter(function(p) { return p.useForCompression !== false; });
    if (!cmpState.selectedProviderId || !compList.some(function(p) { return p.id === cmpState.selectedProviderId; })) {
      var def = compList.find(function(p) { return p.isDefaultCompressor; }) || compList[0];
      cmpState.selectedProviderId = def ? def.id : '';
    }
    if (typeof cmpRenderPanel === 'function') cmpRenderPanel();
  }
}

function gwsFailProviders(res) {
  // 403 且没拿到后端 hint 时（票据失效会落在路由前的通用 403），
  // 再探一次会话角色，把「只读会话 / 会话失效 / 走了代理」分开定性。
  gwsProvidersForbidden = !!(res && res.status === 403);
  var detail = (res && res.body && res.body.error) || (res && res.error) || '';
  var code = res && res.status ? ('HTTP ' + res.status) : '';
  var base = detail || code || gwsText('读取失败', 'load failed');
  var finalize = function(extra) {
    gwsProvidersError = base + (extra ? ' — ' + extra : '');
    gwUpdateNavBadge();
    if (typeof state !== 'undefined' && state.view === 'settings') gwsRender();
  };
  var hint = (res && res.body && res.body.hint) || '';
  if (hint) { finalize(hint); return; }
  if (!gwsProvidersForbidden) { finalize(''); return; }
  fetchJson('/_board/api/session', { headers: headers() }, 5000).then(function(s) {
    var role = s && s.ok && s.body ? s.body.role : '';
    if (role === 'viewer') {
      finalize(gwsText('当前是只读会话，请用 operator 密码重新解锁', 'Read-only session; re-unlock with the operator password'));
    } else if (role === 'operator') {
      finalize('');
    } else {
      finalize(gwsText('会话失效或未登录，请重新解锁', 'Session invalid; please unlock again'));
    }
  }, function() { finalize(''); });
}

function gwsLoadProviders(force) {
  // 模型配置必须自行抓取并保留失败原因：cmpLoadProviders 对非 ok 响应静默跳过，
  // 「无权读取 / 网关超时」会被渲染成「暂未配置」，看起来像已保存的配置丢失。
  if (gwsProvidersLoading) return Promise.resolve();
  var ready = gwsProvidersLoadedOnce || (typeof cmpState !== 'undefined' && cmpState.loaded === true);
  if (ready && !force) return Promise.resolve();
  gwsProvidersLoading = true;
  return fetchJson('/_board/api/openai-providers', { headers: headers() }, 8000).then(function(res) {
    gwsProvidersLoading = false;
    if (res && res.ok && res.body && res.body.ok) {
      gwsRecognizedProjects = Array.isArray(res.body.recognizedProjects) ? res.body.recognizedProjects : [];
      gwsApplyProviders(res.body.items || []);
      gwUpdateNavBadge();
      if (typeof state !== 'undefined' && state.view === 'settings') gwsRender();
    } else {
      gwsFailProviders(res);
    }
  }).catch(function(err) {
    gwsProvidersLoading = false;
    gwsProvidersForbidden = false;
    gwsProvidersError = (err && err.message) ? err.message : gwsText('读取失败', 'load failed');
    gwUpdateNavBadge();
    if (typeof state !== 'undefined' && state.view === 'settings') gwsRender();
  });
}

function gwsOaiField(id) {
  var el = document.getElementById(id);
  return el ? String(el.value || '') : '';
}

function gwsOaiChecked(id, dflt) {
  var el = document.getElementById(id);
  return el ? !!el.checked : !!dflt;
}

function gwsCaptureOaiForm() {
  // 整页 innerHTML 重建前的快照：异步加载回填也会触发 gwsRender，
  // 不先把表单值存下来，用户输入到一半的模型 ID / Base URL / API Key 会被直接抹掉。
  if (!document.getElementById('gws-oai-id')) return;
  gwsOaiDraft = {
    id: gwsOaiField('gws-oai-id'),
    name: gwsOaiField('gws-oai-name'),
    model: gwsOaiField('gws-oai-model'),
    url: gwsOaiField('gws-oai-url'),
    key: gwsOaiField('gws-oai-key'),
    temp: gwsOaiField('gws-oai-temp'),
    maxtok: gwsOaiField('gws-oai-maxtok'),
    ctx: gwsOaiField('gws-oai-context'),
    stream: gwsOaiChecked('gws-oai-stream', true),
    chat: gwsOaiChecked('gws-oai-chat', true),
    comp: gwsOaiChecked('gws-oai-comp', true),
    def: gwsOaiChecked('gws-oai-def', false)
  };
}

function gwsRender() {
  var root = document.getElementById('gw-settings-root');
  if (!root) return;
  var provReady = gwsProvidersLoadedOnce || (typeof cmpState !== 'undefined' && cmpState.loaded === true);
  if (!provReady && !gwsProvidersError) gwsLoadProviders(false);
  // 先取回用户还在编辑的表单，再算这次的编辑上下文；草稿 id 不匹配说明换过编辑对象。
  if (gwsOaiFormReset) { gwsOaiFormReset = false; gwsOaiDraft = null; }
  else { gwsCaptureOaiForm(); }
  var s = gwGetSettings();
  var providers = gwsProviderList();
  var curProv = gwsEditProviderId ? providers.find(function(p) { return p.id === gwsEditProviderId; }) : null;
  if (gwsOaiDraft && gwsOaiDraft.id !== (curProv ? curProv.id : '')) gwsOaiDraft = null;
  var draftMatch = gwsOaiDraft ? gwsOaiDraft : null;
  var fvName = draftMatch ? draftMatch.name : (curProv ? curProv.name : '');
  var fvModel = draftMatch ? draftMatch.model : (curProv ? curProv.model : '');
  var fvUrl = draftMatch ? draftMatch.url : (curProv ? curProv.baseUrl : '');
  var fvKey = draftMatch ? draftMatch.key : '';
  var fvTemp = draftMatch && draftMatch.temp !== '' ? draftMatch.temp : (curProv ? curProv.temperature : 0.2);
  var fvMaxtok = draftMatch && draftMatch.maxtok !== '' ? draftMatch.maxtok : (curProv ? curProv.maxTokens : TOKEN_DEFAULTS.output);
  var fvCtx = draftMatch && typeof draftMatch.ctx === 'string' && draftMatch.ctx !== '' ? draftMatch.ctx : (curProv ? curProv.contextTokens : TOKEN_DEFAULTS.context);
  var ckStream = draftMatch ? draftMatch.stream : (!curProv || curProv.stream !== false);
  var ckChat = draftMatch ? draftMatch.chat : (!curProv || curProv.useForChat !== false);
  var ckComp = draftMatch ? draftMatch.comp : (!curProv || curProv.useForCompression !== false);
  // 新增第一个模型时默认勾选「设为默认压缩」：后端只在字段缺省时才自动置默认，
  // 之前这里恒发 false 导致首个配置永远没有默认压缩入口。
  var ckDef = draftMatch ? draftMatch.def : (curProv ? !!curProv.isDefaultCompressor : providers.length === 0);
  var cliAll = gwsCliHarnesses();
  var cliAvail = cliAll.filter(function(h) { return h.available; });
  var curAgent = '';
  try { curAgent = localStorage.getItem('allharness.cockpit.agent') || localStorage.getItem(LEGACY_COCKPIT_PFX + 'agent') || 'gateway-operator'; } catch (e) { curAgent = 'gateway-operator'; }
  var curTheme = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
  var curLang = (typeof state !== 'undefined' && state.lang === 'en') ? 'en' : 'zh';
  var railCollapsed = document.getElementById('app-shell') && document.getElementById('app-shell').classList.contains('rail-collapsed');

  var backendCards = [
    {
      id: 'auto',
      zh: '自动优选', en: 'Auto',
      descZh: '已配置 API 模型时优先走流式 API，未配置则自动回退本机 CLI',
      descEn: 'Prefer API if configured; fall back to local CLI automatically'
    },
    {
      id: 'api',
      zh: '大模型 API', en: 'Model API',
      descZh: '置顶/卡片压缩默认使用 OpenAI 兼容 API（支持 SSE 流式与微调）',
      descEn: 'Use OpenAI-compatible API with SSE streaming by default'
    },
    {
      id: 'cli',
      zh: '本机 CLI', en: 'Local CLI',
      descZh: '置顶/卡片压缩默认调用本机 CLI（免 API Key，直接复用本机额度）',
      descEn: 'Use local CLI harness without extra API key'
    }
  ];

  var cliOpts = '<option value="">' + esc(gwsText('自动选择首个可用 CLI', 'Auto-select first available CLI')) + '</option>' +
    cliAll.map(function(h) {
      var label = (h.label || h.id) + (h.effectiveModel ? (' · ' + h.effectiveModel) : '') + (h.available ? '' : gwsText(' (未检测到)', ' (unavailable)'));
      return '<option value="' + esc(h.id) + '"' + (s.pinnedCliHarness === h.id ? ' selected' : '') + '>' + esc(label) + '</option>';
    }).join('');

  var provListHtml;
  if (providers.length) {
    provListHtml = providers.map(function(p) {
        var badges =
          (p.isDefaultCompressor ? '<span class="chip green">' + esc(gwsText('默认压缩', 'Default')) + '</span>' : '') +
          (p.useForChat !== false ? '<span class="chip blue">' + esc(gwsText('对话流式', 'Chat')) + '</span>' : '') +
          (p.useForCompression !== false ? '<span class="chip">' + esc(gwsText('上下文压缩', 'Compress')) + '</span>' : '');
        return '<div class="gws-oai-card' + (curProv && curProv.id === p.id ? ' editing' : '') + '">' +
          '<div class="gws-oai-main">' +
            '<div class="gws-oai-name">' + esc(p.name || p.model) + ' ' + badges + '</div>' +
            '<div class="gws-oai-meta">' + esc(p.model + ' · ' + p.baseUrl + ' · ' + gwsTokenMeta(p) + ' · ' + gwsKeyMeta(p)) + '</div>' +
          '</div>' +
          '<div class="gws-oai-acts">' +
            (!p.isDefaultCompressor ? '<button type="button" class="btn sm" data-gws-def="' + esc(p.id) + '">' + esc(gwsText('设为默认', 'Default')) + '</button>' : '') +
            '<button type="button" class="btn sm" data-gws-test-id="' + esc(p.id) + '">' + esc(gwsText('测速', 'Test')) + '</button>' +
            '<button type="button" class="btn sm" data-gws-edit="' + esc(p.id) + '">' + esc(gwsText('编辑', 'Edit')) + '</button>' +
            '<button type="button" class="btn sm red" data-gws-del="' + esc(p.id) + '">' + esc(gwsText('删', 'Del')) + '</button>' +
          '</div>' +
        '</div>';
      }).join('');
  } else if (gwsProvidersError) {
    provListHtml = '<div class="empty">' +
      '<div>' + esc(gwsText('模型配置读取失败：', 'Failed to load model config: ') + gwsProvidersError) + '</div>' +
      '<div style="margin-top:6px">' +
        '<button type="button" class="btn sm" data-gws-prov-retry="1">' + esc(gwsText('重试', 'Retry')) + '</button>' +
        (gwsProvidersForbidden ? '<button type="button" class="btn sm" data-gws-prov-relock="1" style="margin-left:6px">' + esc(gwsText('重新解锁', 'Re-unlock')) + '</button>' : '') +
        '<span class="dim" style="margin-left:8px;font-size:11.5px">' + esc(gwsText('查看列表只需已登录会话；新增/修改/测试模型需要 operator 会话。', 'Any signed-in session can view; add/edit/test requires an operator session.')) + '</span>' +
      '</div>' +
    '</div>';
  } else {
    provListHtml = '<div class="empty">' + esc(
      gwsProvidersLoading
        ? gwsText('正在读取模型配置…', 'Loading model config…')
        : gwsText('暂未配置 OpenAI 兼容模型，可在下方选择预设或手动新增。', 'No OpenAI-compatible models configured yet. Pick a preset or add one below.')
    ) + '</div>';
  }

  var presetHtml = MODEL_PRESETS.map(function(pr, idx) {
    return '<button type="button" class="gws-preset-btn" data-gws-preset="' + idx + '">' + esc(pr.label) + '</button>';
  }).join('');

  var testResHtml = '<span id="gws-oai-test-res" class="mono" style="font-size:11.5px;color:' +
    (gwsTestStatus.ok === true ? '#10b981' : (gwsTestStatus.ok === false ? '#ef4444' : 'var(--dim)')) + '">' +
    esc(gwsTestStatus.text || '') + '</span>';

  var cliPillsHtml = cliAll.length
    ? cliAll.map(function(h) {
        return '<span class="gws-cli-pill"><span class="gws-cli-dot' + (h.available ? ' ok' : '') + '"></span>' +
          '<b>' + esc(h.label || h.id) + '</b>' +
          (h.effectiveModel ? '<span class="dim mono">' + esc(h.effectiveModel) + '</span>' : '') +
          '</span>';
      }).join('')
    : '<span class="dim" style="font-size:12px">' + esc(gwsText('尚未探测到 CLI，点击右侧探测按钮刷新。', 'No CLIs probed yet.')) + '</span>';

  var tabs = [
    { id: 'models', zh: '大模型 API 配置', en: 'Model APIs' },
    { id: 'compression', zh: '置顶与压缩引擎 (CLI / API)', en: 'Compression (CLI / API)' },
    { id: 'preferences', zh: '工作台与常用偏好', en: 'Workbench & Preferences' },
    { id: 'security', zh: '访问密码与安全', en: 'Access & Password' }
  ];
  if (!tabs.some(function(tb) { return tb.id === gwsActiveTab; })) gwsActiveTab = 'models';
  if (gwsActiveTab === 'security' && !gwsAuthStatus && !gwsAuthLoading) {
    gwsLoadAuthStatus();
  }

  var recProjects = gwsRecognizedProjects || [];
  var recProjHtml = recProjects.length ? (
    '<div class="gws-proj-strip">' +
      '<div class="gws-proj-strip-head">' +
        '<span>' + esc(gwsText('已自动识别 ' + recProjects.length + ' 个网关导入项目（全局模型自动感知）', 'Auto-recognized ' + recProjects.length + ' imported projects')) + '</span>' +
        '<span class="chip blue">' + esc(gwsText('全局上下文联动', 'Auto Context')) + '</span>' +
      '</div>' +
      '<div class="gws-proj-pills">' +
        recProjects.slice(0, 8).map(function(rp) {
          var tip = [rp.label || rp.key, rp.stack || '', rp.openUrl || rp.rootPath || ''].filter(Boolean).join(' · ');
          var dot = '<span class="gws-proj-pill-dot' + (rp.running ? ' on' : '') + '"></span>';
          var txt = esc((rp.label || rp.key) + (rp.upstreamPort ? (' :' + rp.upstreamPort) : ''));
          if (rp.running && rp.openUrl) {
            return '<a class="gws-proj-pill" href="' + esc(rp.openUrl) + '" target="_blank" rel="noopener" title="' + esc(tip) + '">' + dot + txt + '</a>';
          }
          return '<span class="gws-proj-pill" title="' + esc(tip) + '">' + dot + txt + '</span>';
        }).join('') +
        (recProjects.length > 8 ? '<span class="gws-proj-pill">+' + (recProjects.length - 8) + '</span>' : '') +
      '</div>' +
    '</div>'
  ) : '';

  var modelsCardHtml =
    '<div class="card">' +
      '<div class="card-head">' +
        '<div class="card-title">' + esc(gwsText('OpenAI 兼容 API 模型配置', 'OpenAI-Compatible API Models')) + '</div>' +
        '<div class="card-meta" style="display:flex;gap:8px;align-items:center">' +
          '<span>' + esc(gwsText('已配置 ' + providers.length + ' 个', providers.length + ' configured')) + '</span>' +
          '<button type="button" class="btn sm primary" id="gws-oai-new">+ ' + esc(gwsText('新增模型', 'Add Model')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div class="gws-card-body">' +
        recProjHtml +
        '<div class="gws-oai-list">' + provListHtml + '</div>' +
        '<div class="gws-presets">' +
          '<span class="gws-preset-lab">' + esc(gwsText('快速填充预设：', 'Quick Presets:')) + '</span>' +
          presetHtml +
        '</div>' +
        '<div class="gws-form" id="gws-oai-form">' +
          '<input type="hidden" id="gws-oai-id" value="' + esc(curProv ? curProv.id : '') + '">' +
          '<div class="gws-field"><label>' + esc(gwsText('配置名称', 'Display Name')) + '</label><input id="gws-oai-name" autocomplete="off" value="' + esc(fvName) + '" placeholder="' + esc(gwsText('例如：DeepSeek V4.1（可留空）', 'e.g. DeepSeek V4.1 (optional)')) + '"></div>' +
          '<div class="gws-field"><label>' + esc(gwsText('模型 ID *', 'Model ID *')) + '</label><input id="gws-oai-model" autocomplete="off" value="' + esc(fvModel) + '" placeholder="' + esc(gwsText('必填，如 deepseek-chat / gpt-4o-mini', 'Required, e.g. deepseek-chat')) + '"></div>' +
          '<div class="gws-field full"><label>' + esc(gwsText('API Base URL *（兼容 OpenAI /v1/chat/completions）', 'API Base URL *')) + '</label><input id="gws-oai-url" autocomplete="off" value="' + esc(fvUrl) + '" placeholder="' + esc(gwsText('必填，如 https://api.deepseek.com/v1 或 http://127.0.0.1:8317/v1', 'Required, e.g. https://api.deepseek.com/v1')) + '"></div>' +
          '<div class="gws-field full"><label>' + esc(gwsText('API Key（保存后永久保留在网关本机；编辑时留空则继续沿用原密钥）', 'API Key (stored permanently on this gateway; leave blank to keep the existing key)')) + '</label>' +
            '<div class="gws-key-wrap">' +
              '<input id="gws-oai-key" type="password" autocomplete="new-password" value="' + esc(fvKey) + '" placeholder="' + esc(curProv && curProv.hasApiKey ? curProv.apiKeyMasked : 'sk-...') + '">' +
              '<button type="button" class="btn sm" id="gws-toggle-key">' + esc(gwsText('显示', 'Show')) + '</button>' +
            '</div>' +
          '</div>' +
          '<div class="gws-field"><label>' + esc(gwsText('温度 (Temperature)', 'Temperature')) + '</label><input id="gws-oai-temp" type="number" step="0.1" min="0" max="2" value="' + esc(fvTemp) + '"></div>' +
          '<div class="gws-field"><label>' + esc(gwsText('单次输出 Token 预算（默认 25K）', 'Output Token Budget (default 25K)')) + '</label><input id="gws-oai-maxtok" type="number" min="128" max="' + TOKEN_DEFAULTS.outputMax + '" step="1" value="' + esc(fvMaxtok) + '"></div>' +
          '<div class="gws-field"><label>' + esc(gwsText('模型上下文窗口 Token（支持 1M+）', 'Context Window Tokens (1M+ ready)')) + '</label><input id="gws-oai-context" type="number" min="4096" max="' + TOKEN_DEFAULTS.contextMax + '" step="1" value="' + esc(fvCtx) + '"></div>' +
          '<div class="gws-field"><label>' + esc(gwsText('Token 设计说明', 'Token Budget Note')) + '</label><div class="dim" style="font-size:11.5px;line-height:1.55;padding-top:7px">' + esc(gwsText('输出预算是单次回复上限；上下文窗口是输入+输出总容量。高输出会按模型报错自动协商降级。', 'Output budget caps one response; context is input+output capacity. Oversized output is negotiated down on provider errors.')) + '</div></div>' +
          '<div class="full gws-checks">' +
            '<label><input type="checkbox" id="gws-oai-stream"' + (ckStream ? ' checked' : '') + '> ' + esc(gwsText('启用流式输入/输出 (SSE)', 'Enable Streaming (SSE)')) + '</label>' +
            '<label><input type="checkbox" id="gws-oai-chat"' + (ckChat ? ' checked' : '') + '> ' + esc(gwsText('用于 AI 对话交接', 'Use in AI Chat')) + '</label>' +
            '<label><input type="checkbox" id="gws-oai-comp"' + (ckComp ? ' checked' : '') + '> ' + esc(gwsText('用于上下文压缩', 'Use for Compression')) + '</label>' +
            '<label><input type="checkbox" id="gws-oai-def"' + (ckDef ? ' checked' : '') + '> ' + esc(gwsText('设为默认压缩模型', 'Default Compressor')) + '</label>' +
          '</div>' +
          '<div class="full gws-actions-bar">' +
            '<button type="button" class="btn primary" id="gws-oai-save">' + esc(curProv ? gwsText('更新模型配置', 'Update Model') : gwsText('保存新增模型', 'Save Model')) + '</button>' +
            '<button type="button" class="btn" id="gws-oai-test">' + esc(gwsText('测试流式连通性', 'Test Stream')) + '</button>' +
            (curProv ? '<button type="button" class="btn" id="gws-oai-cancel">' + esc(gwsText('取消编辑', 'Cancel Edit')) + '</button>' : '') +
            testResHtml +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>';

  var compressionCardHtml =
    '<div class="card">' +
      '<div class="card-head">' +
        '<div class="card-title">' + esc(gwsText('置顶与上下文压缩引擎配置', 'Pinned & Context Compression Engine')) + '</div>' +
        '<div class="card-meta">CLI vs API</div>' +
      '</div>' +
      '<div class="gws-card-body">' +
        '<div class="gws-section-note">' + esc(gwsText('控制点击任务卡片「上下文压缩 / 置顶压缩」时默认采用大模型 API 还是本机 CLI，省去每次弹窗重复切换。', 'Choose whether pinned/card compression defaults to Model API or local CLI.')) + '</div>' +
        '<div class="gws-radio-cards">' +
          backendCards.map(function(bc) {
            var active = s.pinnedBackend === bc.id;
            return '<button type="button" class="gws-rcard' + (active ? ' active' : '') + '" data-gws-backend="' + bc.id + '">' +
              '<div class="gws-rcard-top"><span>' + esc(gwsText(bc.zh, bc.en)) + '</span><span>' + (active ? '✓' : '') + '</span></div>' +
              '<div class="gws-rcard-desc">' + esc(gwsText(bc.descZh, bc.descEn)) + '</div>' +
            '</button>';
          }).join('') +
        '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('默认 CLI 压缩客户端', 'Default CLI for Compression')) + '</div><div class="gws-row-sub">' + esc(gwsText('当压缩引擎为「本机 CLI」或自动回退 CLI 时使用', 'Used when CLI engine or auto-fallback is active')) + '</div></div>' +
          '<div class="gws-row-ctrl"><select id="gws-pinned-cli">' + cliOpts + '</select></div>' +
        '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('默认压缩类型与精度', 'Default Compression Type & Level')) + '</div><div class="gws-row-sub">' + esc(gwsText('同时作用于置顶压缩弹窗与 AI 对话右栏', 'Applies to card compress modal & chat right panel')) + '</div></div>' +
          '<div class="gws-row-ctrl">' +
            '<select id="gws-cmp-kind">' +
              '<option value="handoff"' + (s.compressKind === 'handoff' ? ' selected' : '') + '>' + esc(gwsText('交接压缩', 'Handoff')) + '</option>' +
              '<option value="full"' + (s.compressKind === 'full' ? ' selected' : '') + '>' + esc(gwsText('全文压缩', 'Full')) + '</option>' +
            '</select>' +
            '<select id="gws-cmp-mode">' +
              '<option value="compact"' + (s.compressMode === 'compact' ? ' selected' : '') + '>' + esc(gwsText('精简速览', 'Compact')) + '</option>' +
              '<option value="balanced"' + (s.compressMode === 'balanced' ? ' selected' : '') + '>' + esc(gwsText('均衡精准', 'Balanced')) + '</option>' +
              '<option value="detailed"' + (s.compressMode === 'detailed' ? ' selected' : '') + '>' + esc(gwsText('细节保留', 'Detailed')) + '</option>' +
            '</select>' +
          '</div>' +
        '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('对话压缩默认带入内容', 'Default Sources in Chat Compressor')) + '</div></div>' +
          '<div class="gws-row-ctrl gws-checks">' +
            '<label><input type="checkbox" id="gws-inc-chat"' + (s.includeCurrentChat !== false ? ' checked' : '') + '> ' + esc(gwsText('当前对话', 'Chat')) + '</label>' +
            '<label><input type="checkbox" id="gws-inc-att"' + (s.includeAttachments !== false ? ' checked' : '') + '> ' + esc(gwsText('附件', 'Attached')) + '</label>' +
            '<label><input type="checkbox" id="gws-inc-int"' + (s.includeIntent !== false ? ' checked' : '') + '> ' + esc(gwsText('输入意图', 'Intent')) + '</label>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>';

  var preferencesCardHtml =
    '<div class="card">' +
      '<div class="card-head">' +
        '<div class="card-title">' + esc(gwsText('工作台与常用偏好', 'Workbench & Convenient Preferences')) + '</div>' +
        '<div class="card-meta">' + esc(gwsText('即时生效', 'INSTANT')) + '</div>' +
      '</div>' +
      '<div class="gws-card-body">' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('本机操作员 / Agent 身份', 'Local Operator / Agent Identity')) + '</div><div class="gws-row-sub">' + esc(gwsText('认领任务、接管、发留言时使用的默认身份名', 'Default identity for claims, handoffs, and notes')) + '</div></div>' +
          '<div class="gws-row-ctrl"><input id="gws-agent-name" value="' + esc(curAgent) + '" style="width:165px" placeholder="gateway-operator"></div>' +
        '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('外观主题与界面语言', 'Theme & Language')) + '</div></div>' +
          '<div class="gws-row-ctrl">' +
            '<div class="gws-seg">' +
              '<button type="button" class="' + (curTheme === 'dark' ? 'active' : '') + '" data-gws-theme="dark">' + esc(gwsText('深色', 'Dark')) + '</button>' +
              '<button type="button" class="' + (curTheme === 'light' ? 'active' : '') + '" data-gws-theme="light">' + esc(gwsText('浅色', 'Light')) + '</button>' +
            '</div>' +
            '<div class="gws-seg">' +
              '<button type="button" class="' + (curLang === 'zh' ? 'active' : '') + '" data-gws-lang="zh">中文</button>' +
              '<button type="button" class="' + (curLang === 'en' ? 'active' : '') + '" data-gws-lang="en">EN</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('左侧导航栏与默认首页', 'Sidebar Rail & Default View')) + '</div></div>' +
          '<div class="gws-row-ctrl">' +
            '<button type="button" class="btn sm" id="gws-toggle-rail">' + esc(railCollapsed ? gwsText('展开侧栏', 'Expand Rail') : gwsText('收起侧栏', 'Collapse Rail')) + '</button>' +
            '<select id="gws-default-view">' +
              '<option value="tasks"' + (s.defaultView === 'tasks' ? ' selected' : '') + '>' + esc(gwsText('任务调度', 'Tasks')) + '</option>' +
              '<option value="chat"' + (s.defaultView === 'chat' ? ' selected' : '') + '>' + esc(gwsText('AI 对话交接', 'AI Chat')) + '</option>' +
              '<option value="overview"' + (s.defaultView === 'overview' ? ' selected' : '') + '>' + esc(gwsText('总览', 'Overview')) + '</option>' +
              '<option value="harnesses"' + (s.defaultView === 'harnesses' ? ' selected' : '') + '>' + esc(gwsText('Harnesses', 'Harnesses')) + '</option>' +
              '<option value="projects"' + (s.defaultView === 'projects' ? ' selected' : '') + '>' + esc(gwsText('项目', 'Projects')) + '</option>' +
              '<option value="settings"' + (s.defaultView === 'settings' ? ' selected' : '') + '>' + esc(gwsText('设置', 'Settings')) + '</option>' +
            '</select>' +
          '</div>' +
        '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('默认任务过滤与兜底轮询频率', 'Default Task Filter & Poll Interval')) + '</div></div>' +
          '<div class="gws-row-ctrl">' +
            '<select id="gws-default-filter">' +
              '<option value=""' + (!s.defaultTaskFilter ? ' selected' : '') + '>' + esc(gwsText('活跃 + 排队', 'Active + Queued')) + '</option>' +
              '<option value="active"' + (s.defaultTaskFilter === 'active' ? ' selected' : '') + '>' + esc(gwsText('仅进行中', 'Active')) + '</option>' +
              '<option value="handoff"' + (s.defaultTaskFilter === 'handoff' ? ' selected' : '') + '>' + esc(gwsText('可接管', 'Takeover Ready')) + '</option>' +
              '<option value="exclusive"' + (s.defaultTaskFilter === 'exclusive' ? ' selected' : '') + '>' + esc(gwsText('独占锁', 'Exclusive')) + '</option>' +
            '</select>' +
            '<select id="gws-poll-ms">' +
              '<option value="5000"' + (Number(s.pollMs) === 5000 ? ' selected' : '') + '>5s</option>' +
              '<option value="10000"' + (Number(s.pollMs) === 10000 ? ' selected' : '') + '>10s</option>' +
              '<option value="20000"' + (Number(s.pollMs) === 20000 ? ' selected' : '') + '>20s</option>' +
              '<option value="30000"' + (Number(s.pollMs) === 30000 ? ' selected' : '') + '>30s</option>' +
            '</select>' +
          '</div>' +
        '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('本机 CLI 执行器状态（' + cliAvail.length + '/' + cliAll.length + ' 就绪）', 'Local CLI Harnesses (' + cliAvail.length + '/' + cliAll.length + ' ready)')) + '</div><div class="gws-row-sub">' + esc(gwsText('可在 Harnesses 页配置各 CLI 默认接入模型', 'Configure per-CLI default models in Harnesses')) + '</div></div>' +
          '<div class="gws-row-ctrl">' +
            '<button type="button" class="btn sm" id="gws-probe-cli">' + esc(gwsText('重新探测 CLI', 'Probe CLIs')) + '</button>' +
            '<button type="button" class="btn sm" id="gws-go-harnesses">' + esc(gwsText('去配置 CLI 模型', 'Open Harnesses')) + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="gws-cli-list">' + cliPillsHtml + '</div>' +
        '<div class="gws-actions-bar" style="padding-top:8px;border-top:1px solid var(--line)">' +
          '<button type="button" class="btn sm" id="gws-reconnect-sse">' + esc(gwsText('重连 SSE 实时流', 'Reconnect SSE')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-open-guide">' + esc(gwsText('查看新手引导', 'Open Guide')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-clear-pins">' + esc(gwsText('清空置顶任务', 'Clear Pinned Tasks')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-reset-topo">' + esc(gwsText('重置拓扑布局', 'Reset Topology')) + '</button>' +
        '</div>' +
      '</div>' +
    '</div>';

  var authSrcText = !gwsAuthStatus
    ? gwsText('读取中...', 'Loading...')
    : (gwsAuthStatus.source === 'database'
      ? gwsText('网关 SQLite 数据库（哈希存储）', 'Gateway SQLite database (hashed)')
      : (gwsAuthStatus.source === 'error'
        ? (gwsAuthStatus.error || gwsText('状态读取失败', 'Failed to load status'))
        : (gwsAuthStatus.source === 'persisted'
          ? gwsText('控制台持久化配置', 'Persisted console config')
          : (gwsAuthStatus.source === 'environment'
            ? gwsText('服务端启动配置', 'Server startup config')
            : gwsText('未配置', 'Not configured')))));
  var pwdMsgHtml = gwsPwdFeedback.text
    ? '<span class="mono" style="font-size:12px;color:' + (gwsPwdFeedback.ok === true ? '#10b981' : (gwsPwdFeedback.ok === false ? '#ef4444' : 'var(--dim)')) + '">' + esc(gwsPwdFeedback.text) + '</span>'
    : '';
  var securityCardHtml =
    '<div class="card">' +
      '<div class="card-head">' +
        '<div class="card-title">' + esc(gwsText('控制台访问密码设置', 'Console Access Password')) + '</div>' +
        '<div class="card-meta">' + esc(authSrcText) + '</div>' +
      '</div>' +
      '<div class="gws-card-body">' +
        '<div class="gws-section-note">' + esc(gwsText('修改控制台解锁密码。初始密码为 abc123；保存后持久化到网关 SQLite 数据库，旧会话需使用新密码重新解锁。', 'Update the console unlock password. The initial password is abc123; changes persist in the gateway SQLite database and old sessions are rotated.')) + '</div>' +
        '<div class="gws-row" style="margin-bottom:12px">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('当前保护状态', 'Protection Status')) + '</div>' +
          '<div class="gws-row-sub">' + esc(gwsAuthStatus && gwsAuthStatus.updatedAt ? gwsText('最近更新：', 'Last updated: ') + gwsAuthStatus.updatedAt : gwsText('仅本机管理员可修改', 'Local operator only')) + '</div></div>' +
          '<div class="gws-row-ctrl" style="gap:8px">' +
            '<span class="chip ' + (gwsAuthStatus && gwsAuthStatus.operatorConfigured ? 'green' : '') + '">' + esc(gwsAuthStatus && gwsAuthStatus.operatorConfigured ? gwsText('管理密码已配置', 'Operator configured') : gwsText('管理密码未配置', 'Operator unset')) + '</span>' +
            (gwsAuthStatus && gwsAuthStatus.operatorIsDefault ? '<span class="chip red">' + esc(gwsText('默认密码未修改', 'Default password active')) + '</span>' : '') +
            '<span class="chip ' + (gwsAuthStatus && gwsAuthStatus.viewerConfigured ? 'blue' : '') + '">' + esc(gwsAuthStatus && gwsAuthStatus.viewerConfigured ? gwsText('只读密码已配置', 'Viewer configured') : gwsText('只读密码未启用', 'Viewer unset')) + '</span>' +
          '</div>' +
        '</div>' +
        '<div class="gws-form" id="gws-pwd-form">' +
          '<div class="gws-field full"><label>' + esc(gwsText('当前管理密码', 'Current Operator Password')) + '</label><input id="gws-pwd-current" type="password" autocomplete="current-password" placeholder="' + esc(gwsText('输入当前密码以验证身份', 'Enter current password')) + '"></div>' +
          '<div class="gws-field"><label>' + esc(gwsText('新管理密码（6-128 位 ASCII，留空则不改）', 'New Operator Password (6-128 ASCII, optional)')) + '</label><input id="gws-pwd-new" type="password" autocomplete="new-password" placeholder="' + esc(gwsText('输入新管理密码', 'Enter new operator password')) + '"></div>' +
          '<div class="gws-field"><label>' + esc(gwsText('确认新管理密码', 'Confirm New Operator Password')) + '</label><input id="gws-pwd-confirm" type="password" autocomplete="new-password" placeholder="' + esc(gwsText('再次输入新管理密码', 'Re-enter new operator password')) + '"></div>' +
          '<div class="gws-field full"><label>' + esc(gwsText('只读访问密码（可选，留空则保持原设置）', 'Read-only Viewer Password (optional)')) + '</label><input id="gws-pwd-viewer" type="password" autocomplete="new-password" placeholder="' + esc(gwsText('留空则保持不变', 'Leave blank to keep existing')) + '"></div>' +
          '<div class="full gws-checks"><label><input type="checkbox" id="gws-pwd-clear-viewer"> ' + esc(gwsText('清除只读访问密码（禁用只读密码登录）', 'Clear read-only viewer password')) + '</label></div>' +
          '<div class="full gws-actions-bar">' +
            '<button type="button" class="btn primary" id="gws-pwd-save">' + esc(gwsText('保存密码设置', 'Save Password')) + '</button>' +
            '<button type="button" class="btn" id="gws-pwd-logout">' + esc(gwsText('退出登录', 'Sign Out')) + '</button>' +
            pwdMsgHtml +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>' +
    '<div class="card" style="margin-top:14px">' +
      '<div class="card-head">' +
        '<div class="card-title">' + esc(gwsText('登录会话与安全退出', 'Session & Sign Out')) + '</div>' +
        '<div class="card-meta">' + esc(gwsText('服务端即时吊销', 'Server-side revocation')) + '</div>' +
      '</div>' +
      '<div class="gws-card-body">' +
        '<div class="gws-section-note">' + esc(gwsText('退出后会立即在服务端吊销当前会话票据并清除 HttpOnly Cookie。修改密码后可点击下方退出登录，立即在登录页使用新密码验证是否生效。', 'Signing out revokes the current session ticket on the server and clears the HttpOnly cookie. Sign out after changing your password to verify login with the new password.')) + '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('退出当前登录', 'Sign Out Current Session')) + '</div>' +
          '<div class="gws-row-sub">' + esc(gwsText('仅吊销当前浏览器会话并返回登录解锁页', 'Revokes only this browser session and returns to lock screen')) + '</div></div>' +
          '<div class="gws-row-ctrl"><button type="button" class="btn" id="gws-session-logout">' + esc(gwsText('退出登录', 'Sign Out')) + '</button></div>' +
        '</div>' +
        '<div class="gws-row">' +
          '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('注销全部设备会话', 'Sign Out All Sessions')) + '</div>' +
          '<div class="gws-row-sub">' + esc(gwsText('轮换服务端会话签名密钥，使所有浏览器标签页与设备立即下线', 'Rotates server session secret so every browser tab and device must sign in again')) + '</div></div>' +
          '<div class="gws-row-ctrl"><button type="button" class="btn red" id="gws-session-logout-all">' + esc(gwsText('注销全部会话', 'Sign Out All Sessions')) + '</button></div>' +
        '</div>' +
      '</div>' +
    '</div>';

  var activePaneHtml = gwsActiveTab === 'compression'
    ? compressionCardHtml
    : (gwsActiveTab === 'preferences'
      ? preferencesCardHtml
      : (gwsActiveTab === 'security' ? securityCardHtml : modelsCardHtml));

  root.innerHTML =
    '<div class="gws-shell">' +
      '<div class="gws-topbar">' +
        '<div class="subnav" role="tablist" aria-label="' + esc(gwsText('设置二级菜单', 'Settings sections')) + '">' +
          tabs.map(function(tb) {
            return '<button type="button" class="subtab' + (gwsActiveTab === tb.id ? ' active' : '') + '" data-gws-tab="' + tb.id + '">' + esc(gwsText(tb.zh, tb.en)) + '</button>';
          }).join('') +
        '</div>' +
        '<div class="gws-head-acts">' +
          '<button type="button" class="btn sm" id="gws-export-btn">' + esc(gwsText('导出配置', 'Export JSON')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-import-btn">' + esc(gwsText('导入配置', 'Import JSON')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-reset-btn">' + esc(gwsText('恢复默认', 'Reset Defaults')) + '</button>' +
          '<button type="button" class="btn sm red" id="gws-top-logout">' + esc(gwsText('退出登录', 'Sign Out')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div class="gws-pane">' + activePaneHtml + '</div>' +
    '</div>';
}

function gwsLoadAuthStatus() {
  if (gwsAuthLoading) return Promise.resolve();
  gwsAuthLoading = true;
  return fetchJson('/_board/api/auth/status', { headers: headers() }, 10000).then(function(res) {
    if (res && res.ok && res.body && res.body.ok) {
      gwsAuthStatus = res.body;
    } else {
      gwsAuthStatus = {
        operatorConfigured: false,
        viewerConfigured: false,
        source: 'error',
        error: (res && res.body && res.body.error) || (res && res.error) || '',
        updatedAt: ''
      };
    }
  }).catch(function(err) {
    gwsAuthStatus = {
      operatorConfigured: false,
      viewerConfigured: false,
      source: 'error',
      error: (err && err.message) ? err.message : '',
      updatedAt: ''
    };
  }).finally(function() {
    gwsAuthLoading = false;
    if (typeof state !== 'undefined' && state.view === 'settings' && gwsActiveTab === 'security') gwsRender();
  });
}

function gwsSavePassword() {
  var curEl = document.getElementById('gws-pwd-current');
  var newEl = document.getElementById('gws-pwd-new');
  var cfmEl = document.getElementById('gws-pwd-confirm');
  var vwEl = document.getElementById('gws-pwd-viewer');
  var clrEl = document.getElementById('gws-pwd-clear-viewer');
  var cur = curEl ? curEl.value : '';
  var nw = newEl ? newEl.value : '';
  var cfm = cfmEl ? cfmEl.value : '';
  var vw = vwEl ? vwEl.value : '';
  var clr = !!(clrEl && clrEl.checked);
  if (!cur) {
    gwsPwdFeedback = { ok: false, text: gwsText('请先输入当前管理密码', 'Enter current operator password first') };
    gwsRender();
    return;
  }
  if (nw && nw !== cfm) {
    gwsPwdFeedback = { ok: false, text: gwsText('两次输入的新管理密码不一致', 'New passwords do not match') };
    gwsRender();
    return;
  }
  if (!nw && !vw && !clr) {
    gwsPwdFeedback = { ok: false, text: gwsText('请填写新密码或勾选清除只读密码', 'Enter a new password or choose clear viewer') };
    gwsRender();
    return;
  }
  gwsPwdFeedback = { ok: null, text: gwsText('保存中...', 'Saving...') };
  gwsRender();
  postBoard('auth/password', { currentPassword: cur, newPassword: nw, viewerPassword: vw, clearViewer: clr }).then(function(res) {
    var b = (res && res.body) || {};
    if (res && res.ok && b.ok) {
      if (b.session) {
        try { KEY = b.session; } catch (e) {}
      }
      gwsAuthStatus = b;
      gwsPwdFeedback = { ok: true, text: gwsText('密码已保存到数据库并立即生效，旧会话已失效；可点击「退出登录」使用新密码重新登录验证', 'Password saved to database and active; old sessions invalidated. Click Sign Out to test the new password.') };
      gwsRender();
      if (typeof reconnectLive === 'function') reconnectLive();
      logOp(gwsText('控制台访问密码已更新并持久化到数据库', 'Console access password updated in database'));
    } else {
      var errText = b.error || (res && res.error) || (res && res.status ? ('HTTP ' + res.status) : gwsText('修改失败', 'Update failed'));
      gwsPwdFeedback = { ok: false, text: errText };
      gwsRender();
      logOp(errText, true);
    }
  }).catch(function(err) {
    var errText = (err && err.message) ? err.message : gwsText('修改失败', 'Update failed');
    gwsPwdFeedback = { ok: false, text: errText };
    gwsRender();
    logOp(errText, true);
  });
}

function gwsLogoutConsole(logoutAll) {
  if (gwsLogoutBusy) return;
  gwsLogoutBusy = true;
  try {
    if (typeof sseRetryTimer !== 'undefined' && sseRetryTimer) {
      clearTimeout(sseRetryTimer);
      sseRetryTimer = 0;
    }
    if (typeof sseClient !== 'undefined' && sseClient && typeof sseClient.close === 'function') {
      sseClient.close();
      sseClient = null;
    }
  } catch (e) {}
  postBoard('logout', { all: !!logoutAll }).then(function(res) {
    var b = (res && res.body) || {};
    if (res && res.ok && b.ok !== false) {
      try { KEY = ''; } catch (e) {}
      location.replace('/_board');
    } else {
      gwsLogoutBusy = false;
      logOp(b.error || (res && res.error) || gwsText('退出登录失败', 'Sign out failed'), true);
    }
  }).catch(function(err) {
    gwsLogoutBusy = false;
    logOp((err && err.message) ? err.message : gwsText('退出登录失败', 'Sign out failed'), true);
  });
}

function gwsSetOaiStatus(id, ok, text) {
  gwsTestStatus = { id: id || '', ok: ok, text: text || '' };
  var el = document.getElementById('gws-oai-test-res');
  if (el) {
    el.style.color = ok === true ? '#10b981' : (ok === false ? '#ef4444' : 'var(--dim)');
    el.textContent = text || '';
  }
}

function gwsHighlightMissing(elId) {
  var el = document.getElementById(elId);
  if (!el) return;
  el.style.borderColor = '#ef4444';
  el.style.boxShadow = '0 0 0 2px rgba(239,68,68,0.35)';
  el.focus();
  var clear = function() {
    el.style.borderColor = '';
    el.style.boxShadow = '';
    el.removeEventListener('input', clear);
  };
  el.addEventListener('input', clear);
}

function gwsValidateFormFields(baseUrl, model) {
  if (!model) {
    var mMsg = gwsText('「模型 ID」当前为空（输入框内灰色文字仅作示例），请手动填入模型 ID', 'Model ID is empty (placeholder text is only an example)');
    gwsSetOaiStatus('', false, mMsg);
    logOp(mMsg, true);
    gwsHighlightMissing('gws-oai-model');
    return false;
  }
  if (!baseUrl) {
    var bMsg = gwsText('「API Base URL」当前为空，请填写接口地址', 'API Base URL is required');
    gwsSetOaiStatus('', false, bMsg);
    logOp(bMsg, true);
    gwsHighlightMissing('gws-oai-url');
    return false;
  }
  if (!/^https?:\/\//i.test(baseUrl)) {
    var urlMsg = gwsText('请填写合法的 Base URL（必须以 http:// 或 https:// 开头）', 'Base URL must start with http:// or https://');
    gwsSetOaiStatus('', false, urlMsg);
    logOp(urlMsg, true);
    gwsHighlightMissing('gws-oai-url');
    return false;
  }
  return true;
}

function gwsSaveProvider() {
  var payload = {
    id: (document.getElementById('gws-oai-id') && document.getElementById('gws-oai-id').value) || '',
    name: (document.getElementById('gws-oai-name') && document.getElementById('gws-oai-name').value || '').trim(),
    model: (document.getElementById('gws-oai-model') && document.getElementById('gws-oai-model').value || '').trim(),
    baseUrl: (document.getElementById('gws-oai-url') && document.getElementById('gws-oai-url').value || '').trim(),
    apiKey: (document.getElementById('gws-oai-key') && document.getElementById('gws-oai-key').value || '').trim(),
    temperature: parseFloat((document.getElementById('gws-oai-temp') && document.getElementById('gws-oai-temp').value) || '0.2'),
    maxTokens: parseInt((document.getElementById('gws-oai-maxtok') && document.getElementById('gws-oai-maxtok').value) || String(TOKEN_DEFAULTS.output), 10),
    contextTokens: parseInt((document.getElementById('gws-oai-context') && document.getElementById('gws-oai-context').value) || String(TOKEN_DEFAULTS.context), 10),
    stream: document.getElementById('gws-oai-stream') ? document.getElementById('gws-oai-stream').checked : true,
    useForChat: document.getElementById('gws-oai-chat') ? document.getElementById('gws-oai-chat').checked : true,
    useForCompression: document.getElementById('gws-oai-comp') ? document.getElementById('gws-oai-comp').checked : true,
    isDefaultCompressor: document.getElementById('gws-oai-def') ? document.getElementById('gws-oai-def').checked : false
  };
  if (!gwsValidateFormFields(payload.baseUrl, payload.model)) return;
  var saveBtn = document.getElementById('gws-oai-save');
  if (saveBtn) saveBtn.disabled = true;
  gwsSetOaiStatus('', null, gwsText('正在保存模型配置…', 'Saving model…'));
  postBoard('openai-providers/save', payload).then(function(res) {
    var b = (res && res.body) || {};
    if (res && res.ok && b.ok) {
      gwsApplyProviders(b.items || []);
      if (typeof cmpState !== 'undefined' && b.provider && b.provider.id) cmpState.selectedProviderId = b.provider.id;
      gwsEditProviderId = '';
      gwsOaiFormReset = true;
      gwsTestStatus = { id: '', ok: null, text: '' };
      gwUpdateNavBadge();
      gwsRender();
      if (typeof refreshAll === 'function') refreshAll();
      logOp(b.message || gwsText('API 模型配置已保存', 'API model saved'));
    } else {
      var errMsg = b.error || (res && res.error) || ('HTTP ' + (res ? res.status : 0));
      gwsSetOaiStatus('', false, errMsg);
      logOp(errMsg, true);
    }
  }).catch(function(err) {
    var errMsg = (err && err.message) ? err.message : gwsText('保存失败', 'Save failed');
    gwsSetOaiStatus('', false, errMsg);
    logOp(errMsg, true);
  }).finally(function() {
    var btn = document.getElementById('gws-oai-save');
    if (btn) btn.disabled = false;
  });
}

function gwsTestProvider(explicitId) {
  var body = explicitId
    ? { id: explicitId }
    : {
        id: (document.getElementById('gws-oai-id') && document.getElementById('gws-oai-id').value) || '',
        baseUrl: (document.getElementById('gws-oai-url') && document.getElementById('gws-oai-url').value || '').trim(),
        model: (document.getElementById('gws-oai-model') && document.getElementById('gws-oai-model').value || '').trim(),
        apiKey: (document.getElementById('gws-oai-key') && document.getElementById('gws-oai-key').value || '').trim(),
        stream: document.getElementById('gws-oai-stream') ? document.getElementById('gws-oai-stream').checked : true
      };
  if (!explicitId && !gwsValidateFormFields(body.baseUrl, body.model)) return;
  var testBtn = document.getElementById('gws-oai-test');
  if (testBtn && !explicitId) testBtn.disabled = true;
  gwsSetOaiStatus(explicitId || '', null, gwsText('正在测试流式连通性…', 'Testing streaming connection…'));
  postBoard('openai-providers/test', body, 35000).then(function(res) {
    var b = (res && res.body) || {};
    var ok = !!(res && res.ok && b.ok);
    var msg = ok
      ? gwsText('连通成功 · ' + b.latencyMs + 'ms · ' + b.streamChunks + ' chunks · ' + (b.reply || ''), 'OK · ' + b.latencyMs + 'ms · ' + b.streamChunks + ' chunks')
      : (b.error || (res && res.error) || ('HTTP ' + (res ? res.status : 0)));
    gwsSetOaiStatus(explicitId || '', ok, msg);
    logOp(msg, !ok);
  }).catch(function(err) {
    var msg = (err && err.message) ? err.message : gwsText('连通性测试失败', 'Stream test failed');
    gwsSetOaiStatus(explicitId || '', false, msg);
    logOp(msg, true);
  }).finally(function() {
    var btn = document.getElementById('gws-oai-test');
    if (btn) btn.disabled = false;
  });
}

function gwsBind() {
  document.addEventListener('click', function(ev) {
    var t = ev.target;
    if (!t || !t.closest) return;

    var tabBtn = t.closest('[data-gws-tab]');
    if (tabBtn) {
      gwsActiveTab = tabBtn.getAttribute('data-gws-tab') || 'models';
      try { localStorage.setItem('allharness.cockpit.settingsTab', gwsActiveTab); } catch (e) {}
      if (gwsActiveTab === 'security') {
        gwsAuthStatus = null;
        gwsPwdFeedback = { ok: null, text: '' };
      }
      gwsRender();
      return;
    }

    var be = t.closest('[data-gws-backend]');
    if (be) {
      gwSaveSettings({ pinnedBackend: be.getAttribute('data-gws-backend') || 'auto' });
      gwsRender();
      logOp(gwsText('置顶/卡片默认压缩引擎已更新', 'Pinned compression engine updated'));
      return;
    }

    var pr = t.closest('[data-gws-preset]');
    if (pr) {
      var item = MODEL_PRESETS[Number(pr.getAttribute('data-gws-preset'))];
      if (item) {
        gwsEditProviderId = '';
        if (document.getElementById('gws-oai-id')) document.getElementById('gws-oai-id').value = '';
        if (document.getElementById('gws-oai-name')) document.getElementById('gws-oai-name').value = item.name;
        if (document.getElementById('gws-oai-model')) document.getElementById('gws-oai-model').value = item.model;
        if (document.getElementById('gws-oai-url')) document.getElementById('gws-oai-url').value = item.baseUrl;
        if (document.getElementById('gws-oai-temp')) document.getElementById('gws-oai-temp').value = String(item.temperature);
        if (document.getElementById('gws-oai-maxtok')) document.getElementById('gws-oai-maxtok').value = String(item.maxTokens);
        if (document.getElementById('gws-oai-context')) document.getElementById('gws-oai-context').value = String(item.contextTokens || TOKEN_DEFAULTS.context);
        if (document.getElementById('gws-oai-key')) document.getElementById('gws-oai-key').focus();
      }
      return;
    }

    if (t.closest('[data-gws-prov-retry]')) {
      gwsProvidersError = '';
      gwsProvidersForbidden = false;
      gwsProvidersLoadedOnce = false;
      if (typeof cmpState !== 'undefined') cmpState.loaded = false;
      gwsRender();
      gwsLoadProviders(true);
      return;
    }
    if (t.closest('[data-gws-prov-relock]')) {
      // 注销当前票据再回门禁页：viewer/失效会话能顺势换成 operator 密码重新解锁。
      postBoard('logout', { all: false }).then(function() {
        try { window.location.href = '/_board'; } catch (e) {}
      });
      return;
    }
    if (t.closest('#gws-oai-new') || t.closest('#gws-oai-cancel')) {
      gwsEditProviderId = '';
      gwsOaiFormReset = true;
      gwsTestStatus = { id: '', ok: null, text: '' };
      gwsRender();
      return;
    }
    var ed = t.closest('[data-gws-edit]');
    if (ed) {
      gwsEditProviderId = ed.getAttribute('data-gws-edit') || '';
      gwsOaiFormReset = true;
      gwsTestStatus = { id: '', ok: null, text: '' };
      gwsRender();
      return;
    }
    var df = t.closest('[data-gws-def]');
    if (df) {
      postBoard('openai-providers/default-compressor', { id: df.getAttribute('data-gws-def') }).then(function(res) {
        if (res.ok && res.body && res.body.ok) {
          gwsApplyProviders(res.body.items || []);
          gwUpdateNavBadge();
          gwsRender();
          logOp(gwsText('已切换默认压缩模型', 'Default compressor updated'));
        } else {
          logOp((res && res.body && res.body.error) || gwsText('设置默认压缩模型失败', 'Failed to set default'), true);
        }
      });
      return;
    }
    var dl = t.closest('[data-gws-del]');
    if (dl) {
      var delId = dl.getAttribute('data-gws-del');
      postBoard('openai-providers/delete', { id: delId }).then(function(res) {
        if (res.ok && res.body && res.body.ok) {
          gwsApplyProviders(res.body.items || []);
          if (gwsEditProviderId === delId) { gwsEditProviderId = ''; gwsOaiFormReset = true; }
          gwUpdateNavBadge();
          gwsRender();
          logOp(gwsText('已删除模型配置', 'Model deleted'));
        } else {
          logOp((res && res.body && res.body.error) || gwsText('删除模型配置失败', 'Delete failed'), true);
        }
      });
      return;
    }
    var tid = t.closest('[data-gws-test-id]');
    if (tid) { gwsTestProvider(tid.getAttribute('data-gws-test-id')); return; }
    if (t.closest('#gws-oai-test')) { gwsTestProvider(''); return; }
    if (t.closest('#gws-oai-save')) { gwsSaveProvider(); return; }
    if (t.closest('#gws-pwd-save')) { gwsSavePassword(); return; }
    if (t.closest('#gws-pwd-logout') || t.closest('#gws-top-logout') || t.closest('#gws-session-logout')) {
      gwsLogoutConsole(false);
      return;
    }
    if (t.closest('#gws-session-logout-all')) {
      if (typeof openModal === 'function') {
        openModal(
          gwsText('确认注销全部设备会话', 'Confirm Sign Out All Sessions'),
          '<div class="gws-section-note" style="margin:0">' + esc(gwsText('此操作将轮换服务端会话签名密钥，使本机及其他所有浏览器标签页、设备上的控制台会话立即失效，所有人都需要重新输入密码登录。', 'This rotates the server session signing secret and immediately invalidates all console sessions across every browser tab and device.')) + '</div>',
          function() { gwsLogoutConsole(true); },
          gwsText('确认全部注销', 'Sign Out All')
        );
      } else {
        gwsLogoutConsole(true);
      }
      return;
    }
    if (t.closest('#gws-toggle-key')) {
      var inp = document.getElementById('gws-oai-key');
      if (inp) {
        inp.type = inp.type === 'password' ? 'text' : 'password';
        t.closest('#gws-toggle-key').textContent = inp.type === 'password' ? gwsText('显示', 'Show') : gwsText('隐藏', 'Hide');
      }
      return;
    }

    var th = t.closest('[data-gws-theme]');
    if (th && typeof applyTheme === 'function') { applyTheme(th.getAttribute('data-gws-theme')); gwsRender(); return; }
    var lg = t.closest('[data-gws-lang]');
    if (lg && typeof applyLang === 'function') { applyLang(lg.getAttribute('data-gws-lang')); gwsRender(); return; }

    if (t.closest('#gws-toggle-rail')) {
      var rt = document.getElementById('rail-toggle');
      if (rt) rt.click();
      setTimeout(gwsRender, 0);
      return;
    }
    if (t.closest('#gws-probe-cli')) {
      var pb = document.getElementById('btn-probe-harnesses');
      if (pb) pb.click();
      setTimeout(gwsRender, 1200);
      return;
    }
    if (t.closest('#gws-go-harnesses') && typeof switchView === 'function') { switchView('harnesses'); return; }
    if (t.closest('#gws-reconnect-sse') && typeof reconnectLive === 'function') { reconnectLive(); return; }
    if (t.closest('#gws-open-guide')) {
      var gb = document.getElementById('btn-guide');
      if (gb) gb.click();
      return;
    }
    if (t.closest('#gws-clear-pins')) {
      if (typeof state !== 'undefined') state.pinnedIds = [];
      try { localStorage.setItem('allharness.cockpit.pins', '[]'); localStorage.removeItem(LEGACY_COCKPIT_PFX + 'pins'); } catch (e) {}
      if (typeof renderPinnedBar === 'function') renderPinnedBar();
      if (typeof renderTasks === 'function') renderTasks();
      logOp(gwsText('已清空置顶任务', 'Pinned tasks cleared'));
      return;
    }
    if (t.closest('#gws-reset-topo')) {
      if (typeof topoState !== 'undefined') { topoState.positions = {}; topoState.pinned = {}; topoState.fitted = false; }
      logOp(gwsText('拓扑布局已重置', 'Topology layout reset'));
      return;
    }
    if (t.closest('#gws-export-btn')) {
      var dump = JSON.stringify(gwGetSettings(), null, 2);
      if (navigator.clipboard) navigator.clipboard.writeText(dump);
      logOp(gwsText('设置 JSON 已复制到剪贴板', 'Settings JSON copied'));
      return;
    }
    if (t.closest('#gws-import-btn') && typeof openModal === 'function') {
      openModal(
        gwsText('导入网关设置 JSON', 'Import Settings JSON'),
        '<textarea id="gws-import-ta" style="width:100%;min-height:180px;font-family:var(--mono);font-size:12px" placeholder=\'{"pinnedBackend":"cli"}\'></textarea>',
        function() {
          var txt = (document.getElementById('gws-import-ta') && document.getElementById('gws-import-ta').value || '').trim();
          try {
            var parsed = JSON.parse(txt);
            if (!parsed || typeof parsed !== 'object') throw new Error('Invalid JSON');
            gwSaveSettings(parsed);
            gwsRender();
            logOp(gwsText('设置已导入并生效', 'Settings imported'));
          } catch (e) {
            logOp(gwsText('JSON 格式无效', 'Invalid JSON'), true);
            return false;
          }
        },
        gwsText('导入', 'Import')
      );
      return;
    }
    if (t.closest('#gws-reset-btn')) {
      try { localStorage.removeItem(SETTINGS_KEY); } catch (e) {}
      gwSyncCmpState(DEFAULT_SETTINGS);
      gwUpdateNavBadge();
      gwsRender();
      logOp(gwsText('已恢复默认设置', 'Settings reset to defaults'));
    }
  });

  document.addEventListener('change', function(ev) {
    var el = ev.target;
    if (!el || !el.id) return;
    if (el.id === 'gws-pinned-cli') { gwSaveSettings({ pinnedCliHarness: el.value }); }
    else if (el.id === 'gws-cmp-kind') { gwSaveSettings({ compressKind: el.value }); }
    else if (el.id === 'gws-cmp-mode') { gwSaveSettings({ compressMode: el.value }); }
    else if (el.id === 'gws-inc-chat') { gwSaveSettings({ includeCurrentChat: !!el.checked }); }
    else if (el.id === 'gws-inc-att') { gwSaveSettings({ includeAttachments: !!el.checked }); }
    else if (el.id === 'gws-inc-int') { gwSaveSettings({ includeIntent: !!el.checked }); }
    else if (el.id === 'gws-default-view') { gwSaveSettings({ defaultView: el.value }); }
    else if (el.id === 'gws-default-filter') {
      gwSaveSettings({ defaultTaskFilter: el.value });
      var flt = document.getElementById('flt-status');
      if (flt) { flt.value = el.value; flt.dispatchEvent(new Event('change')); }
    }
    else if (el.id === 'gws-poll-ms') {
      var ms = Number(el.value) || 10000;
      gwSaveSettings({ pollMs: ms });
      logOp(gwsText('刷新间隔已保存（下次进入页面生效）', 'Poll interval saved'));
    }
    else if (el.id === 'gws-agent-name') {
      var v = (el.value || '').trim() || 'gateway-operator';
      try { localStorage.setItem('allharness.cockpit.agent', v); } catch (e) {}
      var fa = document.getElementById('f-agent');
      if (fa) fa.value = v;
      logOp(gwsText('默认身份已更新为 ' + v, 'Identity updated: ' + v));
    }
  });

  document.addEventListener('keydown', function(ev) {
    if (ev.key !== 'Enter') return;
    var el = ev.target;
    if (el && el.closest && el.closest('#gws-pwd-form') && el.tagName === 'INPUT' && el.type !== 'checkbox') {
      ev.preventDefault();
      gwsSavePassword();
    }
  });
}

function gwSettingsInit() {
  gwsBind();
  var s = gwGetSettings();
  gwSyncCmpState(s);
  if (s.defaultTaskFilter) {
    var flt = document.getElementById('flt-status');
    if (flt && !flt.value) flt.value = s.defaultTaskFilter;
  }
  gwsLoadProviders(false);
  gwUpdateNavBadge();
}

window.gwGetSettings = gwGetSettings;
window.gwSaveSettings = gwSaveSettings;
window.gwSettingsRender = gwsRender;
window.gwSettingsInit = gwSettingsInit;
window.gwUpdateSettingsBadge = gwUpdateNavBadge;
})();

/* 运维与适配器页（#view-ops）渐进增强：
   原因：#view-ops 的 HTML 模板与 renderDeploy/renderSkills/renderEngine/renderStorage 位于已达行数上限且被其他任务锁定的 cockpit.html 中，
   新增独立脚本又需修改 page.py，因此在此处以作用域限定样式 + 轻量增强器方式无侵入注入页头与实时指标条。 */
(function opsHeroEnhancer() {
  'use strict';
  var rafId = 0;
  var observed = false;

  function opsText(zh, en) {
    return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh;
  }

  function opsIcon(kind) {
    var d = {
      wrench: '<path d="M11.8 3.2a3.6 3.6 0 0 0-4.6 4.6L3 12a2.1 2.1 0 0 0 3 3l4.2-4.2a3.6 3.6 0 0 0 4.6-4.6l-2.3 2.3-2.1-.7-.7-2.1z"/>',
      deploy: '<path d="M4.5 13.5 9 3l4.5 10.5M6.2 10h5.6"/>',
      storage: '<ellipse cx="9" cy="5" rx="5.5" ry="2.2"/><path d="M3.5 5v8c0 1.2 2.5 2.2 5.5 2.2s5.5-1 5.5-2.2V5"/><path d="M3.5 9c0 1.2 2.5 2.2 5.5 2.2s5.5-1 5.5-2.2"/>',
      adapter: '<rect x="3" y="4" width="12" height="10" rx="2"/><path d="M6.5 8h5M6.5 11h3"/>',
      role: '<path d="M9 2.5 14.5 5v4.2c0 3.2-2.3 5.5-5.5 6.3-3.2-.8-5.5-3.1-5.5-6.3V5z"/>'
    }[kind] || '<circle cx="9" cy="9" r="3"/>';
    return '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + '</svg>';
  }

  function switchSubtab(name) {
    var tab = document.querySelector('#view-ops .subtab[data-subtab="' + name + '"]');
    if (tab) tab.click();
  }

  function syncStats() {
    var hero = document.querySelector('#view-ops .ops-hero');
    if (!hero) return;

    var depSrc = document.getElementById('s-deploy');
    var depRaw = (depSrc && depSrc.textContent || '--').trim();
    var depVal = depRaw.replace(/^DEPLOY:\s*/i, '') || '--';
    var depTone = 'accent';
    if (/IDLE/i.test(depVal)) depTone = 'ok';
    else if (/QUEUED|%/i.test(depVal)) depTone = 'accent';
    else if (/OFF|离线|--/i.test(depVal)) depTone = 'warn';

    var stoSrc = document.getElementById('storage-meta');
    var stoVal = (stoSrc && stoSrc.textContent || '--').trim() || '--';

    var ccpSrc = document.getElementById('s-ccp');
    var ccpRaw = (ccpSrc && ccpSrc.textContent || '--').trim();
    var ccpVal = ccpRaw.replace(/^CCP:\s*/i, '') || '--';
    var ccpTone = (/OFF|--/i.test(ccpVal)) ? 'warn' : 'ok';

    var roleSrc = document.getElementById('nb-role');
    var roleRaw = (roleSrc && roleSrc.textContent || 'VIEW').trim().toUpperCase();
    var isOp = roleRaw === 'OP';
    var roleVal = isOp ? opsText('操作员', 'Operator') : opsText('只读', 'Viewer');
    var roleTone = isOp ? 'accent' : 'ok';

    var setStat = function(key, val, tone) {
      var card = hero.querySelector('.ops-stat[data-ops-stat="' + key + '"]');
      if (!card) return;
      card.setAttribute('data-tone', tone);
      var vEl = card.querySelector('.ops-stat-val');
      if (vEl && vEl.textContent !== val) vEl.textContent = val;
    };
    setStat('deploy', depVal, depTone);
    setStat('storage', stoVal, 'violet');
    setStat('ccp', ccpVal, ccpTone);
    setStat('role', roleVal, roleTone);
  }

  function scheduleSync() {
    if (rafId) return;
    rafId = requestAnimationFrame(function() {
      rafId = 0;
      syncStats();
    });
  }

  function updateHeroLabels() {
    var hero = document.querySelector('#view-ops .ops-hero');
    if (!hero) return;
    var titleEl = hero.querySelector('.ops-title');
    var subEl = hero.querySelector('.ops-sub');
    if (titleEl) titleEl.textContent = opsText('网关运维与适配器', 'Gateway Ops & Adapters');
    if (subEl) subEl.textContent = opsText('发布流水线 · SQLite WAL 存储 · 主站适配器 · 实时操作日志', 'Deploy pipeline · SQLite WAL storage · main-site adapters · live operation log');
    var map = {
      deploy: [opsText('发布队列', 'Deploy Pipeline'), opsText('点击查看流水线', 'Open pipeline')],
      storage: [opsText('存储引擎', 'Storage Engine'), 'SQLite WAL'],
      ccp: [opsText('共享技能 CCP', 'Shared Skills CCP'), opsText('点击查看适配器', 'Open adapters')],
      role: [opsText('当前权限', 'Access Role'), opsText('本机会话权限', 'Session privilege')]
    };
    Object.keys(map).forEach(function(k) {
      var card = hero.querySelector('.ops-stat[data-ops-stat="' + k + '"]');
      if (!card) return;
      var lbl = card.querySelector('.ops-stat-lbl');
      var sub = card.querySelector('.ops-stat-sub');
      if (lbl) lbl.textContent = map[k][0];
      if (sub) sub.textContent = map[k][1];
    });
    syncStats();
  }

  function observeSources() {
    if (observed || typeof MutationObserver === 'undefined') return;
    observed = true;
    ['s-deploy', 'storage-meta', 's-ccp', 'nb-role'].forEach(function(id) {
      var node = document.getElementById(id);
      if (!node) return;
      var mo = new MutationObserver(scheduleSync);
      mo.observe(node, { childList: true, characterData: true, subtree: true });
    });
  }

  function ensureOpsHero() {
    var view = document.getElementById('view-ops');
    if (!view) return;
    if (!view.querySelector('.ops-hero')) {
      var hero = document.createElement('header');
      hero.className = 'ops-hero';
      hero.innerHTML =
        '<div class="ops-hero-top">' +
          '<div class="ops-hero-id">' +
            '<span class="ops-mark">' + opsIcon('wrench') + '</span>' +
            '<div>' +
              '<div class="ops-eyebrow">GATEWAY · OPS</div>' +
              '<h2 class="ops-title"></h2>' +
              '<p class="ops-sub"></p>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="ops-stats">' +
          '<button type="button" class="ops-stat clickable" data-ops-stat="deploy" data-tone="accent" data-ops-subtab="deploy"><div class="ops-stat-top"><span class="ops-stat-ico">' + opsIcon('deploy') + '</span><span class="ops-stat-lbl"></span></div><div class="ops-stat-val">--</div><div class="ops-stat-sub"></div></button>' +
          '<div class="ops-stat" data-ops-stat="storage" data-tone="violet"><div class="ops-stat-top"><span class="ops-stat-ico">' + opsIcon('storage') + '</span><span class="ops-stat-lbl"></span></div><div class="ops-stat-val">--</div><div class="ops-stat-sub"></div></div>' +
          '<button type="button" class="ops-stat clickable" data-ops-stat="ccp" data-tone="warn" data-ops-subtab="adapters"><div class="ops-stat-top"><span class="ops-stat-ico">' + opsIcon('adapter') + '</span><span class="ops-stat-lbl"></span></div><div class="ops-stat-val">--</div><div class="ops-stat-sub"></div></button>' +
          '<div class="ops-stat" data-ops-stat="role" data-tone="accent"><div class="ops-stat-top"><span class="ops-stat-ico">' + opsIcon('role') + '</span><span class="ops-stat-lbl"></span></div><div class="ops-stat-val">--</div><div class="ops-stat-sub"></div></div>' +
        '</div>';
      hero.addEventListener('click', function(ev) {
        var btn = ev.target.closest('[data-ops-subtab]');
        if (btn) switchSubtab(btn.getAttribute('data-ops-subtab'));
      });
      var subnav = view.querySelector('.subnav');
      if (subnav) view.insertBefore(hero, subnav);
      else view.insertBefore(hero, view.firstChild);
    }
    updateHeroLabels();
    observeSources();
  }

  window.addEventListener('cockpit:langchange', updateHeroLabels);
  window.addEventListener('cockpit:projects-updated', function() {
    gwsLoadProviders(true);
  });
  window.addEventListener('cockpit:viewchange', function(ev) {
    if (ev && ev.detail && ev.detail.view === 'ops') ensureOpsHero();
  });
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', ensureOpsHero);
  } else {
    ensureOpsHero();
  }
})();
