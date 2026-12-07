/* Parallel Multi-Agent Live Streaming Lanes, Memory Modal & Quant Team Preset */
(function(){
'use strict';

var lanes = Object.create(null);
var pending = Object.create(null);
var serverActiveRooms = Object.create(null);
var preparedLiveExperts = Object.create(null);
var rafId = 0;

function clEsc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

function clTr(zh, en){
  return (typeof state !== 'undefined' && state && state.lang === 'en') ? en : zh;
}

function activeRoom(){
  try { return localStorage.getItem('allharness.mas.roomId') || ''; } catch(e){ return ''; }
}

function smartJoinThought(prev, next){
  if (!prev) return next;
  if (!next) return prev;
  if (/^[\.,;:!\?\)\]\}，。；：！？、]/.test(next)) return prev + next;
  if (/\n$/.test(prev)) return prev + next;
  if (/[A-Za-z0-9_\)\]\}]$/.test(prev) && /^[A-Za-z0-9_\(\[\{]/.test(next)) return prev + ' ' + next;
  return prev + '\n' + next;
}

function normalizeProcessItems(items, inlineThoughts){
  var entries = [];
  var toolByKey = Object.create(null);
  var thoughtByKey = Object.create(null);
  var openLegacyTool = Object.create(null);
  var list = Array.isArray(items) ? items : [];
  for (var i = 0; i < list.length; i++) {
    var m = list[i];
    if (!m) continue;
    var step = String(m.step || '');
    if (step === 'tool') {
      var raw = String(m.text || '');
      var status = m.toolStatus ? String(m.toolStatus) : '';
      if (!status) {
        if (/^✓\s*/.test(raw)) status = 'complete';
        else if (/^✗\s*/.test(raw)) status = 'error';
        else status = 'running';
      }
      var clean = raw.replace(/^[▶✓✗⊘]\s*/, '').trim();
      var title = String(m.toolTitle || clean.split('\n')[0] || clTr('工具调用', 'Tool call')).trim();
      var dur = m.durationSec > 0 ? Number(m.durationSec) : 0;
      var tKey = m.toolKey ? String(m.toolKey) : '';
      if (tKey && toolByKey[tKey]) {
        var exTool = toolByKey[tKey];
        exTool.status = status;
        if (clean) exTool.text = clean;
        if (title) exTool.title = title;
        if (dur > 0) exTool.durationSec = dur;
        if (m.createdAt) exTool.updatedAt = m.createdAt;
      } else if (!tKey && (status === 'complete' || status === 'error' || status === 'aborted' || status === 'denied') && openLegacyTool[title]) {
        var leg = openLegacyTool[title];
        leg.status = status;
        if (clean) leg.text = clean;
        if (dur > 0) leg.durationSec = dur;
        if (m.createdAt) leg.updatedAt = m.createdAt;
        delete openLegacyTool[title];
      } else {
        var tEntry = {
          kind: 'tool',
          key: tKey || ('tool-' + (m.seq || i)),
          title: title,
          text: clean || title,
          status: status,
          createdAt: m.createdAt || 0,
          updatedAt: m.createdAt || 0,
          durationSec: dur,
        };
        entries.push(tEntry);
        if (tKey) toolByKey[tKey] = tEntry;
        else if (status === 'running') openLegacyTool[title] = tEntry;
      }
    } else if (step === 'thinking') {
      var tText = String(m.text || '').trim();
      if (!tText) continue;
      var thKey = m.thoughtKey ? String(m.thoughtKey) : '';
      if (thKey && thoughtByKey[thKey]) {
        thoughtByKey[thKey].text = tText;
        if (m.createdAt) thoughtByKey[thKey].updatedAt = m.createdAt;
      } else if (!thKey && entries.length && entries[entries.length - 1].kind === 'thought' && !entries[entries.length - 1].hasKey) {
        entries[entries.length - 1].text = smartJoinThought(entries[entries.length - 1].text, tText);
        if (m.createdAt) entries[entries.length - 1].updatedAt = m.createdAt;
      } else {
        var thEntry = {
          kind: 'thought',
          key: thKey || ('th-' + (m.seq || i)),
          hasKey: !!thKey,
          text: tText,
          createdAt: m.createdAt || 0,
          updatedAt: m.createdAt || 0,
        };
        entries.push(thEntry);
        if (thKey) thoughtByKey[thKey] = thEntry;
      }
    } else if (step === 'cli-plan') {
      entries.push({
        kind: 'plan',
        key: 'plan-' + (m.seq || i),
        step: step,
        text: String(m.text || ''),
        createdAt: m.createdAt || 0,
      });
    } else {
      entries.push({
        kind: 'event',
        key: 'ev-' + (m.seq || i),
        step: step,
        text: String(m.text || ''),
        createdAt: m.createdAt || 0,
        durationSec: m.durationSec > 0 ? Number(m.durationSec) : 0,
      });
    }
  }
  if (Array.isArray(inlineThoughts) && inlineThoughts.length) {
    inlineThoughts.forEach(function(rawTh, idx){
      var t = String(rawTh || '').trim();
      if (!t) return;
      var probe = t.replace(/\s+/g, ' ').slice(0, 80);
      var dup = entries.some(function(e){
        return e.kind === 'thought' && e.text.replace(/\s+/g, ' ').indexOf(probe) >= 0;
      });
      if (!dup) {
        entries.push({kind: 'thought', key: 'inline-' + idx, hasKey: true, text: t, createdAt: 0, updatedAt: 0});
      }
    });
  }
  var toolCount = 0, thoughtCount = 0, errCount = 0, runningCount = 0, latestPreview = '';
  for (var j = 0; j < entries.length; j++) {
    var it = entries[j];
    if (it.kind === 'tool') {
      toolCount++;
      if (it.status === 'error') errCount++;
      else if (it.status === 'running') runningCount++;
      latestPreview = it.title || it.text;
    } else if (it.kind === 'thought') {
      thoughtCount++;
      latestPreview = it.text;
    } else if (!latestPreview || it.kind === 'plan') {
      latestPreview = it.text;
    }
  }
  if (!latestPreview && entries.length) latestPreview = entries[entries.length - 1].text || '';
  return {
    entries: entries,
    toolCount: toolCount,
    thoughtCount: thoughtCount,
    errCount: errCount,
    runningCount: runningCount,
    latestPreview: latestPreview,
  };
}

function subThoughtHtml(entry, idx, totalThoughts, c){
  var label = totalThoughts > 1 ? clTr('思考过程 #', 'Thinking #') + (idx + 1) : clTr('思考过程', 'Thinking');
  var preview = c.shortText(entry.text, 64);
  var stamp = entry.createdAt ? new Date(entry.createdAt * 1000).toLocaleTimeString() : '';
  var bodyHtml = (typeof cgRenderMarkdown === 'function')
    ? '<div class="mas-thought-body mas-md">' + cgRenderMarkdown(entry.text, false) + '</div>'
    : '<div class="mas-thought-body">' + clEsc(entry.text) + '</div>';
  var copyBtn = '<button type="button" class="mas-thought-copy is-icon" data-mas="copy-sub-thought" onclick="event.stopPropagation()" title="' + clEsc(clTr('复制思考过程', 'Copy thinking')) + '" aria-label="' + clEsc(clTr('复制思考过程', 'Copy thinking')) + '">' + c.masIcon('copy') + '</button>';
  return '<details class="mas-sub-fold mas-sub-thought" data-fold-key="sub-th-' + clEsc(entry.key) + '">' +
    '<summary>' +
      '<span class="mas-sub-ico thought" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M8 2.2 9.3 5.7 12.8 7 9.3 8.3 8 11.8 6.7 8.3 3.2 7 6.7 5.7z"/></svg></span>' +
      '<span class="mas-sub-tag thought">' + clEsc(label) + '</span>' +
      '<span class="mas-sub-title">' + clEsc(preview) + '</span>' +
      (stamp ? '<time class="mas-sub-time">' + clEsc(stamp) + '</time>' : '') +
      copyBtn +
      c.foldChevron() +
    '</summary>' +
    bodyHtml +
  '</details>';
}

function toolSummaryTitle(title, text){
  var base = String(title || '').trim(), body = String(text || '');
  if (!base || /:\s|^\$\s|\([^)]+\)/.test(base)) return base;
  var m = body.match(/^\$\s*([^\n]+)/m);
  if (m && m[1]) return base + ' · $ ' + m[1].trim();
  m = body.match(/^位置:\s*([^\n]+)/m);
  if (m && m[1]) {
    var segs = m[1].split(',')[0].trim().replace(/\\/g, '/').split('/');
    return base + ' · ' + (segs.length > 2 ? '…/' + segs.slice(-2).join('/') : segs.join('/'));
  }
  m = body.match(/"(?:file_path|path)"\s*:\s*"([^"]+)"/) || body.match(/"(?:command|query)"\s*:\s*"([^"]+)"/);
  return (m && m[1]) ? (base + ' · ' + m[1]) : base;
}

function subToolHtml(entry, c){
  var status = entry.status || 'complete';
  var badge = status === 'error' ? '✗' : (status === 'aborted' ? '⊘' : (status === 'denied' ? '⚠' : (status === 'running' ? '▶' : '✓')));
  var tagText = status === 'aborted' ? clTr('已中止', 'Aborted') : (status === 'denied' ? clTr('只读拦截', 'Denied') : clTr('工具调用', 'Tool'));
  var dur = entry.durationSec > 0 ? '<span class="mas-entry-dur">' + clEsc(c.formatDuration(entry.durationSec)) + '</span>' : '';
  var stamp = entry.createdAt ? new Date(entry.createdAt * 1000).toLocaleTimeString() : '';
  var fullTitle = toolSummaryTitle(entry.title || '', entry.text || '') || entry.title || entry.text || clTr('工具调用', 'Tool call');
  return '<details class="mas-sub-fold mas-sub-tool" data-status="' + clEsc(status) + '" data-fold-key="sub-tool-' + clEsc(entry.key) + '">' +
    '<summary title="' + clEsc(fullTitle) + '">' +
      '<span class="mas-sub-ico tool" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M4.5 5.5 7 8l-2.5 2.5M8.5 10.5h3"/></svg></span>' +
      '<span class="mas-sub-tag tool" data-status="' + clEsc(status) + '">' + badge + ' ' + clEsc(tagText) + '</span>' +
      '<span class="mas-sub-title">' + clEsc(c.shortText(fullTitle, 116)) + '</span>' +
      dur +
      (stamp ? '<time class="mas-sub-time">' + clEsc(stamp) + '</time>' : '') +
      c.foldChevron() +
    '</summary>' +
    '<pre class="mas-tool-pre">' + clEsc(entry.text || entry.title || '') + '</pre>' +
  '</details>';
}

function processEventRowHtml(entry, c){
  var label = entry.step ? c.stepTitle(entry.step) : '';
  var dur = entry.durationSec > 0 ? '<span class="mas-entry-dur">' + clEsc(c.formatDuration(entry.durationSec)) + '</span>' : '';
  var stepAttr = entry.step ? ' data-step="' + clEsc(entry.step) + '"' : '';
  var stamp = entry.createdAt ? new Date(entry.createdAt * 1000).toLocaleTimeString() : '';
  return '<div class="mas-process-entry"' + stepAttr + '><time>' + clEsc(stamp) + '</time><div>' + (label || dur ? '<div class="mas-process-entry-head">' + (label ? '<strong>' + clEsc(label) + '</strong>' : '') + dur + '</div>' : '') + '<p>' + clEsc(entry.text) + '</p></div></div>';
}

function renderNormalizedBody(norm, c){
  var thIdx = 0;
  return norm.entries.map(function(entry){
    if (entry.kind === 'thought') return subThoughtHtml(entry, thIdx++, norm.thoughtCount, c);
    if (entry.kind === 'tool') return subToolHtml(entry, c);
    return processEventRowHtml(entry, c);
  }).join('');
}

function activitySummaryInner(norm, opts, dur, c){
  var bits = [];
  if (norm.toolCount) bits.push(norm.toolCount + clTr(' 工具', ' tools'));
  if (norm.thoughtCount) bits.push(norm.thoughtCount + clTr(' 思考', ' thoughts'));
  if (norm.errCount) bits.push(norm.errCount + clTr(' 失败', ' failed'));
  var countLabel = bits.length ? bits.join(' · ') : (norm.entries.length + clTr(' 条', ' events'));
  var titleLabel = opts.title || ((norm.toolCount || norm.thoughtCount) ? clTr('思考与工具调用', 'Thinking & tools') : clTr('执行过程', 'Process'));
  var isRunning = opts.terminal ? false : !!(opts.running || norm.runningCount > 0);
  var stateText = isRunning ? clTr('进行中', 'running') : (norm.errCount ? clTr('有失败', 'failed') : ((opts.terminal && norm.runningCount > 0) ? clTr('已中止', 'stopped') : clTr('已完成', 'done')));
  var stateCls = isRunning ? ' is-running' : ((norm.errCount || (opts.terminal && norm.runningCount > 0)) ? ' is-error' : '');
  var timeAttr = (isRunning && opts.startedMs) ? (' data-live-since="' + clEsc(opts.startedMs) + '"') : '';
  var timePill = (dur > 0 || (isRunning && opts.startedMs)) ? '<span class="mas-time-pill' + (isRunning ? ' is-live' : '') + '"' + timeAttr + '>' + clEsc(c.formatDuration(dur)) + '</span>' : '';
  var latestPrefix = isRunning ? clTr('正在：', 'Now: ') : clTr('最近：', 'Last: ');
  var latestTxt = c.shortText(norm.latestPreview || titleLabel, 64);
  return '<span class="mas-activity-ico" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M8.7 1.8 3.8 8.6h3.3l-1 5.6 5.1-7.2H7.8z"/></svg></span>' +
    '<span class="mas-activity-title">' + clEsc(titleLabel) + '</span>' +
    '<span class="mas-activity-count">' + clEsc(countLabel) + '</span>' +
    timePill +
    '<span class="mas-activity-latest' + (isRunning ? ' is-running' : '') + '">' + clEsc(latestPrefix + latestTxt) + '</span>' +
    '<span class="mas-activity-state' + stateCls + '">' + clEsc(stateText) + '</span>' +
    c.foldChevron();
}

function masActivityFoldHtml(items, opts, c){
  opts = opts || {};
  var norm = normalizeProcessItems(items, opts.extraThoughts);
  if (!norm.entries.length) return '';
  var dur = opts.durationSec > 0 ? opts.durationSec : c.computeProcessDuration(items);
  var cls = 'mas-process-fold mas-activity-fold' + (opts.extraClass ? ' ' + opts.extraClass : '');
  return '<details class="' + cls + '" data-fold-key="' + clEsc(opts.foldKey) + '" data-lazy-process="1">' +
    '<summary>' + activitySummaryInner(norm, opts, dur, c) + '</summary>' +
    '<div class="mas-process-body mas-activity-body"></div>' +
  '</details>';
}

function liveHelperCtx(){
  var ext = (typeof window.__abGetCollabExpertMeta === 'function') ? window.__abGetCollabExpertMeta() : null;
  if (ext) return ext;
  return {
    shortText: function(s, n){ s = String(s || '').replace(/\s+/g, ' ').trim(); return s.length > n ? s.slice(0, n - 1) + '…' : s; },
    formatDuration: function(sec){ sec = Math.max(0, Math.round(Number(sec) || 0)); if (sec < 60) return sec + 's'; var m = Math.floor(sec / 60), s = sec % 60; return m + 'm ' + (s < 10 ? '0' : '') + s + 's'; },
    computeProcessDuration: function(){ return 0; },
    foldChevron: function(){ return '<svg class="mas-chev" viewBox="0 0 12 12" aria-hidden="true"><path d="M4 2.2 8 6l-4 3.8"/></svg>'; },
    masIcon: function(){ return '<svg viewBox="0 0 16 16"><rect x="5" y="2.5" width="8" height="10" rx="1.5"/></svg>'; },
    stepTitle: function(s){ return String(s || ''); },
    expertById: function(){ return null; },
    avatarInnerHtml: function(exp, who){ return clEsc(String(who || '?').slice(0, 1)); },
    role: function(r){ return String(r || 'worker'); },
    expertHue: function(){ return 0; },
  };
}

function laneExpertSlot(runId, expertId){
  var rid = String(runId || '').trim(), eid = String(expertId || '').trim();
  return (rid && eid) ? (rid + ':' + eid) : '';
}

function removeLaneNow(k){
  var ln = lanes[k];
  if (ln) {
    if (ln._mdTimer) clearTimeout(ln._mdTimer);
    if (ln._completeTimer) clearTimeout(ln._completeTimer);
  }
  delete lanes[k];
  delete pending[k];
  var host = document.getElementById('mas-live-lanes');
  if (host) {
    var n = host.querySelector('[data-live-lane="' + CSS.escape(k) + '"]');
    if (n) n.remove();
    if (!Object.keys(lanes).length) host.remove();
  }
}

function clearRunLanes(runId){
  var rid = String(runId || '').trim();
  if (!rid) {
    if (window.__abClearCollabLiveLanes) window.__abClearCollabLiveLanes();
    return;
  }
  Object.keys(lanes).forEach(function(lk){
    if (lanes[lk] && String(lanes[lk].runId || '') === rid) removeLaneNow(lk);
  });
  Object.keys(pending).forEach(function(pk){
    if (pending[pk] && String(pending[pk].runId || '') === rid) delete pending[pk];
  });
  syncPendingHidden();
  if (!Object.keys(lanes).length && typeof window.__abConcSettleCheck === 'function') {
    window.__abConcSettleCheck();
  }
}

window.__abGetLiveLaneKeys = function(targetRoomId){
  var cur = String(targetRoomId || activeRoom() || '');
  return Object.keys(lanes).filter(function(k){
    var ln = lanes[k];
    return ln && (!cur || !ln.roomId || String(ln.roomId) === cur);
  });
};

