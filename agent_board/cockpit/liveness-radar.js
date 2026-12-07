/* Multi-Signal Agent Liveness Radar UI */
(function() {
  function _zh() {
    return typeof state !== 'undefined' && state && state.lang === 'zh';
  }
  function _txt(zh, en) {
    return _zh() ? zh : en;
  }
  function _tone(lv) {
    if (!lv) return 'lr-warn';
    var st = lv.state;
    if (st === 'editing' || st === 'executing' || st === 'active') return 'lr-ok';
    if (st === 'thinking' || st === 'reading') return 'lr-think';
    if (st === 'offline') return 'lr-dead';
    return 'lr-warn';
  }
  function _fmtAge(sec) {
    if (sec === null || sec === undefined || isNaN(Number(sec))) return _txt('未知', 'unknown');
    var s = Math.max(0, Math.round(Number(sec)));
    if (s < 5) return _txt('刚刚', 'just now');
    if (s < 60) return s + (_zh() ? 's 前' : 's ago');
    var m = Math.floor(s / 60);
    if (m < 60) return m + (_zh() ? 'm 前' : 'm ago');
    return Math.floor(m / 60) + 'h' + (m % 60) + (_zh() ? 'm 前' : 'm ago');
  }

  window.lrStatusChipHtml = function(task, defaultHtml) {
    if (!task || task.status !== 'active' || !task.liveness) return defaultHtml;
    var lv = task.liveness;
    var label = _zh() ? (lv.label || lv.state) : (lv.labelEn || lv.state);
    var tone = _tone(lv);
    var pulse = lv.working ? ' pulse' : '';
    var chip = '<span class="chip lr-chip ' + tone + '" title="' + esc((lv.headline || '') + ' · Φ=' + (lv.phi != null ? lv.phi : '?')) + '">' +
      '<i class="lr-dot' + pulse + '"></i>' + esc(label) + '</span>';
    var cleaned = defaultHtml;
    if (lv.working) {
      cleaned = cleaned.replace(/<span class="chip warn">[^<]*<\/span>/g, '');
    }
    return cleaned + chip;
  };

  window.lrTaskStripHtml = function(task) {
    if (!task || task.status !== 'active' || !task.liveness) return '';
    var lv = task.liveness;
    var tone = _tone(lv);
    var pulse = lv.working ? ' pulse' : '';
    var head = lv.headline || (_zh() ? lv.label : lv.labelEn) || '';
    var confTxt = (lv.evidenceLevel || '日志') + ' ' + num(lv.confidence || 0) + '%';
    return '<div class="lr-card-strip">' +
      '<span class="lr-chip ' + tone + '"><i class="lr-dot' + pulse + '"></i></span>' +
      '<span class="lr-headline" title="' + esc(head) + '">' + esc(head) + '</span>' +
      '<span class="lr-age">' + esc(_fmtAge(lv.lastSignalSec)) + '</span>' +
      '<span class="lr-conf" title="Liveness ' + num(lv.score) + '/100 · Φ=' + esc(lv.phi) + '">' + esc(confTxt) + '</span>' +
      '</div>';
  };

  window.lrWorkbenchHtml = function(task) {
    if (!task || task.status !== 'active' || !task.liveness) return '';
    var lv = task.liveness;
    var tone = _tone(lv);
    var pulse = lv.working ? ' pulse' : '';
    var score = Math.max(0, Math.min(100, num(lv.score)));
    var barCls = score < 30 ? ' dead' : (score < 65 ? ' warn' : '');
    var label = _zh() ? (lv.label || lv.state) : (lv.labelEn || lv.state);
    var channels = Array.isArray(lv.signals) ? lv.signals : [];
    var chHtml = channels.map(function(ch) {
      var cls = ch.status === 'live' ? ' live' : (ch.status === 'warm' ? ' warm' : (ch.status === 'offline' ? ' offline' : ''));
      var age = ch.ageSec != null ? _fmtAge(ch.ageSec) : '—';
      return '<div class="lr-ch-item' + cls + '">' +
        '<div class="lr-ch-top"><span>' + esc(ch.label || ch.channel) + '</span><span class="mono">' + esc(age) + '</span></div>' +
        '<div class="lr-ch-detail" title="' + esc(ch.detail || '') + '">' + esc(ch.detail || '—') + '</div>' +
      '</div>';
    }).join('');
    var actions = Array.isArray(lv.recentActions) ? lv.recentActions.slice(0, 5) : [];
    var tlHtml = actions.length ? ('<div class="lr-timeline">' + actions.map(function(a) {
      return '<div class="lr-tl-row"><span class="lr-tl-ts mono">' + esc(a.ts || '') + '</span><span>·</span><span>' + esc(a.label || '') + '</span></div>';
    }).join('') + '</div>') : '';

    return '<div class="lr-wb-panel">' +
      '<div class="lr-wb-head">' +
        '<div class="lr-wb-title">' +
          '<span class="chip lr-chip ' + tone + '"><i class="lr-dot' + pulse + '"></i>' + esc(label) + '</span>' +
          '<span>' + esc(lv.headline || '') + '</span>' +
        '</div>' +
        '<div class="lr-wb-metrics">' +
          '<span>' + esc(_txt('活跃度', 'Score')) + ' <b>' + score + '%</b></span>' +
          '<span class="lr-score-bar' + barCls + '"><i style="width:' + score + '%"></i></span>' +
          '<span class="mono">Φ=' + esc(lv.phi != null ? lv.phi : '0') + '</span>' +
          '<span class="chip">' + esc((lv.evidenceLevel || '日志') + ' ' + num(lv.confidence) + '%') + '</span>' +
          '<button type="button" class="btn sm" data-lr-probe="' + num(task.id) + '">' + esc(_txt('立即探测', 'Probe')) + '</button>' +
        '</div>' +
      '</div>' +
      (chHtml ? '<div class="lr-channels">' + chHtml + '</div>' : '') +
      tlHtml +
    '</div>';
  };

  window.lrHoverHtml = function(task) {
    if (!task || task.status !== 'active' || !task.liveness) return '';
    var lv = task.liveness;
    var label = _zh() ? (lv.label || lv.state) : (lv.labelEn || lv.state);
    return '<div class="lr-tip-row"><b>' + esc(label) + '</b> · ' + esc(lv.headline || '') +
      ' <span class="dim">(' + esc(_fmtAge(lv.lastSignalSec)) + ' · ' + num(lv.score) + '%)</span></div>';
  };

  function _applyDeltaToList(list, tid, lv, stale) {
    if (!Array.isArray(list)) return false;
    var changed = false;
    for (var i = 0; i < list.length; i++) {
      if (num(list[i] && list[i].id) === tid) {
        list[i].liveness = lv;
        list[i].stale = !!stale;
        changed = true;
      }
    }
    return changed;
  }

  window.__abOnLivenessDelta = function(payload) {
    if (!payload || !payload.taskId || !payload.liveness || typeof state === 'undefined' || !state) return;
    var tid = num(payload.taskId);
    var lv = payload.liveness;
    var stale = !!payload.stale;
    var touched = false;
    if (state.tasksPage && _applyDeltaToList(state.tasksPage.items, tid, lv, stale)) touched = true;
    if (state.board && _applyDeltaToList(state.board.tasks, tid, lv, stale)) touched = true;
    if (state.selectedDetail && state.selectedDetail.task && num(state.selectedDetail.task.id) === tid) {
      state.selectedDetail.task.liveness = Object.assign({}, state.selectedDetail.task.liveness || {}, lv);
      state.selectedDetail.task.stale = stale;
      if (typeof renderWorkbench === 'function') renderWorkbench();
    }
    if (touched && typeof renderTasks === 'function' && state.view === 'tasks') renderTasks();
  };

  document.addEventListener('click', function(ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('[data-lr-probe]') : null;
    if (!btn) return;
    var tid = num(btn.getAttribute('data-lr-probe'));
    if (!tid) return;
    btn.disabled = true;
    var hdrs = typeof headers === 'function' ? headers() : {};
    fetch('/_board/api/liveness?taskId=' + tid + '&force=1', { headers: hdrs })
      .then(function(r) { return r.json(); })
      .then(function(res) {
        if (res && res.ok && res.liveness) {
          window.__abOnLivenessDelta({ taskId: tid, liveness: res.liveness, stale: !res.liveness.working && (res.liveness.state === 'suspected' || res.liveness.state === 'offline') });
        }
      }).catch(function() {}).finally(function() { btn.disabled = false; });
  });
})();
