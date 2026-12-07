/* AllHarness Gateway · Time-Limited Broadcast Notice UI */
(function() {
'use strict';

var TTL_PRESETS = [15, 30, 60, 120, 240, 480, 1440];
var state = {
  active: [],
  all: [],
  includeExpired: false,
  selectedTtl: 60,
  selectedLevel: 'warn',
  tickerId: 0,
  modalOpen: false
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
  return m === 'zh' || m === 'both' ? zh : en;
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

function apiJson(url, opts) {
  var cfg = Object.assign({ credentials: 'same-origin' }, opts || {});
  cfg.headers = authHeaders(cfg.headers);
  return fetch(url, cfg).then(function(r) {
    return r.json().catch(function() { return {}; }).then(function(body) {
      return { ok: r.ok, status: r.status, body: body };
    });
  }).catch(function(err) {
    return { ok: false, status: 0, body: { error: String(err && err.message || err || 'network error') } };
  });
}

function fmtRemaining(sec) {
  var s = Math.max(0, Math.floor(sec || 0));
  if (s <= 0) return '00:00';
  var d = Math.floor(s / 86400);
  var h = Math.floor((s % 86400) / 3600);
  var m = Math.floor((s % 3600) / 60);
  var r = s % 60;
  if (d > 0) return d + 'd ' + h + 'h';
  if (h > 0) return h + 'h ' + (m < 10 ? '0' : '') + m + 'm';
  return (m < 10 ? '0' : '') + m + ':' + (r < 10 ? '0' : '') + r;
}

function fmtPreset(min) {
  if (min >= 1440) return (min / 1440) + txt('天', 'd');
  if (min >= 60 && min % 60 === 0) return (min / 60) + txt('小时', 'h');
  return min + txt('分钟', 'm');
}

function isOperator() {
  var roleBadge = document.getElementById('nb-role');
  if (roleBadge && roleBadge.textContent && roleBadge.textContent.trim().toUpperCase() === 'VIEW') return false;
  return true;
}

function liveNotices() {
  var nowSec = Date.now() / 1000;
  return (state.active || []).filter(function(n) {
    return n && !n.revokedAt && Number(n.expiresAt || 0) > nowSec;
  });
}

function ensureBannerEl() {
  var bar = document.getElementById('gw-notice-bar');
  if (bar) return bar;
  var topbar = document.querySelector('.topbar');
  if (!topbar || !topbar.parentNode) return null;
  bar = document.createElement('div');
  bar.id = 'gw-notice-bar';
  bar.className = 'gn-bar';
  bar.hidden = true;
  topbar.parentNode.insertBefore(bar, topbar.nextSibling);
  bar.addEventListener('click', function(ev) {
    var btn = ev.target && ev.target.closest ? ev.target.closest('[data-gn-act]') : null;
    if (!btn) return;
    var act = btn.getAttribute('data-gn-act');
    var id = Number(btn.getAttribute('data-gn-id') || 0);
    if (act === 'open') openModal();
    else if (act === 'extend' && id) extendNotice(id, 30);
    else if (act === 'revoke' && id) revokeNotice(id);
  });
  return bar;
}

function renderTopButton() {
  var btn = document.getElementById('btn-notices');
  if (!btn) return;
  var active = liveNotices();
  var lab = btn.querySelector('.gn-btn-label');
  var badge = btn.querySelector('.gn-badge');
  var hasCritical = active.some(function(n) { return n.level === 'critical'; });
  btn.classList.toggle('has-notices', active.length > 0);
  btn.classList.toggle('is-critical', hasCritical);
  if (lab) lab.textContent = txt('通告', 'Notice');
  if (badge) {
    badge.hidden = active.length === 0;
    badge.textContent = String(active.length);
  }
  btn.title = active.length
    ? txt('当前有 ' + active.length + ' 条生效通告，点击发布或管理', active.length + ' active notice(s) — click to broadcast or manage')
    : txt('发布时效性全员通告（广播给所有 Harness / Agent / MCP）', 'Broadcast time-limited notice to all harnesses & agents');
  btn.setAttribute('aria-label', btn.title);
}

function syncTicker() {
  var hasLive = liveNotices().length > 0;
  if (hasLive && !state.tickerId) {
    state.tickerId = setInterval(tickCountdowns, 1000);
  } else if (!hasLive && state.tickerId) {
    clearInterval(state.tickerId);
    state.tickerId = 0;
  }
}

function renderBanner() {
  var bar = ensureBannerEl();
  if (!bar) return;
  var active = liveNotices();
  if (!active.length) {
    bar.hidden = true;
    bar.innerHTML = '';
    syncTicker();
    return;
  }
  syncTicker();
  var top = active[0];
  var nowSec = Date.now() / 1000;
  var remSec = Math.max(0, Number(top.expiresAt || 0) - nowSec);
  var lvl = String(top.level || 'warn');
  bar.className = 'gn-bar' + (lvl === 'critical' ? ' is-critical' : (lvl === 'info' ? ' is-info' : ''));
  bar.hidden = false;
  var extra = active.length > 1 ? '<span class="gn-tag">+' + (active.length - 1) + '</span>' : '';
  var scopeTag = top.scope && top.scope !== 'global' ? '<span class="gn-tag">' + escHtml(top.scope) + '</span>' : '<span class="gn-tag">' + escHtml(txt('全员', 'GLOBAL')) + '</span>';
  var titlePart = top.title ? '<strong>' + escHtml(top.title) + '：</strong>' : '';
  bar.innerHTML =
    '<div class="gn-bar-main">' +
      '<span class="gn-bar-ico" aria-hidden="true"><svg viewBox="0 0 18 18"><path d="M3 10.5V7.5a1 1 0 0 1 1-1h2.5L13 3.5v11L6.5 11.5H4a1 1 0 0 1-1-1z"/><path d="M6.5 11.5 7.5 15"/></svg></span>' +
      scopeTag +
      '<span class="gn-bar-text">' + titlePart + escHtml(top.content || '') + '</span>' +
      extra +
      '<span class="gn-ttl" data-gn-exp="' + escHtml(top.expiresAt) + '">' + escHtml(fmtRemaining(remSec)) + '</span>' +
    '</div>' +
    '<div class="gn-bar-actions">' +
      (isOperator()
        ? '<button type="button" class="btn sm" data-gn-act="extend" data-gn-id="' + top.id + '" title="' + escHtml(txt('延长 30 分钟', 'Extend +30m')) + '">+30m</button>' +
          '<button type="button" class="btn sm" data-gn-act="revoke" data-gn-id="' + top.id + '" title="' + escHtml(txt('提前撤销该通告', 'Revoke notice')) + '">' + escHtml(txt('撤销', 'Revoke')) + '</button>'
        : '') +
      '<button type="button" class="btn sm" data-gn-act="open" title="' + escHtml(txt('发布新通告或查看全部', 'Publish or manage notices')) + '">' + escHtml(txt('管理', 'Manage')) + '</button>' +
    '</div>';
}

function tickCountdowns() {
  if (document.hidden) return;
  var active = liveNotices();
  if (active.length !== (state.active || []).length) {
    state.active = active;
    renderTopButton();
    renderBanner();
    return;
  }
  var bar = document.getElementById('gw-notice-bar');
  if (!bar || bar.hidden) return;
  var el = bar.querySelector('[data-gn-exp]');
  if (el) {
    var exp = Number(el.getAttribute('data-gn-exp') || 0);
    el.textContent = fmtRemaining(Math.max(0, exp - Date.now() / 1000));
  }
}

function refreshNotices(includeExpired) {
  var inc = includeExpired || state.includeExpired;
  return apiJson('/_board/api/notices?includeExpired=' + (inc ? '1' : '0')).then(function(res) {
    if (!res.ok || !res.body || !res.body.ok) return;
    state.active = res.body.active || [];
    state.all = res.body.items || state.active;
    renderTopButton();
    renderBanner();
    if (state.modalOpen) renderModalList();
  });
}

function publishNotice(payload) {
  return apiJson('/_board/api/notices', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload)
  }).then(function(res) {
    var errEl = document.getElementById('gn-err');
    if (!res.ok || !res.body || !res.body.ok) {
      if (errEl) errEl.textContent = (res.body && res.body.error) || ('HTTP ' + res.status);
      return false;
    }
    state.active = res.body.active || [];
    renderTopButton();
    renderBanner();
    refreshNotices(state.includeExpired);
    var n = res.body.notice || {};
    var msg = txt('通告 #' + (n.id || '?') + ' 已发布（至 ' + (n.expiresAtIso || '') + '）', 'Notice #' + (n.id || '?') + ' published');
    var toastRoot = document.getElementById('toast-root');
    if (toastRoot) {
      var tEl = document.createElement('div');
      tEl.className = 'toast';
      tEl.textContent = msg;
      toastRoot.appendChild(tEl);
      setTimeout(function() { tEl.remove(); }, 3200);
    }
    return true;
  });
}

function revokeNotice(id) {
  return apiJson('/_board/api/notices/revoke', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: id })
  }).then(function(res) {
    if (res.ok && res.body && res.body.ok) {
      state.active = res.body.active || [];
      renderTopButton();
      renderBanner();
      refreshNotices(state.includeExpired);
    }
  });
}