function buildLiveLaneInnerHtml(lane, exp, who, stepLabel, initProg, c){
  return '<div class="mas-avatar" aria-hidden="true">' + c.avatarInnerHtml(exp, who, 'expert') + '<span class="mas-avatar-dot"></span></div>' +
    '<div class="mas-msg-main">' +
      '<header>' +
        '<strong>' + clEsc(who) + '</strong>' +
        (exp ? '<span class="mas-role-pill">' + clEsc(c.role(exp.role)) + '</span>' : '') +
        '<span class="mas-step-pill">' + clEsc(stepLabel) + ' · LIVE</span>' +
        '<span class="mas-time-pill is-live" data-live-since="' + lane.startedMs + '">' + clEsc(c.formatDuration(Math.max(0, (Date.now() - lane.startedMs) / 1000))) + '</span>' +
      '</header>' +
      '<div class="mas-bubble is-live-lane">' +
        '<button type="button" class="mas-conc-head" data-mas="conc-toggle" data-conc-key="' + clEsc(lane.key) + '" aria-expanded="false">' +
          '<span class="mas-conc-status is-live">' + clEsc(clTr('执行中', 'Streaming')) + '</span>' +
          '<strong class="mas-conc-who">' + clEsc(who) + '</strong>' +
          '<span class="mas-conc-step">' + clEsc(stepLabel) + '</span>' +
          '<span class="mas-conc-preview">' + clEsc(initProg || clTr('正在生成…', 'Generating…')) + '</span>' +
          '<span class="mas-conc-metrics">LIVE</span>' +
          c.foldChevron() +
        '</button>' +
        '<div class="mas-conc-body">' +
          '<details class="mas-process-fold mas-activity-fold mas-live-activity" hidden>' +
            '<summary></summary>' +
            '<div class="mas-process-body mas-activity-body"></div>' +
          '</details>' +
          '<div class="mas-bubble-text mas-lane-text mas-pending">' + clEsc(initProg || clTr('正在生成…', 'Generating…')) + '</div>' +
        '</div>' +
      '</div>' +
    '</div>';
}

function renderLaneBodyNow(node, lane, c){
  if (!node || !lane) return;
  patchLiveFold(node, lane, c || liveHelperCtx());
  var txEl = node.querySelector('.mas-lane-text');
  if (!txEl) return;
  if (lane.text && (lane.text !== lane._renderedText || (lane._completing && lane._sjsonState && !lane._sjsonState.finalized))) {
    lane._renderedText = lane.text;
    lane._renderedProgress = '';
    lane._dirtyWhenOpen = false;
    txEl.classList.remove('mas-pending');
    if (window.MasStreamJson && window.MasStreamJson.render(txEl, lane, c || liveHelperCtx())) {
      txEl.classList.remove('mas-md');
    } else if (typeof cgRenderMarkdown === 'function') {
      txEl.classList.add('mas-md');
      var laneHtml = cgRenderMarkdown(lane.text, true);
      txEl.innerHTML = window.masEnhanceRichHtml ? window.masEnhanceRichHtml(laneHtml) : laneHtml;
    } else {
      txEl.textContent = lane.text;
    }
  }
}

window.__abRenderLiveLaneNow = function(k){
  var ln = lanes[k];
  if (!ln) return;
  var host = document.getElementById('mas-live-lanes');
  var node = host ? host.querySelector('[data-live-lane="' + CSS.escape(k) + '"]') : null;
  if (node) renderLaneBodyNow(node, ln, liveHelperCtx());
};

function mergePendingIntoLane(lane, p){
  if (!lane || !p) return;
  if (p.thoughts && p.thoughts.length) {
    lane._processDirty = true;
    p.thoughts.forEach(function(th){
      var tk = th.key || 'default';
      if (!lane.thoughtMap[tk]) lane.thoughtMap[tk] = {text: '', createdAt: Date.now() / 1000};
      lane.thoughtMap[tk].text += th.delta;
    });
  }
  if (p.tools && p.tools.length) {
    lane._processDirty = true;
    p.tools.forEach(function(tl){
      var tlKey = tl.key || ('t-' + lane.toolOrder.length);
      if (!lane.toolMap[tlKey]) {
        lane.toolOrder.push(tlKey);
        lane.toolMap[tlKey] = {title: tl.title || '', text: tl.text || '', status: tl.status || 'running', durationSec: tl.durationSec || 0, createdAt: Date.now() / 1000};
      } else {
        var prev = lane.toolMap[tlKey];
        if (tl.title) prev.title = tl.title;
        if (tl.text) prev.text = tl.text;
        if (tl.status) prev.status = tl.status;
        if (tl.durationSec > 0) prev.durationSec = tl.durationSec;
      }
    });
  }
  if (p.text) lane.text += p.text;
}

function markLaneCompleting(k){
  var p = pending[k];
  delete pending[k];
  var ln = lanes[k];
  if (!ln) return;
  ln._completing = true;
  if (p || (ln._sjsonState && !ln._sjsonState.finalized)) {
    if (p) mergePendingIntoLane(ln, p);
    var host = document.getElementById('mas-live-lanes');
    var node = host ? host.querySelector('[data-live-lane="' + CSS.escape(k) + '"]') : null;
    if (node) {
      if (window.MasConcurrent && window.MasConcurrent.isLaneCollapsed(ln.roomId || activeRoom(), k)) {
        window.MasConcurrent.updateLiveHead(node, ln);
      } else {
        renderLaneBodyNow(node, ln, liveHelperCtx());
      }
    }
  }
  if (ln._mdTimer) { clearTimeout(ln._mdTimer); ln._mdTimer = 0; }
  if (ln._completeTimer) clearTimeout(ln._completeTimer);
  if (window.MasConcurrent) window.MasConcurrent.syncLiveLanesHost(ln.roomId || activeRoom(), lanes);
  ln._completeTimer = setTimeout(function(){
    if (lanes[k] && lanes[k]._completing) {
      removeLaneNow(k);
      syncPendingHidden();
      if (!Object.keys(lanes).length && typeof window.__abConcSettleCheck === 'function') {
        window.__abConcSettleCheck();
      }
    }
  }, 2500);
}

function markRunLanesCompleting(runId){
  var rid = String(runId || '').trim();
  if (!rid) return;
  Object.keys(lanes).forEach(function(lk){
    if (lanes[lk] && String(lanes[lk].runId || '') === rid) markLaneCompleting(lk);
  });
  Object.keys(pending).forEach(function(pk){
    if (pending[pk] && String(pending[pk].runId || '') === rid && !lanes[pk]) delete pending[pk];
  });
  syncPendingHidden();
}

window.__abPrepareLiveLanes = function(targetRoomId, serverLanes, latestRun, activeRuns){
  var rid = String(targetRoomId || '');
  if (!rid) return;
  if (window.MasConcurrent && window.MasConcurrent.syncRoomRuns) {
    window.MasConcurrent.syncRoomRuns(rid, latestRun, activeRuns, serverLanes);
  }
  var actList = Array.isArray(activeRuns) ? activeRuns : (latestRun ? [latestRun] : []);
  var runActive = actList.some(function(r){ return r && ['queued', 'running', 'awaiting_approval'].indexOf(r.status) >= 0; });
  var list = Array.isArray(serverLanes) ? serverLanes : [];
  if (!runActive && !list.length) {
    delete preparedLiveExperts[rid];
    return;
  }
  var map = Object.create(null);
  list.forEach(function(sl){
    if (sl && sl.expertId) {
      map[String(sl.expertId)] = true;
      if (sl.runId) map[String(sl.runId) + ':' + String(sl.expertId)] = true;
    }
  });
  preparedLiveExperts[rid] = map;
};

window.__abHasLiveExpert = function(expertId, targetRoomId, runId){
  var eid = String(expertId || '');
  if (!eid) return false;
  var rid = String(runId || '').trim();
  var cur = String(targetRoomId || activeRoom() || '');
  var keys = Object.keys(lanes);
  for (var i = 0; i < keys.length; i++) {
    var ln = lanes[keys[i]];
    if (ln && ln.expertId === eid && (!cur || !ln.roomId || String(ln.roomId) === cur) && (!rid || String(ln.runId || '') === rid)) return true;
  }
  if (rid) return !!(cur && preparedLiveExperts[cur] && preparedLiveExperts[cur][rid + ':' + eid]);
  return !!(cur && preparedLiveExperts[cur] && preparedLiveExperts[cur][eid]);
};

function syncPendingHidden(){
  var box = document.getElementById('mas-messages');
  if (!box) return;
  var cur = activeRoom();
  box.querySelectorAll('[data-pending-agent]').forEach(function(node){
    var eid = node.getAttribute('data-pending-agent') || '';
    var rid = node.getAttribute('data-pending-run') || '';
    node.hidden = window.__abHasLiveExpert(eid, cur, rid);
  });
}

window.__abSyncPendingHidden = syncPendingHidden;

function seedItemsForExpert(expertId, runId, step){
  var box = document.getElementById('mas-messages');
  if (!box || !expertId) return [];
  var nodes = box.querySelectorAll('[data-pending-agent="' + CSS.escape(expertId) + '"]');
  var pend = null;
  for (var ni = 0; ni < nodes.length; ni++) {
    var nr = nodes[ni].getAttribute('data-pending-run') || '';
    if (!runId || !nr || nr === String(runId)) { pend = nodes[ni]; if (nr === String(runId)) break; }
  }
  if (!pend) return [];
  var det = pend.querySelector('details[data-lazy-process]');
  var raw = (det && Array.isArray(det._masProcessItems)) ? det._masProcessItems.slice() : [];
  if (!runId) return raw;
  var rPrefix = String(runId) + ':';
  var sPrefix = step ? (rPrefix + String(step) + ':') : '';
  return raw.filter(function(it){
    if (!it) return false;
    if (it.runId && String(it.runId) !== String(runId)) return false;
    var key = String(it.toolKey || it.thoughtKey || '');
    if (sPrefix && key.indexOf(rPrefix) === 0 && key.indexOf(sPrefix) !== 0) return false;
    return true;
  });
}

function buildLaneSyntheticItems(lane){
  var items = Array.isArray(lane.seedItems) ? lane.seedItems.slice() : [];
  Object.keys(lane.thoughtMap).forEach(function(tk){
    var th = lane.thoughtMap[tk];
    if (th && th.text) items.push({step: 'thinking', thoughtKey: tk, text: th.text, createdAt: th.createdAt});
  });
  lane.toolOrder.forEach(function(tlKey){
    var tl = lane.toolMap[tlKey];
    if (tl) items.push({step: 'tool', toolKey: tlKey, toolTitle: tl.title, toolStatus: tl.status, text: tl.text, durationSec: tl.durationSec, createdAt: tl.createdAt});
  });
  return items;
}

function patchLiveFold(node, lane, c){
  var fold = node.querySelector('.mas-live-activity');
  if (!fold) return;
  if (!lane._processDirty && lane._cachedNorm) {
    return;
  }
  lane._processDirty = false;
  var items = buildLaneSyntheticItems(lane);
  var norm = normalizeProcessItems(items, null);
  lane._cachedNorm = norm;
  var sumEl = fold.querySelector('summary');
  var bodyEl = fold.querySelector('.mas-activity-body');
  if (!norm.entries.length) {
    fold.hidden = true;
    return;
  }
  fold.hidden = false;
  var elapsed = Math.max(0, (Date.now() - lane.startedMs) / 1000);
  var sumSig = [norm.toolCount, norm.thoughtCount, norm.errCount, norm.runningCount, norm.latestPreview].join('|');
  if (sumEl && sumSig !== lane._lastSumSig) {
    lane._lastSumSig = sumSig;
    sumEl.innerHTML = activitySummaryInner(norm, {running: true, startedMs: lane.startedMs}, elapsed, c);
  }
  if (bodyEl) {
    if (!bodyEl._lazyToggleBound) {
      bodyEl._lazyToggleBound = true;
      bodyEl.addEventListener('toggle', function(ev){
        var det = ev.target;
        if (det && det.open && det._pendingMdText != null) {
          var tb = det.querySelector('.mas-thought-body');
          if (tb) {
            if (typeof cgRenderMarkdown === 'function') tb.innerHTML = cgRenderMarkdown(det._pendingMdText, true);
            else tb.textContent = det._pendingMdText;
          }
          det._pendingMdText = null;
        }
      }, true);
    }
    var thIdx = 0;
    norm.entries.forEach(function(entry){
      var lk = entry.kind + ':' + entry.key;
      var curEl = bodyEl.querySelector('[data-live-key="' + CSS.escape(lk) + '"]');
      if (entry.kind === 'thought') {
        var label = norm.thoughtCount > 1 ? clTr('思考过程 #', 'Thinking #') + (thIdx + 1) : clTr('思考过程', 'Thinking');
        thIdx++;
        if (!curEl) {
          var tmpT = document.createElement('div');
          var preview = c.shortText(entry.text, 64);
          var stamp = entry.createdAt ? new Date(entry.createdAt * 1000).toLocaleTimeString() : '';
          var copyBtn = '<button type="button" class="mas-thought-copy is-icon" data-mas="copy-sub-thought" onclick="event.stopPropagation()" title="' + clEsc(clTr('复制思考过程', 'Copy thinking')) + '" aria-label="' + clEsc(clTr('复制思考过程', 'Copy thinking')) + '">' + c.masIcon('copy') + '</button>';
          tmpT.innerHTML = '<details class="mas-sub-fold mas-sub-thought" data-fold-key="sub-th-' + clEsc(entry.key) + '"><summary><span class="mas-sub-ico thought" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M8 2.2 9.3 5.7 12.8 7 9.3 8.3 8 11.8 6.7 8.3 3.2 7 6.7 5.7z"/></svg></span><span class="mas-sub-tag thought">' + clEsc(label) + '</span><span class="mas-sub-title">' + clEsc(preview) + '</span>' + (stamp ? '<time class="mas-sub-time">' + clEsc(stamp) + '</time>' : '') + copyBtn + c.foldChevron() + '</summary><div class="mas-thought-body mas-md"></div></details>';
          curEl = tmpT.firstElementChild;
          if (curEl) {
            curEl.setAttribute('data-live-key', lk);
            curEl._pendingMdText = entry.text;
            bodyEl.appendChild(curEl);
          }
        } else {
          var tTag = curEl.querySelector('.mas-sub-tag');
          var tTitle = curEl.querySelector('.mas-sub-title');
          var tBody = curEl.querySelector('.mas-thought-body');
          if (tTag) tTag.textContent = label;
          if (tTitle) tTitle.textContent = c.shortText(entry.text, 64);
          if (curEl.open && tBody) {
            curEl._pendingMdText = null;
            if (typeof cgRenderMarkdown === 'function') tBody.innerHTML = cgRenderMarkdown(entry.text, true);
            else tBody.textContent = entry.text;
          } else {
            curEl._pendingMdText = entry.text;
          }
        }
      } else if (entry.kind === 'tool') {
        var st = entry.status || 'running';
        var bdg = st === 'error' ? '✗' : (st === 'running' ? '▶' : '✓');
        if (!curEl) {
          var tmpTl = document.createElement('div');
          tmpTl.innerHTML = subToolHtml(entry, c);
          curEl = tmpTl.firstElementChild;
          if (curEl) { curEl.setAttribute('data-live-key', lk); bodyEl.appendChild(curEl); }
        } else {
          curEl.setAttribute('data-status', st);
          var tlTag = curEl.querySelector('.mas-sub-tag');
          var tlTitle = curEl.querySelector('.mas-sub-title');
          var tlPre = curEl.querySelector('.mas-tool-pre');
          var tlSum = curEl.querySelector('summary');
          var fullTl = toolSummaryTitle(entry.title || '', entry.text || '') || entry.title || entry.text || '';
          if (tlTag) { tlTag.setAttribute('data-status', st); tlTag.textContent = bdg + ' ' + clTr('工具调用', 'Tool'); }
          if (tlTitle) tlTitle.textContent = c.shortText(fullTl, 116);
          if (tlSum) tlSum.setAttribute('title', fullTl);
          if (tlPre) tlPre.textContent = entry.text || entry.title || '';
        }
      } else if (!curEl) {
        var tmpEv = document.createElement('div');
        tmpEv.innerHTML = processEventRowHtml(entry, c);
        curEl = tmpEv.firstElementChild;
        if (curEl) { curEl.setAttribute('data-live-key', lk); bodyEl.appendChild(curEl); }
      }
    });
  }
}

