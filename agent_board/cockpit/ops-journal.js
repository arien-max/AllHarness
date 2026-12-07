/* AllHarness Persistent SQLite WAL Operation & Audit Journal (#view-ops -> #oplog) */
(function(){
  'use strict';
  if (typeof window === 'undefined' || window.__opsJournalLoaded) return;
  window.__opsJournalLoaded = true;

  var ojState = {
    mounted: false,
    reqSeq: 0,
    page: 1,
    pageSize: 15,
    total: 0,
    pages: 1,
    queryMs: 0,
    source: 'all',
    level: 'all',
    project: 'all',
    q: '',
    live: true,
    loading: false,
    error: '',
    items: [],
    stats: { allCount: 0, todayCount: 0, okCount: 0, warnCount: 0, errCount: 0, deployCount: 0 },
    facets: { projects: [], sources: [], actors: [] },
    detailCache: {},
    debounceTimer: null,
    pollTimer: null
  };

  function ojText(zh, en){
    if (typeof state !== 'undefined' && state.lang === 'en') return en;
    if (typeof state !== 'undefined' && state.lang === 'both') return zh + ' / ' + en;
    return zh;
  }

  function ojEsc(s){
    return typeof esc === 'function' ? esc(s) : String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function ojHeaders(json){
    var h = typeof headers === 'function' ? Object.assign({}, headers()) : {};
    if (json) h['Content-Type'] = 'application/json';
    return h;
  }

  function ojIcon(name){
    var map = {
      search: '<circle cx="8" cy="8" r="5.2"/><path d="m12 12 3.5 3.5"/>',
      refresh: '<path d="M14.5 5.5A5.8 5.8 0 1 0 15.2 9.5"/><path d="M14.8 3.2v3h-3"/>',
      pulse: '<path d="M2.2 9h3l2-4.6 3.2 9.2 2.1-4.6h3.3"/>',
      eye: '<path d="M1.8 9s2.7-4.8 7.2-4.8S16.2 9 16.2 9s-2.7 4.8-7.2 4.8S1.8 9 1.8 9z"/><circle cx="9" cy="9" r="2.1"/>',
      copy: '<rect x="6" y="6" width="8.5" height="9" rx="1.6"/><path d="M4.5 11.5H4A1.5 1.5 0 0 1 2.5 10V4A1.5 1.5 0 0 1 4 2.5h6A1.5 1.5 0 0 1 11.5 4v.5"/>'
    };
    return '<svg viewBox="0 0 18 18" aria-hidden="true" focusable="false">' + (map[name] || '') + '</svg>';
  }

  function ojSourceLabel(src){
    var s = String(src || 'console').toLowerCase();
    var map = {
      console: ojText('控制台', 'CONSOLE'),
      deploy: ojText('发布流水线', 'DEPLOY'),
      lifecycle: ojText('服务启停', 'SERVICE'),
      mcp: ojText('MCP远程', 'MCP'),
      board: ojText('任务审计', 'BOARD'),
      security: ojText('安全防线', 'SECURITY')
    };
    return map[s] || s.toUpperCase();
  }

  function ojFmtDur(ms){
    var n = Number(ms || 0);
    if (!n || n <= 0) return '';
    return n < 1000 ? (Math.round(n) + 'ms') : ((n / 1000).toFixed(1) + 's');
  }

  function ojShortTs(ts){
    var s = String(ts || '').trim();
    if (s.length >= 19) return s.slice(5);
    return s || '--';
  }

  function ojIsOpsLogVisible(){
    var v = document.getElementById('view-ops');
    if (!v || !v.classList.contains('active')) return false;
    var sub = v.querySelector('[data-subview="oplog"]');
    return !!(sub && sub.classList.contains('active'));
  }

  function ojEnsureShell(){
    var host = document.getElementById('oplog');
    if (!host) return null;
    var shell = host.querySelector('.oj-shell');
    if (ojState.mounted && shell) {
      var child = host.firstChild;
      while (child) {
        var next = child.nextSibling;
        if (child !== shell) host.removeChild(child);
        child = next;
      }
      return host;
    }
    host.classList.add('oj-mounted');
    host.innerHTML =
      '<div class="oj-shell">' +
        '<div class="oj-kpi-grid" id="oj-kpis"></div>' +
        '<div class="oj-toolbar">' +
          '<div class="oj-filters">' +
            '<select id="oj-flt-source" aria-label="' + ojEsc(ojText('来源筛选', 'Filter by source')) + '">' +
              '<option value="all">' + ojEsc(ojText('全部来源', 'All Sources')) + '</option>' +
              '<option value="console">' + ojEsc(ojText('控制台操作', 'Console Ops')) + '</option>' +
              '<option value="deploy">' + ojEsc(ojText('发布流水线', 'Deploy Pipeline')) + '</option>' +
              '<option value="lifecycle">' + ojEsc(ojText('服务启停', 'Service Lifecycle')) + '</option>' +
              '<option value="mcp">' + ojEsc(ojText('MCP 远程开发', 'MCP Remote Dev')) + '</option>' +
              '<option value="board">' + ojEsc(ojText('任务板审计', 'Board Audit')) + '</option>' +
            '</select>' +
            '<select id="oj-flt-level" aria-label="' + ojEsc(ojText('状态级别筛选', 'Filter by level')) + '">' +
              '<option value="all">' + ojEsc(ojText('全部状态', 'All Levels')) + '</option>' +
              '<option value="ok">' + ojEsc(ojText('成功 (OK)', 'Success (OK)')) + '</option>' +
              '<option value="warn">' + ojEsc(ojText('告警 (WARN)', 'Warning (WARN)')) + '</option>' +
              '<option value="err">' + ojEsc(ojText('异常 (ERR)', 'Error (ERR)')) + '</option>' +
            '</select>' +
            '<select id="oj-flt-project" aria-label="' + ojEsc(ojText('项目筛选', 'Filter by project')) + '">' +
              '<option value="all">' + ojEsc(ojText('全部项目', 'All Projects')) + '</option>' +
            '</select>' +
            '<div class="oj-search-wrap">' +
              ojIcon('search') +
              '<input id="oj-flt-q" type="search" autocomplete="off" placeholder="' + ojEsc(ojText('搜索摘要、执行方、动作、项目…', 'Search summary, actor, action, project…')) + '">' +
            '</div>' +
          '</div>' +
          '<div class="oj-tools-right">' +
            '<select id="oj-flt-size" class="oj-size-sel" title="' + ojEsc(ojText('每页条数', 'Rows per page')) + '">' +
              '<option value="15" selected>15 / P</option>' +
              '<option value="30">30 / P</option>' +
              '<option value="50">50 / P</option>' +
              '<option value="100">100 / P</option>' +
            '</select>' +
            '<button type="button" class="oj-icon-btn is-active" id="oj-live-btn" title="' + ojEsc(ojText('实时自动同步历史记录', 'Live auto-sync')) + '" aria-label="Live sync">' + ojIcon('pulse') + '</button>' +
            '<button type="button" class="oj-icon-btn" id="oj-refresh-btn" title="' + ojEsc(ojText('立即同步并刷新日志', 'Sync & refresh logs')) + '" aria-label="Refresh">' + ojIcon('refresh') + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="oj-table-wrap" id="oj-body"></div>' +
        '<div class="oj-pager-bar" id="oj-pager"></div>' +
      '</div>';
    ojState.mounted = true;

    var srcEl = document.getElementById('oj-flt-source');
    var lvlEl = document.getElementById('oj-flt-level');
    var prjEl = document.getElementById('oj-flt-project');
    var szEl = document.getElementById('oj-flt-size');
    var qEl = document.getElementById('oj-flt-q');
    var liveBtn = document.getElementById('oj-live-btn');
    var refBtn = document.getElementById('oj-refresh-btn');

    if (srcEl) srcEl.addEventListener('change', function(){ ojState.source = srcEl.value || 'all'; ojLoad(true, false); });
    if (lvlEl) lvlEl.addEventListener('change', function(){ ojState.level = lvlEl.value || 'all'; ojLoad(true, false); });
    if (prjEl) prjEl.addEventListener('change', function(){ ojState.project = prjEl.value || 'all'; ojLoad(true, false); });
    if (szEl) szEl.addEventListener('change', function(){ ojState.pageSize = Number(szEl.value || 15) || 15; ojLoad(true, false); });
    if (qEl) {
      qEl.addEventListener('input', function(){
        ojState.q = (qEl.value || '').trim();
        if (ojState.debounceTimer) clearTimeout(ojState.debounceTimer);
        ojState.debounceTimer = setTimeout(function(){ ojLoad(true, false); }, 240);
      });
    }
    if (liveBtn) {
      liveBtn.addEventListener('click', function(){
        ojState.live = !ojState.live;
        liveBtn.classList.toggle('is-active', ojState.live);
      });
    }
    if (refBtn) {
      refBtn.addEventListener('click', function(){ ojLoad(false, true); });
    }
    return host;
  }

  function ojSyncProjectSelect(){
    var prjEl = document.getElementById('oj-flt-project');
    if (!prjEl) return;
    var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
    var locked = !!(typeof gpIsLocked === 'function' && gpIsLocked() && gp);
    if (locked) ojState.project = gp;
    var known = (ojState.facets && ojState.facets.projects) ? ojState.facets.projects.slice() : [];
    var hpItems = (typeof state !== 'undefined' && state && state.hubProjects && state.hubProjects.items) || [];
    hpItems.forEach(function(p){ if (p && p.key && known.indexOf(p.key) < 0) known.push(p.key); });
    if (gp && known.indexOf(gp) < 0) known.push(gp);
    known.sort();

    var html = '<option value="all">' + ojEsc(ojText('全部项目', 'All Projects')) + '</option>' +
      known.map(function(k){
        return '<option value="' + ojEsc(k) + '"' + (ojState.project === k ? ' selected' : '') + '>' + ojEsc(k) + '</option>';
      }).join('');
    if (prjEl.innerHTML !== html) prjEl.innerHTML = html;
    prjEl.value = ojState.project || 'all';
    prjEl.disabled = locked;
    if (typeof window.uiSelectSync === 'function') window.uiSelectSync(prjEl);
  }

  function ojUpdateCardMeta(){
    var host = document.getElementById('oplog');
    if (!host) return;
    var card = host.closest ? host.closest('.card') : null;
    var meta = card ? card.querySelector('.card-meta') : null;
    if (!meta) return;
    meta.textContent = 'SQLITE WAL · ' + (ojState.queryMs || 0) + 'ms · ' + (ojState.stats.allCount || ojState.total || 0) + ' LOGS';
  }

  function ojRender(){
    if (!ojEnsureShell()) return;
    ojSyncProjectSelect();
    ojUpdateCardMeta();

    var refBtn = document.getElementById('oj-refresh-btn');
    if (refBtn) refBtn.classList.toggle('is-loading', !!ojState.loading);

    var st = ojState.stats || {};
    var issueCnt = Number(st.warnCount || 0) + Number(st.errCount || 0);
    var kpiEl = document.getElementById('oj-kpis');
    if (kpiEl) {
      kpiEl.innerHTML =
        '<div class="oj-kpi">' +
          '<div class="oj-kpi-top"><span class="oj-kpi-label">' + ojEsc(ojText('持久化总记录', 'Persisted Records')) + '</span><span class="oj-kpi-tag">SQLITE WAL</span></div>' +
          '<div class="oj-kpi-val">' + Number(st.allCount || 0) + '</div>' +
        '</div>' +
        '<div class="oj-kpi">' +
          '<div class="oj-kpi-top"><span class="oj-kpi-label">' + ojEsc(ojText('24h 新增审计', 'Last 24h Events')) + '</span><span class="oj-kpi-tag is-ok">OK ' + Number(st.okCount || 0) + '</span></div>' +
          '<div class="oj-kpi-val">' + Number(st.todayCount || 0) + '</div>' +
        '</div>' +
        '<div class="oj-kpi">' +
          '<div class="oj-kpi-top"><span class="oj-kpi-label">' + ojEsc(ojText('发布与服务启停', 'Deploy & Lifecycle')) + '</span><span class="oj-kpi-tag">' + ojEsc(ojText('流水线', 'PIPELINE')) + '</span></div>' +
          '<div class="oj-kpi-val">' + Number(st.deployCount || 0) + '</div>' +
        '</div>' +
        '<div class="oj-kpi">' +
          '<div class="oj-kpi-top"><span class="oj-kpi-label">' + ojEsc(ojText('告警与异常拦截', 'Warnings & Errors')) + '</span><span class="oj-kpi-tag ' + (Number(st.errCount || 0) > 0 ? 'is-err' : (issueCnt > 0 ? 'is-warn' : 'is-ok')) + '">ERR ' + Number(st.errCount || 0) + '</span></div>' +
          '<div class="oj-kpi-val">' + issueCnt + '</div>' +
        '</div>';
    }

    var bodyEl = document.getElementById('oj-body');
    if (bodyEl) {
      bodyEl.classList.toggle('is-loading', !!ojState.loading);
      if (ojState.error && !ojState.items.length) {
        bodyEl.innerHTML = '<div class="empty" style="margin:12px">' + ojEsc(ojState.error) + '</div>';
      } else if (!ojState.items.length) {
        bodyEl.innerHTML = '<div class="empty" style="margin:12px">' + ojEsc(ojState.loading ? ojText('正在读取 SQLite 历史操作日志…', 'Loading persisted operation logs…') : ojText('当前筛选条件下暂无操作审计记录', 'No operation logs match current filters')) + '</div>';
      } else {
        var rowsHtml = ojState.items.map(function(row){
          var lvl = String(row.level || 'ok').toLowerCase();
          var lvlLabel = lvl === 'err' ? 'ERR' : (lvl === 'warn' ? 'WARN' : 'OK');
          var badge = typeof harnessBadgeHtml === 'function'
            ? harnessBadgeHtml(row.harness || row.source || 'console', { compact: true, iconOnly: true, title: row.harness || row.source })
            : '';
          var refHtml = '';
          if (row.runId) refHtml = '<span class="oj-ref-pill">RUN #' + ojEsc(row.runId) + '</span>';
          else if (row.taskId) refHtml = '<span class="oj-ref-pill">#' + ojEsc(row.taskId) + '</span>';
          var projHtml = row.project ? ('<span class="oj-proj-pill" title="' + ojEsc(row.project) + '">' + ojEsc(row.project) + '</span>') : '<span class="dim mono" style="font-size:11px">--</span>';
          var durTxt = ojFmtDur(row.durationMs);
          return '<tr data-oj-row="' + Number(row.id) + '">' +
            '<td><span class="oj-ts" title="' + ojEsc(row.ts) + '">' + ojEsc(ojShortTs(row.ts)) + '</span></td>' +
            '<td><span class="oj-lvl-pill is-' + ojEsc(lvl) + '">' + lvlLabel + '</span></td>' +
            '<td><div class="oj-actor-cell"><span class="oj-src-tag src-' + ojEsc(row.source) + '">' + ojEsc(ojSourceLabel(row.source)) + '</span>' + badge + '<span class="oj-actor-name" title="' + ojEsc(row.actor) + '">' + ojEsc(row.actor || 'system') + '</span></div></td>' +
            '<td><div class="oj-proj-cell">' + projHtml + refHtml + '</div></td>' +
            '<td title="' + ojEsc(row.summary) + '"><span class="oj-summary-text">' + ojEsc(row.summary) + '</span></td>' +
            '<td class="is-right"><div class="oj-row-right">' + (durTxt ? '<span class="oj-dur">' + ojEsc(durTxt) + '</span>' : '') + '<button type="button" class="oj-detail-btn" data-oj-detail="' + Number(row.id) + '" title="' + ojEsc(ojText('查看完整审计载荷', 'Inspect audit detail')) + '">' + ojIcon('eye') + '</button></div></td>' +
          '</tr>';
        }).join('');

        bodyEl.innerHTML =
          '<table class="oj-table">' +
            '<colgroup><col class="col-ts"><col class="col-lvl"><col class="col-actor"><col class="col-proj"><col class="col-sum"><col class="col-act"></colgroup>' +
            '<thead><tr>' +
              '<th>' + ojEsc(ojText('时间', 'Timestamp')) + '</th>' +
              '<th>' + ojEsc(ojText('级别', 'Level')) + '</th>' +
              '<th>' + ojEsc(ojText('来源 / 执行方', 'Source / Actor')) + '</th>' +
              '<th>' + ojEsc(ojText('项目 / 关联', 'Project / Ref')) + '</th>' +
              '<th>' + ojEsc(ojText('操作审计摘要', 'Operation Summary')) + '</th>' +
              '<th class="is-right">' + ojEsc(ojText('耗时 / 详情', 'Detail')) + '</th>' +
            '</tr></thead>' +
            '<tbody>' + rowsHtml + '</tbody>' +
          '</table>';
      }
    }

    var pagerEl = document.getElementById('oj-pager');
    if (pagerEl) {
      var cur = Math.max(1, Number(ojState.page || 1));
      var totPages = Math.max(1, Number(ojState.pages || 1));
      var pNums = [];
      pNums.push(1);
      for (var i = Math.max(2, cur - 2); i <= Math.min(totPages - 1, cur + 2); i++) pNums.push(i);
      if (totPages > 1) pNums.push(totPages);

      var numBtns = '';
      var prev = 0;
      pNums.forEach(function(p){
        if (prev && p - prev > 1) numBtns += '<span class="dim mono" style="padding:0 4px">…</span>';
        numBtns += '<button type="button" class="oj-page-btn' + (p === cur ? ' is-current' : '') + '" data-oj-page="' + p + '">' + p + '</button>';
        prev = p;
      });

      var jumpHtml = totPages > 1
        ? '<span class="oj-page-jump-wrap">' +
            '<input type="number" class="oj-page-jump" id="oj-page-jump" min="1" max="' + totPages + '" value="' + cur + '" aria-label="' + ojEsc(ojText('跳转页码', 'Jump to page')) + '">' +
            '<button type="button" class="oj-page-btn" data-oj-jump="1">' + ojEsc(ojText('跳转', 'Go')) + '</button>' +
          '</span>'
        : '';

      pagerEl.innerHTML =
        '<div class="oj-pager-info">' +
          ojEsc(ojText(
            '第 ' + cur + ' / ' + totPages + ' 页 · 共 ' + Number(ojState.total || 0) + ' 条历史记录 · SQLite ' + (ojState.queryMs || 0) + 'ms',
            'Page ' + cur + ' / ' + totPages + ' · ' + Number(ojState.total || 0) + ' records · SQLite ' + (ojState.queryMs || 0) + 'ms'
          )) +
        '</div>' +
        '<div class="oj-pager-btns">' +
          '<button type="button" class="oj-page-btn" data-oj-page="' + Math.max(1, cur - 1) + '"' + (cur <= 1 ? ' disabled' : '') + '>' + ojEsc(ojText('上一页', 'Prev')) + '</button>' +
          numBtns +
          '<button type="button" class="oj-page-btn" data-oj-page="' + Math.min(totPages, cur + 1) + '"' + (cur >= totPages ? ' disabled' : '') + '>' + ojEsc(ojText('下一页', 'Next')) + '</button>' +
          jumpHtml +
        '</div>';
    }
  }

  function ojLoad(resetPage, forceSync){
    if (resetPage) ojState.page = 1;
    var seq = ++ojState.reqSeq;
    var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
    if (gp && typeof gpIsLocked === 'function' && gpIsLocked()) {
      ojState.project = gp;
    }
    ojState.loading = true;
    ojRender();

    var qs = [
      'page=' + encodeURIComponent(ojState.page),
      'pageSize=' + encodeURIComponent(ojState.pageSize),
      'source=' + encodeURIComponent(ojState.source || 'all'),
      'level=' + encodeURIComponent(ojState.level || 'all'),
      'project=' + encodeURIComponent(ojState.project || 'all')
    ];
    if (ojState.q) qs.push('q=' + encodeURIComponent(ojState.q));
    if (forceSync) qs.push('sync=1');

    return fetchJson('/_board/api/ops-logs?' + qs.join('&'), { headers: ojHeaders(false) }, 8000)
      .then(function(res){
        if (seq !== ojState.reqSeq) return;
        ojState.loading = false;
        if (res && res.ok && res.body && res.body.ok) {
          var b = res.body;
          ojState.items = b.items || [];
          ojState.total = Number(b.total || 0);
          ojState.page = Number(b.page || 1);
          ojState.pages = Math.max(1, Number(b.pages || 1));
          ojState.queryMs = Number(b.queryMs || 0);
          ojState.stats = b.stats || ojState.stats;
          ojState.facets = b.facets || ojState.facets;
          ojState.error = '';
        } else {
          ojState.error = (res && res.body && res.body.error) || ('HTTP ' + ((res && res.status) || 'err'));
        }
        ojRender();
      })
      .catch(function(err){
        if (seq !== ojState.reqSeq) return;
        ojState.loading = false;
        ojState.error = (err && err.message) || 'network error';
        ojRender();
      });
  }

  function ojOpenDetail(id){
    var lid = Number(id || 0);
    if (!lid) return;
    function showModal(item){
      var root = document.getElementById('modal-root');
      if (!root || !item) return;
      var jsonStr = JSON.stringify(item.detail || {}, null, 2);
      root.innerHTML =
        '<div class="modal" style="max-width:660px;width:94vw">' +
          '<div class="folder-head">' +
            '<div class="folder-title">' + ojEsc(ojText('操作审计详情 #' + item.id, 'Audit Log Detail #' + item.id)) + '</div>' +
            '<div style="display:flex;gap:6px;align-items:center">' +
              '<button class="btn sm" type="button" id="oj-copy-detail">' + ojEsc(ojText('复制 JSON', 'Copy JSON')) + '</button>' +
              '<button class="btn sm" type="button" data-zoom-close>' + ojEsc(ojText('关闭', 'Close')) + '</button>' +
            '</div>' +
          '</div>' +
          '<div class="oj-modal-meta">' +
            '<div class="oj-meta-item"><small>' + ojEsc(ojText('发生时间', 'Timestamp')) + '</small><b>' + ojEsc(item.ts) + '</b></div>' +
            '<div class="oj-meta-item"><small>' + ojEsc(ojText('来源 / 级别', 'Source / Level')) + '</small><b>' + ojEsc(ojSourceLabel(item.source) + ' · ' + String(item.level || 'ok').toUpperCase()) + '</b></div>' +
            '<div class="oj-meta-item"><small>' + ojEsc(ojText('执行身份', 'Actor')) + '</small><b>' + ojEsc((item.actor || '--') + (item.harness ? ' (' + item.harness + ')' : '')) + '</b></div>' +
            '<div class="oj-meta-item"><small>' + ojEsc(ojText('项目 / 关联', 'Project / Ref')) + '</small><b>' + ojEsc((item.project || '--') + (item.runId ? ' · RUN #' + item.runId : '') + (item.taskId ? ' · #' + item.taskId : '')) + '</b></div>' +
          '</div>' +
          '<div style="font-weight:600;font-size:13px;color:var(--ink);margin-bottom:6px">' + ojEsc(item.summary) + '</div>' +
          '<pre class="oj-json-box">' + ojEsc(jsonStr) + '</pre>' +
        '</div>';
      root.classList.add('open');
      var cpBtn = document.getElementById('oj-copy-detail');
      if (cpBtn) {
        cpBtn.addEventListener('click', function(){
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(JSON.stringify(item, null, 2)).then(function(){
              if (typeof toast === 'function') toast(ojText('已复制审计记录 JSON', 'Copied audit JSON'), false);
            });
          }
        });
      }
    }
    if (ojState.detailCache[lid]) {
      showModal(ojState.detailCache[lid]);
      return;
    }
    fetchJson('/_board/api/ops-logs/detail?id=' + encodeURIComponent(lid), { headers: ojHeaders(false) }, 6000)
      .then(function(res){
        if (res && res.ok && res.body && res.body.ok && res.body.item) {
          ojState.detailCache[lid] = res.body.item;
          showModal(res.body.item);
        }
      });
  }

  // Upgrade global & outer-IIFE logOp to persist every UI operation into SQLite WAL without prepending raw lines to #oplog
  var _origLogOp = typeof logOp === 'function' ? logOp : (typeof window.logOp === 'function' ? window.logOp : null);
  function ojLogOp(msg, bad, meta){
    var text = String(msg == null ? '' : msg).trim();
    if (typeof toast === 'function' && text) {
      toast(text, !!bad);
    }
    if (!text) return;
    var extra = (meta && typeof meta === 'object') ? meta : {};
    var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
    var payload = {
      source: extra.source || 'console',
      category: extra.category || 'ui',
      level: extra.level || (bad ? 'err' : 'ok'),
      bad: !!bad,
      action: extra.action || 'console_op',
      project: extra.project || gp || '',
      actor: typeof operator === 'function' ? operator() : 'gateway-operator',
      harness: 'console',
      taskId: extra.taskId || null,
      runId: extra.runId || null,
      summary: text,
      detail: extra.detail || null
    };
    fetchJson('/_board/api/ops-logs/record', {
      method: 'POST',
      headers: ojHeaders(true),
      body: JSON.stringify(payload)
    }, 5000).then(function(){
      if (ojState.live && ojState.page === 1 && ojIsOpsLogVisible()) {
        ojLoad(false, false);
      }
    }).catch(function(){});
  }
  window.__ojRecordLogOp = ojLogOp;
  window.logOp = ojLogOp;
  try {
    if (typeof logOp === 'function') logOp = ojLogOp;
  } catch (_e) {}

  function ojJumpToInputPage(){
    var inp = document.getElementById('oj-page-jump');
    if (!inp) return;
    var totPages = Math.max(1, Number(ojState.pages || 1));
    var target = Math.min(totPages, Math.max(1, Math.floor(Number(inp.value) || 1)));
    inp.value = String(target);
    if (target !== ojState.page) {
      ojState.page = target;
      ojLoad(false, false);
    }
  }

  document.addEventListener('click', function(ev){
    var t = ev.target;
    if (!t || !t.closest) return;
    var jumpBtn = t.closest('[data-oj-jump]');
    if (jumpBtn) {
      ev.preventDefault();
      ojJumpToInputPage();
      return;
    }
    var pgBtn = t.closest('[data-oj-page]');
    if (pgBtn) {
      ev.preventDefault();
      var nextP = Number(pgBtn.getAttribute('data-oj-page') || 1);
      if (nextP > 0 && nextP !== ojState.page) {
        ojState.page = nextP;
        ojLoad(false, false);
      }
      return;
    }
    var detBtn = t.closest('[data-oj-detail]');
    if (detBtn) {
      ev.preventDefault(); ev.stopPropagation();
      ojOpenDetail(detBtn.getAttribute('data-oj-detail'));
      return;
    }
    var rowEl = t.closest('[data-oj-row]');
    if (rowEl) {
      ev.preventDefault();
      ojOpenDetail(rowEl.getAttribute('data-oj-row'));
      return;
    }
    var subBtn = t.closest('#view-ops [data-subtab="oplog"]');
    if (subBtn) {
      setTimeout(function(){ ojLoad(false, true); }, 40);
    }
  });

  document.addEventListener('keydown', function(ev){
    if (ev.key === 'Enter' && ev.target && ev.target.id === 'oj-page-jump') {
      ev.preventDefault();
      ojJumpToInputPage();
    }
  });

  window.addEventListener('cockpit:viewchange', function(ev){
    var v = ev && ev.detail && ev.detail.view;
    if (v === 'ops') ojLoad(false, true);
  });

  window.addEventListener('cockpit:projectchange', function(ev){
    var gp = (ev && ev.detail && ev.detail.project) || '';
    ojState.project = gp || 'all';
    if (ojState.mounted) ojLoad(true, false);
  });

  ojEnsureShell();
  setTimeout(function(){
    ojEnsureShell();
    ojLoad(true, true);
  }, ojIsOpsLogVisible() ? 40 : 650);

  ojState.pollTimer = setInterval(function(){
    if (document.hidden || !ojState.live) return;
    if (ojIsOpsLogVisible() && ojState.page === 1) {
      ojLoad(false, false);
    }
  }, 8000);
})();
