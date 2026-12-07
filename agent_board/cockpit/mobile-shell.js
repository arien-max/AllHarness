/* AllHarness Cockpit · Responsive Mobile Shell Controller */
(function () {
  'use strict';

  var MOBILE_BP = 860;
  var fabScrolled = false;
  var scrollRaf = 0;
  var navSyncRaf = 0;
  var masObserver = null;

  function isZh() {
    return (document.documentElement.lang || '').toLowerCase().indexOf('zh') === 0;
  }
  function mTxt(zh, en) {
    return isZh() ? zh : en;
  }
  function isMobile() {
    return window.innerWidth <= MOBILE_BP;
  }
  function $(id) {
    return document.getElementById(id);
  }

  function brandLogoSvg() {
    return '<svg viewBox="0 0 64 64" fill="none"><rect width="64" height="64" rx="14" fill="#0B0F1A"/><circle cx="32" cy="32" r="23" stroke="#818CF8" stroke-width="2" stroke-opacity="0.45"/><path d="M18 47L32 16L46 47" stroke="#F8FAFC" stroke-width="4.4" stroke-linecap="round" stroke-linejoin="round"/><path d="M21 36.5H43" stroke="#38BDF8" stroke-width="4" stroke-linecap="round"/><circle cx="32" cy="16" r="4.2" fill="#F8FAFC"/><circle cx="18" cy="47" r="4.2" fill="#38BDF8"/><circle cx="46" cy="47" r="4.2" fill="#C084FC"/></svg>';
  }

  function mountShell() {
    if (!$('abm-menu-fab')) {
      var fab = document.createElement('button');
      fab.id = 'abm-menu-fab';
      fab.type = 'button';
      fab.className = 'abm-menu-fab is-merged';
      fab.setAttribute('aria-label', mTxt('打开菜单', 'Open menu'));
      fab.setAttribute('aria-controls', 'abm-drawer-sheet');
      fab.setAttribute('aria-expanded', 'false');
      fab.innerHTML = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"><path d="M4 7h16M4 12h16M4 17h16"/></svg>';
      document.body.appendChild(fab);
    }

    if (!$('abm-drawer-overlay')) {
      var overlay = document.createElement('div');
      overlay.id = 'abm-drawer-overlay';
      overlay.className = 'abm-drawer-overlay';
      overlay.innerHTML =
        '<div id="abm-drawer-sheet" class="abm-drawer-sheet" role="dialog" aria-modal="true" aria-label="Navigation">' +
          '<div class="abm-drawer-head">' +
            '<div class="abm-drawer-logo" aria-hidden="true">' + brandLogoSvg() + '</div>' +
            '<div class="abm-drawer-brand">' +
              '<strong>AllHarness</strong>' +
              '<div class="abm-drawer-status" id="abm-drawer-status">--</div>' +
            '</div>' +
            '<button class="abm-drawer-close" id="abm-drawer-close" type="button" aria-label="Close"><svg viewBox="0 0 18 18" width="18" height="18" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round"><path d="m4.5 4.5 9 9m0-9-9 9"/></svg></button>' +
          '</div>' +
          '<div class="abm-drawer-body">' +
            '<select id="abm-drawer-project" class="abm-drawer-proj" aria-label="Project"></select>' +
            '<div id="abm-drawer-nav"></div>' +
            '<div class="abm-group-title" id="abm-quick-title"></div>' +
            '<div class="abm-quick-grid">' +
              '<button type="button" class="abm-quick-btn" data-abm-proxy="btn-refresh"></button>' +
              '<button type="button" class="abm-quick-btn" data-abm-proxy="btn-notices"></button>' +
              '<button type="button" class="abm-quick-btn" data-abm-proxy="btn-config-openai-api"></button>' +
              '<button type="button" class="abm-quick-btn" data-abm-proxy="btn-restart-gateway"></button>' +
              '<button type="button" class="abm-quick-btn" data-abm-proxy="btn-guide" style="grid-column:1/-1"></button>' +
            '</div>' +
          '</div>' +
          '<div class="abm-drawer-foot">' +
            '<button type="button" class="abm-theme-row" id="abm-drawer-theme" role="switch" aria-checked="false">' +
              '<svg viewBox="0 0 18 18" width="16" height="16" stroke="currentColor" fill="none" stroke-width="1.6"><path d="M14.9 10.8A6 6 0 1 1 7.25 3.1a4.65 4.65 0 0 0 7.65 7.7Z"/></svg>' +
              '<span class="abm-theme-lbl" id="abm-drawer-theme-lbl"></span>' +
              '<span class="abm-switch" id="abm-drawer-theme-sw" aria-hidden="true"><i></i></span>' +
            '</button>' +
            '<div class="abm-foot-row">' +
              '<button type="button" class="abm-foot-btn" id="abm-drawer-lang"></button>' +
              '<button type="button" class="abm-foot-btn" id="abm-drawer-perf"></button>' +
            '</div>' +
          '</div>' +
        '</div>';
      document.body.appendChild(overlay);
    }

    var topLeft = document.querySelector('.topbar .top-left');
    if (topLeft && !$('abm-title-slot')) {
      var slot = document.createElement('div');
      slot.id = 'abm-title-slot';
      slot.className = 'abm-title-slot';
      slot.innerHTML = '<span id="abm-view-title" class="abm-view-title"></span><span id="abm-proj-pill" class="abm-proj-pill" hidden></span>';
      topLeft.insertBefore(slot, topLeft.firstChild);
    }

    var topSearch = document.querySelector('.topbar .top-search');
    if (topSearch && !$('abm-search-cancel')) {
      var cBtn = document.createElement('button');
      cBtn.id = 'abm-search-cancel';
      cBtn.type = 'button';
      cBtn.className = 'abm-search-cancel';
      topSearch.appendChild(cBtn);
    }

    var topRight = document.querySelector('.topbar .top-right');
    var openClaim = $('open-claim');
    if (topRight && !$('abm-search-btn')) {
      var sBtn = document.createElement('button');
      sBtn.id = 'abm-search-btn';
      sBtn.type = 'button';
      sBtn.className = 'btn sm abm-search-btn';
      sBtn.innerHTML = '<svg viewBox="0 0 18 18" width="16" height="16" stroke="currentColor" fill="none" stroke-width="1.8" stroke-linecap="round"><circle cx="8" cy="8" r="5"/><path d="m12 12 3.5 3.5"/></svg>';
      topRight.insertBefore(sBtn, openClaim || null);
    }

    var taskCardHead = document.querySelector('#view-tasks .workbench > .card > .card-head');
    if (taskCardHead && !$('abm-filter-toggle')) {
      var fBtn = document.createElement('button');
      fBtn.id = 'abm-filter-toggle';
      fBtn.type = 'button';
      fBtn.className = 'btn sm abm-filter-toggle';
      var rightSlot = taskCardHead.querySelector('.card-head-right') || taskCardHead;
      rightSlot.insertBefore(fBtn, rightSlot.firstChild);
    }

    var wbCard = $('workbench-card');
    if (wbCard && !$('abm-wb-backbar')) {
      var bar = document.createElement('div');
      bar.id = 'abm-wb-backbar';
      bar.className = 'abm-wb-backbar';
      bar.innerHTML = '<button type="button" class="abm-wb-back-btn" id="abm-wb-back-btn"></button><span class="abm-wb-back-title" id="abm-wb-back-title"></span>';
      wbCard.insertBefore(bar, wbCard.firstChild);
    }

    if (!document.querySelector('.abm-chat-backdrop')) {
      var cb = document.createElement('div');
      cb.className = 'abm-chat-backdrop';
      cb.id = 'abm-chat-backdrop';
      document.body.appendChild(cb);
    }
  }

  function updateFabState(scrolled) {
    fabScrolled = !!scrolled;
    var fab = $('abm-menu-fab');
    if (fab) fab.classList.toggle('is-merged', !fabScrolled);
  }

  function readScrollTop() {
    var content = document.querySelector('.content');
    var top = Math.max(window.scrollY || window.pageYOffset || 0, content ? content.scrollTop : 0);
    updateFabState(top > 8);
  }

  function onAnyScroll(ev) {
    var t = ev && ev.target;
    if (t && t.closest && (t.closest('.abm-drawer-body') || t.closest('.cg-side-list') || t.closest('.modal-backdrop'))) {
      return;
    }
    if (scrollRaf) return;
    var top = (!t || t === document || t === window)
      ? (window.scrollY || window.pageYOffset || 0)
      : (t.nodeType === 1 ? (t.scrollTop || 0) : 0);
    scrollRaf = requestAnimationFrame(function () {
      scrollRaf = 0;
      updateFabState(top > 8);
    });
  }

  function activeViewName() {
    var active = document.querySelector('.sidebar .nav-item.active');
    if (active) {
      var lbl = active.querySelector('.nav-label');
      if (lbl && lbl.textContent) return lbl.textContent.trim();
    }
    return 'AllHarness';
  }

  function syncTopbarTitle() {
    var titleEl = $('abm-view-title');
    if (titleEl) titleEl.textContent = activeViewName();
    var pill = $('abm-proj-pill');
    var topProj = $('top-project');
    if (pill && topProj) {
      var val = topProj.value || '';
      pill.hidden = !val;
      if (val) {
        var opt = topProj.options[topProj.selectedIndex];
        pill.textContent = (opt && opt.textContent) || val;
      }
    }
    var sBtn = $('abm-search-btn');
    if (sBtn) sBtn.setAttribute('aria-label', mTxt('搜索', 'Search'));
    var sCancel = $('abm-search-cancel');
    if (sCancel) sCancel.textContent = mTxt('取消', 'Cancel');
    var backBtn = $('abm-wb-back-btn');
    if (backBtn) backBtn.textContent = mTxt('← 返回任务队列', '← Back to tasks');
    syncFilterButtonLabel();
  }

  function syncFilterButtonLabel() {
    var btn = $('abm-filter-toggle');
    if (!btn) return;
    var activeCount = 0;
    ['flt-q', 'flt-project', 'flt-status'].forEach(function (id) {
      var el = $(id);
      if (el && (el.value || '').trim()) activeCount += 1;
    });
    var clientActive = document.querySelector('#flt-harness .client-filter[aria-pressed="true"]');
    if (clientActive && clientActive.getAttribute('data-client-filter')) activeCount += 1;
    var vt = $('view-tasks');
    var isOpen = !!(vt && vt.classList.contains('abm-filters-open'));
    btn.classList.toggle('is-active', isOpen || activeCount > 0);
    btn.textContent = mTxt('筛选', 'Filter') + (activeCount ? ' (' + activeCount + ')' : '');
  }

  function groupKeyForView(v) {
    if (v === 'tasks' || v === 'chat' || v === 'collaboration') return 'workspace';
    if (v === 'settings') return 'system';
    return 'hub';
  }

  function syncDrawerNav() {
    var host = $('abm-drawer-nav');
    if (!host) return;
    var items = document.querySelectorAll('.sidebar .nav-item[data-view]');
    var groups = { workspace: [], hub: [], system: [] };
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      var v = it.getAttribute('data-view') || '';
      var g = groupKeyForView(v);
      var lblEl = it.querySelector('.nav-label');
      var badgeEl = it.querySelector('.nav-badge');
      var icoEl = it.querySelector('.nav-ico');
      var badgeTxt = badgeEl ? (badgeEl.textContent || '').trim() : '';
      if (badgeTxt === '0') badgeTxt = '';
      groups[g].push({
        view: v,
        label: lblEl ? (lblEl.textContent || '').trim() : v,
        badge: badgeTxt,
        active: it.classList.contains('active'),
        iconHtml: icoEl ? icoEl.innerHTML : ''
      });
    }
    var titles = {
      workspace: mTxt('工作台', 'Workspace'),
      hub: mTxt('控制台与中枢', 'Control Hub'),
      system: mTxt('系统', 'System')
    };
    var html = [];
    ['workspace', 'hub', 'system'].forEach(function (gk) {
      var list = groups[gk];
      if (!list.length) return;
      html.push('<div class="abm-group-title">' + titles[gk] + '</div><div class="abm-nav-list">');
      list.forEach(function (row) {
        html.push(
          '<button type="button" class="abm-nav-item' + (row.active ? ' active' : '') + '" data-abm-nav="' + row.view + '">' +
            '<span class="abm-nav-ico" aria-hidden="true">' + row.iconHtml + '</span>' +
            '<span class="abm-nav-lbl">' + row.label.replace(/[<>&"]/g, function (c) { return { '<': '&lt;', '>': '&gt;', '&': '&amp;', '"': '&quot;' }[c]; }) + '</span>' +
            (row.badge ? '<span class="abm-nav-badge">' + row.badge.replace(/[<>&"]/g, '') + '</span>' : '') +
          '</button>'
        );
      });
      html.push('</div>');
    });
    host.innerHTML = html.join('');
    syncTopbarTitle();
  }

  function scheduleNavSync() {
    if (navSyncRaf) return;
    navSyncRaf = requestAnimationFrame(function () {
      navSyncRaf = 0;
      syncDrawerNav();
    });
  }

  function syncDrawerMeta() {
    var stEl = $('abm-drawer-status');
    if (stEl) {
      var sb = $('s-backend');
      var sd = $('s-deploy');
      var p1 = sb ? (sb.textContent || '').trim() : '';
      var p2 = sd ? (sd.textContent || '').trim() : '';
      stEl.textContent = [p1, p2].filter(Boolean).join(' · ') || 'AllHarness';
    }

    var srcProj = $('top-project');
    var dstProj = $('abm-drawer-project');
    if (srcProj && dstProj) {
      var optsHtml = [];
      for (var i = 0; i < srcProj.options.length; i++) {
        var o = srcProj.options[i];
        optsHtml.push('<option value="' + o.value.replace(/"/g, '&quot;') + '">' + o.textContent.replace(/[<>&]/g, '') + '</option>');
      }
      dstProj.innerHTML = optsHtml.join('');
      dstProj.value = srcProj.value;
    }

    var qt = $('abm-quick-title');
    if (qt) qt.textContent = mTxt('快捷操作', 'Quick Actions');

    var proxyMap = {
      'btn-refresh': mTxt('刷新数据', 'Refresh'),
      'btn-notices': mTxt('全员通告', 'Notices'),
      'btn-config-openai-api': mTxt('模型 API', 'Model API'),
      'btn-restart-gateway': mTxt('重启网关', 'Restart'),
      'btn-guide': mTxt('新手引导', 'Guide')
    };
    Object.keys(proxyMap).forEach(function (id) {
      var btn = document.querySelector('[data-abm-proxy="' + id + '"]');
      if (!btn) return;
      var badgeHtml = '';
      if (id === 'btn-notices') {
        var srcBadge = document.querySelector('#btn-notices .gn-badge');
        if (srcBadge && !srcBadge.hidden && Number(srcBadge.textContent || 0) > 0) {
          badgeHtml = '<span class="abm-q-badge">' + srcBadge.textContent.trim() + '</span>';
        }
      }
      btn.innerHTML = '<span>' + proxyMap[id] + '</span>' + badgeHtml;
    });

    var isDark = document.documentElement.dataset.theme !== 'light';
    var themeBtn = $('abm-drawer-theme');
    var themeLbl = $('abm-drawer-theme-lbl');
    var themeSw = $('abm-drawer-theme-sw');
    if (themeBtn) themeBtn.setAttribute('aria-checked', isDark ? 'true' : 'false');
    if (themeLbl) themeLbl.textContent = mTxt('夜间模式', 'Dark mode');
    if (themeSw) themeSw.classList.toggle('is-on', isDark);

    var langBtn = $('abm-drawer-lang');
    var srcBadge = $('lang-toggle-badge');
    if (langBtn) {
      var isZhNow = (srcBadge && srcBadge.textContent === '中') || document.documentElement.dataset.lang === 'zh';
      langBtn.textContent = isZhNow ? mTxt('语言: 中文', 'Lang: 中文') : mTxt('语言: EN', 'Lang: EN');
    }

    var perfBtn = $('abm-drawer-perf');
    if (perfBtn) {
      var mode = typeof window.abGetPerfMode === 'function' ? window.abGetPerfMode() : (document.documentElement.dataset.perf || 'balanced');
      var perfLabel = mode === 'full' ? mTxt('完整', 'Full') : (mode === 'eco' ? mTxt('节能', 'Eco') : mTxt('均衡', 'Balanced'));
      perfBtn.textContent = mTxt('性能: ', 'Perf: ') + perfLabel;
    }
  }

  function openDrawer() {
    var ov = $('abm-drawer-overlay');
    var fab = $('abm-menu-fab');
    if (!ov) return;
    syncDrawerNav();
    syncDrawerMeta();
    ov.classList.add('open');
    if (fab) {
      fab.classList.add('is-hidden');
      fab.setAttribute('aria-expanded', 'true');
    }
  }

  function closeDrawer() {
    var ov = $('abm-drawer-overlay');
    var fab = $('abm-menu-fab');
    if (ov) ov.classList.remove('open');
    if (fab) {
      fab.classList.remove('is-hidden');
      fab.setAttribute('aria-expanded', 'false');
    }
  }

  function closeSearchOverlay() {
    var tb = document.querySelector('.topbar');
    if (tb) tb.classList.remove('abm-search-open');
  }

  function closeChatDrawer() {
    var root = $('chat-workspace-root');
    var cb = $('abm-chat-backdrop');
    if (root) root.classList.remove('abm-chat-side-open');
    if (cb) cb.classList.remove('open');
  }

  function closeCollabDrawers() {
    var ws = document.querySelector('#mas-root .mas-workspace');
    var cb = $('abm-chat-backdrop');
    if (ws) {
      ws.classList.remove('abm-mas-rooms-open');
      ws.classList.remove('abm-mas-insp-open');
    }
    if (cb) cb.classList.remove('open');
  }

  var masEnhanceRaf = 0;
  function enhanceCollabMobile() {
    if (!isMobile()) return;
    var ws = document.querySelector('#mas-root .mas-workspace');
    if (!ws) return;
    var left = ws.querySelector('.mas-chat-head-left');
    if (left && !$('abm-mas-rooms-btn')) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'abm-mas-rooms-btn';
      btn.className = 'btn sm abm-mas-rooms-btn';
      btn.setAttribute('aria-label', mTxt('群聊列表', 'Task rooms'));
      btn.innerHTML = '<svg viewBox="0 0 18 18" width="15" height="15" stroke="currentColor" fill="none" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2.5" y="3.4" width="13" height="11.2" rx="2"/><path d="M7 3.4v11.2m2.3-6.8h3.4m-3.4 2.4h2"/></svg>';
      left.insertBefore(btn, left.firstChild);
    }
  }
  function scheduleCollabEnhance() {
    if (masEnhanceRaf) return;
    masEnhanceRaf = requestAnimationFrame(function () {
      masEnhanceRaf = 0;
      enhanceCollabMobile();
    });
  }

  function bindEvents() {
    var fab = $('abm-menu-fab');
    if (fab) fab.addEventListener('click', openDrawer);
    var closeBtn = $('abm-drawer-close');
    if (closeBtn) closeBtn.addEventListener('click', closeDrawer);
    var ov = $('abm-drawer-overlay');
    if (ov) {
      ov.addEventListener('click', function (ev) {
        if (ev.target === ov) closeDrawer();
      });
    }

    var dNav = $('abm-drawer-nav');
    if (dNav) {
      dNav.addEventListener('click', function (ev) {
        var btn = ev.target.closest('[data-abm-nav]');
        if (!btn) return;
        var v = btn.getAttribute('data-abm-nav');
        var realNav = document.querySelector('.sidebar .nav-item[data-view="' + v + '"]');
        closeDrawer();
        if (v === 'tasks') {
          var vt = $('view-tasks');
          if (vt) vt.classList.remove('abm-wb-open');
        }
        if (realNav) realNav.click();
        window.scrollTo({ top: 0, behavior: 'auto' });
        updateFabState(false);
      });
    }

    var dProj = $('abm-drawer-project');
    if (dProj) {
      dProj.addEventListener('change', function () {
        var topProj = $('top-project');
        if (topProj) {
          topProj.value = dProj.value;
          topProj.dispatchEvent(new Event('change', { bubbles: true }));
        }
        syncTopbarTitle();
        closeDrawer();
      });
    }

    document.querySelectorAll('[data-abm-proxy]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var targetId = btn.getAttribute('data-abm-proxy');
        closeDrawer();
        var realBtn = $(targetId);
        if (realBtn) realBtn.click();
      });
    });

    var dTheme = $('abm-drawer-theme');
    if (dTheme) {
      dTheme.addEventListener('click', function () {
        var realTheme = $('theme-toggle');
        if (realTheme) realTheme.click();
        syncDrawerMeta();
      });
    }

    var dLang = $('abm-drawer-lang');
    if (dLang) {
      dLang.addEventListener('click', function () {
        var realLang = $('lang-toggle');
        if (realLang) realLang.click();
        setTimeout(function () { syncDrawerNav(); syncDrawerMeta(); }, 20);
      });
    }

    var dPerf = $('abm-drawer-perf');
    if (dPerf) {
      dPerf.addEventListener('click', function () {
        if (typeof window.abCyclePerfMode === 'function') window.abCyclePerfMode();
        syncDrawerMeta();
      });
    }

    var sBtn = $('abm-search-btn');
    if (sBtn) {
      sBtn.addEventListener('click', function () {
        var tb = document.querySelector('.topbar');
        if (!tb) return;
        tb.classList.add('abm-search-open');
        var gq = $('global-q');
        if (gq) gq.focus();
      });
    }
    var sCancel = $('abm-search-cancel');
    if (sCancel) sCancel.addEventListener('click', closeSearchOverlay);

    var fBtn = $('abm-filter-toggle');
    if (fBtn) {
      fBtn.addEventListener('click', function () {
        var vt = $('view-tasks');
        if (vt) vt.classList.toggle('abm-filters-open');
        syncFilterButtonLabel();
      });
    }

    var wbBack = $('abm-wb-back-btn');
    if (wbBack) {
      wbBack.addEventListener('click', function () {
        var vt = $('view-tasks');
        if (vt) vt.classList.remove('abm-wb-open');
        window.scrollTo({ top: 0, behavior: 'auto' });
        updateFabState(false);
      });
    }

    var cb = $('abm-chat-backdrop');
    if (cb) cb.addEventListener('click', function () { closeChatDrawer(); closeCollabDrawers(); });

    // Delegated mobile drill-down, chat drawer & collaboration drawers
    document.addEventListener('click', function (ev) {
      if (!isMobile()) return;
      var t = ev.target;
      if (!t || !t.closest) return;

      // Mobile Chat session drawer toggle
      var toggleSide = t.closest('#cg-toggle-side');
      if (toggleSide) {
        ev.preventDefault();
        ev.stopPropagation();
        var root = $('chat-workspace-root');
        var cbd = $('abm-chat-backdrop');
        if (root) {
          var open = root.classList.toggle('abm-chat-side-open');
          if (cbd) cbd.classList.toggle('open', open);
        }
        return;
      }

      if (t.closest('.cg-sess') || t.closest('#cg-new-chat')) {
        closeChatDrawer();
      }

      // Mobile Multi-Agent Collaboration room drawer & inspector sheet
      var roomsBtn = t.closest('#abm-mas-rooms-btn');
      if (roomsBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        var wsR = document.querySelector('#mas-root .mas-workspace');
        var cbdR = $('abm-chat-backdrop');
        if (wsR) {
          wsR.classList.remove('abm-mas-insp-open');
          var openR = wsR.classList.toggle('abm-mas-rooms-open');
          if (cbdR) cbdR.classList.toggle('open', openR);
        }
        return;
      }

      var inspBtn = t.closest('#mas-inspector-toggle, [data-mas="toggle-inspector"]');
      if (inspBtn) {
        ev.preventDefault();
        ev.stopPropagation();
        var wsI = document.querySelector('#mas-root .mas-workspace');
        var cbdI = $('abm-chat-backdrop');
        if (wsI) {
          wsI.classList.remove('abm-mas-rooms-open');
          var openI = wsI.classList.toggle('abm-mas-insp-open');
          if (cbdI) cbdI.classList.toggle('open', openI);
        }
        return;
      }

      if (t.closest('.mas-workspace.abm-mas-rooms-open .mas-room') || t.closest('.mas-workspace.abm-mas-rooms-open [data-mas="new-room"]')) {
        setTimeout(closeCollabDrawers, 30);
      }

      // Mobile Task List -> Workbench drill-down
      var row = t.closest('[data-select-task]');
      if (row && !t.closest('[data-act]') && !t.closest('[data-cg-task-ctx]') && !t.closest('[data-unpin]')) {
        var vt = $('view-tasks');
        if (vt) {
          vt.classList.add('abm-wb-open');
          var titleNode = row.querySelector('.task-title');
          var bt = $('abm-wb-back-title');
          if (bt) bt.textContent = titleNode ? titleNode.textContent.trim() : '';
          window.scrollTo({ top: 0, behavior: 'auto' });
          updateFabState(false);
        }
      }
    }, true);

    ['flt-q', 'flt-project', 'flt-status'].forEach(function (id) {
      var el = $(id);
      if (el) el.addEventListener('input', syncFilterButtonLabel);
    });
    var fltH = $('flt-harness');
    if (fltH) fltH.addEventListener('click', function () { setTimeout(syncFilterButtonLabel, 20); });

    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') {
        closeDrawer();
        closeSearchOverlay();
        closeChatDrawer();
        closeCollabDrawers();
      }
    });

    document.addEventListener('scroll', onAnyScroll, { capture: true, passive: true });
    window.addEventListener('cockpit:viewchange', function (ev) {
      scheduleNavSync();
      closeChatDrawer();
      closeCollabDrawers();
      closeSearchOverlay();
      if (ev && ev.detail && ev.detail.view === 'collaboration') {
        setTimeout(scheduleCollabEnhance, 60);
      }
      setTimeout(readScrollTop, 20);
    });
    window.addEventListener('cockpit:langchange', function () {
      scheduleNavSync();
      if ($('abm-drawer-overlay') && $('abm-drawer-overlay').classList.contains('open')) syncDrawerMeta();
    });
    window.addEventListener('cockpit:projectchange', syncTopbarTitle);
    window.addEventListener('cockpit:perfchange', function () {
      if ($('abm-drawer-overlay') && $('abm-drawer-overlay').classList.contains('open')) syncDrawerMeta();
    });

    var navEl = document.querySelector('.sidebar .nav');
    if (navEl && window.MutationObserver) {
      new MutationObserver(scheduleNavSync).observe(navEl, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ['class'],
        characterData: true
      });
    }

    var masRoot = $('mas-root');
    if (masRoot && window.MutationObserver) {
      masObserver = new MutationObserver(function () {
        if (isMobile()) scheduleCollabEnhance();
      });
      masObserver.observe(masRoot, { childList: true, subtree: true });
    }
  }

  function init() {
    if (window.__abMobileShellInit) return;
    window.__abMobileShellInit = true;
    mountShell();
    bindEvents();
    syncDrawerNav();
    readScrollTop();
  }

  window.abMobileInit = init;
  window.abMobileSyncNav = scheduleNavSync;
})();
