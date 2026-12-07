(function() {
  'use strict';
  if (window.__uiSelectEnhanceLoaded) return;
  window.__uiSelectEnhanceLoaded = true;

  var CHEVRON_SVG = '<svg class="ui-sel-caret" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6l4 4 4-4"/></svg>';
  var CHECK_SVG = '<svg class="ui-sel-check" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3.5 8.5l3 3 6-6.5"/></svg>';

  var activeState = null; // { sel, wrap, trigger, menu, hiIdx, opts }
  var typeBuf = '';
  var typeTimer = null;

  function shouldSkip(sel) {
    if (!sel || sel.nodeName !== 'SELECT') return true;
    if (sel.multiple || (sel.size && sel.size > 1)) return true;
    if (sel.hasAttribute('data-native-select')) return true;
    if (sel.hasAttribute('hidden') || sel.getAttribute('aria-hidden') === 'true') return true;
    return false;
  }

  function currentLabel(sel) {
    var idx = sel.selectedIndex;
    if (idx >= 0 && sel.options[idx]) return sel.options[idx].textContent || sel.options[idx].label || '';
    if (sel.options.length > 0) return sel.options[0].textContent || '';
    return '';
  }

  function syncWrapper(sel) {
    var wrap = sel._uiSelWrap;
    if (!wrap) return;
    var trigger = sel._uiSelTrigger;
    var valEl = sel._uiSelVal;
    if (valEl) valEl.textContent = currentLabel(sel);
    var locked = sel.getAttribute('data-global-locked') === '1';
    if (locked) wrap.setAttribute('data-global-locked', '1');
    else wrap.removeAttribute('data-global-locked');
    wrap.classList.toggle('is-scoped', sel.classList.contains('is-scoped'));
    if (trigger) {
      trigger.disabled = !!sel.disabled;
      if (sel.title) trigger.title = sel.title;
      else trigger.removeAttribute('title');
    }
    if (sel.disabled && activeState && activeState.sel === sel) {
      closeMenu(false);
    }
    var hidden = sel.hasAttribute('hidden') || sel.style.display === 'none';
    wrap.style.display = hidden ? 'none' : '';
    if (activeState && activeState.sel === sel) {
      renderMenuItems(activeState);
      positionMenu(activeState);
    }
  }
  window.uiSelectSync = syncWrapper;

  function ensureZoomFixStyles() {
    if (document.getElementById('ui-sel-zoom-fix')) return;
    var st = document.createElement('style');
    st.id = 'ui-sel-zoom-fix';
    st.textContent =
      '.filterbar{align-items:center}' +
      '.filterbar .btn{flex:0 0 auto;white-space:nowrap}' +
      '.modal.card-zoom .filterbar .ui-sel[data-for="flt-size"]{flex:0 0 auto;width:96px;min-width:88px;max-width:110px}' +
      '.ui-sel>.ui-sel{display:contents}';
    if (document.head) document.head.appendChild(st);
  }

  function enhanceSelect(sel) {
    if (sel._uiSelWrap || shouldSkip(sel)) return;
    var parent = sel.parentNode;
    if (!parent) return;

    // 复用已由 cloneNode(true) 复制出来的 .ui-sel 容器，避免卡片最大化弹窗内出现双层下拉按钮错位
    var wrap = (parent.classList && parent.classList.contains('ui-sel')) ? parent : null;
    var trigger = null;
    if (wrap) {
      wrap.classList.remove('is-open');
      var directBtns = [];
      for (var ci = 0; ci < wrap.children.length; ci++) {
        var ch = wrap.children[ci];
        if (ch.classList && ch.classList.contains('ui-sel-trigger')) directBtns.push(ch);
      }
      trigger = directBtns[0] || null;
      if (trigger) trigger.setAttribute('aria-expanded', 'false');
      for (var ri = 1; ri < directBtns.length; ri++) {
        directBtns[ri].parentNode.removeChild(directBtns[ri]);
      }
    } else {
      wrap = document.createElement('span');
      wrap.className = 'ui-sel';
      if (sel.id) wrap.setAttribute('data-for', sel.id);
      parent.insertBefore(wrap, sel);
      wrap.appendChild(sel);
    }

    if (!trigger) {
      trigger = document.createElement('button');
      trigger.type = 'button';
      trigger.className = 'ui-sel-trigger';
      trigger.setAttribute('aria-haspopup', 'listbox');
      trigger.setAttribute('aria-expanded', 'false');
      trigger.innerHTML = '<span class="ui-sel-val"></span>' + CHEVRON_SVG;
      wrap.appendChild(trigger);
    }

    sel.classList.add('ui-sel-native');
    sel.tabIndex = -1;

    sel._uiSelWrap = wrap;
    sel._uiSelTrigger = trigger;
    sel._uiSelVal = trigger.querySelector('.ui-sel-val');

    syncWrapper(sel);

    if (!trigger._uiSelBound) {
      trigger._uiSelBound = true;
      trigger.addEventListener('click', function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        if (sel.disabled) return;
        if (activeState && activeState.sel === sel) {
          closeMenu(true);
        } else {
          openMenu(sel);
        }
      });

      trigger.addEventListener('keydown', function(ev) {
        if (sel.disabled) return;
        if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp' || ev.key === 'Enter' || ev.key === ' ') {
          ev.preventDefault();
          if (!activeState || activeState.sel !== sel) openMenu(sel);
        }
      });
    }

    if (!sel._uiSelChangeBound) {
      sel._uiSelChangeBound = true;
      sel.addEventListener('change', function() {
        syncWrapper(sel);
        var modal = wrap.closest ? wrap.closest('.modal.card-zoom') : null;
        var targetId = modal ? wrap.getAttribute('data-for') : '';
        if (targetId) {
          var orig = document.getElementById(targetId);
          if (orig && orig !== sel && orig.value !== sel.value) {
            orig.value = sel.value;
            orig.dispatchEvent(new Event('change', { bubbles: true }));
          }
        }
      });
    }
  }

  function closeMenu(refocus) {
    if (!activeState) return;
    var st = activeState;
    activeState = null;
    st.wrap.classList.remove('is-open');
    st.trigger.setAttribute('aria-expanded', 'false');
    if (st.menu && st.menu.parentNode) st.menu.parentNode.removeChild(st.menu);
    if (refocus && st.trigger && typeof st.trigger.focus === 'function') {
      try { st.trigger.focus({ preventScroll: true }); } catch (e) { st.trigger.focus(); }
    }
  }

  function renderMenuItems(st) {
    var sel = st.sel;
    var menu = st.menu;
    menu.innerHTML = '';
    st.opts = [];
    var selectedIdx = sel.selectedIndex;

    function addOption(opt, idx, groupDisabled) {
      var isDis = !!(opt.disabled || groupDisabled);
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'ui-sel-opt' + (idx === selectedIdx ? ' is-selected' : '');
      btn.setAttribute('role', 'option');
      btn.setAttribute('aria-selected', idx === selectedIdx ? 'true' : 'false');
      btn.disabled = isDis;
      btn.innerHTML = '<span class="ui-sel-opt-text"></span>' + CHECK_SVG;
      btn.querySelector('.ui-sel-opt-text').textContent = opt.textContent || opt.label || '';
      btn.addEventListener('click', function(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        if (isDis) return;
        selectIndex(st, idx);
      });
      menu.appendChild(btn);
      st.opts.push({ btn: btn, idx: idx, disabled: isDis, text: (opt.textContent || '').trim().toLowerCase() });
    }

    var children = sel.children;
    var optIdx = 0;
    for (var i = 0; i < children.length; i++) {
      var ch = children[i];
      if (ch.nodeName === 'OPTGROUP') {
        var grpLbl = document.createElement('div');
        grpLbl.className = 'ui-sel-group-lbl';
        grpLbl.textContent = ch.label || '';
        menu.appendChild(grpLbl);
        var gOpts = ch.children;
        for (var j = 0; j < gOpts.length; j++) {
          if (gOpts[j].nodeName === 'OPTION') {
            addOption(gOpts[j], optIdx++, !!ch.disabled);
          }
        }
      } else if (ch.nodeName === 'OPTION') {
        addOption(ch, optIdx++, false);
      }
    }

    if (!st.opts.length) {
      var empty = document.createElement('div');
      empty.className = 'ui-sel-empty';
      empty.textContent = 'No options';
      menu.appendChild(empty);
    }
    st.hiIdx = selectedIdx >= 0 ? selectedIdx : 0;
  }

  function positionMenu(st) {
    var rect = st.trigger.getBoundingClientRect();
    var menu = st.menu;
    var vw = window.innerWidth;
    var vh = window.innerHeight;
    var gap = 6;

    menu.style.minWidth = Math.max(rect.width, 160) + 'px';
    menu.style.left = '0px';
    menu.style.top = '0px';
    menu.style.bottom = 'auto';

    var mRect = menu.getBoundingClientRect();
    var mW = Math.min(mRect.width, vw - 16);
    var mH = mRect.height;

    var left = rect.left;
    if (left + mW > vw - 8) left = Math.max(8, rect.right - mW);
    if (left < 8) left = 8;
    menu.style.left = Math.round(left) + 'px';

    var spaceBelow = vh - rect.bottom - gap - 8;
    var spaceAbove = rect.top - gap - 8;
    if (spaceBelow >= mH || spaceBelow >= spaceAbove) {
      menu.style.top = Math.round(rect.bottom + gap) + 'px';
      menu.style.bottom = 'auto';
      menu.style.maxHeight = Math.max(120, Math.min(320, spaceBelow)) + 'px';
    } else {
      menu.style.top = 'auto';
      menu.style.bottom = Math.round(vh - rect.top + gap) + 'px';
      menu.style.maxHeight = Math.max(120, Math.min(320, spaceAbove)) + 'px';
    }
  }

  function setHighlight(st, idx) {
    if (!st.opts.length) return;
    st.opts.forEach(function(item) { item.btn.classList.remove('is-hi'); });
    if (idx < 0 || idx >= st.opts.length) return;
    st.hiIdx = idx;
    var target = st.opts[idx].btn;
    target.classList.add('is-hi');
    if (typeof target.scrollIntoView === 'function') {
      target.scrollIntoView({ block: 'nearest' });
    }
  }

  function selectIndex(st, idx) {
    var sel = st.sel;
    var changed = sel.selectedIndex !== idx;
    sel.selectedIndex = idx;
    syncWrapper(sel);
    closeMenu(true);
    if (changed) {
      sel.dispatchEvent(new Event('input', { bubbles: true }));
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    }
  }

  function openMenu(sel) {
    closeMenu(false);
    var wrap = sel._uiSelWrap;
    var trigger = sel._uiSelTrigger;
    if (!wrap || !trigger) return;

    var menu = document.createElement('div');
    menu.className = 'ui-sel-menu';
    menu.setAttribute('role', 'listbox');
    document.body.appendChild(menu);

    var st = { sel: sel, wrap: wrap, trigger: trigger, menu: menu, hiIdx: sel.selectedIndex, opts: [] };
    activeState = st;
    wrap.classList.add('is-open');
    trigger.setAttribute('aria-expanded', 'true');

    renderMenuItems(st);
    positionMenu(st);

    var selItem = st.opts[sel.selectedIndex];
    if (selItem && selItem.btn && typeof selItem.btn.scrollIntoView === 'function') {
      selItem.btn.scrollIntoView({ block: 'nearest' });
    }
  }

  function moveHighlight(st, delta) {
    if (!st.opts.length) return;
    var n = st.opts.length;
    var cur = st.hiIdx;
    for (var step = 0; step < n; step++) {
      cur = (cur + delta + n) % n;
      if (!st.opts[cur].disabled) {
        setHighlight(st, cur);
        return;
      }
    }
  }

  // Global listeners
  document.addEventListener('click', function(ev) {
    if (!activeState) return;
    if (activeState.wrap.contains(ev.target) || activeState.menu.contains(ev.target)) return;
    closeMenu(false);
  });

  document.addEventListener('keydown', function(ev) {
    if (!activeState) return;
    var st = activeState;
    if (ev.key === 'Escape') {
      ev.preventDefault();
      closeMenu(true);
    } else if (ev.key === 'ArrowDown') {
      ev.preventDefault();
      moveHighlight(st, 1);
    } else if (ev.key === 'ArrowUp') {
      ev.preventDefault();
      moveHighlight(st, -1);
    } else if (ev.key === 'Home') {
      ev.preventDefault();
      setHighlight(st, 0);
    } else if (ev.key === 'End') {
      ev.preventDefault();
      setHighlight(st, st.opts.length - 1);
    } else if (ev.key === 'Enter' || ev.key === ' ') {
      ev.preventDefault();
      var item = st.opts[st.hiIdx];
      if (item && !item.disabled) selectIndex(st, item.idx);
    } else if (ev.key === 'Tab') {
      closeMenu(false);
    } else if (ev.key.length === 1 && !ev.ctrlKey && !ev.metaKey && !ev.altKey) {
      typeBuf += ev.key.toLowerCase();
      clearTimeout(typeTimer);
      typeTimer = setTimeout(function() { typeBuf = ''; }, 500);
      var hit = st.opts.findIndex(function(o) { return !o.disabled && o.text.indexOf(typeBuf) === 0; });
      if (hit >= 0) setHighlight(st, hit);
    }
  });

  window.addEventListener('resize', function() {
    if (activeState) positionMenu(activeState);
  });

  var _scrollPosRaf = 0;
  window.addEventListener('scroll', function(ev) {
    if (!activeState) return;
    if (ev.target && activeState.menu && activeState.menu.contains(ev.target)) return;
    if (_scrollPosRaf) return;
    _scrollPosRaf = (window.requestAnimationFrame || function(fn) { return setTimeout(fn, 16); })(function() {
      _scrollPosRaf = 0;
      if (activeState) positionMenu(activeState);
    });
  }, true);

  // Sync programmatic .value = ... changes
  try {
    var valDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value');
    if (valDesc && valDesc.set && valDesc.get) {
      Object.defineProperty(HTMLSelectElement.prototype, 'value', {
        configurable: true,
        enumerable: valDesc.enumerable,
        get: function() { return valDesc.get.call(this); },
        set: function(v) {
          valDesc.set.call(this, v);
          if (this._uiSelWrap) syncWrapper(this);
        }
      });
    }
  } catch (e) {}

  function scanAll(root) {
    if (!root || root.nodeType !== 1) return;
    if (root.nodeName === 'SELECT') enhanceSelect(root);
    var sels = root.querySelectorAll ? root.querySelectorAll('select') : [];
    for (var i = 0; i < sels.length; i++) enhanceSelect(sels[i]);
  }

  function startObserver() {
    ensureZoomFixStyles();
    scanAll(document.body);
    if (typeof MutationObserver !== 'function') return;
    var pendingSync = new Set();
    var rafScheduled = false;
    function flushSync() {
      rafScheduled = false;
      pendingSync.forEach(syncWrapper);
      pendingSync.clear();
    }
    var obs = new MutationObserver(function(mutations) {
      for (var i = 0; i < mutations.length; i++) {
        var m = mutations[i];
        if (m.type === 'childList') {
          var selAncestor = m.target && m.target.closest ? m.target.closest('select') : null;
          if (selAncestor && selAncestor._uiSelWrap) pendingSync.add(selAncestor);
          for (var j = 0; j < m.addedNodes.length; j++) {
            var n = m.addedNodes[j];
            if (n.nodeType !== 1) continue;
            if (n.classList && n.classList.contains('fx-ripple')) continue;
            if (n.nodeName === 'SELECT' || (n.querySelector && n.querySelector('select'))) scanAll(n);
          }
        } else if (m.type === 'attributes') {
          if (m.target && m.target.nodeName === 'SELECT' && m.target._uiSelWrap) {
            pendingSync.add(m.target);
          }
        }
      }
      if (pendingSync.size && !rafScheduled) {
        rafScheduled = true;
        (window.requestAnimationFrame || setTimeout)(flushSync, 16);
      }
    });
    obs.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ['disabled', 'hidden', 'title', 'selected', 'data-global-locked']
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', startObserver);
  } else {
    startObserver();
  }
})();
