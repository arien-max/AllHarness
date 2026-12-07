// 通用矢量图标跟随视觉资源内联，供工具栏和状态徽标复用。
document.body.insertAdjacentHTML('afterbegin', `<svg class="ui-icon-sprite" width="0" height="0" aria-hidden="true" focusable="false">
<symbol id="ui-sync" viewBox="0 0 18 18"><path d="M4 7a5.3 5.3 0 0 1 8.8-2l1.35 1.3m0-3v3h-3M14 11a5.3 5.3 0 0 1-8.8 2l-1.35-1.3m0 3v-3h3"/><circle cx="9" cy="9" r="1.15" fill="currentColor" stroke="none"/></symbol>
<symbol id="ui-refresh" viewBox="0 0 18 18"><path d="M14.2 8a5.3 5.3 0 1 0-1.25 4.55m1.25-8.2V8h-3.65"/></symbol>
<symbol id="ui-power-restart" viewBox="0 0 18 18"><path d="M9 2.6v4.6"/><path d="M5.4 4.8a5.4 5.4 0 1 0 7.2 0"/></symbol>
<symbol id="ui-clock" viewBox="0 0 18 18"><circle cx="9" cy="9" r="5.8"/><path d="M9 5.6v3.5l2.3 1.35"/></symbol>
<symbol id="ui-link-off" viewBox="0 0 18 18"><path d="m3 3 12 12M7.7 5.4l1.5-1.5a3.3 3.3 0 0 1 4.7 4.7l-1.4 1.4M5.5 8l-1.4 1.4a3.3 3.3 0 0 0 4.7 4.7l1.4-1.4"/></symbol>
<symbol id="ui-plus" viewBox="0 0 18 18"><path d="M9 3.8v10.4M3.8 9h10.4"/></symbol>
<symbol id="ui-close" viewBox="0 0 18 18"><path d="m4.5 4.5 9 9m0-9-9 9"/></symbol>
<symbol id="ui-panel-left" viewBox="0 0 18 18"><rect x="2.5" y="3.4" width="13" height="11.2" rx="2"/><path d="M7 3.4v11.2m2.3-6.8h3.4m-3.4 2.4h2"/></symbol>
<symbol id="ui-moon" viewBox="0 0 18 18"><path d="M14.9 10.8A6 6 0 1 1 7.25 3.1a4.65 4.65 0 0 0 7.65 7.7Z"/></symbol>
<symbol id="ui-sun" viewBox="0 0 18 18"><circle cx="9" cy="9" r="2.8"/><path d="M9 2v1.6m0 10.8V16M2 9h1.6m10.8 0H16M4.1 4.1l1.1 1.1m7.6 7.6 1.1 1.1m0-9.8-1.1 1.1m-7.6 7.6-1.1 1.1"/></symbol>
<symbol id="ui-lang" viewBox="0 0 18 18"><circle cx="9" cy="9" r="6.6"/><path d="M2.6 9h12.8M9 2.4c1.9 2 2.9 4.2 2.9 6.6S10.9 13.6 9 15.6C7.1 13.6 6.1 11.4 6.1 9S7.1 4.4 9 2.4Z"/></symbol>
<symbol id="ui-model" viewBox="0 0 18 18"><path d="M3.4 5h2.5m2.9 0h5.8M3.4 9h5.8m2.9 0h2.5m-11.2 4h2.5m2.9 0h5.8M6 3.5v3m3.1 1v3M6 11.5v3"/></symbol>
<symbol id="ui-guide" viewBox="0 0 18 18"><path d="M9 5v9.1m0-9.1a6.2 6.2 0 0 0-6-1.2v9a6.4 6.4 0 0 1 6 1.3 6.4 6.4 0 0 1 6-1.3v-9A6.2 6.2 0 0 0 9 5Z"/></symbol>
<symbol id="ui-folder" viewBox="0 0 18 18"><path d="M2.5 6a1.6 1.6 0 0 1 1.6-1.6h3l1.7 1.8h5.1A1.6 1.6 0 0 1 15.5 7.8v4.5a1.6 1.6 0 0 1-1.6 1.6H4.1a1.6 1.6 0 0 1-1.6-1.6Z"/></symbol>
<symbol id="ui-grid" viewBox="0 0 18 18"><rect x="3.2" y="3.2" width="4.2" height="4.2" rx=".9"/><rect x="10.6" y="3.2" width="4.2" height="4.2" rx=".9"/><rect x="3.2" y="10.6" width="4.2" height="4.2" rx=".9"/><rect x="10.6" y="10.6" width="4.2" height="4.2" rx=".9"/></symbol>
<symbol id="ui-share" viewBox="0 0 18 18"><circle cx="4.4" cy="9" r="1.7"/><circle cx="13.2" cy="4.4" r="1.7"/><circle cx="13.2" cy="13.6" r="1.7"/><path d="m6 8.2 5.6-3m-5.6 4.6 5.6 3"/></symbol>
<symbol id="ui-copy" viewBox="0 0 18 18"><rect x="6.3" y="6.3" width="8.3" height="8.3" rx="1.6"/><path d="M11.6 4.5a1.5 1.5 0 0 0-1.5-1.1H5a1.6 1.6 0 0 0-1.6 1.6v5.1a1.5 1.5 0 0 0 1.1 1.5"/></symbol>
<symbol id="ui-chat" viewBox="0 0 18 18"><path d="M3 4.7A1.7 1.7 0 0 1 4.7 3h8.6A1.7 1.7 0 0 1 15 4.7v5.6a1.7 1.7 0 0 1-1.7 1.7H7l-4 2.9Z"/><path d="M6.3 6.6h5.4m-5.4 2.5h3.4"/></symbol>
<symbol id="ui-inbox" viewBox="0 0 18 18"><path d="M3 11V6l1.8-2.5h8.4L15 6v7a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 3 13v-2Z"/><path d="M3 9.3h3.1l1.4 1.9h3l1.4-1.9H15"/></symbol>
<symbol id="ui-back" viewBox="0 0 18 18"><path d="m8.4 4.3-4.7 4.7 4.7 4.7M4 9h10.3"/></symbol>
<symbol id="ui-open" viewBox="0 0 18 18"><path d="M8.5 4H14v5.5M14 4l-6.4 6.4M11.5 10.8v3.4H3.8V6.5h3.4"/></symbol>
<symbol id="ui-check" viewBox="0 0 18 18"><path d="m4 9.3 3.4 3.4L14 5.8"/></symbol>
<symbol id="ui-check-circle" viewBox="0 0 18 18"><circle cx="9" cy="9" r="6"/><path d="m6.2 9.2 2 2 3.8-4.2"/></symbol>
<symbol id="ui-ban" viewBox="0 0 18 18"><circle cx="9" cy="9" r="5.8"/><path d="m4.9 4.9 8.2 8.2"/></symbol>
<symbol id="ui-sparkles" viewBox="0 0 18 18"><path d="M9 2.6 10.3 6.2 13.9 7.5 10.3 8.8 9 12.4 7.7 8.8 4.1 7.5 7.7 6.2Z"/><path d="M14.2 11.4 14.8 13 16.4 13.6 14.8 14.2 14.2 15.8 13.6 14.2 12 13.6 13.6 13Z"/></symbol>
<symbol id="ui-bolt" viewBox="0 0 18 18"><path d="M10.1 2.4 4.4 10h4.3l-.8 5.6 5.7-7.6H9.3Z"/></symbol>
<symbol id="ui-link" viewBox="0 0 18 18"><path d="M7.6 10.4a3.3 3.3 0 0 0 4.7 0l2-2a3.3 3.3 0 0 0-4.7-4.7l-1.1 1.1"/><path d="M10.4 7.6a3.3 3.3 0 0 0-4.7 0l-2 2a3.3 3.3 0 0 0 4.7 4.7l1.1-1.1"/></symbol>
<symbol id="ui-alert" viewBox="0 0 18 18"><path d="M9 3.1 2.6 14.2h12.8Z"/><path d="M9 7.2v3.3"/><circle cx="9" cy="12.3" r=".7" fill="currentColor" stroke="none"/></symbol>
<symbol id="ui-file-text" viewBox="0 0 18 18"><path d="M4.6 2.8h5.7l3.1 3.1v9.3a1.3 1.3 0 0 1-1.3 1.3H4.6a1.3 1.3 0 0 1-1.3-1.3V4.1a1.3 1.3 0 0 1 1.3-1.3Z"/><path d="M10.1 2.8v3.3h3.3M6 9.3h6M6 12h4.2"/></symbol>
<symbol id="ui-pin" viewBox="0 0 18 18"><path d="M6.4 3.4h5.2l-.9 4 2.1 2.1v1.2H5.2V9.5l2.1-2.1Z"/><path d="M9 10.7v4.6"/></symbol>
<symbol id="ui-thumbs-up" viewBox="0 0 18 18"><path d="M5.6 8.2v6.6H3.4V8.2Zm0 0 2.5-4.7a1.3 1.3 0 0 1 2.3.8v2.7h3.3a1.4 1.4 0 0 1 1.4 1.6l-.8 4.6a1.5 1.5 0 0 1-1.5 1.3H5.6"/></symbol>
<symbol id="ui-search" viewBox="0 0 18 18"><circle cx="8" cy="8" r="4.6"/><path d="m11.5 11.5 3.4 3.4"/></symbol>
<symbol id="ui-plug" viewBox="0 0 18 18"><path d="M7 3v3m4-3v3M5.4 6h7.2v2.4a3.6 3.6 0 0 1-7.2 0ZM9 12v3.2"/></symbol>
<symbol id="ui-clipboard" viewBox="0 0 18 18"><rect x="4" y="3.8" width="10" height="11.6" rx="1.6"/><path d="M6.8 3.8a1.4 1.4 0 0 1 1.4-1.3h1.6a1.4 1.4 0 0 1 1.4 1.3v.9H6.8Z"/><path d="M6.5 8.5h5M6.5 11.4h3.5"/></symbol>
<symbol id="ui-wrench" viewBox="0 0 18 18"><path d="M11.8 3.2a3.6 3.6 0 0 0-4.6 4.6L3 12a2.1 2.1 0 0 0 3 3l4.2-4.2a3.6 3.6 0 0 0 4.6-4.6l-2.3 2.3-2.1-.7-.7-2.1Z"/></symbol>
<symbol id="ui-arrow-right" viewBox="0 0 18 18"><path d="M3.8 9h10.4M10 4.8 14.2 9 10 13.2"/></symbol>
<symbol id="ui-pause" viewBox="0 0 18 18"><path d="M6.2 4.2v9.6M11.8 4.2v9.6"/></symbol>
<symbol id="ui-fast-forward" viewBox="0 0 18 18"><path d="m3.5 5 5 4-5 4Zm6.2 0 5 4-5 4Z"/></symbol>
<symbol id="ui-star" viewBox="0 0 18 18"><path d="m9 2.7 1.9 3.9 4.3.6-3.1 3 .7 4.3L9 12.5l-3.8 2 .7-4.3-3.1-3 4.3-.6Z"/></symbol>
<symbol id="ui-eye" viewBox="0 0 18 18"><path d="M2.4 9s2.5-4.4 6.6-4.4S15.6 9 15.6 9s-2.5 4.4-6.6 4.4S2.4 9 2.4 9Z"/><circle cx="9" cy="9" r="1.9"/></symbol>
</svg>`);
window.uiIcon = function (id, cls) {
  return '<svg class="ui-icon' + (cls ? ' ' + cls : '') + '" viewBox="0 0 18 18" aria-hidden="true" focusable="false"><use href="#ui-' + id + '"/></svg>';
};

