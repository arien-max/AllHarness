/* Multi-Agent Collaboration · Concurrent Accordion, Anti-Jank & Smart Complete Expansion */
(function(){
'use strict';

var SMART_EXPAND_MAX_ITEMS = 6;
var SMART_EXPAND_MAX_CHARS = 40000;
var MAX_ROOM_STATES = 24;
var ACTIVE_RUN_STATUSES = { queued: 1, running: 1, awaiting_approval: 1 };
var LEAD_ROUTING_STEPS = { clarify: 1, plan: 1, dispatch: 1 };

var roomStates = Object.create(null);
var roomOrder = [];

function tr(zh, en){
  return (typeof state !== 'undefined' && state && state.lang === 'en') ? en : zh;
}

function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

function activeRoom(){
  try { return localStorage.getItem('allharness.mas.roomId') || ''; } catch(e){ return ''; }
}

function normTsSec(v){
  if (v == null || v === '') return null;
  var n = Number(v);
  if (!isFinite(n) || n < 0) return null;
  return n > 1e12 ? (n / 1000) : n;
}

function visibleOutputText(raw){
  return String(raw || '').replace(/<(?:think|thinking|reasoning)>[\s\S]*?(?:<\/(?:think|thinking|reasoning)>|$)/gi, '');
}

function findChildByAttr(container, attr, val){
  if (!container) return null;
  var target = String(val == null ? '' : val);
  if (container.querySelectorAll) {
    var list = container.querySelectorAll('[' + attr + ']');
    for (var i = 0; i < list.length; i++) {
      var el = list[i];
      if (el && el.getAttribute && el.getAttribute(attr) === target) return el;
    }
  }
  if (container.children) {
    for (var j = 0; j < container.children.length; j++) {
      var ch = container.children[j];
      if (ch && ch.getAttribute && ch.getAttribute(attr) === target) return ch;
    }
  }
  return null;
}

function getRoomState(roomId){
  var rid = String(roomId || activeRoom() || '_default');
  if (!roomStates[rid]) {
    roomStates[rid] = {
      roomId: rid,
      batchEpoch: 0,
      settledEpoch: -1,
      concurrentActive: false,
      wasActiveConcurrent: false,
      settledBatch: false,
      activeOpenKey: '',
      lastFocusedKey: '',
      settledSmartKey: '',
      userModeExplicit: '',
      settledMode: '',
      concurrentRuns: Object.create(null),
      batchRunIds: Object.create(null),
      cancelling: Object.create(null),
      settledItemsMeta: null
    };
    roomOrder.push(rid);
    var curVis = activeRoom();
    var guard = roomOrder.length;
    while (roomOrder.length > MAX_ROOM_STATES && guard-- > 0) {
      var evict = roomOrder.shift();
      if (!evict) continue;
      if (evict === rid || (curVis && evict === curVis)) {
        roomOrder.push(evict);
        continue;
      }
      scrubRoomDom(evict);
      delete roomStates[evict];
    }
  } else {
    var idx = roomOrder.indexOf(rid);
    if (idx >= 0 && idx !== roomOrder.length - 1) {
      roomOrder.splice(idx, 1);
      roomOrder.push(rid);
    }
  }
  return roomStates[rid];
}

function disposeRoom(roomId){
  var rid = String(roomId || '');
  if (!rid) return;
  scrubRoomDom(rid);
  delete roomStates[rid];
  var idx = roomOrder.indexOf(rid);
  if (idx >= 0) roomOrder.splice(idx, 1);
}

function canonicalKey(runId, expertId, step, fallbackSeq){
  var r = String(runId || '').trim();
  var e = String(expertId || '').trim();
  var s = String(step || '').trim();
  if (r && e && s) return r + ':' + e + ':' + s;
  if (r && e) return r + ':' + e;
  return 'seq:' + (fallbackSeq != null && fallbackSeq !== '' ? String(fallbackSeq) : '');
}

function agentGroupKey(runId, agentId){
  var r = String(runId || '').trim();
  var a = String(agentId || '').trim();
  return r ? (r + ':' + a) : a;
}

function isCollapsibleOutputMessage(m){
  if (!m || !m.sender) return false;
  if (m.sender === 'user' || m.sender === 'operator' || m.sender === 'system') return false;
  var st = String(m.step || '').trim();
  if (st && LEAD_ROUTING_STEPS[st]) return false;
  return true;
}

function collectActiveRunState(detail){
  var runningRuns = [];
  var pendingAcceptanceRuns = [];
  var seen = Object.create(null);
  var seenAcc = Object.create(null);
  var liveAgents = Object.create(null);
  var livePairs = Object.create(null);
  var activeRunMap = Object.create(null);
  var pushAcc = function(r){
    if (!r || !r.id || seenAcc[r.id]) return;
    if (String(r.status || '') !== 'awaiting_acceptance') return;
    seenAcc[r.id] = true;
    pendingAcceptanceRuns.push(r);
  };
  var pushRun = function(r){
    if (!r || !r.id) return;
    if (String(r.status || '') === 'awaiting_acceptance') { pushAcc(r); return; }
    if (seen[r.id]) return;
    seen[r.id] = true;
    if (!ACTIVE_RUN_STATUSES[String(r.status || '')]) return;
    runningRuns.push(r);
    activeRunMap[r.id] = r;
    if (r.inFlight && r.inFlight.expertId) {
      liveAgents[r.inFlight.expertId] = true;
      livePairs[r.id + ':' + r.inFlight.expertId] = r.inFlight;
    }
    if (r.inFlightMap && typeof r.inFlightMap === 'object') {
      Object.keys(r.inFlightMap).forEach(function(k){
        var it = r.inFlightMap[k];
        if (it && it.expertId) {
          liveAgents[it.expertId] = true;
          livePairs[r.id + ':' + it.expertId] = it;
        }
      });
    }
  };
  if (detail) {
    if (Array.isArray(detail.pendingAcceptanceRuns)) detail.pendingAcceptanceRuns.forEach(pushAcc);
    if (Array.isArray(detail.activeRuns)) detail.activeRuns.forEach(pushRun);
    if (Array.isArray(detail.runs) && detail.runs[0]) pushRun(detail.runs[0]);
  }
  return {
    runningRuns: runningRuns,
    running: runningRuns.length > 0,
    liveAgents: liveAgents,
    livePairs: livePairs,
    activeRunMap: activeRunMap,
    pendingAcceptanceRuns: pendingAcceptanceRuns
  };
}

function isGroupLive(group, running, liveAgents, livePairs){
  if (!running || !group) return false;
  if (group.runId && livePairs) return !!livePairs[group.runId + ':' + group.agentId];
  return !!(liveAgents && liveAgents[group.agentId]);
}

function shouldFlushGroupOnUser(group, userMsg, activeRunMap){
  if (!group || !group.runId || !userMsg || !userMsg.runId) return true;
  if (String(group.runId) === String(userMsg.runId)) return true;
  return !(activeRunMap && activeRunMap[group.runId]);
}

function hasActiveRuns(detail){
  return collectActiveRunState(detail).running;
}

function shouldSendConcurrent(detail){
  var st = collectActiveRunState(detail);
  if (!st.running) return false;
  var latest = detail && detail.runs && detail.runs[0];
  if (latest && latest.status === 'awaiting_user') return false;
  if (Array.isArray(detail && detail.activeRuns)) {
    for (var i = 0; i < detail.activeRuns.length; i++) {
      if (detail.activeRuns[i] && detail.activeRuns[i].status === 'awaiting_user') return false;
    }
  }
  return true;
}

function isConcurrentRunSpec(r, detail){
  if (!r || typeof r !== 'object') return false;
  if (Array.isArray(r.tasks) && r.tasks.length >= 2) return true;
  if (r.inFlightMap && Object.keys(r.inFlightMap).length >= 2) return true;
  var room = (detail && detail.room) || r.room || {};
  var leadId = String(room.leadId || '');
  var revId = String(room.reviewerId || '');
  if (Array.isArray(r.mentionIds)) {
    var workers = r.mentionIds.filter(function(id){ return id && id !== leadId && id !== revId; });
    if (workers.length >= 2) return true;
  }
  var rounds = (r.clarification && Array.isArray(r.clarification.rounds)) ? r.clarification.rounds : [];
  for (var i = 0; i < rounds.length; i++) {
    var rd = rounds[i];
    if (rd && Array.isArray(rd.mentionIds)) {
      var cw = rd.mentionIds.filter(function(id){ return id && id !== leadId && id !== revId; });
      if (cw.length >= 2) return true;
    }
  }
  return false;
}

function scrubRoomDom(rid){
  if (!rid || typeof document === 'undefined') return;
  var msgBox = document.getElementById('mas-messages');
  if (!msgBox) return;
  var oldBanner = msgBox.querySelector('[data-mas-conc-settled-banner]');
  if (oldBanner && (!rid || !oldBanner.getAttribute('data-room-id') || oldBanner.getAttribute('data-room-id') === rid)) {
    oldBanner.remove();
  }
  msgBox.querySelectorAll('.mas-message.is-conc-item').forEach(function(n){
    if (rid && n.dataset && n.dataset.roomId && n.dataset.roomId !== rid) return;
    n.classList.remove('is-conc-item', 'is-conc-settled');
    n.removeAttribute('data-conc-open');
    var bar = n.querySelector('.mas-conc-msg-bar');
    if (bar) bar.remove();
  });
}

function enterNewBatch(st, rid){
  st.batchEpoch += 1;
  st.settledBatch = false;
  st.settledMode = '';
  st.settledSmartKey = '';
  st.userModeExplicit = '';
  st.activeOpenKey = '';
  st.lastFocusedKey = '';
  st.settledItemsMeta = null;
  st.concurrentRuns = Object.create(null);
  st.batchRunIds = Object.create(null);
  scrubRoomDom(rid);
}

function extractLaneRunId(sl){
  if (!sl) return '';
  if (typeof sl === 'object') return String(sl.runId || '');
  if (typeof sl === 'string' && sl.indexOf(':') > 0) return sl.split(':')[0];
  return '';
}

function syncRoomRuns(roomId, latestRun, activeRuns, serverLanes, detail){
  var rid = String(roomId || (detail && detail.room && detail.room.id) || activeRoom() || '_default');
  var st = getRoomState(rid);
  var info = collectActiveRunState(detail || { runs: latestRun ? [latestRun] : [], activeRuns: activeRuns || [] });
  var laneArr = Array.isArray(serverLanes) ? serverLanes.slice() : [];
  if (!laneArr.length && typeof window !== 'undefined' && typeof window.__abGetLiveLaneKeys === 'function') {
    var liveKeys = window.__abGetLiveLaneKeys(rid);
    if (Array.isArray(liveKeys) && liveKeys.length) laneArr = liveKeys;
  }
  var activeCount = info.runningRuns.length;
  var hasConcSpec = activeCount >= 2 || laneArr.length >= 2;
  if (!hasConcSpec) {
    for (var i = 0; i < info.runningRuns.length; i++) {
      var r0 = info.runningRuns[i];
      if (isConcurrentRunSpec(r0, detail) || st.concurrentRuns[r0.id]) {
        hasConcSpec = true;
        break;
      }
    }
  }
  var allLanesBelongToSettledBatch = st.settledBatch && laneArr.length > 0 && !info.running && laneArr.every(function(sl){
    var slRunId = extractLaneRunId(sl);
    return !slRunId || !!st.batchRunIds[slRunId];
  });
  var hasLiveSticky = !!(st.concurrentActive && laneArr.length >= 1 && !allLanesBelongToSettledBatch);
  var nowConcurrent = hasConcSpec || hasLiveSticky || (info.running && info.runningRuns.some(function(r){ return !!st.concurrentRuns[r.id]; }));
  if (nowConcurrent && !st.wasActiveConcurrent && !allLanesBelongToSettledBatch) {
    enterNewBatch(st, rid);
  }
  if (hasConcSpec && !allLanesBelongToSettledBatch) {
    info.runningRuns.forEach(function(r){
      if (activeCount >= 2 || laneArr.length >= 2 || isConcurrentRunSpec(r, detail) || st.concurrentRuns[r.id]) {
        st.concurrentRuns[r.id] = true;
        st.batchRunIds[r.id] = true;
      }
    });
    laneArr.forEach(function(sl){
      var slRunId = extractLaneRunId(sl);
      if (slRunId) {
        st.concurrentRuns[slRunId] = true;
        st.batchRunIds[slRunId] = true;
      }
    });
  }
  st.concurrentActive = allLanesBelongToSettledBatch ? false : nowConcurrent;
  if (st.concurrentActive) st.wasActiveConcurrent = true;
  return st;
}

function isLaneCollapsed(roomId, laneKey){
  var st = getRoomState(roomId);
  if (!st.concurrentActive) return false;
  if (st.userModeExplicit === 'expanded') return false;
  return st.activeOpenKey !== String(laneKey || '');
}

function shortPreview(s, maxLen){
  var clean = String(s || '').replace(/\s+/g, ' ').trim();
  if (!clean) return '';
  var chars = Array.from(clean);
  if (chars.length <= maxLen) return clean;
  return chars.slice(0, Math.max(1, maxLen - 1)).join('') + '…';
}

function shortPreviewTail(s, maxLen){
  var clean = String(s || '').replace(/\s+/g, ' ').trim();
  if (!clean) return '';
  var chars = Array.from(clean);
  if (chars.length <= maxLen) return clean;
  return '…' + chars.slice(-(Math.max(1, maxLen - 1))).join('');
}

function formatChars(n){
  var v = Number(n || 0);
  if (v >= 1000) return (v / 1000).toFixed(1) + 'k';
  return String(v);
}

function updateLiveHead(node, lane){
  if (!node || !lane) return;
  var head = node.querySelector('.mas-conc-head');
  if (!head) return;
  var rid = lane.roomId || activeRoom();
  var open = !isLaneCollapsed(rid, (node.getAttribute && node.getAttribute('data-live-lane')) || lane.key);
  node.setAttribute('data-conc-open', open ? '1' : '0');
  if (rid) head.setAttribute('data-room-id', String(rid));
  head.setAttribute('aria-expanded', open ? 'true' : 'false');

  var toolCnt = Array.isArray(lane.toolOrder) ? lane.toolOrder.length : 0;
  var thCnt = lane.thoughtMap ? Object.keys(lane.thoughtMap).length : 0;
  var cleanLen = visibleOutputText(lane.text || '').length;
  var preview = '';
  var sjsonSum = (lane.text && window.MasStreamJson && window.MasStreamJson.summarize) ? window.MasStreamJson.summarize(lane.text, lane.step, null) : '';
  if (sjsonSum) preview = shortPreview(sjsonSum, 72);
  else if (lane.text) preview = shortPreviewTail(visibleOutputText(lane.text), 72);
  else if (lane._renderedProgress) preview = shortPreview(lane._renderedProgress, 72);
  else if (toolCnt) preview = tr('正在调用工具…', 'Running tools…');
  else if (thCnt) preview = tr('正在深度思考…', 'Thinking…');
  else preview = tr('准备中…', 'Preparing…');

  var statusEl = head.querySelector('.mas-conc-status');
  if (statusEl) {
    statusEl.textContent = lane._completing
      ? tr('已完成', 'Done')
      : (lane.text ? tr('输出中', 'Streaming') : tr('思考中', 'Thinking'));
    statusEl.className = 'mas-conc-status ' + (lane._completing ? 'is-done' : 'is-live');
  }
  var prevEl = head.querySelector('.mas-conc-preview');
  if (prevEl) prevEl.textContent = preview;
  var metricsEl = head.querySelector('.mas-conc-metrics');
  if (metricsEl) {
    var parts = [];
    if (cleanLen > 0) parts.push(formatChars(cleanLen) + tr(' 字', ' ch'));
    if (toolCnt > 0) parts.push(toolCnt + tr(' 工具', ' tools'));
    metricsEl.textContent = parts.join(' · ') || 'LIVE';
  }
}

function concIcon(kind){
  var p = {
    accordion: '<rect x="2.5" y="2.5" width="11" height="5" rx="1.2"/><path d="M2.5 10.2h11M2.5 13.2h11"/>',
    collapse: '<path d="M5 3.2 8 6.2l3-3M3 8h10M5 12.8 8 9.8l3 3"/>',
    expand: '<path d="M5 6 8 3l3 3M3 8h10M5 10l3 3 3-3"/>'
  }[kind] || '';
  return '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">' + p + '</svg>';
}

function concIconBtn(opts){
  return '<button type="button" class="mas-conc-icon-btn' + (opts.active ? ' is-active' : '') + '"' +
    ' data-mas="' + esc(opts.action) + '"' +
    (opts.mode ? (' data-mode="' + esc(opts.mode) + '"') : '') +
    (opts.ridAttr || '') +
    ' data-conc-tip="' + esc(opts.tip) + '"' +
    ' aria-label="' + esc(opts.tip) + '">' + concIcon(opts.icon) + '</button>';
}

function buildBannerHtml(opts){
  var active = !!opts.active;
  var total = opts.total || 0;
  var liveCount = opts.liveCount || 0;
  var doneCount = Math.max(0, total - liveCount);
  var mode = opts.mode || 'accordion';
  var totalChars = opts.totalChars || 0;
  var ridAttr = opts.roomId ? (' data-room-id="' + esc(opts.roomId) + '"') : '';
  var tipAcc = tr('单卡聚焦（手风琴）：每次仅展开 1 张专家卡片，防止并发输出时页面跳动', 'Single-card focus (accordion): keeps 1 card open at a time to prevent scroll jump');
  var tipCol = tr('全部收起：将并发卡片折叠为单行进度条', 'Collapse all: fold all cards into one-line summaries');
  var tipExp = tr('全部展开：同时显示所有专家的完整输出', 'Expand all: show all concurrent outputs at once');
  if (active) {
    return '<div class="mas-conc-banner is-active" data-mas-conc-banner="1"' + ridAttr + '>' +
      '<div class="mas-conc-banner-info">' +
        '<span class="mas-conc-dot" aria-hidden="true"></span>' +
        '<strong>' + esc(tr('并发执行中', 'Concurrent running')) + '</strong>' +
        '<span>' + esc(tr('共 ' + total + ' 项（' + liveCount + ' 输出中 · ' + doneCount + ' 已完成）',
          total + ' items (' + liveCount + ' streaming · ' + doneCount + ' done)')) + '</span>' +
      '</div>' +
      '<div class="mas-conc-banner-acts"><div class="mas-conc-seg" role="group" aria-label="' + esc(tr('并发卡片视图切换', 'Concurrent view mode')) + '">' +
        concIconBtn({ action: 'conc-mode', mode: 'accordion', icon: 'accordion', active: mode === 'accordion', tip: tipAcc, ridAttr: ridAttr }) +
        concIconBtn({ action: 'conc-collapse-all', icon: 'collapse', active: mode === 'collapsed', tip: tipCol, ridAttr: ridAttr }) +
        concIconBtn({ action: 'conc-mode', mode: 'expanded', icon: 'expand', active: mode === 'expanded', tip: tipExp, ridAttr: ridAttr }) +
      '</div></div>' +
    '</div>';
  }
  var summaryTxt = tr('并发已完成', 'Concurrent completed');
  var detailTxt = tr('共 ' + total + ' 项 · ' + formatChars(totalChars) + ' 字', total + ' items · ' + formatChars(totalChars) + ' ch');
  return '<div class="mas-conc-banner is-settled" data-mas-conc-banner="1"' + ridAttr + '>' +
    '<div class="mas-conc-banner-info">' +
      '<span class="mas-conc-check" aria-hidden="true">✓</span>' +
      '<strong>' + esc(summaryTxt) + '</strong>' +
      '<span>' + esc(detailTxt) + '</span>' +
    '</div>' +
    '<div class="mas-conc-banner-acts"><div class="mas-conc-seg" role="group" aria-label="' + esc(tr('并发卡片视图切换', 'Concurrent view mode')) + '">' +
      concIconBtn({ action: 'conc-mode', mode: 'accordion', icon: 'accordion', active: mode === 'accordion' || mode === 'smart-focus', tip: tipAcc, ridAttr: ridAttr }) +
      concIconBtn({ action: 'conc-mode', mode: 'collapsed', icon: 'collapse', active: mode === 'collapsed', tip: tipCol, ridAttr: ridAttr }) +
      concIconBtn({ action: 'conc-mode', mode: 'expanded', icon: 'expand', active: mode === 'expanded', tip: tipExp, ridAttr: ridAttr }) +
    '</div></div>' +
  '</div>';
}

function upsertBanner(existing, parent, beforeNode, attrExtra, sig, html){
  if (existing && existing.dataset && existing.dataset.concBannerSig === sig) return existing;
  var tmp = document.createElement('div');
  tmp.innerHTML = html;
  var next = tmp.firstElementChild;
  if (!next) return existing;
  next.dataset.concBannerSig = sig;
  if (attrExtra) next.setAttribute(attrExtra, '1');
  if (existing && existing.parentNode) {
    existing.parentNode.replaceChild(next, existing);
  } else if (parent) {
    if (beforeNode && beforeNode.parentNode === parent) parent.insertBefore(next, beforeNode);
    else if (beforeNode && beforeNode.parentNode) beforeNode.parentNode.insertBefore(next, beforeNode);
    else parent.insertBefore(next, parent.firstElementChild || null);
  }
  return next;
}

function syncLiveLanesHost(roomId, lanesMap){
  var host = document.getElementById('mas-live-lanes');
  if (!host) return;
  var rid = String(roomId || activeRoom() || '');
  var keys = Object.keys(lanesMap || {});
  var laneObjs = keys.map(function(k){ return lanesMap[k]; }).filter(Boolean);
  var st = syncRoomRuns(rid, null, null, laneObjs, null);
  host.classList.toggle('is-conc-mode', !!st.concurrentActive);
  keys.forEach(function(k){
    var ln = lanesMap[k];
    var node = findChildByAttr(host, 'data-live-lane', k);
    if (!node || !ln) return;
    if (st.concurrentActive) {
      updateLiveHead(node, ln);
    } else {
      node.removeAttribute('data-conc-open');
    }
  });
  var existingBanner = host.querySelector('[data-mas-conc-banner]');
  if (st.concurrentActive && keys.length > 0) {
    var msgBox = document.getElementById('mas-messages');
    var doneMsgs = 0;
    if (msgBox) {
      msgBox.querySelectorAll('.mas-message.is-conc-item').forEach(function(n){
        if (n.dataset && st.batchRunIds[n.dataset.runId || '']) doneMsgs++;
      });
    }
    var mode = st.userModeExplicit || 'accordion';
    var sig = ['a', rid, keys.length, doneMsgs, mode].join(':');
    upsertBanner(
      existingBanner, host, host.firstElementChild, '', sig,
      buildBannerHtml({ active: true, total: keys.length + doneMsgs, liveCount: keys.length, mode: mode, roomId: rid })
    );
  } else if (existingBanner) {
    existingBanner.remove();
  }
}

function decorateRowNode(node, row){
  if (!node || !row || row.type !== 'message' || !row.message) return;
  var m = row.message;
  node.dataset.seq = m.seq != null ? String(m.seq) : '';
  node.dataset.runId = String(m.runId || '');
  node.dataset.sender = String(m.sender || '');
  node.dataset.step = String(m.step || '');
  node.dataset.textLen = String(visibleOutputText(m.text || '').length);
  node.dataset.concKey = canonicalKey(m.runId, m.sender, m.step, m.seq);
}

function renderMsgBarContent(bar, m, node, open, roomId){
  var key = node.dataset.concKey || canonicalKey(m.runId, m.sender, m.step, m.seq);
  var headStrong = node.querySelector('header strong');
  var who = headStrong ? headStrong.textContent : (m.sender || 'Expert');
  var stepEl = node.querySelector('header .mas-step-pill');
  var stepTxt = stepEl ? stepEl.textContent : '';
  var cleanBody = visibleOutputText(m.text || '');
  var textLen = cleanBody.length;
  var preview = shortPreview(cleanBody, 76);
  var sig = [key, who, stepTxt, textLen, preview].join('|');
  bar.setAttribute('data-conc-key', key);
  if (roomId) bar.setAttribute('data-room-id', String(roomId));
  bar.setAttribute('aria-expanded', open ? 'true' : 'false');
  if (bar.dataset && bar.dataset.concBarSig === sig) return;
  if (bar.dataset) bar.dataset.concBarSig = sig;
  bar.innerHTML =
    '<span class="mas-conc-status is-done">' + esc(tr('已完成', 'Done')) + '</span>' +
    '<strong class="mas-conc-who">' + esc(who) + '</strong>' +
    (stepTxt ? '<span class="mas-conc-step">' + esc(stepTxt) + '</span>' : '') +
    '<span class="mas-conc-preview">' + esc(preview || tr('点击查看完整输出', 'Click to expand output')) + '</span>' +
    '<span class="mas-conc-metrics">' + esc(formatChars(textLen) + tr(' 字', ' ch')) + '</span>' +
    '<svg class="mas-chev" viewBox="0 0 12 12" aria-hidden="true"><path d="M4 2.2 8 6l-4 3.8"/></svg>';
}

function ensureMsgBar(node, m, open, roomId){
  var bubble = node.querySelector('.mas-bubble');
  if (!bubble) return;
  var bar = bubble.querySelector('.mas-conc-msg-bar');
  if (!bar) {
    bar = document.createElement('button');
    bar.type = 'button';
    bar.className = 'mas-conc-msg-bar';
    bar.setAttribute('data-mas', 'conc-toggle');
    renderMsgBarContent(bar, m, node, open, roomId);
    bubble.insertBefore(bar, bubble.firstChild);
  } else {
    renderMsgBarContent(bar, m, node, open, roomId);
  }
}

function isMessageOpenInBatch(st, node, isSettled){
  var key = node.dataset.concKey || '';
  var step = node.dataset.step || '';
  if (st.userModeExplicit === 'expanded') return true;
  if (st.userModeExplicit === 'collapsed') return false;
  if (st.userModeExplicit === 'accordion') return st.activeOpenKey === key;
  if (!isSettled) return st.activeOpenKey === key;
  if (st.settledMode === 'expanded') return true;
  if (st.settledMode === 'collapsed') return false;
  if (st.settledMode === 'smart-focus') {
    if (step === 'synthesize' || step === 'lead-reply') return true;
    if (st.lastFocusedKey && key === st.lastFocusedKey) return true;
    return !!(st.settledSmartKey && key === st.settledSmartKey);
  }
  return true;
}

function applyAccordionDom(roomId){
  var st = getRoomState(roomId);
  var liveHost = document.getElementById('mas-live-lanes');
  if (liveHost) {
    liveHost.classList.toggle('is-conc-mode', !!st.concurrentActive);
    liveHost.querySelectorAll('[data-live-lane]').forEach(function(node){
      var k = node.getAttribute('data-live-lane') || '';
      var open = !isLaneCollapsed(roomId, k);
      node.setAttribute('data-conc-open', open ? '1' : '0');
      var head = node.querySelector('.mas-conc-head');
      if (head) head.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (open && typeof window.__abRenderLiveLaneNow === 'function') {
        window.__abRenderLiveLaneNow(k);
      }
    });
  }
  var msgBox = document.getElementById('mas-messages');
  if (msgBox) {
    var settled = !st.concurrentActive && st.settledBatch;
    msgBox.querySelectorAll('.mas-message.is-conc-item').forEach(function(node){
      var rid = node.dataset.runId || '';
      if (!st.batchRunIds[rid]) return;
      var open = isMessageOpenInBatch(st, node, settled);
      node.setAttribute('data-conc-open', open ? '1' : '0');
      node.classList.toggle('is-conc-settled', settled);
      var bar = node.querySelector('.mas-conc-msg-bar');
      if (bar) bar.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
    var settledBanner = msgBox.querySelector('[data-mas-conc-settled-banner]');
    if (settledBanner) {
      if (!settled || !st.settledItemsMeta) {
        settledBanner.remove();
      } else {
        var mMode = st.userModeExplicit || st.settledMode || 'expanded';
        var sSig = ['s', st.roomId, st.batchEpoch, st.settledItemsMeta.total, st.settledItemsMeta.totalChars, mMode].join(':');
        upsertBanner(
          settledBanner, msgBox, null, 'data-mas-conc-settled-banner', sSig,
          buildBannerHtml({ active: false, total: st.settledItemsMeta.total, totalChars: st.settledItemsMeta.totalChars, mode: mMode, roomId: st.roomId })
        );
      }
    }
  }
}

function captureFirstVisibleAnchor(root){
  if (!root || !root.children) return { top: root ? root.scrollTop : 0 };
  var rTop = root.getBoundingClientRect ? root.getBoundingClientRect().top : 0;
  for (var i = 0; i < root.children.length; i++) {
    var ch = root.children[i];
    if (!ch || !ch.getBoundingClientRect) continue;
    var rect = ch.getBoundingClientRect();
    if (rect.bottom > rTop) return { node: ch, delta: rect.top - rTop, top: root.scrollTop, h: root.scrollHeight };
  }
  return { top: root.scrollTop, h: root.scrollHeight };
}

function restoreVisualAnchor(root, anc){
  if (!root || !anc) return;
  if (anc.node && anc.node.isConnected && anc.node.getBoundingClientRect && root.getBoundingClientRect) {
    var curDelta = anc.node.getBoundingClientRect().top - root.getBoundingClientRect().top;
    root.scrollTop = Math.max(0, root.scrollTop + curDelta - anc.delta);
  } else {
    root.scrollTop = Math.max(0, (anc.top || 0) + (root.scrollHeight - (anc.h || root.scrollHeight)));
  }
}

function afterRenderMessages(root, detail, messages, opts){
  if (!root || !detail || !detail.room || !detail.room.id) return;
  opts = opts || {};
  var rid = String(detail.room.id);
  var st = getRoomState(rid);
  var actState = collectActiveRunState(detail);
  var liveHost = document.getElementById('mas-live-lanes');
  var liveKeys = [];
  if (typeof window !== 'undefined' && typeof window.__abGetLiveLaneKeys === 'function') {
    var srcKeys = window.__abGetLiveLaneKeys(rid);
    if (Array.isArray(srcKeys)) liveKeys = srcKeys;
  }
  if (!liveKeys.length && liveHost && liveHost.querySelectorAll) {
    liveHost.querySelectorAll('[data-live-lane]').forEach(function(n){
      var nRoom = n.getAttribute('data-room-id');
      if (nRoom && nRoom !== rid) return;
      var k = n.getAttribute('data-live-lane');
      if (k) liveKeys.push(k);
    });
  }
  var liveCount = liveKeys.length;
  var latestRun = detail.runs && detail.runs[0];
  syncRoomRuns(rid, latestRun, detail.activeRuns, liveKeys, detail);

  var msgBySeq = Object.create(null);
  (messages || []).forEach(function(m){
    if (m && m.seq != null && m.seq !== '') msgBySeq[String(m.seq)] = m;
  });

  var justSettled = false;
  if (st.wasActiveConcurrent && st.settledEpoch !== st.batchEpoch && !actState.running && liveCount === 0) {
    st.wasActiveConcurrent = false;
    st.concurrentActive = false;
    st.settledBatch = true;
    st.settledEpoch = st.batchEpoch;
    justSettled = true;
  }

  var scrollUp = !!(window.__abIsCollabUserScrolledUp && window.__abIsCollabUserScrolledUp());
  var anchor = (justSettled && scrollUp) ? captureFirstVisibleAnchor(root) : null;

  var batchNodes = [];
  var totalChars = 0;
  var hasFocus = false;
  root.querySelectorAll('.mas-message').forEach(function(node){
    var seq = node.dataset.seq;
    var m = (seq != null && seq !== '') ? msgBySeq[seq] : null;
    if (!m || !isCollapsibleOutputMessage(m)) return;
    var mRunId = String(m.runId || '');
    if (!mRunId || !st.batchRunIds[mRunId]) return;
    node.dataset.roomId = rid;
    node.classList.add('is-conc-item');
    batchNodes.push(node);
    totalChars += visibleOutputText(m.text || '').length;
    if (st.lastFocusedKey && node.dataset.concKey === st.lastFocusedKey) hasFocus = true;
  });

  if (justSettled && batchNodes.length >= 2) {
    if (!hasFocus && batchNodes[0]) st.settledSmartKey = batchNodes[0].dataset.concKey || '';
    if (!st.userModeExplicit) {
      st.settledMode = (batchNodes.length <= SMART_EXPAND_MAX_ITEMS && totalChars <= SMART_EXPAND_MAX_CHARS)
        ? 'expanded'
        : 'smart-focus';
    }
    st.settledItemsMeta = { total: batchNodes.length, totalChars: totalChars };
  } else if (batchNodes.length >= 2 && st.settledBatch) {
    st.settledItemsMeta = { total: batchNodes.length, totalChars: totalChars };
  }

  var settled = !st.concurrentActive && st.settledBatch;
  batchNodes.forEach(function(node){
    var m = msgBySeq[node.dataset.seq];
    var open = isMessageOpenInBatch(st, node, settled);
    ensureMsgBar(node, m, open, rid);
  });

  var oldBanner = root.querySelector('[data-mas-conc-settled-banner]');
  if (settled && batchNodes.length >= 2) {
    var mMode = st.userModeExplicit || st.settledMode || 'expanded';
    var sSig = ['s', rid, st.batchEpoch, batchNodes.length, totalChars, mMode].join(':');
    upsertBanner(
      oldBanner, root, batchNodes[0], 'data-mas-conc-settled-banner', sSig,
      buildBannerHtml({ active: false, total: batchNodes.length, totalChars: totalChars, mode: mMode, roomId: rid })
    );
  } else if (oldBanner) {
    oldBanner.remove();
  }

  applyAccordionDom(rid);
  if (justSettled && !scrollUp && opts.shouldScrollBottom && typeof opts.scrollBottom === 'function') {
    opts.scrollBottom(false);
  } else if (justSettled && scrollUp && anchor) {
    restoreVisualAnchor(root, anchor);
  }
}

function toggleItem(roomId, itemKey){
  var rid = String(roomId || activeRoom() || '');
  var st = getRoomState(rid);
  var key = String(itemKey || '');
  if (!key) return;
  var wasOpen = false;
  if (st.concurrentActive && !st.userModeExplicit) {
    wasOpen = (st.activeOpenKey === key);
    st.activeOpenKey = wasOpen ? '' : key;
  } else {
    if (st.userModeExplicit === 'expanded') {
      wasOpen = true;
    } else if (st.userModeExplicit === 'collapsed') {
      wasOpen = false;
    } else if (st.userModeExplicit === 'accordion') {
      wasOpen = (st.activeOpenKey === key);
    } else if (st.settledBatch) {
      if (st.settledMode === 'expanded') wasOpen = true;
      else if (st.settledMode === 'smart-focus') {
        wasOpen = (key === st.lastFocusedKey || key === st.settledSmartKey);
        if (!wasOpen && typeof document !== 'undefined') {
          var msgBox = document.getElementById('mas-messages');
          var nd = msgBox ? msgBox.querySelector('.mas-message.is-conc-item[data-conc-open="1"]') : null;
          if (nd && nd.dataset && nd.dataset.concKey === key) wasOpen = true;
        }
      }
    }
    st.userModeExplicit = 'accordion';
    st.activeOpenKey = wasOpen ? '' : key;
  }
  if (st.activeOpenKey) st.lastFocusedKey = st.activeOpenKey;
  applyAccordionDom(rid);
  if (st.activeOpenKey) {
    var host = document.getElementById('mas-live-lanes');
    var ln = host ? findChildByAttr(host, 'data-live-lane', st.activeOpenKey) : null;
    if (ln && ln.scrollIntoView) {
      try { ln.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); } catch(e){}
    }
  }
}

function setMode(roomId, mode){
  var rid = String(roomId || activeRoom() || '');
  var st = getRoomState(rid);
  st.userModeExplicit = String(mode || 'accordion');
  if (mode === 'collapsed') st.activeOpenKey = '';
  applyAccordionDom(rid);
}

function syncActiveRunsBar(roomId, detail){
  var form = document.getElementById('mas-send-form');
  if (!form || !form.parentNode) return;
  var bar = document.getElementById('mas-active-runs-bar');
  var stInfo = collectActiveRunState(detail);
  var runs = stInfo.runningRuns;
  if (!runs.length) {
    if (bar) { bar.hidden = true; bar.innerHTML = ''; }
    return;
  }
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'mas-active-runs-bar';
    bar.className = 'mas-active-runs-bar';
    form.parentNode.insertBefore(bar, form);
  }
  bar.hidden = false;
  var rst = getRoomState(roomId);
  var sig = String(roomId || '') + '|' + runs.map(function(r){ return [r.id, r.status, r.phase, r.lane || 'main', rst.cancelling[r.id] ? 1 : 0].join(':'); }).join('|') + '|' + (rst.cancelling._all ? 1 : 0);
  if (bar.dataset.runsSig === sig) return;
  bar.dataset.runsSig = sig;
  var stopAllBtn = runs.length >= 2
    ? ('<button type="button" class="btn sm mas-active-runs-stop-all" data-mas="conc-stop-all" data-room-id="' + esc(roomId) + '"' + (rst.cancelling._all ? ' disabled' : '') + ' title="' + esc(tr('停止本群全部并发运行任务', 'Stop all concurrent runs in room')) + '">' + esc(tr('全部停止', 'Stop all')) + '</button>')
    : '';
  var html = '<span class="mas-active-runs-label">' + esc(runs.length > 1 ? tr('⚡ 并发调度 (' + runs.length + ')', '⚡ Concurrent (' + runs.length + ')') : tr('运行中', 'Running')) + '</span>' +
    '<div class="mas-active-runs-list">' +
    runs.map(function(r, idx){
      var laneLbl = (r.lane && r.lane !== 'main') ? (tr('并发 #', 'Lane ') + (idx + 1)) : tr('主任务', 'Main');
      var obj = shortPreview(r.objective || '', 32) || String(r.id || '').slice(0, 8);
      var tA = normTsSec(r.turnStartedAt);
      var tB = normTsSec(r.createdAt);
      var tsSec = tA != null ? tA : (tB != null ? tB : (Date.now() / 1000));
      var sinceMs = Math.round(tsSec * 1000);
      var disAttr = rst.cancelling[r.id] ? ' disabled' : '';
      return '<div class="mas-active-run-chip" data-run-id="' + esc(r.id) + '">' +
        '<button type="button" class="mas-active-run-inspect" data-mas="conc-inspect-run" data-id="' + esc(r.id) + '" title="' + esc(r.objective || '') + '">' +
          '<span class="mas-active-run-lane">' + esc(laneLbl) + '</span>' +
          '<span class="mas-active-run-obj">' + esc(obj) + '</span>' +
          '<span class="mas-active-run-sec" data-live-since="' + sinceMs + '">0s</span>' +
        '</button>' +
        '<button type="button" class="mas-active-run-stop" data-mas="conc-stop-run" data-room-id="' + esc(roomId) + '" data-id="' + esc(r.id) + '"' + disAttr + ' title="' + esc(tr('仅停止此任务', 'Stop this run')) + '" aria-label="' + esc(tr('停止此任务', 'Stop this run')) + '">×</button>' +
      '</div>';
    }).join('') +
    '</div>' + stopAllBtn;
  bar.innerHTML = html;
}

function syncContinueAndBatchBar(st){
  if (typeof document === 'undefined') return;
  var contBar = document.getElementById('mas-continue-bar');
  if (contBar) {
    var accRuns = st.pendingAcceptanceRuns || [];
    contBar.hidden = !accRuns.length;
    var span = contBar.querySelector('span');
    var accBtn = contBar.querySelector('[data-mas="accept"],[data-mas="conc-accept-all"]');
    if (accRuns.length >= 2) {
      if (span) span.textContent = tr('已完成 ' + accRuns.length + ' 项并发交付 · 发送消息将自动结清全部，或一键批量验收', accRuns.length + ' concurrent deliverables ready · sending auto-accepts all, or batch accept');
      if (accBtn) {
        accBtn.setAttribute('data-mas', 'conc-accept-all');
        accBtn.textContent = tr('✓ 全部验收 (' + accRuns.length + ')', '✓ Accept all (' + accRuns.length + ')');
      }
    } else if (accRuns.length === 1) {
      if (span) span.textContent = tr('上一轮已交付 · 发送消息将自动结清并开始下轮', 'Previous turn delivered · sending continues cleanly');
      if (accBtn) {
        accBtn.setAttribute('data-mas', 'accept');
        accBtn.setAttribute('data-run-id', String(accRuns[0].id || ''));
        accBtn.textContent = tr('✓ 验收', '✓ Accept');
      }
    }
  }
  var formNode = document.getElementById ? document.getElementById('mas-send-form') : null;
  var mentionBar = (formNode && formNode.querySelector) ? formNode.querySelector('.mas-mention-bar') : (document.querySelector ? document.querySelector('#mas-send-form .mas-mention-bar') : null);
  if (mentionBar && !document.getElementById('mas-batch-btn')) {
    var batchBtn = document.createElement('button');
    batchBtn.type = 'button';
    batchBtn.id = 'mas-batch-btn';
    batchBtn.className = 'btn sm mas-mention-trigger';
    batchBtn.setAttribute('data-mas', 'conc-batch-open');
    batchBtn.title = tr('一次并发派发多个独立任务并聚合返回结果', 'Dispatch multiple concurrent independent tasks in one batch');
    batchBtn.textContent = tr('⚡ 批量并发', '⚡ Batch');
    var selHost = mentionBar.querySelector('.mas-mention-selection');
    if (selHost) mentionBar.insertBefore(batchBtn, selHost);
    else mentionBar.appendChild(batchBtn);
  }
}

function syncComposer(detail, els){
  var st = collectActiveRunState(detail);
  var conc = shouldSendConcurrent(detail);
  if (els && els.stopBtn) els.stopBtn.hidden = !st.running;
  syncContinueAndBatchBar(st);
  if (els && els.sendBtn) {
    els.sendBtn.classList.toggle('is-concurrent-send', conc);
    if (conc) {
      if (els.sendBtn.dataset && els.sendBtn.dataset.origTitleSet !== '1') {
        els.sendBtn.dataset.origTitleSet = '1';
        els.sendBtn.dataset.origHasTitle = (els.sendBtn.hasAttribute && els.sendBtn.hasAttribute('title')) ? '1' : '0';
        els.sendBtn.dataset.origTitle = els.sendBtn.title || '';
        els.sendBtn.dataset.origHasAria = (els.sendBtn.hasAttribute && els.sendBtn.hasAttribute('aria-label')) ? '1' : '0';
        els.sendBtn.dataset.origAria = (els.sendBtn.getAttribute && els.sendBtn.getAttribute('aria-label')) || '';
      }
      var t = tr('并发派发新任务（当前已有 ' + st.runningRuns.length + ' 个任务运行中）(Enter 发送 · Ctrl+Enter 换行)',
                 'Dispatch concurrent task (' + st.runningRuns.length + ' running) (Enter · Ctrl+Enter newline)');
      els.sendBtn.title = t;
      els.sendBtn.setAttribute('aria-label', t);
    } else if (els.sendBtn.dataset && els.sendBtn.dataset.origTitleSet === '1') {
      if (els.sendBtn.dataset.origHasTitle === '1') {
        els.sendBtn.title = els.sendBtn.dataset.origTitle || '';
      } else {
        els.sendBtn.title = '';
        if (els.sendBtn.removeAttribute) els.sendBtn.removeAttribute('title');
      }
      if (els.sendBtn.dataset.origHasAria === '1') {
        els.sendBtn.setAttribute('aria-label', els.sendBtn.dataset.origAria || '');
      } else if (els.sendBtn.removeAttribute) {
        els.sendBtn.removeAttribute('aria-label');
      }
      delete els.sendBtn.dataset.origTitle;
      delete els.sendBtn.dataset.origTitleSet;
      delete els.sendBtn.dataset.origHasTitle;
      delete els.sendBtn.dataset.origAria;
      delete els.sendBtn.dataset.origHasAria;
    }
  }
  syncActiveRunsBar((detail && detail.room && detail.room.id) || activeRoom(), detail);
}

function updateTimerPill(pill, detail, helpers){
  if (!pill || !detail || !helpers) return false;
  var st = collectActiveRunState(detail);
  if (st.runningRuns.length < 2) {
    pill.className = 'mas-run-timer';
    pill.hidden = true;
    pill.innerHTML = '';
    return false;
  }
  var earliest = st.runningRuns.reduce(function(acc, r){
    var ts = normTsSec(r.turnStartedAt);
    if (ts == null) ts = normTsSec(r.createdAt);
    if (ts == null) ts = Date.now() / 1000;
    return (acc == null || ts < acc) ? ts : acc;
  }, null);
  var sinceMs = Math.round((earliest != null ? earliest : (Date.now() / 1000)) * 1000);
  var liveSec = Math.max(0, (Date.now() - sinceMs) / 1000);
  pill.hidden = false;
  pill.className = 'mas-run-timer is-live is-concurrent';
  var prefix = tr('⚡ ' + st.runningRuns.length + ' 并发 ', '⚡ ' + st.runningRuns.length + ' conc ');
  pill.innerHTML = '<span class="mas-status-dot" aria-hidden="true"></span><span data-live-since="' + sinceMs + '" data-live-base="0" data-live-prefix="' + esc(prefix) + '">' + esc(prefix + helpers.formatDuration(liveSec)) + '</span>';
  return true;
}

function resolveClickRoom(btn, ctx){
  if (btn && btn.getAttribute) {
    var br = btn.getAttribute('data-room-id');
    if (br) return br;
    if (btn.closest) {
      var host = btn.closest('[data-room-id]');
      if (host && host.getAttribute('data-room-id')) return host.getAttribute('data-room-id');
    }
  }
  return (ctx && ctx.roomId) || activeRoom();
}

function handleClick(action, btn, ctx){
  var rid = resolveClickRoom(btn, ctx);
  if (action === 'conc-toggle') {
    var key = btn.getAttribute('data-conc-key') || '';
    toggleItem(rid, key);
    return true;
  }
  if (action === 'conc-mode') {
    setMode(rid, btn.getAttribute('data-mode') || 'accordion');
    return true;
  }
  if (action === 'conc-collapse-all') {
    setMode(rid, 'collapsed');
    return true;
  }
  if (action === 'conc-inspect-run') {
    if (ctx && typeof ctx.selectHistoryRun === 'function') {
      ctx.selectHistoryRun(btn.getAttribute('data-id') || '');
    }
    return true;
  }
  if (action === 'conc-stop-run') {
    var stopId = btn.getAttribute('data-id') || '';
    var rst = getRoomState(rid);
    if (stopId && !rst.cancelling[stopId] && ctx && typeof ctx.request === 'function') {
      rst.cancelling[stopId] = true;
      btn.disabled = true;
      var finish = function(){
        delete rst.cancelling[stopId];
        if (btn.isConnected) btn.disabled = false;
        var actBar = typeof document !== 'undefined' ? document.getElementById('mas-active-runs-bar') : null;
        if (actBar && actBar.querySelectorAll) {
          actBar.querySelectorAll('[data-mas="conc-stop-run"]').forEach(function(b){
            if (b.getAttribute('data-id') === stopId) b.disabled = false;
          });
        }
      };
      try {
        Promise.resolve(ctx.request('/control', { runId: stopId, action: 'cancel' })).then(
          function(){
            finish();
            if (ctx.toast) ctx.toast(tr('已停止指定并发任务', 'Stopped concurrent run'));
            if (ctx.loadRoom) return ctx.loadRoom(false);
          },
          function(err){
            finish();
            if (ctx.fail) ctx.fail(err);
          }
        );
      } catch (syncErr) {
        finish();
        if (ctx.fail) ctx.fail(syncErr);
      }
    }
    return true;
  }
  if (action === 'conc-stop-all') {
    var rstAll = getRoomState(rid);
    if (rid && !rstAll.cancelling._all && ctx && typeof ctx.request === 'function') {
      rstAll.cancelling._all = true;
      btn.disabled = true;
      var finishAll = function(){
        delete rstAll.cancelling._all;
        if (btn.isConnected) btn.disabled = false;
      };
      Promise.resolve(ctx.request('/control', { roomId: rid, action: 'cancel_all' })).then(
        function(res){
          finishAll();
          var cnt = (res && res.run && res.run.cancelledCount) || 0;
          if (ctx.toast) ctx.toast(tr('已停止本群 ' + cnt + ' 个并发任务', 'Stopped ' + cnt + ' concurrent runs'));
          if (ctx.loadRoom) return ctx.loadRoom(false);
        },
        function(err){
          finishAll();
          if (ctx.fail) ctx.fail(err);
        }
      );
    }
    return true;
  }
  if (action === 'conc-accept-all') {
    if (rid && ctx && typeof ctx.openModal === 'function' && typeof ctx.request === 'function') {
      var accCnt = collectActiveRunState(ctx.detail).pendingAcceptanceRuns.length;
      ctx.openModal(
        tr('批量人工验收 (' + accCnt + ' 项)', 'Batch human acceptance (' + accCnt + ')'),
        '<p>' + esc(tr('请填写实际核验证据与剩余风险，将一键结清本群全部待验收并发任务。', 'Record verified evidence and remaining risks to accept all pending concurrent deliverables.')) + '</p>' +
        '<textarea id="mas-batch-accept-note" rows="4" maxlength="2000" required placeholder="' + esc(tr('例如：已完成单测与实机验证，结论一致…', 'e.g. Verified tests and runtime checks…')) + '"></textarea>',
        function(close){
          var ta = document.getElementById('mas-batch-accept-note');
          var note = ta ? ta.value.trim() : '';
          if (!note) { if (ta) ta.focus(); return false; }
          var okBtn = document.getElementById('m-ok');
          if (okBtn) okBtn.disabled = true;
          ctx.request('/control', { roomId: rid, action: 'accept_all', note: note }).then(
            function(res){
              close();
              var n = (res && res.run && res.run.acceptedCount) || accCnt;
              if (ctx.toast) ctx.toast(tr('已批量验收 ' + n + ' 项任务', 'Accepted ' + n + ' runs'));
              if (ctx.loadRoom) return ctx.loadRoom(false);
            },
            function(err){
              if (okBtn) okBtn.disabled = false;
              if (ctx.fail) ctx.fail(err);
            }
          );
          return false;
        },
        tr('全部验收', 'Accept all')
      );
    }
    return true;
  }
  if (action === 'conc-batch-open') {
    if (rid && ctx && typeof ctx.openModal === 'function' && typeof ctx.request === 'function') {
      var mentionIds = typeof ctx.selectedMentionIds === 'function' ? ctx.selectedMentionIds() : [];
      var compCfg = typeof ctx.gatewayCompressionConfig === 'function' ? ctx.gatewayCompressionConfig() : undefined;
      ctx.openModal(
        tr('⚡ 批量并发派发多任务', '⚡ Batch Concurrent Dispatch'),
        '<div class="mas-batch-modal">' +
          '<p>' + esc(tr('每行输入一个独立任务（若单个任务含多行，可用单独一行 --- 分隔）；系统将为每个任务自动分配独立并行泳道并乱序实时返回。', 'Enter one task per line (or separate multi-line tasks with ---); each gets a parallel lane and streams out-of-order.')) + '</p>' +
          '<textarea id="mas-batch-tasks" rows="7" maxlength="24000" placeholder="' + esc(tr('任务 1：分析模块 A 性能瓶颈\n任务 2：审计模块 B 并发锁安全\n任务 3：梳理前端渲染卡顿点', 'Task 1: Analyze module A\nTask 2: Audit module B locks\nTask 3: Profile UI rendering')) + '"></textarea>' +
        '</div>',
        function(close){
          var ta = document.getElementById('mas-batch-tasks');
          var raw = ta ? ta.value.trim() : '';
          if (!raw) { if (ta) ta.focus(); return false; }
          var items = /^\s*---\s*$/m.test(raw)
            ? raw.split(/^\s*---\s*$/m).map(function(s){ return s.trim(); }).filter(Boolean)
            : raw.split(/\r?\n/).map(function(s){ return s.trim(); }).filter(Boolean);
          if (!items.length) { if (ta) ta.focus(); return false; }
          var okBtn = document.getElementById('m-ok');
          if (okBtn) okBtn.disabled = true;
          var tasks = items.map(function(t){
            var obj = { text: t };
            if (mentionIds && mentionIds.length) obj.mentionIds = mentionIds;
            return obj;
          });
          ctx.request('/send-batch', { roomId: rid, tasks: tasks, compressionConfig: compCfg }).then(
            function(res){
              close();
              var b = (res && res.batch) || {};
              if (ctx.toast) ctx.toast(tr('已并发派发 ' + (b.submittedCount || tasks.length) + ' 项任务', 'Dispatched ' + (b.submittedCount || tasks.length) + ' concurrent tasks'));
              if (ctx.loadRoom) return ctx.loadRoom(false);
            },
            function(err){
              if (okBtn) okBtn.disabled = false;
              if (ctx.fail) ctx.fail(err);
            }
          );
          return false;
        },
        tr('立即并发派发', 'Dispatch batch')
      );
    }
    return true;
  }
  return false;
}

function onRoomSwitch(roomId){
  var st = getRoomState(roomId);
  st.activeOpenKey = '';
}

window.MasConcurrent = {
  canonicalKey: canonicalKey,
  agentGroupKey: agentGroupKey,
  collectActiveRunState: collectActiveRunState,
  isGroupLive: isGroupLive,
  shouldFlushGroupOnUser: shouldFlushGroupOnUser,
  hasActiveRuns: hasActiveRuns,
  shouldSendConcurrent: shouldSendConcurrent,
  syncRoomRuns: syncRoomRuns,
  isLaneCollapsed: isLaneCollapsed,
  updateLiveHead: updateLiveHead,
  syncLiveLanesHost: syncLiveLanesHost,
  decorateRowNode: decorateRowNode,
  afterRenderMessages: afterRenderMessages,
  toggleItem: toggleItem,
  setMode: setMode,
  syncComposer: syncComposer,
  syncActiveRunsBar: syncActiveRunsBar,
  updateTimerPill: updateTimerPill,
  handleClick: handleClick,
  onRoomSwitch: onRoomSwitch,
  disposeRoom: disposeRoom,
  _getState: getRoomState
};
})();
