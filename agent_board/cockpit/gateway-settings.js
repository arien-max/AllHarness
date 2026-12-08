/* 网关左侧「设置」控制面（#view-settings）：
   对标 Linear / Vercel / Raycast + iOS 26 Liquid Glass 设计体系：
   - 顶层态势指挥舱（Command Deck + 5 格实时 KPI + 跨分栏即时秒搜，零 IME 断字）
   - 主从双栏大模型 API 工作台（单卡内联流式测速、端点实时规范化预览、防误删确认、超时高级项）
   - 压缩与交接双栏路由、工作台外观/双语/三档性能(Full·Balanced·Eco)/实时轮询联动
   - 访问密码安全态势（零明文初始口令暴露、显隐切换、ASCII/强度实时校验、网关进程状态联动） */
(function() {
'use strict';

var SETTINGS_KEY = 'allharness.cockpit.settings';
var LEGACY_COCKPIT_PFX = 'flow' + 'ops.cockpit.';
var VALID_BACKENDS = ['auto', 'api', 'cli'];
var VALID_CMP_KINDS = ['handoff', 'full'];
var VALID_CMP_MODES = ['compact', 'balanced', 'detailed'];
var VALID_CHAT_CMP = ['api', 'instant'];
var VALID_VIEWS = ['tasks', 'chat', 'collaboration', 'overview', 'harnesses', 'projects', 'mcp', 'kb', 'topology', 'ops', 'settings'];
var VALID_FILTERS = ['', 'live', 'active', 'stale', 'exclusive', 'handoff', 'done'];
var VALID_POLL_MS = [5000, 10000, 20000, 30000, 60000];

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
  contextMax: 4194304,
  timeoutSec: 120
};

var MODEL_PRESETS = [
  { vendor: 'deepseek', label: 'DeepSeek', name: 'DeepSeek V4.1 Flash', model: 'deepseek-flash', baseUrl: 'https://api.deepseek.com/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 1048576, temperature: 0.2, timeoutSec: 120 },
  { vendor: 'openai', label: 'OpenAI', name: 'GPT-6.2 Sol', model: 'gpt-6.2-sol', baseUrl: 'https://api.openai.com/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 1050000, temperature: 1.0, timeoutSec: 120 },
  { vendor: 'moonshot', label: 'Kimi / Moonshot', name: 'Kimi K3.1 Pro', model: 'kimi-k3.1-pro', baseUrl: 'https://api.moonshot.ai/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 1048576, temperature: 1.0, timeoutSec: 120 },
  { vendor: 'zhipu', label: '智谱 GLM', name: 'GLM-5.3', model: 'glm-5.3', baseUrl: 'https://open.bigmodel.cn/api/paas/v4', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 1048576, temperature: 1.0, timeoutSec: 120 },
  { vendor: 'local', label: 'Ollama 本地', name: 'Ollama Local', model: 'qwen2.5:14b', baseUrl: 'http://127.0.0.1:11434/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: 131072, temperature: 0.2, timeoutSec: 180 },
  { vendor: 'proxy', label: '本机代理 / vLLM', name: 'Local OpenAI Proxy', model: 'gpt-4o', baseUrl: 'http://127.0.0.1:8000/v1', maxTokens: TOKEN_DEFAULTS.output, contextTokens: TOKEN_DEFAULTS.context, temperature: 0.2, timeoutSec: 180 }
];

var gwsEditProviderId = '';
var gwsSelectedPresetIdx = -1;
var gwsProviderFilter = 'all'; // 'all' | 'chat' | 'compress'
var gwsTestStatus = { id: '', ok: null, text: '' };
var gwsCardTests = {}; // { [providerId]: { running: bool, ok: bool|null, text: string } }
var gwsProviders = [];
var gwsRecognizedProjects = [];
var gwsProvidersLoading = false;
var gwsProvidersLoadedOnce = false;
var gwsProvidersError = '';
var gwsProvidersForbidden = false;
var gwsOaiDraft = null;
var gwsOaiFormReset = false;
var gwsOaiAdvOpen = false;
var gwsActiveTab = (function() {
  try {
    return localStorage.getItem('allharness.cockpit.settingsTab') || localStorage.getItem(LEGACY_COCKPIT_PFX + 'settingsTab') || 'models';
  } catch (e) {
    return 'models';
  }
})();
var gwsSearchQuery = '';
var gwsComposing = false;
var gwsAuthStatus = null;
var gwsAuthLoading = false;
var gwsPwdFeedback = { ok: null, text: '' };
var gwsLogoutBusy = false;
var gwsGwStatus = null;
var gwsGwLoading = false;
var gwsCliProbing = false;

function gwsLangMode() {
  if (typeof state !== 'undefined' && (state.lang === 'en' || state.lang === 'zh' || state.lang === 'both')) {
    return state.lang;
  }
  return 'zh';
}

function gwsText(zh, en) {
  var m = gwsLangMode();
  if (m === 'en') return en;
  if (m === 'both' && zh !== en) return zh + ' / ' + en;
  return zh;
}

function gwsIcon(kind) {
  var paths = {
    gear: '<circle cx="9" cy="9" r="2.4"/><path d="M9 2.2v1.6M9 14.2v1.6M2.2 9h1.6M14.2 9h1.6M4.2 4.2l1.1 1.1M12.7 12.7l1.1 1.1M13.8 4.2l-1.1 1.1M5.3 12.7l-1.1 1.1"/>',
    model: '<path d="m9 2.3 5.5 3.1v7.2L9 15.7 3.5 12.6V5.4Z"/><path d="m3.5 5.4 5.5 3.2 5.5-3.2M9 8.6v7.1"/>',
    compress: '<path d="M4 4h4v4M4 4l4.2 4.2M14 14h-4v-4M14 14l-4.2-4.2M14 4h-4v4M14 4 9.8 8.2M4 14h4v-4M4 14l4.2-4.2"/>',
    sliders: '<path d="M3 5h12M3 9h12M3 13h12"/><circle cx="6.5" cy="5" r="1.6"/><circle cx="11.5" cy="9" r="1.6"/><circle cx="8" cy="13" r="1.6"/>',
    shield: '<path d="M9 2.3 14.5 4.8v4.3c0 3.3-2.3 5.7-5.5 6.6-3.2-.9-5.5-3.3-5.5-6.6V4.8Z"/><path d="m6.7 9.1 1.6 1.6 3.1-3.2"/>',
    cli: '<rect x="2.5" y="3.5" width="13" height="11" rx="2"/><path d="m5.5 7 2.2 2-2.2 2M9.5 11h3"/>',
    bolt: '<path d="M10.2 2.2 4.5 9.8h4.1l-.8 6 5.7-7.6H9.4Z"/>',
    search: '<circle cx="8" cy="8" r="4.6"/><path d="m11.5 11.5 3.5 3.5"/>',
    download: '<path d="M9 3v8.5M5.8 8.5 9 11.8l3.2-3.3M3.5 14.5h11"/>',
    upload: '<path d="M9 11.8V3.3M5.8 6.5 9 3.2l3.2 3.3M3.5 14.5h11"/>',
    reset: '<path d="M3.5 9a5.5 5.5 0 1 0 1.6-3.9L3.5 6.7"/><path d="M3.5 3.5v3.2h3.2"/>',
    logout: '<path d="M10.5 3.5H5.5a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h5"/><path d="M8 9h7.5M12.8 6.2 15.5 9l-2.7 2.8"/>',
    eye: '<path d="M2.2 9s2.5-4.5 6.8-4.5S15.8 9 15.8 9s-2.5 4.5-6.8 4.5S2.2 9 2.2 9Z"/><circle cx="9" cy="9" r="2.1"/>',
    close: '<path d="m5 5 8 8M13 5l-8 8"/>'
  };
  var d = paths[kind] || paths.gear;
  return '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + d + '</svg>';
}

function gwsHelpTip(tipZh, tipEn) {
  var tip = gwsText(tipZh, tipEn);
  return '<span class="gws-help" tabindex="0" role="note" title="' + esc(tip) + '" aria-label="' + esc(tip) + '">?</span>';
}

function gwSanitizeSettings(input) {
  var src = (input && typeof input === 'object' && !Array.isArray(input)) ? input : {};
  var out = Object.assign({}, DEFAULT_SETTINGS);
  if (VALID_BACKENDS.indexOf(src.pinnedBackend) >= 0) out.pinnedBackend = src.pinnedBackend;
  if (typeof src.pinnedCliHarness === 'string') out.pinnedCliHarness = src.pinnedCliHarness.trim().slice(0, 64);
  if (VALID_CMP_KINDS.indexOf(src.compressKind) >= 0) out.compressKind = src.compressKind;
  if (VALID_CMP_MODES.indexOf(src.compressMode) >= 0) out.compressMode = src.compressMode;
  if (VALID_CHAT_CMP.indexOf(src.chatCompressBackend) >= 0) out.chatCompressBackend = src.chatCompressBackend;
  if (typeof src.includeCurrentChat === 'boolean') out.includeCurrentChat = src.includeCurrentChat;
  if (typeof src.includeAttachments === 'boolean') out.includeAttachments = src.includeAttachments;
  if (typeof src.includeIntent === 'boolean') out.includeIntent = src.includeIntent;
  if (VALID_VIEWS.indexOf(src.defaultView) >= 0) out.defaultView = src.defaultView;
  if (VALID_FILTERS.indexOf(src.defaultTaskFilter) >= 0) out.defaultTaskFilter = src.defaultTaskFilter;
  var pm = Number(src.pollMs);
  if (isFinite(pm) && pm >= 2000 && pm <= 120000) {
    out.pollMs = VALID_POLL_MS.indexOf(pm) >= 0 ? pm : Math.round(pm / 1000) * 1000;
  }
  return out;
}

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

function gwsNormalizeEndpointUrl(baseUrl) {
  var raw = String(baseUrl || '').trim().replace(/\/+$/, '');
  if (!raw) return '';
  if (/\/chat\/completions$/i.test(raw)) return raw;
  var m = raw.match(/^https?:\/\/[^\/]+(\/.*)?$/i);
  if (!m) return raw + '/v1/chat/completions';
  var pathPart = (m[1] || '').replace(/\/+$/, '');
  return pathPart ? (raw + '/chat/completions') : (raw + '/v1/chat/completions');
}

function gwsEndpointHost(baseUrl) {
  var raw = String(baseUrl || '').trim();
  var m = raw.match(/^https?:\/\/([^\/?#]+)/i);
  return m ? m[1] : raw;
}

function gwsInferVendor(p) {
  var hay = ((p && p.name) + ' ' + (p && p.model) + ' ' + (p && p.baseUrl)).toLowerCase();
  if (hay.indexOf('deepseek') >= 0) return { key: 'deepseek', tag: 'DS' };
  if (hay.indexOf('openai') >= 0 || hay.indexOf('gpt-') >= 0) return { key: 'openai', tag: 'OA' };
  if (hay.indexOf('moonshot') >= 0 || hay.indexOf('kimi') >= 0) return { key: 'moonshot', tag: 'KM' };
  if (hay.indexOf('bigmodel') >= 0 || hay.indexOf('glm') >= 0) return { key: 'zhipu', tag: 'GLM' };
  if (hay.indexOf('11434') >= 0 || hay.indexOf('ollama') >= 0) return { key: 'local', tag: 'OL' };
  return { key: 'proxy', tag: 'API' };
}

function gwGetSettings() {
  var raw = {};
  try {
    raw = JSON.parse(localStorage.getItem(SETTINGS_KEY) || localStorage.getItem(LEGACY_COCKPIT_PFX + 'settings') || '{}') || {};
  } catch (e) {
    raw = {};
  }
  return gwSanitizeSettings(Object.assign({}, DEFAULT_SETTINGS, raw));
}

function gwSaveSettings(patch) {
  var merged = Object.assign({}, gwGetSettings(), patch || {});
  var next = gwSanitizeSettings(merged);
  try {
    localStorage.setItem(SETTINGS_KEY, JSON.stringify(next));
  } catch (e) {}
  gwSyncCmpState(next);
  gwUpdateNavBadge();
  if (patch && Object.prototype.hasOwnProperty.call(patch, 'pollMs')) {
    if (typeof state !== 'undefined' && state.fallbackCtrl && typeof state.fallbackCtrl.reschedule === 'function') {
      state.fallbackCtrl.reschedule();
    }
  }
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

function gwsSyncTaskFilterToBoard(filterVal, triggerFetch) {
  var clean = VALID_FILTERS.indexOf(filterVal) >= 0 ? filterVal : '';
  if (typeof state !== 'undefined') {
    state.status = clean;
  }
  var flt = document.getElementById('flt-status');
  if (flt) {
    flt.value = clean;
    if (typeof window.uiSelectSync === 'function') window.uiSelectSync(flt);
    if (triggerFetch) {
      flt.dispatchEvent(new Event('input', { bubbles: true }));
    }
  }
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
    return masked + ' · ' + gwsText('永久保存', 'stored');
  }
  if (p && p.apiKeyExpired) return gwsText('密钥需重填', 're-enter key');
  return gwsText('免密钥 / 未填', 'No Key');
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
      finalize(gwsText('当前是只读会话，请用 operator 密码重新解锁', 'Read-only session; re-unlock with operator password'));
    } else if (role === 'operator') {
      finalize('');
    } else {
      finalize(gwsText('会话失效或未登录，请重新解锁', 'Session invalid; please unlock again'));
    }
  }, function() { finalize(''); });
}

function gwsLoadProviders(force) {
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

function gwsLoadGatewayStatus() {
  if (gwsGwLoading) return Promise.resolve();
  gwsGwLoading = true;
  return fetchJson('/_board/api/gateway/status', { headers: headers() }, 6000).then(function(res) {
    if (res && res.ok && res.body && res.body.ok) {
      gwsGwStatus = res.body;
    }
  }).catch(function() {}).finally(function() {
    gwsGwLoading = false;
    if (typeof state !== 'undefined' && state.view === 'settings') gwsRender();
  });
}

function gwsFmtUptime(sec) {
  var s = Math.max(0, Math.floor(Number(sec) || 0));
  if (!s) return '--';
  var d = Math.floor(s / 86400);
  var h = Math.floor((s % 86400) / 3600);
  var m = Math.floor((s % 3600) / 60);
  if (d > 0) return d + 'd ' + h + 'h';
  if (h > 0) return h + 'h ' + m + 'm';
  return m > 0 ? (m + 'm') : (s + 's');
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
  if (!document.getElementById('gws-oai-id')) return;
  var advEl = document.getElementById('gws-oai-adv');
  if (advEl) gwsOaiAdvOpen = !!advEl.open;
  gwsOaiDraft = {
    id: gwsOaiField('gws-oai-id'),
    name: gwsOaiField('gws-oai-name'),
    model: gwsOaiField('gws-oai-model'),
    url: gwsOaiField('gws-oai-url'),
    key: gwsOaiField('gws-oai-key'),
    temp: gwsOaiField('gws-oai-temp'),
    maxtok: gwsOaiField('gws-oai-maxtok'),
    ctx: gwsOaiField('gws-oai-context'),
    timeout: gwsOaiField('gws-oai-timeout'),
    stream: gwsOaiChecked('gws-oai-stream', true),
    chat: gwsOaiChecked('gws-oai-chat', true),
    comp: gwsOaiChecked('gws-oai-comp', true),
    def: gwsOaiChecked('gws-oai-def', false)
  };
}

function gwsMatchesSearch(keywords) {
  var q = String(gwsSearchQuery || '').trim().toLowerCase();
  if (!q) return true;
  return String(keywords || '').toLowerCase().indexOf(q) >= 0;
}

function gwsEvaluatePassword(pw) {
  var s = String(pw || '');
  if (!s) return { level: 0, valid: false, label: '' };
  var asciiOk = true;
  for (var i = 0; i < s.length; i++) {
    var code = s.charCodeAt(i);
    if (code < 32 || code >= 127) { asciiOk = false; break; }
  }
  if (!asciiOk) {
    return { level: 1, valid: false, label: gwsText('仅支持可打印 ASCII 字符', 'Printable ASCII only'), err: true };
  }
  if (s.length < 6 || s.length > 128) {
    return { level: 1, valid: false, label: gwsText('需 6–128 位（当前 ' + s.length + ' 位）', '6–128 chars (' + s.length + ' now)'), err: true };
  }
  var classes = (/[a-z]/.test(s) ? 1 : 0) + (/[A-Z]/.test(s) ? 1 : 0) + (/\d/.test(s) ? 1 : 0) + (/[^a-zA-Z0-9]/.test(s) ? 1 : 0);
  var lvl = s.length >= 12 && classes >= 3 ? 4 : (s.length >= 9 && classes >= 2 ? 3 : 2);
  var txt = lvl === 4 ? gwsText('高强度 · 符合规范', 'Strong · valid') : (lvl === 3 ? gwsText('中等强度 · 符合规范', 'Good · valid') : gwsText('基础强度 · 建议混用大小写/数字', 'Fair · valid'));
  return { level: lvl, valid: true, label: txt, err: false };
}

function gwsUpdatePwdMeterDom() {
  var newEl = document.getElementById('gws-pwd-new');
  var cfmEl = document.getElementById('gws-pwd-confirm');
  var bars = document.getElementById('gws-pwd-bars');
  var hint = document.getElementById('gws-pwd-hint');
  if (!newEl || !bars || !hint) return;
  var nw = newEl.value || '';
  var cfm = cfmEl ? (cfmEl.value || '') : '';
  if (!nw) {
    bars.setAttribute('data-level', '0');
    hint.className = 'gws-pwd-hint';
    hint.textContent = gwsText('6–128 位可打印 ASCII，留空则不修改管理密码', '6–128 printable ASCII; leave blank to keep current');
    return;
  }
  var ev = gwsEvaluatePassword(nw);
  bars.setAttribute('data-level', String(ev.level));
  if (ev.err) {
    hint.className = 'gws-pwd-hint err';
    hint.textContent = ev.label;
    return;
  }
  if (cfm && nw !== cfm) {
    hint.className = 'gws-pwd-hint err';
    hint.textContent = gwsText('两次输入的新管理密码不一致', 'Confirmation does not match');
    return;
  }
  hint.className = 'gws-pwd-hint ok';
  hint.textContent = ev.label + (cfm && nw === cfm ? (' · ' + gwsText('已匹配', 'Matched')) : '');
}

function gwsUpdateEndpointPreviewDom() {
  var urlEl = document.getElementById('gws-oai-url');
  var prevEl = document.getElementById('gws-endpoint-preview');
  if (!urlEl || !prevEl) return;
  var norm = gwsNormalizeEndpointUrl(urlEl.value);
  prevEl.innerHTML = norm
    ? (esc(gwsText('实际请求端点：', 'Target endpoint: ')) + '<code>' + esc(norm) + '</code>')
    : esc(gwsText('输入 Base URL 后自动补全 /v1/chat/completions 端点', 'Auto-resolves to /v1/chat/completions'));
}

function gwsSwitchHtml(id, checked, labelZh, labelEn, tipZh, tipEn) {
  return '<label class="gws-switch" for="' + esc(id) + '">' +
    '<span class="gws-switch-lbl"><span>' + esc(gwsText(labelZh, labelEn)) + '</span>' + (tipZh ? gwsHelpTip(tipZh, tipEn || tipZh) : '') + '</span>' +
    '<input type="checkbox" id="' + esc(id) + '"' + (checked ? ' checked' : '') + '>' +
  '</label>';
}

function gwsBuildSectionsHtml(ctx) {
  var s = ctx.s;
  var providers = ctx.providers;
  var curProv = ctx.curProv;
  var cliAll = ctx.cliAll;
  var cliAvail = ctx.cliAvail;
  var searching = !!String(gwsSearchQuery || '').trim();

  /* ── Section 1: Models Master-Detail Workbench ── */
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

  var filteredProviders = providers.filter(function(p) {
    if (gwsProviderFilter === 'chat' && p.useForChat === false) return false;
    if (gwsProviderFilter === 'compress' && p.useForCompression === false) return false;
    if (searching) {
      return gwsMatchesSearch([p.name, p.model, p.baseUrl, 'model api openai deepseek kimi glm ollama 模型 密钥 测速'].join(' '));
    }
    return true;
  });

  var provListHtml;
  if (filteredProviders.length) {
    provListHtml = filteredProviders.map(function(p) {
      var vd = gwsInferVendor(p);
      var ct = gwsCardTests[p.id] || null;
      var badges =
        (p.isDefaultCompressor ? '<span class="chip green">' + esc(gwsText('默认压缩', 'Default')) + '</span>' : '') +
        (p.useForChat !== false ? '<span class="chip blue">' + esc(gwsText('AI 对话', 'Chat')) + '</span>' : '') +
        (p.useForCompression !== false ? '<span class="chip">' + esc(gwsText('压缩', 'Compress')) + '</span>' : '') +
        (p.stream !== false ? '<span class="chip mono">SSE</span>' : '');
      var testBadgeHtml = ct
        ? '<span class="gws-test-badge ' + (ct.running ? 'run' : (ct.ok ? 'ok' : 'err')) + '" title="' + esc(ct.text || '') + '">' + esc(ct.text || '') + '</span>'
        : '<span class="dim mono" style="font-size:10.5px">' + esc(p.timeoutSec ? (p.timeoutSec + 's timeout') : '120s timeout') + '</span>';
      return '<div class="gws-oai-card' + (curProv && curProv.id === p.id ? ' editing' : '') + '">' +
        '<div class="gws-oai-top">' +
          '<div class="gws-oai-id">' +
            '<span class="gws-vendor-avatar" data-vendor="' + esc(vd.key) + '">' + esc(vd.tag) + '</span>' +
            '<div class="gws-oai-main">' +
              '<div class="gws-oai-name">' + esc(p.name || p.model) + ' ' + badges + '</div>' +
              '<div class="gws-oai-meta">' +
                '<span class="gws-meta-pill">' + esc(p.model) + '</span>' +
                '<span class="gws-meta-pill" title="' + esc(p.endpointUrl || p.baseUrl) + '">' + esc(gwsEndpointHost(p.baseUrl)) + '</span>' +
                '<span class="gws-meta-pill">' + esc(gwsTokenMeta(p)) + '</span>' +
                '<span class="gws-meta-pill ' + (p.hasApiKey ? 'key-ok' : (p.apiKeyExpired ? 'key-miss' : '')) + '">' + esc(gwsKeyMeta(p)) + '</span>' +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div class="gws-oai-foot">' +
          testBadgeHtml +
          '<div class="gws-oai-acts">' +
            (!p.isDefaultCompressor && p.useForCompression !== false ? '<button type="button" class="btn sm" data-gws-def="' + esc(p.id) + '" title="' + esc(gwsText('设为默认上下文压缩模型', 'Set as default compressor')) + '">' + esc(gwsText('设为默认', 'Default')) + '</button>' : '') +
            '<button type="button" class="btn sm" data-gws-test-id="' + esc(p.id) + '"' + (ct && ct.running ? ' disabled' : '') + '>' + esc(ct && ct.running ? gwsText('测速中…', 'Testing…') : gwsText('测速', 'Test')) + '</button>' +
            '<button type="button" class="btn sm" data-gws-edit="' + esc(p.id) + '">' + esc(gwsText('编辑', 'Edit')) + '</button>' +
            '<button type="button" class="btn sm red" data-gws-del="' + esc(p.id) + '" title="' + esc(gwsText('删除模型配置（需二次确认）', 'Delete model (with confirmation)')) + '">' + esc(gwsText('删除', 'Delete')) + '</button>' +
          '</div>' +
        '</div>' +
      '</div>';
    }).join('');
  } else if (gwsProvidersError) {
    provListHtml = '<div class="empty">' +
      '<div>' + esc(gwsText('模型配置读取失败：', 'Failed to load model config: ') + gwsProvidersError) + '</div>' +
      '<div style="margin-top:8px">' +
        '<button type="button" class="btn sm" data-gws-prov-retry="1">' + esc(gwsText('重试', 'Retry')) + '</button>' +
        (gwsProvidersForbidden ? '<button type="button" class="btn sm" data-gws-prov-relock="1" style="margin-left:6px">' + esc(gwsText('重新解锁', 'Re-unlock')) + '</button>' : '') +
      '</div>' +
    '</div>';
  } else {
    provListHtml = '<div class="empty">' + esc(
      gwsProvidersLoading
        ? gwsText('正在读取模型配置…', 'Loading model config…')
        : (providers.length
          ? gwsText('当前筛选条件下没有匹配的模型。', 'No models match the active filter.')
          : gwsText('暂未配置 OpenAI 兼容模型，可在右侧工作台点选厂商预设一键填入。', 'No OpenAI-compatible models yet. Pick a vendor preset in the studio to start.'))
    ) + '</div>';
  }

  var presetHtml = MODEL_PRESETS.map(function(pr, idx) {
    return '<button type="button" class="gws-preset-btn' + (gwsSelectedPresetIdx === idx && !curProv ? ' active' : '') + '" data-gws-preset="' + idx + '">' + esc(pr.label) + '</button>';
  }).join('');

  var testTone = gwsTestStatus.ok === true ? ' ok' : (gwsTestStatus.ok === false ? ' err' : '');
  var testResHtml = '<span id="gws-oai-test-res" class="gws-feedback' + testTone + '">' + esc(gwsTestStatus.text || '') + '</span>';
  var normPreview = gwsNormalizeEndpointUrl(ctx.fvUrl);

  var modelsSectionMatch = gwsMatchesSearch('openai api model provider deepseek gpt kimi glm ollama baseurl token key stream 模型 密钥 预设 流式 测速 温度 上下文') || filteredProviders.length > 0;
  var modelsCardHtml =
    recProjHtml +
    '<div class="gws-models-split">' +
      '<div class="card">' +
        '<div class="card-head">' +
          '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('model') + '</span><span>' + esc(gwsText('已注册 API 模型池', 'Registered API Models')) + '</span></div>' +
          '<div style="display:flex;gap:7px;align-items:center;flex-wrap:wrap">' +
            '<div class="gws-filter-pills" role="group">' +
              '<button type="button" class="gws-fpill' + (gwsProviderFilter === 'all' ? ' active' : '') + '" data-gws-pfilter="all">' + esc(gwsText('全部', 'All')) + ' (' + providers.length + ')</button>' +
              '<button type="button" class="gws-fpill' + (gwsProviderFilter === 'chat' ? ' active' : '') + '" data-gws-pfilter="chat">' + esc(gwsText('对话', 'Chat')) + '</button>' +
              '<button type="button" class="gws-fpill' + (gwsProviderFilter === 'compress' ? ' active' : '') + '" data-gws-pfilter="compress">' + esc(gwsText('压缩', 'Compress')) + '</button>' +
            '</div>' +
            '<button type="button" class="btn sm primary" id="gws-oai-new">+ ' + esc(gwsText('新增模型', 'New Model')) + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="gws-card-body">' +
          '<div class="gws-oai-list">' + provListHtml + '</div>' +
        '</div>' +
      '</div>' +
      '<div class="card gws-studio-card">' +
        '<div class="card-head">' +
          '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('bolt') + '</span><span>' + esc(curProv ? gwsText('编辑模型：' + (curProv.name || curProv.model), 'Edit: ' + (curProv.name || curProv.model)) : gwsText('新增 OpenAI 兼容模型', 'Add OpenAI-Compatible Model')) + '</span></div>' +
          '<div class="card-meta">' + esc(curProv ? 'EDIT MODE' : 'STUDIO') + '</div>' +
        '</div>' +
        '<div class="gws-card-body">' +
          '<div class="gws-presets">' +
            '<span class="gws-preset-lab">' + esc(gwsText('厂商预设：', 'Presets:')) + '</span>' +
            presetHtml +
          '</div>' +
          '<form class="gws-form with-divider" id="gws-oai-form" autocomplete="off" novalidate>' +
            '<input type="hidden" id="gws-oai-id" value="' + esc(curProv ? curProv.id : '') + '">' +
            '<div class="gws-field"><label for="gws-oai-name">' + esc(gwsText('显示名称', 'Display Name')) + '</label><input id="gws-oai-name" autocomplete="off" value="' + esc(ctx.fvName) + '" placeholder="' + esc(gwsText('如 DeepSeek V4.1（可选）', 'e.g. DeepSeek V4.1')) + '"></div>' +
            '<div class="gws-field"><label for="gws-oai-model">' + esc(gwsText('模型 ID *', 'Model ID *')) + '</label><input id="gws-oai-model" autocomplete="off" value="' + esc(ctx.fvModel) + '" placeholder="' + esc(gwsText('必填，如 deepseek-chat', 'Required, e.g. gpt-4o')) + '"></div>' +
            '<div class="gws-field full">' +
              '<label for="gws-oai-url">' + esc(gwsText('API Base URL *', 'API Base URL *')) + ' ' + gwsHelpTip('支持标准 OpenAI /v1 地址或完整 /chat/completions 地址，系统自动规范化拼接。', 'Accepts base /v1 URL or full /chat/completions URL.') + '</label>' +
              '<input id="gws-oai-url" autocomplete="off" value="' + esc(ctx.fvUrl) + '" placeholder="' + esc(gwsText('https://api.deepseek.com/v1 或 http://127.0.0.1:11434/v1', 'https://api.openai.com/v1')) + '">' +
              '<div class="gws-endpoint-preview" id="gws-endpoint-preview">' +
                (normPreview ? (esc(gwsText('实际请求端点：', 'Target endpoint: ')) + '<code>' + esc(normPreview) + '</code>') : esc(gwsText('输入 Base URL 后自动补全 /v1/chat/completions 端点', 'Auto-resolves to /v1/chat/completions'))) +
              '</div>' +
            '</div>' +
            '<div class="gws-field full">' +
              '<label for="gws-oai-key"><span>API Key</span>' + gwsHelpTip('密钥以本机私有权限永久保存在网关存储，前端列表仅返回掩码；编辑时留空则继续沿用原密钥。', 'Stored privately on local gateway; masked in responses. Leave blank when editing to keep existing key.') + '</label>' +
              '<div class="gws-key-wrap">' +
                '<input id="gws-oai-key" name="gws_oai_key" type="password" autocomplete="new-password" data-lpignore="true" data-1p-ignore="true" data-bwignore="true" data-form-type="other" value="' + esc(ctx.fvKey) + '" placeholder="' + esc(curProv && curProv.hasApiKey ? (curProv.apiKeyMasked + gwsText('（留空保持不变）', ' (leave blank to keep)')) : 'sk-...') + '">' +
                '<button type="button" class="btn sm" id="gws-toggle-key">' + esc(gwsText('显示', 'Show')) + '</button>' +
              '</div>' +
            '</div>' +
            '<div class="gws-field">' +
              '<div class="gws-field-top"><label for="gws-oai-maxtok">' + esc(gwsText('单次输出预算', 'Output Budget')) + ' ' + gwsHelpTip('单次回复最大输出 Token（默认 25K）；超出目标模型上限时会自动协商降级。', 'Max output tokens per turn; auto-negotiates down on provider limit errors.') + '</label>' +
                '<span class="gws-quick-nums"><button type="button" class="gws-qnum" data-gws-qtok="gws-oai-maxtok:16384">16K</button><button type="button" class="gws-qnum" data-gws-qtok="gws-oai-maxtok:25000">25K</button><button type="button" class="gws-qnum" data-gws-qtok="gws-oai-maxtok:65536">64K</button></span>' +
              '</div>' +
              '<input id="gws-oai-maxtok" type="number" min="128" max="' + TOKEN_DEFAULTS.outputMax + '" step="1" value="' + esc(ctx.fvMaxtok) + '">' +
            '</div>' +
            '<div class="gws-field">' +
              '<div class="gws-field-top"><label for="gws-oai-context">' + esc(gwsText('上下文窗口', 'Context Window')) + ' ' + gwsHelpTip('输入+输出总上下文容量（支持 128K–4M），用于自动压缩阈值与容量水位计算。', 'Total input+output context window (128K–4M) for compaction budgeting.') + '</label>' +
                '<span class="gws-quick-nums"><button type="button" class="gws-qnum" data-gws-qtok="gws-oai-context:131072">128K</button><button type="button" class="gws-qnum" data-gws-qtok="gws-oai-context:1048576">1M</button><button type="button" class="gws-qnum" data-gws-qtok="gws-oai-context:2097152">2M</button></span>' +
              '</div>' +
              '<input id="gws-oai-context" type="number" min="4096" max="' + TOKEN_DEFAULTS.contextMax + '" step="1" value="' + esc(ctx.fvCtx) + '">' +
            '</div>' +
            '<div class="full gws-switch-grid">' +
              gwsSwitchHtml('gws-oai-stream', ctx.ckStream, 'SSE 流式传输', 'SSE Streaming', '实时逐块流式输出思考与正文', 'Stream tokens incrementally over SSE') +
              gwsSwitchHtml('gws-oai-chat', ctx.ckChat, '用于 AI 对话交接', 'Enable in AI Chat', '在 AI 对话交接与多 Agent 协作中可选用此模型', 'Available in AI Chat Handoff & Multi-Agent rooms') +
              gwsSwitchHtml('gws-oai-comp', ctx.ckComp, '用于上下文压缩', 'Enable Compression', '允许作为上下文精华提炼模型', 'Available for context compaction') +
              gwsSwitchHtml('gws-oai-def', ctx.ckDef, '默认压缩模型', 'Default Compressor', '打开压缩面板时默认选中的首选模型', 'Preselected model for context compression') +
            '</div>' +
            '<details class="full gws-adv" id="gws-oai-adv"' + (gwsOaiAdvOpen ? ' open' : '') + '>' +
              '<summary><span>' + esc(gwsText('高级参数（采样温度 · 请求超时）', 'Advanced (Temperature · Timeout)')) + '</span><span class="dim mono" style="font-size:11px">T=' + esc(ctx.fvTemp) + ' · ' + esc(ctx.fvTimeout) + 's</span></summary>' +
              '<div class="gws-adv-grid">' +
                '<div class="gws-field"><label for="gws-oai-temp">' + esc(gwsText('采样温度 (0–2)', 'Temperature')) + '</label><input id="gws-oai-temp" type="number" step="0.1" min="0" max="2" value="' + esc(ctx.fvTemp) + '"></div>' +
                '<div class="gws-field"><label for="gws-oai-timeout">' + esc(gwsText('单次请求超时（10–600 秒）', 'Request Timeout (10–600s)')) + '</label><input id="gws-oai-timeout" type="number" step="5" min="10" max="600" value="' + esc(ctx.fvTimeout) + '"></div>' +
              '</div>' +
            '</details>' +
            '<div class="full gws-actions-bar">' +
              '<button type="button" class="btn primary" id="gws-oai-save">' + esc(curProv ? gwsText('更新模型配置', 'Update Model') : gwsText('保存新增模型', 'Save Model')) + '</button>' +
              '<button type="button" class="btn" id="gws-oai-test">' + esc(gwsText('测试流式连通性', 'Test Stream')) + '</button>' +
              (curProv ? '<button type="button" class="btn" id="gws-oai-cancel">' + esc(gwsText('取消编辑', 'Cancel')) + '</button>' : '') +
              testResHtml +
            '</div>' +
          '</form>' +
        '</div>' +
      '</div>' +
    '</div>';

  /* ── Section 2: Compression & Handoff 2-Column Bento ── */
  var backendCards = [
    { id: 'auto', zh: '自动优选', en: 'Auto Smart', descZh: '有 API 模型优先流式 API，否则自动回退本机 CLI', descEn: 'Prefer streaming API if configured; fall back to CLI' },
    { id: 'api', zh: '大模型 API', en: 'Model API', descZh: '固定走 OpenAI 兼容 SSE 流式模型', descEn: 'Always route through OpenAI-compatible SSE API' },
    { id: 'cli', zh: '本机 CLI', en: 'Local CLI', descZh: '免额外 Key，直接复用本机已登录 CLI 执行器', descEn: 'Reuse local authenticated CLI harness directly' }
  ];
  var cliOpts = '<option value="">' + esc(gwsText('自动选择首个就绪 CLI', 'Auto-select first ready CLI')) + '</option>' +
    cliAll.map(function(h) {
      var label = (h.label || h.id) + (h.effectiveModel ? (' · ' + h.effectiveModel) : '') + (h.available ? '' : gwsText(' (未就绪)', ' (offline)'));
      return '<option value="' + esc(h.id) + '"' + (s.pinnedCliHarness === h.id ? ' selected' : '') + '>' + esc(label) + '</option>';
    }).join('');

  var compSectionMatch = gwsMatchesSearch('compress handoff cli api compact balanced detailed 压缩 置顶 交接 引擎 附件 意图 精简 均衡 细节');
  var compressionCardHtml =
    '<div class="gws-bento-2">' +
      '<div class="card">' +
        '<div class="card-head">' +
          '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('compress') + '</span><span>' + esc(gwsText('置顶与卡片压缩引擎路由', 'Compression Engine Routing')) + '</span> ' + gwsHelpTip('控制任务卡片与置顶栏点击「上下文压缩」时的默认执行通道，免去每次弹窗手动切换。', 'Controls default backend when compressing from task cards or pinned bar.') + '</div>' +
          '<div class="card-meta">CLI / API</div>' +
        '</div>' +
        '<div class="gws-card-body">' +
          '<div class="gws-radio-cards">' +
            backendCards.map(function(bc) {
              var active = s.pinnedBackend === bc.id;
              return '<button type="button" class="gws-rcard' + (active ? ' active' : '') + '" data-gws-backend="' + bc.id + '" aria-pressed="' + active + '">' +
                '<div class="gws-rcard-top"><span>' + esc(gwsText(bc.zh, bc.en)) + '</span><span class="gws-rcard-check">✓</span></div>' +
                '<div class="gws-rcard-desc">' + esc(gwsText(bc.descZh, bc.descEn)) + '</div>' +
              '</button>';
            }).join('') +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('首选本机 CLI 客户端', 'Preferred Local CLI')) + '</div><div class="gws-row-sub">' + esc(gwsText('CLI 模式或自动回退时优先调用', 'Used in CLI mode or auto-fallback')) + '</div></div>' +
            '<div class="gws-row-ctrl"><select id="gws-pinned-cli">' + cliOpts + '</select></div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('对话右栏默认快压方式', 'Chat Panel Default Mode')) + '</div><div class="gws-row-sub">' + esc(gwsText('AI 流式提炼 vs 毫秒级本地结构化快压', 'AI SSE distillation vs sub-100ms structural extract')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<div class="gws-seg">' +
                '<button type="button" class="' + (s.chatCompressBackend !== 'instant' ? 'active' : '') + '" data-gws-chat-cmp="api">' + esc(gwsText('AI 流式', 'AI Stream')) + '</button>' +
                '<button type="button" class="' + (s.chatCompressBackend === 'instant' ? 'active' : '') + '" data-gws-chat-cmp="instant">' + esc(gwsText('极速快压', 'Instant')) + '</button>' +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
      '<div class="card">' +
        '<div class="card-head">' +
          '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('sliders') + '</span><span>' + esc(gwsText('提炼粒度与默认信源', 'Granularity & Context Sources')) + '</span></div>' +
          '<div class="card-meta">' + esc(s.compressKind.toUpperCase() + ' · ' + s.compressMode.toUpperCase()) + '</div>' +
        '</div>' +
        '<div class="gws-card-body">' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('默认压缩目标形态', 'Compression Target')) + '</div><div class="gws-row-sub">' + esc(gwsText('交接包侧重未竟项与文件落点；全文侧重完整脉络', 'Handoff focuses on next steps & file anchors; Full summarizes whole thread')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<select id="gws-cmp-kind">' +
                '<option value="handoff"' + (s.compressKind === 'handoff' ? ' selected' : '') + '>' + esc(gwsText('交接压缩 (Handoff)', 'Handoff Package')) + '</option>' +
                '<option value="full"' + (s.compressKind === 'full' ? ' selected' : '') + '>' + esc(gwsText('全文压缩 (Full)', 'Full Thread')) + '</option>' +
              '</select>' +
            '</div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('信息保留精度档位', 'Retention Fidelity')) + '</div><div class="gws-row-sub">' + esc(gwsText('同步作用于卡片压缩弹窗与 AI 对话右栏', 'Shared across task compress modal & AI Chat panel')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<select id="gws-cmp-mode">' +
                '<option value="compact"' + (s.compressMode === 'compact' ? ' selected' : '') + '>' + esc(gwsText('精简速览', 'Compact')) + '</option>' +
                '<option value="balanced"' + (s.compressMode === 'balanced' ? ' selected' : '') + '>' + esc(gwsText('均衡精准', 'Balanced')) + '</option>' +
                '<option value="detailed"' + (s.compressMode === 'detailed' ? ' selected' : '') + '>' + esc(gwsText('细节保留', 'Detailed')) + '</option>' +
              '</select>' +
            '</div>' +
          '</div>' +
          '<div style="padding-top:4px">' +
            '<div class="gws-row-title" style="margin-bottom:8px">' + esc(gwsText('对话压缩默认采集信源', 'Default Context Sources')) + '</div>' +
            '<div class="gws-switch-grid">' +
              gwsSwitchHtml('gws-inc-chat', s.includeCurrentChat !== false, '当前会话消息', 'Current Chat') +
              gwsSwitchHtml('gws-inc-att', s.includeAttachments !== false, '挂载上下文附件', 'Attachments') +
              gwsSwitchHtml('gws-inc-int', s.includeIntent !== false, '输入框草稿意图', 'Composer Intent') +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>';

  /* ── Section 3: Workbench, Appearance & Runtime Performance Bento ── */
  var densityObj = (typeof window.__abDensity !== 'undefined' && window.__abDensity) ? window.__abDensity : null;
  var densityLabel = densityObj ? ((densityObj.scale || 1) + 'x · ' + String(densityObj.tier || 'regular').toUpperCase()) : '1x · REGULAR';
  var pinCount = (typeof state !== 'undefined' && Array.isArray(state.pinnedIds)) ? state.pinnedIds.length : 0;
  var sseLive = (typeof state !== 'undefined' && state.sseState === 'sse');

  var cliPillsHtml = cliAll.length
    ? cliAll.map(function(h) {
        return '<span class="gws-cli-pill"><span class="gws-cli-dot' + (h.available ? ' ok' : '') + '"></span>' +
          '<b>' + esc(h.label || h.id) + '</b>' +
          (h.effectiveModel ? '<span class="dim mono" title="' + esc(h.effectiveModel) + '">' + esc(h.effectiveModel) + '</span>' : '<span class="dim mono">' + esc(h.available ? 'ready' : 'offline') + '</span>') +
          '</span>';
      }).join('')
    : '<span class="dim" style="font-size:12px">' + esc(gwsText('尚未探测到 CLI，点击右侧重新探测刷新。', 'No CLIs probed yet.')) + '</span>';

  var viewOptions = [
    ['tasks', '任务调度台', 'Task Control'],
    ['chat', 'AI 对话交接', 'AI Chat Handoff'],
    ['collaboration', '多Agent协作', 'Multi-Agent Collab'],
    ['overview', '全局总览', 'Overview'],
    ['harnesses', 'Harness 中心', 'Harnesses'],
    ['projects', '项目与 Skills 共享', 'Projects & Skills'],
    ['mcp', 'MCP 服务中枢', 'MCP Hub'],
    ['kb', '自进化知识库', 'Knowledge Base'],
    ['topology', '拓扑与锁队列', 'Topology & Locks'],
    ['ops', '运维与发布流水线', 'Ops & Deploy'],
    ['settings', '网关设置', 'Settings']
  ];
  var filterOptions = [
    ['', '全部状态', 'All Statuses'],
    ['live', '活跃 + 排队', 'Active + Queued'],
    ['active', '仅进行中', 'Active Only'],
    ['stale', '可能掉线', 'Possibly Offline'],
    ['exclusive', '独占锁', 'Exclusive Locks'],
    ['handoff', '可接管', 'Takeover Ready'],
    ['done', '已收工', 'Completed']
  ];

  var prefSectionMatch = gwsMatchesSearch('theme dark light language bilingual perf full balanced eco rail view filter poll sse cli guide pin topology 主题 深色 浅色 语言 双语 性能 液态 省电 侧栏 首页 筛选 轮询 身份 探测 引导 拓扑');
  var preferencesCardHtml =
    '<div class="gws-bento-2">' +
      '<div class="card">' +
        '<div class="card-head">' +
          '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('gear') + '</span><span>' + esc(gwsText('外观主题、语言与渲染引擎', 'Appearance, Locale & Render Engine')) + '</span></div>' +
          '<div class="card-meta">' + esc(gwsText('即时生效', 'LIVE')) + '</div>' +
        '</div>' +
        '<div class="gws-card-body">' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('色彩主题', 'Color Theme')) + '</div><div class="gws-row-sub">' + esc(gwsText('深色晶体 / 浅色液态玻璃', 'Dark Crystal / Light Liquid Glass')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<div class="gws-seg">' +
                '<button type="button" class="' + (ctx.curTheme === 'dark' ? 'active' : '') + '" data-gws-theme="dark">' + esc(gwsText('深色', 'Dark')) + '</button>' +
                '<button type="button" class="' + (ctx.curTheme === 'light' ? 'active' : '') + '" data-gws-theme="light">' + esc(gwsText('浅色', 'Light')) + '</button>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('界面语言模式', 'Interface Language')) + '</div><div class="gws-row-sub">' + esc(gwsText('无损 DOM 实时互译，支持中英双语对照', 'Lossless live translation with bilingual mode')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<div class="gws-seg">' +
                '<button type="button" class="' + (ctx.curLang === 'zh' ? 'active' : '') + '" data-gws-lang="zh">中文</button>' +
                '<button type="button" class="' + (ctx.curLang === 'en' ? 'active' : '') + '" data-gws-lang="en">EN</button>' +
                '<button type="button" class="' + (ctx.curLang === 'both' ? 'active' : '') + '" data-gws-lang="both">' + esc(gwsText('双语', 'Both')) + '</button>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('视觉与渲染性能档位', 'Render Performance Tier')) + ' ' + gwsHelpTip('Full 开启全量液态毛玻璃与动效；Balanced 适合触控/中等负载；Eco 关闭模糊与过渡并拉长后台轮询，显著降低远程桌面与低配机 CPU/GPU 占用。', 'Full enables Liquid Glass blur & motion; Balanced trims heavy effects; Eco disables blur/transitions and relaxes background polling.') + '</div><div class="gws-row-sub">' + esc(gwsText('远程桌面或高负载并行建议 Eco 档', 'Use Eco on remote desktop or heavy builds')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<div class="gws-seg">' +
                '<button type="button" class="' + (ctx.curPerf === 'full' ? 'active' : '') + '" data-gws-perf="full">' + esc(gwsText('极致', 'Full')) + '</button>' +
                '<button type="button" class="' + (ctx.curPerf === 'balanced' ? 'active' : '') + '" data-gws-perf="balanced">' + esc(gwsText('均衡', 'Balanced')) + '</button>' +
                '<button type="button" class="' + (ctx.curPerf === 'eco' ? 'active' : '') + '" data-gws-perf="eco">' + esc(gwsText('省电 Eco', 'Eco')) + '</button>' +
              '</div>' +
            '</div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('左侧导航栏与自适应视口密度', 'Sidebar Rail & Viewport Density')) + '</div><div class="gws-row-sub mono">' + esc(densityLabel) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<button type="button" class="btn sm" id="gws-toggle-rail">' + esc(ctx.railCollapsed ? gwsText('展开侧栏', 'Expand Rail') : gwsText('收起侧栏', 'Collapse Rail')) + '</button>' +
              '<button type="button" class="btn sm" id="gws-refresh-density" title="' + esc(gwsText('按当前窗口分辨率重新校准 --ui-scale 缩放系数', 'Recalibrate UI scale for current viewport')) + '">' + esc(gwsText('校准缩放', 'Calibrate')) + '</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
      '<div class="card">' +
        '<div class="card-head">' +
          '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('sliders') + '</span><span>' + esc(gwsText('身份、导航首页与实时同步', 'Identity, Startup & Live Sync')) + '</span></div>' +
          '<div class="card-meta">' + esc(sseLive ? 'SSE LIVE' : ('POLL ' + (s.pollMs / 1000) + 'S')) + '</div>' +
        '</div>' +
        '<div class="gws-card-body">' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('默认操作员 / Agent 标识', 'Operator / Agent Identity')) + '</div><div class="gws-row-sub">' + esc(gwsText('认领任务、接管与发送协作留言的默认署名', 'Default actor name for claims, takeovers & notes')) + '</div></div>' +
            '<div class="gws-row-ctrl"><input id="gws-agent-name" value="' + esc(ctx.curAgent) + '" style="width:170px" placeholder="gateway-operator"></div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('默认启动工作区', 'Default Startup View')) + '</div><div class="gws-row-sub">' + esc(gwsText('首次打开控制台时默认聚焦的一级视图', 'Initial primary view when opening cockpit')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<select id="gws-default-view">' +
                viewOptions.map(function(vo) {
                  return '<option value="' + vo[0] + '"' + (s.defaultView === vo[0] ? ' selected' : '') + '>' + esc(gwsText(vo[1], vo[2])) + '</option>';
                }).join('') +
              '</select>' +
            '</div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('任务队列默认筛选态', 'Default Task Queue Filter')) + '</div><div class="gws-row-sub">' + esc(gwsText('修改后立即同步到任务调度台列表', 'Syncs immediately with Task Control filter')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<select id="gws-default-filter">' +
                filterOptions.map(function(fo) {
                  return '<option value="' + fo[0] + '"' + (s.defaultTaskFilter === fo[0] ? ' selected' : '') + '>' + esc(gwsText(fo[1], fo[2])) + '</option>';
                }).join('') +
              '</select>' +
            '</div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('自适应兜底轮询基准', 'Adaptive Fallback Poll Cadence')) + ' ' + gwsHelpTip('SSE 实时流在线时自动退避降频；当 SSE 断开或走 HTTP 隧道时按此基准频率自适应拉取，修改后即刻重调度计时器。', 'Used as baseline cadence for adaptive fallback polling; reschedules live timer immediately.') + '</div><div class="gws-row-sub">' + esc(gwsText('修改即刻重调度后台轮询器', 'Reschedules live fallback timer immediately')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<select id="gws-poll-ms">' +
                '<option value="5000"' + (Number(s.pollMs) === 5000 ? ' selected' : '') + '>5s (' + esc(gwsText('高频', 'Fast')) + ')</option>' +
                '<option value="10000"' + (Number(s.pollMs) === 10000 ? ' selected' : '') + '>10s (' + esc(gwsText('推荐', 'Default')) + ')</option>' +
                '<option value="20000"' + (Number(s.pollMs) === 20000 ? ' selected' : '') + '>20s</option>' +
                '<option value="30000"' + (Number(s.pollMs) === 30000 ? ' selected' : '') + '>30s</option>' +
                '<option value="60000"' + (Number(s.pollMs) === 60000 ? ' selected' : '') + '>60s (' + esc(gwsText('静默', 'Low')) + ')</option>' +
              '</select>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>' +
    '<div class="card">' +
      '<div class="card-head">' +
        '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('cli') + '</span><span>' + esc(gwsText('本机 CLI 执行器健康度（' + cliAvail.length + '/' + cliAll.length + ' 就绪）与快捷维护', 'Local CLI Harnesses (' + cliAvail.length + '/' + cliAll.length + ' ready) & Maintenance')) + '</span></div>' +
        '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">' +
          '<button type="button" class="btn sm" id="gws-probe-cli"' + (gwsCliProbing ? ' disabled' : '') + '>' + esc(gwsCliProbing ? gwsText('正在扫描…', 'Probing…') : gwsText('重新探测 CLI', 'Probe CLIs')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-go-harnesses">' + esc(gwsText('打开 Harness 中心', 'Open Harnesses')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div class="gws-card-body">' +
        '<div class="gws-cli-list">' + cliPillsHtml + '</div>' +
        '<div class="gws-actions-bar" style="padding-top:10px;border-top:1px solid var(--line)">' +
          '<button type="button" class="btn sm" id="gws-reconnect-sse">' + esc(gwsText('重连 SSE 实时流', 'Reconnect SSE')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-open-guide">' + esc(gwsText('本页交互引导', 'Settings Tour')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-clear-pins"' + (pinCount ? '' : ' disabled') + '>' + esc(gwsText('清空固定任务 (' + pinCount + ')', 'Clear Pins (' + pinCount + ')')) + '</button>' +
          '<button type="button" class="btn sm" id="gws-reset-topo">' + esc(gwsText('重置拓扑节点布局', 'Reset Topology Layout')) + '</button>' +
        '</div>' +
      '</div>' +
    '</div>';

  /* ── Section 4: Security Posture, Access Passwords & Gateway Process ── */
  var authSrcText = !gwsAuthStatus
    ? gwsText('读取中…', 'Loading…')
    : (gwsAuthStatus.source === 'database'
      ? gwsText('数据库持久化', 'Database')
      : (gwsAuthStatus.source === 'error'
        ? gwsText('本机直连受限', 'Direct-local only')
        : (gwsAuthStatus.source === 'persisted'
          ? gwsText('持久化配置', 'Persisted')
          : (gwsAuthStatus.source === 'environment'
            ? gwsText('启动配置', 'Startup config')
            : gwsText('待初始化', 'Setup pending')))));
  var pwdTone = gwsPwdFeedback.ok === true ? ' ok' : (gwsPwdFeedback.ok === false ? ' err' : '');
  var pwdMsgHtml = gwsPwdFeedback.text
    ? '<span class="gws-feedback' + pwdTone + '">' + esc(gwsPwdFeedback.text) + '</span>'
    : '';
  var secRiskBanner = '';
  if (gwsAuthStatus && (gwsAuthStatus.operatorIsDefault || gwsAuthStatus.setupRequired)) {
    secRiskBanner = '<div class="gws-sec-banner danger">' +
      '<div><strong>' + esc(gwsText('安全加固提醒：当前控制台仍处于初始/默认口令状态', 'Security Advisory: Console is still using an initial/default password')) + '</strong> · ' +
      esc(gwsText('建议立即设置高强度管理密码；保存后自动轮换服务端会话密钥。', 'Set a strong operator password now; saving rotates the server session signing key.')) + '</div>' +
    '</div>';
  } else if (gwsAuthStatus && gwsAuthStatus.source === 'error' && gwsAuthStatus.forbidden) {
    secRiskBanner = '<div class="gws-sec-banner">' +
      '<div><strong>' + esc(gwsText('零信任本机边界已生效', 'Zero-Trust Direct-Local Boundary Active')) + '</strong> · ' +
      esc(gwsText('密码修改与鉴权底层状态仅开放给本机直连 (127.0.0.1 / localhost) 的 operator 会话；当前会话仍可安全执行单端或全设备注销。', 'Password mutation is restricted to direct-local (127.0.0.1 / localhost) operator sessions; session sign-out remains available below.')) + '</div>' +
    '</div>';
  }

  var gwSt = gwsGwStatus || {};
  var roleBadgeEl = document.getElementById('nb-role');
  var curRole = (gwSt.role || (typeof state !== 'undefined' && state.role) || (roleBadgeEl && roleBadgeEl.textContent === 'VIEW' ? 'viewer' : 'operator')).toUpperCase();
  var channelLabel = gwSt.isLocal === true ? gwsText('本机回环直连', 'Direct Loopback') : (gwSt.isLocal === false ? gwsText('远程 / 代理隧道', 'Remote / Proxy') : gwsText('已认证通道', 'Authenticated'));
  var pidLabel = gwSt.pid ? ('PID ' + gwSt.pid + (gwSt.uptimeSec ? (' · ' + gwsFmtUptime(gwSt.uptimeSec)) : '')) : gwsText('独立守护运行中', 'Active');
  var modeText = gwSt.mode ? String(gwSt.mode).toUpperCase() : 'MANAGED';

  var secSectionMatch = gwsMatchesSearch('password security auth session logout revoke cookie viewer operator restart pid 密码 安全 会话 退出 注销 只读 权限 重启');
  var securityCardHtml =
    secRiskBanner +
    '<div class="gws-bento-2">' +
      '<div class="card">' +
        '<div class="card-head">' +
          '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('shield') + '</span><span>' + esc(gwsText('控制台访问密码与角色凭据', 'Access Passwords & Role Credentials')) + '</span> ' + gwsHelpTip('密码仅以不可逆单向摘要形式保存在网关本机存储；更新密码会同时吊销旧会话票据并为您无缝续签新票据。', 'Stored only as a one-way server-side digest; updating revokes old sessions and renews your current ticket seamlessly.') + '</div>' +
          '<div class="card-meta">' + esc(authSrcText) + '</div>' +
        '</div>' +
        '<div class="gws-card-body">' +
          '<div class="gws-row" style="padding-top:0">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('凭据加固状态', 'Credential Posture')) + '</div>' +
            '<div class="gws-row-sub">' + esc(gwsAuthStatus && gwsAuthStatus.updatedAt ? (gwsText('更新于 ', 'Updated ') + gwsAuthStatus.updatedAt) : gwsText('仅本机直连 operator 可变更', 'Direct-local operator only')) + '</div></div>' +
            '<div class="gws-row-ctrl">' +
              '<span class="chip ' + (gwsAuthStatus && gwsAuthStatus.operatorConfigured ? 'green' : '') + '">' + esc(gwsAuthStatus && gwsAuthStatus.operatorConfigured ? gwsText('管理密码已设', 'Operator Set') : gwsText('管理密码未设', 'Operator Unset')) + '</span>' +
              (gwsAuthStatus && gwsAuthStatus.operatorIsDefault ? '<span class="chip red">' + esc(gwsText('默认口令未改', 'Default Active')) + '</span>' : '') +
              '<span class="chip ' + (gwsAuthStatus && gwsAuthStatus.viewerConfigured ? 'blue' : '') + '">' + esc(gwsAuthStatus && gwsAuthStatus.viewerConfigured ? gwsText('只读密码已启用', 'Viewer Enabled') : gwsText('只读密码关闭', 'Viewer Off')) + '</span>' +
            '</div>' +
          '</div>' +
          '<form class="gws-form" id="gws-pwd-form" autocomplete="off" novalidate>' +
            '<div class="gws-field full">' +
              '<label for="gws-pwd-current">' + esc(gwsText('当前管理密码 *', 'Current Operator Password *')) + '</label>' +
              '<div class="gws-key-wrap">' +
                '<input id="gws-pwd-current" name="gws_pwd_current" type="password" autocomplete="new-password" data-lpignore="true" data-1p-ignore="true" data-bwignore="true" data-form-type="other" placeholder="' + esc(gwsText('输入当前密码验证身份', 'Verify current operator password')) + '">' +
                '<button type="button" class="btn sm" data-gws-toggle-pwd="gws-pwd-current">' + esc(gwsText('显示', 'Show')) + '</button>' +
              '</div>' +
            '</div>' +
            '<div class="gws-field">' +
              '<label for="gws-pwd-new">' + esc(gwsText('新管理密码', 'New Operator Password')) + '</label>' +
              '<div class="gws-key-wrap">' +
                '<input id="gws-pwd-new" name="gws_pwd_new" type="password" autocomplete="new-password" data-lpignore="true" data-1p-ignore="true" data-bwignore="true" data-form-type="other" placeholder="' + esc(gwsText('6–128 位 ASCII（留空不改）', '6–128 ASCII (optional)')) + '">' +
                '<button type="button" class="btn sm" data-gws-toggle-pwd="gws-pwd-new">' + esc(gwsText('显示', 'Show')) + '</button>' +
              '</div>' +
            '</div>' +
            '<div class="gws-field">' +
              '<label for="gws-pwd-confirm">' + esc(gwsText('确认新管理密码', 'Confirm New Password')) + '</label>' +
              '<input id="gws-pwd-confirm" name="gws_pwd_confirm" type="password" autocomplete="new-password" data-lpignore="true" data-1p-ignore="true" data-bwignore="true" data-form-type="other" placeholder="' + esc(gwsText('再次输入新管理密码', 'Re-enter new password')) + '">' +
            '</div>' +
            '<div class="full gws-pwd-meter">' +
              '<div class="gws-pwd-bars" id="gws-pwd-bars" data-level="0"><i></i><i></i><i></i><i></i></div>' +
              '<span class="gws-pwd-hint" id="gws-pwd-hint">' + esc(gwsText('6–128 位可打印 ASCII，留空则不修改管理密码', '6–128 printable ASCII; leave blank to keep current')) + '</span>' +
            '</div>' +
            '<div class="gws-field full">' +
              '<label for="gws-pwd-viewer">' + esc(gwsText('只读访客密码（Viewer，可选）', 'Read-only Viewer Password (optional)')) + ' ' + gwsHelpTip('只读密码允许远程或协作者以只读权限查看任务看板，禁止与管理密码相同。', 'Grants read-only board access; must differ from operator password.') + '</label>' +
              '<div class="gws-key-wrap">' +
                '<input id="gws-pwd-viewer" name="gws_pwd_viewer" type="password" autocomplete="new-password" data-lpignore="true" data-1p-ignore="true" data-bwignore="true" data-form-type="other" placeholder="' + esc(gwsText('留空保持原设置', 'Leave blank to keep existing')) + '">' +
                '<button type="button" class="btn sm" data-gws-toggle-pwd="gws-pwd-viewer">' + esc(gwsText('显示', 'Show')) + '</button>' +
              '</div>' +
            '</div>' +
            '<div class="full">' +
              gwsSwitchHtml('gws-pwd-clear-viewer', false, '清除并禁用只读访客密码', 'Disable Read-only Viewer Password') +
            '</div>' +
            '<div class="full gws-actions-bar">' +
              '<button type="button" class="btn primary" id="gws-pwd-save">' + esc(gwsText('保存密码设置', 'Save Password')) + '</button>' +
              '<button type="button" class="btn" id="gws-pwd-logout">' + esc(gwsText('退出并验证登录', 'Sign Out & Verify')) + '</button>' +
              pwdMsgHtml +
            '</div>' +
          '</form>' +
        '</div>' +
      '</div>' +
      '<div class="card">' +
        '<div class="card-head">' +
          '<div class="card-title"><span class="gws-title-ico">' + gwsIcon('logout') + '</span><span>' + esc(gwsText('会话吊销与网关进程控制', 'Session Lifecycle & Gateway Runtime')) + '</span></div>' +
          '<div class="card-meta">' + esc(modeText) + '</div>' +
        '</div>' +
        '<div class="gws-card-body">' +
          '<div class="gws-kv-grid">' +
            '<div class="gws-kv"><span>' + esc(gwsText('当前会话角色', 'Session Role')) + '</span><b>' + esc(curRole) + '</b></div>' +
            '<div class="gws-kv"><span>' + esc(gwsText('接入链路性质', 'Access Channel')) + '</span><b>' + esc(channelLabel) + '</b></div>' +
            '<div class="gws-kv"><span>' + esc(gwsText('网关服务进程', 'Gateway Process')) + '</span><b>' + esc(pidLabel) + '</b></div>' +
            '<div class="gws-kv"><span>' + esc(gwsText('票据安全属性', 'Cookie Security')) + '</span><b>HttpOnly · Strict</b></div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('退出当前浏览器会话', 'Sign Out Current Browser')) + '</div>' +
            '<div class="gws-row-sub">' + esc(gwsText('服务端即时吊销当前票据并清除 Cookie', 'Revokes current ticket server-side & clears cookie')) + '</div></div>' +
            '<div class="gws-row-ctrl"><button type="button" class="btn" id="gws-session-logout">' + esc(gwsText('退出登录', 'Sign Out')) + '</button></div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('注销全部设备与标签页会话', 'Revoke All Devices & Sessions')) + '</div>' +
            '<div class="gws-row-sub">' + esc(gwsText('轮换服务端签名密钥，强制所有在线终端重新验证', 'Rotates signing secret so all tabs & devices must re-authenticate')) + '</div></div>' +
            '<div class="gws-row-ctrl"><button type="button" class="btn red" id="gws-session-logout-all">' + esc(gwsText('注销全部会话', 'Sign Out All')) + '</button></div>' +
          '</div>' +
          '<div class="gws-row">' +
            '<div class="gws-row-info"><div class="gws-row-title">' + esc(gwsText('网关守护平滑重启', 'Gateway Smooth Restart')) + '</div>' +
            '<div class="gws-row-sub">' + esc(gwSt.canRestart ? gwsText('本机直连 operator 已授权一键热重启', 'Authorized for one-click hot restart') : gwsText('仅本机直连 operator 在受管模式下可用', 'Requires direct-local operator in managed runtime')) + '</div></div>' +
            '<div class="gws-row-ctrl"><button type="button" class="btn sm" id="gws-trigger-restart"' + (gwSt && gwSt.canRestart === false ? ' disabled' : '') + '>' + esc(gwsText('重启网关…', 'Restart Gateway…')) + '</button></div>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>';

  if (searching) {
    var matchedBlocks = [];
    if (modelsSectionMatch) matchedBlocks.push(modelsCardHtml);
    if (compSectionMatch) matchedBlocks.push(compressionCardHtml);
    if (prefSectionMatch) matchedBlocks.push(preferencesCardHtml);
    if (secSectionMatch) matchedBlocks.push(securityCardHtml);
    var banner = '<div class="gws-search-banner">' +
      '<span>' + esc(gwsText('跨工作区检索「' + gwsSearchQuery + '」：命中 ' + matchedBlocks.length + ' 个设置分区', 'Filtered for "' + gwsSearchQuery + '": ' + matchedBlocks.length + ' matching sections')) + '</span>' +
      '<button type="button" class="btn sm" data-gws-clear-search="1">' + esc(gwsText('清除检索', 'Clear Search')) + '</button>' +
    '</div>';
    return banner + (matchedBlocks.length ? matchedBlocks.join('') : '<div class="card"><div class="gws-card-body"><div class="empty">' + esc(gwsText('未找到匹配的设置项或模型，请尝试其他关键词（如 API、CLI、Eco、密码、轮询）。', 'No settings or models matched your query.')) + '</div></div></div>');
  }

  if (gwsActiveTab === 'compression') return compressionCardHtml;
  if (gwsActiveTab === 'preferences') return preferencesCardHtml;
  if (gwsActiveTab === 'security') return securityCardHtml;
  return modelsCardHtml;
}

function gwsComputeRenderContext() {
  var s = gwGetSettings();
  var providers = gwsProviderList();
  var curProv = gwsEditProviderId ? providers.find(function(p) { return p.id === gwsEditProviderId; }) : null;
  if (gwsOaiDraft && gwsEditProviderId && gwsOaiDraft.id !== (curProv ? curProv.id : '')) gwsOaiDraft = null;
  var draftMatch = gwsOaiDraft ? gwsOaiDraft : null;
  return {
    s: s,
    providers: providers,
    curProv: curProv,
    fvName: draftMatch ? draftMatch.name : (curProv ? curProv.name : ''),
    fvModel: draftMatch ? draftMatch.model : (curProv ? curProv.model : ''),
    fvUrl: draftMatch ? draftMatch.url : (curProv ? curProv.baseUrl : ''),
    fvKey: draftMatch ? draftMatch.key : '',
    fvTemp: draftMatch && draftMatch.temp !== '' ? draftMatch.temp : (curProv ? curProv.temperature : 0.2),
    fvMaxtok: draftMatch && draftMatch.maxtok !== '' ? draftMatch.maxtok : (curProv ? curProv.maxTokens : TOKEN_DEFAULTS.output),
    fvCtx: draftMatch && typeof draftMatch.ctx === 'string' && draftMatch.ctx !== '' ? draftMatch.ctx : (curProv ? curProv.contextTokens : TOKEN_DEFAULTS.context),
    fvTimeout: draftMatch && draftMatch.timeout !== '' ? draftMatch.timeout : (curProv && curProv.timeoutSec ? curProv.timeoutSec : TOKEN_DEFAULTS.timeoutSec),
    ckStream: draftMatch ? draftMatch.stream : (!curProv || curProv.stream !== false),
    ckChat: draftMatch ? draftMatch.chat : (!curProv || curProv.useForChat !== false),
    ckComp: draftMatch ? draftMatch.comp : (!curProv || curProv.useForCompression !== false),
    ckDef: draftMatch ? draftMatch.def : (curProv ? !!curProv.isDefaultCompressor : providers.length === 0),
    cliAll: gwsCliHarnesses(),
    cliAvail: gwsCliHarnesses().filter(function(h) { return h.available; }),
    curAgent: (function() { try { return localStorage.getItem('allharness.cockpit.agent') || localStorage.getItem(LEGACY_COCKPIT_PFX + 'agent') || 'gateway-operator'; } catch (e) { return 'gateway-operator'; } })(),
    curTheme: document.documentElement.dataset.theme === 'light' ? 'light' : 'dark',
    curLang: gwsLangMode(),
    curPerf: (typeof window.abGetPerfMode === 'function') ? window.abGetPerfMode() : (document.documentElement.dataset.perf || 'full'),
    railCollapsed: !!(document.getElementById('app-shell') && document.getElementById('app-shell').classList.contains('rail-collapsed'))
  };
}

function gwsRenderDeckDynamic(ctx) {
  var s = ctx.s;
  var providers = ctx.providers;
  var defComp = providers.find(function(p) { return p.isDefaultCompressor; }) || providers[0] || null;
  var routeTag = s.pinnedBackend === 'cli' ? 'LOCAL CLI' : (s.pinnedBackend === 'api' ? 'MODEL API' : 'AUTO SMART');
  var secRisk = !!(gwsAuthStatus && (gwsAuthStatus.operatorIsDefault || gwsAuthStatus.setupRequired));
  var secConfigured = !!(gwsAuthStatus && gwsAuthStatus.operatorConfigured);
  var secTone = secRisk ? 'err' : (secConfigured ? 'ok' : 'accent');
  var secVal = secRisk ? gwsText('默认口令风险', 'Default Risk') : (secConfigured ? gwsText('已加固', 'Hardened') : (gwsGwStatus && gwsGwStatus.isLocal === false ? gwsText('远程零信任', 'Zero-Trust') : gwsText('会话受保护', 'Protected')));
  var secSub = gwsAuthStatus && gwsAuthStatus.viewerConfigured ? gwsText('含只读访客票据', 'Viewer enabled') : 'HttpOnly · Strict';
  var perfUpper = String(ctx.curPerf || 'full').toUpperCase();
  var sseLive = (typeof state !== 'undefined' && state.sseState === 'sse');

  var kpis = [
    { tab: 'models', tone: providers.length ? 'ok' : 'warn', ico: 'model', lbl: gwsText('大模型 API 池', 'Model API Pool'), val: providers.length + ' ' + gwsText('已配置', 'Models'), sub: defComp ? (gwsText('默认: ', 'Default: ') + (defComp.name || defComp.model)) : gwsText('点击新增或选预设', 'Click to add preset') },
    { tab: 'compression', tone: 'accent', ico: 'compress', lbl: gwsText('压缩与交接引擎', 'Compression Route'), val: routeTag, sub: s.compressKind + ' · ' + s.compressMode },
    { tab: 'preferences', tone: ctx.cliAvail.length ? 'violet' : 'warn', ico: 'cli', lbl: gwsText('本机 CLI 矩阵', 'Local CLI Matrix'), val: ctx.cliAvail.length + ' / ' + ctx.cliAll.length + ' ' + gwsText('就绪', 'Ready'), sub: '@' + ctx.curAgent },
    { tab: 'preferences', tone: ctx.curPerf === 'eco' ? 'ok' : 'accent', ico: 'bolt', lbl: gwsText('渲染与实时流', 'Render & Sync'), val: perfUpper + ' · ' + (sseLive ? 'SSE' : ((s.pollMs / 1000) + 's')), sub: ctx.curTheme.toUpperCase() + ' · ' + ctx.curLang.toUpperCase() },
    { tab: 'security', tone: secTone, ico: 'shield', lbl: gwsText('访问安全态势', 'Security Posture'), val: secVal, sub: secSub }
  ];

  var tabs = [
    { id: 'models', ico: 'model', zh: '大模型 API 配置', en: 'Model APIs', cnt: String(providers.length), warn: false },
    { id: 'compression', ico: 'compress', zh: '置顶与压缩引擎', en: 'Compression Engine', cnt: s.pinnedBackend.toUpperCase(), warn: false },
    { id: 'preferences', ico: 'sliders', zh: '工作台与性能偏好', en: 'Workbench & Runtime', cnt: perfUpper, warn: false },
    { id: 'security', ico: 'shield', zh: '访问密码与安全', en: 'Security & System', cnt: secRisk ? '!' : '', warn: secRisk }
  ];

  return '<div class="gws-kpi-band">' +
      kpis.map(function(k) {
        return '<button type="button" class="gws-kpi' + (gwsActiveTab === k.tab && !gwsSearchQuery ? ' is-active' : '') + '" data-tone="' + k.tone + '" data-gws-tab="' + k.tab + '">' +
          '<div class="gws-kpi-top"><span class="gws-kpi-lbl">' + esc(k.lbl) + '</span><span class="gws-kpi-ico">' + gwsIcon(k.ico) + '</span></div>' +
          '<div class="gws-kpi-val">' + esc(k.val) + '</div>' +
          '<div class="gws-kpi-sub">' + esc(k.sub) + '</div>' +
        '</button>';
      }).join('') +
    '</div>' +
    '<div class="gws-nav-bar">' +
      '<div class="subnav" role="tablist" aria-label="' + esc(gwsText('设置二级菜单', 'Settings sections')) + '">' +
        tabs.map(function(tb) {
          var isAct = gwsActiveTab === tb.id && !gwsSearchQuery;
          return '<button type="button" role="tab" aria-selected="' + isAct + '" class="subtab' + (isAct ? ' active' : '') + '" data-gws-tab="' + tb.id + '">' +
            '<span class="gws-tab-ico">' + gwsIcon(tb.ico) + '</span>' +
            '<span>' + esc(gwsText(tb.zh, tb.en)) + '</span>' +
            (tb.cnt ? '<span class="gws-tab-cnt' + (tb.warn ? ' warn' : '') + '">' + esc(tb.cnt) + '</span>' : '') +
          '</button>';
        }).join('') +
      '</div>' +
    '</div>';
}

function gwsRenderPaneOnly() {
  var paneEl = document.getElementById('gws-pane-host');
  var dynEl = document.getElementById('gws-deck-dynamic');
  var clearBtn = document.getElementById('gws-search-clear');
  if (!paneEl || !dynEl) {
    gwsRender();
    return;
  }
  var pwdSnap = ((gwsActiveTab === 'security' || gwsSearchQuery) && gwsPwdFeedback.ok !== true && document.getElementById('gws-pwd-form'))
    ? { cur: gwsOaiField('gws-pwd-current'), nw: gwsOaiField('gws-pwd-new'), cfm: gwsOaiField('gws-pwd-confirm'), vw: gwsOaiField('gws-pwd-viewer'), clr: gwsOaiChecked('gws-pwd-clear-viewer') } : null;
  var ctx = gwsComputeRenderContext();
  dynEl.innerHTML = gwsRenderDeckDynamic(ctx);
  paneEl.innerHTML = gwsBuildSectionsHtml(ctx);
  if (pwdSnap) {
    [['gws-pwd-current', pwdSnap.cur], ['gws-pwd-new', pwdSnap.nw], ['gws-pwd-confirm', pwdSnap.cfm], ['gws-pwd-viewer', pwdSnap.vw]].forEach(function(p) {
      var el = document.getElementById(p[0]); if (el && p[1]) el.value = p[1];
    });
    var clrEl = document.getElementById('gws-pwd-clear-viewer'); if (clrEl) clrEl.checked = pwdSnap.clr;
  }
  if (clearBtn) clearBtn.hidden = !gwsSearchQuery;
  gwsPostRenderSync();
}

function gwsPostRenderSync() {
  var clrEl = document.getElementById('gws-pwd-clear-viewer');
  var vwEl = document.getElementById('gws-pwd-viewer');
  if (clrEl && vwEl) vwEl.disabled = !!clrEl.checked;
  gwsUpdatePwdMeterDom();
  if (typeof armCardZoom === 'function') {
    try { armCardZoom(); } catch (e) {}
  }
}

function gwsRender() {
  var root = document.getElementById('gw-settings-root');
  if (!root) return;
  var provReady = gwsProvidersLoadedOnce || (typeof cmpState !== 'undefined' && cmpState.loaded === true);
  if (!provReady && !gwsProvidersError) gwsLoadProviders(false);
  if (!gwsGwStatus && !gwsGwLoading) gwsLoadGatewayStatus();
  if (gwsOaiFormReset) { gwsOaiFormReset = false; gwsOaiDraft = null; }
  else { gwsCaptureOaiForm(); }

  var validTabs = ['models', 'compression', 'preferences', 'security'];
  if (validTabs.indexOf(gwsActiveTab) < 0) gwsActiveTab = 'models';
  if ((gwsActiveTab === 'security' || gwsSearchQuery) && !gwsAuthStatus && !gwsAuthLoading) {
    gwsLoadAuthStatus();
  }

  var ctx = gwsComputeRenderContext();
  var gwSt = gwsGwStatus || {};
  var roleBadge = document.getElementById('nb-role');
  var isViewer = (gwSt.role && gwSt.role !== 'operator') || (typeof state !== 'undefined' && state.role === 'viewer') || (roleBadge && roleBadge.textContent === 'VIEW');
  var postureCls = isViewer ? 'warn' : 'ok';
  var postureTxt = isViewer
    ? gwsText('VIEWER · 只读会话', 'VIEWER · READ-ONLY')
    : (gwSt.isLocal === false ? gwsText('OPERATOR · 远程隧道', 'OPERATOR · REMOTE') : gwsText('OPERATOR · 本机控制面', 'OPERATOR · CONTROL PLANE'));
  var runtimeMeta = gwSt.pid
    ? ('PID ' + gwSt.pid + ' · UP ' + gwsFmtUptime(gwSt.uptimeSec) + (gwSt.mode ? (' · ' + String(gwSt.mode).toUpperCase()) : ''))
    : 'SQLite WAL · Zero-Dependency Control Plane';

  var searchFocused = document.activeElement && document.activeElement.id === 'gws-search';
  var selStart = searchFocused ? document.activeElement.selectionStart : null;
  var selEnd = searchFocused ? document.activeElement.selectionEnd : null;

  root.innerHTML =
    '<div class="gws-shell">' +
      '<section class="gws-deck" aria-label="' + esc(gwsText('网关控制面设置总览', 'Gateway settings command deck')) + '">' +
        '<div class="gws-deck-head">' +
          '<div class="gws-deck-id">' +
            '<span class="gws-mark">' + gwsIcon('gear') + '</span>' +
            '<div class="gws-title-group">' +
              '<div class="gws-title-row">' +
                '<h2 class="gws-title">' + esc(gwsText('网关控制面设置', 'Gateway Control Settings')) + '</h2>' +
                '<span class="gws-posture-pill ' + postureCls + '"><i></i>' + esc(postureTxt) + '</span>' +
              '</div>' +
              '<div class="gws-sub-meta"><span>' + esc(runtimeMeta) + '</span></div>' +
            '</div>' +
          '</div>' +
          '<div class="gws-topbar">' +
            '<div class="gws-head-tools">' +
              '<div class="gws-search-box">' +
                '<span class="gws-search-ico">' + gwsIcon('search') + '</span>' +
                '<input id="gws-search" name="gws_filter_query" class="gws-search-input" type="search" role="searchbox" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" data-lpignore="true" data-1p-ignore="true" data-bwignore="true" data-form-type="other"' + (!gwsSearchQuery && !searchFocused ? ' readonly' : '') + ' value="' + esc(gwsSearchQuery) + '" placeholder="' + esc(gwsText('检索设置项 / 模型 / 策略…', 'Filter settings or models…')) + '" aria-label="' + esc(gwsText('检索网关设置', 'Filter gateway settings')) + '">' +
                '<button type="button" class="gws-search-clear" id="gws-search-clear"' + (gwsSearchQuery ? '' : ' hidden') + ' title="' + esc(gwsText('清空搜索', 'Clear')) + '">' + gwsIcon('close') + '</button>' +
              '</div>' +
              '<div class="gws-head-acts">' +
                '<button type="button" class="btn sm" id="gws-export-btn" title="' + esc(gwsText('导出或下载网关偏好 JSON 备份（不含密钥明文）', 'Copy or download settings JSON backup')) + '">' + gwsIcon('download') + '<span>' + esc(gwsText('导出备份', 'Export')) + '</span></button>' +
                '<button type="button" class="btn sm" id="gws-import-btn" title="' + esc(gwsText('从 JSON 文件或剪贴板导入并校验偏好', 'Import and validate settings JSON')) + '">' + gwsIcon('upload') + '<span>' + esc(gwsText('导入配置', 'Import')) + '</span></button>' +
                '<button type="button" class="btn sm" id="gws-reset-btn" title="' + esc(gwsText('恢复本地工作台偏好为出厂默认值（不影响已存模型密钥）', 'Reset workbench preferences to defaults (keeps saved API models)')) + '">' + gwsIcon('reset') + '<span>' + esc(gwsText('恢复默认', 'Reset')) + '</span></button>' +
                '<span class="gws-act-sep" aria-hidden="true"></span>' +
                '<button type="button" class="btn sm red" id="gws-top-logout" title="' + esc(gwsText('吊销当前浏览器会话并返回解锁页', 'Revoke current browser session and lock')) + '">' + gwsIcon('logout') + '<span>' + esc(gwsText('退出登录', 'Sign Out')) + '</span></button>' +
              '</div>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<div id="gws-deck-dynamic">' + gwsRenderDeckDynamic(ctx) + '</div>' +
      '</section>' +
      '<div class="gws-pane" id="gws-pane-host">' + gwsBuildSectionsHtml(ctx) + '</div>' +
    '</div>';

  if (searchFocused) {
    var sInput = document.getElementById('gws-search');
    if (sInput) {
      sInput.focus();
      try {
        if (selStart != null && selEnd != null) sInput.setSelectionRange(selStart, selEnd);
      } catch (e) {}
    }
  }
  gwsPostRenderSync();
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
        forbidden: !!(res && res.status === 403),
        error: (res && res.body && res.body.error) || (res && res.error) || '',
        updatedAt: ''
      };
    }
  }).catch(function(err) {
    gwsAuthStatus = {
      operatorConfigured: false,
      viewerConfigured: false,
      source: 'error',
      forbidden: false,
      error: (err && err.message) ? err.message : '',
      updatedAt: ''
    };
  }).finally(function() {
    gwsAuthLoading = false;
    if (typeof state !== 'undefined' && state.view === 'settings') gwsRenderPaneOnly();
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
  var clr = !!(clrEl && clrEl.checked);
  var vw = (!clr && vwEl) ? vwEl.value : '';

  if (!cur) {
    gwsPwdFeedback = { ok: false, text: gwsText('请先输入当前管理密码', 'Enter current operator password first') };
    gwsRenderPaneOnly();
    gwsHighlightMissing('gws-pwd-current');
    return;
  }
  if (nw) {
    var evNew = gwsEvaluatePassword(nw);
    if (!evNew.valid) {
      gwsPwdFeedback = { ok: false, text: evNew.label };
      gwsRenderPaneOnly();
      gwsHighlightMissing('gws-pwd-new');
      return;
    }
    if (nw !== cfm) {
      gwsPwdFeedback = { ok: false, text: gwsText('两次输入的新管理密码不一致', 'New passwords do not match') };
      gwsRenderPaneOnly();
      gwsHighlightMissing('gws-pwd-confirm');
      return;
    }
  }
  if (vw) {
    var evVw = gwsEvaluatePassword(vw);
    if (!evVw.valid) {
      gwsPwdFeedback = { ok: false, text: gwsText('只读密码：', 'Viewer password: ') + evVw.label };
      gwsRenderPaneOnly();
      gwsHighlightMissing('gws-pwd-viewer');
      return;
    }
    if (nw && vw === nw) {
      gwsPwdFeedback = { ok: false, text: gwsText('管理密码与只读访问密码不能相同', 'Operator and viewer passwords must differ') };
      gwsRenderPaneOnly();
      gwsHighlightMissing('gws-pwd-viewer');
      return;
    }
  }
  if (!nw && !vw && !clr) {
    gwsPwdFeedback = { ok: false, text: gwsText('请填写新密码或开启清除只读密码', 'Enter a new password or toggle disable viewer password') };
    gwsRenderPaneOnly();
    return;
  }
  gwsPwdFeedback = { ok: null, text: gwsText('正在加密保存并轮换会话密钥…', 'Saving & rotating session key…') };
  gwsRenderPaneOnly();
  postBoard('auth/password', { currentPassword: cur, newPassword: nw, viewerPassword: vw, clearViewer: clr }).then(function(res) {
    var b = (res && res.body) || {};
    if (res && res.ok && b.ok) {
      if (b.session) {
        try { KEY = b.session; } catch (e) {}
      }
      gwsAuthStatus = b;
      gwsPwdFeedback = { ok: true, text: gwsText('密码已更新并持久化（旧会话已吊销，当前会话已无缝续签）', 'Password updated in SQLite; old sessions revoked & current session renewed') };
      gwsRenderPaneOnly();
      if (typeof reconnectLive === 'function') reconnectLive();
      logOp(gwsText('控制台访问密码已更新并持久化到数据库', 'Console access password updated in database'));
    } else {
      var errText = b.error || (res && res.error) || (res && res.status ? ('HTTP ' + res.status) : gwsText('修改失败', 'Update failed'));
      gwsPwdFeedback = { ok: false, text: errText };
      gwsRenderPaneOnly();
      logOp(errText, true);
    }
  }).catch(function(err) {
    var errText = (err && err.message) ? err.message : gwsText('修改失败', 'Update failed');
    gwsPwdFeedback = { ok: false, text: errText };
    gwsRenderPaneOnly();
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
    el.className = 'gws-feedback' + (ok === true ? ' ok' : (ok === false ? ' err' : ''));
    el.textContent = text || '';
  }
}

function gwsHighlightMissing(elId) {
  var el = document.getElementById(elId);
  if (!el) return;
  el.classList.add('is-invalid');
  el.focus();
  var clear = function() {
    el.classList.remove('is-invalid');
    el.removeEventListener('input', clear);
  };
  el.addEventListener('input', clear);
}

function gwsValidateFormFields(baseUrl, model) {
  if (!model) {
    var mMsg = gwsText('「模型 ID」不能为空（灰色占位符仅作示例）', 'Model ID is required');
    gwsSetOaiStatus('', false, mMsg);
    logOp(mMsg, true);
    gwsHighlightMissing('gws-oai-model');
    return false;
  }
  if (!baseUrl) {
    var bMsg = gwsText('「API Base URL」不能为空', 'API Base URL is required');
    gwsSetOaiStatus('', false, bMsg);
    logOp(bMsg, true);
    gwsHighlightMissing('gws-oai-url');
    return false;
  }
  if (!/^https?:\/\//i.test(baseUrl)) {
    var urlMsg = gwsText('Base URL 必须以 http:// 或 https:// 开头', 'Base URL must start with http:// or https://');
    gwsSetOaiStatus('', false, urlMsg);
    logOp(urlMsg, true);
    gwsHighlightMissing('gws-oai-url');
    return false;
  }
  return true;
}

function gwsSaveProvider() {
  var timeoutVal = parseInt((document.getElementById('gws-oai-timeout') && document.getElementById('gws-oai-timeout').value) || String(TOKEN_DEFAULTS.timeoutSec), 10);
  if (!isFinite(timeoutVal)) timeoutVal = TOKEN_DEFAULTS.timeoutSec;
  timeoutVal = Math.max(10, Math.min(600, timeoutVal));
  var payload = {
    id: (document.getElementById('gws-oai-id') && document.getElementById('gws-oai-id').value) || '',
    name: (document.getElementById('gws-oai-name') && document.getElementById('gws-oai-name').value || '').trim(),
    model: (document.getElementById('gws-oai-model') && document.getElementById('gws-oai-model').value || '').trim(),
    baseUrl: (document.getElementById('gws-oai-url') && document.getElementById('gws-oai-url').value || '').trim(),
    apiKey: (document.getElementById('gws-oai-key') && document.getElementById('gws-oai-key').value || '').trim(),
    temperature: parseFloat((document.getElementById('gws-oai-temp') && document.getElementById('gws-oai-temp').value) || '0.2'),
    maxTokens: parseInt((document.getElementById('gws-oai-maxtok') && document.getElementById('gws-oai-maxtok').value) || String(TOKEN_DEFAULTS.output), 10),
    contextTokens: parseInt((document.getElementById('gws-oai-context') && document.getElementById('gws-oai-context').value) || String(TOKEN_DEFAULTS.context), 10),
    timeoutSec: timeoutVal,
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
      gwsSelectedPresetIdx = -1;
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
  if (explicitId && gwsCardTests[explicitId] && gwsCardTests[explicitId].running) return;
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

  if (explicitId) {
    gwsCaptureOaiForm();
    gwsCardTests[explicitId] = { running: true, ok: null, text: gwsText('流式握手测速中…', 'Probing SSE…') };
    gwsRenderPaneOnly();
  } else {
    var testBtn = document.getElementById('gws-oai-test');
    if (testBtn) testBtn.disabled = true;
    gwsSetOaiStatus('', null, gwsText('正在测试流式连通性…', 'Testing streaming connection…'));
  }

  postBoard('openai-providers/test', body, 35000).then(function(res) {
    var b = (res && res.body) || {};
    var ok = !!(res && res.ok && b.ok);
    var shortCardMsg = ok
      ? (b.latencyMs + 'ms · ' + (b.streamChunks || 1) + ' chunks · OK')
      : (b.error || (res && res.error) || ('HTTP ' + (res ? res.status : 0)));
    var fullMsg = ok
      ? gwsText('连通成功 · ' + b.latencyMs + 'ms · ' + b.streamChunks + ' chunks' + (b.reply ? (' · ' + b.reply) : ''), 'OK · ' + b.latencyMs + 'ms · ' + b.streamChunks + ' chunks')
      : shortCardMsg;
    if (explicitId) {
      gwsCaptureOaiForm();
      gwsCardTests[explicitId] = { running: false, ok: ok, text: shortCardMsg };
      gwsRenderPaneOnly();
    } else {
      gwsSetOaiStatus('', ok, fullMsg);
    }
    logOp(fullMsg, !ok);
  }).catch(function(err) {
    var msg = (err && err.message) ? err.message : gwsText('连通性测试失败', 'Stream test failed');
    if (explicitId) {
      gwsCaptureOaiForm();
      gwsCardTests[explicitId] = { running: false, ok: false, text: msg };
      gwsRenderPaneOnly();
    } else {
      gwsSetOaiStatus('', false, msg);
    }
    logOp(msg, true);
  }).finally(function() {
    var btn = document.getElementById('gws-oai-test');
    if (btn) btn.disabled = false;
  });
}

function gwsConfirmDeleteProvider(delId) {
  var p = gwsProviderList().find(function(x) { return x.id === delId; });
  var title = p ? (p.name || p.model || delId) : delId;
  var doDelete = function() {
    postBoard('openai-providers/delete', { id: delId }).then(function(res) {
      if (res && res.ok && res.body && res.body.ok) {
        delete gwsCardTests[delId];
        gwsApplyProviders(res.body.items || []);
        if (gwsEditProviderId === delId) { gwsEditProviderId = ''; gwsOaiFormReset = true; }
        gwUpdateNavBadge();
        gwsRender();
        logOp(gwsText('已删除模型配置：' + title, 'Deleted model: ' + title));
      } else {
        logOp((res && res.body && res.body.error) || gwsText('删除模型配置失败', 'Delete failed'), true);
      }
    });
  };
  if (typeof openModal === 'function') {
    var warnHtml = '<div class="gws-section-note" style="margin:0">' +
      '<div><b>' + esc(title) + '</b>' + (p && p.baseUrl ? (' <span class="dim mono">(' + esc(gwsEndpointHost(p.baseUrl)) + ')</span>') : '') + '</div>' +
      '<div style="margin-top:6px">' + esc(gwsText('删除后，保存在网关本机的 API Key 凭据将一并擦除且不可恢复。确认继续删除？', 'Deleting this model permanently removes its stored API key from the local gateway. Continue?')) + '</div>' +
    '</div>';
    openModal(gwsText('确认删除 API 模型', 'Confirm Delete API Model'), warnHtml, doDelete, gwsText('确认删除', 'Delete'));
  } else {
    doDelete();
  }
}

function gwsOpenExportModal() {
  var payload = {
    schema: 'allharness.cockpit.settings.v2',
    exportedAt: new Date().toISOString(),
    settings: gwGetSettings()
  };
  var dump = JSON.stringify(payload, null, 2);
  if (typeof openModal !== 'function') {
    if (navigator.clipboard) navigator.clipboard.writeText(dump);
    logOp(gwsText('设置 JSON 已复制到剪贴板', 'Settings JSON copied'));
    return;
  }
  var body =
    '<div class="gws-section-note" style="margin-bottom:10px">' + esc(gwsText('导出内容仅包含工作台与压缩路由偏好，绝不包含任何 API Key 或访问密码明文，可安全跨设备共享。', 'Contains workbench & routing preferences only — never API keys or passwords.')) + '</div>' +
    '<textarea id="gws-export-ta" readonly style="width:100%;min-height:190px;font-family:var(--mono);font-size:12px;border:1px solid var(--line);border-radius:8px;padding:9px;background:var(--field-bg);color:var(--ink)">' + esc(dump) + '</textarea>' +
    '<div style="margin-top:8px;display:flex;gap:8px;justify-content:flex-start">' +
      '<button type="button" class="btn sm" id="gws-export-dl">' + esc(gwsText('下载 .json 备份文件', 'Download .json File')) + '</button>' +
    '</div>';
  openModal(gwsText('导出网关偏好备份', 'Export Gateway Settings'), body, function() {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(dump);
    }
    logOp(gwsText('设置 JSON 已复制到剪贴板', 'Settings JSON copied to clipboard'));
  }, gwsText('复制到剪贴板', 'Copy JSON'));
  setTimeout(function() {
    var dlBtn = document.getElementById('gws-export-dl');
    if (dlBtn) {
      dlBtn.onclick = function() {
        try {
          var blob = new Blob([dump], { type: 'application/json;charset=utf-8' });
          var url = URL.createObjectURL(blob);
          var a = document.createElement('a');
          a.href = url;
          a.download = 'allharness-settings-' + new Date().toISOString().slice(0, 10) + '.json';
          document.body.appendChild(a);
          a.click();
          a.remove();
          setTimeout(function() { URL.revokeObjectURL(url); }, 1000);
          logOp(gwsText('已生成并下载设置备份文件', 'Settings JSON downloaded'));
        } catch (e) {
          logOp(gwsText('下载失败，请使用复制功能', 'Download unavailable; use Copy'), true);
        }
      };
    }
  }, 0);
}

function gwsOpenImportModal() {
  if (typeof openModal !== 'function') return;
  var body =
    '<div class="gws-section-note" style="margin-bottom:10px">' + esc(gwsText('支持选择导出的 .json 备份文件或直接粘贴 JSON；所有字段均经白名单与枚举净化校验。', 'Select a .json backup file or paste JSON below; fields are strictly schema-validated.')) + '</div>' +
    '<div style="margin-bottom:8px"><input type="file" id="gws-import-file" accept=".json,application/json" style="font-size:12px;color:var(--ink-2)"></div>' +
    '<textarea id="gws-import-ta" style="width:100%;min-height:170px;font-family:var(--mono);font-size:12px;border:1px solid var(--line);border-radius:8px;padding:9px;background:var(--field-bg);color:var(--ink)" placeholder=\'{"pinnedBackend":"auto","compressMode":"balanced","pollMs":10000}\'></textarea>';
  openModal(gwsText('导入网关设置 JSON', 'Import Settings JSON'), body, function() {
    var txt = (document.getElementById('gws-import-ta') && document.getElementById('gws-import-ta').value || '').trim();
    try {
      var parsed = JSON.parse(txt);
      if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('Invalid JSON object');
      var payload = (parsed.settings && typeof parsed.settings === 'object') ? parsed.settings : parsed;
      var saved = gwSaveSettings(payload);
      gwsSyncTaskFilterToBoard(saved.defaultTaskFilter, true);
      gwsRender();
      logOp(gwsText('设置已通过校验并生效', 'Settings validated and imported'));
    } catch (e) {
      logOp(gwsText('JSON 格式无效，请检查内容', 'Invalid JSON format'), true);
      return false;
    }
  }, gwsText('校验并导入', 'Validate & Import'));
  setTimeout(function() {
    var fInp = document.getElementById('gws-import-file');
    if (fInp && typeof FileReader !== 'undefined') {
      fInp.onchange = function() {
        var f = fInp.files && fInp.files[0];
        if (!f) return;
        var reader = new FileReader();
        reader.onload = function() {
          var ta = document.getElementById('gws-import-ta');
          if (ta) ta.value = String(reader.result || '');
        };
        reader.readAsText(f, 'utf-8');
      };
    }
  }, 0);
}

function gwsConfirmResetDefaults() {
  var doReset = function() {
    try { localStorage.removeItem(SETTINGS_KEY); localStorage.removeItem(LEGACY_COCKPIT_PFX + 'settings'); } catch (e) {}
    gwSyncCmpState(DEFAULT_SETTINGS);
    gwsSyncTaskFilterToBoard(DEFAULT_SETTINGS.defaultTaskFilter, true);
    if (typeof state !== 'undefined' && state.fallbackCtrl && typeof state.fallbackCtrl.reschedule === 'function') {
      state.fallbackCtrl.reschedule();
    }
    gwUpdateNavBadge();
    gwsRender();
    logOp(gwsText('工作台偏好已恢复为默认值', 'Settings reset to defaults'));
  };
  if (typeof openModal === 'function') {
    openModal(
      gwsText('确认恢复默认偏好', 'Confirm Reset Defaults'),
      '<div class="gws-section-note" style="margin:0">' + esc(gwsText('此操作会将压缩引擎路由、默认启动页、任务筛选与轮询频率恢复为默认值，不会删除已保存的 API 模型密钥或访问密码。', 'Resets routing, startup view, task filter, and poll cadence to defaults. Saved API models and access passwords are not affected.')) + '</div>',
      doReset,
      gwsText('确认恢复', 'Reset Defaults')
    );
  } else {
    doReset();
  }
}

function gwsBind() {
  document.addEventListener('compositionstart', function(ev) {
    if (ev.target && ev.target.id === 'gws-search') gwsComposing = true;
  });
  document.addEventListener('compositionend', function(ev) {
    if (ev.target && ev.target.id === 'gws-search') {
      gwsComposing = false;
      gwsSearchQuery = ev.target.value || '';
      if (gwsSearchQuery && !gwsAuthStatus && !gwsAuthLoading) gwsLoadAuthStatus();
      gwsRenderPaneOnly();
    }
  });
  function unlockSearch(el) { if (el && el.id === 'gws-search') { el.readOnly = false; if (typeof el.removeAttribute === 'function') el.removeAttribute('readonly'); } }
  document.addEventListener('pointerdown', function(ev) { unlockSearch(ev.target); });
  document.addEventListener('focusin', function(ev) { unlockSearch(ev.target); });
  document.addEventListener('focusout', function(ev) {
    var el = ev.target;
    if (el && el.id === 'gws-search' && !(el.value || '').trim()) { el.readOnly = true; if (typeof el.setAttribute === 'function') el.setAttribute('readonly', ''); }
  });
  document.addEventListener('submit', function(ev) {
    var el = ev.target; if (!el || !el.id) return;
    if (el.id === 'gws-pwd-form') { ev.preventDefault(); gwsSavePassword(); } else if (el.id === 'gws-oai-form') ev.preventDefault();
  });
  document.addEventListener('input', function(ev) {
    var el = ev.target;
    if (!el || !el.id) return;
    if (el.id === 'gws-search') {
      if (el.readOnly === true || (typeof el.matches === 'function' && el.matches(':-webkit-autofill'))) { el.value = gwsSearchQuery || ''; return; }
      if (gwsComposing) return;
      gwsSearchQuery = el.value || '';
      if (gwsSearchQuery && !gwsAuthStatus && !gwsAuthLoading) gwsLoadAuthStatus();
      gwsRenderPaneOnly();
      return;
    }
    if (el.id === 'gws-oai-url') {
      gwsUpdateEndpointPreviewDom();
      return;
    }
    if (el.id === 'gws-pwd-new' || el.id === 'gws-pwd-confirm') {
      gwsUpdatePwdMeterDom();
    }
  });

  document.addEventListener('click', function(ev) {
    var t = ev.target;
    if (!t || !t.closest) return;

    if (t.closest('#gws-search-clear') || t.closest('[data-gws-clear-search]')) {
      gwsSearchQuery = '';
      var sInp = document.getElementById('gws-search');
      if (sInp) { sInp.value = ''; sInp.focus(); }
      gwsRenderPaneOnly();
      return;
    }

    var tabBtn = t.closest('[data-gws-tab]');
    if (tabBtn) {
      gwsActiveTab = tabBtn.getAttribute('data-gws-tab') || 'models';
      gwsSearchQuery = '';
      var sEl = document.getElementById('gws-search');
      if (sEl) { sEl.value = ''; sEl.readOnly = true; if (typeof sEl.setAttribute === 'function') sEl.setAttribute('readonly', ''); }
      try { localStorage.setItem('allharness.cockpit.settingsTab', gwsActiveTab); } catch (e) {}
      if (gwsActiveTab === 'security') { gwsAuthStatus = null; gwsPwdFeedback = { ok: null, text: '' }; gwsLoadAuthStatus(); }
      gwsRenderPaneOnly();
      return;
    }

    var pf = t.closest('[data-gws-pfilter]');
    if (pf) {
      gwsProviderFilter = pf.getAttribute('data-gws-pfilter') || 'all';
      gwsCaptureOaiForm();
      gwsRenderPaneOnly();
      return;
    }

    var qt = t.closest('[data-gws-qtok]');
    if (qt) {
      var spec = (qt.getAttribute('data-gws-qtok') || '').split(':');
      var targetInput = spec[0] ? document.getElementById(spec[0]) : null;
      if (targetInput && spec[1]) {
        targetInput.value = spec[1];
        targetInput.focus();
      }
      return;
    }

    var be = t.closest('[data-gws-backend]');
    if (be) {
      gwSaveSettings({ pinnedBackend: be.getAttribute('data-gws-backend') || 'auto' });
      gwsRender();
      logOp(gwsText('置顶/卡片默认压缩引擎已更新', 'Pinned compression engine updated'));
      return;
    }

    var chatCmp = t.closest('[data-gws-chat-cmp]');
    if (chatCmp) {
      gwSaveSettings({ chatCompressBackend: chatCmp.getAttribute('data-gws-chat-cmp') || 'api' });
      gwsRender();
      logOp(gwsText('对话默认快压方式已更新', 'Chat default compression mode updated'));
      return;
    }

    var pr = t.closest('[data-gws-preset]');
    if (pr) {
      var idx = Number(pr.getAttribute('data-gws-preset'));
      var item = MODEL_PRESETS[idx];
      if (item) {
        gwsEditProviderId = '';
        gwsSelectedPresetIdx = idx;
        gwsOaiDraft = {
          id: '',
          name: item.name,
          model: item.model,
          url: item.baseUrl,
          key: gwsOaiField('gws-oai-key'),
          temp: String(item.temperature),
          maxtok: String(item.maxTokens),
          ctx: String(item.contextTokens || TOKEN_DEFAULTS.context),
          timeout: String(item.timeoutSec || TOKEN_DEFAULTS.timeoutSec),
          stream: true,
          chat: true,
          comp: true,
          def: gwsProviderList().length === 0
        };
        gwsRenderPaneOnly();
        var keyInp = document.getElementById('gws-oai-key');
        if (keyInp) keyInp.focus();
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
      postBoard('logout', { all: false }).then(function() {
        try { window.location.href = '/_board'; } catch (e) {}
      });
      return;
    }
    if (t.closest('#gws-oai-new') || t.closest('#gws-oai-cancel')) {
      gwsEditProviderId = '';
      gwsSelectedPresetIdx = -1;
      gwsOaiFormReset = true;
      gwsTestStatus = { id: '', ok: null, text: '' };
      gwsRender();
      var nameInp = document.getElementById('gws-oai-name');
      if (nameInp && t.closest('#gws-oai-new')) nameInp.focus();
      return;
    }
    var ed = t.closest('[data-gws-edit]');
    if (ed) {
      gwsEditProviderId = ed.getAttribute('data-gws-edit') || '';
      gwsSelectedPresetIdx = -1;
      gwsOaiFormReset = true;
      gwsTestStatus = { id: '', ok: null, text: '' };
      gwsRender();
      var formCard = document.getElementById('gws-oai-form');
      if (formCard && formCard.scrollIntoView && window.innerWidth < 1120) {
        try { formCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); } catch (e) {}
      }
      return;
    }
    var df = t.closest('[data-gws-def]');
    if (df) {
      postBoard('openai-providers/default-compressor', { id: df.getAttribute('data-gws-def') }).then(function(res) {
        if (res && res.ok && res.body && res.body.ok) {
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
      gwsConfirmDeleteProvider(dl.getAttribute('data-gws-del'));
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
    if (t.closest('#gws-trigger-restart')) {
      var rstBtn = document.getElementById('btn-restart-gateway');
      if (rstBtn && !rstBtn.disabled) rstBtn.click();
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
    var pwdTog = t.closest('[data-gws-toggle-pwd]');
    if (pwdTog) {
      var targetPwd = document.getElementById(pwdTog.getAttribute('data-gws-toggle-pwd'));
      if (targetPwd) {
        targetPwd.type = targetPwd.type === 'password' ? 'text' : 'password';
        pwdTog.textContent = targetPwd.type === 'password' ? gwsText('显示', 'Show') : gwsText('隐藏', 'Hide');
      }
      return;
    }

    var th = t.closest('[data-gws-theme]');
    if (th && typeof applyTheme === 'function') { applyTheme(th.getAttribute('data-gws-theme')); gwsRender(); return; }
    var lg = t.closest('[data-gws-lang]');
    if (lg && typeof applyLang === 'function') { applyLang(lg.getAttribute('data-gws-lang')); gwsRender(); return; }
    var pfMode = t.closest('[data-gws-perf]');
    if (pfMode) {
      var nextPerf = pfMode.getAttribute('data-gws-perf') || 'full';
      if (typeof window.abApplyPerfMode === 'function') window.abApplyPerfMode(nextPerf, true);
      else document.documentElement.dataset.perf = nextPerf;
      if (typeof state !== 'undefined' && state.fallbackCtrl && typeof state.fallbackCtrl.reschedule === 'function') {
        state.fallbackCtrl.reschedule();
      }
      gwsRender();
      logOp(gwsText('渲染性能档位已切换为 ' + nextPerf.toUpperCase(), 'Performance tier set to ' + nextPerf.toUpperCase()));
      return;
    }

    if (t.closest('#gws-toggle-rail')) {
      var rt = document.getElementById('rail-toggle');
      if (rt) rt.click();
      setTimeout(gwsRender, 0);
      return;
    }
    if (t.closest('#gws-refresh-density')) {
      if (typeof window.__abDensity !== 'undefined' && window.__abDensity && typeof window.__abDensity.refresh === 'function') {
        window.__abDensity.refresh();
      }
      gwsRender();
      logOp(gwsText('视口缩放系数已校准', 'Viewport UI scale calibrated'));
      return;
    }
    if (t.closest('#gws-probe-cli')) {
      var pb = document.getElementById('btn-probe-harnesses');
      if (pb && !gwsCliProbing) {
        gwsCliProbing = true;
        gwsRenderPaneOnly();
        pb.click();
        setTimeout(function() { gwsCliProbing = false; if (typeof state !== 'undefined' && state.view === 'settings') gwsRender(); }, 1600);
      }
      return;
    }
    if (t.closest('#gws-go-harnesses') && typeof switchView === 'function') { switchView('harnesses'); return; }
    if (t.closest('#gws-reconnect-sse') && typeof reconnectLive === 'function') {
      reconnectLive();
      setTimeout(function() { if (typeof state !== 'undefined' && state.view === 'settings') gwsRender(); }, 500);
      return;
    }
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
      gwsRender();
      logOp(gwsText('已清空固定任务', 'Pinned tasks cleared'));
      return;
    }
    if (t.closest('#gws-reset-topo')) {
      if (typeof topoState !== 'undefined') { topoState.positions = {}; topoState.pinned = {}; topoState.fitted = false; }
      logOp(gwsText('拓扑布局已重置', 'Topology layout reset'));
      return;
    }
    if (t.closest('#gws-export-btn')) { gwsOpenExportModal(); return; }
    if (t.closest('#gws-import-btn')) { gwsOpenImportModal(); return; }
    if (t.closest('#gws-reset-btn')) { gwsConfirmResetDefaults(); }
  });

  document.addEventListener('change', function(ev) {
    var el = ev.target;
    if (!el || !el.id) return;
    if (el.id === 'gws-pinned-cli') { gwSaveSettings({ pinnedCliHarness: el.value }); }
    else if (el.id === 'gws-cmp-kind') { gwSaveSettings({ compressKind: el.value }); gwsRenderPaneOnly(); }
    else if (el.id === 'gws-cmp-mode') { gwSaveSettings({ compressMode: el.value }); gwsRenderPaneOnly(); }
    else if (el.id === 'gws-inc-chat') { gwSaveSettings({ includeCurrentChat: !!el.checked }); }
    else if (el.id === 'gws-inc-att') { gwSaveSettings({ includeAttachments: !!el.checked }); }
    else if (el.id === 'gws-inc-int') { gwSaveSettings({ includeIntent: !!el.checked }); }
    else if (el.id === 'gws-default-view') {
      gwSaveSettings({ defaultView: el.value });
      logOp(gwsText('默认启动工作区已更新', 'Default startup view saved'));
    }
    else if (el.id === 'gws-default-filter') {
      var saved = gwSaveSettings({ defaultTaskFilter: el.value });
      gwsSyncTaskFilterToBoard(saved.defaultTaskFilter, true);
      logOp(gwsText('任务默认筛选已同步生效', 'Default task filter synced'));
    }
    else if (el.id === 'gws-poll-ms') {
      var ms = Number(el.value) || 10000;
      gwSaveSettings({ pollMs: ms });
      gwsRender();
      logOp(gwsText('兜底轮询基准已更新为 ' + (ms / 1000) + 's 并即时生效', 'Fallback poll cadence set to ' + (ms / 1000) + 's'));
    }
    else if (el.id === 'gws-agent-name') {
      var v = (el.value || '').trim() || 'gateway-operator';
      try { localStorage.setItem('allharness.cockpit.agent', v); } catch (e) {}
      var fa = document.getElementById('f-agent');
      if (fa) fa.value = v;
      gwsRender();
      logOp(gwsText('默认身份已更新为 ' + v, 'Identity updated: ' + v));
    }
    else if (el.id === 'gws-pwd-clear-viewer') {
      var vwInp = document.getElementById('gws-pwd-viewer');
      if (vwInp) {
        vwInp.disabled = !!el.checked;
        if (el.checked) vwInp.value = '';
      }
    }
  });

  document.addEventListener('keydown', function(ev) {
    var el = ev.target;
    if (ev.key === 'Escape' && el && el.id === 'gws-search' && gwsSearchQuery) {
      ev.preventDefault();
      ev.stopPropagation();
      gwsSearchQuery = '';
      el.value = '';
      gwsRenderPaneOnly();
      return;
    }
    if (ev.key !== 'Enter') return;
    if (el && el.closest && el.closest('#gws-pwd-form') && el.tagName === 'INPUT' && el.type !== 'checkbox') {
      ev.preventDefault();
      gwsSavePassword();
    }
  });

  window.addEventListener('cockpit:perfchange', function() {
    if (typeof state !== 'undefined' && state.view === 'settings') gwsRender();
  });
}

function gwSettingsInit() {
  gwsBind();
  var s = gwGetSettings();
  gwSyncCmpState(s);
  if (s.defaultTaskFilter) {
    var flt = document.getElementById('flt-status');
    if (flt && !flt.value) gwsSyncTaskFilterToBoard(s.defaultTaskFilter, false);
  }
  gwsLoadProviders(false);
  gwUpdateNavBadge();
}

window.gwGetSettings = gwGetSettings;
window.gwSaveSettings = gwSaveSettings;
window.gwSanitizeSettings = gwSanitizeSettings;
window.gwSettingsRender = gwsRender;
window.gwSettingsInit = gwSettingsInit;
window.gwUpdateSettingsBadge = gwUpdateNavBadge;
window.gwReloadSettingsProviders = function() { return gwsLoadProviders(true); };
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
    if (typeof window.gwReloadSettingsProviders === 'function') {
      window.gwReloadSettingsProviders();
    }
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
