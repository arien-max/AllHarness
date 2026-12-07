/* Universal Multi-Project Agent Trace Center (#view-ops -> Main-site Adapters -> #engine-panel) */
(function(){
  'use strict';
  if (typeof window === 'undefined' || window.__agentTraceLoaded) return;
  window.__agentTraceLoaded = true;

  var atState = {
    page: 1,
    pageSize: 10,
    total: 0,
    pages: 1,
    project: 'all',
    actor: 'all',
    status: 'all',
    q: '',
    items: [],
    facets: { projects: [], actors: [], statuses: [] },
    adapters: [],
    loading: false,
    error: '',
    fallbackMainSite: false
  };

  function atText(zh, en) {
    if (typeof state !== 'undefined' && state.lang === 'en') return en;
    if (typeof state !== 'undefined' && state.lang === 'both') return zh + ' / ' + en;
    return zh;
  }

  function atEsc(s) {
    return typeof esc === 'function' ? esc(s) : String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function atHeaders(json) {
    var h = typeof headers === 'function' ? Object.assign({}, headers()) : {};
    if (json) h['Content-Type'] = 'application/json';
    return h;
  }

  function atAuthToken() {
    try { return localStorage.getItem('token') || ''; } catch (e) { return ''; }
  }

  function atFmtDur(ms) {
    var n = Number(ms || 0);
    if (!n || n < 0) return '--';
    return n < 1000 ? (n + 'ms') : ((n / 1000).toFixed(1) + 's');
  }

  function atFmtTime(ts) {
    var n = Number(ts || 0);
    if (!n) return '--';
    try {
      var d = new Date(n);
      var hh = String(d.getHours()).padStart(2, '0');
      var mm = String(d.getMinutes()).padStart(2, '0');
      var ss = String(d.getSeconds()).padStart(2, '0');
      return (d.getMonth() + 1) + '/' + d.getDate() + ' ' + hh + ':' + mm + ':' + ss;
    } catch (e) { return '--'; }
  }

  function atStatusTone(st) {
    var s = String(st || '').toLowerCase();
    if (s === 'completed' || s === 'success' || s === 'ok') return 'ok';
    if (s === 'running') return 'run';
    if (s === 'degraded' || s === 'partial') return 'warn';
    if (s === 'error' || s === 'failed') return 'bad';
    return '';
  }

  function atStatusLabel(st) {
    var s = String(st || '').toLowerCase();
    var map = {
      completed: atText('完成', 'COMPLETED'),
      running: atText('运行中', 'RUNNING'),
      degraded: atText('有失败', 'DEGRADED'),
      partial: atText('收尾', 'PARTIAL'),
      error: atText('异常', 'ERROR'),
      failed: atText('失败', 'FAILED')
    };
    return map[s] || (s ? s.toUpperCase() : '--');
  }

  function atActorInfo(row) {
    var a = (row && row.actor) || {};
    var uid = String(a.userId || a.id || (row && row.userId) || '').trim();
    var uname = String(a.username || (row && row.username) || '').trim();
    var dname = String(a.displayName || (row && row.userDisplayName) || '').trim();
    var op = String((row && row.operator) || '').trim();
    var role = String(a.role || (row && row.actorRole) || '').trim();
    var label = String(a.label || (row && row.actorLabel) || dname || uname || (uid ? ('#' + uid) : '') || op || 'system').trim();
    var subParts = [];
    if (uname && uname !== label) subParts.push('@' + uname);
    if (uid) subParts.push('#' + uid);
    if (role) subParts.push(role);
    var initial = (label || 'A').slice(0, 1).toUpperCase();
    return { label: label, sub: subParts.join(' · ') || (op && op !== label ? op : ''), initial: initial, uid: uid, uname: uname, role: role };
  }

  function atUpdateCardMeta() {
    var panel = document.getElementById('engine-panel');
    if (!panel || !panel.parentElement) return;
    var meta = panel.parentElement.querySelector('.card-meta');
    if (!meta) return;
    meta.textContent = atText('多项目通用 · ' + atState.total + ' 条', 'MULTI-PROJECT · ' + atState.total + ' RUNS');
  }

  function atLoad(resetPage) {
    if (resetPage) atState.page = 1;
    if (typeof gpIsLocked === 'function' && gpIsLocked()) {
      atState.project = gpGetProject();
    }
    atState.loading = true;
    atState.error = '';
    atRender();

    var qs = [
      'page=' + encodeURIComponent(atState.page),
      'pageSize=' + encodeURIComponent(atState.pageSize),
      'project=' + encodeURIComponent(atState.project || 'all'),
      'actor=' + encodeURIComponent(atState.actor || 'all'),
      'status=' + encodeURIComponent(atState.status || 'all')
    ];
    if (atState.q) qs.push('q=' + encodeURIComponent(atState.q));

    return fetchJson('/_board/api/traces?' + qs.join('&'), { headers: atHeaders(false) }, 7000)
      .then(function(res) {
        atState.loading = false;
        if (res && res.ok && res.body && res.body.ok) {
          var b = res.body;
          atState.items = b.items || [];
          atState.total = Number(b.total || 0);
          atState.page = Number(b.page || 1);
          atState.pages = Math.max(1, Number(b.pages || 1));
          atState.facets = b.facets || { projects: [], actors: [], statuses: [] };
          atState.fallbackMainSite = false;
          var defProj = atDefaultProject();
          if (atState.total === 0 && atAuthToken() && (atState.project === 'all' || atState.project === defProj) && !atState.q && atState.actor === 'all' && atState.status === 'all') {
            return atLoadMainSiteFallback();
          }
          atRender();
          return;
        }
        atState.error = (res && res.body && res.body.error) || ('HTTP ' + (res && res.status || 'err'));
        atRender();
      })
      .catch(function(err) {
        atState.loading = false;
        atState.error = (err && err.message) || 'network error';
        atRender();
      });
  }

  function atLoadMainSiteFallback() {
    var tok = atAuthToken();
    if (!tok) { atRender(); return Promise.resolve(); }
    var qs = 'page=' + encodeURIComponent(atState.page) + '&pageSize=' + encodeURIComponent(atState.pageSize) +
      '&status=' + encodeURIComponent(atState.status || 'all') +
      (atState.actor && atState.actor !== 'all' ? '&operator=' + encodeURIComponent(atState.actor) : '') +
      (atState.q ? '&keyword=' + encodeURIComponent(atState.q) : '');
    return fetchJson('/api/engine-trace/runs/page?' + qs, { headers: { Authorization: 'Bearer ' + tok } }, 7000)
      .then(function(res) {
        var body = res && res.body;
        var data = (body && body.data) || body;
        if (res && res.ok && data && Array.isArray(data.items)) {
          var defProj = atDefaultProject();
          atState.items = data.items.map(function(r) {
            return Object.assign({ project: defProj, source: 'main-site' }, r);
          });
          atState.total = Number(data.total || atState.items.length);
          atState.page = Number(data.page || 1);
          atState.pages = Math.max(1, Number(data.pages || 1));
          atState.fallbackMainSite = true;
        }
        atRender();
      }).catch(function() { atRender(); });
  }

  function atDefaultProject() {
    var st = typeof window !== 'undefined' ? window.state : null;
    return (st && (st.defaultProject || st.project)) || 'default';
  }

  function atRender() {
    var panel = document.getElementById('engine-panel');
    if (!panel) return;
    atUpdateCardMeta();

    var projOpts = ['<option value="all">' + atEsc(atText('全部项目', 'All projects')) + '</option>'];
    var seenProj = { all: true };
    ((atState.facets && atState.facets.projects) || []).forEach(function(p) {
      if (!p || !p.key || seenProj[p.key]) return;
      seenProj[p.key] = true;
      projOpts.push('<option value="' + atEsc(p.key) + '"' + (atState.project === p.key ? ' selected' : '') + '>' + atEsc(p.key + ' (' + p.count + ')') + '</option>');
    });
    if (atState.project && !seenProj[atState.project]) {
      projOpts.push('<option value="' + atEsc(atState.project) + '" selected>' + atEsc(atState.project) + '</option>');
    }

    var actorOpts = ['<option value="all">' + atEsc(atText('全部用户', 'All users')) + '</option>'];
    var seenActor = { all: true };
    ((atState.facets && atState.facets.actors) || []).forEach(function(a) {
      if (!a || !a.key || seenActor[a.key]) return;
      seenActor[a.key] = true;
      var txt = a.label + (a.username && a.username !== a.label ? (' (@' + a.username + ')') : '') + ' · ' + a.count;
      actorOpts.push('<option value="' + atEsc(a.key) + '"' + (atState.actor === a.key ? ' selected' : '') + '>' + atEsc(txt) + '</option>');
    });

    var statusOpts = [
      ['all', atText('全部状态', 'All status')],
      ['completed', atText('完成', 'Completed')],
      ['degraded', atText('有失败', 'Degraded')],
      ['partial', atText('收尾', 'Partial')],
      ['error', atText('异常', 'Error')],
      ['running', atText('运行中', 'Running')]
    ].map(function(pair) {
      return '<option value="' + atEsc(pair[0]) + '"' + (atState.status === pair[0] ? ' selected' : '') + '>' + atEsc(pair[1]) + '</option>';
    }).join('');

    var gpLocked = typeof gpIsLocked === 'function' && gpIsLocked();
    var projSelAttr = gpLocked ? (' disabled data-global-locked="1" title="' + atEsc(gpLockTitle()) + '"') : '';
    var toolbar =
      '<div class="at-toolbar">' +
        '<select data-at-filter="project" aria-label="Project"' + projSelAttr + '>' + projOpts.join('') + '</select>' +
        '<select data-at-filter="actor" aria-label="User">' + actorOpts.join('') + '</select>' +
        '<select data-at-filter="status" aria-label="Status">' + statusOpts + '</select>' +
        '<input type="search" data-at-search="1" value="' + atEsc(atState.q) + '" placeholder="' + atEsc(atText('搜索提问 / 模型 / 用户 / TraceId', 'Search prompt / model / user / traceId')) + '">' +
        '<button class="btn sm" type="button" data-at-refresh="1">' + atEsc(atText('刷新', 'Refresh')) + '</button>' +
        '<button class="btn sm" type="button" data-at-adapters="1">' + atEsc(atText('接入与适配器', 'Adapters & Setup')) + '</button>' +
      '</div>';

    var body = '';
    if (atState.loading && !atState.items.length) {
      body = '<div class="empty">' + atEsc(atText('正在读取多项目智能体链路…', 'Loading agent traces…')) + '</div>';
    } else if (atState.error) {
      body = '<div class="empty">' + atEsc(atState.error) + '</div>';
    } else if (!atState.items.length) {
      body = '<div class="empty">' + atEsc(atText('暂无智能体链路记录。点击右上角「接入与适配器」查看任意项目上报方式。', 'No agent traces yet. Open "Adapters & Setup" to onboard any project.')) + '</div>';
    } else {
      body = '<div class="at-list">' + atState.items.map(function(r) {
        var act = atActorInfo(r);
        var m = r.metrics || {};
        var rounds = Number(m.rounds || 0);
        var calls = Number(m.calls || 0);
        var failed = Number(m.failed || 0);
        return (
          '<button type="button" class="at-row" data-at-detail="' + atEsc(r.traceId) + '" data-at-proj="' + atEsc(r.project || 'default') + '">' +
            '<div class="at-actor">' +
              '<span class="at-avatar">' + atEsc(act.initial) + '</span>' +
              '<div class="at-actor-meta">' +
                '<span class="at-actor-name">' + atEsc(act.label) + '</span>' +
                (act.sub ? '<span class="at-actor-sub">' + atEsc(act.sub) + '</span>' : '') +
              '</div>' +
            '</div>' +
            '<div class="at-main">' +
              '<div class="at-top">' +
                '<span class="at-proj">' + atEsc(r.project || 'default') + '</span>' +
                '<span class="at-status ' + atStatusTone(r.status) + '">' + atEsc(atStatusLabel(r.status)) + '</span>' +
                '<span class="dim mono" style="font-size:10.5px">' + atEsc(r.scope || 'general') + (r.model ? (' · ' + r.model) : '') + '</span>' +
              '</div>' +
              '<div class="at-msg">' + atEsc(r.message || '（空提问）') + '</div>' +
              '<div class="at-sub">' +
                '<span>' + rounds + ' ' + atEsc(atText('轮', 'rounds')) + '</span>' +
                '<span>' + calls + ' ' + atEsc(atText('调用', 'calls')) + '</span>' +
                (failed ? '<span style="color:var(--err,var(--danger))">' + failed + ' ' + atEsc(atText('失败', 'failed')) + '</span>' : '') +
                '<span>' + atEsc(r.source || 'push') + '</span>' +
              '</div>' +
            '</div>' +
            '<div class="at-right">' +
              '<span>' + atEsc(atFmtDur(r.durationMs)) + '</span>' +
              '<span>' + atEsc(atFmtTime(r.startedAt)) + '</span>' +
            '</div>' +
          '</button>'
        );
      }).join('') + '</div>';
    }

    var sizeOpts = [10, 20, 50].map(function(n) {
      return '<option value="' + n + '"' + (atState.pageSize === n ? ' selected' : '') + '>' + n + ' / ' + atEsc(atText('页', 'page')) + '</option>';
    }).join('');

    var pager =
      '<div class="at-pager">' +
        '<div class="at-pager-grp">' +
          '<button class="btn sm" type="button" data-at-page="' + (atState.page - 1) + '"' + (atState.page <= 1 ? ' disabled' : '') + '>' + atEsc(atText('上一页', 'Prev')) + '</button>' +
          '<span class="dim mono" style="font-size:11px">' + atEsc(atText('第 ' + atState.page + ' / ' + atState.pages + ' 页 · 共 ' + atState.total + ' 条', 'Page ' + atState.page + ' / ' + atState.pages + ' · ' + atState.total + ' total')) + '</span>' +
          '<button class="btn sm" type="button" data-at-page="' + (atState.page + 1) + '"' + (atState.page >= atState.pages ? ' disabled' : '') + '>' + atEsc(atText('下一页', 'Next')) + '</button>' +
        '</div>' +
        '<div class="at-pager-grp">' +
          (atState.fallbackMainSite ? '<span class="chip" style="font-size:10px">' + atEsc(atText('主站直连回退', 'Main-site fallback')) + '</span>' : '') +
          '<select data-at-pagesize="1" aria-label="PageSize" style="height:26px;padding:0 6px;border-radius:7px;border:1px solid var(--line);background:var(--surface-2);color:var(--ink);font:500 11px var(--mono)">' + sizeOpts + '</select>' +
        '</div>' +
      '</div>';

    panel.innerHTML = '<div class="at-shell">' + toolbar + body + pager + '</div>';
  }

  function atCloseModal() {
    var old = document.getElementById('at-modal-backdrop');
    if (old) old.remove();
  }

  function atOpenModal(title, html) {
    atCloseModal();
    var bd = document.createElement('div');
    bd.id = 'at-modal-backdrop';
    bd.className = 'at-modal-backdrop';
    bd.innerHTML =
      '<div class="at-modal" role="dialog" aria-modal="true">' +
        '<div class="at-modal-head"><h3>' + atEsc(title) + '</h3><button type="button" class="btn sm" data-at-close-modal="1">' + atEsc(atText('关闭', 'Close')) + '</button></div>' +
        '<div class="at-modal-body">' + html + '</div>' +
      '</div>';
    bd.addEventListener('click', function(ev) {
      if (ev.target === bd || ev.target.closest('[data-at-close-modal]')) atCloseModal();
    });
    document.body.appendChild(bd);
    return bd;
  }

  function atOpenDetail(traceId, project) {
    var bd = atOpenModal(atText('链路详情 · ' + traceId, 'Trace Detail · ' + traceId), '<div class="empty">' + atEsc(atText('正在加载详情…', 'Loading trace detail…')) + '</div>');
    var url = '/_board/api/traces/detail?traceId=' + encodeURIComponent(traceId) + '&project=' + encodeURIComponent(project || '');
    fetchJson(url, { headers: atHeaders(false) }, 7000).then(function(res) {
      if (res && res.ok && res.body && res.body.trace) {
        atRenderDetailModal(bd, res.body.trace);
        return;
      }
      var tok = atAuthToken();
      if (tok) {
        return fetchJson('/api/engine-trace/runs/' + encodeURIComponent(traceId), { headers: { Authorization: 'Bearer ' + tok } }, 7000).then(function(r2) {
          var d = r2 && r2.body && (r2.body.data || r2.body);
          if (r2 && r2.ok && d) atRenderDetailModal(bd, Object.assign({ project: project || atDefaultProject() }, d));
          else bd.querySelector('.at-modal-body').innerHTML = '<div class="empty">' + atEsc(atText('未找到链路详情', 'Trace detail not found')) + '</div>';
        });
      }
      bd.querySelector('.at-modal-body').innerHTML = '<div class="empty">' + atEsc(atText('未找到链路详情', 'Trace detail not found')) + '</div>';
    });
  }

  function atRenderDetailModal(bd, t) {
    var act = atActorInfo(t);
    var m = t.metrics || {};
    var calls = Array.isArray(t.calls) ? t.calls : [];
    var kv = [
      [atText('操作用户', 'Actor / User'), act.label + (act.sub ? (' (' + act.sub + ')') : '')],
      [atText('所属项目', 'Project'), t.project || 'default'],
      [atText('状态 / 耗时', 'Status / Duration'), atStatusLabel(t.status) + ' · ' + atFmtDur(t.durationMs)],
      [atText('模型 / 域', 'Model / Scope'), (t.model || '--') + ' · ' + (t.scope || 'general')],
      [atText('轮次 / 调用', 'Rounds / Calls'), (m.rounds || 0) + ' / ' + (m.calls || 0) + (m.failed ? (' (' + m.failed + ' failed)') : '')],
      [atText('开始时间', 'Started'), atFmtTime(t.startedAt)]
    ].map(function(pair) {
      return '<div class="at-kv"><div class="at-kv-k">' + atEsc(pair[0]) + '</div><div class="at-kv-v">' + atEsc(pair[1]) + '</div></div>';
    }).join('');

    var callsHtml = calls.length ? (
      '<div><b>' + atEsc(atText('技能 / 工具调用 (' + calls.length + ')', 'Tool Calls (' + calls.length + ')')) + '</b></div>' +
      calls.map(function(c, idx) {
        var ok = c.ok !== false && !c.blocked;
        return '<div class="at-call-card">' +
          '<div style="display:flex;justify-content:space-between;gap:8px;align-items:center">' +
            '<span class="mono"><b>#' + (idx + 1) + ' ' + atEsc(c.name || 'tool') + '</b> · R' + atEsc(c.round || 1) + '</span>' +
            '<span class="at-status ' + (ok ? 'ok' : 'bad') + '">' + (ok ? 'OK' : atEsc(c.errorCode || 'FAIL')) + ' · ' + atEsc(atFmtDur(c.durationMs)) + '</span>' +
          '</div>' +
          (c.errorMessage ? '<div class="dim mono" style="font-size:11px;color:var(--err,var(--danger))">' + atEsc(c.errorMessage) + '</div>' : '') +
          (c.resultPreview ? '<pre class="at-pre" style="max-height:110px">' + atEsc(c.resultPreview) + '</pre>' : '') +
        '</div>';
      }).join('')
    ) : '';

    bd.querySelector('.at-modal-body').innerHTML =
      '<div class="at-kv-grid">' + kv + '</div>' +
      '<div><b>' + atEsc(atText('提问 / 输入', 'Prompt / Input')) + '</b><pre class="at-pre">' + atEsc(t.message || '') + '</pre></div>' +
      (t.answer || t.answerPreview ? '<div><b>' + atEsc(atText('回答 / 输出', 'Answer / Output')) + '</b><pre class="at-pre">' + atEsc(t.answer || t.answerPreview) + '</pre></div>' : '') +
      (t.failure ? '<div><b>' + atEsc(atText('失败原因', 'Failure')) + '</b><pre class="at-pre">' + atEsc(t.failure) + '</pre></div>' : '') +
      callsHtml;
  }

  function atOpenAdaptersModal() {
    var bd = atOpenModal(atText('通用项目链路接入与适配器', 'Universal Project Trace Onboarding & Adapters'), '<div class="empty">' + atEsc(atText('正在读取项目与适配器…', 'Loading adapters…')) + '</div>');
    var targetProj = atState.project !== 'all' ? atState.project : atDefaultProject();
    Promise.all([
      fetchJson('/_board/api/traces/adapters', { headers: atHeaders(false) }, 7000),
      fetchJson('/_board/api/traces/guide?project=' + encodeURIComponent(targetProj), { headers: atHeaders(false) }, 7000)
    ]).then(function(rs) {
      var adapters = (rs[0] && rs[0].ok && rs[0].body && rs[0].body.items) || [];
      var guide = (rs[1] && rs[1].ok && rs[1].body) || {};
      var snippets = guide.snippets || {};
      var listHtml = adapters.length ? adapters.map(function(a) {
        return '<div class="at-call-card" style="flex-direction:row;justify-content:space-between;align-items:center;flex-wrap:wrap">' +
          '<div><b>' + atEsc(a.label || a.project) + '</b> <span class="dim mono" style="font-size:11px">' + atEsc(a.project) + ' · ' + atEsc(a.mode) + ' · ' + Number(a.traceCount || 0) + ' traces</span>' +
          (a.baseUrl ? '<div class="dim mono" style="font-size:11px">' + atEsc(a.baseUrl + (a.runsPath || '')) + '</div>' : '') +
          (a.lastError ? '<div class="mono" style="font-size:11px;color:var(--err,var(--danger))">' + atEsc(a.lastError) + '</div>' : '') +
          '</div>' +
          '<div style="display:flex;gap:6px">' +
            (a.baseUrl ? '<button type="button" class="btn sm" data-at-sync-proj="' + atEsc(a.project) + '">' + atEsc(atText('拉取同步', 'Sync Now')) + '</button>' : '') +
            '<button type="button" class="btn sm" data-at-fill-proj="' + atEsc(a.project) + '" data-at-fill-mode="' + atEsc(a.mode || 'push') + '" data-at-fill-url="' + atEsc(a.baseUrl || '') + '" data-at-fill-path="' + atEsc(a.runsPath || '/api/engine-trace/runs') + '">' + atEsc(atText('编辑', 'Edit')) + '</button>' +
          '</div>' +
        '</div>';
      }).join('') : '<div class="empty">' + atEsc(atText('暂无已登记项目', 'No projects registered')) + '</div>';

      bd.querySelector('.at-modal-body').innerHTML =
        '<div><b>' + atEsc(atText('已接入项目与链路计数', 'Enrolled Projects & Trace Counts')) + '</b></div>' +
        listHtml +
        '<form id="at-adapter-form" class="at-form-grid">' +
          '<label>' + atEsc(atText('项目标识 (project)', 'Project key')) + '<input name="project" required value="' + atEsc(targetProj) + '"></label>' +
          '<label>' + atEsc(atText('接入模式', 'Mode')) + '<select name="mode"><option value="push">push (通用主动上报)</option><option value="pull">pull (网关回环拉取)</option><option value="hybrid">hybrid (双通道)</option></select></label>' +
          '<label>' + atEsc(atText('回环 Base URL (仅 pull/hybrid)', 'Loopback Base URL')) + '<input name="baseUrl" placeholder="http://127.0.0.1:8080"></label>' +
          '<label>' + atEsc(atText('拉取路径', 'Runs Path')) + '<input name="runsPath" value="/api/engine-trace/runs"></label>' +
          '<div style="display:flex;align-items:flex-end;gap:6px"><button type="submit" class="btn sm primary">' + atEsc(atText('保存适配器', 'Save Adapter')) + '</button></div>' +
        '</form>' +
        '<div class="dim" style="font-size:12px">' + atEsc(atText('任意项目接入指引：携带 X-AllHarness-Project 与 X-AllHarness-Project-Token (.allharness/gateway-token)，向 ', 'Universal onboarding: POST JSON with X-AllHarness-Project & X-AllHarness-Project-Token (.allharness/gateway-token) to ')) + '<code>' + atEsc(guide.ingestUrl || '/_board/api/traces/ingest') + '</code></div>' +
        '<div><b>cURL</b><pre class="at-pre">' + atEsc(snippets.curl || '') + '</pre></div>' +
        '<div><b>Python</b><pre class="at-pre">' + atEsc(snippets.python || '') + '</pre></div>';

      var form = bd.querySelector('#at-adapter-form');
      if (form) {
        form.addEventListener('submit', function(ev) {
          ev.preventDefault();
          var fd = new FormData(form);
          var payload = {
            project: fd.get('project'),
            mode: fd.get('mode'),
            baseUrl: fd.get('baseUrl'),
            runsPath: fd.get('runsPath')
          };
          fetchJson('/_board/api/traces/adapters', { method: 'POST', headers: atHeaders(true), body: JSON.stringify(payload) }, 7000)
            .then(function(r) {
              if (r && r.ok && r.body && r.body.ok) {
                if (typeof logOp === 'function') logOp(atText('已保存链路适配器: ', 'Saved trace adapter: ') + payload.project);
                atOpenAdaptersModal();
              } else {
                if (typeof logOp === 'function') logOp((r && r.body && r.body.error) || 'save failed', true);
              }
            });
        });
      }

      bd.addEventListener('click', function(ev) {
        var fill = ev.target.closest('[data-at-fill-proj]');
        if (fill && form) {
          form.querySelector('[name="project"]').value = fill.getAttribute('data-at-fill-proj') || '';
          form.querySelector('[name="mode"]').value = fill.getAttribute('data-at-fill-mode') || 'push';
          form.querySelector('[name="baseUrl"]').value = fill.getAttribute('data-at-fill-url') || '';
          form.querySelector('[name="runsPath"]').value = fill.getAttribute('data-at-fill-path') || '/api/engine-trace/runs';
          return;
        }
        var sync = ev.target.closest('[data-at-sync-proj]');
        if (sync) {
          var proj = sync.getAttribute('data-at-sync-proj');
          var hdrs = atHeaders(true);
          var tok = atAuthToken();
          if (tok) hdrs['X-Adapter-Authorization'] = 'Bearer ' + tok;
          fetchJson('/_board/api/traces/adapters/sync', { method: 'POST', headers: hdrs, body: JSON.stringify({ project: proj, limit: 50 }) }, 10000)
            .then(function(r) {
              if (r && r.ok && r.body && r.body.ok) {
                if (typeof logOp === 'function') logOp(atText('已同步链路 ' + r.body.ingested + ' 条: ', 'Synced ' + r.body.ingested + ' traces: ') + proj);
                atOpenAdaptersModal();
                atLoad(false);
              } else {
                if (typeof logOp === 'function') logOp((r && r.body && r.body.error) || 'sync failed', true);
              }
            });
        }
      });
    });
  }

  // Event delegation on #engine-panel
  document.addEventListener('change', function(ev) {
    var t = ev.target;
    if (!t || !t.closest || !t.closest('#engine-panel')) return;
    var flt = t.getAttribute('data-at-filter');
    if (flt) {
      if (flt === 'project' && typeof gpIsLocked === 'function' && gpIsLocked()) { atRender(); return; }
      atState[flt] = t.value;
      atLoad(true);
      return;
    }
    if (t.getAttribute('data-at-pagesize')) {
      atState.pageSize = Number(t.value) || 10;
      atLoad(true);
    }
  });

  document.addEventListener('keydown', function(ev) {
    var t = ev.target;
    if (!t || !t.closest || !t.closest('#engine-panel')) return;
    if (ev.key === 'Enter' && t.getAttribute('data-at-search')) {
      ev.preventDefault();
      atState.q = t.value.trim();
      atLoad(true);
    }
  });

  document.addEventListener('click', function(ev) {
    var t = ev.target;
    if (!t || !t.closest) return;
    if (t.closest('#engine-panel')) {
      var pg = t.closest('[data-at-page]');
      if (pg && !pg.disabled) {
        atState.page = Math.max(1, Number(pg.getAttribute('data-at-page') || 1));
        atLoad(false);
        return;
      }
      if (t.closest('[data-at-refresh]')) {
        var inp = document.querySelector('#engine-panel [data-at-search]');
        if (inp) atState.q = inp.value.trim();
        atLoad(false);
        return;
      }
      if (t.closest('[data-at-adapters]')) {
        atOpenAdaptersModal();
        return;
      }
      var row = t.closest('[data-at-detail]');
      if (row) {
        atOpenDetail(row.getAttribute('data-at-detail'), row.getAttribute('data-at-proj'));
        return;
      }
    }
    var subtab = t.closest('#view-ops .subtab[data-subtab="adapters"]');
    if (subtab) {
      setTimeout(function() { atLoad(false); }, 40);
    }
  });

  if (typeof renderEngine === 'function') {
    var _origRenderEngine = renderEngine;
    renderEngine = function() {
      atRender();
    };
  }

  window.addEventListener('cockpit:langchange', function() { atRender(); });
  window.addEventListener('cockpit:viewchange', function(ev) {
    if (ev && ev.detail && ev.detail.view === 'ops') atLoad(false);
  });
  window.addEventListener('cockpit:projectchange', function(ev) {
    var gp = (ev && ev.detail && ev.detail.project) || '';
    atState.project = gp || 'all';
    atLoad(true);
  });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function() { setTimeout(function() { atLoad(false); }, 400); });
  } else {
    setTimeout(function() { atLoad(false); }, 400);
  }
})();
