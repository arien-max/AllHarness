/* AllHarness Universal Managed Deploy Pipeline UI
 * Unified under Ops & Adapters (#view-ops -> Deploy Pipeline), with contextual
 * actions in Project Registry (#hub-projects) and Task Workbench (#wb-body).
 */
(function(){
  if (typeof window === 'undefined' || window.__managedDeployLoaded) return;
  window.__managedDeployLoaded = true;

  var AUTO_CFG_KEY = 'allharness.md.autoConfigAfterImport';
  var mdState = {
    profiles: [],
    byKey: {},
    runtimeByKey: {},
    runtimeLoading: false,
    actionBusy: {},
    activeTab: 'primary', // 'primary' or '<projectKey>'
    detailByKey: {},
    histByKey: {},
    preflightByKey: {},
    loading: false,
    pollTimer: null
  };

  function mdIcon(name){
    var p = {
      external: '<path d="M10.5 3.5h4v4"/><path d="M8 10 14.5 3.5"/><path d="M13 10.5v3a1.5 1.5 0 0 1-1.5 1.5h-7A1.5 1.5 0 0 1 3 13.5v-7A1.5 1.5 0 0 1 4.5 5h3"/>',
      play: '<path d="M6.2 4.3v9.4l7.6-4.7z"/>',
      stop: '<rect x="5" y="5" width="8" height="8" rx="1.4"/>',
      restart: '<path d="M14.5 6A5.8 5.8 0 1 0 15 10.2"/><path d="M14.8 3.2v3.2h-3.2"/>',
      rocket: '<path d="M9 2.5c2.7 1.1 4.3 3.7 4.3 6.8l-2 2H6.7l-2-2C4.7 6.2 6.3 3.6 9 2.5z"/><path d="M6.7 11.3 5.2 14h7.6l-1.5-2.7"/><circle cx="9" cy="7.2" r="1.1"/>',
      sliders: '<path d="M3.5 5.5h11M3.5 12.5h11"/><circle cx="6.5" cy="5.5" r="1.7"/><circle cx="11.5" cy="12.5" r="1.7"/>',
      code: '<path d="m6.5 6-3 3 3 3M11.5 6l3 3-3 3"/>',
      activity: '<path d="M2.5 9.2h2.8l2-4.8 3 9 2-4.2h3.2"/>',
      copy: '<rect x="6" y="6" width="8.5" height="9" rx="1.6"/><path d="M4.5 11.5H4A1.5 1.5 0 0 1 2.5 10V4A1.5 1.5 0 0 1 4 2.5h6A1.5 1.5 0 0 1 11.5 4v.5"/>',
      refresh: '<path d="M14.5 5.5A5.8 5.8 0 1 0 15.2 9.5"/><path d="M14.8 3.2v3h-3"/>',
      shield: '<path d="M9 2.3 3.5 4.6v4.2c0 3.5 2.3 6.2 5.5 7.2 3.2-1 5.5-3.7 5.5-7.2V4.6L9 2.3z"/><path d="m6.7 9.1 1.6 1.6 3.1-3.2"/>',
      undo: '<path d="M6.2 5.2 3.2 8.2l3 3"/><path d="M3.5 8.2h6.8a4.2 4.2 0 1 1 0 8.4H8.2"/>',
      eye: '<path d="M1.8 9s2.7-4.8 7.2-4.8S16.2 9 16.2 9s-2.7 4.8-7.2 4.8S1.8 9 1.8 9z"/><circle cx="9" cy="9" r="2.1"/>'
    }[name] || '<circle cx="9" cy="9" r="3"/>';
    return '<svg width="14" height="14" viewBox="0 0 18 18" aria-hidden="true" focusable="false">' + p + '</svg>';
  }

  function mdCopyText(txt, msg){
    var val = String(txt || '');
    if (!val) return;
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(val).then(function(){
        if (typeof logOp === 'function') logOp((msg || mdText('已复制: ', 'Copied: ')) + val);
      }).catch(function(){});
      return;
    }
    try {
      var ta = document.createElement('textarea');
      ta.value = val;
      ta.style.cssText = 'position:fixed;opacity:0;left:-9999px';
      document.body.appendChild(ta);
      ta.select();
      document.execCommand('copy');
      document.body.removeChild(ta);
      if (typeof logOp === 'function') logOp((msg || mdText('已复制: ', 'Copied: ')) + val);
    } catch (e) {}
  }

  function mdEsc(s){
    return typeof esc === 'function' ? esc(s) : String(s == null ? '' : s)
      .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
      .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  }

  function mdText(zh, en){
    if (typeof state !== 'undefined' && state.lang === 'en') return en;
    if (typeof state !== 'undefined' && state.lang === 'both') return zh + ' / ' + en;
    return zh;
  }

  function mdHeaders(json){
    var h = (typeof headers === 'function') ? Object.assign({}, headers()) : {};
    if (json) h['Content-Type'] = 'application/json';
    return h;
  }

  function mdApi(path, method, payload, timeoutMs){
    var opts = { method: method || 'GET', headers: mdHeaders(method === 'POST') };
    if (method === 'POST') opts.body = JSON.stringify(payload || {});
    return fetchJson('/_deploy/api/managed' + path, opts, timeoutMs || 10000);
  }

  function mdStageStateLabel(st){
    var s = String(st || 'pending').toLowerCase();
    if (s === 'done') return mdText('已完成', 'Done');
    if (s === 'running') return mdText('运行中', 'Running');
    if (s === 'failed') return mdText('失败', 'Failed');
    if (s === 'skipped') return mdText('已跳过', 'Skipped');
    return mdText('待执行', 'Pending');
  }

  function mdStageClass(st){
    var s = String(st || 'pending').toLowerCase();
    if (s === 'done' || s === 'running' || s === 'failed' || s === 'skipped') return 'is-' + s;
    return 'is-pending';
  }

  function mdRefreshProfiles(silent){
    if (mdState.loading) return Promise.resolve();
    mdState.loading = true;
    return mdApi('/projects', 'GET', null, 7000).then(function(res){
      mdState.loading = false;
      if (res && res.ok && res.body && Array.isArray(res.body.items)) {
        mdState.profiles = res.body.items;
        var map = {};
        mdState.profiles.forEach(function(p){ if (p && p.projectKey) map[p.projectKey] = p; });
        mdState.byKey = map;
        if (!silent) {
          mdPatchDeployPanel();
          mdPatchHubProjects();
          mdPatchWorkbench();
        }
      }
      if (mdState.activeTab !== 'primary' && mdState.byKey[mdState.activeTab]) {
        return mdRefreshDetail(mdState.activeTab);
      }
    }).catch(function(){ mdState.loading = false; });
  }

  function mdRefreshRuntime(force){
    if (mdState.runtimeLoading && !force) return Promise.resolve();
    mdState.runtimeLoading = true;
    var rBtn = $('pj-refresh-runtime');
    if (rBtn) rBtn.classList.add('is-loading');
    var qs = force ? '?refresh=1' : '';
    return mdApi('/runtime' + qs, 'GET', null, 8000).then(function(res){
      mdState.runtimeLoading = false;
      if (rBtn) rBtn.classList.remove('is-loading');
      if (res && res.ok && res.body && res.body.ok) {
        mdState.runtimeByKey = res.body.byKey || {};
        mdPatchHubProjects();
        mdPatchDeployPanel();
      }
    }).catch(function(){
      mdState.runtimeLoading = false;
      if (rBtn) rBtn.classList.remove('is-loading');
    });
  }

  function mdRefreshDetail(key){
    if (!key || key === 'primary') {
      return mdLoadHistory('primary', (mdState.histByKey['primary'] && mdState.histByKey['primary'].page) || 1);
    }
    return Promise.all([
      mdApi('/' + encodeURIComponent(key) + '/status?lines=80', 'GET', null, 7000).then(function(res){
        if (res && res.ok && res.body && res.body.ok) {
          mdState.detailByKey[key] = res.body;
          if (res.body.profile) mdState.byKey[key] = res.body.profile;
          if (res.body.runtime) mdState.runtimeByKey[key] = res.body.runtime;
          if (res.body.run && mdState.byKey[key]) {
            mdState.byKey[key].activeRun = res.body.run;
          }
          mdState.profiles.forEach(function(p){
            if (p && p.projectKey === key && res.body.run) p.activeRun = res.body.run;
          });
        }
      }).catch(function(){}),
      mdLoadHistory(key, (mdState.histByKey[key] && mdState.histByKey[key].page) || 1, true)
    ]).then(function(){
      mdPatchDeployPanel();
    });
  }

  function mdLoadHistory(tabKey, pageNo, skipRender){
    var effKey = (!tabKey || tabKey === 'primary') ? 'all' : tabKey;
    var p = Math.max(1, Number(pageNo || 1));
    return fetchJson('/_board/api/release-intel/runs?project=' + encodeURIComponent(effKey) + '&page=' + p + '&pageSize=6', {
      headers: mdHeaders(false)
    }, 7000).then(function(res){
      if (res && res.ok && res.body && res.body.ok) {
        mdState.histByKey[tabKey || 'primary'] = res.body;
        if (!skipRender) mdPatchDeployPanel();
      }
    }).catch(function(){});
  }

  function mdRunPreflight(key){
    if (!key) return;
    fetchJson('/_board/api/release-intel/preflight?project=' + encodeURIComponent(key) + '&agent=' + encodeURIComponent(typeof operator === 'function' ? operator() : 'operator'), {
      headers: mdHeaders(false)
    }, 8000).then(function(res){
      if (res && res.ok && res.body && res.body.ok) {
        mdState.preflightByKey[key] = res.body;
        var okMsg = res.body.ready
          ? mdText('发布预检通过 (' + key + ') · 风险等级: ' + (res.body.riskLevel || 'low').toUpperCase(), 'Preflight passed (' + key + ')')
          : mdText('发布预检拦截 (' + key + '): ' + (res.body.blockingReasons || []).join('; '), 'Preflight blocked (' + key + ')');
        if (typeof logOp === 'function') logOp(okMsg, !res.body.ready, { source: 'deploy', project: key, action: 'preflight_check', detail: res.body });
        mdPatchDeployPanel();
      }
    }).catch(function(){});
  }

  function mdOpenRunModal(runId){
    var rid = Number(runId || 0);
    if (!rid) return;
    fetchJson('/_board/api/release-intel/run-detail?id=' + encodeURIComponent(rid) + '&lines=200', {
      headers: mdHeaders(false)
    }, 7000).then(function(res){
      var root = $('modal-root');
      if (!root || !(res && res.ok && res.body && res.body.ok && res.body.run)) return;
      var r = res.body.run;
      var diag = r.diagnosis || {};
      var diagHtml = diag.title ? (
        '<div class="md-diag-card' + (r.status === 'rolled_back' ? ' is-rolled-back' : '') + '">' +
          '<div class="md-diag-head"><span class="md-diag-title">' + mdEsc(diag.title) + '</span><span class="chip ' + (r.status === 'rolled_back' ? 'warn' : 'red') + '">' + mdEsc(diag.errorKind || r.status) + '</span></div>' +
          '<div class="md-diag-rem">' + mdEsc(diag.remediation || '') + '</div>' +
          ((diag.recommendedTools && diag.recommendedTools.length) ? ('<div class="md-diag-tools">' + diag.recommendedTools.map(function(tl){ return '<span class="md-tool-pill">' + mdEsc(tl) + '</span>'; }).join('') + '</div>') : '') +
        '</div>'
      ) : '';
      var logsTxt = (r.logs && r.logs.length) ? r.logs.join('\n') : mdText('暂无该批次持久化日志', 'No persisted logs for this run');
      root.innerHTML =
        '<div class="modal" style="max-width:680px;width:94vw">' +
          '<div class="folder-head">' +
            '<div class="folder-title">' + mdEsc('RUN #' + r.id + ' · ' + (r.projectKey || '') + ' · ' + String(r.status || '').toUpperCase()) + '</div>' +
            '<button class="btn sm" type="button" data-zoom-close>' + mdEsc(mdText('关闭', 'Close')) + '</button>' +
          '</div>' +
          '<div class="md-dora-grid" style="margin-top:10px">' +
            '<div class="md-dora-tile"><small>' + mdEsc(mdText('执行模式 / 身份', 'Mode / Agent')) + '</small><b>' + mdEsc((r.mode || 'deploy') + (r.dryRun ? ' (dry)' : '') + ' · ' + (r.agent || '--')) + '</b></div>' +
            '<div class="md-dora-tile"><small>' + mdEsc(mdText('Git 版本锚点', 'Git Commit')) + '</small><b>' + mdEsc(r.gitHead ? ((r.gitBranch ? r.gitBranch + '@' : '') + r.gitHead) : '--') + '</b></div>' +
            '<div class="md-dora-tile"><small>' + mdEsc(mdText('开始时间', 'Started At')) + '</small><b>' + mdEsc((r.startedAt || '--').slice(5)) + '</b></div>' +
            '<div class="md-dora-tile"><small>' + mdEsc(mdText('总耗时', 'Duration')) + '</small><b>' + mdEsc(mdFmtDur(r.durationMs) || '--') + '</b></div>' +
          '</div>' +
          diagHtml +
          '<pre class="md-log" style="max-height:280px">' + mdEsc(logsTxt) + '</pre>' +
        '</div>';
      root.classList.add('open');
    }).catch(function(){});
  }

  function mdRenderHistoryBlock(tabKey){
    var h = mdState.histByKey[tabKey || 'primary'];
    if (!h || !Array.isArray(h.items)) return '';
    var rows = h.items;
    var cur = Math.max(1, Number(h.page || 1));
    var pages = Math.max(1, Number(h.pages || 1));
    var total = Number(h.total || 0);
    var showProjCol = (!tabKey || tabKey === 'primary');
    var tableHtml = rows.length ? (
      '<div class="md-hist-wrap"><table class="md-hist-table"><thead><tr>' +
        '<th>RUN</th>' +
        (showProjCol ? '<th>' + mdEsc(mdText('项目', 'Project')) + '</th>' : '') +
        '<th>' + mdEsc(mdText('状态', 'Status')) + '</th>' +
        '<th>' + mdEsc(mdText('模式 / 执行方', 'Mode / Actor')) + '</th>' +
        '<th>' + mdEsc(mdText('版本', 'Commit')) + '</th>' +
        '<th>' + mdEsc(mdText('耗时', 'Dur')) + '</th>' +
        '<th>' + mdEsc(mdText('时间', 'Time')) + '</th>' +
      '</tr></thead><tbody>' +
      rows.map(function(r){
        var st = String(r.status || 'idle').toLowerCase();
        var cls = st === 'done' ? 'green' : (st === 'running' ? 'blue' : (st === 'rolled_back' ? 'warn' : (st === 'failed' ? 'red' : '')));
        return '<tr data-md-run-detail="' + Number(r.id) + '" title="' + mdEsc(mdText('点击查看发布批次详情与持久化日志', 'Click to inspect run stages & persisted logs')) + '">' +
          '<td class="mono"><b>#' + Number(r.id) + '</b></td>' +
          (showProjCol ? '<td class="mono">' + mdEsc(r.projectKey || '--') + '</td>' : '') +
          '<td><span class="chip ' + cls + '">' + mdEsc(st.toUpperCase()) + '</span></td>' +
          '<td>' + mdEsc((r.mode || 'deploy') + (r.dryRun ? '·dry' : '') + ' · ' + (r.agent || 'op')) + '</td>' +
          '<td class="mono dim">' + mdEsc(r.gitHead || '--') + '</td>' +
          '<td class="mono dim">' + mdEsc(mdFmtDur(r.durationMs) || '--') + '</td>' +
          '<td class="mono dim">' + mdEsc(String(r.startedAt || '').slice(5, 16) || '--') + '</td>' +
        '</tr>';
      }).join('') +
      '</tbody></table></div>'
    ) : '<div class="dim mono" style="font-size:11.5px;padding:6px 2px">' + mdEsc(mdText('暂无持久化发布记录（触发演练或发布后自动写入 SQLite WAL）', 'No persisted release runs yet')) + '</div>';

    var pagerHtml = total > 0 ? (
      '<div class="md-hist-pager">' +
        '<span>' + mdEsc(mdText('共 ' + total + ' 次记录 · 第 ' + cur + '/' + pages + ' 页', total + ' runs · Page ' + cur + '/' + pages)) + '</span>' +
        '<div class="md-hist-pager-btns">' +
          '<button class="btn sm" type="button" data-md-hist-key="' + mdEsc(tabKey || 'primary') + '" data-md-hist-page="' + Math.max(1, cur - 1) + '"' + (cur <= 1 ? ' disabled' : '') + '>' + mdEsc(mdText('上一页', 'Prev')) + '</button>' +
          '<button class="btn sm" type="button" data-md-hist-key="' + mdEsc(tabKey || 'primary') + '" data-md-hist-page="' + Math.min(pages, cur + 1) + '"' + (cur >= pages ? ' disabled' : '') + '>' + mdEsc(mdText('下一页', 'Next')) + '</button>' +
        '</div>' +
      '</div>'
    ) : '';

    return '<div class="md-hist-card">' +
      '<div class="md-hist-head">' +
        '<span class="md-hist-title">' + mdEsc(mdText('持久化发布历史台账 (SQLite WAL)', 'Persisted Release Ledger (SQLite WAL)')) + '</span>' +
        '<span class="dim mono" style="font-size:10.5px">' + mdEsc(h.queryMs != null ? ('SQLITE ' + h.queryMs + 'ms') : 'SQLITE') + '</span>' +
      '</div>' +
      tableHtml +
      pagerHtml +
    '</div>';
  }

  function mdFmtDur(ms){
    var n = Number(ms || 0);
    if (!n || n < 0) return '';
    return n < 1000 ? (n + 'ms') : ((n / 1000).toFixed(1) + 's');
  }

  function mdStatusChip(prof){
    if (!prof) return '<span class="chip">' + mdEsc(mdText('未配置托管', 'Unmanaged')) + '</span>';
    var run = prof.activeRun || null;
    var st = (run && run.status) || 'idle';
    if (st === 'running') {
      var pct = Number((run.stage && run.stage.pct) || 0);
      return '<span class="chip blue">' + mdEsc(mdText('发布中 ' + pct + '%', 'Deploying ' + pct + '%')) + '</span>';
    }
    if (st === 'failed') return '<span class="chip red">' + mdEsc(mdText('上次失败', 'Last failed')) + '</span>';
    if (st === 'done') return '<span class="chip green">' + mdEsc(mdText('托管就绪', 'Managed Ready')) + '</span>';
    return '<span class="chip green">' + mdEsc(mdText('已托管', 'Managed')) + '</span>';
  }

  function mdRenderSvcStrip(key){
    if (!key) return '';
    var prof = mdState.byKey[key] || null;
    var rt = mdState.runtimeByKey[key] || null;
    var hpItems = (typeof state !== 'undefined' && state && state.hubProjects && state.hubProjects.items) || [];
    var proj = hpItems.find(function(item){ return item && item.key === key; }) || {};
    if (!prof && !rt && !proj.key) return '';

    var busy = mdState.actionBusy[key] || '';
    var runObj = (prof && prof.activeRun) || null;
    var isDeploying = !!(runObj && runObj.status === 'running');
    var isRunning = !!(rt && rt.running);
    var portNum = (rt && rt.upstreamPort) || (prof && prof.upstreamPort) || 0;
    var openUrl = (rt && rt.openUrl) || (prof && prof.appUrl) || (prof && prof.proxyActive && prof.proxyUrl) || '';
    var dotCls = isDeploying ? 'is-deploying' : (isRunning ? 'is-running' : '');
    var statusTxt = isRunning
      ? (mdText('服务运行中', 'Service Running') + (portNum ? ' :' + portNum : '') + (rt && rt.latencyMs ? ' · ' + rt.latencyMs + 'ms' : ''))
      : (mdText('服务未运行', 'Service Stopped') + (portNum ? ' :' + portNum : ''));
    var canStop = isRunning || !!(rt && rt.canStop) || !!(prof && prof.stopCmd);

    var btns = '';
    if (isRunning && openUrl) {
      btns += '<a class="btn sm ok pj-btn" href="' + mdEsc(openUrl) + '" target="_blank" rel="noopener" title="' + mdEsc(mdText('打开运行中的项目', 'Open running project')) + '">' + mdIcon('external') + '<span>' + mdEsc(mdText('打开', 'Open')) + '</span></a>';
    }
    if (!isRunning) {
      btns += '<button class="btn sm primary pj-btn' + (busy === 'start' ? ' is-busy' : '') + '" type="button" data-pj-lifecycle="start" data-pj-key="' + mdEsc(key) + '"' + (busy ? ' disabled' : '') + ' title="' + mdEsc(mdText('启动该项目服务', 'Start project service')) + '">' + mdIcon('play') + '<span>' + mdEsc(busy === 'start' ? mdText('启动中…', 'Starting…') : mdText('启动', 'Start')) + '</span></button>';
    }
    if (canStop) {
      btns += '<button class="btn sm red pj-btn' + (busy === 'stop' ? ' is-busy' : '') + '" type="button" data-pj-lifecycle="stop" data-pj-key="' + mdEsc(key) + '"' + (busy ? ' disabled' : '') + ' title="' + mdEsc(mdText('停止该项目服务', 'Stop project service')) + '">' + mdIcon('stop') + '<span>' + mdEsc(busy === 'stop' ? mdText('停止中…', 'Stopping…') : mdText('停止', 'Stop')) + '</span></button>';
    }
    btns += '<button class="btn sm pj-btn' + (busy === 'restart' ? ' is-busy' : '') + '" type="button" data-pj-lifecycle="restart" data-pj-key="' + mdEsc(key) + '"' + (busy ? ' disabled' : '') + ' title="' + mdEsc(mdText('重启该项目服务', 'Restart project service')) + '">' + mdIcon('restart') + '<span>' + mdEsc(busy === 'restart' ? mdText('重启中…', 'Restarting…') : mdText('重启服务', 'Restart')) + '</span></button>';

    return '<div class="md-svc-strip">' +
      '<div class="md-svc-left">' +
        '<span class="pj-dot ' + dotCls + '"></span>' +
        '<span class="md-svc-label">' + mdEsc(statusTxt) + '</span>' +
        (isRunning && openUrl ? ('<a class="pj-url-link" href="' + mdEsc(openUrl) + '" target="_blank" rel="noopener">' + mdEsc(openUrl) + mdIcon('external') + '</a>') : '') +
      '</div>' +
      '<div class="md-svc-acts">' + btns + '</div>' +
    '</div>';
  }

  function mdRenderManagedView(key){
    var prof = mdState.byKey[key];
    var detail = mdState.detailByKey[key] || {};
    var run = detail.run || (prof && prof.activeRun) || null;
    var logs = detail.logs || [];
    var queued = detail.queued || [];
    if (!prof) {
      return '<div class="empty">' + mdEsc(mdText('未找到该项目的托管配置，点击上方按钮新建配置。', 'Managed profile not found.')) + '</div>';
    }
    var stage = (run && run.stage) || {};
    var st = (run && run.status) || 'idle';
    var pct = Math.max(0, Math.min(100, Number(stage.pct || (st === 'done' ? 100 : 0))));
    var stages = (run && run.stages) || [];
    var stepHtml = stages.length ? (
      '<div class="md-stages">' +
      stages.map(function(s){
        var stCode = String(s.status || 'pending').toLowerCase();
        var durText = mdFmtDur(s.durationMs) || (stCode === 'running' ? '...' : '--');
        return '<div class="md-stage ' + mdStageClass(stCode) + '">' +
          '<div class="md-stage-head">' +
            '<span class="md-stage-badge"><i class="md-stage-dot"></i>' + mdEsc(mdStageStateLabel(stCode)) + '</span>' +
            '<span class="md-stage-dur">' + mdEsc(durText) + '</span>' +
          '</div>' +
          '<div class="md-stage-name" title="' + mdEsc(s.label || s.code) + '">' + mdEsc(s.label || s.code) + '</div>' +
        '</div>';
      }).join('') +
      '</div>'
    ) : '';

    var proxyInfo = prof.proxyPort ? (
      prof.proxyActive
        ? '<a class="chip green" href="' + mdEsc(prof.proxyUrl || ('http://127.0.0.1:' + prof.proxyPort + '/')) + '" target="_blank" rel="noopener">Proxy :' + mdEsc(prof.proxyPort) + '</a>'
        : '<span class="chip red" title="' + mdEsc(prof.proxyError || '') + '">Proxy :' + mdEsc(prof.proxyPort) + ' ERR</span>'
    ) : '<span class="chip">' + mdEsc(mdText('主网关路由模式', 'Gateway Route')) + '</span>';

    var stateChipCls = st === 'running' ? 'blue' : (st === 'done' ? 'green' : (st === 'rolled_back' ? 'warn' : (st === 'failed' ? 'red' : '')));
    var dora = detail.dora || (mdState.histByKey[key] && mdState.histByKey[key].dora) || {};
    var pf = mdState.preflightByKey[key] || (run && run.preflight && run.preflight.checks ? run.preflight : null);
    var lastGood = dora.lastGoodCommit || prof.lastGoodCommit || '--';
    var rateTxt = (dora.totalRuns > 0) ? (dora.successRatePct + '% (' + dora.successCount + '/' + dora.totalRuns + ')') : mdText('就绪 · 100%', 'Ready · 100%');
    var p50Txt = dora.p50DurationMs ? mdFmtDur(dora.p50DurationMs) : '--';
    var pfLabel = pf ? (pf.ready ? mdText('通过 (' + String(pf.riskLevel || 'low').toUpperCase() + ')', 'READY') : mdText('门禁拦截', 'BLOCKED')) : (prof.autoRollback !== false && prof.rollbackCmd ? mdText('自动回滚已启用', 'Auto-Rollback ON') : mdText('点击预检评估', 'Check Gate'));

    var doraHtml =
      '<div class="md-dora-grid">' +
        '<div class="md-dora-tile"><small>' + mdEsc(mdText('30d 发布成功率', '30d Success Rate')) + '</small><b>' + mdEsc(rateTxt) + '</b></div>' +
        '<div class="md-dora-tile"><small>' + mdEsc(mdText('P50 发布耗时', 'P50 Deploy Time')) + '</small><b>' + mdEsc(p50Txt) + '</b></div>' +
        '<div class="md-dora-tile"><small>' + mdEsc(mdText('最近稳定锚点', 'Last Good Commit')) + '</small><b>' + mdEsc(lastGood) + '</b></div>' +
        '<div class="md-dora-tile"><small>' + mdEsc(mdText('Agent 发布门禁', 'Agent Safety Gate')) + '</small><b>' + mdEsc(pfLabel) + '</b></div>' +
      '</div>';

    var pfHtml = (pf && Array.isArray(pf.checks) && pf.checks.length) ? (
      '<div class="md-preflight-box">' +
        '<div class="md-preflight-head"><span>' + mdEsc(mdText('发布前安全与多 Agent 锁预检', 'Pre-Deploy Readiness & Agent Lock Gate')) + '</span><span class="chip ' + (pf.ready ? (pf.riskLevel === 'warn' ? 'warn' : 'green') : 'red') + '">' + mdEsc(pf.ready ? 'READY' : 'BLOCKED') + '</span></div>' +
        '<div class="md-preflight-list">' +
          pf.checks.map(function(c){
            var cSt = String(c.status || 'pass').toLowerCase();
            return '<div class="md-pf-item is-' + mdEsc(cSt) + '" title="' + mdEsc(c.detail || '') + '"><span class="md-pf-dot"></span><span class="md-pf-text"><b>' + mdEsc(c.label) + ':</b> ' + mdEsc(c.detail || '') + '</span></div>';
          }).join('') +
        '</div>' +
      '</div>'
    ) : '';

    var diag = (run && run.diagnosis && run.diagnosis.title) ? run.diagnosis : null;
    var diagHtml = (diag && (st === 'failed' || st === 'rolled_back')) ? (
      '<div class="md-diag-card' + (st === 'rolled_back' ? ' is-rolled-back' : '') + '">' +
        '<div class="md-diag-head"><span class="md-diag-title">' + mdEsc(diag.title) + '</span><span class="chip ' + (st === 'rolled_back' ? 'warn' : 'red') + '">' + mdEsc(diag.errorKind || st) + '</span></div>' +
        '<div class="md-diag-rem">' + mdEsc(diag.remediation || '') + '</div>' +
        ((diag.recommendedTools && diag.recommendedTools.length) ? ('<div class="md-diag-tools">' + diag.recommendedTools.map(function(tl){ return '<span class="md-tool-pill">' + mdEsc(tl) + '</span>'; }).join('') + '</div>') : '') +
      '</div>'
    ) : '';

    var gitBadge = (run && run.gitHead) ? ('<span class="chip">' + mdEsc((run.gitBranch ? run.gitBranch + '@' : '') + run.gitHead) + '</span>') : '';
    var logHtml = logs.length
      ? '<pre class="md-log">' + mdEsc(logs.slice(-40).join('\n')) + '</pre>'
      : '<div class="dim mono" style="font-size:11px;margin-top:8px">' + mdEsc(mdText('暂无实时发布日志', 'No deploy logs yet')) + '</div>';

    return (
      doraHtml +
      '<div class="md-hero">' +
        '<div class="md-hero-top">' +
          '<div class="md-hero-title">' +
            '<b>' + mdEsc(prof.displayName || key) + '</b>' +
            '<span class="dim mono" style="font-size:11px">' + mdEsc(key) + ' · ' + mdEsc(prof.stack || 'custom') + '</span>' +
            gitBadge +
          '</div>' +
          '<div class="md-hero-meta">' +
            '<span class="dim mono" style="font-size:11px">' + mdEsc((prof.upstreamHost || '127.0.0.1') + ':' + (prof.upstreamPort || 0) + (prof.healthPath || '/health')) + '</span>' +
            proxyInfo +
          '</div>' +
        '</div>' +
        '<div class="md-run-line">' +
          '<div class="md-run-state">' +
            '<span>' + mdEsc(run ? ('RUN #' + run.id) : mdText('就绪', 'READY')) + '</span>' +
            '<span class="chip ' + stateChipCls + '">' + mdEsc(st.toUpperCase()) + '</span>' +
          '</div>' +
          '<span class="md-run-pct">' + pct + '%</span>' +
        '</div>' +
        '<div class="pct"><i style="width:' + pct + '%"></i></div>' +
        '<div class="md-run-msg">' + mdEsc(stage.label ? (stage.label + (stage.message ? ' · ' + stage.message : '')) : (run && run.error ? run.error : mdText('等待触发一键托管发布', 'Ready for one-click managed deploy'))) + (queued.length ? (' · QUEUED ' + queued.length) : '') + '</div>' +
        mdRenderSvcStrip(key) +
      '</div>' +
      stepHtml +
      '<div class="md-actions">' +
        '<button class="btn sm primary" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-mode="deploy">' + mdIcon('rocket') + '<span>' + mdEsc(mdText('一键发布', 'Deploy')) + '</span></button>' +
        '<button class="btn sm" type="button" data-md-preflight="' + mdEsc(key) + '" title="' + mdEsc(mdText('检测 Git 版本、目录、多 Agent 独占锁与上游探活', 'Run pre-deploy safety & lock check')) + '">' + mdIcon('shield') + '<span>' + mdEsc(mdText('预检门禁', 'Preflight')) + '</span></button>' +
        '<button class="btn sm" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-dry="1">' + mdEsc(mdText('演练', 'Dry Run')) + '</button>' +
        '<button class="btn sm" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-mode="restart" title="' + mdEsc(mdText('经由托管发布流水线执行维护页+重启+探活', 'Run restart through managed deploy pipeline (maintenance + restart + healthcheck)')) + '">' + mdIcon('restart') + '<span>' + mdEsc(mdText('流水线重启', 'Pipeline Restart')) + '</span></button>' +
        '<button class="btn sm" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-mode="rollback" title="' + mdEsc(mdText('一键回滚到最近健康版本', 'Rollback to last healthy release')) + '">' + mdIcon('undo') + '<span>' + mdEsc(mdText('回滚', 'Rollback')) + '</span></button>' +
        '<button class="btn sm" type="button" data-md-config="' + mdEsc(key) + '">' + mdIcon('sliders') + '<span>' + mdEsc(mdText('配置', 'Config')) + '</span></button>' +
        '<button class="btn sm md-ico-only" type="button" data-md-inject="' + mdEsc(key) + '" title="' + mdEsc(mdText('注入通用启动/发布脚本', 'Inject deploy scripts')) + '" aria-label="Inject scripts">' + mdIcon('code') + '</button>' +
        (st === 'running' ? '<button class="btn sm red" type="button" data-md-cancel="' + mdEsc(key) + '">' + mdEsc(mdText('取消', 'Cancel')) + '</button>' : '') +
        '<a class="btn sm" href="/_deploy/page/' + encodeURIComponent(key) + '" target="_blank" rel="noopener">' + mdIcon('external') + '<span>' + mdEsc(mdText('进度页', 'Progress')) + '</span></a>' +
      '</div>' +
      pfHtml +
      diagHtml +
      logHtml +
      mdRenderHistoryBlock(key)
    );
  }

  function mdPatchDeployPanel(){
    var panel = $('deploy-panel');
    if (!panel) return;
    var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
    var defProj = typeof boardProject === 'function' ? boardProject() : 'default';
    if (gp) {
      var hasProf = !!mdState.byKey[gp];
      mdState.activeTab = hasProf ? gp : (gp === defProj ? 'primary' : gp);
    }
    var primaryBody = panel.innerHTML;
    var existingWrap = panel.querySelector('.md-ops-bar');
    if (existingWrap) {
      var foBox = panel.querySelector('.md-primary-slot');
      primaryBody = foBox ? foBox.innerHTML : primaryBody;
    }

    var lockAttr = gp ? (' disabled data-global-locked="1" title="' + mdEsc(gpLockTitle(gp)) + '"') : '';
    var tabs = '<div class="md-ops-bar">' +
      '<div class="md-ops-tabs">' +
        '<button class="btn sm' + (mdState.activeTab === 'primary' ? ' primary' : '') + '" type="button" data-md-tab="primary"' + ((gp && mdState.activeTab !== 'primary') ? lockAttr : '') + '>' + mdEsc(mdText('网关主队列', 'Primary Queue')) + '</button>' +
        mdState.profiles.map(function(p){
          var active = mdState.activeTab === p.projectKey;
          var d = mdState.detailByKey[p.projectKey];
          var curRun = (d && d.run) || p.activeRun;
          var running = curRun && curRun.status === 'running';
          return '<button class="btn sm' + (active ? ' primary' : '') + '" type="button" data-md-tab="' + mdEsc(p.projectKey) + '"' + ((gp && !active) ? lockAttr : '') + '>' +
            mdEsc(p.displayName || p.projectKey) + (running ? ' · ' + Number((curRun.stage && curRun.stage.pct) || 0) + '%' : '') +
          '</button>';
        }).join('') +
      '</div>' +
      '<button class="btn sm" type="button" data-md-config="' + mdEsc(gp || '') + '">' + mdEsc(mdText('+ 托管项目', '+ Managed Project')) + '</button>' +
    '</div>';

    if (mdState.activeTab === 'primary') {
      panel.innerHTML = tabs + '<div class="md-primary-slot">' + primaryBody + '</div>' + mdRenderHistoryBlock('primary');
    } else if (gp && !mdState.byKey[gp] && mdState.activeTab === gp) {
      panel.innerHTML = tabs + '<div class="md-primary-slot" style="display:none">' + primaryBody + '</div><div class="md-managed-slot">' + mdRenderSvcStrip(gp) + '<div class="empty">' + mdEsc(mdText('当前项目暂无托管发布配置，可点击右上角「+ 托管项目」配置。', 'No managed deploy profile for this project yet.')) + '</div></div>';
    } else {
      panel.innerHTML = tabs + '<div class="md-primary-slot" style="display:none">' + primaryBody + '</div><div class="md-managed-slot">' + mdRenderManagedView(mdState.activeTab) + '</div>';
    }
  }

  function mdInjectImportOption(){
    var importBtn = $('hub-import');
    if (!importBtn) return;
    var form = importBtn.closest('.form-grid');
    if (!form || form.querySelector('#md-auto-cfg-after-import')) return;
    var checked = true;
    try { checked = localStorage.getItem(AUTO_CFG_KEY) !== '0'; } catch (e) {}
    var label = document.createElement('label');
    label.className = 'md-import-opt';
    label.innerHTML = '<input type="checkbox" id="md-auto-cfg-after-import"' + (checked ? ' checked' : '') + '><span>' +
      mdEsc(mdText('导入后自动智能识别端口并打开托管发布配置', 'Auto-detect port & open deploy config after import')) +
      '</span>';
    form.appendChild(label);
    var cb = label.querySelector('input');
    if (cb) {
      cb.addEventListener('change', function(){
        try { localStorage.setItem(AUTO_CFG_KEY, cb.checked ? '1' : '0'); } catch (e) {}
      });
    }
  }

  function mdEnsureProjectHeaderTools(){
    var meta = $('hub-project-meta');
    if (!meta || !meta.parentNode) return;
    if (meta.parentNode.classList && meta.parentNode.classList.contains('pj-head-tools')) return;
    var wrap = document.createElement('div');
    wrap.className = 'pj-head-tools';
    meta.parentNode.insertBefore(wrap, meta);
    wrap.appendChild(meta);
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'pj-refresh-runtime';
    btn.className = 'btn sm pj-icon-refresh';
    btn.title = mdText('刷新运行状态与访问地址', 'Refresh runtime status & URLs');
    btn.setAttribute('aria-label', btn.title);
    btn.innerHTML = mdIcon('refresh');
    wrap.appendChild(btn);
  }

  function mdPatchHubProjects(){
    mdInjectImportOption();
    mdEnsureProjectHeaderTools();
    var box = $('hub-projects');
    if (!box) return;
    var hpItems = (typeof state !== 'undefined' && state && state.hubProjects && state.hubProjects.items) || [];
    var hpByKey = {};
    hpItems.forEach(function(item){ if (item && item.key) hpByKey[item.key] = item; });

    var rows = box.querySelectorAll('[data-hub-project]');
    Array.prototype.forEach.call(rows, function(row){
      var key = row.getAttribute('data-hub-project');
      if (!key) return;
      row.classList.add('pj-card');
      var proj = hpByKey[key] || {};
      var prof = mdState.byKey[key] || null;
      var rt = mdState.runtimeByKey[key] || null;
      var busy = mdState.actionBusy[key] || '';

      var label = (prof && prof.displayName) || proj.label || (rt && rt.displayName) || key;
      var rootPath = proj.rootPath || (prof && prof.rootPath) || '';
      var stack = (rt && rt.stack) || (prof && prof.stack) || '';
      var inj = proj.injection || {};
      var injFiles = (inj.files || []).length;
      var injBadge = proj.lastInjectedAt
        ? '<span class="chip green">' + mdEsc(mdText('已注入 · ' + injFiles + ' 文件', 'Injected · ' + injFiles)) + '</span>'
        : '<span class="chip">' + mdEsc(mdText('未注入', 'Not injected')) + '</span>';

      var runObj = (prof && prof.activeRun) || null;
      var runSt = (runObj && runObj.status) || '';
      var isRunning = !!(rt && rt.running);
      var isDeploying = runSt === 'running';
      var isFailed = !isRunning && runSt === 'failed';

      var dotCls = isDeploying ? 'is-deploying' : (isRunning ? 'is-running' : (isFailed ? 'is-failed' : ''));
      var stateChip = isDeploying
        ? '<span class="chip blue">' + mdEsc(mdText('发布中 ' + Number((runObj.stage && runObj.stage.pct) || 0) + '%', 'Deploying')) + '</span>'
        : (isRunning
          ? '<span class="chip green">' + mdEsc(mdText('运行中', 'Running')) + '</span>'
          : (prof ? '<span class="chip">' + mdEsc(mdText('未运行', 'Stopped')) + '</span>' : '<span class="chip">' + mdEsc(mdText('未托管', 'Unmanaged')) + '</span>'));

      var openUrl = (rt && rt.openUrl) || (prof && prof.appUrl) || (prof && prof.proxyActive && prof.proxyUrl) || '';
      var urls = (rt && Array.isArray(rt.urls)) ? rt.urls : [];
      var extraUrls = urls.filter(function(u){ return u && u !== openUrl; });
      var metaBits = [];
      if (rt && rt.upstreamPort) metaBits.push(':' + rt.upstreamPort);
      else if (prof && prof.upstreamPort) metaBits.push(':' + prof.upstreamPort);
      if (isRunning && rt && rt.latencyMs) metaBits.push(rt.latencyMs + 'ms');
      if (prof && prof.proxyPort) metaBits.push('Proxy :' + prof.proxyPort);

      var urlStripHtml = '';
      if (openUrl) {
        if (isRunning) {
          urlStripHtml =
            '<div class="pj-url-strip is-live">' +
              '<div class="pj-url-main">' +
                '<span class="pj-live-tag">LIVE</span>' +
                '<a class="pj-url-link" href="' + mdEsc(openUrl) + '" target="_blank" rel="noopener" title="' + mdEsc(mdText('点击在新标签页打开项目: ', 'Open project in new tab: ') + openUrl) + '">' +
                  '<span>' + mdEsc(openUrl) + '</span>' + mdIcon('external') +
                '</a>' +
                '<button class="pj-mini-copy" type="button" data-pj-copy="' + mdEsc(openUrl) + '" title="' + mdEsc(mdText('复制项目 URL', 'Copy project URL')) + '" aria-label="' + mdEsc(mdText('复制项目 URL', 'Copy project URL')) + '">' + mdIcon('copy') + '</button>' +
              '</div>' +
              '<div class="pj-url-meta">' +
                (metaBits.length ? '<span>' + mdEsc(metaBits.join(' · ')) + '</span>' : '') +
                extraUrls.slice(0, 2).map(function(u){
                  var portPart = (u.match(/:(\d+)/) || [])[1] || u;
                  return '<a class="pj-extra-url" href="' + mdEsc(u) + '" target="_blank" rel="noopener" title="' + mdEsc(u) + '">:' + mdEsc(portPart) + '</a>';
                }).join('') +
              '</div>' +
            '</div>';
        } else {
          urlStripHtml =
            '<div class="pj-url-strip is-idle">' +
              '<div class="pj-url-main">' +
                '<span class="pj-live-tag">' + mdEsc(mdText('端点', 'URL')) + '</span>' +
                '<span class="pj-url-idle-text" title="' + mdEsc(openUrl) + '">' + mdEsc(openUrl) + '</span>' +
              '</div>' +
              (metaBits.length ? '<div class="pj-url-meta"><span>' + mdEsc(metaBits.join(' · ')) + '</span></div>' : '') +
            '</div>';
        }
      }

      var primaryBtns = '';
      if (isRunning && openUrl) {
        primaryBtns += '<a class="btn sm ok pj-btn" href="' + mdEsc(openUrl) + '" target="_blank" rel="noopener" title="' + mdEsc(mdText('打开运行中的项目', 'Open running project')) + '">' + mdIcon('external') + '<span>' + mdEsc(mdText('打开', 'Open')) + '</span></a>';
      }
      if (!isRunning) {
        primaryBtns += '<button class="btn sm primary pj-btn' + (busy === 'start' ? ' is-busy' : '') + '" type="button" data-pj-lifecycle="start" data-pj-key="' + mdEsc(key) + '"' + (busy ? ' disabled' : '') + ' title="' + mdEsc(mdText('启动该项目服务', 'Start project service')) + '">' + mdIcon('play') + '<span>' + mdEsc(busy === 'start' ? mdText('启动中…', 'Starting…') : mdText('启动', 'Start')) + '</span></button>';
      }
      if (isRunning || (rt && rt.canRestart) || prof) {
        primaryBtns += '<button class="btn sm pj-btn' + (busy === 'restart' ? ' is-busy' : '') + '" type="button" data-pj-lifecycle="restart" data-pj-key="' + mdEsc(key) + '"' + (busy ? ' disabled' : '') + ' title="' + mdEsc(mdText('重启该项目服务', 'Restart project service')) + '">' + mdIcon('restart') + '<span>' + mdEsc(busy === 'restart' ? mdText('重启中…', 'Restarting…') : mdText('重启', 'Restart')) + '</span></button>';
      }
      if (isRunning || (rt && rt.canStop) || (prof && prof.stopCmd)) {
        primaryBtns += '<button class="btn sm red pj-btn' + (busy === 'stop' ? ' is-busy' : '') + '" type="button" data-pj-lifecycle="stop" data-pj-key="' + mdEsc(key) + '"' + (busy ? ' disabled' : '') + ' title="' + mdEsc(mdText('停止该项目服务', 'Stop project service')) + '">' + mdIcon('stop') + '<span>' + mdEsc(busy === 'stop' ? mdText('停止中…', 'Stopping…') : mdText('停止', 'Stop')) + '</span></button>';
      }
      if (isDeploying) {
        primaryBtns += '<button class="btn sm pj-btn" type="button" data-md-cancel="' + mdEsc(key) + '">' + mdEsc(mdText('取消发布', 'Cancel')) + '</button>';
      }

      var cfgTitle = prof ? mdText('配置托管与启停命令', 'Configure deploy & commands') : mdText('智能配置发布与启停', 'Smart configure deploy');
      var secondaryBtns =
        '<button class="btn sm pj-btn' + (prof ? '' : ' primary') + '" type="button" data-md-trigger="' + mdEsc(key) + '" title="' + mdEsc(mdText('一键构建并托管发布', 'One-click managed deploy')) + '">' + mdIcon('rocket') + '<span>' + mdEsc(mdText('发布', 'Deploy')) + '</span></button>' +
        '<button class="btn sm pj-btn" type="button" data-md-config="' + mdEsc(key) + '" title="' + mdEsc(cfgTitle) + '">' + mdIcon('sliders') + '<span>' + mdEsc(mdText('配置', 'Config')) + '</span></button>' +
        '<button class="btn sm pj-btn pj-btn-ico" type="button" data-md-inject="' + mdEsc(key) + '" title="' + mdEsc(mdText('注入通用启动/发布脚本', 'Inject deploy scripts')) + '" aria-label="' + mdEsc(mdText('注入脚本', 'Inject scripts')) + '">' + mdIcon('code') + '</button>' +
        '<a class="btn sm pj-btn pj-btn-ico" href="/_deploy/page/' + encodeURIComponent(key) + '" target="_blank" rel="noopener" title="' + mdEsc(mdText('打开发布进度页', 'Open deploy progress page')) + '" aria-label="' + mdEsc(mdText('进度页', 'Progress page')) + '">' + mdIcon('activity') + '</a>';

      row.innerHTML =
        '<div class="pj-card-top">' +
          '<div class="pj-title-wrap">' +
            '<span class="pj-dot ' + dotCls + '"></span>' +
            '<span class="pj-name" title="' + mdEsc(label) + '">' + mdEsc(label) + '</span>' +
            '<span class="pj-key-pill">' + mdEsc(key) + '</span>' +
            (stack ? '<span class="pj-stack-pill">' + mdEsc(stack) + '</span>' : '') +
          '</div>' +
          '<div class="pj-top-badges">' + injBadge + stateChip + '</div>' +
        '</div>' +
        (rootPath ? (
          '<div class="pj-path-row">' +
            '<span class="pj-path" title="' + mdEsc(rootPath) + '">' + mdEsc(rootPath) + '</span>' +
            '<button class="pj-mini-copy" type="button" data-pj-copy="' + mdEsc(rootPath) + '" title="' + mdEsc(mdText('复制项目目录', 'Copy project path')) + '" aria-label="' + mdEsc(mdText('复制项目目录', 'Copy project path')) + '">' + mdIcon('copy') + '</button>' +
          '</div>'
        ) : '') +
        urlStripHtml +
        '<div class="pj-foot">' +
          '<div class="pj-acts-primary">' + primaryBtns + '</div>' +
          '<div class="pj-acts-secondary">' + secondaryBtns + '</div>' +
        '</div>';
    });
  }

  function mdPatchWorkbench(){
    var wb = $('wb-body');
    if (!wb || !state || !state.selectedDetail || !state.selectedDetail.task) return;
    var old = wb.querySelector('.md-task-bar');
    if (old) old.remove();
    var task = state.selectedDetail.task;
    var key = task.project || (typeof boardProject === 'function' ? boardProject() : '');
    if (!key) return;
    var prof = mdState.byKey[key] || null;
    var bar = document.createElement('div');
    bar.className = 'md-task-bar';
    bar.style.cssText = 'margin-top:10px;padding:8px 10px;border-radius:10px;border:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap';
    bar.innerHTML =
      '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap"><b style="font-size:12px">' + mdEsc(mdText('托管发布联动', 'Managed Deploy')) + '</b><span class="dim mono" style="font-size:11px">' + mdEsc(key) + '</span>' + mdStatusChip(prof) + '</div>' +
      '<div style="display:flex;gap:5px;flex-wrap:wrap">' +
        '<button class="btn sm primary" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-task="' + mdEsc(task.id) + '">' + mdEsc(mdText('一键发布 (绑定 #' + task.id + ')', 'Deploy (Task #' + task.id + ')')) + '</button>' +
        '<button class="btn sm" type="button" data-md-config="' + mdEsc(key) + '">' + mdEsc(mdText('配置', 'Config')) + '</button>' +
        '<a class="btn sm" href="/_deploy/page/' + encodeURIComponent(key) + '" target="_blank" rel="noopener">' + mdEsc(mdText('进度页', 'Progress')) + '</a>' +
      '</div>';
    wb.appendChild(bar);
  }

  function mdOpenConfigModal(projectKey, preDetected){
    var regProjects = (state && state.hubProjects && state.hubProjects.items) || [];
    var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
    var initialKey = String(projectKey || gp || '').trim();
    if (!initialKey && regProjects.length) {
      var firstUnmanaged = regProjects.find(function(p){ return p && p.key && !mdState.byKey[p.key]; });
      initialKey = (firstUnmanaged && firstUnmanaged.key) || (regProjects[0] && regProjects[0].key) || '';
    }
    var prof = (initialKey && mdState.byKey[initialKey]) || {};
    var regMatch = regProjects.find(function(p){ return p && p.key === initialKey; }) || {};
    var projOpts = regProjects.map(function(p){
      return '<option value="' + mdEsc(p.key) + '"' + (p.key === initialKey ? ' selected' : '') + '>' + mdEsc((p.label || p.key) + ' (' + p.key + ')') + '</option>';
    }).join('');
    var root = $('modal-root');
    if (!root) return;
    root.innerHTML =
      '<div class="modal" style="max-width:640px;width:94vw">' +
        '<div class="folder-head">' +
          '<div class="folder-title">' + mdEsc(mdText('配置通用网关托管发布流水线', 'Configure Managed Deploy Pipeline')) + '</div>' +
          '<button class="btn sm" type="button" data-zoom-close>' + mdEsc(mdText('关闭', 'Close')) + '</button>' +
        '</div>' +
        '<form id="md-cfg-form" class="form-grid" style="margin-top:10px">' +
          '<div class="md-detect-banner" id="md-detect-banner">' +
            '<div class="md-detect-head">' +
              '<div class="md-detect-title" id="md-detect-title">' + mdEsc(mdText('正在分析项目目录与端口配置…', 'Inspecting project stack & port…')) + '</div>' +
              '<button class="btn sm" type="button" id="md-cfg-redetect">' + mdEsc(mdText('重新智能识别', 'Re-detect')) + '</button>' +
            '</div>' +
            '<div class="md-port-chips" id="md-port-chips" style="display:none"></div>' +
          '</div>' +
          '<div class="field"><label>Project Key</label>' +
            (regProjects.length && !projectKey && !gp
              ? '<select id="md-f-key">' + projOpts + '</select>'
              : '<input id="md-f-key" value="' + mdEsc(initialKey) + '" placeholder="my-service" required' + (gp ? (' disabled data-global-locked="1" title="' + mdEsc(gpLockTitle(gp)) + '"') : '') + '>') +
          '</div>' +
          '<div class="field"><label>' + mdEsc(mdText('进度页显示名称', 'Display Name')) + '</label><input id="md-f-name" value="' + mdEsc(prof.displayName || regMatch.label || initialKey) + '" placeholder="My Service"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('上游主机', 'Upstream Host')) + '</label><input id="md-f-host" value="' + mdEsc(prof.upstreamHost || '127.0.0.1') + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('上游端口', 'Upstream Port')) + '</label><input id="md-f-port" type="number" value="' + mdEsc(prof.upstreamPort || 8080) + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('健康检查路径', 'Health Path')) + '</label><input id="md-f-health" value="' + mdEsc(prof.healthPath || '/health') + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('独立托管反代端口 (0=关闭)', 'Proxy Port (0=off)')) + '</label><input id="md-f-proxy" type="number" value="' + mdEsc(prof.proxyPort || 0) + '"></div>' +
          '<div class="field full"><label>' + mdEsc(mdText('项目访问 URL (可选，留空自动识别本地端口)', 'App URL (optional, auto-detected if blank)')) + '</label><input id="md-f-appurl" value="' + mdEsc(prof.appUrl || '') + '" placeholder="http://127.0.0.1:5173/"></div>' +
          '<div class="field full"><label>' + mdEsc(mdText('发布脚本路径 (优先执行，留空则按分步命令执行)', 'Deploy Script (optional)')) + '</label><input id="md-f-script" value="' + mdEsc(prof.deployScript || '') + '" placeholder=".allharness/gateway_deploy.py"></div>' +
          '<div class="field full"><label>' + mdEsc(mdText('构建命令 (buildCmd)', 'Build Command')) + '</label><input id="md-f-build" value="' + mdEsc(prof.buildCmd || '') + '" placeholder="npm run build / mvn -DskipTests package"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('停服命令 (stopCmd)', 'Stop Command')) + '</label><input id="md-f-stop" value="' + mdEsc(prof.stopCmd || '') + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('启服/重启命令 (restartCmd)', 'Restart / Start Command')) + '</label><input id="md-f-restart" value="' + mdEsc(prof.restartCmd || prof.startCmd || '') + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('零停机前置预检命令 (precheckCmd)', 'Precheck Gate Command')) + '</label><input id="md-f-precheck" value="' + mdEsc(prof.precheckCmd || '') + '" placeholder="pytest -q / npm test"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('失败回滚命令 (rollbackCmd)', 'Rollback Command')) + '</label><input id="md-f-rollback" value="' + mdEsc(prof.rollbackCmd || '') + '" placeholder="git checkout $ALLHARNESS_PREV_GOOD_COMMIT && ..."></div>' +
          '<div class="field"><label>' + mdEsc(mdText('单步超时秒数 (stepTimeoutSec)', 'Step Timeout (sec)')) + '</label><input id="md-f-steptimeout" type="number" min="10" max="3600" value="' + mdEsc(prof.stepTimeoutSec || 300) + '"></div>' +
          '<div class="field" style="justify-content:flex-end"><label style="display:flex;align-items:center;gap:6px;cursor:pointer;height:34px"><input type="checkbox" id="md-f-autorollback"' + (prof.autoRollback !== false ? ' checked' : '') + ' style="width:auto;margin:0"> <span>' + mdEsc(mdText('探活失败时自动执行回滚保护', 'Auto-rollback on healthcheck failure')) + '</span></label></div>' +
          '<div class="field full" style="display:flex;gap:8px;justify-content:flex-end;margin-top:6px">' +
            '<button class="btn sm" type="button" id="md-cfg-save-inject">' + mdEsc(mdText('保存并注入启动脚本', 'Save & Inject Scripts')) + '</button>' +
            '<button class="btn primary" type="submit">' + mdEsc(mdText('保存配置', 'Save Profile')) + '</button>' +
          '</div>' +
        '</form>' +
      '</div>';
    root.classList.add('open');

    function renderDetectBanner(detected, hasSaved){
      var titleEl = $('md-detect-title');
      var chipsEl = $('md-port-chips');
      if (!titleEl || !chipsEl) return;
      if (!detected || !detected.stack) {
        titleEl.innerHTML = mdEsc(hasSaved ? mdText('已加载已保存托管配置，可点击右侧重新识别端口', 'Loaded saved profile') : mdText('未获取到识别信息，请手动填写或点击重新识别', 'No auto-detection info'));
        chipsEl.style.display = 'none';
        return;
      }
      var curPort = Number(($('md-f-port') && $('md-f-port').value) || 0);
      var portMsg = detected.portDetected
        ? mdText('识别端口 :', 'Detected port :') + detected.upstreamPort + ' (' + (detected.portSource || '') + ')'
        : mdText('未从文件匹配到明确端口，使用栈默认 :', 'Using stack default :') + (detected.upstreamPort || 8080);
      titleEl.innerHTML = '<span class="chip blue">' + mdEsc(detected.stack) + '</span>' +
        '<span>' + mdEsc(portMsg) + '</span>' +
        (hasSaved ? '<span class="chip">' + mdEsc(mdText('已有配置', 'Saved')) + '</span>' : '');
      var cands = Array.isArray(detected.portCandidates) ? detected.portCandidates : [];
      if (cands.length) {
        chipsEl.style.display = 'flex';
        chipsEl.innerHTML = '<span class="dim" style="font-size:11px">' + mdEsc(mdText('候选端口:', 'Candidates:')) + '</span>' +
          cands.map(function(c){
            var pNum = Number(c.port || 0);
            return '<button type="button" class="md-port-chip' + (pNum === curPort ? ' active' : '') + '" data-md-pick-port="' + pNum + '">' +
              ':' + pNum + ' <small>' + mdEsc(c.source || '') + '</small>' +
            '</button>';
          }).join('');
      } else {
        chipsEl.style.display = 'none';
        chipsEl.innerHTML = '';
      }
    }

    function applyDetected(detected, forceOverwrite){
      if (!detected) return;
      if (forceOverwrite) {
        if (detected.upstreamHost) $('md-f-host').value = detected.upstreamHost;
        if (detected.upstreamPort) $('md-f-port').value = detected.upstreamPort;
        if (detected.healthPath) $('md-f-health').value = detected.healthPath;
        $('md-f-script').value = detected.deployScript || '';
        $('md-f-build').value = detected.buildCmd || '';
        $('md-f-stop').value = detected.stopCmd || '';
        $('md-f-restart').value = detected.restartCmd || detected.startCmd || '';
      }
      renderDetectBanner(detected, !forceOverwrite && !!mdState.byKey[($('md-f-key').value || '').trim()]);
    }

    function applySaved(saved, displayNameFallback){
      if (!saved) return;
      $('md-f-name').value = saved.displayName || displayNameFallback || '';
      $('md-f-host').value = saved.upstreamHost || '127.0.0.1';
      $('md-f-port').value = saved.upstreamPort || 8080;
      $('md-f-health').value = saved.healthPath || '/health';
      $('md-f-proxy').value = saved.proxyPort || 0;
      if ($('md-f-appurl')) $('md-f-appurl').value = saved.appUrl || '';
      $('md-f-script').value = saved.deployScript || '';
      $('md-f-build').value = saved.buildCmd || '';
      $('md-f-stop').value = saved.stopCmd || '';
      $('md-f-restart').value = saved.restartCmd || saved.startCmd || '';
      if ($('md-f-precheck')) $('md-f-precheck').value = saved.precheckCmd || '';
      if ($('md-f-rollback')) $('md-f-rollback').value = saved.rollbackCmd || '';
      if ($('md-f-steptimeout')) $('md-f-steptimeout').value = saved.stepTimeoutSec || 300;
      if ($('md-f-autorollback')) $('md-f-autorollback').checked = saved.autoRollback !== false;
    }

    function runDetect(targetKey, forceOverwrite){
      if (!targetKey) {
        renderDetectBanner(null, false);
        return;
      }
      var titleEl = $('md-detect-title');
      if (titleEl) titleEl.textContent = mdText('正在扫描项目目录识别端口…', 'Scanning project directory…');
      mdApi('/' + encodeURIComponent(targetKey) + '/detect', 'GET', null, 8000).then(function(res){
        if (res && res.ok && res.body && res.body.ok) {
          var b = res.body;
          var saved = mdState.byKey[targetKey] || b.profile || null;
          if (!saved || forceOverwrite) {
            if (b.displayName && !$('md-f-name').value.trim()) $('md-f-name').value = b.displayName;
            applyDetected(b.detected, true);
          } else {
            renderDetectBanner(b.detected, true);
          }
        } else {
          renderDetectBanner(null, !!mdState.byKey[targetKey]);
        }
      }).catch(function(){
        renderDetectBanner(null, !!mdState.byKey[targetKey]);
      });
    }

    var keyEl = $('md-f-key');
    if (keyEl && keyEl.tagName === 'SELECT') {
      keyEl.addEventListener('change', function(){
        var k = (keyEl.value || '').trim();
        var reg = regProjects.find(function(p){ return p && p.key === k; }) || {};
        var saved = mdState.byKey[k] || null;
        if (saved) {
          applySaved(saved, reg.label || k);
          runDetect(k, false);
        } else {
          $('md-f-name').value = reg.label || k;
          $('md-f-proxy').value = 0;
          runDetect(k, true);
        }
      });
    }

    var redetectBtn = $('md-cfg-redetect');
    if (redetectBtn) {
      redetectBtn.addEventListener('click', function(){
        var k = ($('md-f-key').value || '').trim();
        runDetect(k, true);
      });
    }

    var chipsWrap = $('md-port-chips');
    if (chipsWrap) {
      chipsWrap.addEventListener('click', function(ev){
        var btn = ev.target && ev.target.closest ? ev.target.closest('[data-md-pick-port]') : null;
        if (!btn) return;
        var p = Number(btn.getAttribute('data-md-pick-port') || 0);
        if (p > 0 && $('md-f-port')) {
          $('md-f-port').value = p;
          Array.prototype.forEach.call(chipsWrap.querySelectorAll('.md-port-chip'), function(el){
            el.classList.toggle('active', Number(el.getAttribute('data-md-pick-port')) === p);
          });
        }
      });
    }

    if (preDetected && !prof.projectKey) {
      applyDetected(preDetected, true);
    } else if (initialKey) {
      runDetect(initialKey, !prof.projectKey);
    } else {
      renderDetectBanner(null, false);
    }

    function collect(){
      var cmdRestart = ($('md-f-restart').value || '').trim();
      return {
        projectKey: ($('md-f-key').value || '').trim(),
        displayName: ($('md-f-name').value || '').trim(),
        upstreamHost: ($('md-f-host').value || '127.0.0.1').trim(),
        upstreamPort: Number($('md-f-port').value || 0),
        healthPath: ($('md-f-health').value || '/health').trim(),
        proxyPort: Number($('md-f-proxy').value || 0),
        appUrl: ($('md-f-appurl') && $('md-f-appurl').value || '').trim(),
        deployScript: ($('md-f-script').value || '').trim(),
        buildCmd: ($('md-f-build').value || '').trim(),
        stopCmd: ($('md-f-stop').value || '').trim(),
        startCmd: cmdRestart,
        restartCmd: cmdRestart,
        precheckCmd: ($('md-f-precheck') && $('md-f-precheck').value || '').trim(),
        rollbackCmd: ($('md-f-rollback') && $('md-f-rollback').value || '').trim(),
        stepTimeoutSec: Number(($('md-f-steptimeout') && $('md-f-steptimeout').value) || 300),
        autoRollback: $('md-f-autorollback') ? !!$('md-f-autorollback').checked : true,
        enabled: true
      };
    }

    function save(alsoInject){
      var data = collect();
      if (!data.projectKey) { logOp(mdText('请填写 Project Key', 'Project Key is required'), true); return; }
      mdApi('/' + encodeURIComponent(data.projectKey) + '/configure', 'POST', data).then(function(res){
        if (!res.ok || !(res.body && res.body.ok)) {
          logOp((res.body && res.body.error) || 'configure failed', true);
          return false;
        }
        logOp(mdText('已保存托管发布配置: ', 'Saved managed deploy profile: ') + data.projectKey);
        if (alsoInject) {
          return mdApi('/' + encodeURIComponent(data.projectKey) + '/inject', 'POST', Object.assign({actor: operator()}, data)).then(function(ir){
            if (ir.ok && ir.body && ir.body.ok) logOp(mdText('已注入网关启动脚本: ', 'Injected deploy scripts: ') + (ir.body.files || []).join(', '));
            else logOp((ir.body && ir.body.error) || 'inject failed', true);
            return true;
          });
        }
        return true;
      }).then(function(ok){
        if (!ok) return;
        root.classList.remove('open');
        root.innerHTML = '';
        mdState.activeTab = data.projectKey;
        mdRefreshProfiles(false);
        mdRefreshRuntime(true);
        try { window.dispatchEvent(new CustomEvent('cockpit:projects-updated', { detail: { projectKey: data.projectKey } })); } catch (e) {}
      });
    }

    $('md-cfg-form').addEventListener('submit', function(ev){ ev.preventDefault(); save(false); });
    $('md-cfg-save-inject').addEventListener('click', function(){ save(true); });
  }

  function mdTrigger(key, opts){
    opts = opts || {};
    var body = {
      agent: typeof operator === 'function' ? operator() : 'operator',
      mode: opts.mode || 'deploy',
      dryRun: !!opts.dryRun,
      note: opts.taskId ? ('Task #' + opts.taskId + ' 联动发布') : 'Cockpit 一键托管发布'
    };
    if (opts.taskId) body.taskId = Number(opts.taskId);
    mdApi('/' + encodeURIComponent(key) + '/trigger', 'POST', body).then(function(res){
      var b = (res && res.body) || {};
      if (res && res.ok && b.ok) {
        logOp(mdText('已触发托管发布 #' + b.runId + ' (' + key + ')', 'Triggered managed deploy #' + b.runId + ' (' + key + ')'));
        mdState.activeTab = key;
        if (typeof switchView === 'function' && state && state.view !== 'ops') {
          switchView('ops');
        }
        mdRefreshProfiles(false);
        setTimeout(function(){ mdRefreshDetail(key); }, 800);
      } else {
        logOp(b.error || ('HTTP ' + (res && res.status)), true);
      }
    });
  }

  function mdInject(key){
    mdApi('/' + encodeURIComponent(key) + '/inject', 'POST', {actor: typeof operator === 'function' ? operator() : 'operator'}).then(function(res){
      var b = (res && res.body) || {};
      if (res && res.ok && b.ok) {
        logOp(mdText('已向 ' + key + ' 注入启动脚本: ', 'Injected scripts into ' + key + ': ') + (b.files || []).join(', '));
        mdRefreshProfiles(false);
      } else {
        logOp(b.error || ('HTTP ' + (res && res.status)), true);
      }
    });
  }

  function mdCancel(key){
    mdApi('/' + encodeURIComponent(key) + '/cancel', 'POST', {}).then(function(res){
      var b = (res && res.body) || {};
      if (res && res.ok && b.ok) logOp(mdText('已发送取消指令: ', 'Cancelled managed deploy: ') + key);
      else logOp(b.error || 'cancel failed', true);
      mdRefreshDetail(key);
    });
  }

  function mdConfirmStop(key, opts){
    if (!key) return;
    opts = opts || {};
    var prof = mdState.byKey[key] || null;
    var rt = mdState.runtimeByKey[key] || null;
    var hpItems = (typeof state !== 'undefined' && state && state.hubProjects && state.hubProjects.items) || [];
    var proj = hpItems.find(function(item){ return item && item.key === key; }) || {};
    var label = (prof && prof.displayName) || proj.label || (rt && rt.displayName) || key;
    var isRunning = !!(rt && rt.running);
    var portNum = (rt && rt.upstreamPort) || (prof && prof.upstreamPort) || 0;
    var runObj = (prof && prof.activeRun) || null;
    var isDeploying = !!(runObj && runObj.status === 'running') || !!opts.activeRunBlocking;
    var stopCmd = (prof && prof.stopCmd) || (rt && rt.stopCmd) || '';
    var root = $('modal-root');
    if (!root) {
      mdProjectLifecycle(key, 'stop', { force: !!opts.suggestForce });
      return;
    }
    var warnMsg = opts.reason || (isDeploying ? mdText('当前存在进行中的托管发布批次，直接停止会打断发布流程。', 'A managed deploy run is currently active.') : '');
    var forceChecked = !!(opts.suggestForce || isDeploying);
    var forceLabel = isDeploying
      ? mdText('同时取消进行中的托管发布并强制停止 (force)', 'Cancel active deploy and force stop')
      : mdText('强制停止（若端口被外部进程占用则按已配置端口强制清理）', 'Force stop (terminate process on configured port if needed)');

    root.innerHTML =
      '<div class="modal" style="max-width:480px;width:92vw">' +
        '<div class="folder-head">' +
          '<div class="folder-title">' + mdEsc(mdText('确认停止项目服务', 'Confirm Stop Project')) + '</div>' +
          '<button class="btn sm" type="button" data-zoom-close>' + mdEsc(mdText('关闭', 'Close')) + '</button>' +
        '</div>' +
        '<div class="md-dora-grid" style="margin-top:10px;grid-template-columns:repeat(2,minmax(0,1fr))">' +
          '<div class="md-dora-tile"><small>' + mdEsc(mdText('目标项目', 'Target Project')) + '</small><b>' + mdEsc(label + ' (' + key + ')') + '</b></div>' +
          '<div class="md-dora-tile"><small>' + mdEsc(mdText('当前运行态', 'Runtime State')) + '</small><b>' + mdEsc((isRunning ? mdText('运行中', 'Running') : mdText('未运行/待清理', 'Stopped')) + (portNum ? ' · :' + portNum : '')) + '</b></div>' +
        '</div>' +
        '<div class="dim" style="font-size:12px;line-height:1.55;margin:6px 0">' +
          mdEsc(stopCmd ? (mdText('将执行停服命令: ', 'Will run stopCmd: ') + stopCmd) : mdText('将终止网关托管子进程树，并清理归属该项目目录的监听端口进程（自动跳过网关与数据库等系统端口）。', 'Will terminate managed process tree and matching project listeners (protecting gateway & system ports).')) +
        '</div>' +
        (warnMsg ? ('<div class="md-stop-warn">' + mdEsc(warnMsg) + '</div>') : '') +
        '<label class="md-stop-opt"><input type="checkbox" id="md-stop-force-chk"' + (forceChecked ? ' checked' : '') + '> <span>' + mdEsc(forceLabel) + '</span></label>' +
        '<div style="display:flex;justify-content:flex-end;gap:8px;margin-top:12px">' +
          '<button class="btn sm pj-btn" type="button" data-zoom-close>' + mdEsc(mdText('取消', 'Cancel')) + '</button>' +
          '<button class="btn sm red pj-btn" type="button" data-md-confirm-stop="' + mdEsc(key) + '">' + mdIcon('stop') + '<span>' + mdEsc(mdText('确认停止', 'Stop Service')) + '</span></button>' +
        '</div>' +
      '</div>';
    root.classList.add('open');
  }

  function mdProjectLifecycle(key, action, opts){
    if (!key || !action || mdState.actionBusy[key]) return;
    opts = opts || {};
    mdState.actionBusy[key] = action;
    mdPatchHubProjects();
    mdPatchDeployPanel();
    var opActor = typeof operator === 'function' ? operator() : 'operator';
    mdApi('/' + encodeURIComponent(key) + '/' + encodeURIComponent(action), 'POST', {
      actor: opActor,
      force: !!opts.force
    }, 35000).then(function(res){
      delete mdState.actionBusy[key];
      var b = (res && res.body) || {};
      if (res && res.ok && b.ok) {
        if (b.runtime) mdState.runtimeByKey[key] = b.runtime;
        logOp(b.message || mdText('操作成功: ' + key, 'Success: ' + key));
        mdPatchHubProjects();
        mdPatchDeployPanel();
        mdRefreshRuntime(true);
        if (mdState.activeTab === key) mdRefreshDetail(key);
        if (action === 'start' || action === 'restart' || action === 'stop') {
          setTimeout(function(){
            mdRefreshRuntime(true);
            if (mdState.activeTab === key) mdRefreshDetail(key);
          }, 1200);
        }
        try { window.dispatchEvent(new CustomEvent('cockpit:projects-updated', { detail: { projectKey: key } })); } catch (e) {}
      } else {
        logOp(b.error || b.message || ('HTTP ' + (res && res.status)), true);
        mdPatchHubProjects();
        mdPatchDeployPanel();
        if (b.needsConfig) {
          mdOpenConfigModal(key);
        } else if (action === 'stop' && (b.activeRunBlocking || b.stillRunning)) {
          mdConfirmStop(key, {
            suggestForce: true,
            activeRunBlocking: !!b.activeRunBlocking,
            reason: b.error || b.message || ''
          });
        }
      }
    }).catch(function(err){
      delete mdState.actionBusy[key];
      mdPatchHubProjects();
      mdPatchDeployPanel();
      logOp((err && err.message) || mdText('服务操作失败', 'Lifecycle action failed'), true);
    });
  }

  // Wrap existing Cockpit render & import hooks cleanly without modifying cockpit.html
  if (typeof renderDeploy === 'function') {
    var _origRenderDeploy = renderDeploy;
    renderDeploy = function(){
      _origRenderDeploy.apply(this, arguments);
      mdPatchDeployPanel();
    };
  }
  if (typeof renderHubProjects === 'function') {
    var _origRenderHubProjects = renderHubProjects;
    renderHubProjects = function(){
      _origRenderHubProjects.apply(this, arguments);
      mdPatchHubProjects();
    };
  }
  if (typeof renderWorkbench === 'function') {
    var _origRenderWorkbench = renderWorkbench;
    renderWorkbench = function(){
      _origRenderWorkbench.apply(this, arguments);
      mdPatchWorkbench();
    };
  }
  if (typeof hubImport === 'function') {
    hubImport = function(){
      var pathEl = $('hub-project-path');
      var labelEl = $('hub-project-label');
      var path = (pathEl && pathEl.value || '').trim();
      if (!path) { logOp(t('hub.pathRequired'), true); return; }
      var autoEl = $('md-auto-cfg-after-import');
      var wantAuto = autoEl ? !!autoEl.checked : true;
      postBoard('projects/import', {path: path, label: (labelEl && labelEl.value || '').trim(), actor: operator()}).then(function(res){
        var b = (res && res.body) || {};
        if (res && res.ok && b.ok) {
          var projKey = (b.project && b.project.key) || '';
          var det = b.detectedDeploy || null;
          var detMsg = det && det.stack
            ? (' [' + det.stack + (det.portDetected ? (', :' + det.upstreamPort + ' ← ' + det.portSource) : '') + ']')
            : '';
          logOp(t('hub.imported', {project: projKey || path}) + detMsg);
          if (pathEl) pathEl.value = '';
          if (labelEl) labelEl.value = '';
          if (b.project) state.hubSelectedProject = b.project.key;
          refreshHub(false);
          refreshCore(true);
          mdRefreshRuntime(true);
          try { window.dispatchEvent(new CustomEvent('cockpit:projects-updated', { detail: { projectKey: projKey } })); } catch (e) {}
          mdRefreshProfiles(true).then(function(){
            if (wantAuto && projKey) {
              mdOpenConfigModal(projKey, det);
            }
          });
        } else {
          logOp((b.error || ('HTTP ' + (res && res.status))), true);
          refreshHub(false);
          refreshCore(true);
        }
      });
    };
  }

  document.addEventListener('click', function(ev){
    var t = ev.target;
    if (!t || !t.closest) return;
    var tab = t.closest('[data-md-tab]');
    if (tab) {
      ev.preventDefault(); ev.stopPropagation();
      if (typeof gpIsLocked === 'function' && gpIsLocked()) return;
      mdState.activeTab = tab.getAttribute('data-md-tab') || 'primary';
      mdPatchDeployPanel();
      mdRefreshDetail(mdState.activeTab);
      return;
    }
    var pfBtn = t.closest('[data-md-preflight]');
    if (pfBtn) {
      ev.preventDefault(); ev.stopPropagation();
      mdRunPreflight(pfBtn.getAttribute('data-md-preflight'));
      return;
    }
    var hpBtn = t.closest('[data-md-hist-page]');
    if (hpBtn) {
      ev.preventDefault(); ev.stopPropagation();
      mdLoadHistory(hpBtn.getAttribute('data-md-hist-key') || 'primary', Number(hpBtn.getAttribute('data-md-hist-page') || 1));
      return;
    }
    var rdRow = t.closest('[data-md-run-detail]');
    if (rdRow) {
      ev.preventDefault(); ev.stopPropagation();
      mdOpenRunModal(rdRow.getAttribute('data-md-run-detail'));
      return;
    }
    var cfg = t.closest('[data-md-config]');
    if (cfg) {
      ev.preventDefault(); ev.stopPropagation();
      mdOpenConfigModal(cfg.getAttribute('data-md-config') || '');
      return;
    }
    var inj = t.closest('[data-md-inject]');
    if (inj) {
      ev.preventDefault(); ev.stopPropagation();
      mdInject(inj.getAttribute('data-md-inject'));
      return;
    }
    var trg = t.closest('[data-md-trigger]');
    if (trg) {
      ev.preventDefault(); ev.stopPropagation();
      mdTrigger(trg.getAttribute('data-md-trigger'), {
        mode: trg.getAttribute('data-md-mode') || 'deploy',
        dryRun: trg.getAttribute('data-md-dry') === '1',
        taskId: trg.getAttribute('data-md-task') || ''
      });
      return;
    }
    var cnl = t.closest('[data-md-cancel]');
    if (cnl) {
      ev.preventDefault(); ev.stopPropagation();
      mdCancel(cnl.getAttribute('data-md-cancel'));
      return;
    }
    var cstop = t.closest('[data-md-confirm-stop]');
    if (cstop) {
      ev.preventDefault(); ev.stopPropagation();
      var stopKey = cstop.getAttribute('data-md-confirm-stop');
      var forceEl = $('md-stop-force-chk');
      var forceVal = !!(forceEl && forceEl.checked);
      var mRoot = $('modal-root');
      if (mRoot) {
        mRoot.classList.remove('open');
        mRoot.innerHTML = '';
      }
      mdProjectLifecycle(stopKey, 'stop', { force: forceVal });
      return;
    }
    var lc = t.closest('[data-pj-lifecycle]');
    if (lc) {
      ev.preventDefault(); ev.stopPropagation();
      var lcKey = lc.getAttribute('data-pj-key');
      var lcAct = lc.getAttribute('data-pj-lifecycle');
      if (lcAct === 'stop') mdConfirmStop(lcKey);
      else mdProjectLifecycle(lcKey, lcAct);
      return;
    }
    var cpy = t.closest('[data-pj-copy]');
    if (cpy) {
      ev.preventDefault(); ev.stopPropagation();
      mdCopyText(cpy.getAttribute('data-pj-copy'));
      return;
    }
    if (t.closest('#pj-refresh-runtime')) {
      ev.preventDefault(); ev.stopPropagation();
      mdRefreshRuntime(true);
      return;
    }
    if (t.closest('.pj-url-link, .pj-extra-url, .pj-foot a')) {
      ev.stopPropagation();
      return;
    }
  });

  window.addEventListener('cockpit:viewchange', function(ev){
    var v = ev && ev.detail && ev.detail.view;
    if (v === 'ops' || v === 'projects' || v === 'tasks') mdRefreshProfiles(false);
    if (v === 'ops') {
      mdRefreshRuntime(false);
      mdRefreshDetail(mdState.activeTab);
    }
    if (v === 'projects') mdRefreshRuntime(false);
  });
  window.addEventListener('cockpit:projectchange', function(ev){
    var gp = (ev && ev.detail && ev.detail.project) || '';
    if (!gp) mdState.activeTab = 'primary';
    mdPatchDeployPanel();
    if (gp && mdState.byKey[gp]) mdRefreshDetail(gp);
  });

  setTimeout(function(){
    mdInjectImportOption();
    mdRefreshProfiles(false);
    mdRefreshRuntime(false);
    mdLoadHistory('primary', 1);
  }, 900);
  mdState.pollTimer = setInterval(function(){
    if (document.hidden) return;
    if (typeof state !== 'undefined' && state.view === 'ops' && mdState.activeTab !== 'primary') {
      mdRefreshDetail(mdState.activeTab);
    }
    if (typeof state !== 'undefined' && state.view === 'projects') {
      mdRefreshRuntime(false);
    }
  }, 6000);
})();
