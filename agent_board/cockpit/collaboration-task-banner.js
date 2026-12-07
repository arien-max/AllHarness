/* 多Agent协作 · 顶部当前最新任务智能总结置顶卡 (window.MasTaskBanner) */
(function () {
  'use strict';

  var MIN_KEY = 'allharness.mas.taskBanner.minimized';
  var PENDING_TIMEOUT_MS = 25000;
  var PENDING_POLL_MS = 4000;

  var expandedByRoom = Object.create(null);
  var refreshingByRoom = Object.create(null);
  var pendingSinceByRoom = Object.create(null);
  var pendingTimerByRoom = Object.create(null);
  var pendingStop = { runId: '', until: 0 };
  var lastHeadSig = '';
  var lastDrawerSig = '';
  var lastLiveSig = '';
  var lastDetail = null;
  var lastCtx = null;

  function h(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function tr(zh, en) {
    return (typeof state !== 'undefined' && state && state.lang === 'en') ? en : zh;
  }

  function isMinimized() {
    try {
      return localStorage.getItem(MIN_KEY) === '1';
    } catch (e) {
      return false;
    }
  }

  function setMinimized(val) {
    try {
      localStorage.setItem(MIN_KEY, val ? '1' : '0');
    } catch (e) {}
  }

  function toneForStatus(st) {
    if (st === 'queued' || st === 'running') return 'running';
    if (st === 'failed' || st === 'interrupted' || st === 'rejected') return 'danger';
    if (st === 'awaiting_user' || st === 'awaiting_approval' || st === 'awaiting_acceptance') return 'warn';
    if (st === 'completed') return 'ok';
    return 'muted';
  }

  function effectiveToneForSummary(sum) {
    var base = toneForStatus(sum && sum.status);
    var prs = (sum && Array.isArray(sum.parallelRuns)) ? sum.parallelRuns : [];
    var rank = { danger: 0, warn: 1, running: 2, ok: 3, muted: 4 };
    var best = base;
    for (var i = 0; i < prs.length; i++) {
      var pt = toneForStatus(prs[i] && prs[i].status);
      if ((rank[pt] != null ? rank[pt] : 9) < (rank[best] != null ? rank[best] : 9)) {
        best = pt;
      }
    }
    return best;
  }

  function statusLabel(st, ctx) {
    if (st === 'idle') return tr('待命', 'Idle');
    if (st === 'completed') return tr('已结束', 'Completed');
    if (ctx && typeof ctx.status === 'function') return ctx.status(st);
    var map = {
      queued: tr('已排队', 'Queued'),
      running: tr('执行中', 'Running'),
      awaiting_approval: tr('等待审批', 'Approval'),
      awaiting_user: tr('等待你回复', 'Reply needed'),
      interrupted: tr('已中断', 'Interrupted'),
      failed: tr('执行失败', 'Failed'),
      rejected: tr('审计驳回', 'Rejected'),
      awaiting_acceptance: tr('待验收', 'Acceptance'),
      cancelled: tr('已取消', 'Cancelled')
    };
    return map[st] || st || '';
  }

  function phaseLabel(phase) {
    var map = {
      prepare: tr('准备', 'Prepare'),
      clarify: tr('需求路由', 'Route'),
      execute: tr('专家执行', 'Execute'),
      review: tr('独立审计', 'Review'),
      repair: tr('定向返工', 'Repair'),
      synthesize: tr('汇总收口', 'Synthesize'),
      acceptance: tr('交付完成', 'Deliver')
    };
    return map[phase] || phase || '';
  }

  function formatShortDur(sec) {
    var s = Math.max(0, Math.round(Number(sec) || 0));
    if (!s) return '';
    if (s < 60) return s + 's';
    var m = Math.floor(s / 60), r = s % 60;
    return r ? (m + 'm' + r + 's') : (m + 'm');
  }

  function renderStageStepperHtml(sum, latestRun) {
    if (!sum || sum.status === 'idle') return '';
    var st = String(sum.status || '');
    var rawPhase = String(sum.phase || (latestRun && latestRun.phase) || 'clarify');
    var fastTrack = !!(sum.fastTrack || (latestRun && latestRun.fastTrack));
    var repairRound = Number(sum.repairRound != null ? sum.repairRound : ((latestRun && latestRun.repairRound) || 0));
    var tasksTotal = Number(sum.tasksTotal || 0);
    var tasksDone = Number(sum.tasksDone || 0);
    var timeline = Array.isArray(sum.stageTimeline) ? sum.stageTimeline : (Array.isArray(latestRun && latestRun.stageTimeline) ? latestRun.stageTimeline : []);
    var durByStage = Object.create(null);
    for (var ti = 0; ti < timeline.length; ti++) {
      var item = timeline[ti];
      if (!item || !item.phase) continue;
      var k = (item.phase === 'repair') ? 'review' : (item.phase === 'prepare' ? 'clarify' : String(item.phase));
      if (Number(item.durationSec) > 0) durByStage[k] = (durByStage[k] || 0) + Number(item.durationSec);
    }
    var stageIdxMap = { prepare: 0, clarify: 0, execute: 1, review: 2, repair: 2, synthesize: 3, acceptance: 4, done: 4 };
    var curIdx = stageIdxMap[rawPhase] != null ? stageIdxMap[rawPhase] : 0;
    if (st === 'completed' || st === 'awaiting_acceptance') curIdx = 4;
    var isTerminalOk = (st === 'completed');
    var isDanger = (st === 'failed' || st === 'interrupted' || st === 'rejected');
    var isWarn = (st === 'awaiting_user' || st === 'awaiting_approval');
    var reviewLbl = rawPhase === 'repair'
      ? tr('定向返工' + (repairRound > 0 ? ' #' + repairRound : ''), 'Repair' + (repairRound > 0 ? ' #' + repairRound : ''))
      : (repairRound > 0 ? tr('增量复审 #' + repairRound, 'Re-review #' + repairRound) : tr('独立审计', 'Review'));
    var steps = [
      { key: 'clarify', num: '1', label: tr('需求路由', 'Route'), badge: '' },
      { key: 'execute', num: '2', label: tr('专家执行', 'Execute'), badge: tasksTotal > 0 ? (tasksDone + '/' + tasksTotal) : '' },
      { key: 'review', num: '3', label: reviewLbl, skip: fastTrack, skipText: tr('快线免审', 'Fast-track') },
      { key: 'synthesize', num: '4', label: tr('汇总收口', 'Synthesize'), skip: fastTrack, skipText: tr('直出', 'Direct') },
      { key: 'acceptance', num: '5', label: st === 'awaiting_acceptance' ? tr('待你验收', 'Accept') : tr('交付完成', 'Deliver'), badge: '' }
    ];
    return '<div class="mas-tb-stepper" role="list" aria-label="' + h(tr('任务阶段进度', 'Task stage progress')) + '">' +
      steps.map(function (step, idx) {
        var cls = 'is-pending', mark = step.num, extra = step.badge || '';
        if (step.skip && (curIdx > idx || curIdx >= 1)) {
          cls = curIdx > idx ? 'is-skipped is-done' : 'is-skipped';
          mark = '⚡';
          extra = step.skipText || '';
        } else if (idx < curIdx || (idx === 4 && isTerminalOk)) {
          cls = 'is-done';
          mark = '✓';
          if (!extra && durByStage[step.key] > 0) extra = formatShortDur(durByStage[step.key]);
        } else if (idx === curIdx) {
          if (isDanger) { cls = 'is-active is-danger'; mark = '!'; }
          else if (isWarn) { cls = 'is-active is-warn'; mark = '?'; }
          else if (st === 'awaiting_acceptance') { cls = 'is-active is-ready'; mark = '✓'; }
          else { cls = 'is-active'; mark = '●'; }
        }
        return '<div class="mas-tb-step ' + cls + '" role="listitem">' +
          '<span class="mas-tb-step-ico" aria-hidden="true">' + h(mark) + '</span>' +
          '<span class="mas-tb-step-lbl">' + h(step.label) + '</span>' +
          (extra ? '<span class="mas-tb-step-sub">' + h(extra) + '</span>' : '') +
        '</div>';
      }).join('<span class="mas-tb-step-sep" aria-hidden="true">›</span>') +
    '</div>';
  }

  function formatRelTimeSafe(tsSec) {
    var n = Number(tsSec || 0);
    if (!n) return '';
    if (window.MasUnread && typeof MasUnread.formatRelTime === 'function') {
      return MasUnread.formatRelTime(n, false);
    }
    var diff = Math.max(0, Math.floor(Date.now() / 1000 - n));
    if (diff < 60) return tr('刚刚', 'just now');
    if (diff < 3600) return Math.floor(diff / 60) + tr('分钟前', 'm ago');
    if (diff < 86400) return Math.floor(diff / 3600) + tr('小时前', 'h ago');
    return Math.floor(diff / 86400) + tr('天前', 'd ago');
  }

  function formatExactTimeSafe(tsSec) {
    var n = Number(tsSec || 0);
    if (!n) return '';
    if (window.MasUnread && typeof MasUnread.formatExactTime === 'function') {
      return MasUnread.formatExactTime(n, true);
    }
    try {
      return new Date(n * 1000).toLocaleString();
    } catch (e) {
      return '';
    }
  }

  function iconSvg(kind) {
    var icons = {
      spark: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 1.8l1.45 4.1L13.5 7.3l-4.05 1.4L8 12.8l-1.45-4.1L2.5 7.3l4.05-1.4L8 1.8z"/></svg>',
      locate: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="4.8"/><path d="M8 1.6v1.8M8 12.6v1.8M1.6 8h1.8M12.6 8h1.8"/><circle cx="8" cy="8" r="1.4" fill="currentColor" stroke="none"/></svg>',
      refresh: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M13.3 8a5.3 5.3 0 1 1-1.4-3.6"/><path d="M13.5 2.5v2.9h-2.9"/></svg>',
      chevron: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4.5 6.2L8 9.8l3.5-3.6"/></svg>',
      minimize: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3.5 8h9"/></svg>',
      copy: '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="5" y="5" width="8.5" height="8.5" rx="1.8"/><path d="M11 3.2H4.2A1.7 1.7 0 0 0 2.5 4.9v6.8"/></svg>',
      play: '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M5 3.4l8 4.6-8 4.6Z"/></svg>',
      stop: '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="4.2" y="4.2" width="7.6" height="7.6" rx="1.4"/></svg>',
      clock: '<svg viewBox="0 0 16 16" aria-hidden="true"><circle cx="8" cy="8" r="5.5"/><path d="M8 4.8V8l2.2 1.4"/></svg>'
    };
    return icons[kind] || '';
  }

  function copyText(txt, okMsg) {
    var val = String(txt || '');
    if (!val) {
      if (typeof toast === 'function') toast(tr('暂无可复制内容', 'Nothing to copy'));
      return;
    }
    function legacyFallback() {
      try {
        var ta = document.createElement('textarea');
        ta.value = val;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.left = '-9999px';
        ta.style.top = '0';
        document.body.appendChild(ta);
        ta.select();
        var ok = document.execCommand && document.execCommand('copy');
        document.body.removeChild(ta);
        if (typeof toast === 'function') {
          toast(ok ? okMsg : tr('复制失败，请手动选中文本复制', 'Copy failed; please select text manually'));
        }
      } catch (e) {
        if (typeof toast === 'function') toast(tr('复制失败，请手动选中文本复制', 'Copy failed; please select text manually'));
      }
    }
    if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
      navigator.clipboard.writeText(val).then(function () {
        if (typeof toast === 'function') toast(okMsg);
      }).catch(function () {
        legacyFallback();
      });
    } else {
      legacyFallback();
    }
  }

  function deriveFallbackSummary(detail, ctx) {
    if (!detail || !detail.room) return null;
    var run = (detail.runs && detail.runs[0]) || null;
    var qIdx = Array.isArray(detail.questionIndex) ? detail.questionIndex : [];
    var clearedSeq = Number((detail.contextStats && detail.contextStats.contextClearedUpToSeq) || (detail.memory && detail.memory.contextClearedUpToSeq) || 0);
    var clearedAt = Number((detail.memory && detail.memory.contextClearedAt) || 0);
    if (clearedSeq > 0) {
      qIdx = qIdx.filter(function (q) { return q && Number(q.seq || 0) > clearedSeq; });
      if (run && ['queued', 'running', 'awaiting_approval'].indexOf(String(run.status || '')) < 0) {
        if (Number(run.contextClearedSeq || 0) >= clearedSeq || (clearedAt > 0 && Number(run.updatedAt || 0) <= clearedAt + 1.5)) {
          run = null;
        }
      }
    }
    if (!run) {
      if (!qIdx.length) return null;
      var lq = qIdx[qIdx.length - 1];
      var txt = String(lq.text || '').trim();
      if (!txt) return null;
      return {
        roomId: detail.room.id,
        runId: String(lq.runId || ''),
        lane: 'main',
        status: 'idle',
        phase: 'clarify',
        createdAt: Number(lq.createdAt || 0),
        updatedAt: Number(lq.createdAt || 0),
        activeRunCount: 0,
        parallelRuns: [],
        userSeq: Number(lq.seq || 0),
        title: txt.length > 44 ? txt.slice(0, 43) + '…' : txt,
        summary: '',
        highlights: [],
        currentFocus: tr('最近提问已记录，可继续发布任务', 'Latest question recorded'),
        blocker: '',
        activeExperts: [],
        tasksTotal: 0,
        tasksDone: 0,
        tasks: [],
        objectivePreview: txt,
        objectiveTruncated: false,
        summaryMode: 'heuristic',
        llmAvailable: false,
        llmPending: false
      };
    }
    var obj = String(run.objective || '').trim();
    var firstLine = (obj.split(/\r?\n/)[0] || obj).replace(/^#+\s*/, '').trim();
    var userSeq = 0;
    for (var i = qIdx.length - 1; i >= 0; i--) {
      if (qIdx[i] && String(qIdx[i].runId || '') === String(run.id || '')) {
        userSeq = Number(qIdx[i].seq || 0);
        break;
      }
    }
    if (!userSeq && qIdx.length) userSeq = Number(qIdx[qIdx.length - 1].seq || 0);
    var tasks = Array.isArray(run.tasks) ? run.tasks : [];
    var results = run.results || {};
    var doneCount = 0;
    var slimTasks = tasks.slice(0, 8).map(function (t) {
      var d = !!(t && t.id && results[t.id]);
      if (d) doneCount++;
      var ename = (ctx && typeof ctx.name === 'function') ? ctx.name(t.expertId) : (t.expertId || '');
      return { id: t.id || '', expertId: t.expertId || '', expertName: ename, title: String(t.instruction || '').slice(0, 80), done: d, running: false };
    });
    var fbStatus = run.status || 'queued';
    if (fbStatus === 'queued' && (run.inFlight || (Array.isArray(run.stageTimeline) && run.stageTimeline.length))) {
      fbStatus = 'running';
    }
    return {
      roomId: detail.room.id,
      runId: run.id || '',
      lane: run.lane || 'main',
      status: fbStatus,
      phase: run.phase || 'clarify',
      phaseLabel: run.phaseLabel || '',
      fastTrack: !!run.fastTrack,
      repairRound: Number(run.repairRound || 0),
      stageTimeline: Array.isArray(run.stageTimeline) ? run.stageTimeline : [],
      createdAt: Number(run.createdAt || 0),
      updatedAt: Number(run.updatedAt || run.createdAt || 0),
      activeRunCount: 1,
      parallelRuns: [],
      userSeq: userSeq,
      title: firstLine.length > 46 ? firstLine.slice(0, 45) + '…' : (firstLine || tr('当前协作任务', 'Current task')),
      summary: obj.length > firstLine.length + 6 ? obj.slice(0, 140) : '',
      highlights: [],
      currentFocus: run.error ? String(run.error).slice(0, 120) : phaseLabel(run.phase || 'clarify'),
      blocker: (run.status === 'failed' || run.status === 'interrupted') ? String(run.error || '') : '',
      activeExperts: [],
      tasksTotal: tasks.length,
      tasksDone: doneCount,
      tasks: slimTasks,
      objectivePreview: obj.slice(0, 900),
      objectiveTruncated: obj.length > 900,
      summaryMode: 'heuristic',
      llmAvailable: false,
      llmPending: false
    };
  }

  function enrichWithLiveLanes(sum, detail) {
    if (!sum || !detail || !detail.room) return sum;
    var out = Object.assign({}, sum);
    var rid = detail.room.id;
    var live = window.__abGetCollabLiveExperts ? window.__abGetCollabLiveExperts(rid) : null;
    if (live && Object.keys(live).length && detail.runs && detail.runs[0] && detail.runs[0].team) {
      var team = detail.runs[0].team;
      var names = (out.activeExperts || []).slice();
      Object.keys(live).forEach(function (eid) {
        if (!live[eid]) return;
        var nm = (team[eid] && team[eid].name) ? team[eid].name : eid;
        if (nm && names.indexOf(nm) < 0) names.push(nm);
      });
      out.activeExperts = names;
      if (out.status === 'queued' && names.length) {
        out.status = 'running';
      }
    }
    return out;
  }

  function syncPendingLifecycle(rid, sum) {
    if (!rid) return false;
    var rawPending = !!(sum && sum.llmPending);
    if (!rawPending) {
      delete pendingSinceByRoom[rid];
      if (pendingTimerByRoom[rid]) {
        clearTimeout(pendingTimerByRoom[rid]);
        delete pendingTimerByRoom[rid];
      }
      return false;
    }
    var now = Date.now();
    if (!pendingSinceByRoom[rid]) pendingSinceByRoom[rid] = now;
    if ((now - pendingSinceByRoom[rid]) >= PENDING_TIMEOUT_MS) {
      if (pendingTimerByRoom[rid]) {
        clearTimeout(pendingTimerByRoom[rid]);
        delete pendingTimerByRoom[rid];
      }
      return false;
    }
    if (!pendingTimerByRoom[rid]) {
      pendingTimerByRoom[rid] = setTimeout(function () {
        delete pendingTimerByRoom[rid];
        var host = document.getElementById('mas-task-banner');
        if (!host || !host.isConnected || !lastDetail || !lastDetail.room || String(lastDetail.room.id) !== rid) return;
        if (lastCtx && typeof lastCtx.request === 'function') {
          lastCtx.request('/task-summary?roomId=' + encodeURIComponent(rid), undefined, 8000).then(function (res) {
            if (res && res.summary && lastDetail && lastDetail.room && String(lastDetail.room.id) === rid) {
              lastDetail.latestTaskSummary = res.summary;
            }
          }).catch(function () {}).finally(function () {
            renderBanner(lastDetail, lastCtx);
          });
        } else {
          renderBanner(lastDetail, lastCtx);
        }
      }, PENDING_POLL_MS);
    }
    return true;
  }

  function ensureSlots(host) {
    var card = host.querySelector('.mas-tb-card');
    var drawerSlot = host.querySelector('.mas-tb-drawer-slot');
    var liveRegion = host.querySelector('.mas-tb-live');
    if (!card || !drawerSlot || !liveRegion) {
      host.innerHTML = '<div class="mas-tb-card"></div><div class="mas-tb-drawer-slot"></div><div class="mas-sr mas-tb-live" aria-live="polite"></div>';
      card = host.querySelector('.mas-tb-card');
      drawerSlot = host.querySelector('.mas-tb-drawer-slot');
      liveRegion = host.querySelector('.mas-tb-live');
      lastHeadSig = '';
      lastDrawerSig = '';
      lastLiveSig = '';
    }
    return { card: card, drawerSlot: drawerSlot, liveRegion: liveRegion };
  }

  function hasActiveSelectionIn(container) {
    try {
      var sel = window.getSelection ? window.getSelection() : null;
      if (!sel || sel.isCollapsed) return false;
      return !!(sel.anchorNode && container.contains(sel.anchorNode));
    } catch (e) {
      return false;
    }
  }

  function renderHeadHtml(sum, ctx, isPending) {
    var rid = String(sum.roomId || '');
    var tone = toneForStatus(sum.status);
    var effTone = effectiveToneForSummary(sum);
    var minimized = isMinimized();
    var expanded = !minimized && !!expandedByRoom[rid];
    var refreshing = !!refreshingByRoom[rid] || isPending;
    var stLabel = statusLabel(sum.status, ctx);
    var phLabel = phaseLabel(sum.phase);
    var activeExps = Array.isArray(sum.activeExperts) ? sum.activeExperts : [];
    var tasksTotal = Number(sum.tasksTotal || 0);
    var tasksDone = Number(sum.tasksDone || 0);
    var pct = tasksTotal > 0 ? Math.min(100, Math.round((tasksDone / tasksTotal) * 100)) : 0;
    var parallelRuns = Array.isArray(sum.parallelRuns) ? sum.parallelRuns : [];

    var tsVal = Number(sum.updatedAt || sum.createdAt || 0);
    var relTime = formatRelTimeSafe(tsVal);
    var exactTime = formatExactTimeSafe(tsVal);
    var isStale = !!(tsVal && (Date.now() / 1000 - tsVal) > 86400 && sum.status !== 'completed' && sum.status !== 'cancelled');

    if (minimized) {
      var parAlerts = parallelRuns.filter(function (pr) {
        var pt = toneForStatus(pr && pr.status);
        return pt === 'danger' || pt === 'warn';
      }).length;
      var minSignal = '';
      if (sum.blocker) {
        minSignal = '<span class="mas-tb-min-alert" title="' + h(sum.blocker) + '">⚠</span>';
      } else if (parallelRuns.length > 0) {
        minSignal = '<span class="mas-tb-min-par' + (parAlerts ? ' is-alert' : '') + '">+' + parallelRuns.length + (parAlerts ? '·' + parAlerts + tr('异常', '!') : '') + '</span>';
      }
      return '' +
        '<div class="mas-tb-min-row">' +
          '<span class="mas-tb-hero-pill" data-tone="' + h(effTone) + '"><span class="mas-tb-dot" aria-hidden="true"></span>' + iconSvg('spark') + '<span>' + h(tr('最新任务 · ', 'Latest · ') + stLabel) + '</span></span>' +
          minSignal +
          '<button type="button" class="mas-tb-min-title" data-mas-tb="toggle-min" title="' + h(sum.title || '') + '">' + h(sum.title || tr('当前协作任务', 'Current task')) + '</button>' +
          (relTime ? '<span class="mas-tb-time' + (isStale ? ' is-stale' : '') + '" title="' + h(exactTime) + '">' + h(relTime) + '</span>' : '') +
          '<div class="mas-tb-actions">' +
            (sum.userSeq > 0 ? '<button type="button" class="mas-tb-btn" data-mas-tb="jump" data-seq="' + Number(sum.userSeq) + '" title="' + h(tr('定位到原任务消息', 'Jump to task message')) + '" aria-label="' + h(tr('定位到原任务消息', 'Jump to task message')) + '">' + iconSvg('locate') + '</button>' : '') +
            '<button type="button" class="mas-tb-btn" data-mas-tb="toggle-min" title="' + h(tr('展开任务总结卡', 'Expand task summary')) + '" aria-label="' + h(tr('展开任务总结卡', 'Expand task summary')) + '">' + iconSvg('chevron') + '</button>' +
          '</div>' +
        '</div>';
    }

    var liveChip = '';
    if ((sum.status === 'running' || sum.status === 'queued') && activeExps.length) {
      var expText = activeExps.slice(0, 2).join('、') + (activeExps.length > 2 ? ' +' + (activeExps.length - 2) : '');
      liveChip = '<span class="mas-tb-chip is-live" tabindex="0" title="' + h(sum.currentFocus || '') + '">▶ ' + h(expText) + '</span>';
    } else if (!sum.blocker && sum.currentFocus) {
      liveChip = '<span class="mas-tb-chip" tabindex="0" title="' + h(sum.currentFocus) + '">' + h(sum.currentFocus) + '</span>';
    }

    var progChip = '';
    if (tasksTotal > 0) {
      progChip = '<span class="mas-tb-prog" title="' + h(tr('子任务进度 ', 'Subtasks ') + tasksDone + '/' + tasksTotal) + '">' +
        '<span>' + h(phLabel) + ' ' + tasksDone + '/' + tasksTotal + '</span>' +
        '<span class="mas-tb-prog-bar"><i style="width:' + pct + '%"></i></span>' +
      '</span>';
    } else if (phLabel) {
      progChip = '<span class="mas-tb-phase">' + h(phLabel) + '</span>';
    }

    var parallelPill = '';
    if (parallelRuns.length > 0) {
      var hasParDanger = parallelRuns.some(function (pr) { return pr && (pr.status === 'failed' || pr.status === 'interrupted' || pr.status === 'rejected'); });
      var hasParWarn = parallelRuns.some(function (pr) { return pr && (pr.status === 'awaiting_user' || pr.status === 'awaiting_approval'); });
      var parCls = hasParDanger ? ' is-alert' : (hasParWarn ? ' is-warn' : '');
      parallelPill = '<button type="button" class="mas-tb-parallel-pill' + parCls + '" data-mas-tb="toggle-expand" title="' + h(tr('查看其余并行泳道任务状态', 'Inspect parallel lane tasks')) + '">+' + parallelRuns.length + ' ' + h(tr('并行', 'parallel')) + '</button>';
    }

    var canAi = !!sum.llmAvailable;
    var provenance = sum.summaryMode === 'llm'
      ? tr('当前为 AI 精炼摘要', 'AI-refined summary')
      : (sum.summaryMode === 'ledger' ? tr('当前为主理人提炼摘要', 'Lead-distilled summary') : tr('当前为本地智能摘要（可在左侧「设置」配置 AI 提炼）', 'Local smart digest (configure AI in Settings)'));
    var refreshTitle = canAi
      ? (refreshing ? tr('AI 精炼中…', 'Refining with AI…') : (provenance + ' · ' + tr('点击重新 AI 提炼', 'Click to re-refine with AI')))
      : '';
    var heroText = tr('最新任务 · ', 'Latest · ') + stLabel + (effTone !== tone ? (effTone === 'danger' ? tr('（并行异常）', ' (parallel error)') : tr('（并行待处理）', ' (parallel pending)')) : '');

    var blockerRow = '';
    var stStr = String(sum.status || '');
    var latestRun = (lastDetail && lastDetail.runs && lastDetail.runs[0]) || null;
    var runId = String((latestRun && latestRun.id) || sum.runId || '');
    var isActiveRun = ['queued', 'running', 'awaiting_approval'].indexOf(stStr) >= 0;
    var isResumable = !isActiveRun && !!runId && (stStr === 'failed' || stStr === 'interrupted' || stStr === 'rejected');
    var isResendOnly = !isActiveRun && !!runId && stStr === 'cancelled';
    var needsCompact = Boolean(latestRun && latestRun.needsManualCompact);
    var recBanner = (sum.blocker && window.MasRecovery) ? MasRecovery.formatBannerBlocker(sum, latestRun) : null;
    var primaryActionBtn = isResumable
      ? ('<button type="button" class="mas-tb-pill-btn is-primary" data-mas-tb="retry-run" title="' + h(needsCompact ? tr('先压缩上下文再继续执行', 'Compact context & resume') : tr('保留已完成步骤并继续当前受阻步骤', 'Keep prior steps and continue')) + '">' + iconSvg(needsCompact ? 'refresh' : (sum.blocker ? 'refresh' : 'play')) + '<span>' + h(recBanner ? recBanner.primaryLabel : (needsCompact ? tr('压缩并继续', 'Compact & resume') : (sum.blocker ? tr('重跑本步', 'Retry step') : tr('从断点继续', 'Resume')))) + '</span></button>')
      : (isResendOnly
        ? ('<button type="button" class="mas-tb-pill-btn is-primary" data-mas="resend-latest" title="' + h(tr('回退并重新发送该任务', 'Rollback & resend task')) + '">' + iconSvg('refresh') + '<span>' + h(tr('重发任务', 'Resend')) + '</span></button>')
        : '');
    if (sum.blocker) {
      var blockerText = recBanner ? recBanner.text : sum.blocker;
      var copyLbl = recBanner ? recBanner.copyLabel : tr('复制错误详情', 'Copy error details');
      var hintBtn = isResumable
        ? '<button type="button" class="mas-tb-pill-btn" data-mas="resume-with-hint" title="' + h(tr('给专家补一句操作提示后继续', 'Add guidance and resume')) + '"><span>' + h(tr('补提示继续', 'Resume w/ hint')) + '</span></button>'
        : '';
      blockerRow = '' +
        '<div class="mas-tb-blocker-row" data-tone="' + h(tone) + '">' +
          '<span class="mas-tb-blocker-text" title="' + h(blockerText) + '">⚠ ' + h(blockerText) + '</span>' +
          '<span class="mas-tb-blocker-ops">' +
            primaryActionBtn +
            hintBtn +
            '<button type="button" class="mas-tb-pill-btn" data-mas-tb="copy-blocker" title="' + h(copyLbl) + '">' + iconSvg('copy') + '<span>' + h(copyLbl) + '</span></button>' +
          '</span>' +
        '</div>';
    }

    var traceList = Array.isArray(lastDetail && lastDetail.graphTrace) ? lastDetail.graphTrace : [];
    var repairRound = Number((latestRun && latestRun.repairRound) || 0);
    var traceBtn = '';
    if (traceList.length && runId) {
      var traceTip = traceList.map(function(n){ return String(n.node || '') + '(' + String(n.status || '') + ')'; }).join(' → ');
      var tipPrefix = tr('查看执行时间线', 'View execution timeline') + ' (' + traceList.length + (repairRound > 0 ? (', ' + repairRound + tr(' 次返工', ' repairs')) : '') + '): ';
      traceBtn = '<button type="button" class="mas-tb-pill-btn is-subtle mas-tb-trace-btn" data-mas-tb="open-trace" title="' + h(tipPrefix + traceTip) + '" aria-label="' + h(tr('查看执行时间线', 'View execution timeline')) + '">' + iconSvg('clock') + '<span>' + h(tr('时间线', 'Timeline')) + '</span></button>';
    }
    var stopConfirming = Boolean(runId && pendingStop.runId === runId && Date.now() < pendingStop.until);
    var stopBtn = isActiveRun && runId
      ? '<button type="button" class="mas-tb-pill-btn is-danger mas-tb-stop-btn' + (stopConfirming ? ' is-confirming' : '') + '" data-mas-tb="stop-run" title="' + h(tr('停止当前执行（点击两次确认）', 'Stop running task (click twice to confirm)')) + '" aria-label="' + h(tr('停止当前执行', 'Stop running task')) + '">' + iconSvg('stop') + '<span>' + h(stopConfirming ? tr('确认停止？', 'Confirm?') : tr('停止', 'Stop')) + '</span></button>'
      : '';

    var stepperHtml = renderStageStepperHtml(sum, latestRun);

    return '' +
      '<div class="mas-tb-top">' +
        '<div class="mas-tb-meta">' +
          '<span class="mas-tb-hero-pill" data-tone="' + h(effTone) + '"><span class="mas-tb-dot" aria-hidden="true"></span>' + iconSvg('spark') + '<span>' + h(heroText) + '</span></span>' +
          liveChip +
          progChip +
          parallelPill +
          traceBtn +
          (relTime ? '<span class="mas-tb-time' + (isStale ? ' is-stale' : '') + '" title="' + h(tr('更新于 ', 'Updated ') + exactTime) + '">' + h((isStale ? tr('过期 · ', 'Stale · ') : '') + relTime) + '</span>' : '') +
        '</div>' +
        '<div class="mas-tb-actions">' +
          stopBtn +
          (!sum.blocker ? primaryActionBtn : '') +
          (refreshing ? '<span class="mas-tb-pending-tag">' + h(tr('AI 精炼中…', 'Refining…')) + '</span>' : '') +
          (canAi ? '<button type="button" class="mas-tb-btn' + (refreshing ? ' is-spin' : '') + '" data-mas-tb="refresh" title="' + h(refreshTitle) + '" aria-label="' + h(refreshTitle) + '"' + (refreshing ? ' disabled' : '') + '>' + iconSvg('refresh') + '</button>' : '') +
          '<button type="button" class="mas-tb-btn' + (expanded ? ' is-open' : '') + '" data-mas-tb="toggle-expand" aria-expanded="' + (expanded ? 'true' : 'false') + '" title="' + h(expanded ? tr('收起任务详情', 'Collapse details') : tr('展开任务详情与原文', 'Expand details & prompt')) + '" aria-label="' + h(expanded ? tr('收起任务详情', 'Collapse details') : tr('展开任务详情与原文', 'Expand details & prompt')) + '">' + iconSvg('chevron') + '</button>' +
          '<button type="button" class="mas-tb-btn" data-mas-tb="toggle-min" title="' + h(tr('折叠为单行置顶条', 'Minimize to compact bar')) + '" aria-label="' + h(tr('折叠为单行置顶条', 'Minimize to compact bar')) + '">' + iconSvg('minimize') + '</button>' +
        '</div>' +
      '</div>' +
      stepperHtml +
      '<button type="button" class="mas-tb-body" data-mas-tb="toggle-expand" aria-expanded="' + (expanded ? 'true' : 'false') + '" title="' + h(provenance) + '">' +
        '<strong class="mas-tb-title">' + h(sum.title || tr('当前协作任务', 'Current task')) + '</strong>' +
        (sum.summary ? '<span class="mas-tb-summary">' + h(sum.summary) + '</span>' : '') +
      '</button>' +
      blockerRow;
  }

  function renderDrawerHtml(sum, ctx) {
    var tone = toneForStatus(sum.status);
    var hlList = Array.isArray(sum.highlights) ? sum.highlights : [];
    var taskItems = Array.isArray(sum.tasks) ? sum.tasks : [];
    var parallelRuns = Array.isArray(sum.parallelRuns) ? sum.parallelRuns : [];
    var tasksTotal = Number(sum.tasksTotal || 0);
    var tasksDone = Number(sum.tasksDone || 0);

    return '<div class="mas-tb-drawer">' +
      (sum.blocker
        ? '<div class="mas-tb-sec"><div class="mas-tb-sec-hd"><span>' + h(tr('阻塞 / 异常原文', 'Blocker / error details')) + '</span><span class="mas-tb-sec-ops"><button type="button" class="btn sm" data-mas-tb="copy-blocker">' + iconSvg('copy') + '<span>' + h(tr('复制报错', 'Copy error')) + '</span></button></span></div><pre class="mas-tb-blocker-pre" data-tone="' + h(tone) + '">' + h(sum.blocker) + '</pre></div>'
        : (sum.currentFocus ? '<div class="mas-tb-focus-box" data-tone="' + h(tone) + '"><strong>' + h(tr('当前进展', 'Current focus')) + '：</strong><span>' + h(sum.currentFocus) + '</span></div>' : '')) +
      (parallelRuns.length ? '<div class="mas-tb-sec"><div class="mas-tb-sec-hd">' + h(tr('其余并行泳道任务 (', 'Parallel lane tasks (')) + parallelRuns.length + ')</div><div class="mas-tb-tasks">' + parallelRuns.map(function (pr) {
        var prTone = toneForStatus(pr.status);
        var prStatus = statusLabel(pr.status, ctx);
        return '<div class="mas-tb-task mas-tb-parallel-item" data-tone="' + h(prTone) + '"><span class="mas-tb-lane-tag">' + h(pr.lane || 'main') + '</span><strong class="mas-tb-par-st" data-tone="' + h(prTone) + '">' + h(prStatus) + '</strong><span>' + h((pr.title || '') + (pr.blocker ? ' · ' + pr.blocker : '')) + '</span></div>';
      }).join('') + '</div></div>' : '') +
      (hlList.length ? '<div class="mas-tb-sec"><div class="mas-tb-sec-hd">' + h(tr('核心要点与约束', 'Key highlights & constraints')) + '</div><ul class="mas-tb-hl-list">' + hlList.map(function (it) { return '<li>' + h(it) + '</li>'; }).join('') + '</ul></div>' : '') +
      (taskItems.length ? '<div class="mas-tb-sec"><div class="mas-tb-sec-hd">' + h(tr('子任务拆分 (', 'Subtasks (') + tasksDone + '/' + tasksTotal + ')') + '</div><div class="mas-tb-tasks">' + taskItems.map(function (t) {
        var ico = t.done ? '✓' : (t.running ? '▶' : '○');
        var cls = t.done ? 'is-done' : (t.running ? 'is-running' : '');
        return '<div class="mas-tb-task ' + cls + '"><span class="mas-tb-task-ico">' + ico + '</span><strong>' + h(t.expertName || t.expertId || '') + '</strong><span>' + h(t.title || '') + '</span></div>';
      }).join('') + '</div></div>' : '') +
      (sum.objectivePreview ? '<div class="mas-tb-sec"><div class="mas-tb-sec-hd"><span>' + h(tr('原始任务原文', 'Original prompt')) + (sum.objectiveTruncated ? ' (' + h(tr('节选', 'Excerpt')) + ')' : '') + '</span><span class="mas-tb-sec-ops">' +
        (sum.userSeq > 0 ? '<button type="button" class="btn sm" data-mas-tb="jump" data-seq="' + Number(sum.userSeq) + '">' + iconSvg('locate') + '<span>' + h(tr('定位原消息', 'Jump to message')) + '</span></button>' : '') +
        '<button type="button" class="btn sm" data-mas-tb="copy-obj">' + iconSvg('copy') + '<span>' + h(tr('复制原文', 'Copy')) + '</span></button>' +
      '</span></div><pre class="mas-tb-raw">' + h(sum.objectivePreview) + '</pre></div>' : '') +
    '</div>';
  }

  function renderBanner(detail, ctx) {
    var host = document.getElementById('mas-task-banner');
    if (!host) return;
    host.setAttribute('role', 'region');
    host.setAttribute('aria-label', tr('当前最新任务总结', 'Latest task summary'));
    if (!detail || !detail.room) {
      host.hidden = true;
      host.innerHTML = '';
      lastHeadSig = '';
      lastDrawerSig = '';
      return;
    }
    var sum = (detail.latestTaskSummary === null) ? null : (detail.latestTaskSummary || deriveFallbackSummary(detail, ctx));
    if (!sum) {
      host.hidden = true;
      host.innerHTML = '';
      lastHeadSig = '';
      lastDrawerSig = '';
      return;
    }
    sum = enrichWithLiveLanes(sum, detail);
    var rid = String(sum.roomId || detail.room.id || '');
    var isPending = syncPendingLifecycle(rid, sum);
    var minimized = isMinimized();
    var expanded = !minimized && !!expandedByRoom[rid];
    var refreshing = !!refreshingByRoom[rid] || isPending;
    var lang = (typeof state !== 'undefined' && state && state.lang) ? state.lang : '';

    var slots = ensureSlots(host);
    host.dataset.tone = effectiveToneForSummary(sum);
    host.classList.toggle('is-minimized', minimized);
    host.classList.toggle('is-expanded', expanded);
    host.hidden = false;

    var parSig = (sum.parallelRuns || []).map(function (pr) {
      return (pr.runId || '') + ':' + (pr.status || '') + ':' + (pr.blocker || '');
    }).join('|');
    var headSig = JSON.stringify([
      rid, sum.runId, sum.status, sum.phase, sum.repairRound || 0, sum.fastTrack ? 1 : 0, sum.userSeq,
      sum.title, sum.summary, sum.currentFocus, sum.blocker,
      sum.tasksDone, sum.tasksTotal, sum.activeExperts,
      parSig, sum.summaryMode, sum.llmAvailable ? 1 : 0,
      minimized ? 1 : 0, expanded ? 1 : 0, refreshing ? 1 : 0, lang
    ]);
    if ((headSig !== lastHeadSig || !slots.card.firstElementChild) && !hasActiveSelectionIn(slots.card)) {
      var actBtn = (document.activeElement && slots.card.contains(document.activeElement))
        ? document.activeElement.getAttribute('data-mas-tb')
        : null;
      lastHeadSig = headSig;
      slots.card.innerHTML = renderHeadHtml(sum, ctx, isPending);
      if (actBtn) {
        var restoreBtn = slots.card.querySelector('[data-mas-tb="' + actBtn + '"]');
        if (restoreBtn && typeof restoreBtn.focus === 'function') restoreBtn.focus();
      }
    } else {
      var timeEl = slots.card.querySelector('.mas-tb-time');
      if (timeEl) {
        var tsVal = Number(sum.updatedAt || sum.createdAt || 0);
        var rel = formatRelTimeSafe(tsVal);
        var stale = !!(tsVal && (Date.now() / 1000 - tsVal) > 86400 && sum.status !== 'completed' && sum.status !== 'cancelled');
        if (rel) {
          timeEl.textContent = (stale ? tr('过期 · ', 'Stale · ') : '') + rel;
          timeEl.classList.toggle('is-stale', stale);
        }
      }
    }

    if (expanded && !slots.drawerSlot.firstElementChild) {
      lastDrawerSig = '';
    }
    var drawerSig = expanded ? JSON.stringify([
      rid, sum.runId, sum.status, sum.blocker, sum.currentFocus,
      sum.highlights, sum.tasks, sum.parallelRuns, sum.objectivePreview, lang
    ]) : 'closed';

    if (drawerSig !== lastDrawerSig) {
      if (!expanded) {
        lastDrawerSig = drawerSig;
        slots.drawerSlot.innerHTML = '';
      } else if (!hasActiveSelectionIn(slots.drawerSlot)) {
        var prevDrawer = slots.drawerSlot.querySelector('.mas-tb-drawer');
        var prevRaw = slots.drawerSlot.querySelector('.mas-tb-raw');
        var dTop = prevDrawer ? prevDrawer.scrollTop : 0;
        var rTop = prevRaw ? prevRaw.scrollTop : 0;
        lastDrawerSig = drawerSig;
        slots.drawerSlot.innerHTML = renderDrawerHtml(sum, ctx);
        var nextDrawer = slots.drawerSlot.querySelector('.mas-tb-drawer');
        var nextRaw = slots.drawerSlot.querySelector('.mas-tb-raw');
        if (nextDrawer && dTop) nextDrawer.scrollTop = dTop;
        if (nextRaw && rTop) nextRaw.scrollTop = rTop;
      }
    }

    var liveSig = [rid, sum.status, sum.blocker || ''].join('|');
    if (liveSig !== lastLiveSig) {
      lastLiveSig = liveSig;
      slots.liveRegion.textContent = tr('最新任务状态：', 'Latest task status: ') + statusLabel(sum.status, ctx) + (sum.blocker ? '，' + sum.blocker : '');
    }
  }

  function sync(detail, ctx) {
    lastDetail = detail || null;
    if (ctx) lastCtx = ctx;
    renderBanner(lastDetail, lastCtx);
  }

  function syncLive(roomId) {
    if (!lastDetail || !lastDetail.room) return;
    if (roomId && String(lastDetail.room.id) !== String(roomId)) return;
    renderBanner(lastDetail, lastCtx);
  }

  function handleAction(btn) {
    if (!btn || !lastDetail || !lastDetail.room) return;
    var act = btn.getAttribute('data-mas-tb');
    var rid = String(lastDetail.room.id || '');
    if (act === 'toggle-expand') {
      expandedByRoom[rid] = !expandedByRoom[rid];
      lastHeadSig = '';
      lastDrawerSig = '';
      renderBanner(lastDetail, lastCtx);
      return;
    }
    if (act === 'toggle-min') {
      setMinimized(!isMinimized());
      lastHeadSig = '';
      lastDrawerSig = '';
      renderBanner(lastDetail, lastCtx);
      return;
    }
    if (act === 'jump') {
      var seq = Number(btn.getAttribute('data-seq') || 0);
      if (seq > 0 && window.MasQNav && typeof MasQNav.jumpTo === 'function' && lastCtx && typeof lastCtx.qNavCtx === 'function') {
        MasQNav.jumpTo(seq, lastCtx.qNavCtx());
      }
      return;
    }
    if (act === 'copy-obj') {
      var sum = lastDetail.latestTaskSummary || deriveFallbackSummary(lastDetail, lastCtx);
      var txt = (lastDetail.runs && lastDetail.runs[0] && lastDetail.runs[0].objective) || (sum && sum.objectivePreview) || '';
      copyText(txt, tr('已复制当前任务原文', 'Copied task prompt'));
      return;
    }
    if (act === 'copy-blocker') {
      var bSum = lastDetail.latestTaskSummary || deriveFallbackSummary(lastDetail, lastCtx);
      var bTxt = (bSum && bSum.blocker) || (lastDetail.runs && lastDetail.runs[0] && lastDetail.runs[0].error) || '';
      copyText(bTxt, tr('已复制报错/阻塞信息', 'Copied blocker details'));
      return;
    }
    if (act === 'stop-run') {
      var rRun = lastDetail.runs && lastDetail.runs[0];
      if (!rRun || !rRun.id || !lastCtx || typeof lastCtx.request !== 'function') {
        if (typeof toast === 'function') toast(tr('任务信息未同步，请刷新后重试', 'Task state not synced, please refresh'));
        return;
      }
      if (pendingStop.runId !== rRun.id || Date.now() >= pendingStop.until) {
        pendingStop = { runId: rRun.id, until: Date.now() + 3000 };
        lastHeadSig = '';
        renderBanner(lastDetail, lastCtx);
        setTimeout(function () {
          if (pendingStop.runId === rRun.id && Date.now() >= pendingStop.until) {
            pendingStop = { runId: '', until: 0 };
            lastHeadSig = '';
            if (lastDetail && lastCtx) renderBanner(lastDetail, lastCtx);
          }
        }, 3050);
        return;
      }
      pendingStop = { runId: '', until: 0 };
      btn.disabled = true;
      btn.textContent = tr('停止中…', 'Stopping…');
      lastCtx.request('/control', { runId: rRun.id, action: 'cancel' }).then(function () {
        if (typeof toast === 'function') toast(tr('已发送停止指令', 'Stop requested'));
        if (typeof lastCtx.loadRoom === 'function') return lastCtx.loadRoom(false);
      }).catch(function (err) {
        if (btn.isConnected) {
          btn.disabled = false;
          btn.classList.remove('is-confirming');
          btn.innerHTML = iconSvg('stop') + '<span>' + h(tr('停止', 'Stop')) + '</span>';
        }
        if (lastCtx && typeof lastCtx.fail === 'function') lastCtx.fail(err);
      });
      return;
    }
    if (act === 'retry-run') {
      var fRun = lastDetail.runs && lastDetail.runs[0];
      if (!fRun || !fRun.id || !lastCtx || typeof lastCtx.request !== 'function') {
        if (typeof toast === 'function') toast(tr('任务信息未同步，请刷新后重试', 'Task state not synced, please refresh'));
        return;
      }
      var fSt = String(fRun.status || '');
      if (fSt === 'cancelled') {
        var resendEl = document.querySelector('#mas-failed-bar [data-mas="resend-latest"]') || document.querySelector('[data-mas="resend-latest"]');
        if (resendEl && typeof resendEl.click === 'function') {
          resendEl.click();
        } else if (typeof toast === 'function') {
          toast(tr('该任务已驳回或取消，请点击「回退重发」重新发起', 'Task rejected/cancelled — use Rollback & resend'));
        }
        return;
      }
      btn.disabled = true;
      var ctrlAct = fRun.needsManualCompact ? 'compact_and_resume' : 'resume';
      lastCtx.request('/control', { runId: fRun.id, action: ctrlAct }).then(function () {
        if (typeof toast === 'function') toast(tr('已重新启动任务', 'Task resumed'));
        if (typeof lastCtx.loadRoom === 'function') return lastCtx.loadRoom(true);
      }).catch(function (err) {
        if (btn.isConnected) btn.disabled = false;
        if (lastCtx && typeof lastCtx.fail === 'function') lastCtx.fail(err);
      });
      return;
    }
    if (act === 'open-trace') {
      var tRun = lastDetail.runs && lastDetail.runs[0];
      if (!tRun || !tRun.id || !lastCtx || typeof lastCtx.request !== 'function' || typeof window.openModal !== 'function') {
        if (typeof toast === 'function') toast(tr('任务信息未同步，请刷新后重试', 'Task state not synced, please refresh'));
        return;
      }
      var showTraceModal = function (res, evs) {
        var cpCnt = Number(lastDetail.checkpointCount || 0);
        var degradedBanner = (res && res.degraded) ? '<p class="mas-ctx-err">' + h(tr('日志通道降级：部分事件可能未落盘', 'Event log degraded: some events may be missing')) + '</p>' : '';
        var rowsHtml = evs.length ? evs.map(function (ev) {
          var tsStr = ev.createdAt ? new Date(ev.createdAt * 1000).toLocaleTimeString() : '';
          return '<div class="mas-trace-row"><span>' + h(tsStr) + '</span><strong>' + h(ev.kind || '') + '</strong><span>' + h(ev.step || '') + '</span><span class="mas-trace-st">' + h(ev.status || '') + '</span></div>';
        }).join('') : '<p class="mas-del-note">' + h(tr('暂无记录事件', 'No events recorded')) + '</p>';
        var advHtml = '<details class="mas-trace-adv"><summary>' + h(tr('高级诊断（断点恢复与引擎信息）', 'Advanced diagnostics')) + '</summary><p>' + h(tr('自动保存点：', 'Checkpoints: ') + cpCnt + ' · ' + tr('引擎：', 'Engine: ') + (lastDetail.engine || 'langgraph-v2') + ' · Run ID: ' + tRun.id) + '</p></details>';
        window.openModal(tr('执行事件轨迹', 'Execution Timeline'), degradedBanner + '<div class="mas-trace-timeline">' + rowsHtml + '</div>' + advHtml, function (close) {
          var diag = JSON.stringify({ roomId: rid, runId: tRun.id, status: tRun.status, error: tRun.error || '', recentEvents: evs.slice(-5) }, null, 2);
          copyText(diag, tr('已复制诊断包', 'Copied diagnostic bundle'));
          close();
          return false;
        }, tr('复制诊断包', 'Copy diagnostics'));
      };
      lastCtx.request('/events?roomId=' + encodeURIComponent(rid) + '&runId=' + encodeURIComponent(tRun.id) + '&limit=100').then(function (res) {
        var evs = (res && res.events) || [];
        if (res && res.hasMore && res.nextCursor) {
          return lastCtx.request('/events?roomId=' + encodeURIComponent(rid) + '&runId=' + encodeURIComponent(tRun.id) + '&afterSeq=' + Number(res.nextCursor) + '&limit=200').then(function (res2) {
            var moreEvs = (res2 && res2.events) || [];
            showTraceModal(res2 || res, evs.concat(moreEvs));
          }).catch(function () { showTraceModal(res, evs); });
        }
        showTraceModal(res, evs);
      }).catch(function (err) {
        if (lastCtx && typeof lastCtx.fail === 'function') lastCtx.fail(err);
      });
      return;
    }
    if (act === 'refresh') {
      if (!lastCtx || typeof lastCtx.request !== 'function' || refreshingByRoom[rid]) return;
      refreshingByRoom[rid] = true;
      lastHeadSig = '';
      renderBanner(lastDetail, lastCtx);
      lastCtx.request('/task-summary/refresh', { roomId: rid }, 25000).then(function (res) {
        var nextSum = res && res.summary;
        if (nextSum && lastDetail && lastDetail.room && String(lastDetail.room.id) === rid) {
          lastDetail.latestTaskSummary = nextSum;
        }
        if (typeof toast === 'function') {
          if (nextSum && nextSum.refreshedBy === 'llm' && !nextSum.degraded) {
            toast(tr('AI 总结已更新', 'AI summary updated'));
          } else {
            toast((nextSum && nextSum.degradeReason) || tr('AI 精炼未生效，当前展示本地智能摘要', 'AI refine unavailable; showing local digest'));
          }
        }
      }).catch(function (err) {
        if (lastCtx && typeof lastCtx.fail === 'function') lastCtx.fail(err);
      }).finally(function () {
        refreshingByRoom[rid] = false;
        lastHeadSig = '';
        lastDrawerSig = '';
        renderBanner(lastDetail, lastCtx);
      });
    }
  }

  document.addEventListener('click', function (ev) {
    var target = ev.target && ev.target.closest ? ev.target.closest('[data-mas-tb]') : null;
    var host = document.getElementById('mas-task-banner');
    if (target && host && host.contains(target)) {
      ev.preventDefault();
      ev.stopPropagation();
      handleAction(target);
      return;
    }
    var dSlot = host ? host.querySelector('.mas-tb-drawer-slot') : null;
    if (host && !host.hidden && host.classList.contains('is-expanded') && dSlot && dSlot.firstElementChild && (!ev.target || !host.contains(ev.target))) {
      var rid = lastDetail && lastDetail.room ? String(lastDetail.room.id || '') : '';
      if (rid && expandedByRoom[rid]) {
        ev.preventDefault();
        ev.stopPropagation();
        expandedByRoom[rid] = false;
        lastHeadSig = '';
        lastDrawerSig = '';
        renderBanner(lastDetail, lastCtx);
      }
    }
  }, true);

  document.addEventListener('keydown', function (ev) {
    if (ev.key !== 'Escape') return;
    var host = document.getElementById('mas-task-banner');
    if (!host || host.hidden || !host.classList.contains('is-expanded')) return;
    var rid = lastDetail && lastDetail.room ? String(lastDetail.room.id || '') : '';
    if (rid && expandedByRoom[rid]) {
      expandedByRoom[rid] = false;
      lastHeadSig = '';
      lastDrawerSig = '';
      renderBanner(lastDetail, lastCtx);
    }
  });

  function onDelta(ev) {
    if (!ev || !lastDetail || !lastDetail.room) return;
    if (ev.roomId && String(ev.roomId) !== String(lastDetail.room.id)) return;
    var r0 = lastDetail.runs && lastDetail.runs[0];
    var sum = lastDetail.latestTaskSummary || (r0 ? deriveFallbackSummary(lastDetail, lastCtx) : null);
    if (!sum) return;
    var targetRunId = String(sum.runId || (r0 && r0.id) || '');
    if (ev.runId && targetRunId && String(ev.runId) !== targetRunId) return;
    var dirty = false;
    if (ev.kind === 'phase') {
      var nextSt = String(ev.runStatus || ev.status || 'running');
      var nextPh = String(ev.phase || ev.step || sum.phase || 'clarify');
      sum.status = nextSt;
      sum.phase = nextPh;
      if (ev.phaseLabel) sum.phaseLabel = String(ev.phaseLabel);
      if (ev.repairRound != null) sum.repairRound = Number(ev.repairRound) || 0;
      if (ev.tasksTotal != null) sum.tasksTotal = Number(ev.tasksTotal) || 0;
      if (ev.tasksDone != null) sum.tasksDone = Number(ev.tasksDone) || 0;
      if (ev.fastTrack != null) sum.fastTrack = !!ev.fastTrack;
      sum.updatedAt = Date.now() / 1000;
      var focLbl = String(ev.phaseLabel || phaseLabel(nextPh));
      sum.currentFocus = ev.phaseDetail ? (focLbl + ' · ' + String(ev.phaseDetail)) : focLbl;
      if (r0 && (!ev.runId || String(r0.id) === String(ev.runId))) {
        r0.status = nextSt;
        r0.phase = nextPh;
        if (ev.phaseLabel) r0.phaseLabel = String(ev.phaseLabel);
        if (ev.repairRound != null) r0.repairRound = Number(ev.repairRound) || 0;
        if (ev.fastTrack != null) r0.fastTrack = !!ev.fastTrack;
      }
      lastDetail.latestTaskSummary = sum;
      dirty = true;
    } else if (ev.kind === 'start' || ev.kind === 'thought' || ev.kind === 'tool' || ev.kind === 'text') {
      if (sum.status === 'queued') {
        sum.status = 'running';
        sum.updatedAt = Date.now() / 1000;
        if (r0 && r0.status === 'queued') r0.status = 'running';
        lastDetail.latestTaskSummary = sum;
        dirty = true;
      }
    }
    if (dirty) renderBanner(lastDetail, lastCtx);
  }

  window.MasTaskBanner = {
    sync: sync,
    syncLive: syncLive,
    onDelta: onDelta
  };
})();
