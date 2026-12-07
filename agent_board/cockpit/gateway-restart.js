/* AllHarness Gateway · Topbar One-Click Restart UI */
(function() {
'use strict';

var gwrState = {
  status: null,
  restarting: false,
  pollTimer: 0,
  modalOpen: false,
  escHandler: null
};

function langMode() {
  var l = document.documentElement.lang || '';
  try {
    var stored = localStorage.getItem('allharness.cockpit.lang') || localStorage.getItem('flow' + 'ops.cockpit.lang');
    if (stored === 'zh' || stored === 'en' || stored === 'both') return stored;
  } catch (e) {}
  return l.toLowerCase().indexOf('zh') === 0 ? 'zh' : 'en';
}

function txt(zh, en) {
  var m = langMode();
  if (m === 'both' && zh !== en) return zh + ' / ' + en;
  return (m === 'zh' || m === 'both') ? zh : en;
}

function escHtml(v) {
  return String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function authHeaders(extra) {
  var h = extra ? Object.assign({}, extra) : {};
  try {
    var tok = localStorage.getItem('allharness.cockpit.key') || localStorage.getItem('flow' + 'ops.cockpit.key') || '';
    if (tok) h['X-Maintenance-Key'] = tok;
  } catch (e) {}
  return h;
}

function operatorName() {
  try {
    return localStorage.getItem('allharness.cockpit.agent') || localStorage.getItem('flow' + 'ops.cockpit.agent') || 'gateway-operator';
  } catch (e) {
    return 'gateway-operator';
  }
}

function apiJson(url, opts) {
  var cfg = Object.assign({ credentials: 'same-origin' }, opts || {});
  cfg.headers = authHeaders(cfg.headers);
  return fetch(url, cfg).then(function(r) {
    return r.json().catch(function() { return {}; }).then(function(body) {
      return { ok: r.ok, status: r.status, body: body };
    });
  }).catch(function(err) {
    return { ok: false, status: 0, body: { error: String((err && err.message) || err || 'network error') } };
  });
}

function modeLabel(mode) {
  if (mode === 'supervisor') return txt('守护平滑重启', 'Supervisor Reload');
  if (mode === 'bootstrap') return txt('独立拉起重启', 'Detached Bootstrap');
  if (mode === 'tray') return txt('托盘热重启', 'Tray Hot Restart');
  if (mode === 'standalone') return txt('独立进程重启', 'Standalone Restart');
  return txt('受限模式', 'Unmanaged');
}

function fmtUptime(sec) {
  var s = Math.max(0, Math.floor(Number(sec) || 0));
  var d = Math.floor(s / 86400);
  var h = Math.floor((s % 86400) / 3600);
  var m = Math.floor((s % 3600) / 60);
  var r = s % 60;
  if (d > 0) return d + 'd ' + h + 'h';
  if (h > 0) return h + 'h ' + m + 'm';
  if (m > 0) return m + 'm ' + r + 's';
  return r + 's';
}

function isViewerRole(st) {
  if (st && st.role) return st.role !== 'operator';
  var badge = document.getElementById('nb-role');
  return !!(badge && badge.textContent && badge.textContent.trim().toUpperCase() === 'VIEW');
}

function applyButtonState(st) {
  var btn = document.getElementById('btn-restart-gateway');
  if (!btn) return;
  if (st) gwrState.status = st;
  var cur = gwrState.status;
  var lab = btn.querySelector('.gwr-btn-label');
  if (lab) lab.textContent = txt('重启网关', 'Restart');

  if (cur && isViewerRole(cur)) {
    btn.hidden = true;
    return;
  }
  btn.hidden = false;
  btn.classList.toggle('is-restarting', !!gwrState.restarting);

  if (gwrState.restarting) {
    btn.disabled = true;
    btn.title = txt('网关正在重启并等待健康恢复…', 'Gateway is restarting and waiting for health recovery…');
    return;
  }

  if (cur && !cur.canRestart) {
    btn.disabled = true;
    if (!cur.isLocal) {
      btn.title = txt('仅本机直连 operator 可重启网关', 'Gateway restart requires direct-local operator access');
    } else if (!cur.restartSupported) {
      btn.title = txt('当前运行模式暂不支持网页端一键重启', 'Restart is unavailable in current runtime mode');
    } else {
      btn.title = txt('当前会话无权重启网关', 'Insufficient permissions to restart gateway');
    }
    return;
  }

  btn.disabled = false;
  if (cur && cur.pid) {
    btn.title = txt(
      '一键重启网关 · PID ' + cur.pid + ' · ' + modeLabel(cur.mode),
      'One-click restart gateway · PID ' + cur.pid + ' · ' + modeLabel(cur.mode)
    );
  } else {
    btn.title = txt('一键重启网关', 'One-click restart gateway');
  }
}

function fetchGatewayStatus() {
  return apiJson('/_board/api/gateway/status', { method: 'GET' }).then(function(res) {
    if (res.ok && res.body && res.body.ok) {
      applyButtonState(res.body);
      return res.body;
    }
    return null;
  });
}

function closeRestartModal(forceClose) {
  if (gwrState.restarting && !forceClose) return;
  if (gwrState.pollTimer) {
    clearTimeout(gwrState.pollTimer);
    gwrState.pollTimer = 0;
  }
  if (gwrState.escHandler) {
    document.removeEventListener('keydown', gwrState.escHandler);
    gwrState.escHandler = null;
  }
  gwrState.modalOpen = false;
  var root = document.getElementById('modal-root');
  if (root) {
    root.classList.remove('open');
    root.innerHTML = '';
    root.onclick = null;
  }
}

function setStepState(stepIndex, stateName, text) {
  var el = document.getElementById('gwr-step-' + stepIndex);
  if (!el) return;
  el.className = 'gwr-step' + (stateName ? (' ' + stateName) : '');
  var span = el.querySelector('.gwr-step-text');
  if (span && text) span.textContent = text;
}

function showRestartFailure(msg, canRetryProbe) {
  gwrState.restarting = false;
  applyButtonState();
  var errEl = document.getElementById('gwr-err');
  if (errEl) errEl.textContent = msg;
  var foot = document.getElementById('gwr-actions');
  if (!foot) return;
  foot.innerHTML =
    (canRetryProbe ? '<button class="btn sm" type="button" id="gwr-retry-probe">' + escHtml(txt('重新探测', 'Probe again')) + '</button>' : '') +
    '<button class="btn sm" type="button" id="gwr-reload-now">' + escHtml(txt('刷新页面', 'Reload page')) + '</button>' +
    '<button class="btn sm" type="button" id="gwr-close-btn">' + escHtml(txt('关闭', 'Close')) + '</button>';
  var closeBtn = document.getElementById('gwr-close-btn');
  if (closeBtn) closeBtn.onclick = function() { closeRestartModal(true); };
  var reloadBtn = document.getElementById('gwr-reload-now');
  if (reloadBtn) reloadBtn.onclick = function() { location.reload(); };
  var retryBtn = document.getElementById('gwr-retry-probe');
  if (retryBtn) {
    retryBtn.onclick = function() {
      var st = gwrState.status || {};
      gwrState.restarting = true;
      applyButtonState();
      if (errEl) errEl.textContent = '';
      foot.innerHTML = '';
      pollHealthRecovery(st.pid, st.bootId, false);
    };
  }
}

function pollHealthRecovery(oldPid, oldBootId, initialSawDown) {
  var deadline = Date.now() + 25000;
  var sawDown = !!initialSawDown;

  function step() {
    if (!gwrState.modalOpen) return;
    if (Date.now() > deadline) {
      setStepState(3, 'err', txt('等待新网关就绪超时（25s）', 'Timed out waiting for gateway health (25s)'));
      showRestartFailure(
        txt('未在 25 秒内探测到新网关实例，请检查 logs/gateway-supervisor.log 或点击「重新探测」。',
            'New gateway instance did not respond within 25s. Check logs/gateway-supervisor.log or probe again.'),
        true
      );
      return;
    }

    var ac = typeof AbortController === 'function' ? new AbortController() : null;
    var abortTimer = ac ? setTimeout(function() { try { ac.abort(); } catch (e) {} }, 2000) : 0;
    var fetchOpts = { method: 'GET', cache: 'no-store' };
    if (ac) fetchOpts.signal = ac.signal;

    fetch('/_gateway/health?t=' + Date.now(), fetchOpts)
      .then(function(r) {
        if (abortTimer) clearTimeout(abortTimer);
        if (!r.ok) {
          sawDown = true;
          return null;
        }
        return r.json().catch(function() { return null; });
      })
      .then(function(data) {
        if (!gwrState.modalOpen) return;
        if (!data || !data.ok) {
          sawDown = true;
          gwrState.pollTimer = setTimeout(step, 400);
          return;
        }
        var bootChanged = !!(data.bootId && oldBootId && String(data.bootId) !== String(oldBootId));
        var pidChanged = !!(data.pid && oldPid && Number(data.pid) !== Number(oldPid));
        var uptimeReset = !!(sawDown && Number(data.uptimeSec || 999) < 30);
        if (bootChanged || pidChanged || uptimeReset) {
          setStepState(2, 'done', txt('旧实例已停止并完成切换', 'Previous instance stopped'));
          setStepState(3, 'done', txt('新网关已就绪（PID ' + (data.pid || '--') + '），正在刷新…', 'Gateway ready (PID ' + (data.pid || '--') + '), reloading…'));
          gwrState.restarting = false;
          applyButtonState();
          if (typeof toast === 'function') {
            toast(txt('网关已重启并恢复健康（PID ' + (data.pid || '--') + '）', 'Gateway restarted and healthy (PID ' + (data.pid || '--') + ')'));
          }
          setTimeout(function() { location.reload(); }, 650);
          return;
        }
        gwrState.pollTimer = setTimeout(step, 400);
      })
      .catch(function() {
        if (abortTimer) clearTimeout(abortTimer);
        sawDown = true;
        if (!gwrState.modalOpen) return;
        setStepState(2, 'active', txt('等待旧进程退出与端口释放…', 'Waiting for gateway restart…'));
        gwrState.pollTimer = setTimeout(step, 400);
      });
  }

  gwrState.pollTimer = setTimeout(step, 350);
}

function startRestart(force) {
  if (gwrState.restarting) return;
  gwrState.restarting = true;
  applyButtonState();

  var progress = document.getElementById('gwr-progress');
  if (progress) progress.hidden = false;
  var errEl = document.getElementById('gwr-err');
  if (errEl) errEl.textContent = '';
  var foot = document.getElementById('gwr-actions');
  if (foot) {
    foot.innerHTML = '<span class="dim" style="font-size:12px">' + escHtml(txt('正在重启网关，请勿关闭页面…', 'Restarting gateway, please wait…')) + '</span>';
  }
  setStepState(1, 'active', txt('正在发送重启指令…', 'Sending restart command…'));
  setStepState(2, '', txt('等待网关平滑切换…', 'Waiting for gateway swap…'));
  setStepState(3, '', txt('探测 /_gateway/health 恢复就绪…', 'Probing /_gateway/health…'));

  apiJson('/_board/api/gateway/restart', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      actor: operatorName(),
      force: !!force,
      reason: 'cockpit-ui'
    })
  }).then(function(res) {
    if (!gwrState.modalOpen) return;
    if (!res.ok || !(res.body && res.body.ok)) {
      var errMsg = (res.body && res.body.error) || ('HTTP ' + res.status);
      setStepState(1, 'err', txt('发送重启指令失败', 'Failed to trigger restart'));
      showRestartFailure(errMsg, false);
      return;
    }
    setStepState(1, 'done', txt('重启指令已接收', 'Restart accepted'));
    setStepState(2, 'active', txt('等待网关平滑切换…', 'Waiting for gateway swap…'));
    var oldPid = res.body.oldPid || (gwrState.status && gwrState.status.pid);
    var oldBootId = res.body.oldBootId || (gwrState.status && gwrState.status.bootId);
    pollHealthRecovery(oldPid, oldBootId, false);
  });
}