function flushCollabDeltas(){
  rafId = 0;
  var curRoom = activeRoom();
  var box = document.getElementById('mas-messages');
  if (!box) { pending = Object.create(null); return; }
  var holdScroll = !!(window.__abIsCollabUserScrolledUp && window.__abIsCollabUserScrolledUp());
  var nearBottom = !holdScroll && (box.scrollHeight - box.scrollTop - box.clientHeight < 140);
  var prevScrollH = box.scrollHeight;
  var host = document.getElementById('mas-live-lanes');
  if (!host) {
    host = document.createElement('div');
    host.id = 'mas-live-lanes';
    host.className = 'mas-live-lanes';
    box.appendChild(host);
  } else if (host.parentNode !== box || host.nextElementSibling) {
    box.appendChild(host);
  }
  var c = liveHelperCtx();
  Object.keys(pending).forEach(function(k){
    var p = pending[k];
    delete pending[k];
    if (!p || (curRoom && p.roomId && String(p.roomId) !== String(curRoom))) return;
    var pRunId = String(p.runId || k.split(':')[0] || '');
    var slot = laneExpertSlot(pRunId, p.expertId);
    if (slot) {
      Object.keys(lanes).forEach(function(oldK){
        if (oldK === k) return;
        var oldLn = lanes[oldK];
        if (oldLn && laneExpertSlot(oldLn.runId, oldLn.expertId) === slot) {
          removeLaneNow(oldK);
        }
      });
    }
    var lane = lanes[k];
    if (!lane) {
      lane = lanes[k] = {
        key: k,
        roomId: p.roomId || curRoom || '',
        runId: pRunId,
        expertId: p.expertId || '',
        expertName: p.expertName || 'Expert',
        step: p.step || '',
        startedMs: Date.now(),
        seedItems: seedItemsForExpert(p.expertId, pRunId, p.step),
        thoughtMap: Object.create(null),
        toolMap: Object.create(null),
        toolOrder: [],
        text: '',
        _renderedText: '',
        _renderedProgress: '',
        _lastSumSig: '',
        _processDirty: true,
        _cachedNorm: null,
        _lastMdAt: 0,
        _mdTimer: 0,
        _completeTimer: 0,
      };
    } else if (lane._completing) {
      lane._completing = false;
      if (lane._completeTimer) { clearTimeout(lane._completeTimer); lane._completeTimer = 0; }
    }
    if (p.thoughts && p.thoughts.length) {
      lane._processDirty = true;
      p.thoughts.forEach(function(th){
        var tk = th.key || 'default';
        if (!lane.thoughtMap[tk]) lane.thoughtMap[tk] = {text: '', createdAt: Date.now() / 1000};
        lane.thoughtMap[tk].text += th.delta;
      });
    }
    if (p.tools && p.tools.length) {
      lane._processDirty = true;
      p.tools.forEach(function(tl){
        var tlKey = tl.key || ('t-' + lane.toolOrder.length);
        if (!lane.toolMap[tlKey]) {
          lane.toolOrder.push(tlKey);
          lane.toolMap[tlKey] = {title: tl.title || '', text: tl.text || '', status: tl.status || 'running', durationSec: tl.durationSec || 0, createdAt: Date.now() / 1000};
        } else {
          var prev = lane.toolMap[tlKey];
          if (tl.title) prev.title = tl.title;
          if (tl.text) prev.text = tl.text;
          if (tl.status) prev.status = tl.status;
          if (tl.durationSec > 0) prev.durationSec = tl.durationSec;
        }
      });
    }
    var textAdded = !!p.text;
    if (p.text) lane.text += p.text;
    var node = host.querySelector('[data-live-lane="' + CSS.escape(k) + '"]');
    if (!node) {
      var exp = c.expertById(lane.expertId);
      var who = (exp && exp.name) || lane.expertName || 'Expert';
      var roleKey = (exp && exp.role) || 'worker';
      var hue = c.expertHue(lane.expertId);
      var stepLabel = lane.step ? c.stepTitle(lane.step) : clTr('执行中', 'Streaming');
      node = document.createElement('article');
      node.className = 'mas-message mas-expert mas-live-row';
      node.setAttribute('data-role', roleKey);
      node.setAttribute('data-hue', String(hue));
      node.setAttribute('data-live-lane', k);
      node.innerHTML = buildLiveLaneInnerHtml(lane, exp, who, stepLabel, clTr('正在生成…', 'Generating…'), c);
      host.appendChild(node);
    }
    var laneCollapsed = !!(window.MasConcurrent && window.MasConcurrent.isLaneCollapsed(lane.roomId || curRoom, k));
    if (laneCollapsed) {
      lane._dirtyWhenOpen = true;
      var txCollapsed = node.querySelector('.mas-lane-text');
      if (txCollapsed && lane.text) txCollapsed.classList.remove('mas-pending');
      if (window.MasConcurrent && window.MasConcurrent.updateLiveHead) window.MasConcurrent.updateLiveHead(node, lane);
    } else {
      patchLiveFold(node, lane, c);
      var txEl = node.querySelector('.mas-lane-text');
      if (txEl && lane.text && (textAdded || lane._dirtyWhenOpen)) {
        txEl.classList.remove('mas-pending');
        var renderLaneMd = function(){
          lane._mdTimer = 0;
          lane._lastMdAt = Date.now();
          if (!txEl.isConnected || lane.text === lane._renderedText) return;
          renderLaneBodyNow(node, lane, c);
        };
        var nowMd = Date.now();
        var mdInterval = lane.text.length > 4000 ? 130 : 75;
        if (lane._dirtyWhenOpen || !lane._lastMdAt || (nowMd - lane._lastMdAt) >= mdInterval) {
          if (lane._mdTimer) { clearTimeout(lane._mdTimer); lane._mdTimer = 0; }
          renderLaneMd();
        } else if (!lane._mdTimer) {
          lane._mdTimer = setTimeout(renderLaneMd, mdInterval - (nowMd - lane._lastMdAt));
        }
      }
    }
  });
  if (window.MasConcurrent && window.MasConcurrent.syncLiveLanesHost) {
    window.MasConcurrent.syncLiveLanesHost(curRoom, lanes);
  }
  syncPendingHidden();
  if (nearBottom && box.scrollHeight !== prevScrollH) {
    if (window.__abMarkCollabScroll) window.__abMarkCollabScroll(300);
    box.scrollTop = box.scrollHeight;
  }
}

window.__abClearCollabLiveLanes = function(){
  Object.keys(lanes).forEach(function(lk){
    if (lanes[lk] && lanes[lk]._mdTimer) clearTimeout(lanes[lk]._mdTimer);
    if (lanes[lk] && lanes[lk]._completeTimer) clearTimeout(lanes[lk]._completeTimer);
  });
  lanes = Object.create(null);
  pending = Object.create(null);
  preparedLiveExperts = Object.create(null);
  var host = document.getElementById('mas-live-lanes');
  if (host) host.remove();
  syncPendingHidden();
};

window.__abSetActiveLiveRooms = function(map){
  serverActiveRooms = (map && typeof map === 'object') ? map : Object.create(null);
};

window.__abGetCollabLiveExperts = function(targetRoomId){
  var out = Object.create(null);
  var cur = targetRoomId || activeRoom();
  Object.keys(lanes).forEach(function(lk){
    var ln = lanes[lk];
    if (ln && ln.expertId && (!cur || !ln.roomId || String(ln.roomId) === String(cur))) {
      out[ln.expertId] = true;
    }
  });
  var srv = cur && serverActiveRooms ? serverActiveRooms[String(cur)] : null;
  if (srv && Array.isArray(srv.expertIds)) {
    srv.expertIds.forEach(function(eid){ if (eid) out[eid] = true; });
  }
  return out;
};

window.__abHydrateCollabLiveLanes = function(targetRoomId, serverLanes, latestRun, activeRuns){
  var curRoom = activeRoom();
  if (!targetRoomId || (curRoom && String(targetRoomId) !== String(curRoom))) return;
  if (window.__abPrepareLiveLanes) window.__abPrepareLiveLanes(targetRoomId, serverLanes, latestRun, activeRuns);
  var actList = Array.isArray(activeRuns) ? activeRuns : (latestRun ? [latestRun] : []);
  var runActive = actList.some(function(r){ return r && ['queued', 'running', 'awaiting_approval'].indexOf(r.status) >= 0; });
  var rawList = Array.isArray(serverLanes) ? serverLanes : [];
  var dedupMap = Object.create(null), list = [];
  rawList.forEach(function(sl){
    if (!sl || !sl.key) return;
    var slot = laneExpertSlot(sl.runId, sl.expertId);
    if (!slot) { list.push(sl); return; }
    var prevIdx = dedupMap[slot];
    if (prevIdx == null) {
      dedupMap[slot] = list.length;
      list.push(sl);
    } else {
      var prevSl = list[prevIdx];
      var prevTs = Number(prevSl.updatedAt || prevSl.startedAt || 0);
      var curTs = Number(sl.updatedAt || sl.startedAt || 0);
      if (curTs >= prevTs) list[prevIdx] = sl;
    }
  });
  if (!runActive && !list.length) {
    if (Object.keys(lanes).length) window.__abClearCollabLiveLanes();
    return;
  }
  var keepKeys = Object.create(null);
  var c = liveHelperCtx();
  var box = document.getElementById('mas-messages');
  var holdScroll = !!(window.__abIsCollabUserScrolledUp && window.__abIsCollabUserScrolledUp());
  var nearBottom = (!holdScroll && box) ? (box.scrollHeight - box.scrollTop - box.clientHeight < 140) : false;
  var prevScrollH = box ? box.scrollHeight : 0;
  var host = document.getElementById('mas-live-lanes');
  if (list.length && box) {
    if (!host) {
      host = document.createElement('div');
      host.id = 'mas-live-lanes';
      host.className = 'mas-live-lanes';
      box.appendChild(host);
    } else if (host.parentNode !== box || host.nextElementSibling) {
      box.appendChild(host);
    }
  }
  list.forEach(function(sl){
    if (!sl || !sl.key) return;
    var k = String(sl.key);
    keepKeys[k] = true;
    var lane = lanes[k];
    if (!lane) {
      var hasServerProc = (Array.isArray(sl.tools) && sl.tools.length) || (Array.isArray(sl.thoughts) && sl.thoughts.length);
      lane = lanes[k] = {
        key: k,
        roomId: String(sl.roomId || targetRoomId),
        runId: String(sl.runId || ''),
        expertId: String(sl.expertId || ''),
        expertName: String(sl.expertName || 'Expert'),
        step: String(sl.step || ''),
        startedMs: sl.startedAt ? Math.round(Number(sl.startedAt) * 1000) : Date.now(),
        seedItems: hasServerProc ? [] : seedItemsForExpert(sl.expertId, sl.runId, sl.step),
        thoughtMap: Object.create(null),
        toolMap: Object.create(null),
        toolOrder: [],
        text: '',
        _renderedText: '',
        _renderedProgress: '',
        _lastSumSig: '',
        _processDirty: true,
        _cachedNorm: null,
        _lastMdAt: 0,
        _mdTimer: 0,
        _completeTimer: 0,
      };
    } else if (sl.startedAt) {
      lane.startedMs = Math.min(lane.startedMs, Math.round(Number(sl.startedAt) * 1000));
    }
    if (Array.isArray(sl.thoughts)) {
      sl.thoughts.forEach(function(th){
        if (!th || !th.text) return;
        var tk = String(th.key || 'default');
        var prevT = lane.thoughtMap[tk] ? lane.thoughtMap[tk].text : '';
        if (String(th.text) !== prevT && String(th.text).length >= prevT.length) {
          lane.thoughtMap[tk] = {text: String(th.text), createdAt: th.createdAt || (lane.startedMs / 1000)};
          lane._processDirty = true;
        }
      });
    }
    if (Array.isArray(sl.tools)) {
      sl.tools.forEach(function(tl){
        if (!tl) return;
        var tlKey = String(tl.key || ('t-' + lane.toolOrder.length));
        if (!lane.toolMap[tlKey]) {
          lane.toolOrder.push(tlKey);
          lane.toolMap[tlKey] = {
            title: String(tl.title || ''),
            text: String(tl.text || ''),
            status: String(tl.status || 'running'),
            durationSec: Number(tl.durationSec) || 0,
            createdAt: tl.createdAt || (lane.startedMs / 1000),
          };
          lane._processDirty = true;
        } else {
          var ex = lane.toolMap[tlKey];
          if (tl.title && tl.title !== ex.title) { ex.title = String(tl.title); lane._processDirty = true; }
          if (tl.text && tl.text.length >= (ex.text || '').length && tl.text !== ex.text) { ex.text = String(tl.text); lane._processDirty = true; }
          if (tl.status && tl.status !== ex.status) { ex.status = String(tl.status); lane._processDirty = true; }
          if (Number(tl.durationSec) > 0) ex.durationSec = Number(tl.durationSec);
        }
      });
    }
    if (sl.text && String(sl.text).length > lane.text.length) {
      lane.text = String(sl.text);
    }
    if (!host) return;
    var node = host.querySelector('[data-live-lane="' + CSS.escape(k) + '"]');
    if (!node) {
      var exp = c.expertById(lane.expertId);
      var who = (exp && exp.name) || lane.expertName || 'Expert';
      var roleKey = (exp && exp.role) || 'worker';
      var hue = c.expertHue(lane.expertId);
      var stepLabel = lane.step ? c.stepTitle(lane.step) : clTr('执行中', 'Streaming');
      node = document.createElement('article');
      node.className = 'mas-message mas-expert mas-live-row';
      node.setAttribute('data-role', roleKey);
      node.setAttribute('data-hue', String(hue));
      node.setAttribute('data-live-lane', k);
      node.innerHTML = buildLiveLaneInnerHtml(lane, exp, who, stepLabel, sl.progress || clTr('正在生成…', 'Generating…'), c);
      host.appendChild(node);
    }
    var laneCollapsed = !!(window.MasConcurrent && window.MasConcurrent.isLaneCollapsed(lane.roomId || targetRoomId, k));
    if (laneCollapsed) {
      lane._dirtyWhenOpen = true;
      if (sl.progress) lane._renderedProgress = String(sl.progress);
      var txCollapsed = node.querySelector('.mas-lane-text');
      if (txCollapsed && lane.text) txCollapsed.classList.remove('mas-pending');
      if (window.MasConcurrent && window.MasConcurrent.updateLiveHead) window.MasConcurrent.updateLiveHead(node, lane);
    } else {
      patchLiveFold(node, lane, c);
      var txEl = node.querySelector('.mas-lane-text');
      if (txEl) {
        if (lane.text) {
          if (lane.text !== lane._renderedText) renderLaneBodyNow(node, lane, c);
        } else if (sl.progress) {
          var progStr = String(sl.progress);
          if (progStr !== lane._renderedProgress) {
            lane._renderedProgress = progStr;
            txEl.classList.add('mas-pending');
            txEl.textContent = progStr;
          }
        }
      }
    }
  });
  Object.keys(lanes).forEach(function(lk){
    if (keepKeys[lk]) return;
    removeLaneNow(lk);
  });
  if (window.MasConcurrent && window.MasConcurrent.syncLiveLanesHost && Object.keys(lanes).length) {
    window.MasConcurrent.syncLiveLanesHost(targetRoomId, lanes);
  }
  if (host && !Object.keys(lanes).length) host.remove();
  syncPendingHidden();
  if (typeof window.__masSyncLiveHeaderAvatars === 'function') window.__masSyncLiveHeaderAvatars();
  if (nearBottom && box && box.scrollHeight !== prevScrollH) {
    if (window.__abMarkCollabScroll) window.__abMarkCollabScroll(300);
    box.scrollTop = box.scrollHeight;
  }
};

window.__masOnSseReconnect = function(){
  if (typeof window.__masTriggerIncrementalLoad === 'function') {
    window.__masTriggerIncrementalLoad();
  }
  if (window.MasCompaction && typeof window.MasCompaction.syncAllActiveJobs === 'function') {
    window.MasCompaction.syncAllActiveJobs();
  }
};

window.__abOnCollabDelta = function(ev){
  if (!ev || !ev.roomId) return;
  if (ev.kind === 'compact_progress') {
    if (window.MasCompaction && typeof window.MasCompaction.onProgressEvent === 'function') {
      try { window.MasCompaction.onProgressEvent(ev); } catch(e){}
    }
    return;
  }
  if (ev.kind === 'wait_queue') {
    if (window.MasWaitMgr && typeof window.MasWaitMgr.onDelta === 'function') {
      try { window.MasWaitMgr.onDelta(ev); } catch(e){}
    }
    return;
  }
  if (typeof window.__masOnRoomDelta === 'function') {
    try { window.__masOnRoomDelta(ev); } catch(e){}
  }
  var curRoom = activeRoom();
  if (curRoom && String(ev.roomId) !== String(curRoom)) return;
  var k = String(ev.runId || '') + ':' + String(ev.expertId || '') + ':' + String(ev.step || '');
  if (ev.kind === 'lane_clear') {
    removeLaneNow(k);
    syncPendingHidden();
    if (!Object.keys(lanes).length && typeof window.__abConcSettleCheck === 'function') window.__abConcSettleCheck();
    if (typeof window.__masSyncLiveHeaderAvatars === 'function') window.__masSyncLiveHeaderAvatars();
    return;
  }
  if (ev.kind === 'reset') {
    if (pending[k]) { pending[k].text = ''; pending[k].thoughts = []; pending[k].tools = []; }
    if (lanes[k]) {
      lanes[k].text = ''; lanes[k]._renderedText = ''; lanes[k]._sjsonState = null;
      lanes[k]._renderedProgress = '';
      lanes[k]._lastSumSig = '';
      lanes[k].thoughtMap = Object.create(null);
      lanes[k].toolMap = Object.create(null);
      lanes[k].toolOrder = [];
      lanes[k]._processDirty = true;
      lanes[k]._cachedNorm = null;
      if (lanes[k]._mdTimer) { clearTimeout(lanes[k]._mdTimer); lanes[k]._mdTimer = 0; }
      var resetHost = document.getElementById('mas-live-lanes');
      var resetNode = resetHost ? resetHost.querySelector('[data-live-lane="' + CSS.escape(k) + '"]') : null;
      if (resetNode) {
        var resetFold = resetNode.querySelector('.mas-live-activity');
        var resetBody = resetNode.querySelector('.mas-activity-body');
        if (resetFold) resetFold.hidden = true;
        if (resetBody) resetBody.innerHTML = '';
        var resetTx = resetNode.querySelector('.mas-lane-text');
        if (resetTx) {
          resetTx.classList.add('mas-pending');
          resetTx.classList.remove('mas-md');
          resetTx.textContent = clTr('正在重试生成…', 'Retrying…');
        }
      }
    }
    return;
  }
  if (ev.kind === 'run_settled') {
    if (ev.status === 'completed' || ev.status === 'awaiting_acceptance') markRunLanesCompleting(ev.runId);
    else clearRunLanes(ev.runId);
    if (typeof window.__masTriggerIncrementalLoad === 'function') window.__masTriggerIncrementalLoad();
    if (typeof window.__masSyncLiveHeaderAvatars === 'function') window.__masSyncLiveHeaderAvatars();
    return;
  }
  var isRunTerminal = ev.kind !== 'tool' && (ev.status === 'error' || ev.status === 'cancelled' || ev.status === 'paused');
  if (ev.kind === 'message' || isRunTerminal) {
    if (isRunTerminal) {
      clearRunLanes(ev.runId);
    } else {
      markLaneCompleting(k);
      syncPendingHidden();
    }
    if (typeof window.__masTriggerIncrementalLoad === 'function') {
      window.__masTriggerIncrementalLoad();
    }
    if (typeof window.__masSyncLiveHeaderAvatars === 'function') {
      window.__masSyncLiveHeaderAvatars();
    }
    return;
  }
  if (ev.kind === 'start') {
    if (typeof window.__masSyncLiveHeaderAvatars === 'function') {
      window.__masSyncLiveHeaderAvatars(ev.roomId);
    }
    return;
  }
  if (ev.kind === 'text' || ev.kind === 'thought' || ev.kind === 'tool') {
    if (!pending[k]) {
      pending[k] = {
        roomId: ev.roomId,
        runId: ev.runId || '',
        expertId: ev.expertId || '',
        expertName: ev.expertName || '',
        step: ev.step || '',
        thoughts: [],
        tools: [],
        text: '',
      };
    }
    if (ev.kind === 'thought') {
      pending[k].thoughts.push({key: String(ev.thoughtKey || 'default'), delta: String(ev.delta || '')});
    } else if (ev.kind === 'tool') {
      pending[k].tools.push({
        key: String(ev.toolKey || ''),
        title: String(ev.toolTitle || ''),
        text: String(ev.text || ''),
        status: String(ev.toolStatus || ev.status || 'running'),
        durationSec: Number(ev.durationSec) || 0,
      });
    } else {
      pending[k].text += String(ev.delta || '');
    }
    if (!rafId && typeof requestAnimationFrame === 'function') rafId = requestAnimationFrame(flushCollabDeltas);
    else if (!rafId) setTimeout(flushCollabDeltas, 16);
  }
};

