(function () {
  'use strict';

  var WEB_KEY_PREFIX = 'allharness.mas.web.';
  var state = {
    roomId: '',
    open: false,
    proOpen: false,
    loading: false,
    saving: false,
    testing: false,
    config: null,
    testResult: null,
    testError: '',
  };

  function tr(zh, en) {
    try {
      if (typeof window.state !== 'undefined' && window.state && window.state.lang === 'en') return en;
      if (typeof window.lang === 'string' && window.lang === 'en') return en;
    } catch (e) {}
    return zh;
  }

  function h(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function showToast(msg, isErr) {
    try {
      if (typeof window.toast === 'function') window.toast(msg, !!isErr);
    } catch (e) {}
  }

  function apiReq(path, body, timeoutMs) {
    var url = '/_board/api/collaboration' + path;
    var hd = { 'Content-Type': 'application/json' };
    try {
      if (typeof window.state !== 'undefined' && window.state && window.state.token) {
        hd['X-Maintenance-Key'] = window.state.token;
      }
    } catch (e) {}
    var opts = body !== undefined
      ? { method: 'POST', headers: hd, body: JSON.stringify(body) }
      : { method: 'GET', headers: hd };
    if (typeof window.fetchJson === 'function') {
      return window.fetchJson(url, opts, timeoutMs || 18000).then(function (r) {
        var payload = (r && typeof r === 'object' && 'body' in r && ('status' in r || 'ok' in r)) ? r.body : r;
        if ((r && r.ok === false) || !payload || payload.ok === false) {
          throw new Error((payload && payload.error) || (r && r.error) || ('HTTP ' + ((r && r.status) || 500)));
        }
        return payload;
      });
    }
    return fetch(url, opts).then(function (r) {
      return r.json().then(function (j) {
        if (!r.ok || (j && j.ok === false)) throw new Error((j && j.error) || ('HTTP ' + r.status));
        return j;
      });
    });
  }

  function isRoomWebOn(roomId) {
    if (!roomId) return false;
    try {
      return localStorage.getItem(WEB_KEY_PREFIX + roomId) === '1';
    } catch (e) {
      return false;
    }
  }

  function setRoomWebOn(roomId, on) {
    if (!roomId) return;
    try {
      localStorage.setItem(WEB_KEY_PREFIX + roomId, on ? '1' : '0');
    } catch (e) {}
  }

  function readyCount() {
    if (state.config && typeof state.config.readyCount === 'number') return state.config.readyCount;
    return 6;
  }

  function syncToggleUi(roomId) {
    var rid = roomId || state.roomId;
    var on = isRoomWebOn(rid);
    var btn = document.getElementById('mas-web-toggle');
    if (btn) {
      btn.classList.toggle('is-active', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      var badge = btn.querySelector('.mas-web-badge');
      if (badge) {
        badge.textContent = on ? tr('已开 · ' + readyCount() + '源', 'ON · ' + readyCount()) : tr('未开', 'OFF');
      }
    }
    var cfgBtn = document.getElementById('mas-web-cfg-btn');
    if (cfgBtn) {
      cfgBtn.classList.toggle('is-active', state.open);
      cfgBtn.setAttribute('aria-expanded', state.open ? 'true' : 'false');
    }
    var roomChk = document.getElementById('mas-web-room-chk');
    if (roomChk) roomChk.checked = on;
  }

  function loadConfig(force) {
    if (!force && state.config) return Promise.resolve(state.config);
    state.loading = true;
    return apiReq('/web-search/config').then(function (res) {
      state.loading = false;
      state.config = (res && res.webSearch) || null;
      syncToggleUi(state.roomId);
      if (state.open) renderPopover();
      return state.config;
    }).catch(function () {
      state.loading = false;
      return state.config;
    });
  }

  function toggle(btn, roomId) {
    var rid = roomId || state.roomId;
    if (rid) state.roomId = rid;
    var cur = btn ? !btn.classList.contains('is-active') : !isRoomWebOn(state.roomId);
    setRoomWebOn(state.roomId, cur);
    syncToggleUi(state.roomId);
    if (cur) {
      var names = state.config && Array.isArray(state.config.engines)
        ? state.config.engines.filter(function (e) { return e.ready; }).map(function (e) { return e.name.split(' ')[0]; }).slice(0, 4).join(' / ')
        : 'Bing / GitHub / Wiki / HN';
      showToast(tr('已开启联网取证（就绪 ' + readyCount() + ' 源：' + names + '）', 'Web search enabled (' + readyCount() + ' engines ready)'));
      loadConfig(false);
    } else {
      showToast(tr('已关闭当前群聊自动联网取证', 'Web search disabled for this room'));
    }
    return cur;
  }

  function mount(roomId) {
    if (roomId) state.roomId = roomId;
    var bar = document.querySelector('#mas-send-form .mas-mention-bar');
    var webBtn = document.getElementById('mas-web-toggle');
    if (!bar || !webBtn) return;

    if (!document.getElementById('mas-web-cfg-wrap')) {
      var wrap = document.createElement('div');
      wrap.id = 'mas-web-cfg-wrap';
      wrap.className = 'mas-web-cfg-wrap';
      var gearSvg = '<svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="9" cy="9" r="2.4"/><path d="M14.7 11.1a1.3 1.3 0 0 0 .26 1.43l.05.05a1.55 1.55 0 1 1-2.2 2.2l-.05-.05a1.3 1.3 0 0 0-1.43-.26 1.3 1.3 0 0 0-.78 1.19V16a1.55 1.55 0 1 1-3.1 0v-.08a1.3 1.3 0 0 0-.84-1.19 1.3 1.3 0 0 0-1.43.26l-.05.05a1.55 1.55 0 1 1-2.2-2.2l.05-.05a1.3 1.3 0 0 0 .26-1.43 1.3 1.3 0 0 0-1.19-.78H2a1.55 1.55 0 1 1 0-3.1h.08a1.3 1.3 0 0 0 1.19-.84 1.3 1.3 0 0 0-.26-1.43l-.05-.05a1.55 1.55 0 1 1 2.2-2.2l.05.05a1.3 1.3 0 0 0 1.43.26h.06a1.3 1.3 0 0 0 .78-1.19V2a1.55 1.55 0 1 1 3.1 0v.08a1.3 1.3 0 0 0 .78 1.19 1.3 1.3 0 0 0 1.43-.26l.05-.05a1.55 1.55 0 1 1 2.2 2.2l-.05.05a1.3 1.3 0 0 0-.26 1.43v.06a1.3 1.3 0 0 0 1.19.78H16a1.55 1.55 0 1 1 0 3.1h-.08a1.3 1.3 0 0 0-1.19.78Z"/></svg>';
      wrap.innerHTML = '<button type="button" class="btn sm mas-mention-trigger mas-web-cfg-btn" id="mas-web-cfg-btn" title="' + h(tr('配置联网检索引擎（免费免配置 / GitHub开源SearXNG / Tavily / Brave）与一键实测', 'Configure web search engines & run live test')) + '" aria-label="' + h(tr('联网引擎设置', 'Web search settings')) + '" aria-expanded="false">' + gearSvg + '</button>'
        + '<div class="mas-web-popover" id="mas-web-popover" hidden></div>';
      bar.insertBefore(wrap, webBtn.nextSibling);
    }

    syncToggleUi(state.roomId);
  }

  function renderPopover() {
    var pop = document.getElementById('mas-web-popover');
    if (!pop) return;
    var cfg = state.config || {};
    var engines = Array.isArray(cfg.engines) ? cfg.engines : [];
    var freeEngines = engines.filter(function (e) { return e.tier === 'free'; });
    var proEngines = engines.filter(function (e) { return e.tier !== 'free'; });
    var secrets = cfg.secrets || {};
    var fetchInfo = cfg.fetchProviders || {};
    var on = isRoomWebOn(state.roomId);

    var html = [];
    html.push('<div class="mas-web-pop-head"><div><strong>' + h(tr('联邦联网取证引擎', 'Federated Web Search')) + '</strong><small>' + h(tr('免费引擎开箱即用 · 开源/BYOK 引擎可选配置', 'Free engines ready out-of-the-box · Optional self-hosted/BYOK')) + '</small></div><button type="button" class="btn sm" id="mas-web-pop-close">' + h(tr('关闭', 'Close')) + '</button></div>');

    html.push('<div class="mas-web-pop-row mas-web-pop-switch"><label class="mas-web-chk-label"><input type="checkbox" id="mas-web-room-chk"' + (on ? ' checked' : '') + '><span>' + h(tr('当前群聊发送时自动联网取证', 'Auto web search on send')) + '</span></label>'
      + '<select id="mas-web-fetch-prov" class="mas-web-sel" title="' + h(tr('网页正文抓取策略', 'Page fetch strategy')) + '">'
      + '<option value="auto"' + (cfg.fetchProvider === 'auto' ? ' selected' : '') + '>' + h(tr('自动 (静态 + 免费Jina)', 'Auto (Static + Jina)')) + '</option>'
      + '<option value="jina"' + (cfg.fetchProvider === 'jina' ? ' selected' : '') + '>' + h(tr('Jina Reader (免费)', 'Jina Reader (Free)')) + '</option>'
      + '<option value="static"' + (cfg.fetchProvider === 'static' ? ' selected' : '') + '>' + h(tr('仅静态 HTML', 'Static HTML only')) + '</option>'
      + '<option value="firecrawl"' + (cfg.fetchProvider === 'firecrawl' ? ' selected' : '') + '>' + h(tr('Firecrawl' + (fetchInfo.firecrawl ? '' : ' (未配Key)'), 'Firecrawl')) + '</option>'
      + '<option value="scrapling"' + (cfg.fetchProvider === 'scrapling' ? ' selected' : '') + '>' + h(tr('Scrapling' + (fetchInfo.scraplingInstalled ? '' : ' (未安装)'), 'Scrapling')) + '</option>'
      + '</select></div>');

    html.push('<div class="mas-web-sec-title"><span>' + h(tr('免费免配置引擎（开箱即用）', 'Free Built-in Engines')) + '</span><em class="mas-web-pill ok">' + h(tr((cfg.freeReadyCount || freeEngines.length) + ' 个已就绪', (cfg.freeReadyCount || freeEngines.length) + ' ready')) + '</em></div>');
    html.push('<div class="mas-web-eng-grid">');
    freeEngines.forEach(function (eng) {
      html.push('<label class="mas-web-eng-card" title="' + h(eng.description) + '">'
        + '<input type="checkbox" data-web-eng="' + h(eng.id) + '"' + (eng.enabled ? ' checked' : '') + '>'
        + '<span class="mas-web-eng-copy"><strong>' + h(eng.name) + '</strong><small>' + h(eng.id) + '</small></span>'
        + '<span class="mas-web-tag free">' + h(tr('免费', 'Free')) + '</span></label>');
    });
    html.push('</div>');

    var proReady = Number(cfg.proReadyCount || 0);
    html.push('<details class="mas-web-pro-details"' + (state.proOpen ? ' open' : '') + '><summary>'
      + '<span>' + h(tr('开源自建 / 个人 Key 增强引擎（可选）', 'Self-Hosted / BYOK Engines (Optional)')) + '</span>'
      + '<em class="mas-web-pill ' + (proReady > 0 ? 'ok' : '') + '">' + h(proReady > 0 ? tr('已配 ' + proReady + ' 个', proReady + ' ready') : tr('未配置', 'None')) + '</em>'
      + '</summary><div class="mas-web-pro-body">');

    proEngines.forEach(function (eng) {
      var stCls = eng.configured ? 'ok' : 'muted';
      var stTxt = eng.configured ? tr('已就绪 (' + eng.configSource + ')', 'Ready') : tr('未配置', 'Not set');
      html.push('<label class="mas-web-eng-card" title="' + h(eng.description) + '">'
        + '<input type="checkbox" data-web-eng="' + h(eng.id) + '"' + (eng.enabled ? ' checked' : '') + '>'
        + '<span class="mas-web-eng-copy"><strong>' + h(eng.name) + '</strong><small>' + h(eng.description) + '</small></span>'
        + '<span class="mas-web-tag ' + stCls + '">' + h(stTxt) + '</span></label>');
    });

    function keyInput(id, label, placeholder, secKey) {
      var info = secrets[secKey] || {};
      var ph = info.hasKey ? (tr('已保存 ', 'Saved ') + (info.maskedKey || '****') + tr('（留空保持不变）', ' (leave blank to keep)')) : placeholder;
      return '<div class="mas-web-field"><label for="' + id + '">' + h(label) + '</label>'
        + '<input id="' + id + '" type="password" autocomplete="off" value="" placeholder="' + h(ph) + '"></div>';
    }

    html.push('<div class="mas-web-fields">');
    html.push('<div class="mas-web-field"><label for="mas-web-searxng-url">' + h(tr('SearXNG 开源实例 URL（github.com/searxng/searxng）', 'SearXNG Instance URL')) + '</label>'
      + '<input id="mas-web-searxng-url" type="url" value="' + h(cfg.searxngUrl || '') + '" placeholder="https://your-searxng.example.com"></div>');
    html.push(keyInput('mas-web-tavily-key', tr('Tavily API Key（1000次/月免费）', 'Tavily API Key (1k/mo free)'), 'tvly-...', 'tavilyApiKey'));
    html.push(keyInput('mas-web-brave-key', tr('Brave Search API Key（2000次/月免费）', 'Brave Search API Key (2k/mo free)'), 'BSA...', 'braveApiKey'));
    html.push(keyInput('mas-web-exa-key', tr('Exa API Key（神经语义搜索）', 'Exa API Key'), 'exa-...', 'exaApiKey'));
    html.push(keyInput('mas-web-firecrawl-key', tr('Firecrawl API Key（可复用本地 backend/.keys）', 'Firecrawl API Key'), 'fc-...', 'firecrawlApiKey'));
    html.push('<div class="mas-web-field"><label for="mas-web-firecrawl-url">' + h(tr('Firecrawl URL（默认官方，可填自建）', 'Firecrawl URL')) + '</label>'
      + '<input id="mas-web-firecrawl-url" type="url" value="' + h(cfg.firecrawlUrl || '') + '" placeholder="https://api.firecrawl.dev"></div>');
    html.push(keyInput('mas-web-github-tok', tr('GitHub Token（可选，提高仓库搜索限额）', 'GitHub Token (Optional)'), 'ghp_...', 'githubToken'));
    html.push(keyInput('mas-web-jina-key', tr('Jina API Key（可选，r.jina.ai 免费可用）', 'Jina API Key (Optional)'), 'jina_...', 'jinaApiKey'));
    html.push('</div>');
    html.push('<div class="mas-web-save-row"><button type="button" class="btn sm primary" id="mas-web-save-btn"' + (state.saving ? ' disabled' : '') + '>' + h(state.saving ? tr('保存中…', 'Saving…') : tr('保存引擎配置', 'Save Config')) + '</button></div>');
    html.push('</div></details>');

    html.push('<div class="mas-web-test-box"><div class="mas-web-test-row">'
      + '<input type="text" id="mas-web-test-q" class="mas-web-test-input" placeholder="' + h(tr('输入关键词一键实测联邦检索引擎…', 'Test query across enabled engines…')) + '" value="' + h((state.testResult && state.testResult.query) || '') + '">'
      + '<button type="button" class="btn sm" id="mas-web-test-btn"' + (state.testing ? ' disabled' : '') + '>' + h(state.testing ? tr('检索中…', 'Testing…') : tr('实测', 'Test')) + '</button></div>');

    if (state.testError) {
      html.push('<div class="mas-web-test-err">' + h(state.testError) + '</div>');
    } else if (state.testResult) {
      var trRes = state.testResult;
      html.push('<div class="mas-web-test-meta">' + h(tr('命中 ' + (trRes.total || 0) + ' 条', (trRes.total || 0) + ' hits')) + ' · '
        + (trRes.providerStatus || []).map(function (p) {
          var cls = p.ok ? 'ok' : 'err';
          return '<span class="mas-web-st-chip ' + cls + '">' + h(p.provider) + ': ' + (p.ok ? p.count : 'err') + ' (' + (p.elapsedMs || 0) + 'ms)</span>';
        }).join('') + '</div>');
      var topItems = (trRes.results || []).slice(0, 4);
      if (topItems.length) {
        html.push('<div class="mas-web-test-list">');
        topItems.forEach(function (it) {
          var srcs = Array.isArray(it.matchedSources) ? it.matchedSources.join('+') : (it.source || 'web');
          html.push('<a class="mas-web-test-item" href="' + h(it.url) + '" target="_blank" rel="noopener noreferrer">'
            + '<strong>' + h(it.title) + '</strong><span>[' + h(srcs) + '] ' + h(it.domain || '') + '</span></a>');
        });
        html.push('</div>');
      }
    }
    html.push('</div>');

    pop.innerHTML = html.join('');
    var det = pop.querySelector('.mas-web-pro-details');
    if (det) {
      det.addEventListener('toggle', function () { state.proOpen = !!det.open; });
    }
  }

  function collectAndSave(saveSecrets) {
    var pop = document.getElementById('mas-web-popover');
    if (!pop) return;
    var enabled = {};
    pop.querySelectorAll('[data-web-eng]').forEach(function (cb) {
      enabled[cb.dataset.webEng] = !!cb.checked;
    });
    var fpEl = document.getElementById('mas-web-fetch-prov');
    var payload = {
      enabledEngines: enabled,
      fetchProvider: fpEl ? fpEl.value : 'auto',
    };
    if (saveSecrets) {
      var val = function (id) { var n = document.getElementById(id); return n ? n.value.trim() : undefined; };
      payload.searxngUrl = val('mas-web-searxng-url');
      payload.firecrawlUrl = val('mas-web-firecrawl-url');
      payload.tavilyApiKey = val('mas-web-tavily-key');
      payload.braveApiKey = val('mas-web-brave-key');
      payload.exaApiKey = val('mas-web-exa-key');
      payload.firecrawlApiKey = val('mas-web-firecrawl-key');
      payload.githubToken = val('mas-web-github-tok');
      payload.jinaApiKey = val('mas-web-jina-key');
    }
    state.saving = true;
    if (state.open) renderPopover();
    apiReq('/web-search/config', payload).then(function (res) {
      state.saving = false;
      state.config = (res && res.webSearch) || state.config;
      syncToggleUi(state.roomId);
      if (state.open) renderPopover();
      showToast(tr('联网取证引擎配置已保存', 'Web search config saved'));
    }).catch(function (err) {
      state.saving = false;
      if (state.open) renderPopover();
      showToast((err && err.message) || String(err), true);
    });
  }

  function runTest() {
    var qInput = document.getElementById('mas-web-test-q');
    var q = qInput ? qInput.value.trim() : '';
    if (!q) q = 'SearXNG github';
    state.testing = true;
    state.testError = '';
    renderPopover();
    apiReq('/web-search/test', { query: q, maxResults: 6 }, 22000).then(function (res) {
      state.testing = false;
      state.testResult = (res && res.webSearch) || null;
      renderPopover();
    }).catch(function (err) {
      state.testing = false;
      state.testError = (err && err.message) || String(err);
      renderPopover();
    });
  }

  document.addEventListener('click', function (e) {
    var pop = document.getElementById('mas-web-popover');
    var wrap = document.getElementById('mas-web-cfg-wrap');
    if (!wrap || !pop) return;

    if (e.target && e.target.closest && e.target.closest('#mas-web-cfg-btn')) {
      e.preventDefault();
      e.stopPropagation();
      state.open = !state.open;
      pop.hidden = !state.open;
      syncToggleUi(state.roomId);
      if (state.open) {
        renderPopover();
        loadConfig(true);
      }
      return;
    }
    if (e.target && e.target.id === 'mas-web-pop-close') {
      state.open = false;
      pop.hidden = true;
      syncToggleUi(state.roomId);
      return;
    }
    if (e.target && e.target.id === 'mas-web-save-btn') {
      collectAndSave(true);
      return;
    }
    if (e.target && e.target.id === 'mas-web-test-btn') {
      runTest();
      return;
    }
    if (state.open && !wrap.contains(e.target)) {
      state.open = false;
      pop.hidden = true;
      syncToggleUi(state.roomId);
    }
  });

  document.addEventListener('change', function (e) {
    var pop = document.getElementById('mas-web-popover');
    if (!pop || !pop.contains(e.target)) return;
    if (e.target.id === 'mas-web-room-chk') {
      setRoomWebOn(state.roomId, !!e.target.checked);
      syncToggleUi(state.roomId);
      return;
    }
    if ((e.target.dataset && e.target.dataset.webEng) || e.target.id === 'mas-web-fetch-prov') {
      collectAndSave(false);
    }
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && state.open) {
      var pop = document.getElementById('mas-web-popover');
      if (pop) pop.hidden = true;
      state.open = false;
      syncToggleUi(state.roomId);
    }
    if (e.key === 'Enter' && e.target && e.target.id === 'mas-web-test-q') {
      e.preventDefault();
      runTest();
    }
  });

  window.MasWebResearch = {
    mount: mount,
    toggle: toggle,
    sync: syncToggleUi,
    isEnabled: isRoomWebOn,
  };
})();
