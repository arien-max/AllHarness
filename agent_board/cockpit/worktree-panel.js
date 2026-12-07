// @ts-check
/* Worktree Isolation, Diff Review & Safe Integration Panel for AllHarness Cockpit */
(function () {
  var _wtStylesInjected = false;
  var WT_ORPHAN_HIDDEN_KEY = 'allharness.wt.orphansHidden.v1';
  var WT_ORPHAN_IGNORED_KEY = 'allharness.wt.orphansIgnored.v1';
  var _wtOrphansExpandedAll = false;
  var _wtShowCodexHistory = false;
  var _wtLastConflicts = null;
  var _wtLastBoardData = null;
  var _wtGcPreview = null;
  var _wtGcMode = 'safe';
  var _wtGcSkippedOpen = false;

  function wtNormPath(p) {
    return String(p || '').trim().toLowerCase().replace(/\\/g, '/').replace(/\/+$/, '');
  }

  function wtLoadHidden() {
    try { return localStorage.getItem(WT_ORPHAN_HIDDEN_KEY) === '1'; } catch (e) { return !!window._wtOrphansHiddenMem; }
  }
  var _wtOrphansHidden = wtLoadHidden();

  function wtSetOrphansHidden(v) {
    _wtOrphansHidden = !!v;
    window._wtOrphansHiddenMem = _wtOrphansHidden;
    try { localStorage.setItem(WT_ORPHAN_HIDDEN_KEY, _wtOrphansHidden ? '1' : '0'); } catch (e) {}
  }

  function wtLoadIgnored() {
    try {
      var raw = localStorage.getItem(WT_ORPHAN_IGNORED_KEY);
      var arr = raw ? JSON.parse(raw) : [];
      return Array.isArray(arr) ? arr.map(wtNormPath).filter(Boolean) : [];
    } catch (e) {
      return Array.isArray(window._wtIgnoredOrphansMem) ? window._wtIgnoredOrphansMem.slice() : [];
    }
  }
  var _wtIgnoredOrphans = wtLoadIgnored();

  function wtSaveIgnored(list) {
    _wtIgnoredOrphans = list;
    window._wtIgnoredOrphansMem = list.slice();
    try { localStorage.setItem(WT_ORPHAN_IGNORED_KEY, JSON.stringify(list)); } catch (e) {}
  }

  function wtSetOrphanIgnored(path, ignored) {
    var norm = wtNormPath(path);
    if (!norm) return;
    var next = _wtIgnoredOrphans.filter(function (x) { return x !== norm; });
    if (ignored) next.push(norm);
    wtSaveIgnored(next);
  }

  function wtRestoreAllOrphans() {
    wtSaveIgnored([]);
    wtSetOrphansHidden(false);
  }

  function wtText(zh, en) {
    return (typeof currentLang === 'function' ? currentLang() : 'zh') === 'en' ? en : zh;
  }

  function wtEnsureStyles() {
    if (_wtStylesInjected) return;
    _wtStylesInjected = true;
    var css = [
      '.wt-card{border:1px solid var(--line,rgba(148,163,184,.22));border-radius:12px;padding:12px 14px;background:var(--panel-soft,rgba(148,163,184,.06));display:flex;flex-direction:column;gap:10px}',
      '.wt-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}',
      '.wt-title{font-size:13px;font-weight:700;display:flex;align-items:center;gap:8px}',
      '.wt-meta{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:11px}',
      '.wt-path{font-family:var(--mono,monospace);font-size:11px;color:var(--dim,#94a3b8);word-break:break-all}',
      '.wt-actions{display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
      '.wt-actions .btn.sm,.cf-wrap .btn.sm{min-height:28px}',
      '.wt-orphan{border:1px dashed var(--warn,#f59e0b);border-radius:8px;padding:8px 10px;background:color-mix(in srgb,var(--warn,#f59e0b) 8%,transparent);display:flex;flex-direction:column;gap:6px}',
      '.wt-orphan-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}',
      '.wt-orphan-list{display:flex;flex-direction:column;gap:6px;max-height:min(260px,34vh);overflow-y:auto;overscroll-behavior:auto;padding-right:4px;scrollbar-gutter:stable}',
      '.wt-orphan-list.is-expanded{max-height:min(360px,46vh)}',
      '.modal.card-zoom .wt-orphan-list{max-height:min(420px,50vh)}',
      '.modal.card-zoom .wt-orphan-list.is-expanded{max-height:min(520px,58vh)}',
      '.wt-orphan-row{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:11.5px;flex:0 0 auto;padding:4px 6px;border-radius:6px;background:color-mix(in srgb,var(--surface,transparent) 55%,transparent)}',
      '.wt-orphan-info{display:flex;align-items:center;gap:6px;flex-wrap:wrap;min-width:0;flex:1 1 240px;overflow-wrap:anywhere}',
      '.wt-btn-confirm{background:var(--danger,#ef4444)!important;border-color:var(--danger,#ef4444)!important;color:var(--danger-ink,#fff)!important}',
      '.wt-gc-preview{border:1px solid color-mix(in srgb,var(--accent,#3b82f6) 40%,var(--line));border-radius:8px;padding:8px 10px;background:color-mix(in srgb,var(--accent,#3b82f6) 8%,transparent);display:flex;flex-direction:column;gap:6px;font-size:11.5px}',
      '.wt-gc-items{display:flex;flex-direction:column;gap:4px;max-height:170px;overflow-y:auto;padding-right:4px}',
      '.wt-gc-item{display:flex;align-items:flex-start;gap:6px;padding:4px 6px;border-radius:6px;background:color-mix(in srgb,var(--surface,transparent) 55%,transparent);cursor:pointer}',
      '.wt-gc-item input{margin-top:2px;flex:0 0 auto}',
      '.wt-gc-item-body{display:flex;flex-direction:column;gap:2px;min-width:0;flex:1}',
      '.wt-gc-skipped{border-top:1px dashed var(--line,rgba(148,163,184,.25));padding-top:6px;font-size:11px;color:var(--dim,#94a3b8)}',
      '.wt-gc-skipped summary{cursor:pointer;font-weight:600}',
      '.wt-orphan-collapsed{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;width:100%;border:1px dashed color-mix(in srgb,var(--warn,#f59e0b) 48%,var(--line));border-radius:8px;padding:6px 10px;background:color-mix(in srgb,var(--warn,#f59e0b) 5%,transparent);color:var(--ink,#e2e8f0);font-size:11.5px;cursor:pointer;text-align:left;transition:border-color .14s,background .14s}',
      '.wt-orphan-collapsed.is-muted{border-color:var(--line,rgba(148,163,184,.22));background:transparent;color:var(--dim,#94a3b8);padding:5px 10px}',
      '.wt-orphan-collapsed:hover{border-color:var(--warn,#f59e0b);background:color-mix(in srgb,var(--warn,#f59e0b) 10%,transparent)}',
      'html[data-theme="light"] .wt-orphan-collapsed{color:var(--ink,#0f172a)}',
      'html[data-perf="eco"] .wt-orphan-collapsed{transition:none}',
      '.wt-orphan-sub{font-size:11px;color:var(--dim,#94a3b8)}',
      '.wt-diff-modal{width:min(920px,95vw);max-height:86vh;display:flex;flex-direction:column}',
      '.wt-diff-body{padding:14px 16px;overflow:auto;display:flex;flex-direction:column;gap:10px}',
      '.wt-diff-files{display:flex;flex-wrap:wrap;gap:6px}',
      '.wt-diff-pre{margin:0;padding:12px;border-radius:8px;border:1px solid var(--line,rgba(148,163,184,.2));background:var(--code-bg,rgba(15,23,42,.55));color:var(--ink,#e2e8f0);font-family:var(--mono,monospace);font-size:11.5px;line-height:1.5;overflow:auto;max-height:48vh;white-space:pre}',
      'html[data-theme="light"] .wt-diff-pre{background:var(--panel-soft,#f8fafc);color:var(--ink,#0f172a)}',
      '.cf-wrap{display:flex;flex-direction:column;gap:8px;margin-bottom:10px}',
      '.cf-live{border:1px solid color-mix(in srgb,var(--danger,#ef4444) 36%,transparent);background:color-mix(in srgb,var(--danger,#ef4444) 7%,transparent);border-radius:10px;padding:10px 12px;display:flex;flex-direction:column;gap:8px}',
      '.cf-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:12px}',
      '.cf-sub{font-size:11px;color:var(--dim,#94a3b8)}',
      '.cf-row{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;padding:6px 8px;border-radius:8px;background:color-mix(in srgb,var(--panel,#0f172a) 45%,transparent);border:1px solid var(--line,rgba(148,163,184,.16))}',
      'html[data-theme="light"] .cf-row{background:rgba(255,255,255,.78)}',
      '.cf-row-main{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:12px;min-width:0}',
      '.cf-path{font-family:var(--mono,monospace);font-size:11.5px;font-weight:600;word-break:break-all}',
      '.cf-tasks{display:flex;align-items:center;gap:4px;flex-wrap:wrap}',
      '.cf-chip{border:1px solid var(--line,rgba(148,163,184,.28));background:transparent;color:inherit;border-radius:999px;padding:2px 7px;font-size:11px;font-family:var(--mono,monospace);cursor:pointer}',
      '.cf-chip:hover{border-color:var(--accent,#3b82f6)}',
      '.cf-watch{border:1px solid color-mix(in srgb,var(--ok,#10b981) 30%,transparent);background:color-mix(in srgb,var(--ok,#10b981) 6%,transparent);border-radius:10px;padding:7px 11px;font-size:11.5px}',
      '.cf-watch summary{cursor:pointer;font-weight:600;color:var(--ok,#10b981)}',
      '.cf-more{border:1px solid var(--line,rgba(148,163,184,.22));background:transparent;border-radius:8px;padding:6px 10px;font-size:11.5px;margin-top:4px}',
      '.cf-more summary{cursor:pointer;font-weight:600;color:var(--ink,#e2e8f0);opacity:.85}',
      'html[data-theme="light"] .cf-more summary{color:var(--ink,#0f172a)}',
      '.wt-remove-btn{margin-left:auto}',
      '.cf-watch-list{margin-top:8px;display:flex;flex-direction:column;gap:6px}',
      '.cf-radar{border:1px solid color-mix(in srgb,var(--warn,#f59e0b) 38%,var(--line));background:color-mix(in srgb,var(--warn,#f59e0b) 6%,transparent);border-radius:10px;padding:8px 11px;display:flex;flex-direction:column;gap:6px;font-size:11.5px}',
      '.wt-snap-list{display:flex;flex-direction:column;gap:6px;max-height:54vh;overflow:auto}'
    ].join('\n');
    var st = document.createElement('style');
    st.id = 'wt-panel-styles';
    st.textContent = css;
    document.head.appendChild(st);
  }

  function wtWorktrees() {
    return (typeof state !== 'undefined' && state.harnesses && state.harnesses.worktrees) || [];
  }

  function wtFindForTask(task) {
    var rows = wtWorktrees();
    var wtPath = String((task && task.worktree) || '').trim().toLowerCase().replace(/\\/g, '/').replace(/\/+$/, '');
    if (!wtPath) return null;
    for (var i = 0; i < rows.length; i++) {
      var p = String(rows[i].path || '').trim().toLowerCase().replace(/\\/g, '/').replace(/\/+$/, '');
      if (p && p === wtPath) return rows[i];
    }
    return { path: task.worktree, branch: '', dirtyCount: 0, aheadCount: 0, source: 'board', name: task.worktree, stale: true };
  }

  function wtIsCodexHistory(w) {
    if (!w) return false;
    return !!(w.clientHistory || w.source === 'codex' || /^codex:/i.test(String(w.name || '')));
  }

  function wtOrphans() {
    return wtWorktrees().filter(function (w) { return !w.isMain && w.orphan && !wtIsCodexHistory(w); });
  }

  function wtCodexHistory() {
    return wtWorktrees().filter(function (w) { return !w.isMain && wtIsCodexHistory(w); });
  }

  function wtFormatIdle(sec) {
    var s = Number(sec || 0);
    if (s < 60) return '';
    if (s < 3600) return Math.round(s / 60) + 'm';
    if (s < 86400) return Math.round(s / 3600) + 'h';
    return Math.round(s / 86400) + 'd';
  }

  function wtAutoActionBadge(w) {
    if (!w) return '';
    var badges = [];
    if (w.locked) {
      var lReason = w.lockReason ? ' (' + w.lockReason + ')' : '';
      badges.push('<span class="chip red" title="' + esc(wtText('已被 Git 锁定，清理时将自动解锁', 'Git locked; will auto-unlock')) + '">🔒 ' + esc(wtText('已锁', 'Locked') + lReason) + '</span>');
    }
    if (w.unregistered) badges.push('<span class="chip warn">' + esc(wtText('僵尸目录', 'Zombie dir')) + '</span>');
    if (w.ephemeral || w.source === 'temp') badges.push('<span class="chip warn">' + esc(wtText('临时残留', 'Temp')) + '</span>');
    var act = String(w.autoAction || '');
    var titleAttr = w.healReason ? (' title="' + esc(wtText(w.healReason, w.healReasonEn || w.healReason)) + '"') : '';
    if (act === 'ignore_client_history') badges.push('<span class="chip"' + titleAttr + '>' + esc(wtText('Codex历史', 'Codex history')) + '</span>');
    else if (act === 'active_port_busy') badges.push('<span class="chip blue"' + titleAttr + '>' + esc(wtText('端口占用', 'Port busy')) + '</span>');
    else if (act === 'auto_reclaim_clean' || act === 'auto_prune_missing' || act === 'auto_unlock_prune' || act === 'auto_unlock_reclaim' || act === 'auto_reclaim_zombie' || act === 'auto_reclaim_temp') {
      badges.push('<span class="chip green"' + titleAttr + '>' + esc(wtText('可安全自愈', 'Safe auto-heal')) + '</span>');
    } else if (act === 'archive_and_reclaim') badges.push('<span class="chip blue"' + titleAttr + '>' + esc(wtText('将快照归档', 'Archive & reclaim')) + '</span>');
    else if (act === 'wait_grace') badges.push('<span class="chip"' + titleAttr + '>' + esc(wtText('观察期', 'Grace period')) + '</span>');
    else if (act === 'manual_review') badges.push('<span class="chip warn"' + titleAttr + '>' + esc(wtText('外部工作区', 'External')) + '</span>');
    return badges.join('');
  }

  function wtArmButton(btn, confirmLabel) {
    if (!btn) return false;
    var now = Date.now();
    var prev = Number((btn.dataset && btn.dataset.wtArmedAt) || 0);
    if (prev && (now - prev) <= 5000) {
      delete btn.dataset.wtArmedAt;
      btn.removeAttribute('data-wt-delete-armed');
      btn.classList.remove('wt-btn-confirm');
      return true;
    }
    if (!btn.dataset.wtOrigLabel) btn.dataset.wtOrigLabel = btn.textContent;
    btn.dataset.wtArmedAt = String(now);
    btn.textContent = confirmLabel || wtText('确认删除?', 'Confirm?');
    btn.setAttribute('data-wt-delete-armed', '1');
    btn.classList.add('wt-btn-confirm');
    setTimeout(function () {
      if (btn.isConnected && btn.dataset && Number(btn.dataset.wtArmedAt || 0) === now) {
        delete btn.dataset.wtArmedAt;
        btn.textContent = btn.dataset.wtOrigLabel || wtText('删除', 'Delete');
        btn.removeAttribute('data-wt-delete-armed');
        btn.classList.remove('wt-btn-confirm');
      }
    }, 5000);
    return false;
  }

  var _wtPortsCache = { ts: 0, items: [], inflight: false };
  var _wtRadarCache = { ts: 0, items: [], peerConflicts: [], hotPaths: [], inflight: false };
  function wtRefreshPorts() {
    var now = Date.now();
    if (_wtPortsCache.inflight || (now - _wtPortsCache.ts) < 8000) return;
    _wtPortsCache.inflight = true;
    wtGet('/_board/api/worktrees/ports').then(function (res) {
      _wtPortsCache.inflight = false;
      if (res.ok && res.body && Array.isArray(res.body.ports)) {
        _wtPortsCache.ts = Date.now();
        _wtPortsCache.items = res.body.ports;
      }
    }).catch(function () { _wtPortsCache.inflight = false; });
  }

  function wtRefreshRadar(force) {
    var now = Date.now();
    if (_wtRadarCache.inflight || (!force && (now - _wtRadarCache.ts) < 15000)) return;
    _wtRadarCache.inflight = true;
    wtGet('/_board/api/worktrees/radar').then(function (res) {
      _wtRadarCache.inflight = false;
      if (res.ok && res.body && res.body.ok) {
        _wtRadarCache.ts = Date.now();
        _wtRadarCache.items = Array.isArray(res.body.items) ? res.body.items : [];
        _wtRadarCache.peerConflicts = Array.isArray(res.body.peerConflicts) ? res.body.peerConflicts : [];
        _wtRadarCache.hotPaths = Array.isArray(res.body.hotPaths) ? res.body.hotPaths : [];
      }
    }).catch(function () { _wtRadarCache.inflight = false; });
  }

  function wtRadarForTask(taskId) {
    var tid = Number(taskId || 0);
    if (!tid) return null;
    for (var i = 0; i < (_wtRadarCache.items || []).length; i++) {
      if (Number(_wtRadarCache.items[i].taskId || 0) === tid) return _wtRadarCache.items[i];
    }
    return null;
  }

  function wtPortsForPath(wtPath) {
    var norm = String(wtPath || '').trim().toLowerCase().replace(/\\/g, '/').replace(/\/+$/, '');
    if (!norm) return [];
    return (_wtPortsCache.items || []).filter(function (p) {
      var wp = String(p.worktreePath || '').trim().toLowerCase().replace(/\\/g, '/').replace(/\/+$/, '');
      return wp && wp === norm;
    });
  }

  function wtPortConfidenceLabel(conf) {
    var c = String(conf || '').toLowerCase();
    if (c === 'high' || c === 'exact' || c === 'cwd') return wtText('高可信', 'High confidence');
    if (c === 'medium' || c === 'command') return wtText('中可信', 'Medium confidence');
    return wtText('推测（可能误判）', 'Heuristic');
  }

  var _wtInflightByTask = {};
  var _wtInflightDiff = {};

  function wtBusy(btn, busyLabel, tid) {
    if (!btn) return function () {};
    var doneFlag = false;
    var origText = (btn.dataset && btn.dataset.wtOrigLabel) ? btn.dataset.wtOrigLabel : btn.textContent;
    btn.disabled = true;
    btn.setAttribute('aria-busy', 'true');
    if (busyLabel) btn.textContent = busyLabel;
    if (tid) _wtInflightByTask[String(tid)] = true;
    return function () {
      if (doneFlag) return;
      doneFlag = true;
      btn.disabled = false;
      btn.removeAttribute('aria-busy');
      btn.removeAttribute('data-wt-delete-armed');
      if (btn.dataset) delete btn.dataset.wtArmedAt;
      btn.classList.remove('wt-btn-confirm');
      btn.textContent = origText;
      if (tid) delete _wtInflightByTask[String(tid)];
    };
  }

  window.wtRenderTaskCard = function (task) {
    if (!task) return '';
    wtEnsureStyles();
    wtRefreshPorts();
    wtRefreshRadar(false);
    var id = Number(task.id || 0);
    var wtInfo = wtFindForTask(task);
    var radarInfo = wtRadarForTask(id);
    var isStale = !!(wtInfo && wtInfo.stale);
    var isOp = typeof state !== 'undefined' && state.role === 'operator';
    var badge = !wtInfo
      ? '<span class="chip">' + esc(wtText('共享主工作区', 'Shared Repo')) + '</span>'
      : (isStale
          ? '<span class="chip warn">' + esc(wtText('隔离目录已失联', 'Stale Worktree')) + '</span>'
          : '<span class="chip green">' + esc(wtText('物理隔离 Worktree', 'Isolated Worktree')) + '</span>');
    var statsHtml = '';
    if (wtInfo) {
      if (wtInfo.branch) statsHtml += '<span class="chip blue mono">' + esc(wtInfo.branch) + '</span>';
      if (Number(wtInfo.dirtyCount || 0) > 0) statsHtml += '<span class="chip warn">' + esc(wtText('未提交 ', 'Dirty ') + wtInfo.dirtyCount) + '</span>';
      if (Number(wtInfo.aheadCount || 0) > 0) statsHtml += '<span class="chip blue">' + esc(wtText('领先提交 ', 'Ahead ') + wtInfo.aheadCount) + '</span>';
      var behindN = Number(wtInfo.behindCount || (radarInfo && radarInfo.behind) || 0);
      if (behindN > 0) statsHtml += '<span class="chip warn">' + esc(wtText('落后主干 ', 'Behind ') + behindN) + '</span>';
      if (radarInfo && radarInfo.conflict) {
        statsHtml += '<span class="chip red" title="' + esc((radarInfo.files || []).join(', ')) + '">' + esc(wtText('雷达冲突预警', 'Radar Conflict')) + '</span>';
      }
      if (radarInfo && Array.isArray(radarInfo.peerConflicts) && radarInfo.peerConflicts.length) {
        statsHtml += '<span class="chip warn" title="' + esc(wtText('与其他并行 Worktree 存在交叉冲突', 'Cross-worktree peer conflict')) + '">' + esc(wtText('交叉冲突 ×', 'Peer ×') + radarInfo.peerConflicts.length) + '</span>';
      }
      if (radarInfo && Array.isArray(radarInfo.escape) && radarInfo.escape.length) {
        statsHtml += '<span class="chip red" title="' + esc(radarInfo.escape.join(', ')) + '">' + esc(wtText('疑似越界写主仓', 'Main Escape')) + '</span>';
      }
      var ports = wtPortsForPath(wtInfo.path);
      for (var pi = 0; pi < ports.length; pi++) {
        var pt = ports[pi];
        var pConf = String(pt.confidence || '').toLowerCase();
        var pSure = (pConf === 'high' || pConf === 'exact' || pConf === 'cwd' || pConf === 'command' || pConf === 'medium');
        statsHtml += '<span class="chip ' + (pSure ? 'green' : 'warn') + ' mono" title="' + esc(wtText('监听端口 PID ', 'Listening port PID ') + pt.pid + ' (' + wtPortConfidenceLabel(pt.confidence) + ')') + '">:' + Number(pt.port) + (pSure ? '' : '?') + '</span>';
      }
    }
    var actionsHtml = '';
    if (wtInfo && !isStale) {
      actionsHtml =
        '<button type="button" class="btn sm" data-wt-diff="' + id + '">' + esc(wtText('查看 Diff', 'Inspect Diff')) + '</button>' +
        (isOp ? (
          '<button type="button" class="btn sm" data-wt-check="' + id + '">' + esc(wtText('冲突预检', 'Conflict Check')) + '</button>' +
          '<button type="button" class="btn sm" data-wt-sync="' + id + '" title="' + esc(wtText('安全同步主干最新提交（仅干净工作区，同步前自动快照）', 'Safely rebase/ff onto main HEAD (clean worktree only)')) + '">' + esc(wtText('同步主干', 'Sync Main')) + '</button>' +
          '<button type="button" class="btn sm primary" data-wt-integrate="' + id + '">' + esc(wtText('集成回主仓', 'Integrate')) + '</button>' +
          '<button type="button" class="btn sm warn" data-wt-integrate-clean="' + id + '" title="' + esc(wtText('集成改动后删除该 Worktree（需二次确认）', 'Integrate then delete worktree (2-step confirm)')) + '">' + esc(wtText('集成并清理', 'Integrate & Clean')) + '</button>' +
          '<button type="button" class="btn sm red wt-remove-btn" data-wt-remove="' + id + '">' + esc(wtText('清理 Worktree', 'Remove')) + '</button>'
        ) : '');
    } else if (isOp) {
      actionsHtml = '<button type="button" class="btn sm primary" data-wt-create="' + id + '">' +
        esc(isStale ? wtText('重新创建 Worktree', 'Recreate Worktree') : wtText('创建独立 Worktree', 'Create Isolated Worktree')) + '</button>';
      if (!isStale && String(task.status || '') === 'waiting') {
        actionsHtml += '<button type="button" class="btn sm warn" data-wt-fork="' + id + '">' + esc(wtText('冲突一键分叉 Worktree', 'Fork to Worktree')) + '</button>';
      }
    }

    return '<section class="wb-card wt-card">' +
      '<div class="wt-head">' +
        '<div class="wt-title">' + esc(wtText('工作区隔离 · Diff 与安全集成', 'Workspace Isolation · Diff & Integration')) + ' ' + badge + '</div>' +
        '<div class="wt-meta">' + statsHtml + '</div>' +
      '</div>' +
      (wtInfo ? '<div class="wt-path" title="' + esc(wtInfo.path) + '">' + esc(wtInfo.path) + '</div>' : '<div class="dim" style="font-size:11.5px">' + esc(wtText('当前在主工作区运行（同目录 ≥3 并发或同文件写冲突将自动隔离 Worktree）。', 'Running in shared repo (auto-isolates at ≥3 dir concurrency or same-file write).')) + '</div>') +
      '<div class="wt-actions">' + actionsHtml + '</div>' +
    '</section>';
  };

  function wtShowDiffModal(data) {
    wtEnsureStyles();
    var root = $('modal-root');
    if (!root) return;
    var filesHtml = (data.files || []).map(function (f) {
      var stat = f.status === 'untracked' ? 'new' : ('+' + (f.added || 0) + '/-' + (f.deleted || 0));
      return '<span class="chip mono">' + esc(f.path) + ' (' + esc(stat) + ')</span>';
    }).join('') || '<span class="dim">' + esc(wtText('无文件改动', 'No changed files')) + '</span>';
    var patch = data.patchPreview || wtText('(无 tracked diff；若有新增未跟踪文件请见上方列表)', '(No tracked diff; see untracked list above)');
    root.innerHTML =
      '<div class="modal wt-diff-modal" role="dialog" aria-modal="true">' +
        '<div class="tc-head"><div class="tc-title-wrap"><span class="tc-title">' + esc(wtText('Worktree Diff 审阅', 'Worktree Diff Review')) + '</span><span class="chip blue mono">' + esc(data.branch || 'HEAD') + '</span><span class="chip">' + esc(wtText('文件 ', 'Files ') + (data.fileCount || 0)) + '</span></div><button type="button" class="btn sm" data-zoom-close>' + esc(wtText('关闭', 'Close')) + '</button></div>' +
        '<div class="wt-diff-body">' +
          '<div class="wt-path">' + esc(data.path || '') + '</div>' +
          '<div class="wt-diff-files">' + filesHtml + '</div>' +
          '<pre class="wt-diff-pre">' + esc(patch) + '</pre>' +
        '</div>' +
      '</div>';
    root.classList.add('open');
  }

  function wtShowSnapshotsModal(items) {
    wtEnsureStyles();
    var root = $('modal-root');
    if (!root) return;
    var selId = typeof state !== 'undefined' && Number(state.selectedTaskId || 0);
    var rowsHtml = (items || []).length
      ? (items || []).map(function (s) {
          var when = s.ts ? new Date(Number(s.ts) * 1000).toLocaleString() : '';
          var restoreBtn = selId
            ? '<button type="button" class="btn sm primary" data-wt-restore-ref="' + esc(s.ref) + '" data-wt-restore-tid="' + selId + '">' + esc(wtText('恢复到 #' + selId, 'Restore to #' + selId)) + '</button>'
            : '<button type="button" class="btn sm" disabled title="' + esc(wtText('请先在任务列表选中一个任务', 'Select a task first')) + '">' + esc(wtText('需先选任务', 'Select task')) + '</button>';
          return '<div class="wt-orphan-row">' +
            '<span class="wt-orphan-info"><span class="chip blue mono">' + esc(s.sha || '') + '</span><span class="mono">' + esc(s.ref || '') + '</span>' +
            (when ? '<span class="cf-sub">' + esc(when) + '</span>' : '') + '</span>' +
            '<span class="wt-actions">' + restoreBtn + '</span></div>';
        }).join('')
      : '<div class="wt-orphan-sub">' + esc(wtText('暂无不可变 Worktree 快照（清理或同步前会自动保留）。', 'No immutable worktree snapshots yet.')) + '</div>';
    root.innerHTML =
      '<div class="modal wt-diff-modal" role="dialog" aria-modal="true">' +
        '<div class="tc-head"><div class="tc-title-wrap"><span class="tc-title">' + esc(wtText('Worktree 不可变快照恢复', 'Worktree Snapshot Recovery')) + '</span><span class="chip">' + (items || []).length + '</span></div><button type="button" class="btn sm" data-zoom-close>' + esc(wtText('关闭', 'Close')) + '</button></div>' +
        '<div class="wt-diff-body"><div class="wt-snap-list">' + rowsHtml + '</div></div>' +
      '</div>';
    root.classList.add('open');
  }

  function wtGet(url) {
    return fetch(url, { headers: typeof authHeaders === 'function' ? authHeaders() : {} }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body }; });
    });
  }

  function wtFallbackClusters(conflicts) {
    var byPath = {};
    (conflicts || []).forEach(function (c) {
      var p = (c.paths && c.paths[0]) || c.kind || 'scope';
      if (!byPath[p]) {
        byPath[p] = {
          path: p,
          kind: c.kind || 'dir',
          relation: c.relation || (c.isolated ? 'merge_watch' : 'live_collision'),
          level: c.level || 'warn',
          threshold: Number(c.threshold || 3),
          tasks: [],
          _seen: {}
        };
      }
      var b = byPath[p];
      if (!c.isolated) b.relation = 'live_collision';
      [[c.a, c.agents && c.agents[0]], [c.b, c.agents && c.agents[1]]].forEach(function (pair) {
        var k = String(pair[0]);
        if (!b._seen[k]) {
          b._seen[k] = true;
          b.tasks.push({ id: Number(pair[0] || 0), agent: pair[1] || '', isolated: !!c.isolated });
        }
      });
    });
    return Object.keys(byPath).map(function (k) {
      var cl = byPath[k];
      cl.totalTasks = cl.tasks.length;
      cl.liveCount = cl.tasks.filter(function (tk) { return !tk.isolated; }).length;
      cl.isolatedCount = cl.tasks.length - cl.liveCount;
      cl.recommendAction = (cl.kind === 'file' || cl.liveCount >= cl.threshold) ? 'worktree' : 'narrow_scope';
      var liveTasks = cl.tasks.filter(function (tk) { return !tk.isolated; });
      cl.suggestedForkTaskId = liveTasks.length ? liveTasks[liveTasks.length - 1].id : null;
      cl.degraded = true;
      return cl;
    });
  }

  function wtClusterBadge(cl) {
    if (cl.kind === 'lock') return '<span class="chip red">' + esc(wtText('独占锁排队', 'Exclusive Lock')) + '</span>';
    if (cl.relation === 'merge_watch') return '<span class="chip green">' + esc(wtText('Worktree 隔离中', 'Isolated Watch')) + '</span>';
    if (cl.kind === 'file') return '<span class="chip red">' + esc(wtText('同文件写冲突', 'Same File')) + '</span>';
    if (cl.isHotspot || cl.recommendAction === 'serialize') return '<span class="chip warn">' + esc(wtText('热点建议串行', 'Hotspot Serialize')) + '</span>';
    return '<span class="chip warn">' + esc(wtText('同目录 ', 'Dir ') + (cl.liveCount || 0) + '/' + (cl.threshold || 3)) + '</span>';
  }

  function wtRenderClusterRow(cl, isOp) {
    var chips = (cl.tasks || []).slice(0, 5).map(function (tk) {
      var wtTag = tk.isolated ? ' 🌿' : '';
      return '<button type="button" class="cf-chip" data-cf-select-task="' + Number(tk.id || 0) + '" title="' + esc(tk.title || '') + '">#' + Number(tk.id || 0) + ' ' + esc(tk.agent || '') + wtTag + '</button>';
    }).join('');
    var more = (cl.tasks || []).length > 5 ? '<span class="cf-sub">+' + ((cl.tasks || []).length - 5) + '</span>' : '';
    var actionBtn = '';
    if (isOp && cl.relation === 'live_collision' && cl.recommendAction === 'worktree' && cl.suggestedForkTaskId) {
      actionBtn = '<button type="button" class="btn sm warn" data-wt-fork="' + Number(cl.suggestedForkTaskId) + '">' +
        esc(wtText('一键分叉 Worktree #' + cl.suggestedForkTaskId, 'Fork #' + cl.suggestedForkTaskId + ' to Worktree')) + '</button>';
    } else if (cl.relation === 'live_collision' && cl.recommendAction === 'narrow_scope' && cl.suggestedForkTaskId) {
      actionBtn = '<button type="button" class="btn sm" data-cf-select-task="' + Number(cl.suggestedForkTaskId) + '">' +
        esc(wtText('建议收窄 scope · 查看 #' + cl.suggestedForkTaskId, 'Narrow scope · #' + cl.suggestedForkTaskId)) + '</button>';
    } else if (cl.recommendAction === 'serialize' && cl.tasks && cl.tasks.length) {
      actionBtn = '<button type="button" class="btn sm" data-cf-select-task="' + Number(cl.tasks[0].id || 0) + '">' +
        esc(wtText('查看冲突任务 #' + cl.tasks[0].id, 'Inspect #' + cl.tasks[0].id)) + '</button>';
    }
    return '<div class="cf-row">' +
      '<div class="cf-row-main">' + wtClusterBadge(cl) + '<span class="cf-path">' + esc(cl.path || '') + '</span>' +
      '<div class="cf-tasks">' + chips + more + '</div></div>' +
      (actionBtn ? '<div class="wt-actions">' + actionBtn + '</div>' : '') +
    '</div>';
  }

  function wtRenderClusterList(list, isOp) {
    var head = list.slice(0, 6).map(function (cl) { return wtRenderClusterRow(cl, isOp); }).join('');
    if (list.length <= 6) return head;
    return head + '<details class="cf-more"><summary>' +
      esc(wtText('展开其余 ' + (list.length - 6) + ' 组', 'Show ' + (list.length - 6) + ' more')) +
      '</summary><div class="cf-watch-list">' +
      list.slice(6).map(function (cl) { return wtRenderClusterRow(cl, isOp); }).join('') +
      '</div></details>';
  }

  window.wtRenderConflicts = function (conflicts, boardData) {
    var box = $('conflict-box');
    if (!box) return;
    _wtLastConflicts = conflicts;
    _wtLastBoardData = boardData;
    wtEnsureStyles();
    wtRefreshRadar(false);
    var usingFallback = !(boardData && Array.isArray(boardData.conflictClusters));
    var clusters = !usingFallback
      ? boardData.conflictClusters
      : wtFallbackClusters(conflicts || []);
    var orphans = wtOrphans();
    var codexHist = wtCodexHistory();
    var radarAlerts = (_wtRadarCache.items || []).filter(function (it) {
      return it && (it.conflict || (it.escape && it.escape.length) || (it.peerConflicts && it.peerConflicts.length));
    });
    var peerList = _wtRadarCache.peerConflicts || [];
    function applyConflictHtml(html) {
      var targets = [box];
      document.querySelectorAll('[data-wt-conflict-mirror]').forEach(function (mirror) {
        if (mirror !== box) targets.push(mirror);
      });
      targets.forEach(function (el) {
        var prevLst = el.querySelector('.wt-orphan-list');
        var prevTop = prevLst ? prevLst.scrollTop : 0;
        var prevGcLst = el.querySelector('.wt-gc-items');
        var prevGcTop = prevGcLst ? prevGcLst.scrollTop : 0;
        var prevSkip = el.querySelector('.wt-gc-skipped');
        if (prevSkip) _wtGcSkippedOpen = !!prevSkip.open;
        el.innerHTML = html;
        if (prevTop > 0) {
          var nextLst = el.querySelector('.wt-orphan-list');
          if (nextLst) nextLst.scrollTop = prevTop;
        }
        if (prevGcTop > 0) {
          var nextGcLst = el.querySelector('.wt-gc-items');
          if (nextGcLst) nextGcLst.scrollTop = prevGcTop;
        }
        var nextSkip = el.querySelector('.wt-gc-skipped');
        if (nextSkip) nextSkip.open = !!_wtGcSkippedOpen;
      });
    }
    if (!clusters.length && !orphans.length && !codexHist.length && !radarAlerts.length && !peerList.length) {
      applyConflictHtml('');
      return;
    }
    var isOp = typeof state !== 'undefined' && state.role === 'operator';
    var live = clusters.filter(function (c) { return c.relation !== 'merge_watch'; });
    var watch = clusters.filter(function (c) { return c.relation === 'merge_watch'; });
    var parts = [];
    var asOf = (boardData && boardData.asOf) ? String(boardData.asOf).slice(11, 19) : '';
    if (live.length) {
      var thr = Number((live[0] && live[0].threshold) || 3);
      parts.push(
        '<div class="cf-live">' +
          '<div class="cf-head"><b>' + esc(wtText('主仓实时重叠告警（' + live.length + ' 组）', 'Live Repo Overlap Alerts (' + live.length + ')')) +
          (usingFallback ? ' <span class="chip warn">' + esc(wtText('降级聚合', 'Fallback')) + '</span>' : '') + '</b>' +
          '<span class="cf-sub">' + esc(wtText('同目录 ≥' + thr + ' 并发或同文件写冲突将自动隔离 Worktree', 'Auto-isolates at ≥' + thr + ' dir concurrency or same-file')) +
          (asOf ? ' · ' + esc(asOf) : '') + '</span></div>' +
          wtRenderClusterList(live, isOp) +
        '</div>'
      );
    }
    if (radarAlerts.length || peerList.length) {
      var rRows = radarAlerts.slice(0, 4).map(function (it) {
        var notes = [];
        if (it.conflict) notes.push(wtText('主干冲突: ', 'Main conflict: ') + (it.files || []).slice(0, 3).join(', '));
        if (it.peerConflicts && it.peerConflicts.length) notes.push(wtText('并行交叉冲突: ', 'Peer conflict: ') + it.peerConflicts.map(function (p) { return '#' + p.peerTaskId; }).join(', '));
        if (it.escape && it.escape.length) notes.push(wtText('越界写主仓: ', 'Main escape: ') + it.escape.slice(0, 3).join(', '));
        return '<div class="cf-row"><div class="cf-row-main"><span class="chip warn">#' + Number(it.taskId || 0) + '</span><span>' + esc(notes.join(' · ')) + '</span></div>' +
          '<div class="wt-actions"><button type="button" class="btn sm" data-cf-select-task="' + Number(it.taskId || 0) + '">' + esc(wtText('查看', 'Inspect')) + '</button></div></div>';
      }).join('');
      parts.push(
        '<div class="cf-radar">' +
          '<div class="cf-head"><b>📡 ' + esc(wtText('后台冲突雷达预警（' + radarAlerts.length + ' 项）', 'Background Conflict Radar (' + radarAlerts.length + ')')) + '</b>' +
          (isOp ? '<span class="wt-actions"><button type="button" class="btn sm" data-wt-radar-scan>' + esc(wtText('立即扫描', 'Scan Now')) + '</button><button type="button" class="btn sm" data-wt-snapshots-open>' + esc(wtText('快照恢复', 'Snapshots')) + '</button></span>' : '') +
          '</div>' + rRows +
        '</div>'
      );
    }
    if (watch.length) {
      var watchOpenAttr = window._cfWatchOpen ? ' open' : '';
      parts.push(
        '<details class="cf-watch" id="cf-watch-details"' + watchOpenAttr + '>' +
          '<summary><span>🌿 ' + esc(wtText('已隔离 Worktree 合入关注（' + watch.length + ' 组）· 物理隔离互不踩踏', 'Isolated Worktree Merge Watch (' + watch.length + ') · Zero live collision')) + '</span></summary>' +
          '<div class="cf-watch-list">' + wtRenderClusterList(watch, false) + '</div>' +
        '</details>'
      );
    }
    if (orphans.length || codexHist.length) {
      var selId = typeof state !== 'undefined' && Number(state.selectedTaskId || 0);
      var visibleOrphans = orphans.filter(function (w) {
        return _wtIgnoredOrphans.indexOf(wtNormPath(w.path)) < 0;
      });
      var ignoredCount = orphans.length - visibleOrphans.length;
      if (!orphans.length && !_wtShowCodexHistory) {
        parts.push(
          '<button type="button" class="wt-orphan-collapsed is-muted" data-wt-codex-toggle aria-expanded="false">' +
            '<span class="wt-meta"><span>' + esc(wtText('Codex 客户端历史 Worktree（' + codexHist.length + ' 项 · 已自动忽略，不打扰任务）', 'Codex history worktrees (' + codexHist.length + ' · auto-ignored)')) + '</span></span>' +
            '<span class="wt-orphan-sub">' + esc(wtText('查看 / 清理 ▸', 'Inspect ▸')) + '</span>' +
          '</button>'
        );
      } else if (_wtOrphansHidden) {
        parts.push(
          '<div class="wt-orphan-collapsed">' +
            '<button type="button" style="border:0;background:transparent;color:inherit;font:inherit;padding:0;cursor:pointer;display:flex;align-items:center;gap:6px;flex-wrap:wrap" data-wt-orphan-toggle="show" aria-expanded="false">' +
              '<b>' + esc(wtText('发现游离 Worktree（外部 CLI / 未认领）', 'Unlinked / External Worktrees Detected')) + '</b>' +
              '<span class="chip warn">' + orphans.length + '</span>' +
              '<span class="wt-orphan-sub">' + esc(wtText('已暂不显示', 'Hidden for now')) + '</span>' +
              '<span class="wt-orphan-sub">' + esc(wtText('点击展开 ▸', 'Click to show ▸')) + '</span>' +
            '</button>' +
            (ignoredCount > 0 ? '<button type="button" class="btn sm" data-wt-orphan-restore-all>' + esc(wtText('恢复已忽略 (' + ignoredCount + ')', 'Restore ignored (' + ignoredCount + ')')) + '</button>' : '') +
          '</div>'
        );
      } else if (!visibleOrphans.length && !_wtShowCodexHistory) {
        parts.push(
          '<div class="wt-orphan-collapsed">' +
            '<span class="wt-meta"><b>' + esc(wtText('游离 Worktree', 'Orphan Worktrees')) + '</b>' +
              '<span class="chip">' + ignoredCount + '</span>' +
              '<span class="wt-orphan-sub">' + esc(wtText('全部 ' + ignoredCount + ' 项已逐条忽略', 'All ' + ignoredCount + ' item(s) ignored')) + '</span></span>' +
            '<span class="wt-actions">' +
              (codexHist.length > 0 ? '<button type="button" class="btn sm" data-wt-codex-toggle>' + esc(wtText('含 Codex 历史 (' + codexHist.length + ')', 'Codex (' + codexHist.length + ')')) + '</button>' : '') +
              '<button type="button" class="btn sm" data-wt-orphan-restore-all>' + esc(wtText('恢复已忽略 (' + ignoredCount + ')', 'Restore ignored (' + ignoredCount + ')')) + '</button>' +
            '</span>' +
          '</div>'
        );
      } else {
        var displayPool = _wtShowCodexHistory ? visibleOrphans.concat(codexHist) : visibleOrphans;
        var shownOrphans = _wtOrphansExpandedAll ? displayPool : displayPool.slice(0, 4);
        var gcPreviewHtml = '';
        if (_wtGcPreview) {
          var pItems = Array.isArray(_wtGcPreview.planned) ? _wtGcPreview.planned : [];
          var pMode = _wtGcPreview.mode === 'deep' ? 'deep' : 'safe';
          var pSelected = _wtGcPreview.selected || {};
          var selCount = pItems.filter(function (it) { return pSelected[wtNormPath(it.path)] !== false; }).length;
          var pSkipped = Array.isArray(_wtGcPreview.skipped) ? _wtGcPreview.skipped : [];
          var deepHint = (pMode === 'safe' && Number(_wtGcPreview.deepCount || 0) > 0)
            ? '<span class="chip blue">' + esc(wtText('深度模式另含 ' + _wtGcPreview.deepCount + ' 项', _wtGcPreview.deepCount + ' more in Deep')) + '</span>'
            : '';
          var itemsHtml = pItems.length
            ? '<div class="wt-gc-items">' + pItems.map(function (it) {
                var nk = wtNormPath(it.path);
                var chk = pSelected[nk] !== false ? ' checked' : '';
                var tags = [];
                if (it.locked) tags.push('🔒 ' + esc(it.lockReason || 'locked'));
                if (it.dirtyCount) tags.push(esc(wtText('未提交 ', 'Dirty ') + it.dirtyCount));
                if (it.willSnapshot) tags.push(esc(wtText('快照', 'Snapshot')));
                if (it.willArchive) tags.push(esc(wtText('归档', 'Archive')));
                return '<label class="wt-gc-item">' +
                  '<input type="checkbox" data-wt-gc-check="' + esc(it.path) + '"' + chk + '>' +
                  '<span class="wt-gc-item-body">' +
                    '<span><span class="mono">' + esc(it.name || it.path) + '</span>' + (tags.length ? ' <span class="cf-sub">(' + tags.join(' · ') + ')</span>' : '') + '</span>' +
                    '<span class="cf-sub">' + esc(wtText(it.reason || '', it.reasonEn || it.reason || '')) + '</span>' +
                  '</span>' +
                '</label>';
              }).join('') + '</div>'
            : '<div class="wt-orphan-sub">' + esc(wtText('当前模式下无可回收项，可切换「深度清理」或查看下方保护原因。', 'No items in this mode. Switch to Deep or inspect protected reasons below.')) + '</div>';
          var skipHtml = pSkipped.length
            ? '<details class="wt-gc-skipped"' + (_wtGcSkippedOpen ? ' open' : '') + '><summary>' + esc(wtText('已保护 / 跳过项 (' + pSkipped.length + ')', 'Protected / Skipped (' + pSkipped.length + ')')) + '</summary>' +
                '<div style="margin-top:4px;display:flex;flex-direction:column;gap:2px">' +
                pSkipped.slice(0, 12).map(function (sk) {
                  return '<div><span class="mono">' + esc(sk.name || sk.path || '') + '</span> — ' + esc(sk.reasonLabel || sk.reason || '') + '</div>';
                }).join('') +
                '</div></details>'
            : '';
          gcPreviewHtml =
            '<div class="wt-gc-preview">' +
              '<div class="wt-orphan-head">' +
                '<div class="wt-meta"><b>' + esc(wtText('智能清理诊断预检', 'Smart Heal Preview')) + '</b>' +
                  (typeof _wtGcPreview.healthScore === 'number' ? '<span class="chip">' + esc(wtText('健康度 ', 'Health ') + _wtGcPreview.healthScore) + '</span>' : '') +
                  deepHint +
                '</div>' +
                '<span class="wt-actions">' +
                  '<button type="button" class="btn sm' + (pMode === 'safe' ? ' primary' : '') + '" data-wt-gc-mode="safe">' + esc(wtText('安全自愈', 'Safe')) + '</button>' +
                  '<button type="button" class="btn sm' + (pMode === 'deep' ? ' primary' : '') + '" data-wt-gc-mode="deep">' + esc(wtText('深度清理', 'Deep')) + '</button>' +
                  (selCount > 0 ? '<button type="button" class="btn sm primary" data-wt-orphan-gc-confirm>' + esc(wtText('确认清理 ' + selCount + ' 项', 'Confirm Clean (' + selCount + ')')) + '</button>' : '') +
                  '<button type="button" class="btn sm" data-wt-orphan-gc-cancel>' + esc(wtText('取消', 'Cancel')) + '</button>' +
                '</span>' +
              '</div>' +
              itemsHtml +
              skipHtml +
            '</div>';
        }
        parts.push(
          '<div class="wt-orphan">' +
            '<div class="wt-orphan-head">' +
              '<div class="wt-meta"><b>' + esc(wtText('发现游离 Worktree（外部 CLI / 未认领）', 'Unlinked / External Worktrees Detected')) + '</b><span class="chip warn">' + displayPool.length + '</span>' +
              (ignoredCount > 0 ? '<button type="button" class="btn sm" data-wt-orphan-restore-all>' + esc(wtText('恢复已忽略 (' + ignoredCount + ')', 'Restore ignored (' + ignoredCount + ')')) + '</button>' : '') +
              (codexHist.length > 0 ? '<button type="button" class="btn sm" data-wt-codex-toggle>' + esc(_wtShowCodexHistory ? wtText('隐藏 Codex 历史 (' + codexHist.length + ')', 'Hide Codex (' + codexHist.length + ')') : wtText('含 Codex 历史 (' + codexHist.length + ')', 'Codex (' + codexHist.length + ')')) + '</button>' : '') +
              '</div>' +
              '<div class="wt-actions">' +
                (isOp ? '<button type="button" class="btn sm" data-wt-rescan title="' + esc(wtText('绕过缓存实时重扫 Git Worktree 与目录状态', 'Rescan git worktrees live')) + '">' + esc(wtText('重新扫描', 'Rescan')) + '</button>' : '') +
                (isOp ? '<button type="button" class="btn sm" data-wt-snapshots-open title="' + esc(wtText('查看并恢复不可变 Git Worktree 快照', 'Browse & restore immutable snapshots')) + '">' + esc(wtText('快照恢复', 'Snapshots')) + '</button>' : '') +
                (isOp && (orphans.length > 0 || codexHist.some(function (w) { return !w.exists || w.prunable; })) ? '<button type="button" class="btn sm primary" data-wt-orphan-gc title="' + esc(wtText('先诊断预检可安全自愈与深度清理的 Worktree 清单，确认后再清理', 'Diagnose & preview reclaimable worktrees before cleaning')) + '">' + esc(wtText('智能清理', 'Auto Clean')) + '</button>' : '') +
                (displayPool.length > 4 ? '<button type="button" class="btn sm" data-wt-orphan-expand-all>' + esc(_wtOrphansExpandedAll ? wtText('收起', 'Show less') : wtText('展开全部 (' + displayPool.length + ')', 'Show all (' + displayPool.length + ')')) + '</button>' : '') +
                (orphans.length > 0 ? '<button type="button" class="btn sm" data-wt-orphan-toggle="hide" title="' + esc(wtText('暂不显示此提示，可随时点击再次展示', 'Hide for now; click to show again')) + '">' + esc(wtText('暂不显示', 'Hide')) + '</button>' : '') +
              '</div>' +
            '</div>' +
            gcPreviewHtml +
            '<div class="wt-orphan-list' + (_wtOrphansExpandedAll ? ' is-expanded' : '') + '">' +
            (shownOrphans.length ? shownOrphans.map(function (w) {
              var idleTxt = wtFormatIdle(w.idleSec);
              return '<div class="wt-orphan-row">' +
                '<span class="wt-orphan-info"><span class="mono">' + esc(w.name || w.path) + (w.branch ? ' · ' + esc(w.branch) : '') +
                (w.dirtyCount ? ' (' + esc(wtText('未提交 ', 'Dirty ')) + w.dirtyCount + ')' : '') +
                (idleTxt ? ' · ' + esc(wtText('空闲 ' + idleTxt, 'Idle ' + idleTxt)) : '') +
                '</span>' + wtAutoActionBadge(w) + '</span>' +
                '<span class="wt-actions">' +
                  '<button type="button" class="btn sm" data-wt-diff-path="' + esc(w.path) + '">' + esc(wtText('查看 Diff', 'Diff')) + '</button>' +
                  (isOp ? (selId
                    ? '<button type="button" class="btn sm primary" data-wt-adopt="' + selId + '" data-wt-path="' + esc(w.path) + '">' + esc(wtText('绑定到 #' + selId, 'Adopt #' + selId)) + '</button>'
                    : '<button type="button" class="btn sm" disabled title="' + esc(wtText('请先在下方任务列表选中一个任务', 'Select a task below first')) + '">' + esc(wtText('绑定任务', 'Adopt')) + '</button>') : '') +
                  (!wtIsCodexHistory(w) ? '<button type="button" class="btn sm" data-wt-orphan-ignore="' + esc(w.path) + '" title="' + esc(wtText('忽略此项不再提示', 'Ignore this worktree')) + '">' + esc(wtText('忽略此项', 'Ignore')) + '</button>' : '') +
                  (isOp ? '<button type="button" class="btn sm red" data-wt-orphan-delete="' + esc(w.path) + '" title="' + esc(wtText('安全删除此 Worktree（删除前自动生成不可变 Git 快照）', 'Safely delete this worktree (auto-snapshot first)')) + '">' + esc(wtText('删除', 'Delete')) + '</button>' : '') +
                '</span></div>';
            }).join('') : '<div class="wt-orphan-sub">' + esc(wtText('当前所有游离项均已忽略，可点击上方“恢复已忽略”重新查看。', 'All items ignored. Click Restore ignored above to view.')) + '</div>') +
            '</div>' +
          '</div>'
        );
      }
    }
    applyConflictHtml('<div class="cf-wrap">' + parts.join('') + '</div>');
    var det = document.getElementById('cf-watch-details');
    if (det) {
      det.addEventListener('toggle', function () { window._cfWatchOpen = !!det.open; });
    }
  };

  document.addEventListener('click', function (ev) {
    var t = ev.target && ev.target.closest ? ev.target.closest('[data-cf-select-task]') : null;
    if (!t) return;
    var tid = Number(t.getAttribute('data-cf-select-task') || 0);
    if (tid > 0 && typeof selectTask === 'function') {
      selectTask(tid);
      if (typeof switchView === 'function' && typeof state !== 'undefined' && state.view !== 'tasks') {
        switchView('tasks');
      }
    }
  });

  document.addEventListener('click', function (ev) {
    var target = ev.target;
    if (!target || !target.closest) return;

    var orphanToggle = target.closest('[data-wt-orphan-toggle]');
    if (orphanToggle) {
      var mode = orphanToggle.getAttribute('data-wt-orphan-toggle');
      wtSetOrphansHidden(mode === 'hide');
      window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
      return;
    }

    var orphanIgnore = target.closest('[data-wt-orphan-ignore]');
    if (orphanIgnore) {
      wtSetOrphanIgnored(orphanIgnore.getAttribute('data-wt-orphan-ignore'), true);
      window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
      return;
    }

    var orphanRestoreAll = target.closest('[data-wt-orphan-restore-all]');
    if (orphanRestoreAll) {
      wtRestoreAllOrphans();
      window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
      return;
    }

    var orphanExpandAll = target.closest('[data-wt-orphan-expand-all]');
    if (orphanExpandAll) {
      _wtOrphansExpandedAll = !_wtOrphansExpandedAll;
      window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
      return;
    }

    var codexToggle = target.closest('[data-wt-codex-toggle]');
    if (codexToggle) {
      _wtShowCodexHistory = !_wtShowCodexHistory;
      window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
      return;
    }

    function runGcPreview(btn, mode) {
      _wtGcMode = mode === 'deep' ? 'deep' : 'safe';
      var doneGc = wtBusy(btn, wtText('诊断预检中…', 'Diagnosing…'));
      postBoard('worktrees/gc', { dryRun: true, mode: _wtGcMode, agent: operator() }, 60000).then(function (res) {
        doneGc();
        var b = res.body || {};
        if (res.ok && b.ok) {
          if (Array.isArray(b.worktrees) && typeof state !== 'undefined' && state.harnesses) {
            state.harnesses.worktrees = b.worktrees;
          }
          var planned = Array.isArray(b.planned) ? b.planned : [];
          var selMap = {};
          planned.forEach(function (it) { selMap[wtNormPath(it.path)] = true; });
          _wtGcPreview = {
            mode: _wtGcMode,
            planned: planned,
            selected: selMap,
            skipped: Array.isArray(b.skipped) ? b.skipped : [],
            healthScore: typeof b.healthScore === 'number' ? b.healthScore : null,
            deepCount: Array.isArray(b.deepCandidates) ? b.deepCandidates.length : 0,
            archivedCount: Array.isArray(b.archivedPatches) ? b.archivedPatches.length : 0,
            ts: Date.now()
          };
          window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneGc();
        logOp(wtText('智能清理预检失败：', 'Preview failed: ') + String(err && err.message || err), true);
      });
    }

    var rescanBtn = target.closest('[data-wt-rescan]');
    if (rescanBtn) {
      var doneScan = wtBusy(rescanBtn, wtText('扫描中…', 'Scanning…'));
      wtGet('/_board/api/worktrees?refresh=1').then(function (res) {
        doneScan();
        var b = res.body || {};
        if (res.ok && b.ok && Array.isArray(b.items)) {
          if (typeof state !== 'undefined' && state.harnesses) state.harnesses.worktrees = b.items;
          window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
          logOp(wtText('Worktree 实时扫描完成（共 ' + b.items.length + ' 项）', 'Worktrees rescanned (' + b.items.length + ')'));
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneScan();
        logOp(wtText('扫描失败：', 'Rescan failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var gcModeBtn = target.closest('[data-wt-gc-mode]');
    if (gcModeBtn) {
      runGcPreview(gcModeBtn, gcModeBtn.getAttribute('data-wt-gc-mode') || 'safe');
      return;
    }

    var orphanGcBtn = target.closest('[data-wt-orphan-gc]');
    if (orphanGcBtn) {
      runGcPreview(orphanGcBtn, _wtGcMode || 'safe');
      return;
    }

    var orphanGcCancel = target.closest('[data-wt-orphan-gc-cancel]');
    if (orphanGcCancel) {
      _wtGcPreview = null;
      window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
      return;
    }

    var orphanGcConfirm = target.closest('[data-wt-orphan-gc-confirm]');
    if (orphanGcConfirm) {
      if (!_wtGcPreview || (Date.now() - Number(_wtGcPreview.ts || 0)) > 120000) {
        _wtGcPreview = null;
        window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
        logOp(wtText('预检结果已过期，请重新点击“智能清理”预检', 'Preview expired, please preview again'), true);
        return;
      }
      var selPaths = (_wtGcPreview.planned || []).filter(function (it) {
        return !_wtGcPreview.selected || _wtGcPreview.selected[wtNormPath(it.path)] !== false;
      }).map(function (it) { return it.path; });
      if (!selPaths.length) {
        logOp(wtText('请至少勾选一项待清理 Worktree', 'Select at least one worktree'), true);
        return;
      }
      var runMode = _wtGcPreview.mode || 'safe';
      var doneGcRun = wtBusy(orphanGcConfirm, wtText('清理中…', 'Cleaning…'));
      postBoard('worktrees/gc', { dryRun: false, mode: runMode, paths: selPaths, agent: operator() }, 120000).then(function (res) {
        doneGcRun();
        _wtGcPreview = null;
        var b = res.body || {};
        if (res.ok && b.ok) {
          if (Array.isArray(b.worktrees) && typeof state !== 'undefined' && state.harnesses) {
            state.harnesses.worktrees = b.worktrees;
          }
          var og = b.orphanGc || {};
          var rmCnt = Array.isArray(b.removed) ? b.removed.length : (Array.isArray(og.removed) ? og.removed.length : 0);
          var unlCnt = Array.isArray(b.unlocked) ? b.unlocked.length : 0;
          var prnCnt = Array.isArray(b.prunedGhosts) ? b.prunedGhosts.length : 0;
          var archCnt = Array.isArray(b.archivedPatches) ? b.archivedPatches.length : (Array.isArray(og.archivedPatches) ? og.archivedPatches.length : 0);
          var errCnt = Array.isArray(b.errors) ? b.errors.length : 0;
          logOp(wtText(
            '智能自愈已清理 ' + rmCnt + ' 项（解锁 ' + unlCnt + ' · 修剪幽灵 ' + prnCnt + ' · 归档补丁 ' + archCnt + ' 份' + (errCnt ? ' · 失败 ' + errCnt + ' 项' : '') + '）',
            'Healed ' + rmCnt + ' worktrees (unlocked ' + unlCnt + ', pruned ' + prnCnt + ', archived ' + archCnt + (errCnt ? ', failed ' + errCnt : '') + ')'
          ), errCnt > 0 && rmCnt === 0);
          window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
          refreshCore(true);
        } else {
          window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneGcRun();
        _wtGcPreview = null;
        window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
        logOp(wtText('智能清理失败：', 'Auto-clean failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var orphanDelBtn = target.closest('[data-wt-orphan-delete]');
    if (orphanDelBtn) {
      var delPath = orphanDelBtn.getAttribute('data-wt-orphan-delete') || '';
      if (!wtArmButton(orphanDelBtn, wtText('确认删除?', 'Confirm?'))) return;
      var delNorm = wtNormPath(delPath);
      var delRow = wtWorktrees().filter(function (w) { return wtNormPath(w.path) === delNorm; })[0] || null;
      var allowFallbackDel = !!(delRow && (delRow.ephemeral || delRow.source === 'temp' || delRow.unregistered || delRow.prunable || (delRow.locked && delRow.lockReason === 'initializing')));
      var forceUnlockDel = !!(delRow && delRow.locked && delRow.lockReason === 'initializing');
      var doneDel = wtBusy(orphanDelBtn, wtText('删除中…', 'Deleting…'));
      postBoard('worktrees/remove', { path: delPath, force: true, deleteBranch: true, unlock: true, forceUnlock: forceUnlockDel, allowSnapshotFallback: allowFallbackDel, agent: operator() }, 60000).then(function (res) {
        doneDel();
        var b = res.body || {};
        if (res.ok && b.ok) {
          var normDel = wtNormPath(delPath);
          if (typeof state !== 'undefined' && state.harnesses) {
            if (Array.isArray(b.worktrees)) state.harnesses.worktrees = b.worktrees;
            else if (Array.isArray(state.harnesses.worktrees)) {
              state.harnesses.worktrees = state.harnesses.worktrees.filter(function (w) { return wtNormPath(w.path) !== normDel; });
            }
          }
          logOp(wtText('已安全删除 Worktree' + (b.snapshotRef ? '（已生成快照）' : ''), 'Worktree removed' + (b.snapshotRef ? ' (snapshot saved)' : '')));
          window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
          refreshCore(true);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneDel();
        logOp(wtText('删除失败：', 'Delete failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var createBtn = target.closest('[data-wt-create]');
    if (createBtn) {
      var tid = Number(createBtn.getAttribute('data-wt-create') || 0);
      if (tid && _wtInflightByTask[String(tid)]) {
        logOp(wtText('任务 #' + tid + ' 正在执行 Worktree 操作，请等待完成', 'Task #' + tid + ' has an operation in progress'), true);
        return;
      }
      var doneCreate = wtBusy(createBtn, wtText('创建中…', 'Creating…'), tid);
      postBoard('worktrees/create', { taskId: tid, agent: operator() }, 60000).then(function (res) {
        doneCreate();
        var b = res.body || {};
        if (res.ok && b.ok) {
          logOp(wtText('已为任务 #' + tid + ' 创建独立 Worktree', 'Created isolated worktree for #' + tid));
          refreshCore(true);
          selectTask(tid);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneCreate();
        logOp(wtText('创建失败（网络或服务异常）：', 'Create failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var adoptBtn = target.closest('[data-wt-adopt]');
    if (adoptBtn) {
      var tid2 = Number(adoptBtn.getAttribute('data-wt-adopt') || 0);
      var wtPath = adoptBtn.getAttribute('data-wt-path') || '';
      if (tid2 && _wtInflightByTask[String(tid2)]) {
        logOp(wtText('任务 #' + tid2 + ' 正在执行 Worktree 操作，请等待完成', 'Task #' + tid2 + ' has an operation in progress'), true);
        return;
      }
      var doneAdopt = wtBusy(adoptBtn, wtText('绑定中…', 'Adopting…'), tid2);
      postBoard('worktrees/adopt', { taskId: tid2, path: wtPath, agent: operator() }, 30000).then(function (res) {
        doneAdopt();
        var b = res.body || {};
        if (res.ok && b.ok) {
          logOp(wtText('已将外部 Worktree 绑定到 #' + tid2, 'Adopted worktree into #' + tid2));
          refreshCore(true);
          selectTask(tid2);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneAdopt();
        logOp(wtText('绑定失败：', 'Adopt failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var diffBtn = target.closest('[data-wt-diff], [data-wt-diff-path]');
    if (diffBtn) {
      var dTid = diffBtn.getAttribute('data-wt-diff');
      var dPath = diffBtn.getAttribute('data-wt-diff-path');
      var diffKey = dPath ? ('p:' + dPath) : ('t:' + (dTid || ''));
      if (_wtInflightDiff[diffKey]) return;
      _wtInflightDiff[diffKey] = true;
      var q = dPath ? ('path=' + encodeURIComponent(dPath)) : ('taskId=' + encodeURIComponent(dTid || ''));
      var doneDiff = wtBusy(diffBtn, wtText('读取中…', 'Loading…'));
      wtGet('/_board/api/worktrees/diff?' + q).then(function (res) {
        delete _wtInflightDiff[diffKey];
        doneDiff();
        var b = res.body || {};
        if (res.ok && b.ok) {
          if (typeof window.ahOpenDiffReviewModal === 'function') window.ahOpenDiffReviewModal(b, Number(dTid || 0));
          else wtShowDiffModal(b);
        } else logOp(b.error || ('HTTP ' + res.status), true);
      }).catch(function (err) {
        delete _wtInflightDiff[diffKey];
        doneDiff();
        logOp(wtText('读取 Diff 失败：', 'Diff failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var forkBtn = target.closest('[data-wt-fork]');
    if (forkBtn) {
      var fTid = Number(forkBtn.getAttribute('data-wt-fork') || 0);
      if (fTid && _wtInflightByTask[String(fTid)]) {
        logOp(wtText('任务 #' + fTid + ' 正在执行 Worktree 操作，请等待完成', 'Task #' + fTid + ' has an operation in progress'), true);
        return;
      }
      var doneFork = wtBusy(forkBtn, wtText('分叉中…', 'Forking…'), fTid);
      postBoard('worktrees/fork-conflict', { taskId: fTid, agent: operator() }, 60000).then(function (res) {
        doneFork();
        var b = res.body || {};
        if (res.ok && b.ok) {
          logOp(wtText('冲突已自动分叉至隔离 Worktree #' + fTid, 'Forked conflict to isolated worktree for #' + fTid));
          refreshCore(true);
          selectTask(fTid);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneFork();
        logOp(wtText('分叉失败：', 'Fork failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var chkBtn = target.closest('[data-wt-check], [data-wt-integrate], [data-wt-integrate-clean]');
    if (chkBtn) {
      var isDry = chkBtn.hasAttribute('data-wt-check');
      var isClean = chkBtn.hasAttribute('data-wt-integrate-clean');
      if (isClean && !wtArmButton(chkBtn, wtText('确认集成并删目录?', 'Confirm & Delete?'))) return;
      var iTid = Number(chkBtn.getAttribute(isDry ? 'data-wt-check' : (isClean ? 'data-wt-integrate-clean' : 'data-wt-integrate')) || 0);
      if (iTid && _wtInflightByTask[String(iTid)]) {
        logOp(wtText('任务 #' + iTid + ' 正在执行 Worktree 操作，请等待完成', 'Task #' + iTid + ' has an operation in progress'), true);
        return;
      }
      var doneInt = wtBusy(chkBtn, isDry ? wtText('预检中…', 'Checking…') : wtText('集成中…', 'Integrating…'), iTid);
      postBoard('worktrees/integrate', { taskId: iTid, mode: 'auto', dryRun: isDry, cleanup: isClean, agent: operator() }, 300000).then(function (res) {
        doneInt();
        var b = res.body || {};
        if (res.ok && b.ok) {
          if (b.noop) logOp(wtText('Worktree 无待集成改动', 'No pending changes in worktree'));
          else if (isDry) logOp(wtText('冲突预检通过：无冲突（补丁 ' + (b.patchBytes || 0) + ' B）', 'Conflict pre-check passed (' + (b.patchBytes || 0) + ' B)'));
          else logOp(wtText('已安全集成回主仓' + (b.cleanedUp ? '并清理 Worktree' : ''), 'Integrated into main repo' + (b.cleanedUp ? ' & cleaned up' : '')));
          refreshCore(true);
          if (state.selectedTaskId) selectTask(state.selectedTaskId);
        } else {
          logOp((b.error || ('HTTP ' + res.status)) + (b.conflictDetails ? ': ' + String(b.conflictDetails).slice(0, 240) : ''), true);
        }
      }).catch(function (err) {
        doneInt();
        logOp(wtText('集成请求异常（请勿重复点击，先刷新确认状态）：', 'Integrate error: ') + String(err && err.message || err), true);
      });
      return;
    }

    var radarScanBtn = target.closest('[data-wt-radar-scan]');
    if (radarScanBtn) {
      var doneRad = wtBusy(radarScanBtn, wtText('扫描中…', 'Scanning…'));
      postBoard('worktrees/radar/scan', { agent: operator() }, 60000).then(function (res) {
        doneRad();
        var b = res.body || {};
        if (res.ok && b.ok) {
          _wtRadarCache.ts = Date.now();
          _wtRadarCache.items = Array.isArray(b.items) ? b.items : [];
          _wtRadarCache.peerConflicts = Array.isArray(b.peerConflicts) ? b.peerConflicts : [];
          _wtRadarCache.hotPaths = Array.isArray(b.hotPaths) ? b.hotPaths : [];
          window.wtRenderConflicts(_wtLastConflicts, _wtLastBoardData);
          logOp(wtText('冲突雷达扫描完成（活跃 ' + _wtRadarCache.items.length + ' 项）', 'Radar scan finished (' + _wtRadarCache.items.length + ' active)'));
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneRad();
        logOp(wtText('雷达扫描失败：', 'Radar scan failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var snapsBtn = target.closest('[data-wt-snapshots-open]');
    if (snapsBtn) {
      var doneSnaps = wtBusy(snapsBtn, wtText('读取中…', 'Loading…'));
      wtGet('/_board/api/worktrees/snapshots').then(function (res) {
        doneSnaps();
        var b = res.body || {};
        if (res.ok && b.ok) wtShowSnapshotsModal(b.items || []);
        else logOp(b.error || ('HTTP ' + res.status), true);
      }).catch(function (err) {
        doneSnaps();
        logOp(wtText('读取快照失败：', 'Snapshots failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var restoreBtn = target.closest('[data-wt-restore-ref]');
    if (restoreBtn) {
      var rRef = restoreBtn.getAttribute('data-wt-restore-ref') || '';
      var rTid = Number(restoreBtn.getAttribute('data-wt-restore-tid') || 0);
      if (!rRef || !rTid) return;
      var doneRest = wtBusy(restoreBtn, wtText('恢复中…', 'Restoring…'), rTid);
      postBoard('worktrees/restore', { ref: rRef, taskId: rTid, agent: operator() }, 60000).then(function (res) {
        doneRest();
        var b = res.body || {};
        if (res.ok && b.ok) {
          var mr = $('modal-root');
          if (mr) mr.classList.remove('open');
          logOp(wtText('已从快照恢复 Worktree 并绑定到 #' + rTid, 'Restored snapshot to #' + rTid));
          refreshCore(true);
          selectTask(rTid);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneRest();
        logOp(wtText('恢复失败：', 'Restore failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var syncBtn = target.closest('[data-wt-sync]');
    if (syncBtn) {
      var sTid = Number(syncBtn.getAttribute('data-wt-sync') || 0);
      if (sTid && _wtInflightByTask[String(sTid)]) {
        logOp(wtText('任务 #' + sTid + ' 正在执行 Worktree 操作，请等待完成', 'Task #' + sTid + ' has an operation in progress'), true);
        return;
      }
      var doneSync = wtBusy(syncBtn, wtText('同步中…', 'Syncing…'), sTid);
      postBoard('worktrees/sync', { taskId: sTid, strategy: 'rebase', agent: operator() }, 120000).then(function (res) {
        doneSync();
        var b = res.body || {};
        if (res.ok && b.ok) {
          logOp(b.noop ? wtText('Worktree 已与主干同步', 'Already up to date with main') : wtText('已同步主干最新提交（落后 ' + (b.behindBefore || 0) + ' → 0）', 'Synced with main (' + (b.strategy || 'rebase') + ')'));
          wtRefreshRadar(true);
          refreshCore(true);
          if (state.selectedTaskId) selectTask(state.selectedTaskId);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneSync();
        logOp(wtText('同步失败：', 'Sync failed: ') + String(err && err.message || err), true);
      });
      return;
    }

    var remBtn = target.closest('[data-wt-remove]');
    if (remBtn) {
      var rTid = Number(remBtn.getAttribute('data-wt-remove') || 0);
      if (rTid && _wtInflightByTask[String(rTid)]) {
        logOp(wtText('任务 #' + rTid + ' 正在执行 Worktree 操作，请等待完成', 'Task #' + rTid + ' has an operation in progress'), true);
        return;
      }
      if (!wtArmButton(remBtn, wtText('确认清理?', 'Confirm?'))) return;
      var doneRem = wtBusy(remBtn, wtText('清理中…', 'Removing…'), rTid);
      postBoard('worktrees/remove', { taskId: rTid, force: true, deleteBranch: true, agent: operator() }, 60000).then(function (res) {
        doneRem();
        var b = res.body || {};
        if (res.ok && b.ok) {
          logOp(wtText('已清理 Worktree（已自动生成安全快照）', 'Worktree removed (snapshot saved)'));
          refreshCore(true);
          if (state.selectedTaskId) selectTask(state.selectedTaskId);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      }).catch(function (err) {
        doneRem();
        logOp(wtText('清理失败：', 'Remove failed: ') + String(err && err.message || err), true);
      });
    }
  });

  document.addEventListener('change', function (ev) {
    var target = ev.target;
    if (!target || !target.closest || !_wtGcPreview) return;
    var gcCheck = target.closest('input[data-wt-gc-check]');
    if (!gcCheck) return;
    var chkNorm = wtNormPath(gcCheck.getAttribute('data-wt-gc-check'));
    if (!chkNorm) return;
    _wtGcPreview.selected = _wtGcPreview.selected || {};
    _wtGcPreview.selected[chkNorm] = !!/** @type {HTMLInputElement} */ (gcCheck).checked;
    var pItems = Array.isArray(_wtGcPreview.planned) ? _wtGcPreview.planned : [];
    var selCount = pItems.filter(function (it) { return _wtGcPreview.selected[wtNormPath(it.path)] !== false; }).length;
    document.querySelectorAll('[data-wt-orphan-gc-confirm]').forEach(function (btn) {
      var bEl = /** @type {HTMLButtonElement} */ (btn);
      bEl.disabled = selCount <= 0;
      bEl.style.display = selCount <= 0 ? 'none' : '';
      bEl.textContent = wtText('确认清理 ' + selCount + ' 项', 'Confirm Clean (' + selCount + ')');
    });
  });
})();
