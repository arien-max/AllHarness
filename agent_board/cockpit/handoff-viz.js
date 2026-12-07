// Handoff chain, card hover preview (with model), and topology handoff visualization.
// Loaded after cockpit inline script / before chat modules or via page.py concatenation.
(function() {
  var _hvTipEl = null;
  var _hvHoverTimer = null;
  var _hvLastTaskId = 0;

  function _zh() {
    return typeof state !== 'undefined' && state && state.lang === 'zh';
  }
  function _txt(zh, en) {
    return _zh() ? zh : en;
  }
  function _hLabel(h, fallback) {
    if (!h) return fallback || '?';
    if (typeof harnessShortLabel === 'function') return harnessShortLabel(h, fallback);
    return fallback || h;
  }
  function _hIcon(h, cls) {
    if (typeof harnessIconTileHtml === 'function') return harnessIconTileHtml(h || 'unknown', cls || '', _hLabel(h));
    return '';
  }
  function _taskById(tid) {
    var id = num(tid);
    if (!id || typeof state === 'undefined' || !state) return null;
    if (typeof findTask === 'function') {
      var found = findTask(id);
      if (found) return found;
    }
    var pools = (state.visibleTasks || []).concat((state.board && state.board.tasks) || [], (state.board && state.board.queue) || [], (state.board && state.board.recent) || []);
    for (var i = 0; i < pools.length; i++) {
      if (num(pools[i] && pools[i].id) === id) return pools[i];
    }
    return null;
  }
  function _handoffStatusText(h) {
    if (!h) return '';
    if (h.status === 'executing') return _txt('接管执行中', 'Executing');
    if (h.status === 'handed_off') return _txt('已接管', 'Taken over');
    return _txt('待接管', 'Assigned');
  }

  function _longRunChipHtml(task) {
    if (!task) return '';
    var lr = task.latestRun;
    var runLive = !!(task.hasLiveRun || (lr && (lr.status === 'running' || lr.status === 'queued')));
    var isLong = !!(task.longRunning || task.kind === 'long_running' || runLive);
    if (runLive) {
      var rid = lr && lr.id ? (' #' + lr.id) : '';
      return '<span class="chip green hv-long-run" title="' + esc(_txt('后台长任务运行中（免自动收工）', 'Background long-running execution active')) + '">' + esc(_txt('长任务 · 运行中' + rid, 'Long-running · Live' + rid)) + '</span>';
    }
    if (isLong) {
      return '<span class="chip blue hv-long-run" title="' + esc(_txt('长任务（不随同 Agent 新任务自动收工）', 'Long-running task')) + '">' + esc(_txt('长任务', 'Long-running')) + '</span>';
    }
    return '';
  }

  window.hvStatusChipHtml = function(task, defaultHtml) {
    var longChip = _longRunChipHtml(task);
    var h = task && task.handoff;
    if (!h || !h.active) {
      var ci = typeof clientInfo === 'function' ? clientInfo(task) : null;
      var out = defaultHtml + longChip;
      if (ci && ci.model) {
        out = out + '<span class="chip hv-model-chip" title="' + esc(_txt('当前模型', 'Model') + ': ' + ci.model) + '">' + esc(ci.model) + '</span>';
      }
      return typeof lrStatusChipHtml === 'function' ? lrStatusChipHtml(task, out) : out;
    }
    var fromH = h.fromHarness || 'unknown';
    var toH = h.toHarness || 'unknown';
    var stText = _handoffStatusText(h);
    var stCls = h.status === 'executing' ? 'green' : (h.status === 'handed_off' ? 'blue' : 'warn');
    var model = h.toModel || (task.currentExecutor && task.currentExecutor.model) || '';
    var flow = '<span class="hv-handoff-flow" title="' + esc(h.summary || (_hLabel(fromH) + ' → ' + _hLabel(toH))) + '">' +
      _hIcon(fromH, 'hv-mini-ico') + '<span class="hv-flow-name dim">' + esc(_hLabel(fromH)) + '</span>' +
      '<span class="hv-flow-arrow">→</span>' +
      _hIcon(toH, 'hv-mini-ico') + '<span class="hv-flow-name">' + esc(_hLabel(toH)) + '</span>' +
      '<span class="chip ' + stCls + ' hv-flow-state">' + esc(stText) + '</span>' +
      (model ? '<span class="chip hv-model-chip" title="' + esc(_txt('接管模型', 'Executor model')) + '">' + esc(model) + '</span>' : '') +
      '</span>';
    var bits = [flow, '<span class="chip">' + esc(task.kind || 'dev') + '</span>'];
    if (longChip) bits.push(longChip);
    if (task.mode === 'exclusive') bits.push('<span class="chip red">' + t('status.lock') + ' P' + esc(task.priority || 5) + '</span>');
    if (task.stale) bits.push('<span class="chip warn">' + t('status.stale') + '</span>');
    if (task.project && typeof boardProject === 'function' && task.project !== boardProject()) bits.push('<span class="chip green">' + esc(task.project) + '</span>');
    var hOut = bits.join('');
    return typeof lrStatusChipHtml === 'function' ? lrStatusChipHtml(task, hOut) : hOut;
  };

  window.hvClientLineHtml = function(task, chats) {
    var h = task && task.handoff;
    if (!h || !h.active) return typeof clientLineHtml === 'function' ? clientLineHtml(task) : '';
    var fromH = h.fromHarness || 'unknown';
    var toH = h.toHarness || 'unknown';
    var fromSub = [h.fromAgent, h.fromModel].filter(Boolean).join(' · ') || _hLabel(fromH);
    var toSub = [h.toAgent, h.toModel].filter(Boolean).join(' · ') || _hLabel(toH);
    var stCls = h.status === 'executing' ? 'green' : (h.status === 'handed_off' ? 'blue' : 'warn');
    var chatId = num(h.chatId);
    if (!chatId && Array.isArray(chats)) {
      var found = chats.find(function(c) { return canonicalHarnessId(c.harness) === canonicalHarnessId(toH); });
      if (found) chatId = num(found.id);
    }
    var jumpBtn = chatId
      ? '<button type="button" class="btn sm primary hv-jump-chat" data-cg-open-chat="' + chatId + '" data-cg-open-harness="' + esc(toH) + '" data-cg-open-task="' + num(task.id) + '">' + esc(_txt('Chat #' + chatId, 'Chat #' + chatId)) + '</button>'
      : '';
    return '<div class="hv-client-chain">' +
      '<div class="hv-chain-node origin">' +
        _hIcon(fromH, 'client-avatar') +
        '<div class="hv-chain-info"><div class="hv-chain-top"><span class="hv-chain-name">' + esc(_hLabel(fromH)) + '</span><span class="chip">' + esc(_txt('原执行', 'Origin')) + '</span></div>' +
        '<div class="hv-chain-sub mono">' + esc(fromSub) + '</div></div>' +
      '</div>' +
      '<div class="hv-chain-mid"><span class="hv-chain-line"></span><span class="hv-chain-tag">' + esc(_txt('交接接管 →', 'Handoff →')) + '</span><span class="hv-chain-line"></span></div>' +
      '<div class="hv-chain-node current">' +
        _hIcon(toH, 'client-avatar') +
        '<div class="hv-chain-info"><div class="hv-chain-top"><span class="hv-chain-name">' + esc(_hLabel(toH)) + '</span><span class="chip ' + stCls + '">' + esc(_handoffStatusText(h)) + '</span></div>' +
        '<div class="hv-chain-sub mono">' + esc(toSub) + '</div></div>' +
        jumpBtn +
      '</div>' +
    '</div>';
  };

  function _ensureCardTip() {
    if (_hvTipEl && document.body.contains(_hvTipEl)) return _hvTipEl;
    _hvTipEl = document.createElement('div');
    _hvTipEl.className = 'hv-card-tip';
    _hvTipEl.setAttribute('role', 'tooltip');
    _hvTipEl.style.display = 'none';
    document.body.appendChild(_hvTipEl);
    return _hvTipEl;
  }

  function _hideCardTip() {
    clearTimeout(_hvHoverTimer);
    _hvLastTaskId = 0;
    if (_hvTipEl) _hvTipEl.style.display = 'none';
  }

  function _positionCardTip(tip, row) {
    var rect = row.getBoundingClientRect();
    var vw = window.innerWidth || 1280;
    var vh = window.innerHeight || 800;
    tip.style.display = 'block';
    var tw = tip.offsetWidth || 320;
    var th = tip.offsetHeight || 160;
    var left = rect.right + 10;
    if (left + tw > vw - 12) left = Math.max(12, rect.left - tw - 10);
    if (left < 12) left = Math.max(12, Math.min(vw - tw - 12, rect.left + 16));
    var top = Math.max(12, Math.min(vh - th - 12, rect.top));
    tip.style.left = Math.round(left) + 'px';
    tip.style.top = Math.round(top) + 'px';
  }

  function _renderCardTip(task) {
    var tip = _ensureCardTip();
    var h = task.handoff;
    var ci = typeof clientInfo === 'function' ? clientInfo(task) : {label: 'unknown', model: ''};
    var execHtml = '';
    if (h && h.active) {
      execHtml = '<div class="hv-tip-exec">' +
        '<span>' + esc(_hLabel(h.fromHarness)) + (h.fromModel ? ' <code>' + esc(h.fromModel) + '</code>' : '') + '</span>' +
        '<span class="hv-flow-arrow">→</span>' +
        '<span><b>' + esc(_hLabel(h.toHarness)) + '</b>' + (h.toModel ? ' <code>' + esc(h.toModel) + '</code>' : '') + '</span>' +
        '<span class="chip ' + (h.status === 'executing' ? 'green' : 'blue') + '">' + esc(_handoffStatusText(h)) + '</span>' +
      '</div>';
    } else {
      execHtml = '<div class="hv-tip-exec"><span><b>' + esc(ci.label) + '</b></span>' +
        (ci.model ? '<code>' + esc(ci.model) + '</code>' : '<span class="dim">' + esc(_txt('未上报模型', 'Model unknown')) + '</span>') +
        (task.agent ? '<span class="dim">· ' + esc(task.agent) + '</span>' : '') + '</div>';
    }
    var summary = typeof detailSummary === 'function' ? detailSummary(task) : (task.note || task.lastMsg || '');
    var scope = (task.scope || []).slice(0, 3).map(esc).join(', ');
    if (num(task.scopeCount) > 3) scope += ' (+' + (num(task.scopeCount) - 3) + ')';
    tip.innerHTML =
      '<div class="hv-tip-head"><span class="wb-task-id">#' + num(task.id) + '</span><span class="hv-tip-title">' + esc(task.title || '') + '</span></div>' +
      execHtml +
      (summary ? '<div class="hv-tip-summary">' + esc(short(summary, 180)) + '</div>' : '') +
      (scope ? '<div class="hv-tip-scope mono">' + esc(scope) + '</div>' : '') +
      (typeof lrHoverHtml === 'function' ? lrHoverHtml(task) : '');
  }

  window.hvBindTaskCardHover = function() {
    var list = $('task-list');
    if (!list || list.dataset.hvBound === '1') return;
    list.dataset.hvBound = '1';
    list.addEventListener('mouseover', function(ev) {
      var row = ev.target && ev.target.closest ? ev.target.closest('.task-row[data-select-task]') : null;
      if (!row) return;
      var tid = num(row.getAttribute('data-select-task'));
      if (!tid || tid === _hvLastTaskId) return;
      clearTimeout(_hvHoverTimer);
      _hvHoverTimer = setTimeout(function() {
        var task = _taskById(tid);
        if (!task || !document.body.contains(row)) return;
        _hvLastTaskId = tid;
        _renderCardTip(task);
        _positionCardTip(_ensureCardTip(), row);
      }, 170);
    });
    list.addEventListener('mouseout', function(ev) {
      var row = ev.target && ev.target.closest ? ev.target.closest('.task-row[data-select-task]') : null;
      if (!row) return;
      var rel = ev.relatedTarget;
      if (rel && row.contains(rel)) return;
      _hideCardTip();
    });
    list.addEventListener('scroll', _hideCardTip, {passive: true});
    list.addEventListener('mousedown', _hideCardTip);
  };

  // ---- Topology hooks ----
  window.hvAugmentTopoEdges = function(data, nodeById, edges) {
    var list = (data && data.handoffs) || [];
    for (var i = 0; i < list.length; i++) {
      var h = list[i];
      var fromId = 'agent:' + h.fromAgent;
      var toId = 'agent:' + h.toAgent;
      if (nodeById[fromId] && nodeById[toId]) {
        edges.push({
          from: fromId,
          to: toId,
          cls: 'handoff' + (h.recent ? ' recent' : ''),
          handoff: h,
          label: '#' + num(h.fromTaskId || h.taskId) + (h.toTaskId && h.toTaskId !== h.fromTaskId ? '→#' + num(h.toTaskId) : '') + ' ' + _txt('交接', 'handoff')
        });
      }
    }
  };

  window.hvTopoDefs = function() {
    return '<marker id="topo-handoff-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">' +
      '<path d="M 1 2 L 8 5 L 1 8 z" fill="#22d3ee"/></marker>';
  };

  window.hvTopoEdgeMid = function(a, b) {
    var dx = b.x - a.x, dy = b.y - a.y;
    var p1 = topoBoxAnchor(a, dx, dy), p2 = topoBoxAnchor(b, -dx, -dy);
    return {x: (p1.x + p2.x) / 2, y: (p1.y + p2.y) / 2};
  };

  window.hvTopoEdgeExtra = function(e, a, b) {
    if (!e || String(e.cls || '').indexOf('handoff') < 0 || !e.label) return '';
    var mid = window.hvTopoEdgeMid(a, b);
    var w = Math.max(66, Math.min(126, e.label.length * 7 + 16));
    return '<g class="topo-handoff-badge" data-edge-from="' + esc(e.from) + '" data-edge-to="' + esc(e.to) + '" transform="translate(' + mid.x.toFixed(1) + ',' + mid.y.toFixed(1) + ')">' +
      '<rect x="' + (-w / 2).toFixed(1) + '" y="-9" width="' + w + '" height="18" rx="9"/>' +
      '<text x="0" y="3" text-anchor="middle">' + esc(e.label) + '</text></g>';
  };

  window.hvTopoSyncEdgeBadge = function(wrap, nodeById, movedId) {
    wrap.querySelectorAll('g.topo-handoff-badge[data-edge-from]').forEach(function(g) {
      var f = g.getAttribute('data-edge-from'), to = g.getAttribute('data-edge-to');
      if ((f === movedId || to === movedId) && nodeById[f] && nodeById[to]) {
        var mid = window.hvTopoEdgeMid(nodeById[f], nodeById[to]);
        g.setAttribute('transform', 'translate(' + mid.x.toFixed(1) + ',' + mid.y.toFixed(1) + ')');
      }
    });
  };

  window.hvTopoNodeExtra = function(n) {
    var a = (n && n.data) || {};
    var model = a.model ? short(a.model, 16) : '';
    var roleTag = a.handoffRole === 'takeover' ? _txt('接管', 'TO') : (a.handoffRole === 'origin' ? _txt('交出', 'FROM') : '');
    if (!model && !roleTag) return '';
    var bits = [];
    if (model) bits.push(model);
    if (roleTag) bits.push(roleTag);
    return '<text class="topo-model-tag" x="0" y="23" text-anchor="middle">' + esc(bits.join(' · ')) + '</text>';
  };

  window.hvTopoTipHtml = function(n, tk, data) {
    if (!n) return '';
    var handoffs = (data && data.handoffs) || [];
    if (n.kind === 'agent') {
      var a = n.data || {}, out = ['<div class="topo-tip-title">' + esc(a.name || 'agent') + '</div>'];
      var meta = [];
      if (a.harness) meta.push(esc(_hLabel(a.harness)));
      if (a.model) meta.push('<code>' + esc(a.model) + '</code>');
      if (a.handoffRole === 'takeover') meta.push('<span class="chip green">' + esc(_txt('接管执行', 'Takeover')) + '</span>');
      if (a.handoffRole === 'origin') meta.push('<span class="chip blue">' + esc(_txt('已交接', 'Handed off')) + '</span>');
      if (meta.length) out.push('<div class="topo-tip-dim">' + meta.join(' · ') + '</div>');
      var related = handoffs.filter(function(h) { return h.fromAgent === a.name || h.toAgent === a.name; });
      related.slice(0, 3).forEach(function(h) {
        out.push('<div class="topo-tip-handoff">' + esc(_hLabel(h.fromHarness)) + (h.fromModel ? ' (' + esc(h.fromModel) + ')' : '') +
          ' → <b>' + esc(_hLabel(h.toHarness)) + '</b>' + (h.toModel ? ' (' + esc(h.toModel) + ')' : '') + ' · #' + num(h.taskId) + '</div>');
      });
      var ids = a.taskIds || [];
      if (!ids.length && !related.length) {
        out.push('<div class="topo-tip-dim">' + esc(_txt('空闲 · 无在办任务', 'Idle · no active task')) + '</div>');
      }
      ids.slice(0, 4).forEach(function(id) {
        var t0 = tk[id] || _taskById(id);
        if (t0) {
          var sum = typeof detailSummary === 'function' ? detailSummary(t0) : (t0.note || t0.lastMsg || '');
          out.push(topoTaskLine(t0) + (sum ? '<div class="topo-tip-dim">' + esc(short(sum, 72)) + '</div>' : ''));
        } else {
          out.push('<div class="topo-tip-task">#' + num(id) + '</div>');
        }
      });
      return out.join('');
    }
    return '';
  };

  window.hvTopoEdgeTipHtml = function(edgeEl, data) {
    if (!edgeEl) return '';
    var f = edgeEl.getAttribute('data-from') || edgeEl.getAttribute('data-edge-from') || '';
    var to = edgeEl.getAttribute('data-to') || edgeEl.getAttribute('data-edge-to') || '';
    var fromA = f.replace(/^agent:/, ''), toA = to.replace(/^agent:/, '');
    var handoffs = (data && data.handoffs) || [];
    var hits = handoffs.filter(function(h) { return h.fromAgent === fromA && h.toAgent === toA; });
    if (!hits.length) return '';
    return hits.slice(0, 3).map(function(h) {
      return '<div class="topo-tip-title">' + esc(_hLabel(h.fromHarness)) + ' → ' + esc(_hLabel(h.toHarness)) + '</div>' +
        '<div class="topo-tip-dim">#' + num(h.taskId) + ' ' + esc(short(h.taskTitle || '', 50)) + '</div>' +
        '<div class="topo-tip-handoff">' + esc(h.fromModel || '?') + ' → <b>' + esc(h.toModel || '?') + '</b></div>';
    }).join('');
  };
})();