window.masOpenMemoryModal = function(ctx){
  var roomId = ctx.roomId;
  if (!roomId) return Promise.resolve();
  return ctx.request('/memory?roomId=' + encodeURIComponent(roomId)).then(function(res){
    var mem = res.memory || {}, comp = res.compressor || {}, fid = mem.fidelity || {};
    var st = ctx.computeContextMeterStats();
    var filterItems = function(arr){
      return (Array.isArray(arr) ? arr : []).filter(function(x){
        var s = String(x || '').trim();
        return s && !/^\{\s*"(?:action|verdict|tasks|options)"\s*:/.test(s);
      });
    };
    var facts = filterItems(mem.coreFacts), decs = filterItems(mem.decisions), openQs = filterItems(mem.openQuestions), risks = filterItems(mem.risks);
    var summaryText = ctx.cleanMemText(mem.summary);
    var summaryMdHtml = (typeof cgRenderMarkdown === 'function') ? cgRenderMarkdown(summaryText, false) : '';
    var summaryHtml = summaryText
      ? ((typeof cgRenderMarkdown === 'function') ? '<div class="mas-md">' + (window.masEnhanceRichHtml ? window.masEnhanceRichHtml(summaryMdHtml) : summaryMdHtml) + '</div>' : '<div class="mas-mem-plain">' + clEsc(summaryText) + '</div>')
      : '<p class="mas-note">' + clEsc(clTr('暂无提炼摘要，点击下方「立即用压缩模型提炼」生成结构化群聊记忆。', 'No summary yet. Click Distill below.')) + '</p>';
    var cardHtml = function(titleText, arr, emptyLabel, tone){
      var list = arr.length ? '<ul class="mas-mem-list">' + arr.map(function(x){ return '<li>' + clEsc(x) + '</li>'; }).join('') + '</ul>' : '<p class="mas-note mas-mem-empty">' + clEsc(emptyLabel) + '</p>';
      return '<section class="mas-mem-panel" data-tone="' + tone + '"><header class="mas-mem-panel-head"><h4>' + clEsc(titleText) + '</h4><span class="mas-mem-badge">' + arr.length + '</span></header><div class="mas-mem-panel-body">' + list + '</div></section>';
    };
    var body = '<div class="mas-mem-modal">'
      + '<div class="mas-mem-kpis">'
      + '<div class="mas-mem-kpi"><span>' + clEsc(clTr('压缩引擎', 'Compressor')) + '</span><strong>' + clEsc(mem.compressionModel || comp.model || 'structural') + '</strong><small>' + clEsc(mem.compressionBackend || comp.backend || 'local') + '</small></div>'
      + '<div class="mas-mem-kpi"><span>' + clEsc(clTr('记忆压缩比', 'Compression')) + '</span><strong>' + clEsc(mem.rawChars ? (mem.rawChars.toLocaleString() + ' → ' + mem.compressedChars.toLocaleString()) : '—') + '</strong><small>' + clEsc(mem.rawChars ? ('-' + mem.reductionPct + '%') : clTr('尚未提炼', 'Not distilled')) + '</small></div>'
      + '<div class="mas-mem-kpi"><span>' + clEsc(clTr('保真度评估', 'Fidelity')) + '</span><strong>' + (fid && fid.status ? '<span class="mas-fid-pill" data-fid="' + clEsc(fid.status) + '">' + clEsc(fid.score + '% (' + fid.status + ')') + '</span>' : '—') + '</strong><small>' + clEsc(fid && fid.factCount ? (fid.preservedCount + '/' + fid.factCount + ' anchors') : 'Pending') + '</small></div>'
      + '<div class="mas-mem-kpi"><span>' + clEsc(clTr('上下文 / KB', 'Context / KB')) + '</span><strong>' + clEsc(ctx.formatTokens(st.activeTokens) + ' / ' + ctx.formatTokens(st.tokenBudget)) + '</strong><small>' + clEsc(st.usagePct + '% · ' + st.kbProjectKey) + '</small></div>'
      + '</div>'
      + (mem.fallbackReason ? '<div class="mas-mem-warn">' + clEsc(clTr('回退说明：', 'Fallback: ') + mem.fallbackReason) + '</div>' : '')
      + '<section class="mas-mem-summary-card"><header class="mas-mem-panel-head"><h4>' + clEsc(clTr('核心共识摘要', 'Core summary')) + '</h4></header><div class="mas-mem-box">' + summaryHtml + '</div></section>'
      + '<div class="mas-mem-grid">'
      + cardHtml(clTr('已验证事实', 'Verified facts'), facts, clTr('暂无', 'None'), 'facts')
      + cardHtml(clTr('已确认决策', 'Confirmed decisions'), decs, clTr('暂无', 'None'), 'decisions')
      + cardHtml(clTr('未决问题', 'Open questions'), openQs, clTr('暂无', 'None'), 'open')
      + cardHtml(clTr('剩余风险', 'Residual risks'), risks, clTr('暂无', 'None'), 'risks')
      + '</div>'
      + '<section class="mas-mem-pinned-card"><label class="mas-field mas-wide"><span class="mas-field-head"><span>' + clEsc(clTr('置顶硬约束', 'Pinned constraints')) + '</span><button type="button" class="btn sm" id="mas-mem-gen-pinned-btn">' + clEsc(clTr('AI 生成', 'AI generate')) + '</button></span>'
      + '<textarea id="mas-mem-pinned" rows="3" maxlength="1500">' + clEsc(mem.pinnedNotes || '') + '</textarea></label>'
      + '<div class="mas-mem-foot-actions"><button type="button" class="btn sm primary" id="mas-mem-compress-btn">' + clEsc(clTr('立即提炼', 'Distill')) + '</button>'
      + '<button type="button" class="btn sm" id="mas-mem-kb-compact-btn">' + clEsc(clTr('归档至知识库', 'Compact to KB')) + '</button>'
      + '<button type="button" class="btn sm" id="mas-mem-reset-btn">' + clEsc(clTr('清空重置', 'Reset')) + '</button></div></section></div>';
    ctx.openModal(clTr('长效群聊记忆引擎', 'Long-Term Room Memory Engine'), body, function(close){
      var pinned = document.getElementById('mas-mem-pinned') ? document.getElementById('mas-mem-pinned').value : '';
      ctx.request('/memory/update', {roomId: roomId, pinnedNotes: pinned}).then(function(r){
        if (ctx.detail && r.result && r.result.memory) ctx.detail.memory = r.result.memory;
        ctx.syncMemoryPill(); ctx.refreshInspector(); close(); ctx.toast(clTr('已保存置顶记忆', 'Pinned memory saved'));
      }).catch(ctx.fail);
      return false;
    }, clTr('保存置顶约束', 'Save pinned notes'), 'xl');
    setTimeout(function(){
      var cmpBtn = document.getElementById('mas-mem-compress-btn');
      var rstBtn = document.getElementById('mas-mem-reset-btn');
      var genBtn = document.getElementById('mas-mem-gen-pinned-btn');
      var kbBtn = document.getElementById('mas-mem-kb-compact-btn');
      if (cmpBtn) cmpBtn.onclick = function(){ cmpBtn.disabled = true; ctx.compressRoomMemory().then(function(){ masOpenMemoryModal(ctx); }).catch(ctx.fail); };
      if (kbBtn) kbBtn.onclick = function(){ ctx.openCompactModal(); };
      if (genBtn) genBtn.onclick = function(){
        var cur = (document.getElementById('mas-mem-pinned') || {}).value || '';
        genBtn.disabled = true;
        ctx.request('/room/generate-instructions', {mode: 'pinned', roomId: roomId, existing: cur}, 180000).then(function(r){
          var g = r.generated || {};
          if (g.pinnedNotes && document.getElementById('mas-mem-pinned')) document.getElementById('mas-mem-pinned').value = g.pinnedNotes;
          genBtn.disabled = false;
        }).catch(function(err){ genBtn.disabled = false; ctx.fail(err); });
      };
      if (rstBtn) rstBtn.onclick = function(){
        rstBtn.disabled = true;
        ctx.request('/memory/update', {roomId: roomId, reset: true}).then(function(){ masOpenMemoryModal(ctx); }).catch(ctx.fail);
      };
    }, 20);
  });
};

window.masPresetData = function(){
  return {
    experts: [
      ['quant-reviewer','reviewer',clTr('量化回测审计','Quant Backtest Auditor'),clTr('设计一位量化回测防过拟合审计专家：严格审查成本后净期望、未来函数与数据泄漏、样本内外切分、Purged K-Fold/DSR 统计显著性、滑点与涨跌停可成交性，缺少实测复算证据必须 REJECT。','Design a quantitative backtest anti-overfitting auditor focusing on net expectancy after cost, look-ahead leakage, OOS validation, DSR, and execution realism.')],
      ['quant-worker','worker',clTr('量化策略研究','Quant Researcher'),clTr('设计一位量化策略研究专家：擅长因子挖掘、信号组合、门禁选股与成本敏感性分析，输出必须区分实测/日志/推断，附带明确样本区间与回测参数。','Design a quantitative strategy researcher focusing on factor research, cost sensitivity, and reproducible evidence.')],
      ['fullstack-code','worker',clTr('全栈代码专家','Full-Stack Code Expert'),clTr('设计一位全栈架构与代码评审专家：精通 Spring Boot 3.4 / Java 17 与 Vue 3，重点审查分层边界、并发锁、SQL 性能、XSS/注入安全、前后端契约与回归测试，所有结论必须附带精确文件路径与行号。','Design a full-stack Spring Boot + Vue 3 code expert focusing on architecture, concurrency, security, and exact file:line citations.')],
      ['arch-lead','lead',clTr('技术主理人','Tech Lead'),clTr('设计一位多 Agent 专家团主理人：擅长需求工程、消除关键歧义、按互不重叠范围拆解 DAG 任务、统筹异构专家意见并输出带证据等级的最终交付方案。','Design a multi-agent Tech Lead skilled at clarifying ambiguity, decomposing DAG tasks, and synthesizing verified deliverables.')],
      ['client-reviewer','reviewer',clTr('甲方终验专家','Client Acceptance Reviewer'),clTr('设计一位挑剔的甲方终验专家：从真实业务闭环、一线操作员决策可读性、交互五态（加载/空/错误/成功/禁用）与前后端体感性能出发打假，坚决驳回花拳绣腿与未闭环交付。','Design a strict client acceptance reviewer focusing on business closure, decision clarity, UI states, and perceived performance.')]
    ],
    rooms: [
      ['quant',clTr('量化策略研究','Quant Research'),clTr('量化策略与回测研究群：强制以成本后净期望为核心目标，严查未来函数/数据泄漏、样本外稳健性、滑点与涨跌停可成交性；缺少可复算脚本与实测数据时不得放行。','Quant strategy research room: enforce net expectancy after cost, check look-ahead leakage, OOS robustness, slippage and tradability; reject without reproducible evidence.')],
      ['code',clTr('全栈代码评审','Full-Stack Code Review'),clTr('全栈工程与代码评审群：强制分层边界（Controller→Service→Repository）、并发锁与事务安全、前后端契约一致、精确文件:行号引用，以及单测/回归命令实测。','Full-stack engineering review room: enforce layered boundaries, concurrency safety, API contract consistency, exact file:line citations, and real test runs.')],
      ['client',clTr('甲方终验打假','Client Acceptance'),clTr('甲方终验与业务打假群：从真实业务闭环、一线操作员决策可读性、页面五态（加载/空/错误/成功/禁用）与体感性能出发，坚决驳回花拳绣腿与未闭环方案。','Strict client acceptance room: verify business closure, operator readability, 5 UI states, and perceived performance; reject cosmetic-only deliverables.')],
      ['research',clTr('深度调研决策','Deep Research & Decision'),clTr('深度调研与架构决策群：先做需求工程消除关键歧义，多专家分角度取证交叉验证，结论必须标注证据等级（实测/日志/推断/猜测）并显式列出未验证假设与剩余风险。','Deep research & decision room: clarify ambiguity first, cross-verify across specialists, grade all evidence levels, and disclose unverified assumptions and risks.')]
    ]
  };
};

window.masRenderInspectorBody = function(c){
  var room=c.room, mem=c.mem||{}, comp=c.comp||{}, r=c.r, project=c.project, runProject=c.runProject;
  var gp=c.gp, isHistorical=c.isHistorical, runsList=c.runsList||[], runsHasMore=c.runsHasMore;
  var sumNow = window.MasUnread ? window.MasUnread.getSummary(room.id) : null;
  var factCount=(mem.coreFacts?mem.coreFacts.length:0), decCount=(mem.decisions?mem.decisions.length:0);
  var isCmpRunning = !!(window.MasCompaction && MasCompaction.isCompacting && MasCompaction.isCompacting(room.id));
  var memCard='<div class="mas-mem-card"><div class="mas-mem-card-top"><span>'+clEsc(clTr('长效记忆引擎','LONG-TERM MEMORY'))+'</span>'
    +(mem.fidelity&&mem.fidelity.status?'<span class="mas-fid-pill" data-fid="'+clEsc(mem.fidelity.status)+'">'+clEsc(mem.fidelity.score+'%')+'</span>':'')+(window.MasCompaction?MasCompaction.memoryCardBadgeHtml(mem,r):'')
    +'</div><p class="mas-mem-card-stat">'+clEsc(clTr('模型：','Model: ')+(mem.compressionModel||comp.model||'structural'))+' · '+clEsc(factCount+clTr(' 事实 / ',' facts / ')+decCount+clTr(' 决策',' decisions'))+'</p>'
    +'<div class="mas-mem-card-btns">'+c.button('open-memory',clTr('查看/编辑','Inspect'))+c.button('compress-memory',isCmpRunning?clTr('压缩提炼中…','Compacting…'):clTr('立即提炼','Distill'))+'<button type="button" class="btn sm mas-ctx-clear-insp-btn" data-mas="context-clear-modal" title="'+clEsc(clTr('归档并清空或直接清空当前上下文','Archive & clear or directly clear context'))+'"><span class="mas-btn-ico" aria-hidden="true">'+(c.masIcon?c.masIcon('clean'):'')+'</span><span>'+clEsc(clTr('清空上下文','Clear context'))+'</span></button></div></div>';
  var projectCard='<div class="mas-project-card"><span class="mas-context-label">'+clTr('绑定项目','BOUND PROJECT')+'</span>'
    +'<div class="mas-quick-project-row"><select id="mas-quick-project" aria-label="'+clEsc(clTr('绑定项目','Bind project'))+'"'+((c.projectUpdating||gp)?' disabled':'')+(gp?' data-global-locked="1" title="'+clEsc(c.gpLockTitle(gp))+'"':'')+'>'+c.projectOptionsHtml(room.projectId||'')+'</select>'
    +c.iconBtn('quick-project-browse','folder',gp?c.gpLockTitle(gp):clTr('选择本地项目文件夹并绑定','Choose local project folder & bind'),(c.projectUpdating||gp)?'disabled':'')+'</div>'
    +(project&&project.rootPath?'<code title="'+clEsc(project.rootPath)+'">'+clEsc(project.rootPath)+'</code>':'<small>'+clEsc(room.projectId?clTr('项目已不在可用列表中，请重新选择','Project is unavailable — choose another'):clTr('选择已注册项目或点击右侧文件夹图标导入绑定','Pick a project or click the folder icon to import & bind'))+'</small>')
    +(project&&project.available===false?'<small class="mas-run-path">'+clEsc(clTr('该目录当前不可用，请重新选择或解除绑定','This folder is currently unavailable; re-pick or unbind'))+'</small>':'')
    +(runProject&&runProject.rootPath&&(!project||runProject.rootPath!==project.rootPath)?'<small class="mas-run-path">'+clEsc(clTr('当前任务使用：','This run uses: ')+runProject.rootPath)+'</small>':'')+'</div>';
  var capSt = (window.MasCapabilities && MasCapabilities.state) ? MasCapabilities.state : {};
  var mcpCount = (capSt.servers || []).filter(function(s){ return s.enabled !== false; }).length || 1;
  var skCount = Number(capSt.skillsTotal || 0);
  var roomMcpOn = !room.mcpConfig || room.mcpConfig.enabled !== false;
  var roomSkScope = (room.skillsConfig && room.skillsConfig.scope) || 'all';
  var roomAutoApprove = !room.toolPolicy || room.toolPolicy.autoApprove !== false;
  var capCard = '<div class="mas-insp-cap-card"><div class="mas-insp-cap-top"><span>'+(window.uiIcon?window.uiIcon('plug'):'')+' '+clEsc(clTr('MCP & 全量 SKILLS 赋能','MCP & ALL SKILLS'))+'</span><span class="mas-perm-mini '+(roomAutoApprove?'is-max':'')+'">'+clEsc(roomAutoApprove?clTr('免审批','AUTO'):clTr('需审批','MANUAL'))+'</span></div>'
    +'<p class="mas-insp-cap-stat">'+clEsc((roomMcpOn?(mcpCount+' MCP'):clTr('MCP已关','MCP off'))+' · '+(roomSkScope==='all'?clTr('全部 '+skCount+' Skills','All '+skCount+' Skills'):roomSkScope))+'</p>'
    +'<div class="mas-insp-cap-btns">'
    +'<button type="button" class="btn sm" data-mas-cap="open-hub" data-tab="mcp" data-room-id="'+clEsc(room.id)+'">'+clEsc(clTr('管理 MCP / Skills','Manage MCP / Skills'))+'</button>'
    +'<button type="button" class="btn sm primary" data-mas-cap="max-room-quick" data-room-id="'+clEsc(room.id)+'">'+(window.uiIcon?window.uiIcon('bolt'):'')+clEsc(clTr('拉满全群权限','Max room perms'))+'</button>'
    +'</div></div>';
  var roomTimeCard = '<div class="mas-room-time-card">' +
    '<div class="mas-room-time-item"><span>' + clEsc(clTr('创建时间', 'Created')) + '</span><strong title="' + clEsc(window.MasUnread && MasUnread.formatExactTime ? MasUnread.formatExactTime(room.createdAt || room.updatedAt, true) : '') + '">' + clEsc(window.MasUnread && MasUnread.formatExactTime ? (MasUnread.formatExactTime(room.createdAt || room.updatedAt, false) || '--') : '--') + '</strong></div>' +
    '<div class="mas-room-time-item"><span>' + clEsc(clTr('最近发言', 'Last active')) + '</span><strong title="' + clEsc(window.MasUnread && MasUnread.formatExactTime ? MasUnread.formatExactTime((sumNow && sumNow.lastAt) || room.lastMessageAt || room.lastActiveAt, true) : '') + '">' + clEsc((sumNow && sumNow.lastAt && window.MasUnread) ? MasUnread.formatRelTime(sumNow.lastAt, false) : (room.lastMessageAt && window.MasUnread ? MasUnread.formatRelTime(room.lastMessageAt, false) : clTr('尚无发言', 'No messages'))) + '</strong></div>' +
    '<div class="mas-room-time-item"><span>' + clEsc(clTr('累计消息', 'Messages')) + '</span><strong>' + clEsc(String((sumNow && sumNow.totalCount != null) ? sumNow.totalCount : 0) + clTr(' 条', '')) + '</strong></div>' +
  '</div>';
  if (typeof window.__masSyncChatHeadTimeMeta === 'function') {
    setTimeout(function(){ window.__masSyncChatHeadTimeMeta(room, sumNow); }, 0);
  }
  var context='<section class="mas-context"><div class="mas-context-top"><span><span class="mas-btn-ico" aria-hidden="true">'+c.masIcon('workspace')+'</span>'+clTr('工作空间','WORKSPACE')+'</span>'+c.button('edit-room',clTr('编辑','Edit'))+'</div>'
    +roomTimeCard+projectCard+memCard+capCard
    +'<div class="mas-member-head"><h3>'+clTr('群成员 (点击@)','Room members')+'</h3><span>'+c.memberList.length+'</span></div>'
    +'<div class="mas-roster">'+c.memberList.map(function(e){
      var canAt=e.enabled!==false;
      var ep=e.permissionMode||'bypass';
      var epLbl=ep==='bypass'?'MAX':(ep==='read-write'?'RW':(ep==='read-only'?'RO':'DEF'));
      var eMcp=!e.mcpConfig||e.mcpConfig.enabled!==false;
      return '<div class="mas-person'+(canAt?' is-clickable':'')+'" data-role="'+clEsc(e.role)+'" data-hue="'+c.expertHue(e.id)+'"'+(canAt?' data-mas="mention-quick" data-id="'+clEsc(e.id)+'" title="'+clEsc(clTr('点击在输入框 @ '+e.name,'Click to @'+e.name))+'"':'')+'><div class="mas-person-avatar" aria-hidden="true">'+c.avatarInnerHtml(e,e.name,'expert')+'</div><div class="mas-person-copy"><strong>'+clEsc(e.name)+'</strong><small>'+clEsc(c.role(e.role)+' · '+c.mentionBackend(e))+' <span class="mas-perm-mini'+(ep==='bypass'?' is-max':'')+'">'+epLbl+'</span>'+(eMcp?' <span class="mas-perm-mini is-mcp">MCP</span>':'')+'</small></div>'+(e.enabled===false?'<span class="mas-person-off">'+clTr('停用','Off')+'</span>':'')+'</div>';
    }).join('')+'</div></section>';
  var clearedHistHtml = (c.isClearedCurrent && runsList.length) ? ('<details><summary>' + clEsc(clTr('历史任务记录', 'Run history')) + ' (' + runsList.length + (runsHasMore ? '+' : '') + ')</summary><div class="mas-run-hist-list">' + runsList.map(function(x){ return '<button type="button" class="mas-run-hist' + (x.archived ? ' is-archived' : '') + '" data-mas="select-run" data-id="' + clEsc(x.id) + '"><strong>' + clEsc(new Date(x.createdAt * 1000).toLocaleString()) + ' · ' + clEsc(c.status(x.status)) + '</strong>' + (x.objective ? '<span>' + clEsc(c.shortText(x.objective, 44)) + '</span>' : '') + '</button>'; }).join('') + '</div>' + (runsHasMore ? c.button('more-runs', clTr('加载更多历史任务', 'Load more historical runs')) : '') + '</details>') : ''; if(!r) return context+'<section class="mas-inspector-run">'+c.empty(c.isClearedCurrent?clTr('当前上下文已清空，发送新消息开始新一轮任务。','Context cleared. Send a message to start a new turn.'):clTr('暂无执行记录。发布任务后，这里会显示执行和审计证据。','No runs yet. Execution and review evidence appear here after publishing.'))+clearedHistHtml+'</section>';
  var pending=r.pendingApproval, tasks=r.tasks||[], results=r.results||{}, calls=r.calls||{};
  var canArchiveRun=['queued','running','awaiting_approval','awaiting_user'].indexOf(r.status)<0;
  var historyItems=(runsList.length?runsList:(c.detailRuns||[])).map(function(x){
    var activeItem=(r&&x.id===r.id);
    return '<button type="button" class="mas-run-hist'+(activeItem?' selected':'')+(x.archived?' is-archived':'')+'" data-mas="select-run" data-id="'+clEsc(x.id)+'">'
      +'<strong>'+clEsc(new Date(x.createdAt*1000).toLocaleString())+' · '+clEsc(c.status(x.status))+(x.archived?' ['+clTr('已归档','Archived')+']':'')+'</strong>'
      +(x.objective?'<span>'+clEsc(c.shortText(x.objective,44))+'</span>':'')+'</button>';
  }).join('');
  var actRuns = Array.isArray(c.activeRuns) ? c.activeRuns.filter(function(ar){ return ar && ['queued','running','awaiting_approval'].indexOf(ar.status) >= 0; }) : [];
  var actRunSwitcher = actRuns.length > 1
    ? ('<div class="mas-insp-conc-runs"><span>' + clEsc(clTr('⚡ 并发执行中的任务 (' + actRuns.length + ')：', '⚡ Concurrent runs (' + actRuns.length + '): ')) + '</span>' + actRuns.map(function(ar, idx){
        var selCls = (r && ar.id === r.id) ? ' is-active' : '';
        return '<button type="button" class="btn sm' + selCls + '" data-mas="conc-inspect-run" data-id="' + clEsc(ar.id) + '">' + clEsc((ar.lane && ar.lane !== 'main' ? ('#' + (idx + 1)) : clTr('主', 'Main')) + ' · ' + c.shortText(ar.objective || ar.id, 18)) + '</button>';
      }).join('') + '</div>')
    : '';
  return context+'<section class="mas-inspector-run"><h3>'+clTr('执行与审计','Execution & review')+'</h3>'
    +actRunSwitcher
    +(isHistorical?'<div class="mas-hist-banner"><span>'+clTr('正在查看历史任务','Viewing historical run')+'</span>'+c.button('select-run',clTr('返回最新','Back to latest'),'data-id=""')+'</div>':'')
    +'<span class="mas-status" data-status="'+clEsc(r.status)+'"><span class="mas-status-dot" aria-hidden="true"></span>'+clEsc(c.status(r.status))+(r.archived?' · '+clTr('已归档','Archived'):'')+'</span>'
    +c.phaseBarHtml(r)
    +'<dl class="mas-facts"><dt>'+clTr('保守预留 token（非账单）','Reserved tokens (not billing)')+'</dt><dd>'+(window.MasCompaction?MasCompaction.tokenSummaryHtml(r):((r.reservedTokens||0).toLocaleString()+' / '+(r.room?r.room.tokenBudget:0).toLocaleString()))+'</dd><dt>'+clTr('总体思考时间','Total thinking time')+'</dt><dd>'+clEsc(c.formatDuration(c.computeRunThinkingSec(r)))+'</dd><dt>'+clTr('单段思考额度','Thinking cap')+'</dt><dd>'+clEsc((function(){var tc=(r.room&&r.room.maxThoughtChars!=null)?Number(r.room.maxThoughtChars):80000;return tc<=0?clTr('不限','Unlimited'):(tc.toLocaleString()+clTr(' 字',' chars'));})())+'</dd><dt>'+clTr('累计执行秒数','Active seconds')+'</dt><dd data-mas-active-sec="1">'+(window.MasLease?clEsc(MasLease.leaseSummary(r)):(Math.ceil(r.activeSeconds||0)+' / '+(r.room?r.room.timeoutSec:0)))+'</dd><dt>'+clTr('证据等级','Evidence level')+'</dt><dd>'+clEsc(r.evidenceLevel||'exploration')+'</dd><dt>'+clTr('返工轮次','Repair rounds')+'</dt><dd>'+(r.repairRound||0)+' / '+(r.room&&r.room.maxRepairRounds?r.room.maxRepairRounds:1)+'</dd></dl>'
    +(r.error?'<p class="mas-error">'+clEsc(r.error)+'</p>':'')
    +(r.status==='awaiting_user'&&!isHistorical?'<p class="mas-note">'+clTr('主理人正在等待你的澄清回复；用户等待时间不计入执行秒数。','The lead is waiting for your clarification; user think time does not consume active seconds.')+'</p>':'')
    +(r.inFlight?'<p class="mas-note">'+clEsc(clTr('在途调用：','In-flight call: ')+c.stepTitle(r.inFlight.key))+(r.inFlight.chatId?' · Chat #'+r.inFlight.chatId:'')+(r.inFlight.permission?' · '+clEsc(r.inFlight.permission):'')+'</p>':'')
    +(pending&&!isHistorical?'<div class="mas-approval"><h4>'+clEsc(clTr('本次调用需要你批准','Approve this specific call'))+'</h4><p>'+clEsc(c.name(pending.expertId)+' / '+c.stepTitle(pending.step))+'</p><p>'+clEsc(pending.warning)+'</p>'+c.button('approve',clTr('批准本次调用','Approve this call'))+'</div>':'')
    +'<div class="mas-actions">'+(window.MasCompaction?MasCompaction.inspectorBtnHtml(r,isHistorical):'')+(window.MasLease?MasLease.inspectorBtnHtml(r,isHistorical):'')+(!isHistorical&&['failed','interrupted'].indexOf(r.status)>=0?c.button('resume',clTr('核查后继续','Resume after inspection')):'')
    +(!isHistorical&&r.status==='awaiting_acceptance'?c.button('accept',clTr('填写人工验收记录','Record acceptance')):'')
    +(!isHistorical&&['completed','cancelled','rejected'].indexOf(r.status)<0?c.button('cancel',clTr('取消任务','Cancel run')):'')
    +(canArchiveRun?c.button('archive-run',r.archived?clTr('恢复任务','Unarchive run'):clTr('归档任务','Archive run'),'data-id="'+clEsc(r.id)+'" data-archived="'+(r.archived?'0':'1')+'"'):'')+'</div>'
    +'<h4>'+clTr('任务依赖','Task dependencies')+'</h4>'+(tasks.length?tasks.map(function(t){return '<div class="mas-task"><strong>'+clEsc(t.id+' · '+c.name(t.expertId))+'</strong><p>'+clEsc(t.instruction)+'</p><small>'+clEsc(clTr('依赖：','Depends on: ')+(t.dependsOn.join(', ')||'—'))+'</small><p>'+clEsc(clTr('验收：','Acceptance: ')+t.acceptance)+'</p><span>'+clEsc(results[t.id]?clTr('产出已保存','Output saved'):clTr('等待执行','Pending'))+'</span></div>';}).join(''):c.empty(clTr('等待主理人完成澄清或生成计划','Waiting for clarification or a plan')))
    +c.peerExchangesHtml(r.peerExchanges)+c.clarificationHtml(r)
    +(r.acceptance?'<h4>'+clTr('人工验收记录','Human acceptance')+'</h4><p class="mas-note">'+clEsc(r.acceptance.note||'')+'</p>':'')
    +(Array.isArray(r.toolCalls)&&r.toolCalls.length?'<details open><summary>'+(window.uiIcon?window.uiIcon('wrench'):'')+' '+clEsc(clTr('MCP 与 Skills 工具调用实录 (','MCP & Skills tool calls (')+r.toolCalls.length+')')+'</summary><div class="mas-tool-audit-list">'+r.toolCalls.slice(-50).reverse().map(function(tc){
      var stCls = tc.status==='error'?' is-err':(tc.status==='running'?' is-running':'');
      var stIco = tc.status==='error'?'✗ ':(tc.status==='running'?'▶ ':'✓ ');
      var tip = [tc.argsPreview?(clTr('参数: ','Args: ')+tc.argsPreview):'', tc.resultPreview?(clTr('返回: ','Result: ')+tc.resultPreview):''].filter(Boolean).join('\n');
      return '<div class="mas-tool-audit-item'+stCls+'" title="'+clEsc(tip)+'"><strong>'+clEsc(stIco+(tc.tool||''))+'</strong><span class="mas-cap-badge-row"><span class="mas-perm-mini is-mcp">'+clEsc(tc.source||'MCP')+'</span><span>'+clEsc((tc.expertName||'')+(tc.durationSec?' · '+tc.durationSec+'s':''))+'</span></span></div>';
    }).join('')+'</div></details>':'')
    +c.reviewHtml(r.review,r)
    +'<details'+(isHistorical?' open':'')+'><summary>'+clTr('调用证据与历史','Call evidence & history')+' ('+runsList.length+(runsHasMore?'+':'')+')</summary>'+Object.keys(calls).map(function(k){var call=calls[k];return '<p>'+clEsc(k+' · '+c.name(call.expertId)+(call.permission?' · '+call.permission:''))+'</p><code class="mas-hash">'+clEsc(call.fingerprint)+'</code>';}).join('')+'<p>'+clEsc(clTr('已保存的不确定调用：','Uncertain calls retained: ')+(r.uncertainCalls||[]).length)+'</p>'
    +'<div class="mas-run-hist-list">'+historyItems+'</div>'+(runsHasMore?c.button('more-runs',clTr('加载更多历史任务','Load more historical runs')):'')+'</details></section>';
};

window.masMsgViews = {
  normalizeProcessItems: normalizeProcessItems,
  renderProcessBody: function(items, extraThoughts, c){
    return renderNormalizedBody(normalizeProcessItems(items, extraThoughts), c);
  },
  processFoldHtml: function(items, agentKey, c){
    var first = items[0] || {}, foldKey = (agentKey ? 'agent-' : 'process-') + first.seq;
    var agentTitle = '';
    if (agentKey && first.agentId) {
      var exp = c.expertById(first.agentId);
      var mText = String(first.text || '');
      var prefixMatch = mText.match(/^(?:开始|完成|Start|Done)\s+([^·]+)/);
      var stepTxt = prefixMatch ? prefixMatch[1].trim() : '';
      if (exp && stepTxt) agentTitle = stepTxt + ' · ' + exp.name;
      else if (exp) agentTitle = exp.name;
    }
    var runRec = (first.runId && c.detail && Array.isArray(c.detail.runs)) ? c.detail.runs.find(function(r){ return r && r.id === first.runId; }) : null;
    var isTerm = !!(runRec && ['failed','completed','rejected','cancelled','interrupted','awaiting_acceptance'].indexOf(runRec.status) >= 0);
    var fold = masActivityFoldHtml(items, {foldKey: foldKey, title: agentTitle, terminal: isTerm}, c);
    return fold ? '<div class="mas-process-wrap">' + fold + '</div>' : '';
  },
  agentProcessFoldHtml: function(items, extraThoughts, c, opts){
    opts = opts || {};
    var first = items[0] || {};
    var foldKey = opts.foldKey || ('agent-' + (first.seq || 'inline'));
    return masActivityFoldHtml(items, {
      foldKey: foldKey,
      extraThoughts: extraThoughts,
      running: !!opts.running,
      extraClass: 'mas-agent-fold',
    }, c);
  },
  pendingBubbleHtml: function(agentId, items, c, runId){
    var exp=c.expertById(agentId), who=exp?exp.name:c.name(agentId), roleKey=exp?exp.role:'worker', hue=c.expertHue(agentId);
    var actRuns = c.detail && Array.isArray(c.detail.activeRuns) ? c.detail.activeRuns : [];
    var targetRun = (runId && actRuns.find(function(ar){ return ar && ar.id === runId; })) || (c.detail && c.detail.runs && c.detail.runs[0]) || null;
    var matchedInFlight = null;
    if (targetRun && targetRun.inFlightMap && typeof targetRun.inFlightMap === 'object') {
      Object.keys(targetRun.inFlightMap).some(function(ik){
        var it = targetRun.inFlightMap[ik];
        if (it && it.expertId === agentId) { matchedInFlight = it; return true; }
        return false;
      });
    }
    if (!matchedInFlight && targetRun && targetRun.inFlight && targetRun.inFlight.expertId === agentId) matchedInFlight = targetRun.inFlight;
    var liveStart=(matchedInFlight&&matchedInFlight.at)||(items&&items[0]&&items[0].createdAt)||(Date.now()/1000);
    var sinceMs=Math.round(liveStart*1000), elapsed=Math.max(0,(Date.now()-sinceMs)/1000);
    var liveProg=(matchedInFlight&&matchedInFlight.progress)?String(matchedInFlight.progress):'';
    var pendingText=liveProg||clTr('正在执行，思考与工具调用会折叠在上方横条……','Running — thinking and tool calls fold above…');
    var fold=(items&&items.length)?window.masMsgViews.agentProcessFoldHtml(items,null,c,{running:true,foldKey:'pend-'+(runId?(runId+':'):'')+agentId+'-'+items[0].seq}):'';
    var body=fold+'<div class="mas-bubble-text mas-pending">'+clEsc(pendingText)+'</div>';
    return '<article class="mas-message mas-expert" data-pending-agent="'+clEsc(agentId)+'" data-pending-run="'+clEsc(runId||'')+'" data-role="'+clEsc(roleKey)+'" data-hue="'+hue+'"><div class="mas-avatar" aria-hidden="true">'+c.avatarInnerHtml(exp,who,'expert')+'<span class="mas-avatar-dot"></span></div><div class="mas-msg-main"><header><strong>'+clEsc(who)+'</strong>'+(exp?'<span class="mas-role-pill">'+clEsc(c.role(exp.role))+'</span>':'')+'<span class="mas-step-pill">'+clEsc(clTr('执行中','Running'))+'</span><span class="mas-time-pill is-live" data-live-since="'+sinceMs+'" data-live-prefix="'+clEsc(clTr('已思考 ','Thinking '))+'">'+clEsc(clTr('已思考 ','Thinking ')+c.formatDuration(elapsed))+'</span></header><div class="mas-bubble">'+body+'</div></div></article>';
  },
  messageHtml: function(m, procEntries, ctx, c){
    ctx=ctx||{};
    var actBtn=function(a,ic,lb,tl,cl,at){return '<button type="button" class="mas-act-btn'+(cl?' '+cl:'')+'" data-mas="'+a+'" title="'+clEsc(tl||lb)+'" aria-label="'+clEsc(tl||lb)+'"'+(at?' '+at:'')+'>'+c.masIcon(ic)+'<span>'+clEsc(lb)+'</span></button>';};
    var iconActBtn=function(a,ic,tl,cl,at){return '<button type="button" class="mas-act-btn is-icon'+(cl?' '+cl:'')+'" data-mas="'+a+'" title="'+clEsc(tl)+'" aria-label="'+clEsc(tl)+'"'+(at?' '+at:'')+'>'+c.masIcon(ic)+'</button>';};
    var kind=m.sender==='user'?'user':m.sender==='operator'?'operator':m.sender==='system'?'system':'expert';
    var procCount=procEntries?procEntries.length:0, lang=typeof state!=='undefined'?state.lang:'', textLen=String(m.text||'').length;
    var lastProc=procCount?procEntries[procCount-1]:null;
    var procSig=procCount?(procCount+':'+(lastProc.seq||0)+':'+String(lastProc.text||'').length):'0';
    var ctxSig=[ctx.isEditing?1:0,ctx.isLastUserFailed?1:0,ctx.isLatestError?1:0,ctx.hasPrevUser?1:0].join(':');
    if(!ctx.isEditing&&m._msgHtml&&m._msgLang===lang&&m._msgLen===textLen&&m._msgCtx===ctxSig&&m._msgProc===procSig) return m._msgHtml;
    var exp=kind==='expert'?c.expertById(m.sender):null, who=c.senderTitle(m), step=m.step?c.stepTitle(m.step):'', stamp=(window.MasUnread&&MasUnread.formatMsgTime)?MasUnread.formatMsgTime(m.createdAt):new Date(m.createdAt*1000).toLocaleTimeString(), exactStamp=(window.MasUnread&&MasUnread.formatExactTime)?MasUnread.formatExactTime(m.createdAt,true):stamp, seqAttr='data-seq="'+clEsc(m.seq)+'"';
    if(kind==='user'&&ctx.isEditing){
      return '<article class="mas-message mas-user"><div class="mas-avatar" aria-hidden="true">'+c.avatarInnerHtml(null,who,'user')+'</div><div class="mas-msg-main"><header><strong>'+clEsc(who)+'</strong>'+(step?'<span class="mas-step-pill">'+clEsc(step)+'</span>':'')+'<time title="'+clEsc(exactStamp)+'">'+clEsc(stamp)+'</time></header>'
        +'<div class="mas-edit-box"><textarea class="mas-edit-ta" id="mas-edit-ta" maxlength="12000">'+clEsc(m.text||'')+'</textarea>'
        +'<div class="mas-edit-bar"><span class="mas-edit-hint">'+clEsc(clTr('将回退此消息之后的对话并重新发送（Enter 发送 · Ctrl+Enter 换行 · Esc 取消）','Rolls back later turns and resends (Enter to send · Ctrl+Enter newline · Esc)'))+'</span>'
        +'<div class="mas-edit-acts">'+actBtn('edit-cancel','stop',clTr('取消','Cancel'),clTr('取消编辑','Cancel'))+actBtn('edit-submit','resend',clTr('回退并重发','Rollback & resend'),clTr('回退并重新发送','Rollback & resend'),'primary',seqAttr)+'</div></div></div></div></article>';
    }
    var split=m._split||(m._split=c.splitThoughtText(m.text));
    var hasActivity=(kind==='expert')&&(procCount>0||split.thoughts.length>0);
    var proc=hasActivity?window.masMsgViews.agentProcessFoldHtml(procEntries||[],split.thoughts,c,{foldKey:'agent-'+(procCount?procEntries[0].seq:('msg-'+m.seq))}):'';
    var folds=(!hasActivity&&split.thoughts.length)?split.thoughts.map(function(t,index){return c.thoughtFoldHtml(t,'thought-'+(m.seq||0)+'-'+index,m.seq,index);}).join(''):'';
    if(kind==='system'&&m.step==='error'&&window.MasRecovery&&MasRecovery.renderErrorCard){ var errOut=MasRecovery.renderErrorCard(m,ctx,c); if(!ctx.isEditing){m._msgHtml=errOut;m._msgLang=lang;m._msgLen=textLen;m._msgCtx=ctxSig;m._msgProc=procSig;} return errOut; }
    var richBody=split.body?'<div class="mas-bubble-text mas-md">'+c.renderRichBubbleText(split.body)+'</div>':'', peerTag='';
    if(m.step==='peer-ask'&&m.toAgentId) peerTag='<span class="mas-peer-pill">→ @'+clEsc(c.name(m.toAgentId))+'</span>';
    else if(m.step==='peer-reply'&&m.replyToAgentId) peerTag='<span class="mas-peer-pill">↩ @'+clEsc(c.name(m.replyToAgentId))+'</span>';
    var durSec=m.durationSec>0?Number(m.durationSec):(procCount?c.computeProcessDuration(procEntries):0);
    var durPill=(kind==='expert'&&durSec>0)?'<span class="mas-time-pill">'+clEsc(clTr('思考 ','Thought ')+c.formatDuration(durSec))+'</span>':'';
    var tokPill=(kind==='expert'&&m.usage&&m.usage.totalTokens>0)?'<span class="mas-tok-pill">'+clEsc(c.formatTokens(m.usage.totalTokens)+' tok')+'</span>':'';
    var sentCtx=(kind==='user'&&window.masCtxSentCardHtml)?masCtxSentCardHtml(m):'';
    var sentFiles=(kind==='user'&&m.fileAttachments&&m.fileAttachments.length)?c.masFileAttachmentsHtml(m.fileAttachments):'';
    var content=sentCtx+sentFiles+proc+folds+richBody+c.messageOptions(m), rolePill=exp?'<span class="mas-role-pill">'+clEsc(c.role(exp.role))+'</span>':'';
    var atQuick=(exp&&exp.enabled!==false)?'<button type="button" class="mas-msg-at-btn" data-mas="mention-quick" data-id="'+clEsc(exp.id)+'" title="'+clEsc(clTr('点击 @ '+exp.name,'Mention @'+exp.name))+'">@</button>':'';
    var head='<header><strong>'+clEsc(who)+'</strong>'+rolePill+(step?'<span class="mas-step-pill">'+clEsc(step)+'</span>':'')+peerTag+durPill+tokPill+atQuick+'<time title="'+clEsc(exactStamp)+'">'+clEsc(stamp)+'</time></header>', foot='';
    if(kind==='user'){
      var statusBadge=ctx.isLastUserFailed?'<button type="button" class="mas-msg-status err is-action" data-mas="resend-msg"'+seqAttr+' title="'+clEsc(clTr('点击回退到此消息并重新发送','Click to rollback & resend'))+'"><span class="mas-btn-ico" aria-hidden="true">'+c.masIcon('resend')+'</span><span>'+clEsc(clTr('未完成 · 点击重发','Failed · Click to resend'))+'</span></button>':'';
      foot='<div class="mas-msg-foot">'+statusBadge+iconActBtn('edit-msg','edit',clTr('编辑并回退重发','Edit, rollback & resend'),'',seqAttr)+iconActBtn('resend-msg','resend',clTr('回退到此消息并重发','Rollback & resend'),'',seqAttr)+iconActBtn('fill-input','toInput',clTr('填入输入框','Put into input'),'',seqAttr)+iconActBtn('copy-msg','copy',clTr('复制输入内容','Copy input'),'',seqAttr)+'</div>';
    }else if(kind==='expert'){
      foot='<div class="mas-msg-foot">'+iconActBtn('copy-msg','copy',clTr('复制输出内容','Copy output'),'',seqAttr)+iconActBtn('fill-input','toInput',clTr('引用到输入框','Insert into input'),'',seqAttr)+(ctx.hasPrevUser?iconActBtn('regen-msg','resend',clTr('回退并重新生成','Rollback & regenerate'),'',seqAttr):'')+'</div>';
    }else if(kind==='system'&&m.step==='error'){
      foot='<div class="mas-msg-foot">'+(ctx.hasPrevUser?actBtn('regen-msg','resend',clTr('回退重发','Rollback & resend'),clTr('回退到上一条用户消息并重新发送','Rollback to previous user prompt & resend'),'primary',seqAttr):'')+(ctx.isLatestError?actBtn('resume-direct','send',(window.MasCompaction&&MasCompaction.isBudgetExhausted(c.detail&&c.detail.runs&&c.detail.runs[0]))?clTr('⚡ 智能压缩并继续','⚡ Compact & resume'):((window.MasLease&&MasLease.isBudgetExhausted(c.detail&&c.detail.runs&&c.detail.runs[0]))?clTr('续租 +15m 并继续','Extend +15m & resume'):clTr('继续','Resume')),clTr('保留已完成步骤并继续','Resume from checkpoint')):'')+iconActBtn('copy-msg','copy',clTr('复制错误信息','Copy error'),'',seqAttr)+'</div>';
    }
    var out=(kind==='system')
      ?('<article class="mas-message mas-system"><div class="mas-system-card'+(m.step==='error'?' is-error':((m.step==='compact'||m.step==='context-clear')?' is-compact':''))+'">'+head+'<div class="mas-system-text">'+content+'</div>'+foot+'</div></article>')
      :('<article class="mas-message mas-'+kind+'"'+(exp?' data-role="'+clEsc(exp.role)+'" data-hue="'+c.expertHue(m.sender)+'"':'')+(m.step?' data-step="'+clEsc(m.step)+'"':'')+'><div class="mas-avatar" aria-hidden="true">'+c.avatarInnerHtml(exp,who,kind)+(exp?'<span class="mas-avatar-dot"></span>':'')+'</div><div class="mas-msg-main">'+head+'<div class="mas-bubble">'+content+'</div>'+foot+'</div></article>');
    if(!ctx.isEditing){m._msgHtml=out;m._msgLang=lang;m._msgLen=textLen;m._msgCtx=ctxSig;m._msgProc=procSig;}
    return out;
  }
};

var _memRoomCache = Object.create(null);
var _memRoomOrder = [];
var _persistTimer = 0;

window.MasUnread = (function(){
  var READ_KEY = 'allharness.mas.readSeq.v1';
  var readMap = null;
  var summaries = Object.create(null);
  var saveTimer = 0;

  function ensureReadMap(){
    if (readMap) return readMap;
    try {
      var raw = localStorage.getItem(READ_KEY);
      readMap = raw ? JSON.parse(raw) : null;
      if (!readMap || typeof readMap !== 'object' || Array.isArray(readMap)) readMap = Object.create(null);
    } catch (e) {
      readMap = Object.create(null);
    }
    return readMap;
  }

  function persistReadMap(){
    if (saveTimer) return;
    saveTimer = setTimeout(function(){
      saveTimer = 0;
      if (!readMap) return;
      try { localStorage.setItem(READ_KEY, JSON.stringify(readMap)); } catch (e) {}
    }, 120);
  }

  function seedSummaries(nextMap, activeRoomId, isViewingBottom){
    var rm = ensureReadMap();
    var dirty = false;
    if (nextMap && typeof nextMap === 'object') {
      Object.keys(nextMap).forEach(function(rid){
        var s = nextMap[rid];
        if (!s || typeof s !== 'object') return;
        summaries[rid] = Object.assign({}, summaries[rid] || {}, s);
        var maxSeq = Math.max(Number(s.lastSeq || 0), Number(s.lastDialogSeq || 0));
        if (rm[rid] == null) {
          if (rid === activeRoomId && isViewingBottom) {
            rm[rid] = maxSeq;
          } else {
            var uSeqs = Array.isArray(s.unreadSeqs) ? s.unreadSeqs : [];
            var pendingRun = ['awaiting_user','awaiting_approval','awaiting_acceptance','failed','interrupted','running','queued'].indexOf(String(s.runStatus || '')) >= 0;
            if (pendingRun && uSeqs.length) {
              rm[rid] = Math.max(0, Number(uSeqs[uSeqs.length - 1]) - 1);
            } else {
              rm[rid] = maxSeq;
            }
          }
          dirty = true;
        } else if (rid === activeRoomId && isViewingBottom && maxSeq > Number(rm[rid] || 0)) {
          rm[rid] = maxSeq;
          dirty = true;
        } else if (maxSeq > 0 && Number(rm[rid] || 0) > maxSeq) {
          // Resend/rollback truncated seqs: clamp watermark back to current maxSeq
          rm[rid] = maxSeq;
          dirty = true;
        }
      });
    }
    if (dirty) persistReadMap();
  }

  function updateSingleSummary(rid, sumObj, isViewingBottom){
    if (!rid || !sumObj) return;
    var map = {};
    map[rid] = sumObj;
    seedSummaries(map, isViewingBottom ? rid : '', isViewingBottom);
  }

  function onDelta(ev, activeRoomId, isViewingBottom){
    if (!ev || !ev.roomId) return false;
    var rid = String(ev.roomId);
    var rm = ensureReadMap();
    var s = summaries[rid] || (summaries[rid] = {lastSeq:0,lastDialogSeq:0,unreadSeqs:[],lastSender:'',lastStep:'',lastPreview:'',lastAt:0,runStatus:'',inFlightExpertId:''});
    var changed = false;
    if (ev.kind === 'start') {
      if (s.runStatus !== 'running' || s.inFlightExpertId !== (ev.expertId || '')) {
        s.runStatus = 'running';
        s.inFlightExpertId = String(ev.expertId || '');
        changed = true;
      }
      return changed;
    }
    if (ev.status === 'cancelled' || ev.status === 'paused') {
      s.inFlightExpertId = '';
      if (ev.status === 'cancelled') s.runStatus = 'cancelled';
      return true;
    }
    if (ev.kind === 'message' || ev.status === 'error') {
      s.inFlightExpertId = '';
      if (ev.runStatus) s.runStatus = String(ev.runStatus);
      else if (ev.status === 'error') s.runStatus = 'failed';
      else if (ev.step === 'acceptance' || ev.step === 'synthesize') s.runStatus = 'awaiting_acceptance';
      var seq = Number(ev.seq || 0);
      var isCand = !!(ev.unreadCandidate || ev.status === 'error' || (ev.sender && ev.sender !== 'user' && ev.sender !== 'operator') || (ev.expertId && ev.step !== 'pause'));
      if (!seq && isCand && ev.step !== 'acceptance') {
        seq = Math.max(Number(s.lastSeq || 0), Number(rm[rid] || 0)) + 1;
      }
      if (seq > 0) {
        s.lastSeq = Math.max(Number(s.lastSeq || 0), seq);
        s.lastDialogSeq = Math.max(Number(s.lastDialogSeq || 0), seq);
        if (ev.sender || ev.expertId) s.lastSender = String(ev.sender || ev.expertId);
        if (ev.step) s.lastStep = String(ev.step);
        if (ev.preview) s.lastPreview = String(ev.preview);
        s.lastAt = Date.now() / 1000;
        if (isCand) {
          var arr = Array.isArray(s.unreadSeqs) ? s.unreadSeqs : (s.unreadSeqs = []);
          if (arr.indexOf(seq) < 0) {
            arr.push(seq);
            if (arr.length > 60) s.unreadSeqs = arr.slice(-60);
          }
          if (rid === activeRoomId && isViewingBottom) {
            rm[rid] = Math.max(Number(rm[rid] || 0), seq);
            persistReadMap();
          }
        }
        changed = true;
      } else {
        changed = true;
      }
    }
    return changed;
  }

  function unreadInfo(rid){
    var rm = ensureReadMap();
    var s = summaries[rid];
    if (!s) return {count: 0, firstUnreadSeq: 0};
    var readSeq = Number(rm[rid] != null ? rm[rid] : (s.lastSeq || 0));
    var uSeqs = Array.isArray(s.unreadSeqs) ? s.unreadSeqs : [];
    var count = 0, first = 0;
    for (var i = 0; i < uSeqs.length; i++) {
      var sq = Number(uSeqs[i] || 0);
      if (sq > readSeq) {
        count++;
        if (!first || sq < first) first = sq;
      }
    }
    return {count: count, firstUnreadSeq: first, readSeq: readSeq};
  }

  function markRead(rid, upToSeq){
    if (!rid) return false;
    var rm = ensureReadMap();
    var s = summaries[rid];
    var target = Number(upToSeq || 0);
    if (s) target = Math.max(target, Number(s.lastSeq || 0), Number(s.lastDialogSeq || 0));
    var prev = Number(rm[rid] || 0);
    if (target > prev || rm[rid] == null) {
      rm[rid] = target;
      persistReadMap();
      return true;
    }
    return false;
  }

  function markAllRead(rooms){
    var rm = ensureReadMap();
    var changed = false;
    (rooms || []).forEach(function(r){
      if (!r || !r.id) return;
      var s = summaries[r.id];
      var target = s ? Math.max(Number(s.lastSeq || 0), Number(s.lastDialogSeq || 0)) : 0;
      if (target > Number(rm[r.id] || 0)) {
        rm[r.id] = target;
        changed = true;
      }
    });
    if (changed) persistReadMap();
    return changed;
  }

  function totalUnread(rooms){
    var sum = 0;
    (rooms || []).forEach(function(r){
      if (!r || r.archived) return;
      sum += unreadInfo(r.id).count;
    });
    return sum;
  }

  function syncNavBadge(rooms){
    var total = totalUnread(rooms);
    var nb = document.getElementById('nb-collab');
    if (nb) {
      if (total > 0) {
        nb.hidden = false;
        nb.textContent = total > 99 ? '99+' : String(total);
        nb.classList.add('is-alert');
        nb.title = clTr(total + ' 条未读群聊消息', total + ' unread room messages');
      } else {
        nb.hidden = true;
        nb.textContent = '0';
        nb.classList.remove('is-alert');
        nb.title = '';
      }
    }
    var mobBtn = document.getElementById('abm-mas-rooms-btn');
    if (mobBtn) mobBtn.classList.toggle('has-unread', total > 0);
    return total;
  }

  function getSummary(rid){
    return summaries[rid] || null;
  }

  function pad2(n){ return n < 10 ? '0' + n : String(n); }

  function formatExactTime(tsSec, withSec){
    var ts = Number(tsSec || 0);
    if (!ts) return '';
    var d = new Date(ts * 1000);
    if (isNaN(d.getTime())) return '';
    var s = d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    return withSec ? (s + ':' + pad2(d.getSeconds())) : s;
  }

  function dayStartMs(d){
    return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  }

  function formatRelTime(tsSec, compact){
    var ts = Number(tsSec || 0);
    if (!ts) return '';
    var nowMs = Date.now();
    var diff = Math.max(0, (nowMs / 1000) - ts);
    if (diff < 60) return clTr('刚刚', 'now');
    if (diff < 3600) return Math.floor(diff / 60) + clTr('分前', 'm');
    var d = new Date(ts * 1000), now = new Date(nowMs);
    var dDay = dayStartMs(d), nDay = dayStartMs(now);
    var hm = pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    if (dDay === nDay) return hm;
    if (nDay - dDay === 86400000) return compact ? clTr('昨天', 'Yest') : (clTr('昨天 ', 'Yest ') + hm);
    if (d.getFullYear() === now.getFullYear()) {
      var md = pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
      return compact ? md : (md + ' ' + hm);
    }
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate());
  }

  function formatMsgTime(tsSec){
    var ts = Number(tsSec || 0);
    if (!ts) return '';
    var d = new Date(ts * 1000), now = new Date();
    var dDay = dayStartMs(d), nDay = dayStartMs(now);
    var hms = pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
    var hm = pad2(d.getHours()) + ':' + pad2(d.getMinutes());
    if (dDay === nDay) return hms;
    if (nDay - dDay === 86400000) return clTr('昨天 ', 'Yest ') + hm;
    if (d.getFullYear() === now.getFullYear()) return pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + hm;
    return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()) + ' ' + hm;
  }

  return {
    seedSummaries: seedSummaries,
    updateSingleSummary: updateSingleSummary,
    onDelta: onDelta,
    unreadInfo: unreadInfo,
    markRead: markRead,
    markAllRead: markAllRead,
    totalUnread: totalUnread,
    syncNavBadge: syncNavBadge,
    getSummary: getSummary,
    formatRelTime: formatRelTime,
    formatExactTime: formatExactTime,
    formatMsgTime: formatMsgTime
  };
})();

