/* AllHarness Self-Evolution Usage Telemetry (#view-ops -> usage) */
(function(){
  'use strict';
  if (typeof window === 'undefined' || window.__usageTelemetryLoaded) return;
  window.__usageTelemetryLoaded = true;

  var utState = {
    mounted: false,
    page: 1,
    pageSize: 15,
    total: 0,
    pages: 1,
    queryMs: 0,
    source: 'all',
    outcome: 'all',
    signal: 'all',
    evolutionStatus: 'all',
    tag: 'all',
    pinnedOnly: false,
    project: 'all',
    q: '',
    showInsights: true,
    loading: false,
    error: '',
    items: [],
    selectedIds: {},
    facets: { projects: [], sources: [], actors: [], tags: [] },
    analytics: null,
    health: null,
    detailCache: {},
    debounceTimer: null,
    beaconQueue: [],
    beaconTimer: null
  };

  function utText(zh, en){
    if (typeof state !== 'undefined' && state.lang === 'en') return en;
    if (typeof state !== 'undefined' && state.lang === 'both') return zh + ' / ' + en;
    return zh;
  }

  function utEsc(s){
    return typeof esc === 'function' ? esc(s) : String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function utHeaders(json){
    var h = typeof headers === 'function' ? Object.assign({}, headers()) : {};
    if (json) h['Content-Type'] = 'application/json';
    return h;
  }

  function utIcon(name){
    var map = {
      search: '<circle cx="8" cy="8" r="5.2"/><path d="m12 12 3.5 3.5"/>',
      refresh: '<path d="M14.5 5.5A5.8 5.8 0 1 0 15.2 9.5"/><path d="M14.8 3.2v3h-3"/>',
      pin: '<path d="M6 3h6l-1 4 2.5 2.5v1.5H9.5V15l-1 1-1-1v-4H4.5V9.5L7 7z"/>',
      tag: '<path d="M3 8.5V3h5.5l6.5 6.5-5.5 5.5z"/><circle cx="6.2" cy="6.2" r="1"/>',
      up: '<path d="M5 9v6H3V9zm2 6h5.8a1.5 1.5 0 0 0 1.4-1l1.2-3.5A1.3 1.3 0 0 0 14.2 9H11V5.2A1.7 1.7 0 0 0 9.3 3.5L7 8.5z"/>',
      down: '<path d="M5 9V3H3v6zm2-6h5.8a1.5 1.5 0 0 1 1.4 1l1.2 3.5A1.3 1.3 0 0 1 14.2 9H11v3.8a1.7 1.7 0 0 1-1.7 1.7L7 9.5z"/>',
      eye: '<path d="M1.8 9s2.7-4.8 7.2-4.8S16.2 9 16.2 9s-2.7 4.8-7.2 4.8S1.8 9 1.8 9z"/><circle cx="9" cy="9" r="2.1"/>',
      download: '<path d="M9 3v8.5M5.8 8.5 9 11.8l3.2-3.3M3.5 14.5h11"/>',
      trash: '<path d="M3.5 5h11M6.5 5V3.5h5V5M5 5l.7 9.5h6.6L13 5"/>',
      spark: '<path d="m9 2.2 1.6 4.2 4.2 1.6-4.2 1.6L9 13.8 7.4 9.6 3.2 8l4.2-1.6z"/>'
    };
    return '<svg viewBox="0 0 18 18" aria-hidden="true" focusable="false">' + (map[name] || '') + '</svg>';
  }

  function utIsVisible(){
    var v = document.getElementById('view-ops');
    if (!v || !v.classList.contains('active')) return false;
    var sub = v.querySelector('[data-subview="usage"]');
    return !!(sub && sub.classList.contains('active'));
  }

  function utFmtDur(ms){
    var n = Number(ms || 0);
    if (!n || n <= 0) return '--';
    return n < 1000 ? (Math.round(n) + 'ms') : ((n / 1000).toFixed(1) + 's');
  }

  function utShortTs(ts){
    var s = String(ts || '').trim();
    return s.length >= 19 ? s.slice(5) : (s || '--');
  }

  function utQualityClass(q){
    var n = Number(q || 0);
    if (n >= 85) return 'ut-q-high';
    if (n >= 60) return 'ut-q-mid';
    return 'ut-q-low';
  }

  function utFlushBeacons(){
    if (!utState.beaconQueue.length) return;
    var batch = utState.beaconQueue.splice(0, 24);
    try {
      fetch('/_board/api/usage/beacon', {
        method: 'POST',
        headers: utHeaders(true),
        body: JSON.stringify({ items: batch }),
        keepalive: true
      }).catch(function(){});
    } catch (e) {}
  }

  window.utTrackUi = function(action, extra){
    try {
      var ex = extra || {};
      utState.beaconQueue.push({
        source: 'gateway_ui',
        category: ex.category || 'ui',
        action: String(action || 'ui_action'),
        project: ex.project || (typeof gpGetProject === 'function' ? gpGetProject() : ''),
        outcome: ex.outcome || 'ok',
        durationMs: Number(ex.durationMs || 0),
        feedback: Number(ex.feedback || 0),
        summary: String(ex.summary || action || 'ui_action'),
        detail: ex.detail || {}
      });
      if (utState.beaconQueue.length >= 12) utFlushBeacons();
    } catch (e) {}
  };

  function utEnsureShell(){
    var host = document.getElementById('usage-telemetry-root');
    if (!host) return null;
    if (utState.mounted && host.querySelector('.ut-shell')) return host;
    host.innerHTML =
      '<div class="ut-shell">' +
        '<div class="ut-kpi-grid" id="ut-kpis"></div>' +
        '<div class="ut-insights" id="ut-insights"></div>' +
        '<div class="ut-toolbar">' +
          '<div class="ut-filters">' +
            '<select id="ut-flt-source" aria-label="Source">' +
              '<option value="all">' + utEsc(utText('全部来源', 'All Sources')) + '</option>' +
              '<option value="gateway_api">gateway_api</option>' +
              '<option value="gateway_ui">gateway_ui</option>' +
              '<option value="flow_agent">flow_agent</option>' +
              '<option value="flow_agent_ui">flow_agent_ui</option>' +
            '</select>' +
            '<select id="ut-flt-outcome" aria-label="Outcome">' +
              '<option value="all">' + utEsc(utText('全部结果', 'All Outcomes')) + '</option>' +
              '<option value="ok">OK</option>' +
              '<option value="warn">WARN</option>' +
              '<option value="err">ERR</option>' +
              '<option value="aborted">ABORTED</option>' +
            '</select>' +
            '<select id="ut-flt-signal" aria-label="Signal">' +
              '<option value="all">' + utEsc(utText('全部信号', 'All Signals')) + '</option>' +
              '<option value="failure">' + utEsc(utText('失败 (failure)', 'Failure')) + '</option>' +
              '<option value="friction">' + utEsc(utText('摩擦 (friction)', 'Friction')) + '</option>' +
              '<option value="feedback">' + utEsc(utText('用户反馈', 'Feedback')) + '</option>' +
              '<option value="golden">' + utEsc(utText('黄金样本', 'Golden')) + '</option>' +
              '<option value="normal">' + utEsc(utText('普通 (normal)', 'Normal')) + '</option>' +
            '</select>' +
            '<select id="ut-flt-evo" aria-label="Evolution Status">' +
              '<option value="all">' + utEsc(utText('全部进化状态', 'All Evo Status')) + '</option>' +
              '<option value="new">new</option>' +
              '<option value="triaged">triaged</option>' +
              '<option value="queued">queued</option>' +
              '<option value="applied">applied</option>' +
              '<option value="archived">archived</option>' +
            '</select>' +
            '<select id="ut-flt-tag" aria-label="Tag"><option value="all">' + utEsc(utText('全部标签', 'All Tags')) + '</option></select>' +
            '<select id="ut-flt-project" aria-label="Project"><option value="all">' + utEsc(utText('全部项目', 'All Projects')) + '</option></select>' +
            '<div class="ut-search-wrap">' +
              utIcon('search') +
              '<input id="ut-flt-q" type="search" autocomplete="off" placeholder="' + utEsc(utText('搜索动作 / 摘要 / 备注…', 'Search action, summary, note…')) + '">' +
            '</div>' +
          '</div>' +
          '<div class="ut-actions">' +
            '<button type="button" class="ut-icon-btn is-active" id="ut-btn-insights" title="' + utEsc(utText('展开/收起自进化热点分析', 'Toggle Evolution Insights')) + '">' + utIcon('spark') + '<span>' + utEsc(utText('热点', 'Insights')) + '</span></button>' +
            '<button type="button" class="ut-icon-btn" id="ut-btn-pin-only" title="' + utEsc(utText('只看已置顶/受保护样本', 'Pinned only')) + '">' + utIcon('pin') + '</button>' +
            '<button type="button" class="ut-icon-btn" id="ut-btn-batch-tag" title="' + utEsc(utText('批量标记选中记录', 'Batch tag selected')) + '">' + utIcon('tag') + '<span id="ut-sel-count">0</span></button>' +
            '<select id="ut-export-fmt" aria-label="Export format" style="height:30px;font-size:11.5px;border-radius:8px;border:1px solid var(--line);background:var(--surface-2);color:var(--ink);padding:0 22px 0 7px">' +
              '<option value="jsonl">JSONL</option>' +
              '<option value="eval_pack">Eval Pack</option>' +
              '<option value="evolution_brief">Brief (.md)</option>' +
            '</select>' +
            '<button type="button" class="ut-icon-btn" id="ut-btn-export" title="' + utEsc(utText('导出进化数据集', 'Export evolution dataset')) + '">' + utIcon('download') + '</button>' +
            '<button type="button" class="ut-icon-btn" id="ut-btn-prune" title="' + utEsc(utText('安全清理未标记噪声日志（保留已置顶与已标注记录）', 'Prune unpinned noise safely')) + '">' + utIcon('trash') + '</button>' +
            '<button type="button" class="ut-icon-btn" id="ut-btn-refresh" title="' + utEsc(utText('刷新自进化日志', 'Refresh')) + '">' + utIcon('refresh') + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="ut-table-wrap" id="ut-table-wrap"></div>' +
        '<div class="ut-pager" id="ut-pager"></div>' +
      '</div>';
    utState.mounted = true;

    function bindSel(id, key){
      var el = document.getElementById(id);
      if (el) el.addEventListener('change', function(){ utState[key] = el.value || 'all'; utLoad(true); });
    }
    bindSel('ut-flt-source', 'source');
    bindSel('ut-flt-outcome', 'outcome');
    bindSel('ut-flt-signal', 'signal');
    bindSel('ut-flt-evo', 'evolutionStatus');
    bindSel('ut-flt-tag', 'tag');
    bindSel('ut-flt-project', 'project');

    var qEl = document.getElementById('ut-flt-q');
    if (qEl) {
      qEl.addEventListener('input', function(){
        utState.q = (qEl.value || '').trim();
        if (utState.debounceTimer) clearTimeout(utState.debounceTimer);
        utState.debounceTimer = setTimeout(function(){ utLoad(true); }, 250);
      });
    }
    var insBtn = document.getElementById('ut-btn-insights');
    if (insBtn) {
      insBtn.addEventListener('click', function(){
        utState.showInsights = !utState.showInsights;
        insBtn.classList.toggle('is-active', utState.showInsights);
        utRenderInsights();
      });
    }
    var pinBtn = document.getElementById('ut-btn-pin-only');
    if (pinBtn) {
      pinBtn.addEventListener('click', function(){
        utState.pinnedOnly = !utState.pinnedOnly;
        pinBtn.classList.toggle('is-active', utState.pinnedOnly);
        utLoad(true);
      });
    }
    var batchBtn = document.getElementById('ut-btn-batch-tag');
    if (batchBtn) batchBtn.addEventListener('click', utOpenBatchModal);
    var expBtn = document.getElementById('ut-btn-export');
    if (expBtn) expBtn.addEventListener('click', utExportDataset);
    var pruneBtn = document.getElementById('ut-btn-prune');
    if (pruneBtn) pruneBtn.addEventListener('click', utOpenPruneModal);
    var refBtn = document.getElementById('ut-btn-refresh');
    if (refBtn) refBtn.addEventListener('click', function(){ utLoad(false); });
    return host;
  }

  function utBuildQs(extra){
    var qs = [
      'page=' + encodeURIComponent(utState.page),
      'pageSize=' + encodeURIComponent(utState.pageSize),
      'project=' + encodeURIComponent(utState.project || 'all'),
      'source=' + encodeURIComponent(utState.source || 'all'),
      'outcome=' + encodeURIComponent(utState.outcome || 'all'),
      'signal=' + encodeURIComponent(utState.signal || 'all'),
      'evolutionStatus=' + encodeURIComponent(utState.evolutionStatus || 'all'),
      'tag=' + encodeURIComponent(utState.tag || 'all')
    ];
    if (utState.pinnedOnly) qs.push('pinnedOnly=1');
    if (utState.q) qs.push('q=' + encodeURIComponent(utState.q));
    if (extra) qs.push(extra);
    return qs.join('&');
  }

  function utLoad(resetPage){
    if (!utEnsureShell()) return Promise.resolve();
    if (resetPage) utState.page = 1;
    if (typeof gpIsLocked === 'function' && gpIsLocked() && gpGetProject()) {
      utState.project = gpGetProject();
    }
    utState.loading = true;
    utRenderTable();

    var p1 = fetchJson('/_board/api/usage?' + utBuildQs(), { headers: utHeaders(false) }, 7000);
    var p2 = fetchJson('/_board/api/usage/analytics?days=14&project=' + encodeURIComponent(utState.project || 'all'), { headers: utHeaders(false) }, 7000);
    return Promise.all([p1, p2]).then(function(arr){
      utState.loading = false;
      var r1 = arr[0], r2 = arr[1];
      if (r1 && r1.ok && r1.body && r1.body.ok) {
        utState.items = r1.body.items || [];
        utState.total = Number(r1.body.total || 0);
        utState.page = Number(r1.body.page || 1);
        utState.pages = Math.max(1, Number(r1.body.pages || 1));
        utState.queryMs = Number(r1.body.queryMs || 0);
        utState.facets = r1.body.facets || { projects: [], sources: [], actors: [], tags: [] };
        utState.health = r1.body.health || null;
        utState.error = '';
      } else {
        utState.error = (r1 && r1.body && r1.body.error) || 'Failed to load usage logs';
      }
      if (r2 && r2.ok && r2.body && r2.body.ok) {
        utState.analytics = r2.body;
      }
      utRenderAll();
    }).catch(function(err){
      utState.loading = false;
      utState.error = (err && err.message) || 'network error';
      utRenderAll();
    });
  }

  function utSyncSelects(){
    var prjEl = document.getElementById('ut-flt-project');
    if (prjEl) {
      var projs = (utState.facets && utState.facets.projects) || [];
      var pHtml = '<option value="all">' + utEsc(utText('全部项目', 'All Projects')) + '</option>' +
        projs.map(function(p){ return '<option value="' + utEsc(p) + '"' + (utState.project === p ? ' selected' : '') + '>' + utEsc(p) + '</option>'; }).join('');
      if (prjEl.innerHTML !== pHtml) prjEl.innerHTML = pHtml;
      prjEl.value = utState.project || 'all';
    }
    var tagEl = document.getElementById('ut-flt-tag');
    if (tagEl) {
      var tags = (utState.facets && utState.facets.tags) || [];
      var tHtml = '<option value="all">' + utEsc(utText('全部标签', 'All Tags')) + '</option>' +
        tags.map(function(t){ return '<option value="' + utEsc(t.tag) + '"' + (utState.tag === t.tag ? ' selected' : '') + '>' + utEsc(t.tag + ' (' + t.count + ')') + '</option>'; }).join('');
      if (tagEl.innerHTML !== tHtml) tagEl.innerHTML = tHtml;
      tagEl.value = utState.tag || 'all';
    }
  }

  function utRenderKpis(){
    var el = document.getElementById('ut-kpis');
    if (!el) return;
    var k = (utState.analytics && utState.analytics.kpis) || {};
    var h = utState.health || (utState.analytics && utState.analytics.health) || {};
    var qTone = Number(k.avgQuality || 0) >= 85 ? 'tone-ok' : (Number(k.avgQuality || 0) >= 65 ? 'tone-warn' : 'tone-err');
    var eTone = Number(k.errorRate || 0) <= 2 ? 'tone-ok' : (Number(k.errorRate || 0) <= 10 ? 'tone-warn' : 'tone-err');
    el.innerHTML =
      '<div class="ut-kpi"><div class="ut-kpi-lab">' + utEsc(utText('总采样数 (14d)', 'Total (14d)')) + '</div><div class="ut-kpi-val">' + utEsc(k.total || utState.total || 0) + '</div><div class="ut-kpi-sub">Query ' + utEsc(utState.queryMs || 0) + 'ms</div></div>' +
      '<div class="ut-kpi ' + qTone + '"><div class="ut-kpi-lab">' + utEsc(utText('平均质量分', 'Avg Quality')) + '</div><div class="ut-kpi-val">' + utEsc(k.avgQuality != null ? k.avgQuality : '--') + '</div><div class="ut-kpi-sub">P50 ' + utEsc(utFmtDur(k.p50Ms)) + ' · P95 ' + utEsc(utFmtDur(k.p95Ms)) + '</div></div>' +
      '<div class="ut-kpi ' + eTone + '"><div class="ut-kpi-lab">' + utEsc(utText('错误 / 摩擦率', 'Error / Friction')) + '</div><div class="ut-kpi-val">' + utEsc((k.errorRate || 0) + '% / ' + (k.frictionRate || 0) + '%') + '</div><div class="ut-kpi-sub">+FB ' + utEsc(k.positiveCount || 0) + ' / -FB ' + utEsc(k.negativeCount || 0) + '</div></div>' +
      '<div class="ut-kpi"><div class="ut-kpi-lab">' + utEsc(utText('已标记 / 置顶', 'Curated / Pinned')) + '</div><div class="ut-kpi-val">' + utEsc((k.curatedCount || 0) + ' / ' + (k.pinnedCount || 0)) + '</div><div class="ut-kpi-sub">Queued: ' + utEsc(k.queuedCount || 0) + '</div></div>' +
      '<div class="ut-kpi"><div class="ut-kpi-lab">' + utEsc(utText('异步队列健康', 'Async Queue')) + '</div><div class="ut-kpi-val">' + utEsc((h.queueDepth || 0) + '/' + (h.queueCapacity || 2048)) + '</div><div class="ut-kpi-sub">Flushed ' + utEsc(h.flushed || 0) + ' · Drop ' + utEsc(h.dropped || 0) + '</div></div>';
  }

  function utRenderInsights(){
    var el = document.getElementById('ut-insights');
    if (!el) return;
    el.style.display = utState.showInsights ? '' : 'none';
    if (!utState.showInsights) return;
    var ana = utState.analytics || {};
    var hotspots = ana.hotspots || [];
    var tags = ana.tagCounts || [];
    var funnel = ana.evolutionFunnel || {};

    var hsHtml = hotspots.length ? hotspots.slice(0, 8).map(function(hp){
      return '<div class="ut-hotspot" data-ut-detail="' + utEsc(hp.sampleId) + '">' +
        '<div class="ut-hotspot-top"><span>' + utEsc(hp.action || hp.category) + '</span><span class="ut-q-badge ' + utQualityClass(hp.avgQuality) + '">Q ' + utEsc(hp.avgQuality) + ' · ' + utEsc(hp.count) + 'x</span></div>' +
        '<div class="ut-hotspot-sub"><span>' + utEsc(hp.source) + '</span><span>Impact ' + utEsc(hp.impactScore) + '</span><span>' + utEsc(hp.suggestedUpgrade) + '</span></div>' +
      '</div>';
    }).join('') : '<div class="empty">' + utEsc(utText('暂无异常或低分聚合热点', 'No friction or failure hotspots yet')) + '</div>';

    var tagHtml = tags.length ? tags.slice(0, 20).map(function(t){
      var cls = (t.origin === 'manual' ? 'is-manual' : 'is-auto') + (utState.tag === t.tag ? ' is-active' : '');
      return '<button type="button" class="ut-tag-pill ' + cls + '" data-ut-filter-tag="' + utEsc(t.tag) + '">' + utEsc(t.tag) + ' <b>' + utEsc(t.count) + '</b></button>';
    }).join('') : '<span class="dim">' + utEsc(utText('暂无标签', 'No tags yet')) + '</span>';

    var funnelKeys = ['new', 'triaged', 'queued', 'applied', 'archived'];
    var fHtml = funnelKeys.map(function(k){
      return '<div class="ut-funnel-step" data-ut-filter-evo="' + utEsc(k) + '"><b>' + utEsc(funnel[k] || 0) + '</b><span>' + utEsc(k) + '</span></div>';
    }).join('');

    el.innerHTML =
      '<div class="ut-insights-grid">' +
        '<div class="ut-panel-box"><div class="ut-panel-head"><span>' + utEsc(utText('自进化升级热点聚类 (按影响分排序)', 'Evolution Hotspots (by Impact)')) + '</span><span class="dim">' + utEsc(hotspots.length) + ' clusters</span></div><div class="ut-hotspot-list">' + hsHtml + '</div></div>' +
        '<div class="ut-panel-box">' +
          '<div class="ut-panel-head"><span>' + utEsc(utText('进化漏斗', 'Evolution Funnel')) + '</span></div>' +
          '<div class="ut-funnel">' + fHtml + '</div>' +
          '<div class="ut-panel-head" style="margin-top:4px"><span>' + utEsc(utText('高频自动/人工标签', 'Top Auto & Manual Tags')) + '</span></div>' +
          '<div class="ut-tag-cloud">' + tagHtml + '</div>' +
        '</div>' +
      '</div>';
  }

  function utRenderTable(){
    var wrap = document.getElementById('ut-table-wrap');
    var pager = document.getElementById('ut-pager');
    var selEl = document.getElementById('ut-sel-count');
    if (selEl) selEl.textContent = String(Object.keys(utState.selectedIds).filter(function(k){ return utState.selectedIds[k]; }).length);
    if (!wrap) return;
    if (utState.loading && !utState.items.length) {
      wrap.innerHTML = '<div class="empty" style="padding:20px">' + utEsc(utText('正在读取自进化日志…', 'Loading usage telemetry…')) + '</div>';
      return;
    }
    if (utState.error) {
      wrap.innerHTML = '<div class="empty" style="padding:20px;color:var(--bad)">' + utEsc(utState.error) + '</div>';
      return;
    }
    if (!utState.items.length) {
      wrap.innerHTML = '<div class="empty" style="padding:20px">' + utEsc(utText('当前筛选条件下暂无使用日志', 'No usage telemetry records match filters')) + '</div>';
      return;
    }

    var rowsHtml = utState.items.map(function(it){
      var checked = utState.selectedIds[it.id] ? ' checked' : '';
      var sigCls = 'ut-sig-' + (it.signalKind || 'normal');
      var tags = (it.manualTags || []).map(function(t){ return '<span class="ut-tag-pill is-manual" data-ut-filter-tag="' + utEsc(t) + '">' + utEsc(t) + '</span>'; })
        .concat((it.autoTags || []).slice(0, 3).map(function(t){ return '<span class="ut-tag-pill is-auto" data-ut-filter-tag="' + utEsc(t) + '">' + utEsc(t) + '</span>'; })).join('');
      return '<tr>' +
        '<td><input type="checkbox" data-ut-sel="' + utEsc(it.id) + '"' + checked + '></td>' +
        '<td class="mono" style="white-space:nowrap">' + utEsc(utShortTs(it.ts)) + '</td>' +
        '<td><span class="ut-q-badge ' + utQualityClass(it.qualityScore) + '">' + utEsc(it.qualityScore) + '</span></td>' +
        '<td><span class="ut-pill ' + sigCls + '">' + utEsc(it.signalKind) + '</span></td>' +
        '<td><div style="font-weight:700">' + utEsc(it.source) + '</div><div class="dim" style="font-size:11px">' + utEsc(it.action || it.category) + '</div></td>' +
        '<td><div style="max-width:340px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap" title="' + utEsc(it.summary) + '">' + utEsc(it.summary) + '</div>' +
            '<div class="ut-tag-cloud" style="margin-top:3px">' + tags + (it.curatorNote ? '<span class="dim" style="font-size:10.5px">[' + utEsc(it.curatorNote) + ']</span>' : '') + '</div></td>' +
        '<td class="mono" style="white-space:nowrap">' + utEsc(utFmtDur(it.durationMs)) + '</td>' +
        '<td><span class="ut-pill">' + utEsc(it.evolutionStatus || 'new') + '</span></td>' +
        '<td><div class="ut-row-actions">' +
          '<button type="button" class="ut-mini-btn ' + (it.pinned ? 'is-on' : '') + '" data-ut-pin="' + utEsc(it.id) + '" data-ut-pinned="' + (it.pinned ? '1' : '0') + '" title="' + utEsc(utText('置顶保护（不参与自动清理）', 'Pin / Protect')) + '">' + utIcon('pin') + '</button>' +
          '<button type="button" class="ut-mini-btn ' + (it.feedback > 0 ? 'is-up' : '') + '" data-ut-fb="' + utEsc(it.id) + '" data-ut-val="1" title="' + utEsc(utText('标记为正向好样本', 'Mark positive')) + '">' + utIcon('up') + '</button>' +
          '<button type="button" class="ut-mini-btn ' + (it.feedback < 0 ? 'is-down' : '') + '" data-ut-fb="' + utEsc(it.id) + '" data-ut-val="-1" title="' + utEsc(utText('标记为待优化负样本', 'Mark negative')) + '">' + utIcon('down') + '</button>' +
          '<button type="button" class="ut-mini-btn" data-ut-curate="' + utEsc(it.id) + '" title="' + utEsc(utText('编辑标签、进化状态与备注', 'Curate tags & status')) + '">' + utIcon('tag') + '</button>' +
          '<button type="button" class="ut-mini-btn" data-ut-detail="' + utEsc(it.id) + '" title="' + utEsc(utText('查看完整上下文详情', 'Inspect detail')) + '">' + utIcon('eye') + '</button>' +
        '</div></td>' +
      '</tr>';
    }).join('');

    wrap.innerHTML =
      '<table class="ut-table"><thead><tr>' +
        '<th><input type="checkbox" id="ut-sel-all" aria-label="Select all"></th>' +
        '<th>' + utEsc(utText('时间', 'Time')) + '</th>' +
        '<th>Q</th>' +
        '<th>' + utEsc(utText('信号', 'Signal')) + '</th>' +
        '<th>' + utEsc(utText('来源 / 动作', 'Source / Action')) + '</th>' +
        '<th>' + utEsc(utText('摘要与自进化标签', 'Summary & Tags')) + '</th>' +
        '<th>' + utEsc(utText('耗时', 'Dur')) + '</th>' +
        '<th>' + utEsc(utText('进化态', 'Evo')) + '</th>' +
        '<th>' + utEsc(utText('操作', 'Actions')) + '</th>' +
      '</tr></thead><tbody>' + rowsHtml + '</tbody></table>';

    var selAll = document.getElementById('ut-sel-all');
    if (selAll) {
      selAll.addEventListener('change', function(){
        utState.items.forEach(function(it){ utState.selectedIds[it.id] = selAll.checked; });
        utRenderTable();
      });
    }

    if (pager) {
      pager.innerHTML =
        '<span>' + utEsc(utText('共 ' + utState.total + ' 条 · 第 ' + utState.page + ' / ' + utState.pages + ' 页', utState.total + ' total · Page ' + utState.page + ' / ' + utState.pages)) + '</span>' +
        '<div style="display:flex;gap:6px">' +
          '<button type="button" class="btn sm" data-ut-page="' + (utState.page - 1) + '"' + (utState.page <= 1 ? ' disabled' : '') + '>' + utEsc(utText('上一页', 'Prev')) + '</button>' +
          '<button type="button" class="btn sm" data-ut-page="' + (utState.page + 1) + '"' + (utState.page >= utState.pages ? ' disabled' : '') + '>' + utEsc(utText('下一页', 'Next')) + '</button>' +
        '</div>';
    }
  }

  function utRenderAll(){
    utSyncSelects();
    utRenderKpis();
    utRenderInsights();
    utRenderTable();
    var meta = document.getElementById('usage-meta');
    if (meta) meta.textContent = 'ASYNC WAL · ' + (utState.queryMs || 0) + 'ms · ' + (utState.total || 0) + ' LOGS';
  }

  function utQuickCurate(id, patch){
    return fetchJson('/_board/api/usage/tag', {
      method: 'POST',
      headers: utHeaders(true),
      body: JSON.stringify(Object.assign({ id: Number(id) }, patch))
    }, 6000).then(function(res){
      if (res && res.ok && res.body && res.body.ok) utLoad(false);
    }).catch(function(){});
  }

  function utShowModal(title, html, onBind){
    var back = document.createElement('div');
    back.className = 'modal-backdrop open';
    back.innerHTML = '<div class="modal" style="max-width:680px;width:92vw"><div class="card-head"><div class="card-title">' + utEsc(title) + '</div><button type="button" class="btn sm" data-ut-mclose>' + utEsc(utText('关闭', 'Close')) + '</button></div><div class="card-body">' + html + '</div></div>';
    document.body.appendChild(back);
    function close(){ if (back.parentNode) back.parentNode.removeChild(back); }
    back.addEventListener('click', function(ev){
      if (ev.target === back || (ev.target.closest && ev.target.closest('[data-ut-mclose]'))) close();
    });
    if (onBind) onBind(back, close);
  }

  function utOpenDetail(id){
    fetchJson('/_board/api/usage/detail?id=' + encodeURIComponent(id), { headers: utHeaders(false) }, 6000).then(function(res){
      if (!res || !res.ok || !res.body || !res.body.ok) return;
      var it = res.body.item;
      utShowModal(utText('日志详情 #' + it.id, 'Usage Log #' + it.id),
        '<div class="ut-modal-pre">' + utEsc(JSON.stringify(it, null, 2)) + '</div>');
    });
  }

  function utOpenCurateModal(id){
    var it = utState.items.find(function(x){ return String(x.id) === String(id); }) || { id: id, manualTags: [], evolutionStatus: 'new', feedback: 0, pinned: false, curatorNote: '' };
    var html =
      '<div class="ut-form-row"><label>' + utEsc(utText('人工标签（逗号分隔，如 golden, eval_benchmark, sft_candidate）', 'Manual tags (comma-separated)')) + '</label><input id="ut-m-tags" value="' + utEsc((it.manualTags || []).join(', ')) + '"></div>' +
      '<div class="ut-form-row"><label>' + utEsc(utText('进化状态', 'Evolution Status')) + '</label><select id="ut-m-evo">' +
        ['new', 'triaged', 'queued', 'applied', 'archived'].map(function(s){ return '<option value="' + s + '"' + (it.evolutionStatus === s ? ' selected' : '') + '>' + s + '</option>'; }).join('') +
      '</select></div>' +
      '<div class="ut-form-row"><label>' + utEsc(utText('人工评价', 'Feedback')) + '</label><select id="ut-m-fb">' +
        '<option value="0"' + (it.feedback === 0 ? ' selected' : '') + '>Neutral (0)</option>' +
        '<option value="1"' + (it.feedback > 0 ? ' selected' : '') + '>Positive (+1)</option>' +
        '<option value="-1"' + (it.feedback < 0 ? ' selected' : '') + '>Negative (-1)</option>' +
      '</select></div>' +
      '<div class="ut-form-row"><label><input type="checkbox" id="ut-m-pin"' + (it.pinned ? ' checked' : '') + ' style="width:auto;margin-right:6px">' + utEsc(utText('置顶保护（永不自动清理）', 'Pin & protect from pruning')) + '</label></div>' +
      '<div class="ut-form-row"><label>' + utEsc(utText('优化备注 / 升级建议', 'Curator Note')) + '</label><textarea id="ut-m-note" rows="3">' + utEsc(it.curatorNote || '') + '</textarea></div>' +
      '<div style="display:flex;justify-content:flex-end;gap:8px"><button type="button" class="btn primary" id="ut-m-save">' + utEsc(utText('保存标记', 'Save')) + '</button></div>';
    utShowModal(utText('标记进化日志 #' + it.id, 'Curate Log #' + it.id), html, function(back, close){
      back.querySelector('#ut-m-save').addEventListener('click', function(){
        var tags = (back.querySelector('#ut-m-tags').value || '').split(',').map(function(x){ return x.trim(); }).filter(Boolean);
        utQuickCurate(it.id, {
          manualTags: tags,
          evolutionStatus: back.querySelector('#ut-m-evo').value,
          feedback: Number(back.querySelector('#ut-m-fb').value || 0),
          pinned: !!back.querySelector('#ut-m-pin').checked,
          curatorNote: back.querySelector('#ut-m-note').value || ''
        }).then(close);
      });
    });
  }

  function utOpenBatchModal(){
    var ids = Object.keys(utState.selectedIds).filter(function(k){ return utState.selectedIds[k]; }).map(Number);
    if (!ids.length) return;
    var html =
      '<div class="ut-form-row"><label>' + utEsc(utText('追加标签（逗号分隔）', 'Add tags (comma-separated)')) + '</label><input id="ut-b-tags" placeholder="eval_benchmark, sft_candidate"></div>' +
      '<div class="ut-form-row"><label>' + utEsc(utText('进化状态', 'Evolution Status')) + '</label><select id="ut-b-evo"><option value="">-- ' + utEsc(utText('不修改', 'Unchanged')) + ' --</option><option value="triaged">triaged</option><option value="queued">queued</option><option value="applied">applied</option><option value="archived">archived</option></select></div>' +
      '<div class="ut-form-row"><label><input type="checkbox" id="ut-b-pin" style="width:auto;margin-right:6px">' + utEsc(utText('同时置顶保护', 'Pin selected')) + '</label></div>' +
      '<div style="display:flex;justify-content:flex-end"><button type="button" class="btn primary" id="ut-b-save">' + utEsc(utText('批量应用到 ' + ids.length + ' 条', 'Apply to ' + ids.length + ' items')) + '</button></div>';
    utShowModal(utText('批量标记 (' + ids.length + ' 条)', 'Batch Curate (' + ids.length + ')'), html, function(back, close){
      back.querySelector('#ut-b-save').addEventListener('click', function(){
        var payload = { ids: ids };
        var tags = (back.querySelector('#ut-b-tags').value || '').split(',').map(function(x){ return x.trim(); }).filter(Boolean);
        if (tags.length) payload.addTags = tags;
        var evo = back.querySelector('#ut-b-evo').value;
        if (evo) payload.evolutionStatus = evo;
        if (back.querySelector('#ut-b-pin').checked) payload.pinned = true;
        fetchJson('/_board/api/usage/batch-tag', { method: 'POST', headers: utHeaders(true), body: JSON.stringify(payload) }, 8000)
          .then(function(){ utState.selectedIds = {}; utLoad(false); close(); });
      });
    });
  }

  function utExportDataset(){
    var fmtEl = document.getElementById('ut-export-fmt');
    var fmt = fmtEl ? fmtEl.value : 'jsonl';
    fetchJson('/_board/api/usage/export?' + utBuildQs('format=' + encodeURIComponent(fmt)), { headers: utHeaders(false) }, 12000)
      .then(function(res){
        if (!res || !res.ok || !res.body || !res.body.ok) return;
        var b = res.body;
        var blob = new Blob([b.content || ''], { type: b.mime || 'text/plain;charset=utf-8' });
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = b.filename || ('usage-export-' + fmt + '.txt');
        document.body.appendChild(a);
        a.click();
        a.remove();
        setTimeout(function(){ try { URL.revokeObjectURL(url); } catch (e) {} }, 10000);
      });
  }

  function utOpenPruneModal(){
    fetchJson('/_board/api/usage/prune', { method: 'POST', headers: utHeaders(true), body: JSON.stringify({ retentionDays: 30, dryRun: true }) }, 6000)
      .then(function(res){
        var b = (res && res.body) || {};
        var html =
          '<p>' + utEsc(utText('仅清理超过 30 天且未置顶、未打人工标签、未评价的噪声日志。', 'Only unpinned, uncurated noise older than 30 days will be deleted.')) + '</p>' +
          '<div class="ut-modal-pre">' + utEsc(JSON.stringify(b, null, 2)) + '</div>' +
          '<div style="display:flex;justify-content:flex-end;margin-top:10px"><button type="button" class="btn primary" id="ut-p-go">' + utEsc(utText('确认安全清理', 'Confirm Safe Prune')) + '</button></div>';
        utShowModal(utText('安全清理预演', 'Safe Prune Preview'), html, function(back, close){
          back.querySelector('#ut-p-go').addEventListener('click', function(){
            fetchJson('/_board/api/usage/prune', { method: 'POST', headers: utHeaders(true), body: JSON.stringify({ retentionDays: 30, dryRun: false }) }, 6000)
              .then(function(){ utLoad(true); close(); });
          });
        });
      });
  }

  document.addEventListener('click', function(ev){
    var t = ev.target;
    if (!t || !t.closest) return;
    var pg = t.closest('[data-ut-page]');
    if (pg) { var np = Number(pg.getAttribute('data-ut-page') || 1); if (np >= 1) { utState.page = np; utLoad(false); } return; }
    var pin = t.closest('[data-ut-pin]');
    if (pin) { utQuickCurate(pin.getAttribute('data-ut-pin'), { pinned: pin.getAttribute('data-ut-pinned') !== '1' }); return; }
    var fb = t.closest('[data-ut-fb]');
    if (fb) { utQuickCurate(fb.getAttribute('data-ut-fb'), { feedback: Number(fb.getAttribute('data-ut-val') || 0) }); return; }
    var cur = t.closest('[data-ut-curate]');
    if (cur) { utOpenCurateModal(cur.getAttribute('data-ut-curate')); return; }
    var det = t.closest('[data-ut-detail]');
    if (det) { utOpenDetail(det.getAttribute('data-ut-detail')); return; }
    var ftag = t.closest('[data-ut-filter-tag]');
    if (ftag) { var tg = ftag.getAttribute('data-ut-filter-tag'); utState.tag = (utState.tag === tg ? 'all' : tg); utLoad(true); return; }
    var fevo = t.closest('[data-ut-filter-evo]');
    if (fevo) { var evs = fevo.getAttribute('data-ut-filter-evo'); utState.evolutionStatus = (utState.evolutionStatus === evs ? 'all' : evs); utLoad(true); return; }
    var sel = t.closest('[data-ut-sel]');
    if (sel) { utState.selectedIds[sel.getAttribute('data-ut-sel')] = !!sel.checked; var cEl = document.getElementById('ut-sel-count'); if (cEl) cEl.textContent = String(Object.keys(utState.selectedIds).filter(function(k){ return utState.selectedIds[k]; }).length); return; }
    if (t.closest('#view-ops [data-subtab="usage"]')) { setTimeout(function(){ utLoad(false); }, 40); }
  });

  window.addEventListener('cockpit:viewchange', function(ev){
    var v = ev && ev.detail && ev.detail.view;
    window.utTrackUi('view_' + (v || 'unknown'), { category: 'navigation', summary: 'Switch cockpit view -> ' + (v || 'unknown') });
    if (v === 'ops' && utIsVisible()) utLoad(false);
  });

  window.addEventListener('visibilitychange', function(){
    if (document.visibilityState === 'hidden') utFlushBeacons();
  });

  utState.beaconTimer = setInterval(utFlushBeacons, 8000);
  setTimeout(function(){ utEnsureShell(); }, 700);
})();