function renderModalContent(st) {
  var bodyEl = document.getElementById('gwr-modal-body');
  var footEl = document.getElementById('gwr-actions');
  if (!bodyEl || !footEl) return;

  if (!st) {
    bodyEl.innerHTML = '<div class="empty">' + escHtml(txt('无法读取网关状态，请确认本机服务可访问。', 'Unable to read gateway status.')) + '</div>';
    footEl.innerHTML = '<button class="btn sm" type="button" id="gwr-cancel-btn">' + escHtml(txt('关闭', 'Close')) + '</button>';
    var c = document.getElementById('gwr-cancel-btn');
    if (c) c.onclick = function() { closeRestartModal(true); };
    return;
  }

  var deployBusy = !!(st.activeDeploy && st.activeDeploy.busy);
  var activeRuns = Number(st.activeRuns || 0);
  var canDo = !!st.canRestart;

  var html =
    '<div class="gwr-meta-row">' +
      '<div class="gwr-meta-item">' +
        '<span class="gwr-meta-label">' + escHtml(txt('进程 PID', 'Process PID')) + '</span>' +
        '<span class="gwr-meta-val">' + escHtml(st.pid || '--') + '</span>' +
      '</div>' +
      '<div class="gwr-meta-item ' + (st.supervised ? 'ok' : '') + '">' +
        '<span class="gwr-meta-label">' + escHtml(txt('重启模式', 'Restart Mode')) + '</span>' +
        '<span class="gwr-meta-val">' + (st.supervised ? '<span class="gwr-meta-dot" aria-hidden="true"></span>' : '') + escHtml(modeLabel(st.mode)) + '</span>' +
      '</div>' +
      '<div class="gwr-meta-item">' +
        '<span class="gwr-meta-label">' + escHtml(txt('运行时长', 'Uptime')) + '</span>' +
        '<span class="gwr-meta-val">' + escHtml(fmtUptime(st.uptimeSec)) + '</span>' +
      '</div>' +
    '</div>' +
    '<p class="gwr-desc">' + escHtml(txt(
      '重启过程约 1–3 秒，控制台会自动探测新实例就绪并刷新页面；SQLite 任务板与对话记录会自动保留。',
      'Restart takes ~1–3s. The console will probe the new instance and reload automatically; SQLite board and chat records are preserved.'
    )) + '</p>';

  if (!canDo) {
    html += '<div class="gwr-warn danger" style="margin-top:10px;margin-bottom:0">' + escHtml(
      !st.isLocal
        ? txt('仅本机直连的 operator 会话可以重启网关。', 'Only direct-local operator sessions can restart the gateway.')
        : txt('当前运行模式暂不支持网页端一键重启。', 'Gateway restart is unavailable in this runtime mode.')
    ) + '</div>';
  }
  if (deployBusy) {
    html +=
      '<div class="gwr-warn danger" style="margin-top:10px;margin-bottom:0">' +
        '<div>' + escHtml(txt('检测到当前有部署任务正在执行，此时重启可能中断发布流程。', 'A deployment round is currently active. Restarting now may interrupt it.')) + '</div>' +
        '<label class="gwr-force-check"><input type="checkbox" id="gwr-force-chk"><span>' + escHtml(txt('我确认强制重启网关', 'I confirm forcing gateway restart')) + '</span></label>' +
      '</div>';
  }
  if (activeRuns > 0) {
    html += '<div class="gwr-warn" style="margin-top:10px;margin-bottom:0">' + escHtml(txt(
      '当前有 ' + activeRuns + ' 个进行中的任务运行，重启会中断进行中的后台子进程。',
      activeRuns + ' active task run(s) detected; restarting will terminate running child processes.'
    )) + '</div>';
  }

  html +=
    '<div id="gwr-progress" class="gwr-steps" hidden>' +
      '<div class="gwr-step" id="gwr-step-1"><span class="gwr-step-dot"></span><span class="gwr-step-text"></span></div>' +
      '<div class="gwr-step" id="gwr-step-2"><span class="gwr-step-dot"></span><span class="gwr-step-text"></span></div>' +
      '<div class="gwr-step" id="gwr-step-3"><span class="gwr-step-dot"></span><span class="gwr-step-text"></span></div>' +
    '</div>' +
    '<div id="gwr-err" class="gwr-err"></div>';

  bodyEl.innerHTML = html;
  footEl.innerHTML =
    '<button class="btn sm" type="button" id="gwr-cancel-btn">' + escHtml(txt('取消', 'Cancel')) + '</button>' +
    '<button class="btn sm gwr-btn-danger" type="button" id="gwr-confirm-btn"' + ((!canDo || deployBusy) ? ' disabled' : '') + '>' + escHtml(txt('立即重启', 'Restart now')) + '</button>';

  var cancelBtn = document.getElementById('gwr-cancel-btn');
  if (cancelBtn) cancelBtn.onclick = function() { closeRestartModal(false); };
  var confirmBtn = document.getElementById('gwr-confirm-btn');
  var forceChk = document.getElementById('gwr-force-chk');
  if (forceChk && confirmBtn) {
    forceChk.onchange = function() {
      confirmBtn.disabled = !canDo || !forceChk.checked;
    };
  }
  if (confirmBtn) {
    confirmBtn.onclick = function() {
      startRestart(forceChk ? !!forceChk.checked : false);
    };
  }
}