function extendNotice(id, addMinutes) {
  return apiJson('/_board/api/notices/extend', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ id: id, addMinutes: addMinutes || 30 })
  }).then(function(res) {
    if (res.ok && res.body && res.body.ok) {
      state.active = res.body.active || [];
      renderTopButton();
      renderBanner();
      refreshNotices(state.includeExpired);
    }
  });
}

function renderModalList() {
  var box = document.getElementById('gn-list');
  if (!box) return;
  var items = state.includeExpired ? (state.all || []) : liveNotices();
  if (!items.length) {
    box.innerHTML = '<div class="gn-empty">' + escHtml(txt('暂无生效中的通告', 'No active notices')) + '</div>';
    return;
  }
  var nowSec = Date.now() / 1000;
  box.innerHTML = items.map(function(n) {
    var isAct = !n.revokedAt && Number(n.expiresAt || 0) > nowSec;
    var rem = isAct ? fmtRemaining(Number(n.expiresAt || 0) - nowSec) : (n.revokedAt ? txt('已撤销', 'Revoked') : txt('已过期', 'Expired'));
    return '<div class="gn-item' + (isAct ? '' : ' is-inactive') + '">' +
      '<div class="gn-item-body">' +
        '<div class="gn-item-meta">' +
          '<span>#' + n.id + '</span>' +
          '<span>[' + escHtml(String(n.level || 'warn').toUpperCase()) + ']</span>' +
          '<span>[' + escHtml(n.scope || 'global') + ']</span>' +
          '<span>' + escHtml(rem) + '</span>' +
          '<span>· ' + escHtml(n.expiresAtIso || '') + '</span>' +
        '</div>' +
        '<div class="gn-item-content">' + (n.title ? '<b>' + escHtml(n.title) + '：</b>' : '') + escHtml(n.content || '') + '</div>' +
      '</div>' +
      (isAct && isOperator() ? (
        '<div class="gn-item-btns">' +
          '<button type="button" class="btn sm" data-gn-item-act="extend" data-gn-id="' + n.id + '">+30m</button>' +
          '<button type="button" class="btn sm" data-gn-item-act="revoke" data-gn-id="' + n.id + '">' + escHtml(txt('撤销', 'Revoke')) + '</button>' +
        '</div>'
      ) : '') +
    '</div>';
  }).join('');
}

