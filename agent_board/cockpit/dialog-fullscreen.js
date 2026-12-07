// 浏览器区域全屏（非系统显示器 Fullscreen API）：统一驱动「AI 对话交接」与「多Agent协作」对话框。
(function () {
  'use strict';

  var activeTarget = '';
  var chatSnapshot = null;
  var collabInspOpen = false;

  function isZh() {
    if (typeof state !== 'undefined' && state && state.lang) {
      return state.lang !== 'en';
    }
    var lang = (document.documentElement.lang || '').toLowerCase();
    return lang.indexOf('zh') === 0;
  }

  function fsLabel(active) {
    if (active) {
      return isZh() ? '退出全屏 (Esc)' : 'Exit fullscreen (Esc)';
    }
    return isZh() ? '浏览器区域全屏' : 'Viewport fullscreen';
  }

  function fsIconSvg(active) {
    // 四角外扩 / 四角内收：在 14-15px 极简按钮下辨识度最高，进出状态一眼可分。
    var path = active
      ? '<path d="M6.2 2.8v2.7a.7.7 0 0 1-.7.7H2.8M13.2 6.2h-2.7a.7.7 0 0 1-.7-.7V2.8M9.8 13.2v-2.7a.7.7 0 0 1 .7-.7h2.7M2.8 9.8h2.7a.7.7 0 0 1 .7.7v2.7"/>'
      : '<path d="M2.8 6.2V3.5a.7.7 0 0 1 .7-.7h2.7M9.8 2.8h2.7a.7.7 0 0 1 .7.7v2.7M13.2 9.8v2.7a.7.7 0 0 1-.7.7H9.8M6.2 13.2H3.5a.7.7 0 0 1-.7-.7V9.8"/>';
    return '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round">' + path + '</svg>';
  }

  function collabPanelIconSvg(collapsed) {
    var path = collapsed
      ? '<rect x="2.2" y="2.8" width="11.6" height="10.4" rx="1.8"/><path d="M6.2 2.8v10.4"/>'
      : '<rect x="2.2" y="2.8" width="11.6" height="10.4" rx="1.8"/><path d="M9.8 2.8v10.4"/>';
    return '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">' + path + '</svg>';
  }

  function isMobileViewport() {
    return !!(window.matchMedia && window.matchMedia('(max-width: 860px)').matches);
  }

  function captureNearBottom(target) {
    var box = document.getElementById(target === 'chat' ? 'cg-thread-wrap' : 'mas-messages');
    if (!box) return null;
    var dist = box.scrollHeight - box.scrollTop - box.clientHeight;
    return { box: box, nearBottom: dist < 80 };
  }

  function restoreNearBottom(snap) {
    if (!snap || !snap.nearBottom || !snap.box) return;
    requestAnimationFrame(function () {
      if (snap.box && snap.box.isConnected) {
        snap.box.scrollTop = snap.box.scrollHeight;
      }
    });
  }

  function syncCollabInspectorButton(open) {
    var btn = document.getElementById('mas-inspector-toggle');
    if (!btn) return;
    var collapsed = !open;
    var lbl = collapsed
      ? (isZh() ? '展开工作空间' : 'Expand workspace')
      : (isZh() ? '收起工作空间' : 'Collapse workspace');
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
    btn.innerHTML = collabPanelIconSvg(collapsed);
    btn.title = lbl;
    btn.setAttribute('aria-label', lbl);
  }

  function applyCollabFullscreenInspector() {
    if (activeTarget !== 'collaboration') return;
    var ws = document.getElementById('mas-workspace');
    var insp = document.getElementById('mas-inspector');
    if (ws) ws.classList.toggle('ab-fs-insp-open', collabInspOpen);
    if (insp && !isMobileViewport()) {
      insp.hidden = !collabInspOpen;
      if (collabInspOpen && typeof window.__masRefreshInspector === 'function') {
        window.__masRefreshInspector();
      }
    }
    syncCollabInspectorButton(collabInspOpen);
  }

  function syncButton(id, target, activeCls) {
    var btn = document.getElementById(id);
    if (!btn) return;
    var on = activeTarget === target;
    var lbl = fsLabel(on);
    btn.innerHTML = fsIconSvg(on);
    btn.classList.toggle(activeCls, on);
    btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    btn.title = lbl;
    btn.setAttribute('aria-label', lbl);
  }

  function abDialogFsSync() {
    syncButton('cg-toggle-fullscreen', 'chat', 'active');
    syncButton('mas-toggle-fullscreen', 'collaboration', 'is-active');
    if (activeTarget === 'collaboration') {
      applyCollabFullscreenInspector();
    }
  }

  function enterChatFullscreen() {
    var root = document.getElementById('chat-workspace-root');
    if (typeof cgState !== 'undefined' && cgState) {
      chatSnapshot = {
        sidebarCollapsed: !!cgState.sidebarCollapsed,
        rightCollapsed: !!cgState.rightCollapsed
      };
      cgState.sidebarCollapsed = true;
      cgState.rightCollapsed = true;
    }
    if (root) {
      root.classList.add('sidebar-collapsed', 'right-collapsed');
      root.classList.remove('abm-chat-side-open');
    }
    if (typeof cgSyncChromeButtons === 'function') cgSyncChromeButtons();
  }

  function exitChatFullscreen() {
    var root = document.getElementById('chat-workspace-root');
    if (typeof cgState !== 'undefined' && cgState && chatSnapshot) {
      cgState.sidebarCollapsed = !!chatSnapshot.sidebarCollapsed;
      cgState.rightCollapsed = !!chatSnapshot.rightCollapsed;
      if (root) {
        root.classList.toggle('sidebar-collapsed', cgState.sidebarCollapsed);
        root.classList.toggle('right-collapsed', cgState.rightCollapsed);
      }
    }
    chatSnapshot = null;
    if (typeof cgSyncChromeButtons === 'function') cgSyncChromeButtons();
  }

  function enterCollabFullscreen() {
    collabInspOpen = false;
    var ws = document.getElementById('mas-workspace');
    if (ws) {
      ws.classList.remove('abm-mas-rooms-open', 'abm-mas-insp-open');
    }
    applyCollabFullscreenInspector();
  }

  function exitCollabFullscreen() {
    collabInspOpen = false;
    var ws = document.getElementById('mas-workspace');
    var insp = document.getElementById('mas-inspector');
    if (ws) ws.classList.remove('ab-fs-insp-open');
    // 恢复协作工作区真实持久化折叠态，不污染 localStorage 偏好。
    var realCollapsed = !!(ws && ws.classList.contains('is-inspector-collapsed'));
    if (insp) {
      insp.hidden = realCollapsed;
      if (!realCollapsed && typeof window.__masRefreshInspector === 'function') {
        window.__masRefreshInspector();
      }
    }
    syncCollabInspectorButton(!realCollapsed);
  }

  function abDialogFsEnter(target) {
    if (target !== 'chat' && target !== 'collaboration') return;
    if (activeTarget === target) {
      abDialogFsSync();
      return;
    }
    if (activeTarget) abDialogFsExit();
    var scrollSnap = captureNearBottom(target);
    activeTarget = target;
    document.documentElement.classList.add('ab-dialog-fs');
    document.documentElement.setAttribute('data-dialog-fs', target);
    if (target === 'chat') enterChatFullscreen();
    else enterCollabFullscreen();
    abDialogFsSync();
    restoreNearBottom(scrollSnap);
  }

  function abDialogFsExit(onlyTarget) {
    if (!activeTarget) return;
    if (onlyTarget && activeTarget !== onlyTarget) return;
    var prev = activeTarget;
    var scrollSnap = captureNearBottom(prev);
    activeTarget = '';
    document.documentElement.classList.remove('ab-dialog-fs');
    document.documentElement.removeAttribute('data-dialog-fs');
    if (prev === 'chat') exitChatFullscreen();
    else if (prev === 'collaboration') exitCollabFullscreen();
    abDialogFsSync();
    restoreNearBottom(scrollSnap);
  }

  function abDialogFsToggle(target) {
    if (activeTarget === target) abDialogFsExit(target);
    else abDialogFsEnter(target);
  }

  function hasBlockingOverlayForEsc() {
    if (document.querySelector('#modal-root.open, #claim-drawer.open, .ob-overlay.open, .abm-drawer-overlay.open, .abm-search-overlay.open, .at-modal-backdrop')) return true;
    if (document.querySelector('.ui-sel.is-open')) return true;
    if (document.querySelector('[data-cg-edit-ta], #mas-edit-ta')) return true;
    var hMenu = document.getElementById('cg-harness-menu');
    if (hMenu && !hMenu.hidden) return true;
    var mMenu = document.getElementById('mas-mention-menu');
    if (mMenu && !mMenu.hidden) return true;
    var rcDrawer = document.getElementById('rc-drawer');
    if (rcDrawer && !rcDrawer.hidden) return true;
    var chatRoot = document.getElementById('chat-workspace-root');
    if (chatRoot && chatRoot.classList.contains('abm-chat-side-open')) return true;
    var masWs = document.getElementById('mas-workspace');
    if (masWs && (masWs.classList.contains('abm-mas-rooms-open') || masWs.classList.contains('abm-mas-insp-open'))) return true;
    if (typeof cgState !== 'undefined' && cgState && cgState.previewReturn) return true;
    if (typeof acpChatUi !== 'undefined' && acpChatUi && acpChatUi.phase === 'transfer') return true;
    return false;
  }

  // 捕获阶段监听点击：即便是多Agent协作运行态（busy=true）也始终允许立即进出全屏。
  document.addEventListener('click', function (ev) {
    var t = ev.target;
    if (!t || !t.closest) return;

    var fsBtn = t.closest('[data-dialog-fs-toggle]');
    if (fsBtn) {
      ev.preventDefault();
      ev.stopImmediatePropagation();
      abDialogFsToggle(fsBtn.getAttribute('data-dialog-fs-toggle') || '');
      return;
    }

    // 多Agent协作全屏态下按需展开/收起右侧工作空间，不改写用户常规视图的 localStorage 折叠偏好。
    if (activeTarget === 'collaboration' && !isMobileViewport()) {
      var inspToggle = t.closest('#mas-inspector-toggle, [data-mas="toggle-inspector"]');
      if (inspToggle) {
        ev.preventDefault();
        ev.stopImmediatePropagation();
        collabInspOpen = !collabInspOpen;
        applyCollabFullscreenInspector();
        return;
      }
      var openPicker = t.closest('[data-mas-ctx="open-picker"]');
      if (openPicker && !collabInspOpen) {
        collabInspOpen = true;
        applyCollabFullscreenInspector();
      }
    }
  }, true);

  document.addEventListener('keydown', function (ev) {
    if (!activeTarget || ev.defaultPrevented || ev.key !== 'Escape' || ev.isComposing || ev.keyCode === 229) return;
    if (ev.altKey || ev.ctrlKey || ev.metaKey) return;
    if (hasBlockingOverlayForEsc()) return;
    ev.preventDefault();
    abDialogFsExit();
  }, true);

  window.addEventListener('cockpit:viewchange', function (ev) {
    var nextView = ev && ev.detail ? ev.detail.view : '';
    if (activeTarget && nextView !== activeTarget) {
      abDialogFsExit();
    } else {
      abDialogFsSync();
    }
  });

  window.addEventListener('cockpit:langchange', function () {
    abDialogFsSync();
  });

  window.abDialogFsToggle = abDialogFsToggle;
  window.abDialogFsEnter = abDialogFsEnter;
  window.abDialogFsExit = abDialogFsExit;
  window.abDialogFsSync = abDialogFsSync;
  window.abDialogFsState = function () {
    return { active: !!activeTarget, target: activeTarget };
  };
})();
