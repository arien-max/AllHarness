/* Autonomous Research Cockpit UI — Async Jobs, Web Search, Real Quant Backtesting & Dual-Theme */
(function(){
'use strict';

var rcState = {
  open: false,
  sessions: [],
  activeSessionId: '',
  activeRoomSeen: '',
  detail: null,
  detailReqSeq: 0,
  activeTab: 'tree', // tree | experiments | debates | tools
  expNodeFilter: '',
  artFilterNode: '',
  artifactPreview: null,
  webSearchRes: null,
  webPagePreview: null,
  quantPreview: null,
  loading: false,
  error: '',
  showNewForm: false,
  pollTimer: null,
  draft: {
    title: '',
    objective: '',
    level: 'L2',
    source: 'adata_local',
    symbols: '000300,000905,000852,510300,512100',
    isEnd: '',
    valEnd: '',
    inject: '',
    webQuery: '',
    btSymbols: '000300,000905,000852,510300,512100',
    btStrategy: 'momentum',
  },
};

function rcEsc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

function rcHeaders(){
  var h = {'Content-Type': 'application/json'};
  try {
    if (typeof state !== 'undefined' && state && state.token) h['X-Maintenance-Key'] = state.token;
  } catch(e){}
  return h;
}

function rcFetch(path, payload){
  var url = '/_board/api/collaboration/research' + path;
  var opts = payload === undefined
    ? {method: 'GET', headers: rcHeaders()}
    : {method: 'POST', headers: rcHeaders(), body: JSON.stringify(payload)};
  return fetch(url, opts).then(function(res){
    return res.text().then(function(raw){
      var data = null;
      try { data = JSON.parse(raw); } catch(e){}
      if (!res.ok || !data || data.ok === false) {
        var msg = (data && data.error) || (res.status === 504 ? '网关或上游模型响应超时' : ('HTTP ' + res.status));
        throw new Error(msg);
      }
      return data;
    });
  });
}

function activeRoomId(){
  try { return localStorage.getItem('allharness.mas.roomId') || ''; } catch(e){ return ''; }
}

function ensureDrawer(){
  var box = document.getElementById('rc-drawer');
  if (box) return box;
  box = document.createElement('aside');
  box.id = 'rc-drawer';
  box.className = 'rc-drawer';
  box.setAttribute('role', 'dialog');
  box.setAttribute('aria-modal', 'true');
  box.setAttribute('aria-labelledby', 'rc-title');
  box.hidden = true;
  if (!window.__rcEscBound) {
    window.__rcEscBound = true;
    document.addEventListener('keydown', function(ev){
      if (ev.key !== 'Escape' || !rcState.open) return;
      var armed = box.querySelector('[data-confirm-armed="1"]');
      if (armed) {
        armed.removeAttribute('data-confirm-armed');
        armed.textContent = armed.getAttribute('data-rc') === 'prune' ? '剪枝' : 'OOS单盲实测';
        return;
      }
      closeDrawer();
    });
  }
  document.body.appendChild(box);
  return box;
}

function ensureTriggerButton(){
  var view = document.getElementById('view-collaboration');
  if (!view) return;
  var toolbar = view.querySelector('#mas-root .mas-toolbar');
  var existing = document.getElementById('rc-open-btn');
  if (existing && toolbar && existing.parentNode === toolbar) return;
  if (existing && existing.parentNode) existing.parentNode.removeChild(existing);
  var btn = document.createElement('button');
  btn.id = 'rc-open-btn';
  btn.type = 'button';
  btn.className = 'rc-fab';
  btn.innerHTML = '<span class="rc-fab-dot" aria-hidden="true"></span><span>自主科研驾驶舱</span>';
  btn.title = '打开双环树搜索、联网文献检索、真实金融回测、OOS单盲验证与产物黑板';
  btn.addEventListener('click', function(){
    rcState.open = !rcState.open;
    ensureDrawer().hidden = !rcState.open;
    if (rcState.open) refreshSessions();
    else stopJobPolling();
  });
  if (toolbar) {
    var refBtn = toolbar.querySelector('[data-mas="refresh"]');
    if (refBtn) toolbar.insertBefore(btn, refBtn);
    else toolbar.appendChild(btn);
  } else {
    btn.style.position = 'fixed';
    btn.style.right = '18px';
    btn.style.bottom = '18px';
    btn.style.zIndex = '1050';
    view.appendChild(btn);
  }
}

function syncFabRunningState(){
  var btn = document.getElementById('rc-open-btn');
  if (!btn) return;
  var job = rcState.detail && rcState.detail.activeJob;
  var isRunning = !!(job && (job.status === 'running' || job.status === 'queued'));
  btn.classList.toggle('is-running', isRunning);
}

function stopJobPolling(){
  if (rcState.pollTimer) {
    clearInterval(rcState.pollTimer);
    rcState.pollTimer = null;
  }
}

function startJobPolling(){
  stopJobPolling();
  rcState.pollTimer = setInterval(function(){
    if (!rcState.open || !rcState.activeSessionId) { stopJobPolling(); return; }
    var job = rcState.detail && rcState.detail.activeJob;
    if (!job || (job.status !== 'running' && job.status !== 'queued')) {
      stopJobPolling();
      return;
    }
    if (typeof state !== 'undefined' && state.sseState === 'sse') return;
    var pollSid = rcState.activeSessionId;
    var pollJobId = job.id;
    rcFetch('/job?id=' + encodeURIComponent(pollJobId) + '&sessionId=' + encodeURIComponent(pollSid)).then(function(res){
      if (rcState.activeSessionId !== pollSid) return;
      if (!rcState.detail || !res.job || (res.job.id && res.job.id !== pollJobId)) return;
      rcState.detail.activeJob = res.job;
      if (res.job.status === 'completed' || res.job.status === 'failed' || res.job.status === 'cancelled') {
        stopJobPolling();
        loadSessionDetail(pollSid);
      } else {
        var stEl = document.getElementById('rc-status-line');
        if (stEl) {
          var span = stEl.querySelector('span');
          if (span) span.textContent = 'LIVE · ' + (res.job.detail || res.job.phase || '执行中');
        }
      }
      syncFabRunningState();
    }).catch(function(){});
  }, 2500);
}

function captureDraft(box){
  if (!box) return;
  var map = [
    ['#rc-new-title', 'title'], ['#rc-new-obj', 'objective'], ['#rc-new-level', 'level'],
    ['#rc-new-source', 'source'], ['#rc-new-symbols', 'symbols'], ['#rc-new-is', 'isEnd'],
    ['#rc-new-val', 'valEnd'], ['#rc-inject-input', 'inject'], ['#rc-web-q', 'webQuery'],
    ['#rc-bt-syms', 'btSymbols'], ['#rc-bt-strat', 'btStrategy'],
  ];
  map.forEach(function(pair){
    var el = box.querySelector(pair[0]);
    if (el) rcState.draft[pair[1]] = el.value;
  });
}

function refreshSessions(){
  var rid = activeRoomId();
  if (rcState.activeRoomSeen !== rid) {
    rcState.activeRoomSeen = rid;
    rcState.activeSessionId = '';
    rcState.detail = null;
    rcState.artifactPreview = null;
  }
  rcState.loading = true;
  rcState.error = '';
  renderDrawer();
  var q = rid ? ('/sessions?roomId=' + encodeURIComponent(rid)) : '/sessions';
  var seq = ++rcState.detailReqSeq;
  return rcFetch(q).then(function(res){
    if (seq !== rcState.detailReqSeq) return;
    rcState.sessions = res.sessions || [];
    if (!rcState.activeSessionId || !rcState.sessions.some(function(s){ return s.id === rcState.activeSessionId; })) {
      rcState.activeSessionId = rcState.sessions.length ? rcState.sessions[0].id : '';
    }
    if (rcState.activeSessionId) return loadSessionDetail(rcState.activeSessionId);
    rcState.detail = null;
    rcState.showNewForm = true;
    rcState.loading = false;
    renderDrawer();
  }).catch(function(err){
    rcState.error = String(err.message || err);
    rcState.loading = false;
    renderDrawer();
  });
}

function loadSessionDetail(sessionId){
  var targetId = String(sessionId || '');
  if (!targetId) return Promise.resolve();
  var seq = ++rcState.detailReqSeq;
  rcState.activeSessionId = targetId;
  rcState.loading = true;
  rcState.error = '';
  renderDrawer();
  return rcFetch('/session?id=' + encodeURIComponent(targetId)).then(function(res){
    if (seq !== rcState.detailReqSeq || rcState.activeSessionId !== targetId) return;
    rcState.detail = res.research || null;
    rcState.loading = false;
    syncFabRunningState();
    var job = rcState.detail && rcState.detail.activeJob;
    if (job && (job.status === 'running' || job.status === 'queued')) startJobPolling();
    else stopJobPolling();
    renderDrawer();
  }).catch(function(err){
    if (seq !== rcState.detailReqSeq) return;
    rcState.error = String(err.message || err);
    rcState.loading = false;
    renderDrawer();
  });
}

function runAction(path, payload){
  captureDraft(document.getElementById('rc-drawer'));
  var reqSid = (payload && payload.sessionId) || rcState.activeSessionId;
  rcState.loading = true;
  rcState.error = '';
  renderDrawer();
  return rcFetch(path, payload).then(function(res){
    if (path !== '/sessions' && reqSid && rcState.activeSessionId && rcState.activeSessionId !== reqSid) {
      rcState.loading = false;
      return res;
    }
    var det = (res.research && res.research.session && res.research)
      || (res.step && res.step.detail)
      || (res.steer && res.steer.detail)
      || (res.cancel && res.cancel.detail)
      || (res.retry && res.retry.detail)
      || (res.oos && res.oos.detail)
      || null;
    if (det && det.session) {
      rcState.detail = det;
      rcState.activeSessionId = det.session.id;
    }
    if (path === '/node/oos-run' && res.oos && res.oos.ok === false) {
      var failMsg = ((res.oos.sandbox || {}).audit || {}).failures;
      rcState.error = 'OOS 单盲验证未通过：' + ((failMsg && failMsg.join('；')) || '未达到科学门禁要求');
    }
    rcState.loading = false;
    syncFabRunningState();
    var job = rcState.detail && rcState.detail.activeJob;
    if (job && (job.status === 'running' || job.status === 'queued')) startJobPolling();
    renderDrawer();
    return res;
  }).catch(function(err){
    if (!reqSid || !rcState.activeSessionId || rcState.activeSessionId === reqSid) {
      rcState.error = String(err.message || err);
    }
    rcState.loading = false;
    renderDrawer();
    return null;
  });
}

function statusBadgeHtml(st){
  var map = {
    idle: ['就绪 · 等待指令', 'muted'],
    running: ['探索运行中', ''],
    awaiting_steering: ['等待领航员决策', 'warn'],
    paused: ['已暂停', 'warn'],
    completed: ['已完成 · 达预算上限', 'ok'],
    interrupted: ['已中断 · 可恢复', 'danger'],
  };
  var pair = map[st] || [st || '未知', 'muted'];
  return '<span class="rc-badge ' + pair[1] + '">' + rcEsc(pair[0]) + '</span>';
}

function nodeStatusLabel(st){
  return {
    proposed: '待验证',
    debated: '待复核',
    running: '实验中',
    verified: '实测通过',
    oos_verified: 'OOS 盲测通过',
    insufficient_evidence: '证据不足/仿真',
    falsified: '红军证伪',
    pruned: '已剪枝',
  }[st] || st;
}

function renderNodeMetrics(m){
  if (!m || typeof m !== 'object') return '';
  var defs = [
    ['fillableNetExpectancy', '可成交净期望', '扣费与涨跌停折算后的单次净期望 (>0 有效)'],
    ['netExpectancy', '净期望', '扣费后平均净收益'],
    ['valSharpe', '验证夏普', '样本外验证集年化夏普比率'],
    ['dsr', 'DSR显著性', '多重检验校正后 Deflated Sharpe 概率'],
    ['maxDrawdown', '最大回撤', '净值峰值到谷底最大跌幅'],
    ['fillRate', '可成交率', '排除一字涨跌停/停牌后的实际成交比例'],
    ['signalDays', '信号天数', '独立交易信号覆盖天数 (硬门槛 >=30)'],
    ['events', '成交笔数', '有效样本成交笔数'],
    ['_stressSurvivalScore', '反事实压测', '双倍成本/样本衰减/成交率折算综合存活分 (0-100)'],
  ];
  var pills = [];
  var seenExp = false;
  defs.forEach(function(d){
    var k = d[0], lbl = d[1], tip = d[2];
    if (k === 'netExpectancy' && seenExp) return;
    if (m[k] !== undefined && m[k] !== null) {
      if (k === 'fillableNetExpectancy') seenExp = true;
      var val = m[k];
      if ((k === 'maxDrawdown' || k === 'fillRate') && typeof val === 'number') val = (val * 100).toFixed(1) + '%';
      var cls = '';
      if (k === 'fillableNetExpectancy' || k === 'netExpectancy') cls = Number(m[k]) > 0 ? ' good' : ' bad';
      pills.push('<span class="rc-metric-pill' + cls + '" title="' + rcEsc(tip) + '">' + rcEsc(lbl) + ': ' + rcEsc(val) + '</span>');
    }
  });
  return pills.length ? '<div class="rc-metrics">' + pills.join('') + '</div>' : '';
}

function renderProgressSteps(job){
  if (!job || (job.status !== 'running' && job.status !== 'queued')) return '';
  var phases = [
    ['web_research', '1. 联网预研'],
    ['generating_hypotheses', '2. 假说设计'],
    ['sandbox_running', '3. 沙箱实测'],
    ['red_team', '4. 红军证伪'],
    ['tournament_meta', '5. 排名/元反思'],
  ];
  var idx = phases.findIndex(function(p){ return p[0] === job.phase; });
  if (idx < 0) idx = 0;
  return '<div class="rc-progress-steps">' + phases.map(function(p, i){
    var cls = i < idx ? 'done' : (i === idx ? 'active' : '');
    return '<div class="rc-pstep ' + cls + '">' + rcEsc(p[1]) + '</div>';
  }).join('') + '</div>';
}

function renderTreeTab(d, sess, paretoSet){
  var html = [];
  var nodes = (d && d.nodes) || [];
  var exps = (d && d.experiments) || [];
  var expsByNode = {};
  exps.forEach(function(e){ (expsByNode[e.nodeId] = expsByNode[e.nodeId] || []).push(e); });

  var brief = sess.milestoneBrief || {};
  if (brief && brief.epoch) {
    var bestNode = nodes.find(function(n){ return n.id === brief.bestNodeId; });
    html.push('<div class="rc-card rc-brief-card"><h4><span>本代决策简报 · Epoch ' + rcEsc(brief.epoch) + '</span><span class="rc-muted">本代实验 ' + rcEsc(brief.experimentsRun || 0) + ' 次 · Pareto ' + rcEsc((brief.paretoIds || []).length) + ' 项</span></h4>');
    if (bestNode) {
      html.push('<div><strong>当前最优：</strong>' + rcEsc(bestNode.title) + '（Elo ' + rcEsc(bestNode.eloScore) + '）</div>');
      html.push(renderNodeMetrics(bestNode.metrics));
    } else {
      html.push('<div class="rc-muted">本代暂无通过硬门禁的帕累托最优假说，请查看下方节点诊断或注入新引导。</div>');
    }
    html.push('</div>');
  }

  html.push('<div class="rc-card"><h4><span>假说演化树 (UCB + Elo + 帕累托)</span><span class="rc-muted">' + nodes.length + ' 节点 · 前沿 ' + Object.keys(paretoSet).length + '</span></h4>');
  html.push('<div class="rc-node-list">');
  if (!nodes.length) {
    html.push('<div class="rc-muted">暂无假说节点。可在上方输入种子假说，或直接点击「▶ 跑一代」由多专家自动派生。</div>');
  }
  nodes.forEach(function(n){
    var isDead = n.status === 'falsified' || n.status === 'pruned';
    var isPareto = !!paretoSet[n.id];
    var isOos = n.status === 'oos_verified';
    var nExps = expsByNode[n.id] || [];
    var latestExp = nExps[0];
    var isSim = !!(n.metrics && n.metrics._simulation);
    html.push('<div class="rc-node' + (isOos ? ' oos' : (isPareto ? ' pareto' : '')) + (isDead ? ' dead' : '') + '">');
    html.push('<div class="rc-row" style="justify-content:space-between"><strong>' + rcEsc(n.title) + '</strong>'
      + '<span class="rc-row">'
      + (isPareto ? '<span class="rc-badge ok">Pareto</span>' : '')
      + (isSim ? '<span class="rc-badge warn">仿真/非实盘</span>' : '')
      + '<span class="rc-badge muted">Elo ' + rcEsc(n.eloScore) + '</span>'
      + '<span class="rc-badge muted">UCB ' + rcEsc(n.ucbScore) + '</span>'
      + '<span class="rc-badge ' + (isDead ? 'danger' : (isOos || n.status === 'verified' ? 'ok' : 'warn')) + '">' + rcEsc(nodeStatusLabel(n.status)) + '</span>'
      + '</span></div>');
    html.push('<div>' + rcEsc(n.hypothesis) + '</div>');
    if (n.deadEndReason) html.push('<div class="rc-muted">证伪/剪枝原因：' + rcEsc(n.deadEndReason) + '</div>');
    if (latestExp && latestExp.error) html.push('<div class="rc-muted" style="color:var(--danger)">最近实验诊断：' + rcEsc(latestExp.error) + '</div>');
    html.push(renderNodeMetrics(n.metrics));
    if (n.checkpoint && n.checkpoint.oosMetrics) {
      html.push('<div class="rc-muted"><strong>OOS 单盲实测结果：</strong>' + renderNodeMetrics(n.checkpoint.oosMetrics) + '</div>');
    }
    html.push('<div class="rc-row">'
      + (!isDead ? '<button type="button" class="rc-btn sm" data-rc="boost" data-nid="' + rcEsc(n.id) + '" title="提升该假说在 UCB 树搜索中的优先级">+加权</button>' : '')
      + (!isDead ? '<button type="button" class="rc-btn sm" data-rc="fork" data-nid="' + rcEsc(n.id) + '" title="保留当前进度无损派生对比分支">分叉 Fork</button>' : '')
      + ((latestExp && !latestExp.ok) || isDead ? '<button type="button" class="rc-btn sm warn" data-rc="retry-node" data-nid="' + rcEsc(n.id) + '" title="将上次报错/阻断原因喂回生成器，单点自动修复重跑">重试修复</button>' : '')
      + '<button type="button" class="rc-btn sm" data-rc="node-exps" data-nid="' + rcEsc(n.id) + '">实验日志 (' + nExps.length + ')</button>'
      + (!isDead ? '<button type="button" class="rc-btn sm danger" data-rc="prune" data-nid="' + rcEsc(n.id) + '">剪枝</button>' : '')
      + ((n.status === 'verified' || isOos) ? '<button type="button" class="rc-btn sm" data-rc="export-exp" data-nid="' + rcEsc(n.id) + '" title="导出合规预注册实验目录 (SPEC.md + manifest.json + freeze.lock.json)">导出预注册实验</button>' : '')
      + (!isDead && !isOos ? '<button type="button" class="rc-btn sm primary" data-rc="oos-run" data-nid="' + rcEsc(n.id) + '" title="消耗 1 次单盲保险箱额度，在物理隔离的 OOS 样本上检验">OOS单盲实测</button>' : '')
      + '</div></div>');
  });
  html.push('</div></div>');
  return html.join('');
}

function renderExperimentsTab(d){
  var exps = (d && d.experiments) || [];
  var nodes = (d && d.nodes) || [];
  var arts = (d && d.artifacts) || [];
  var filtered = rcState.expNodeFilter ? exps.filter(function(e){ return e.nodeId === rcState.expNodeFilter; }) : exps;
  var html = [];
  html.push('<div class="rc-card"><h4><span>实验与沙箱回测记录</span><span class="rc-row">'
    + '<select id="rc-exp-filter" class="rc-select" style="padding:3px 8px;font-size:11px"><option value="">全部假说节点 (' + exps.length + ')</option>'
    + nodes.map(function(n){ return '<option value="' + rcEsc(n.id) + '"' + (rcState.expNodeFilter === n.id ? ' selected' : '') + '>' + rcEsc(n.title) + '</option>'; }).join('')
    + '</select></span></h4>');
  if (!filtered.length) {
    html.push('<div class="rc-muted">暂无沙箱实验记录。</div>');
  } else {
    filtered.slice(0, 30).forEach(function(e){
      var n = nodes.find(function(x){ return x.id === e.nodeId; });
      var nodeArts = arts.filter(function(a){ return a.nodeId === e.nodeId; });
      var logArt = nodeArts.find(function(a){ return a.kind === 'experiment_log'; });
      var codeArt = nodeArts.find(function(a){ return a.kind === 'experiment_code'; });
      html.push('<div class="rc-node"><div class="rc-row" style="justify-content:space-between"><strong>#' + rcEsc(e.attemptNo) + ' · ' + rcEsc(n ? n.title : e.nodeId) + '</strong>'
        + '<span class="rc-row"><span class="rc-badge ' + (e.status === 'completed' ? 'ok' : 'danger') + '">' + rcEsc(e.status) + '</span>'
        + (e.isOos ? '<span class="rc-badge">OOS</span>' : '')
        + '<span class="rc-muted">' + rcEsc(e.durationSec) + 's · hash:' + rcEsc(String(e.evidenceHash || '').slice(0, 8)) + '</span></span></div>');
      if (e.error) html.push('<div class="rc-muted" style="color:var(--danger)">' + rcEsc(e.error) + '</div>');
      html.push(renderNodeMetrics(e.metrics));
      html.push('<div class="rc-row">'
        + (codeArt ? '<button type="button" class="rc-btn sm" data-rc="view-art" data-uri="' + rcEsc(codeArt.uri) + '">查看脚本</button>' : '')
        + (logArt ? '<button type="button" class="rc-btn sm" data-rc="view-art" data-uri="' + rcEsc(logArt.uri) + '">查看日志</button>' : '')
        + '</div></div>');
    });
  }
  if (rcState.artifactPreview) {
    html.push('<div class="rc-card"><h4><span>产物切片预览</span><button type="button" class="rc-btn sm" data-rc="close-art">收起</button></h4><pre class="rc-art-pre">' + rcEsc(rcState.artifactPreview.content || '(空)') + '</pre></div>');
  }
  html.push('</div>');
  return html.join('');
}

function renderDebatesTab(d, sess){
  var debates = (d && d.debates) || [];
  var deadEnds = (d && d.deadEnds) || [];
  var html = [];
  if (sess.metaSummary) {
    html.push('<div class="rc-card"><h4><span>跨代元反思 (Meta-Review)</span></h4><pre class="rc-art-pre">' + rcEsc(sess.metaSummary) + '</pre></div>');
  }
  html.push('<div class="rc-card"><h4><span>已证伪死胡同档案 (防止重复试错)</span><span class="rc-muted">' + deadEnds.length + ' 项</span></h4>');
  if (!deadEnds.length) html.push('<div class="rc-muted">暂无死胡同记录。</div>');
  else deadEnds.forEach(function(de){
    html.push('<div class="rc-node dead"><strong>' + rcEsc(de.title) + '</strong><div class="rc-muted">' + rcEsc(de.deadEndReason || de.status) + '</div></div>');
  });
  html.push('</div>');

  html.push('<div class="rc-card"><h4><span>红军证伪 & Elo 锦标赛记录</span><span class="rc-muted">' + debates.length + ' 条</span></h4>');
  if (!debates.length) html.push('<div class="rc-muted">暂无对抗评审与锦标赛记录。</div>');
  else debates.slice(0, 25).forEach(function(deb){
    var c = deb.critique || {};
    html.push('<div class="rc-node"><div class="rc-row" style="justify-content:space-between"><strong>Epoch ' + rcEsc(deb.epoch) + ' · ' + rcEsc(deb.kind) + '</strong><span class="rc-badge muted">Elo Δ ' + rcEsc(deb.eloDelta) + '</span></div>'
      + '<div class="rc-muted">' + rcEsc(c.verdict || c.winner || '') + ' · ' + rcEsc(c.rationale || c.deadEndReason || (Array.isArray(c.attacks) ? c.attacks.join('；') : '') || c.summary || '') + '</div></div>');
  });
  html.push('</div>');
  return html.join('');
}

function renderToolsTab(d, sess){
  var arts = (d && d.artifacts) || [];
  var html = [];

  // 1. Live Federated Web Search
  html.push('<div class="rc-card"><h4><span>全球多源联邦检索引擎 (Bing · GitHub · Wiki · HN · arXiv · DDG · SearXNG · Tavily · Firecrawl)</span></h4>');
  html.push('<div class="rc-row"><input id="rc-web-q" class="rc-input" style="flex:1" value="' + rcEsc(rcState.draft.webQuery) + '" placeholder="输入学术/量化/金融关键词（自动并发搜索并归档产物黑板）">'
    + '<button type="button" class="rc-btn primary sm" data-rc="web-search"' + (rcState.loading ? ' disabled' : '') + '>联网检索</button></div>');
  if (rcState.webSearchRes) {
    var wr = rcState.webSearchRes;
    html.push('<div class="rc-muted">命中 ' + rcEsc(wr.total || 0) + ' 条 · ' + (wr.providerStatus || []).map(function(p){ return rcEsc(p.provider) + ':' + (p.ok ? p.count : 'err'); }).join(' | ') + '</div>');
    (wr.results || []).forEach(function(item){
      html.push('<div class="rc-web-item"><div class="rc-row" style="justify-content:space-between"><a href="' + rcEsc(item.url) + '" target="_blank" rel="noopener">' + rcEsc(item.title) + '</a><span class="rc-badge muted">' + rcEsc(item.source) + '</span></div>'
        + '<div class="rc-muted">' + rcEsc(item.snippet || '') + '</div>'
        + '<div class="rc-row"><button type="button" class="rc-btn sm" data-rc="web-fetch" data-url="' + rcEsc(item.url) + '">抓取正文</button>'
        + '<button type="button" class="rc-btn sm" data-rc="seed-from-text" data-title="' + rcEsc(item.title) + '" data-text="' + rcEsc(item.title + ' — ' + (item.snippet || '')) + '">注入为假说种子</button></div></div>');
    });
  }
  if (rcState.webPagePreview) {
    html.push('<pre class="rc-art-pre">' + rcEsc(rcState.webPagePreview.content || '') + '</pre>');
  }
  html.push('</div>');

  // 2. Real Market Data + Deterministic Backtester
  html.push('<div class="rc-card"><h4><span>真实金融数据接入 & 确定性 A 股回测器 (T+1 · 涨跌停 · ≥30bps)</span></h4>');
  html.push('<div class="rc-row">'
    + '<input id="rc-bt-syms" class="rc-input" style="width:170px" value="' + rcEsc(rcState.draft.btSymbols) + '" placeholder="标的如 000300,510300">'
    + '<select id="rc-bt-strat" class="rc-select">'
    + [['momentum', '动量突破'], ['mean_reversion', '超跌均值回归'], ['dual_ma', '双均线交叉'], ['vol_breakout', '放量突破'], ['rsi_reversion', 'RSI超卖反转']].map(function(p){
      return '<option value="' + p[0] + '"' + (rcState.draft.btStrategy === p[0] ? ' selected' : '') + '>' + p[1] + '</option>';
    }).join('')
    + '</select>'
    + '<button type="button" class="rc-btn sm" data-rc="quant-fetch"' + (rcState.loading ? ' disabled' : '') + '>同步行情快照</button>'
    + '<button type="button" class="rc-btn primary sm" data-rc="quant-bt"' + (rcState.loading ? ' disabled' : '') + '>实盘回测验证</button>'
    + '</div>');
  if (rcState.quantPreview) {
    var qp = rcState.quantPreview;
    if (qp.backtest) {
      var g = qp.metricsGate || {};
      html.push('<div class="rc-row"><span class="rc-badge ' + (g.passed ? 'ok' : 'danger') + '">' + (g.passed ? '门禁通过' : '门禁阻断') + '</span><span class="rc-muted">' + rcEsc(qp.backtest.dateRange || '') + ' · 样本行 ' + rcEsc(qp.backtest.dataRows || 0) + '</span></div>');
      html.push(renderNodeMetrics(qp.backtest));
      if (g.failures && g.failures.length) html.push('<div class="rc-muted" style="color:var(--danger)">' + rcEsc(g.failures.join('；')) + '</div>');
    } else if (qp.datasetHash) {
      html.push('<div class="rc-muted">已锁定物理隔离数据集：' + rcEsc((qp.symbols || []).join(',')) + ' · 探索样本 ' + rcEsc(qp.exploreRows) + ' 行 · OOS 盲测 ' + rcEsc(qp.oosRows) + ' 行 · hash:' + rcEsc(String(qp.datasetHash).slice(0, 12)) + '</div>');
    }
  }
  html.push('</div>');

  // 3. Full Artifact Blackboard
  html.push('<div class="rc-card"><h4><span>共享产物黑板 (Artifact Store)</span><span class="rc-muted">共 ' + arts.length + ' 份</span></h4>');
  if (!arts.length) {
    html.push('<div class="rc-muted">执行实验或联网检索后，产物指针将自动归档于此。</div>');
  } else {
    arts.forEach(function(a){
      html.push('<div class="rc-row" style="justify-content:space-between"><span><code>' + rcEsc(a.uri) + '</code> ' + rcEsc(a.title) + ' <small class="rc-muted">(' + rcEsc(a.kind) + ')</small></span>'
        + '<button type="button" class="rc-btn sm" data-rc="view-art" data-uri="' + rcEsc(a.uri) + '">切片查看</button></div>');
    });
  }
  if (rcState.artifactPreview) {
    html.push('<pre class="rc-art-pre">' + rcEsc(rcState.artifactPreview.content || '') + '</pre>');
  }
  html.push('</div>');
  return html.join('');
}

function renderDrawer(){
  var box = ensureDrawer();
  if (!rcState.open) return;
  captureDraft(box);
  var d = rcState.detail;
  var sess = d && d.session;
  var job = d && d.activeJob;
  var isJobActive = !!(job && (job.status === 'running' || job.status === 'queued'));
  var paretoSet = {};
  ((d && d.paretoIds) || []).forEach(function(id){ paretoSet[id] = true; });

  var html = [];
  html.push('<div class="rc-head">');
  html.push('<div class="rc-title">自主科研驾驶舱 <span class="rc-badge">双环树搜索 · 联网检索 · 实盘回测</span></div>');
  html.push('<div class="rc-row">');
  if (sess) html.push('<button type="button" class="rc-btn sm" data-rc="export-md" title="导出完整 Markdown 科研报告">导出报告(.md)</button>');
  html.push('<button type="button" class="rc-btn sm" data-rc="refresh"' + (rcState.loading ? ' disabled' : '') + '>刷新</button>');
  html.push('<button type="button" class="rc-btn sm" data-rc="close">关闭</button>');
  html.push('</div></div>');

  // Persistent LIVE status line
  var statusText = '就绪 · 请选择或新建研究课题';
  var statusCls = '';
  if (rcState.error) { statusText = '异常：' + rcState.error; statusCls = ' is-error'; }
  else if (isJobActive) {
    var sec = Math.max(0, Math.round((Date.now() / 1000) - (job.startedAt || Date.now() / 1000)));
    statusText = 'LIVE · ' + (job.detail || job.phase || '执行中') + ' · 已耗时 ' + sec + 's';
    statusCls = ' is-running';
  } else if (sess) {
    statusText = '就绪 · ' + sess.title + ' · Epoch ' + sess.currentEpoch + ' · 实验 ' + sess.totalAttempts + ' 次';
  }
  html.push('<div id="rc-status-line" class="rc-status-bar' + statusCls + '"><span>' + rcEsc(statusText) + '</span>'
    + (isJobActive ? '<button type="button" class="rc-btn sm danger" data-rc="cancel-job">停止作业</button>' : '')
    + '</div>');
  html.push(renderProgressSteps(job));

  if (sess) {
    html.push('<div class="rc-tabs">'
      + [['tree', '假说演化树'], ['experiments', '实验与回测'], ['debates', '红军与元反思'], ['tools', '联网检索 & 实盘数据']].map(function(t){
        return '<button type="button" class="rc-tab' + (rcState.activeTab === t[0] ? ' is-active' : '') + '" data-rc="tab" data-tab="' + t[0] + '">' + t[1] + '</button>';
      }).join('')
      + '</div>');
  }

  html.push('<div class="rc-body">');
  if (rcState.error) {
    html.push('<div class="rc-error-banner"><span>' + rcEsc(rcState.error) + '</span><button type="button" class="rc-btn sm" data-rc="clear-err">知道了</button></div>');
  }

  // Session selector & New session form
  html.push('<div class="rc-card"><h4><span>研究课题</span><span class="rc-muted">共 ' + rcState.sessions.length + ' 项</span></h4>');
  html.push('<div class="rc-row">');
  html.push('<select id="rc-sess-select" class="rc-select" style="flex:1">');
  html.push('<option value="">-- 选择已有课题 --</option>');
  rcState.sessions.forEach(function(s){
    html.push('<option value="' + rcEsc(s.id) + '"' + (s.id === rcState.activeSessionId ? ' selected' : '') + '>'
      + rcEsc(s.title) + ' [' + rcEsc(s.autonomyLevel) + ' · E' + rcEsc(s.currentEpoch) + ']</option>');
  });
  html.push('</select>');
  html.push('<button type="button" class="rc-btn primary sm" data-rc="toggle-new">' + (rcState.showNewForm ? '收起新建' : '新建课题') + '</button>');
  html.push('</div>');

  html.push('<div id="rc-new-form" style="display:' + (rcState.showNewForm || !sess ? 'flex' : 'none') + ';flex-direction:column;gap:8px;margin-top:6px">');
  html.push('<input id="rc-new-title" class="rc-input" value="' + rcEsc(rcState.draft.title) + '" placeholder="课题名称（如：A股动量与资金流择时研究）">');
  html.push('<textarea id="rc-new-obj" class="rc-textarea" placeholder="研究目标与科学判据（如：OOS Sharpe > 1.5，MaxDD < 15%，双边35bps成本后净期望为正）">' + rcEsc(rcState.draft.objective) + '</textarea>');
  html.push('<div class="rc-row">');
  html.push('<select id="rc-new-level" class="rc-select">'
    + [['L1', 'L1 每代停(强引导)'], ['L2', 'L2 里程碑自动'], ['L3', 'L3 预算内全自主'], ['L4', 'L4 夜间多代探索']].map(function(o){
      return '<option value="' + o[0] + '"' + (rcState.draft.level === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
    }).join('') + '</select>');
  html.push('<select id="rc-new-source" class="rc-select">'
    + [['eastmoney_public', '东方财富实盘行情'], ['adata_local', '本地 Adata 面板'], ['none', '仅代码/文献验证']].map(function(o){
      return '<option value="' + o[0] + '"' + (rcState.draft.source === o[0] ? ' selected' : '') + '>' + o[1] + '</option>';
    }).join('') + '</select>');
  html.push('<input id="rc-new-symbols" class="rc-input" style="width:140px" value="' + rcEsc(rcState.draft.symbols) + '" placeholder="标的 000300,510300">');
  html.push('<input id="rc-new-is" class="rc-input" style="width:120px" value="' + rcEsc(rcState.draft.isEnd) + '" placeholder="IS截止(可选)">');
  html.push('<input id="rc-new-val" class="rc-input" style="width:120px" value="' + rcEsc(rcState.draft.valEnd) + '" placeholder="Val截止(可选)">');
  html.push('<button type="button" class="rc-btn primary sm" data-rc="create-session"' + (rcState.loading ? ' disabled' : '') + '>创建并锁定 OOS</button>');
  html.push('</div></div></div>');

  if (sess) {
    var oos = sess.oosLock || {};
    var ds = sess.datasetSpec || {};
    var tl = d.trialLedger || {};
    var tlBucket = (tl.buckets && tl.buckets[0]) || null;
    html.push('<div class="rc-card"><h4><span>' + rcEsc(sess.title) + '</span>'
      + '<span class="rc-row">' + statusBadgeHtml(sess.status)
      + '<span class="rc-badge muted">' + rcEsc(sess.autonomyLevel) + '</span>'
      + '<span class="rc-badge ' + (oos.locked ? 'ok' : 'warn') + '">' + (oos.locked ? 'OOS 盲测已锁' : 'OOS 已解锁 ' + (oos.unlockCount || 0) + '/' + (oos.maxUnlocks || 1)) + '</span>'
      + (tl.totalTrials ? '<span class="rc-badge muted" title="跨会话全局多重检验试错累计与显著性门槛">全局试错 #' + rcEsc(tl.totalTrials) + (tlBucket && tlBucket.minRequiredSharpe != null ? (' · SR门槛 ' + rcEsc(tlBucket.minRequiredSharpe)) : '') + '</span>' : '')
      + '<span class="rc-badge muted">Epoch ' + rcEsc(sess.currentEpoch) + ' · 实验 ' + rcEsc(sess.totalAttempts) + ' 次</span></span></h4>');
    html.push('<div class="rc-muted">' + rcEsc(sess.objective) + '</div>');
    if (ds.source) {
      html.push('<div class="rc-muted"><strong>数据源：</strong>' + rcEsc(ds.source) + (ds.symbols ? ' (' + rcEsc(ds.symbols.join(',')) + ')' : '')
        + (ds.dateRange ? ' · ' + rcEsc(ds.dateRange) : '')
        + (ds.datasetHash ? ' · hash:' + rcEsc(String(ds.datasetHash).slice(0, 12)) : '')
        + (ds.fetchWarning ? ' · <span style="color:var(--warn)">' + rcEsc(ds.fetchWarning) + '</span>' : '') + '</div>');
    }
    html.push('<div class="rc-row">');
    html.push('<input id="rc-inject-input" class="rc-input" style="flex:1" value="' + rcEsc(rcState.draft.inject) + '" placeholder="输入引导指令或新假说（如：滑点提至双边40bps，聚焦低波因子）">');
    html.push('<button type="button" class="rc-btn sm" data-rc="inject"' + (rcState.loading ? ' disabled' : '') + '>注入引导</button>');
    html.push('<button type="button" class="rc-btn sm" data-rc="seed"' + (rcState.loading ? ' disabled' : '') + '>加种子假说</button>');
    if (sess.status === 'paused') {
      html.push('<button type="button" class="rc-btn primary sm" data-rc="resume">▶ 恢复研究</button>');
    } else {
      html.push('<button type="button" class="rc-btn primary sm" data-rc="step"' + ((rcState.loading || isJobActive || sess.status === 'completed') ? ' disabled' : '') + '>' + (isJobActive ? '推进中…' : '▶ 跑一代') + '</button>');
      html.push('<button type="button" class="rc-btn sm" data-rc="auto-run"' + ((rcState.loading || isJobActive || sess.status === 'completed') ? ' disabled' : '') + ' title="后台自动连续推进多代直到达预算/收敛">' + (window.uiIcon ? window.uiIcon('fast-forward') : '') + ' 自动探索</button>');
      html.push('<button type="button" class="rc-btn warn sm" data-rc="pause">' + (window.uiIcon ? window.uiIcon('pause') : '') + ' 暂停</button>');
    }
    html.push('</div></div>');

    if (rcState.activeTab === 'tree') html.push(renderTreeTab(d, sess, paretoSet));
    else if (rcState.activeTab === 'experiments') html.push(renderExperimentsTab(d));
    else if (rcState.activeTab === 'debates') html.push(renderDebatesTab(d, sess));
    else html.push(renderToolsTab(d, sess));
  }

  html.push('</div>');
  box.innerHTML = html.join('');
  bindDrawerEvents(box);
}

function bindDrawerEvents(box){
  var sel = box.querySelector('#rc-sess-select');
  if (sel) sel.addEventListener('change', function(){ if (sel.value) loadSessionDetail(sel.value); });
  var expF = box.querySelector('#rc-exp-filter');
  if (expF) expF.addEventListener('change', function(){ rcState.expNodeFilter = expF.value; renderDrawer(); });

  box.querySelectorAll('[data-rc]').forEach(function(btn){
    btn.addEventListener('click', function(){
      var act = btn.getAttribute('data-rc');
      var nid = btn.getAttribute('data-nid') || '';
      if (act === 'close') { rcState.open = false; box.hidden = true; stopJobPolling(); return; }
      if (act === 'clear-err') { rcState.error = ''; renderDrawer(); return; }
      if (act === 'close-art') { rcState.artifactPreview = null; renderDrawer(); return; }
      if (act === 'refresh') { refreshSessions(); return; }
      if (act === 'tab') { rcState.activeTab = btn.getAttribute('data-tab') || 'tree'; renderDrawer(); return; }
      if (act === 'node-exps') { rcState.expNodeFilter = nid; rcState.activeTab = 'experiments'; renderDrawer(); return; }
      if (act === 'toggle-new') { captureDraft(box); rcState.showNewForm = !rcState.showNewForm; renderDrawer(); return; }
      if (act === 'create-session') {
        captureDraft(box);
        var rid = activeRoomId() || 'default-room';
        runAction('/session', {
          roomId: rid,
          title: rcState.draft.title || '自主科研课题',
          objective: rcState.draft.objective,
          autonomyLevel: rcState.draft.level || 'L2',
          datasetSpec: {
            source: rcState.draft.source || 'eastmoney_public',
            symbols: rcState.draft.symbols.split(/[,，\s]+/).filter(Boolean),
            isEnd: rcState.draft.isEnd,
            valEnd: rcState.draft.valEnd,
          },
        }).then(function(res){
          if (res && res.research && res.research.session) {
            rcState.showNewForm = false;
            rcState.draft.title = '';
            rcState.draft.objective = '';
            refreshSessions();
          }
        });
        return;
      }
      if (!rcState.activeSessionId) return;
      if (act === 'step') {
        runAction('/step', {sessionId: rcState.activeSessionId});
      } else if (act === 'auto-run') {
        runAction('/run', {sessionId: rcState.activeSessionId});
      } else if (act === 'cancel-job') {
        runAction('/job/cancel', {sessionId: rcState.activeSessionId});
      } else if (act === 'pause' || act === 'resume') {
        runAction('/steer', {sessionId: rcState.activeSessionId, kind: act});
      } else if (act === 'inject' || act === 'seed') {
        captureDraft(box);
        var txt = (rcState.draft.inject || '').trim();
        if (!txt) { rcState.error = '请先输入引导指令或假说内容'; renderDrawer(); return; }
        runAction('/steer', {sessionId: rcState.activeSessionId, kind: act, payload: {text: txt, hypothesis: txt}}).then(function(r){
          if (r) rcState.draft.inject = '';
        });
      } else if (act === 'boost') {
        runAction('/steer', {sessionId: rcState.activeSessionId, kind: 'boost', targetNodeId: nid, payload: {delta: 1.0}});
      } else if (act === 'prune') {
        if (btn.getAttribute('data-confirm-armed') !== '1') {
          btn.setAttribute('data-confirm-armed', '1');
          btn.textContent = '确认写入死胡同?';
          btn.title = '剪枝后该方向将写入死胡同档案，后续各代不再尝试（按 Esc 取消）';
          setTimeout(function(){ if (btn.isConnected) { btn.removeAttribute('data-confirm-armed'); btn.textContent = '剪枝'; } }, 4000);
          return;
        }
        btn.removeAttribute('data-confirm-armed');
        runAction('/steer', {sessionId: rcState.activeSessionId, kind: 'prune', targetNodeId: nid, payload: {reason: '人类领航员手动剪枝'}});
      } else if (act === 'fork') {
        captureDraft(box);
        runAction('/steer', {sessionId: rcState.activeSessionId, kind: 'fork', targetNodeId: nid, payload: {note: rcState.draft.inject}});
      } else if (act === 'retry-node') {
        runAction('/node/retry', {sessionId: rcState.activeSessionId, nodeId: nid});
      } else if (act === 'oos-run') {
        if (btn.getAttribute('data-confirm-armed') !== '1') {
          btn.setAttribute('data-confirm-armed', '1');
          btn.textContent = '确认消耗OOS额度?';
          setTimeout(function(){ if (btn.isConnected) { btn.removeAttribute('data-confirm-armed'); btn.textContent = 'OOS单盲实测'; } }, 4000);
          return;
        }
        btn.removeAttribute('data-confirm-armed');
        runAction('/node/oos-run', {sessionId: rcState.activeSessionId, nodeId: nid});
      } else if (act === 'export-exp') {
        runAction('/export-experiment', {sessionId: rcState.activeSessionId, nodeId: nid}).then(function(res){
          if (res && res.exported && res.exported.relDir) {
            var stEl = document.getElementById('rc-status-line');
            if (stEl && stEl.querySelector('span')) stEl.querySelector('span').textContent = '已导出预注册实验：' + res.exported.relDir;
          }
        });
      } else if (act === 'view-art') {
        var uri = btn.getAttribute('data-uri') || '';
        rcFetch('/artifact?uri=' + encodeURIComponent(uri)).then(function(res){
          rcState.artifactPreview = res.artifactSlice || null;
          renderDrawer();
        }).catch(function(err){
          rcState.error = String(err.message || err);
          renderDrawer();
        });
      } else if (act === 'export-md') {
        rcFetch('/report?sessionId=' + encodeURIComponent(rcState.activeSessionId)).then(function(res){
          var rep = res.report || {};
          var blob = new Blob([rep.markdown || ''], {type: 'text/markdown;charset=utf-8'});
          var a = document.createElement('a');
          a.href = URL.createObjectURL(blob);
          a.download = rep.filename || 'research_report.md';
          document.body.appendChild(a);
          a.click();
          setTimeout(function(){ URL.revokeObjectURL(a.href); a.remove(); }, 500);
        }).catch(function(err){ rcState.error = String(err.message || err); renderDrawer(); });
      } else if (act === 'web-search') {
        captureDraft(box);
        var wq = (rcState.draft.webQuery || '').trim();
        if (!wq) { rcState.error = '请输入联网检索关键词'; renderDrawer(); return; }
        runAction('/web-search', {sessionId: rcState.activeSessionId, query: wq, maxResults: 8}).then(function(res){
          if (res && res.webSearch) { rcState.webSearchRes = res.webSearch; renderDrawer(); }
        });
      } else if (act === 'web-fetch') {
        var u = btn.getAttribute('data-url') || '';
        runAction('/web-search', {sessionId: rcState.activeSessionId, url: u}).then(function(res){
          if (res && res.webSearch) { rcState.webPagePreview = res.webSearch; renderDrawer(); }
        });
      } else if (act === 'seed-from-text') {
        var st = btn.getAttribute('data-title') || '';
        var sx = btn.getAttribute('data-text') || '';
        runAction('/steer', {sessionId: rcState.activeSessionId, kind: 'seed', payload: {title: st.slice(0, 80), hypothesis: sx}}).then(function(){
          rcState.activeTab = 'tree';
          renderDrawer();
        });
      } else if (act === 'quant-fetch') {
        captureDraft(box);
        runAction('/quant/fetch', {
          sessionId: rcState.activeSessionId,
          symbols: rcState.draft.btSymbols.split(/[,，\s]+/).filter(Boolean),
        }).then(function(res){
          if (res && res.quantData) { rcState.quantPreview = res.quantData; loadSessionDetail(rcState.activeSessionId); }
        });
      } else if (act === 'quant-bt') {
        captureDraft(box);
        runAction('/quant/backtest', {
          sessionId: rcState.activeSessionId,
          symbols: rcState.draft.btSymbols.split(/[,，\s]+/).filter(Boolean),
          strategy: rcState.draft.btStrategy || 'momentum',
        }).then(function(res){
          if (res && res.quantBacktest) { rcState.quantPreview = res.quantBacktest; renderDrawer(); }
        });
      }
    });
  });
}

window.__abOnResearchDelta = function(ev){
  if (!ev) return;
  if (rcState.activeSessionId && ev.sessionId && String(ev.sessionId) !== String(rcState.activeSessionId)) return;
  if (!rcState.open) return;
  var stEl = document.getElementById('rc-status-line');
  if (stEl) {
    var span = stEl.querySelector('span');
    if (span) span.textContent = 'LIVE · ' + String(ev.kind || 'delta') + (ev.epoch ? (' · Epoch ' + ev.epoch) : '') + (ev.title ? (' · ' + ev.title) : '');
  }
  if ((ev.kind === 'epoch_done' || ev.kind === 'job_error') && rcState.activeSessionId) {
    loadSessionDetail(rcState.activeSessionId);
  }
};

window.addEventListener('cockpit:viewchange', function(e){
  if (e && e.detail && e.detail.view === 'collaboration') setTimeout(ensureTriggerButton, 80);
});
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', function(){ setTimeout(ensureTriggerButton, 260); });
} else {
  setTimeout(ensureTriggerButton, 260);
}
})();