function openRestartModal() {
  var root = document.getElementById('modal-root');
  if (!root) return;
  gwrState.modalOpen = true;
  root.innerHTML =
    '<div class="modal gwr-modal" style="width:min(480px,100%)">' +
      '<div class="gwr-head">' +
        '<div class="gwr-head-main">' +
          '<span class="gwr-head-icon" aria-hidden="true"><svg class="ui-icon" viewBox="0 0 18 18"><use href="#ui-power-restart"/></svg></span>' +
          '<div class="gwr-head-text">' +
            '<div class="gwr-head-title">' + escHtml(txt('重启网关', 'Restart Gateway')) + '</div>' +
            '<div class="gwr-head-sub">' + escHtml(txt('平滑切换 AllHarness 网关与控制台进程', 'Gracefully reload AllHarness gateway & console')) + '</div>' +
          '</div>' +
        '</div>' +
        '<button class="btn sm" type="button" id="gwr-modal-x">' + escHtml(txt('关闭', 'Close')) + '</button>' +
      '</div>' +
      '<div id="gwr-modal-body" class="gwr-body"><div class="empty">' + escHtml(txt('正在检查网关状态…', 'Checking gateway status…')) + '</div></div>' +
      '<div class="actions gwr-foot" id="gwr-actions"></div>' +
    '</div>';
  root.classList.add('open');
  root.onclick = function(ev) {
    if (ev.target === root && !gwrState.restarting) closeRestartModal(false);
  };
  if (gwrState.escHandler) document.removeEventListener('keydown', gwrState.escHandler);
  gwrState.escHandler = function(ev) {
    if (ev.key === 'Escape' && gwrState.modalOpen && !gwrState.restarting) closeRestartModal(false);
  };
  document.addEventListener('keydown', gwrState.escHandler);
  var xBtn = document.getElementById('gwr-modal-x');
  if (xBtn) xBtn.onclick = function() { closeRestartModal(false); };

  fetchGatewayStatus().then(function(st) {
    if (!gwrState.modalOpen) return;
    renderModalContent(st);
  });
}

function gwRestartInit() {
  var btn = document.getElementById('btn-restart-gateway');
  if (btn && !btn.dataset.gwrBound) {
    btn.dataset.gwrBound = '1';
    btn.addEventListener('click', openRestartModal);
  }
  applyButtonState();
  fetchGatewayStatus();
  window.addEventListener('cockpit:langchange', function() {
    applyButtonState();
  });
}

window.gwRestartInit = gwRestartInit;
window.gwRestartSyncStatus = applyButtonState;
})();