window.__masSyncChatHeadTimeMeta = function(room, sum){
  if (!room) return;
  var copy = document.querySelector('#mas-conversation .mas-chat-head-copy');
  if (!copy) return;
  var p = copy.querySelector('p');
  if (!p) return;
  var host = p.querySelector('.mas-chat-head-time');
  var createdTs = Number(room.createdAt || room.updatedAt || 0);
  var lastTs = Number((sum && sum.lastAt) || room.lastMessageAt || 0);
  var parts = [];
  if (createdTs && window.MasUnread) parts.push(clTr('建 ', 'Created ') + MasUnread.formatRelTime(createdTs, true));
  if (lastTs && window.MasUnread) parts.push(clTr('发言 ', 'Active ') + MasUnread.formatRelTime(lastTs, false));
  if (!parts.length) return;
  if (!host) {
    host = document.createElement('span');
    host.className = 'mas-chat-head-time';
    p.appendChild(host);
  }
  host.textContent = ' · ' + parts.join(' · ');
  var tip = [];
  if (createdTs && window.MasUnread) tip.push(clTr('创建时间：', 'Created: ') + MasUnread.formatExactTime(createdTs, true));
  if (lastTs && window.MasUnread) tip.push(clTr('最近发言：', 'Last message: ') + MasUnread.formatExactTime(lastTs, true));
  host.title = tip.join('\n');
};