function projectOptionsHtml() {
  var opts = ['<option value="">' + escHtml(txt('全局广播（所有项目 / Harness / Agent）', 'Global (all projects / harnesses / agents)')) + '</option>'];
  var seen = {};
  var sel = document.getElementById('top-project');
  if (sel) {
    Array.prototype.slice.call(sel.options).forEach(function(o) {
      if (o.value && !seen[o.value]) {
        seen[o.value] = true;
        opts.push('<option value="' + escHtml(o.value) + '">' + escHtml(o.textContent || o.value) + '</option>');
      }
    });
  }
  return opts.join('');
}

function openModal() {
  var root = document.getElementById('modal-root');
  if (!root) return;
  state.modalOpen = true;
  var templates = [
    {
      label: txt('暂勿重启网关', 'Hold gateway restart'),
      level: 'warn',
      ttl: 60,
      text: '暂时不要重启网关，改动请开独立服务/隔离端口验证，避免中断依赖 MCP 的其他 Agent。'
    },
    {
      label: txt('发布冻结窗口', 'Deploy freeze'),
      level: 'critical',
      ttl: 120,
      text: '当前处于联调/发布冻结窗口，请先不要提交高风险改动或触发构建。'
    },
    {
      label: txt('MCP 维护提醒', 'MCP maintenance'),
      level: 'info',
      ttl: 30,
      text: 'MCP 网关即将维护，请暂缓高频调用并优先使用本地工具。'
    }
  ];
  var ttlHtml = TTL_PRESETS.map(function(m) {
    return '<button type="button" class="gn-chip' + (state.selectedTtl === m ? ' active' : '') + '" data-gn-ttl="' + m + '">' + escHtml(fmtPreset(m)) + '</button>';
  }).join('');
  var lvlHtml = [
    { id: 'info', label: txt('提醒 Info', 'Info') },
    { id: 'warn', label: txt('警告 Warn', 'Warn') },
    { id: 'critical', label: txt('紧急 Critical', 'Critical') }
  ].map(function(l) {
    return '<button type="button" class="gn-chip lvl-' + l.id + (state.selectedLevel === l.id ? ' active' : '') + '" data-gn-lvl="' + l.id + '">' + escHtml(l.label) + '</button>';
  }).join('');
  var tplHtml = templates.map(function(tp, idx) {
    return '<button type="button" class="gn-chip" data-gn-tpl="' + idx + '">' + escHtml(tp.label) + '</button>';
  }).join('');
  var tip = txt(
    '发布后将实时广播至顶部横幅、allharness CLI、MCP 工具/资源及 Harness 对话上下文，到期自动失效。',
    'Broadcasts immediately to the top banner, allharness CLI, MCP tools & resources, and Harness chat prompts until expiry.'
  );

  root.innerHTML =
    '<div class="modal" style="width:min(660px,100%)">' +
      '<div class="task-top" style="margin-bottom:10px">' +
        '<b>' + escHtml(txt('网关时效性全员通告', 'Gateway Broadcast Notice')) + '</b>' +
        '<button class="btn sm" type="button" id="gn-m-close">' + escHtml(txt('关闭', 'Close')) + '</button>' +
      '</div>' +
      '<div class="gn-modal">' +
        '<div class="gn-field">' +
          '<div class="gn-label-row"><span>' + escHtml(txt('快捷模板', 'Quick templates')) + '</span><span class="gn-help" title="' + escHtml(tip) + '">?</span></div>' +
          '<div class="gn-chips">' + tplHtml + '</div>' +
        '</div>' +
        '<div class="gn-field">' +
          '<div class="gn-label-row"><span>' + escHtml(txt('有效时长', 'Duration (TTL)')) + '</span></div>' +
          '<div class="gn-chips" id="gn-ttl-chips">' + ttlHtml + '</div>' +
          '<div class="gn-ttl-custom">' +
            '<input id="gn-ttl-input" class="gn-input" type="number" min="1" max="10080" value="' + state.selectedTtl + '">' +
            '<span class="dim" style="font-size:12px">' + escHtml(txt('分钟（1–10080）', 'minutes (1–10080)')) + '</span>' +
          '</div>' +
        '</div>' +
        '<div class="gn-row">' +
          '<div class="gn-field">' +
            '<div class="gn-label-row"><span>' + escHtml(txt('级别', 'Severity')) + '</span></div>' +
            '<div class="gn-chips" id="gn-lvl-chips">' + lvlHtml + '</div>' +
          '</div>' +
          '<div class="gn-field">' +
            '<div class="gn-label-row"><span>' + escHtml(txt('广播范围', 'Scope')) + '</span></div>' +
            '<select id="gn-project" class="gn-select">' + projectOptionsHtml() + '</select>' +
          '</div>' +
        '</div>' +
        '<div class="gn-field">' +
          '<div class="gn-label-row"><span>' + escHtml(txt('通告内容', 'Notice content')) + '</span></div>' +
          '<textarea id="gn-content" class="gn-textarea" maxlength="2000" placeholder="' + escHtml(txt('例如：暂时不要重启网关，可以开独立服务验证', 'e.g. Hold gateway restarts for 1h; validate via isolated service')) + '"></textarea>' +
          '<div id="gn-err" style="color:var(--danger);font-size:12px;min-height:16px"></div>' +
        '</div>' +
        '<div class="actions" style="justify-content:flex-end;align-items:center;gap:8px">' +
          (isOperator() ? '' : '<span class="dim" style="font-size:11.5px">' + escHtml(txt('只读角色（Viewer）不可发布或撤销', 'Viewer role is read-only')) + '</span>') +
          '<button class="btn primary" type="button" id="gn-publish"' + (isOperator() ? '' : ' disabled') + '>' + escHtml(txt('立即发布通告', 'Publish notice')) + '</button>' +
        '</div>' +
        '<div class="gn-list-head">' +
          '<span>' + escHtml(txt('当前与历史通告', 'Active & recent notices')) + '</span>' +
          '<label style="display:flex;align-items:center;gap:5px;font-weight:500;cursor:pointer">' +
            '<input type="checkbox" id="gn-show-exp"' + (state.includeExpired ? ' checked' : '') + '> ' + escHtml(txt('显示已过期/已撤销', 'Show expired/revoked')) +
          '</label>' +
        '</div>' +
        '<div class="gn-list" id="gn-list"></div>' +
      '</div>' +
    '</div>';
  root.classList.add('open');

  function close() {
    state.modalOpen = false;
    root.onclick = null;
    root.classList.remove('open');
    root.innerHTML = '';
  }

  document.getElementById('gn-m-close').onclick = close;
  root.onclick = function(ev) { if (ev.target === root) close(); };

  root.querySelectorAll('[data-gn-ttl]').forEach(function(btn) {
    btn.onclick = function() {
      state.selectedTtl = Number(btn.getAttribute('data-gn-ttl')) || 60;
      document.getElementById('gn-ttl-input').value = String(state.selectedTtl);
      root.querySelectorAll('[data-gn-ttl]').forEach(function(b) { b.classList.toggle('active', b === btn); });
    };
  });
  document.getElementById('gn-ttl-input').oninput = function(ev) {
    var v = Number(ev.target.value || 60);
    state.selectedTtl = v;
    root.querySelectorAll('[data-gn-ttl]').forEach(function(b) { b.classList.toggle('active', Number(b.getAttribute('data-gn-ttl')) === v); });
  };
  root.querySelectorAll('[data-gn-lvl]').forEach(function(btn) {
    btn.onclick = function() {
      state.selectedLevel = btn.getAttribute('data-gn-lvl') || 'warn';
      root.querySelectorAll('[data-gn-lvl]').forEach(function(b) { b.classList.toggle('active', b === btn); });
    };
  });
  root.querySelectorAll('[data-gn-tpl]').forEach(function(btn) {
    btn.onclick = function() {
      var tp = templates[Number(btn.getAttribute('data-gn-tpl'))];
      if (!tp) return;
      document.getElementById('gn-content').value = tp.text;
      state.selectedLevel = tp.level;
      state.selectedTtl = tp.ttl;
      document.getElementById('gn-ttl-input').value = String(tp.ttl);
      root.querySelectorAll('[data-gn-ttl]').forEach(function(b) { b.classList.toggle('active', Number(b.getAttribute('data-gn-ttl')) === tp.ttl); });
      root.querySelectorAll('[data-gn-lvl]').forEach(function(b) { b.classList.toggle('active', b.getAttribute('data-gn-lvl') === tp.level); });
    };
  });
  document.getElementById('gn-show-exp').onchange = function(ev) {
    state.includeExpired = !!ev.target.checked;
    refreshNotices(state.includeExpired);
  };
  document.getElementById('gn-list').onclick = function(ev) {
    var b = ev.target && ev.target.closest ? ev.target.closest('[data-gn-item-act]') : null;
    if (!b) return;
    var act = b.getAttribute('data-gn-item-act');
    var id = Number(b.getAttribute('data-gn-id') || 0);
    if (act === 'extend' && id) extendNotice(id, 30);
    else if (act === 'revoke' && id) revokeNotice(id);
  };
  document.getElementById('gn-publish').onclick = function() {
    var content = (document.getElementById('gn-content').value || '').trim();
    var ttl = Number(document.getElementById('gn-ttl-input').value || 60);
    var project = document.getElementById('gn-project').value || '';
    var errEl = document.getElementById('gn-err');
    if (errEl) errEl.textContent = '';
    if (!content) {
      if (errEl) errEl.textContent = txt('请输入通告内容', 'Notice content is required');
      return;
    }
    publishNotice({ content: content, ttlMinutes: ttl, level: state.selectedLevel, project: project }).then(function(ok) {
      if (ok) {
        var ta = document.getElementById('gn-content');
        if (ta) ta.value = '';
      }
    });
  };
  renderModalList();
  refreshNotices(state.includeExpired);
  var ta = document.getElementById('gn-content');
  if (ta) ta.focus();
}

function gwNoticesSync(notices) {
  if (Array.isArray(notices)) {
    state.active = notices;
    renderTopButton();
    renderBanner();
    if (state.modalOpen) renderModalList();
  }
}

function gwNoticesInit() {
  var btn = document.getElementById('btn-notices');
  if (btn && !btn.dataset.gnBound) {
    btn.dataset.gnBound = '1';
    btn.addEventListener('click', openModal);
  }
  ensureBannerEl();
  renderTopButton();
  refreshNotices(false);
  if (!state.tickerId) syncTicker();
  window.addEventListener('cockpit:langchange', function() {
    renderTopButton();
    renderBanner();
  });
}

window.gwNoticesInit = gwNoticesInit;
window.gwNoticesSync = gwNoticesSync;
window.gwNoticesOpenModal = openModal;
})();