/* Agent Board · Tech FX：指针光斑、按压涟漪、KPI 跳变高亮、选中卡流光相位。
   纯视觉增强，不碰任何业务状态；删掉本文件页面照常工作。 */
(function () {
  'use strict';
  if (window.__abTechFx) return;
  window.__abTechFx = true;

  var reduceMq = window.matchMedia ? window.matchMedia('(prefers-reduced-motion: reduce)') : null;
  function reduced() { return !!(reduceMq && reduceMq.matches); }
  function ecoPerf() { return document.documentElement.dataset.perf === 'eco'; }

  // 光斑坐标仅更新最内层命中卡片，避免深层嵌套 getBoundingClientRect 引发重排
  var SPOT = '.card,.task-row,.wb-card,.kpi,.hcard,.active-row,.cg-src-card,.hub-check,.hub-project,.cg-starter,.harness-panel,.cg-composer';
  var target = null, px = 0, py = 0, raf = 0;
  function flushSpot() {
    raf = 0;
    var el = target && target.closest ? target.closest(SPOT) : null;
    if (!el) return;
    // 大屏 density 层会给外壳加 zoom：rect 是屏幕像素，--mx 落在缩放坐标里，要除回元素的有效缩放
    var r = el.getBoundingClientRect(), z = el.currentCSSZoom || 1;
    el.style.setProperty('--mx', ((px - r.left) / z).toFixed(1) + 'px');
    el.style.setProperty('--my', ((py - r.top) / z).toFixed(1) + 'px');
  }
  document.addEventListener('pointermove', function (ev) {
    if (ev.pointerType === 'touch' || ecoPerf()) return;
    target = ev.target; px = ev.clientX; py = ev.clientY;
    if (!raf) raf = requestAnimationFrame(flushSpot);
  }, { passive: true });

  var RIPPLE = '.btn,.nav-item,.cc-hpill,.mpill,.hcard,.pintab,.cg-rtab,.cg-sess,.topo-btn';
  document.addEventListener('pointerdown', function (ev) {
    if (ev.button !== 0 || reduced() || ecoPerf() || !ev.target.closest) return;
    var host = ev.target.closest(RIPPLE);
    if (!host || host.disabled) return;
    var r = host.getBoundingClientRect(), z = host.currentCSSZoom || 1;
    var d = Math.max(r.width, r.height) * 2.2 / z;
    var s = document.createElement('span');
    s.className = 'fx-ripple';
    s.setAttribute('aria-hidden', 'true');
    s.style.width = s.style.height = d + 'px';
    s.style.left = ((ev.clientX - r.left) / z - d / 2) + 'px';
    s.style.top = ((ev.clientY - r.top) / z - d / 2) + 'px';
    host.appendChild(s);
    setTimeout(function () { if (s.parentNode) s.parentNode.removeChild(s); }, 700);
  }, { passive: true });

  // 任务列表随 SSE 整块重绘；按全局时钟给选中卡设负延迟，流光才不会每次刷新跳回起点
  var SPIN_MS = 4000;
  function syncPhase(root) {
    var rows = root.querySelectorAll('.task-row.selected');
    var phase = -(performance.now() % SPIN_MS) + 'ms';
    for (var i = 0; i < rows.length; i++) rows[i].style.setProperty('--fx-phase', phase);
  }

  function watchKpi(el) {
    el.__fxVal = el.textContent;
    new MutationObserver(function () {
      var v = el.textContent, prev = el.__fxVal;
      if (v === prev) return;
      el.__fxVal = v;
      if (prev === '--' || reduced()) return;
      el.classList.remove('fx-tick');
      void el.offsetWidth;
      el.classList.add('fx-tick');
    }).observe(el, { childList: true, characterData: true, subtree: true });
  }

  function syncBadgeEmpty(el) {
    var v = (el.textContent || '').trim();
    if (!v || v === '0') el.setAttribute('data-empty', 'true');
    else el.removeAttribute('data-empty');
  }

  function syncNavTooltips() {
    var shell = document.getElementById('app-shell');
    var collapsed = !!(shell && shell.classList.contains('rail-collapsed'));
    var items = document.querySelectorAll('.sidebar .nav-item');
    for (var i = 0; i < items.length; i++) {
      var lab = items[i].querySelector('.nav-label');
      var text = lab ? (lab.textContent || '').trim() : '';
      if (collapsed && text) items[i].setAttribute('title', text);
      else items[i].removeAttribute('title');
    }
    var sb = document.getElementById('s-backend');
    if (sb) {
      var st = (sb.textContent || '').trim();
      if (collapsed && st) sb.setAttribute('title', st);
      else sb.removeAttribute('title');
    }
  }

  function init() {
    var kpis = document.querySelectorAll('.kpi-val');
    for (var i = 0; i < kpis.length; i++) watchKpi(kpis[i]);
    var badges = document.querySelectorAll('.nav-badge');
    for (var j = 0; j < badges.length; j++) {
      (function (b) {
        syncBadgeEmpty(b);
        new MutationObserver(function () { syncBadgeEmpty(b); })
          .observe(b, { childList: true, characterData: true, subtree: true });
      })(badges[j]);
    }
    syncNavTooltips();
    var shell = document.getElementById('app-shell');
    if (shell) {
      new MutationObserver(syncNavTooltips)
        .observe(shell, { attributes: true, attributeFilter: ['class'] });
    }
    var langBtn = document.getElementById('lang-toggle');
    if (langBtn) langBtn.addEventListener('click', function () { setTimeout(syncNavTooltips, 0); });
    var list = document.getElementById('task-list');
    if (list) {
      new MutationObserver(function () { syncPhase(list); })
        .observe(list, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