window.__masFastHelpers = {
  ROOM_CACHE_KEY: 'allharness.mas.roomCache.v2',
  LEGACY_CACHE_KEY: 'allharness.mas.roomCache.v1',
  _hydrated: false,
  _ensureHydrated: function(){
    if (this._hydrated) return;
    this._hydrated = true;
    try {
      var raw = localStorage.getItem(this.ROOM_CACHE_KEY);
      if (raw) {
        var map = JSON.parse(raw);
        if (map && typeof map === 'object' && Array.isArray(map.order) && map.byRoom) {
          map.order.forEach(function(rid){
            if (map.byRoom[rid] && map.byRoom[rid].room) {
              _memRoomCache[rid] = map.byRoom[rid];
              _memRoomOrder.push(rid);
            }
          });
          return;
        }
      }
      var legRaw = localStorage.getItem(this.LEGACY_CACHE_KEY);
      if (legRaw) {
        var leg = JSON.parse(legRaw);
        if (leg && leg.roomId && leg.detail && leg.detail.room) {
          _memRoomCache[leg.roomId] = leg.detail;
          _memRoomOrder.push(leg.roomId);
        }
      }
    } catch (e) {}
  },
  evictRoomCache: function(rid){ if (!rid) return; delete _memRoomCache[rid]; var idx = _memRoomOrder.indexOf(rid); if (idx >= 0) _memRoomOrder.splice(idx, 1); try { var raw = localStorage.getItem(this.ROOM_CACHE_KEY); if (raw) { var p = JSON.parse(raw); if (p && p.byRoom && p.byRoom[rid]) { delete p.byRoom[rid]; if (Array.isArray(p.order)) p.order = p.order.filter(function(x){ return x !== rid; }); localStorage.setItem(this.ROOM_CACHE_KEY, JSON.stringify(p)); } } } catch (e) {} },
  readRoomCache: function(rid){
    if (!rid) return null;
    this._ensureHydrated();
    var hit = _memRoomCache[rid];
    if (!hit || !hit.room) return null;
    var copy = Object.assign({}, hit);
    copy._fromCache = true;
    return copy;
  },
  writeRoomCache: function(detailObj, msgsArr){
    if (!detailObj || !detailObj.room || !detailObj.room.id) return;
    this._ensureHydrated();
    var rid = detailObj.room.id;
    var tailMsgs = (Array.isArray(msgsArr) ? msgsArr : (detailObj.messages || [])).slice(-24).map(function(m){
      if (!m || typeof m !== 'object') return m;
      var clone = Object.assign({}, m);
      delete clone._msgHtml; delete clone._msgLang; delete clone._msgLen; delete clone._msgCtx; delete clone._msgProc; delete clone._split;
      return clone;
    });
    var snapDetail = {
      room: detailObj.room,
      boundProject: detailObj.boundProject || null,
      runs: Array.isArray(detailObj.runs) ? detailObj.runs.slice(0, 3) : [],
      runsHasMore: !!detailObj.runsHasMore,
      hasMore: !!detailObj.hasMore || ((Array.isArray(msgsArr) ? msgsArr.length : 0) > tailMsgs.length),
      memory: detailObj.memory || null,
      compressor: detailObj.compressor || null,
      contextStats: detailObj.contextStats || null,
      roomSummary: detailObj.roomSummary || null,
      latestTaskSummary: detailObj.latestTaskSummary || null,
      roomRev: detailObj.roomRev || 0,
      messages: tailMsgs
    };
    _memRoomCache[rid] = snapDetail;
    var idx = _memRoomOrder.indexOf(rid);
    if (idx >= 0) _memRoomOrder.splice(idx, 1);
    _memRoomOrder.unshift(rid);
    while (_memRoomOrder.length > 8) {
      var evict = _memRoomOrder.pop();
      if (evict) delete _memRoomCache[evict];
    }
    var self = this;
    if (_persistTimer) clearTimeout(_persistTimer);
    _persistTimer = setTimeout(function(){
      _persistTimer = 0;
      try {
        var keep = _memRoomOrder.slice(0, 4), byRoom = {};
        keep.forEach(function(k){
          var d = _memRoomCache[k];
          if (d) byRoom[k] = Object.assign({}, d, {messages: (d.messages || []).slice(-14)});
        });
        var json = JSON.stringify({order: keep, byRoom: byRoom, savedAt: Date.now()});
        if (json.length <= 131072) localStorage.setItem(self.ROOM_CACHE_KEY, json);
      } catch (e) {}
    }, 220);
  },
  renderRoomCardHtml: function(r, ctx){
    var selected = r.id === ctx.roomId;
    var sum = window.MasUnread ? window.MasUnread.getSummary(r.id) : null;
    var unread = window.MasUnread ? window.MasUnread.unreadInfo(r.id).count : 0;
    var runStatus = String((sum && sum.runStatus) || '');
    var srvLive = serverActiveRooms && serverActiveRooms[r.id];
    var isRunning = ['queued', 'running', 'awaiting_approval'].indexOf(runStatus) >= 0 || !!(srvLive && srvLive.laneCount > 0);
    var needsAction = ['awaiting_user', 'awaiting_approval', 'awaiting_acceptance', 'failed'].indexOf(runStatus) >= 0;
    var members = (r.members || []).map(function(id){ return ctx.expertById(id); }).filter(Boolean);
    var liveMap = window.__abGetCollabLiveExperts ? window.__abGetCollabLiveExperts(r.id) : Object.create(null);
    if (sum && sum.inFlightExpertId) liveMap[sum.inFlightExpertId] = true;
    var clusterHtml = (window.MasAvatars && MasAvatars.renderRoomClusterHtml)
      ? MasAvatars.renderRoomClusterHtml(members, {running: isRunning, unread: unread})
      : '<span class="mas-room-ico" aria-hidden="true">' + ctx.masIcon('room') + '</span>';
    var stripHtml = (window.MasAvatars && MasAvatars.renderRoomStripHtml)
      ? MasAvatars.renderRoomStripHtml(members, liveMap, ctx.role)
      : '';
    var lastMsgTs = Number((sum && sum.lastAt) || r.lastMessageAt || 0);
    var createdTs = Number(r.createdAt || r.updatedAt || 0);
    var relTime = '';
    if (lastMsgTs && window.MasUnread) relTime = window.MasUnread.formatRelTime(lastMsgTs, true);
    else if (createdTs && window.MasUnread) relTime = clTr('建 ', 'New ') + window.MasUnread.formatRelTime(createdTs, true);
    var timeTitleParts = [];
    if (lastMsgTs && window.MasUnread) timeTitleParts.push(clTr('最近发言：', 'Last message: ') + window.MasUnread.formatExactTime(lastMsgTs, true));
    else timeTitleParts.push(clTr('尚无发言', 'No messages yet'));
    if (createdTs && window.MasUnread) timeTitleParts.push(clTr('创建时间：', 'Created: ') + window.MasUnread.formatExactTime(createdTs, false));
    var timeTitle = timeTitleParts.join('\n');
    var createdTag = '';
    if (createdTs && window.MasUnread) {
      var cd = new Date(createdTs * 1000);
      var md = (cd.getMonth() + 1 < 10 ? '0' : '') + (cd.getMonth() + 1) + '-' + (cd.getDate() < 10 ? '0' : '') + cd.getDate();
      createdTag = '<span class="mas-room-created" title="' + clEsc(clTr('创建时间：', 'Created: ') + window.MasUnread.formatExactTime(createdTs, false)) + '">' + clEsc(clTr('建 ', '') + md) + '</span>';
    }
    var senderPrefix = '';
    if (sum && sum.lastSender) {
      if (sum.lastSender === 'user') senderPrefix = clTr('你: ', 'You: ');
      else if (sum.lastSender === 'system') senderPrefix = '';
      else senderPrefix = ctx.name(sum.lastSender) + ': ';
    }
    var previewTxt = (sum && sum.lastPreview)
      ? (senderPrefix + sum.lastPreview)
      : (clTr('群主：', 'Lead: ') + ctx.name(r.leadId));
    var p = r.projectId ? ctx.projectById(r.projectId) : null;
    var pBadge = r.projectId ? '<span class="mas-room-proj" title="' + clEsc((p && p.rootPath) || r.projectId) + '">' + clEsc((p && (p.label || p.key)) || r.projectId) + '</span>' : '';
    var unreadHtml = unread > 0
      ? '<span class="mas-unread-badge" title="' + clEsc(unread + clTr(' 条未读消息', ' unread messages')) + '">' + (unread > 99 ? '99+' : unread) + '</span>'
      : (isRunning ? '<span class="mas-room-live-pill">' + clEsc(clTr('执行中', 'LIVE')) + '</span>' : (needsAction && !selected ? '<span class="mas-room-attn-dot" title="' + clEsc(ctx.status(runStatus)) + '"></span>' : ''));
    return '<button type="button" class="mas-room' + (selected ? ' selected' : '') + (unread > 0 ? ' is-unread' : '') + (isRunning ? ' is-running' : '') + (r.archived ? ' is-archived' : '') + '" data-mas="open-room" data-id="' + clEsc(r.id) + '">'
      + '<span class="mas-room-row">'
      + clusterHtml
      + '<span class="mas-room-col">'
      + '<span class="mas-room-top"><strong>' + clEsc(r.name) + (r.archived ? ' <em>' + clTr('已归档', 'Archived') + '</em>' : '') + '</strong>' + (relTime ? '<time class="mas-room-time" title="' + clEsc(timeTitle) + '">' + clEsc(relTime) + '</time>' : '') + unreadHtml + '</span>'
      + '<span class="mas-room-preview">' + clEsc(previewTxt) + '</span>'
      + '<small class="mas-room-meta"><span class="mas-room-members-inline">' + stripHtml + '<span>' + (r.members || []).length + ' ' + clTr('人', 'mbrs') + '</span>' + createdTag + '</span>' + pBadge + '</small>'
      + '</span></span></button>';
  },
  patchRoomList: function(container, rooms, emptyHtml, ctx){
    if (!container) return;
    if (!rooms || !rooms.length) {
      if (container.dataset.emptySig !== emptyHtml) {
        container.innerHTML = emptyHtml;
        container.dataset.emptySig = emptyHtml;
      }
      return;
    }
    delete container.dataset.emptySig;
    var existing = Object.create(null);
    Array.prototype.forEach.call(container.children, function(ch){
      var rid = ch.dataset && ch.dataset.id;
      if (rid && !existing[rid]) existing[rid] = ch;
    });
    var seenIds = Object.create(null);
    var frag = document.createDocumentFragment();
    var parser = document.createElement('div');
    var self = this;
    var deduped = [];
    rooms.forEach(function(r){
      if (!r || !r.id || seenIds[r.id]) return;
      seenIds[r.id] = true;
      deduped.push(r);
      var sum = window.MasUnread ? window.MasUnread.getSummary(r.id) : null;
      var unread = window.MasUnread ? window.MasUnread.unreadInfo(r.id).count : 0;
      var liveMap = window.__abGetCollabLiveExperts ? window.__abGetCollabLiveExperts(r.id) : null;
      var liveKeys = liveMap ? Object.keys(liveMap).sort().join(',') : '';
      var minuteBucket = Math.floor(Date.now() / 60000);
      var sig = [
        r.id, r.version || 0, r.name || '', r.archived ? 1 : 0, r.projectId || '',
        (r.members || []).join(','), r.id === ctx.roomId ? 1 : 0,
        unread, sum ? (sum.lastDialogSeq || 0) : 0, sum ? Math.round(sum.lastAt || 0) : 0,
        Math.round(r.createdAt || 0), minuteBucket, sum ? (sum.runStatus || '') : '',
        sum ? (sum.inFlightExpertId || '') : '', liveKeys, ctx.lang || '', ctx.projectsRev || 0
      ].join('|');
      var prev = existing[r.id];
      if (prev && prev.dataset.roomSig === sig) {
        frag.appendChild(prev);
      } else {
        parser.innerHTML = self.renderRoomCardHtml(r, ctx);
        var node = parser.firstElementChild;
        if (node) {
          node.dataset.roomSig = sig;
          frag.appendChild(node);
        }
      }
    });
    container.replaceChildren(frag);
    if (window.MasCompaction && typeof window.MasCompaction.syncRoomListBadge === 'function') {
      deduped.forEach(function(r){
        if (window.MasCompaction.isCompacting && window.MasCompaction.isCompacting(r.id)) {
          window.MasCompaction.syncRoomListBadge(r.id, {status: 'running', pct: 12});
        }
      });
    }
  },
  attachScrollStabilizer: function(box, shouldPinFn, onUserUpFn, onSnapFn){
    if (!box || box._masScrollStabilized) return;
    box._masScrollStabilized = true;
    box.addEventListener('wheel', function(ev){
      if (ev.deltaY < 0 && onUserUpFn) onUserUpFn();
    }, { passive: true });
    box.addEventListener('load', function(ev){
      if (ev && ev.target && ev.target.tagName === 'IMG' && shouldPinFn && shouldPinFn()) {
        if (onSnapFn) onSnapFn();
      }
    }, true);
    if (typeof ResizeObserver === 'function') {
      var ro = new ResizeObserver(function(){
        if (box.isConnected && shouldPinFn && shouldPinFn()) {
          if (onSnapFn) onSnapFn();
        }
      });
      ro.observe(box);
      box._masResizeObserver = ro;
    }
  },
  _prependChunk: function(st, root, chunk, ops){
    if (!chunk || !chunk.length || !root || !root.isConnected) return;
    var scrolledUp = ops.isUserScrolledUp ? !!ops.isUserScrolledUp() : false;
    var anchor = scrolledUp && ops.captureAnchor ? ops.captureAnchor(root) : null;
    var frag = document.createDocumentFragment();
    if (!st.rowByKey) st.rowByKey = {};
    for (var i = 0; i < chunk.length; i++) {
      var row = chunk[i];
      if (!row.node) ops.createRowNode(st, row);
      if (row.node) frag.appendChild(row.node);
      st.rowByKey[row.key] = row;
    }
    root.insertBefore(frag, root.firstElementChild);
    st.rows = chunk.concat(st.rows || []);
    if (scrolledUp && anchor && ops.restoreScroll) {
      ops.restoreScroll(root, st, anchor);
    } else if (!scrolledUp && ops.snapBottom) {
      ops.snapBottom();
    }
  },
  flushHeadRows: function(st, root, ops){
    if (!st) return;
    if (st._headRaf) { cancelAnimationFrame(st._headRaf); st._headRaf = 0; }
    if (!st.pendingHeadRows || !st.pendingHeadRows.length) return;
    var all = st.pendingHeadRows;
    st.pendingHeadRows = [];
    this._prependChunk(st, root, all, ops);
  },
  scheduleHeadBackfill: function(st, root, ops){
    var self = this;
    if (!st) return;
    if (st._headRaf) { cancelAnimationFrame(st._headRaf); st._headRaf = 0; }
    if (!st.pendingHeadRows || !st.pendingHeadRows.length) return;
    var step = function(){
      st._headRaf = 0;
      if (!root.isConnected || (ops.isCurrent && !ops.isCurrent(st))) return;
      if (!st.pendingHeadRows || !st.pendingHeadRows.length) return;
      var n = Math.min(10, st.pendingHeadRows.length);
      var chunk = st.pendingHeadRows.splice(st.pendingHeadRows.length - n, n);
      self._prependChunk(st, root, chunk, ops);
      if (st.pendingHeadRows.length) st._headRaf = requestAnimationFrame(step);
    };
    st._headRaf = requestAnimationFrame(step);
  }
};

window.MasQNav = window.AbDialogQNav ? window.AbDialogQNav.create({
  navId: 'mas-qnav',
  scrollBoxId: 'mas-messages',
  rowSelector: function(seq){ return '[data-mas-row-key="msg-' + seq + '"]'; },
  actionAttr: 'data-mas',
  keyAttr: 'data-seq',
  jumpHighlightClass: 'mas-jump-highlight',
  isZh: function(){ return !window.state || window.state.lang !== 'en'; },
  formatTime: function(ts){
    return (window.MasUnread && MasUnread.formatMsgTime)
      ? MasUnread.formatMsgTime(ts)
      : (ts ? new Date(Number(ts) * 1000).toLocaleTimeString() : '');
  }
}) : {
  render: function(){},
  syncActive: function(){},
  jumpTo: function(){},
  handleAction: function(){ return false; },
  attachAutoLoad: function(){},
  isJumping: function(){ return false; }
};

var MAS_TONE_RE = {
  rose: /阻断|严禁|禁止|拒绝|驳回|打回|失败|报错|错误|异常|漏洞|致命|高危|严重|不通过|未通过|证伪|失效|淘汰|回撤|亏损|\b(?:P0|BLOCK|BLOCKING|REJECT|FAIL|FAILED|ERROR|CRITICAL|FATAL)\b/i,
  emerald: /结论|核心结论|最终结论|总评|通过|验收通过|已验证|已修复|已完成|建议|推荐|优选|最优|胜出|达标|优势|亮点|收益|净期望|正收益|实测|A级|\b(?:PASS|PASSED|SUCCESS|VERIFIED|RECOMMENDED|OK)\b/i,
  amber: /注意|警告|警示|风险|隐患|缺陷|局限|限制|待确认|待优化|待修复|待办|过拟合|偏差|前视|幸存者|滑点|折损|谨慎|边界|短板|权衡|分歧|B级|\b(?:P1|WARN|WARNING|CAUTION|TODO|LIMIT)\b/i,
  sky: /方案|架构|设计|策略|指标|数据|样本|参数|公式|基准|实盘|回测|模块|接口|步骤|阶段|目标|原理|对比|分析|评估|维度|口径|清单|证据|C级|\b(?:OOS|IS|Sharpe|IC|IR|TWAP|VWAP|API|SQL|P2)\b|[+-]?\d+(?:\.\d+)?\s*(?:%|‰|bps?|倍|次|天|日|年|ms|px|MB|GB)/i,
  teal: /执行|运行|落地|实施|改造|优化|升级|重构|同步|发布|部署|验证|自测|检查|核验|回归|对齐|沉淀|归档|定位|排查/i
};
function masClassifyTone(rawText, fallback){
  var txt = String(rawText || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
  if (!txt) return fallback || 'violet';
  if (MAS_TONE_RE.rose.test(txt)) return 'rose';
  if (MAS_TONE_RE.emerald.test(txt)) return 'emerald';
  if (MAS_TONE_RE.amber.test(txt)) return 'amber';
  if (MAS_TONE_RE.sky.test(txt)) return 'sky';
  if (MAS_TONE_RE.teal.test(txt)) return 'teal';
  return fallback || 'violet';
}
function masClassifyBqTone(rawText){
  var txt = String(rawText || '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim();
  if (/\[!(?:CAUTION|WARNING)\]/i.test(txt)) return /CAUTION/i.test(txt) ? 'rose' : 'amber';
  if (/\[!TIP\]/i.test(txt)) return 'emerald';
  if (/\[!IMPORTANT\]/i.test(txt)) return 'violet';
  if (/\[!NOTE\]/i.test(txt)) return 'sky';
  return masClassifyTone(txt, 'sky');
}
var MAS_TAG_MAP = {
  '阻断':'rose','严禁':'rose','REJECT':'rose','P0':'rose','高危':'rose','失败':'rose','BLOCK':'rose',
  '通过':'emerald','PASS':'emerald','结论':'emerald','建议':'emerald','推荐':'emerald','A级':'emerald','已验证':'emerald',
  '警告':'amber','注意':'amber','风险':'amber','P1':'amber','B级':'amber','待确认':'amber','WARN':'amber',
  '指标':'sky','数据':'sky','方案':'sky','C级':'sky','P2':'sky','证据':'sky',
  '验证':'teal','执行':'teal','已测':'teal','优化':'teal',
  '重点':'violet','核心':'violet','要点':'violet'
};
window.masEnhanceRichHtml = function(html){
  var out = String(html || '');
  if (!out) return out;
  out = out.replace(/<(strong|b)(?![^>]*\bclass=)([^>]*)>([\s\S]*?)<\/\1>/gi, function(_, tag, attrs, inner){
    var tone = masClassifyTone(inner, 'violet');
    return '<' + tag + ' class="mas-em mas-em-' + tone + '"' + attrs + '>' + inner + '</' + tag + '>';
  });
  out = out.replace(/<blockquote(?![^>]*\bclass=)([^>]*)>([\s\S]*?)<\/blockquote>/gi, function(_, attrs, inner){
    var tone = masClassifyBqTone(inner);
    return '<blockquote class="mas-bq mas-bq-' + tone + '"' + attrs + '>' + inner + '</blockquote>';
  });
  out = out.replace(/<(h[1-4])(?![^>]*\bclass=)([^>]*)>([\s\S]*?)<\/\1>/gi, function(_, tag, attrs, inner){
    var tone = masClassifyTone(inner, '');
    if (!tone) return '<' + tag + attrs + '>' + inner + '</' + tag + '>';
    return '<' + tag + ' class="mas-hd mas-hd-' + tone + '"' + attrs + '>' + inner + '</' + tag + '>';
  });
  var parts = out.split(/(<[^>]+>)/g), skipDepth = 0;
  for (var i = 0; i < parts.length; i++) {
    var p = parts[i];
    if (!p) continue;
    if (p.charAt(0) === '<') {
      if (/^<(?:code|pre|a|mark)\b/i.test(p)) skipDepth++;
      else if (/^<\/(?:code|pre|a|mark)>/i.test(p)) skipDepth = Math.max(0, skipDepth - 1);
      continue;
    }
    if (skipDepth > 0 || p.indexOf('[') < 0) continue;
    parts[i] = p.replace(/\[(阻断|严禁|REJECT|P0|高危|失败|BLOCK|通过|PASS|结论|建议|推荐|A级|已验证|警告|注意|风险|P1|B级|待确认|WARN|指标|数据|方案|C级|P2|证据|验证|执行|已测|优化|重点|核心|要点)\]/g, function(_, lbl){
      var t = MAS_TAG_MAP[lbl] || 'violet';
      return '<span class="mas-tag mas-tag-' + t + '">' + lbl + '</span>';
    });
  }
  return parts.join('');
};

window.masCreateQuantTeamPreset = function(onDone){
  var hdrs = {'Content-Type': 'application/json'};
  try { if (typeof state !== 'undefined' && state && state.token) hdrs['X-Maintenance-Key'] = state.token; } catch(e){}
  var proj = '';
  try { if (typeof gpGetProject === 'function') proj = gpGetProject() || ''; } catch(e){}
  return fetch('/_board/api/collaboration/presets/quant-team', {
    method: 'POST', headers: hdrs,
    body: JSON.stringify({projectId: proj}),
  }).then(function(r){ return r.json(); }).then(function(d){
    if (!d || d.ok === false) throw new Error((d && d.error) || '创建量化四专家群失败');
    if (d.room && d.room.id) {
      try { localStorage.setItem('allharness.mas.roomId', d.room.id); } catch(e){}
    }
    if (typeof onDone === 'function') onDone(d);
    return d;
  });
};

/* ── 顶部报错条转为右上角悬浮弹窗（0px 挤压主对话高度） ── */
(function initMasFloatingError(){
  var hideTimer = 0;
  var hoverPaused = false;
  var mutating = false;
  var rootObserver = null;
  var nodeObserver = null;
  var observedNode = null;

  function clearHideTimer(){
    if (hideTimer) { clearTimeout(hideTimer); hideTimer = 0; }
  }
  function scheduleAutoHide(node, ms){
    clearHideTimer();
    if (!node || node.hidden || hoverPaused) return;
    hideTimer = setTimeout(function(){
      hideTimer = 0;
      if (node.isConnected && !hoverPaused) node.hidden = true;
    }, ms || 8000);
  }
  function formatErrorPopup(node){
    if (!node || mutating) return;
    if (node.hidden) { clearHideTimer(); return; }
    if (node.querySelector('.mas-err-head')) return;
    var raw = (node.textContent || '').trim();
    if (!raw) {
      mutating = true;
      try { node.hidden = true; } finally { mutating = false; }
      return;
    }
    mutating = true;
    try {
      node.dataset.masErrRaw = raw;
      node.innerHTML =
        '<div class="mas-err-head">' +
          '<span class="mas-err-dot" aria-hidden="true"></span>' +
          '<strong class="mas-err-title">' + clEsc(clTr('操作异常', 'Error')) + '</strong>' +
          '<span class="mas-err-ops">' +
            '<button type="button" class="mas-err-btn" data-mas-err-act="copy" title="' + clEsc(clTr('复制错误信息', 'Copy error')) + '">' + clEsc(clTr('复制', 'Copy')) + '</button>' +
            '<button type="button" class="mas-err-close" data-mas-err-act="close" title="' + clEsc(clTr('关闭 (Esc)', 'Close (Esc)')) + '" aria-label="' + clEsc(clTr('关闭', 'Close')) + '">×</button>' +
          '</span>' +
        '</div>' +
        '<div class="mas-err-body">' + clEsc(raw) + '</div>';
    } finally {
      mutating = false;
    }
    scheduleAutoHide(node, 8000);
  }
  function bindErrorNode(node){
    if (!node) return;
    if (!node._masErrBound) {
      node._masErrBound = true;
      node.addEventListener('click', function(ev){
        ev.stopPropagation();
        var actBtn = ev.target && ev.target.closest ? ev.target.closest('[data-mas-err-act]') : null;
        if (!actBtn) return;
        var act = actBtn.getAttribute('data-mas-err-act');
        if (act === 'close') {
          clearHideTimer();
          node.hidden = true;
          return;
        }
        if (act === 'copy') {
          var txt = node.dataset.masErrRaw || (node.querySelector('.mas-err-body') && node.querySelector('.mas-err-body').textContent) || '';
          if (txt && navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(txt).then(function(){
              var prev = actBtn.textContent;
              actBtn.textContent = clTr('已复制', 'Copied');
              setTimeout(function(){ if (actBtn.isConnected) actBtn.textContent = prev; }, 1400);
            }).catch(function(){});
          }
        }
      });
      node.addEventListener('mouseenter', function(){ hoverPaused = true; clearHideTimer(); });
      node.addEventListener('mouseleave', function(){ hoverPaused = false; scheduleAutoHide(node, 3500); });
    }
    if (observedNode !== node) {
      if (nodeObserver) nodeObserver.disconnect();
      observedNode = node;
      nodeObserver = new MutationObserver(function(){ formatErrorPopup(node); });
      nodeObserver.observe(node, { attributes: true, attributeFilter: ['hidden'], childList: true, characterData: true, subtree: true });
    }
    formatErrorPopup(node);
  }
  function attach(){
    var errNode = document.getElementById('mas-error');
    if (errNode) bindErrorNode(errNode);
    var root = document.getElementById('mas-root');
    if (root && !root._masErrRootObserved) {
      root._masErrRootObserved = true;
      if (!rootObserver) {
        rootObserver = new MutationObserver(function(){
          var n = document.getElementById('mas-error');
          if (n) bindErrorNode(n);
        });
      }
      rootObserver.observe(root, { childList: true, subtree: true });
    }
  }
  if (!window._masErrEscBound && typeof document !== 'undefined' && document.addEventListener) {
    window._masErrEscBound = true;
    document.addEventListener('keydown', function(ev){
      if (ev.key !== 'Escape') return;
      if (document.querySelector('.modal-backdrop.open')) return;
      var n = document.getElementById('mas-error');
      if (n && !n.hidden) { clearHideTimer(); n.hidden = true; }
    });
  }
  if (typeof document !== 'undefined' && document.addEventListener) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', attach);
    else attach();
  }
  if (typeof window !== 'undefined' && window.addEventListener) {
    window.addEventListener('cockpit:viewchange', function(e){
      if (e && e.detail && e.detail.view === 'collaboration') setTimeout(attach, 0);
    });
  }
})();
})();
