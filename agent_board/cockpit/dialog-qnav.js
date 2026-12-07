/* 双对话窗口共用提问引导器（AI 对话交接 #view-chat 与 多Agent协作 #view-collaboration） */
(function () {
  'use strict';

  function qEsc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function qShort(s, n) {
    var txt = String(s || '').replace(/\s+/g, ' ').trim();
    if (!n || txt.length <= n) return txt;
    return txt.slice(0, Math.max(1, n - 1)).trim() + '…';
  }

  function defaultIsZh() {
    if (typeof state !== 'undefined' && state && state.lang) return state.lang !== 'en';
    var lang = (document.documentElement.lang || '').toLowerCase();
    return lang.indexOf('zh') === 0;
  }

  function defaultListIcon() {
    return '<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 4.5h10M3 8h10M3 11.5h6"/></svg>';
  }

  function defaultFormatTime(ts) {
    if (!ts) return '';
    if (typeof ts === 'string') {
      var m = ts.match(/\b(\d{2}:\d{2})/);
      return m ? m[1] : ts.slice(0, 10);
    }
    var n = Number(ts);
    if (!n) return '';
    var d = new Date(n > 1e12 ? n : n * 1000);
    if (isNaN(d.getTime())) return '';
    var hh = String(d.getHours()).padStart(2, '0');
    var mm = String(d.getMinutes()).padStart(2, '0');
    return hh + ':' + mm;
  }

  window.AbDialogQNav = {
    create: function (opts) {
      opts = opts || {};
      var navId = opts.navId || 'mas-qnav';
      var scrollBoxId = opts.scrollBoxId || 'mas-messages';
      var rowSelector = opts.rowSelector || function (key) {
        return '[data-mas-row-key="msg-' + key + '"]';
      };
      var actionAttr = opts.actionAttr || 'data-mas';
      var keyAttr = opts.keyAttr || 'data-seq';
      var jumpHighlightClass = opts.jumpHighlightClass || 'mas-jump-highlight';
      var searchInputId = navId + '-search';
      var isZhFn = opts.isZh || defaultIsZh;
      var formatTimeFn = opts.formatTime || defaultFormatTime;

      var pinned = false;
      var searchQuery = '';
      var lastItems = [];
      var lastActiveKey = '';
      var lastRenderSig = '';
      var jumpKeyTarget = '';
      var jumpUserAborted = false;
      var jumpingUntil = 0;
      var jumpSeq = 0;
      var calibrateTimers = [];

      function clearCalibrateTimers() {
        while (calibrateTimers.length) {
          clearTimeout(calibrateTimers.pop());
        }
      }

      function tr(zh, en) {
        return isZhFn() ? zh : en;
      }

      function collectItems(ctx) {
        if (ctx && typeof ctx.collectItems === 'function') {
          return ctx.collectItems(ctx);
        }
        var loadedKeys = Object.create(null);
        var msgs = (ctx && ctx.messages) || [];
        var srvIdx = (ctx && ctx.questionIndex) || (ctx && ctx.detail && Array.isArray(ctx.detail.questionIndex) ? ctx.detail.questionIndex : []);
        var map = Object.create(null);

        srvIdx.forEach(function (it) {
          var rawK = it && (it.seq != null ? it.seq : it.id);
          if (!rawK) return;
          var k = String(rawK);
          map[k] = {
            key: k,
            numKey: Number(rawK) || 0,
            text: String(it.text || ''),
            createdAt: it.createdAt || 0,
            hasError: !!it.hasError,
            loaded: false
          };
        });

        for (var i = 0; i < msgs.length; i++) {
          var m = msgs[i];
          var mKey = m && (m.seq != null ? m.seq : m.id);
          if (!mKey) continue;
          var sk = String(mKey);
          loadedKeys[sk] = true;
          var isUser = (m.sender === 'user') || (m.role === 'user' && !(m.meta && m.meta.contextTransfer));
          if (!isUser) continue;
          var hasErr = false;
          for (var j = i + 1; j < msgs.length; j++) {
            var nm = msgs[j];
            var nextUser = (nm.sender === 'user') || (nm.role === 'user' && !(nm.meta && nm.meta.contextTransfer));
            if (nextUser) break;
            if ((nm.sender === 'system' && nm.step === 'error') || nm.status === 'error' || nm.status === 'failed' || nm.status === 'interrupted') {
              hasErr = true;
              break;
            }
          }
          var prev = map[sk];
          var txt = (ctx && ctx.extractText) ? ctx.extractText(m) : (m.text != null ? m.text : m.content);
          map[sk] = {
            key: sk,
            numKey: Number(mKey) || 0,
            text: String(txt || (prev && prev.text) || ''),
            createdAt: m.createdAt || (prev && prev.createdAt) || 0,
            hasError: hasErr || !!(prev && prev.hasError),
            loaded: true
          };
        }

        Object.keys(map).forEach(function (k) {
          if (loadedKeys[k]) map[k].loaded = true;
        });

        var list = Object.keys(map).map(function (k) { return map[k]; });
        list.sort(function (a, b) { return a.numKey - b.numKey; });
        for (var idx = 0; idx < list.length; idx++) list[idx].idx = idx + 1;
        return list;
      }

      function renderPanelList(nav, items, ctx) {
        var listEl = nav.querySelector('.mas-qnav-list');
        if (!listEl) return;
        var q = searchQuery.trim().toLowerCase();
        var filtered = q ? items.filter(function (it) {
          return ('q' + it.idx + ' ' + it.text).toLowerCase().indexOf(q) >= 0;
        }) : items;
        if (!filtered.length) {
          listEl.innerHTML = '<div class="mas-qnav-empty">' + qEsc(tr('未找到匹配的提问', 'No matching questions')) + '</div>';
          return;
        }
        var shortFn = (ctx && ctx.shortText) || qShort;
        listEl.innerHTML = filtered.map(function (it) {
          var stamp = formatTimeFn(it.createdAt);
          var isActive = lastActiveKey && String(it.key) === String(lastActiveKey);
          var cls = 'mas-qnav-item' + (it.hasError ? ' is-error' : '') + (isActive ? ' is-active' : '') + (it.loaded ? '' : ' is-remote');
          var preview = shortFn(it.text, 42);
          return '<button type="button" class="' + cls + '" ' + actionAttr + '="jump-msg" ' + keyAttr + '="' + qEsc(it.key) + '" title="' + qEsc(shortFn(it.text, 160)) + '">' +
            '<span class="mas-qnav-q">Q' + it.idx + '</span>' +
            '<span class="mas-qnav-txt">' + qEsc(preview) + '</span>' +
            (it.loaded ? '' : '<em class="mas-qnav-remote" title="' + qEsc(tr('历史消息 · 点击立即加载定位', 'Historical · click to load & jump')) + '">↻</em>') +
            '<time>' + qEsc(stamp) + '</time>' +
          '</button>';
        }).join('');
      }

      function render(ctx) {
        var nav = document.getElementById(navId);
        if (!nav || !ctx) return;
        var items = collectItems(ctx);
        lastItems = items;
        if (!items.length) {
          lastRenderSig = '';
          nav.hidden = true;
          nav.innerHTML = '';
          return;
        }
        var loadedCount = 0, errCount = 0;
        for (var ci = 0; ci < items.length; ci++) {
          if (items[ci].loaded) loadedCount++;
          if (items[ci].hasError) errCount++;
        }
        var sig = items.length + '|' + items[0].key + '|' + items[items.length - 1].key + '|' + loadedCount + '|' + errCount + '|' + (pinned ? 1 : 0) + '|' + (isZhFn() ? 'z' : 'e');
        if (sig === lastRenderSig && nav.firstElementChild) {
          nav.hidden = false;
          syncActive(ctx);
          return;
        }
        lastRenderSig = sig;
        nav.hidden = false;
        nav.classList.toggle('is-pinned', pinned);
        var shortFn = (ctx && ctx.shortText) || qShort;
        var iconHtml = (ctx && ctx.listIcon) ? ctx.listIcon : ((ctx && ctx.masIcon) ? ctx.masIcon('list') : defaultListIcon());

        var railHtml = '<div class="mas-qnav-rail">' +
          '<button type="button" class="mas-qnav-head-pill' + (pinned ? ' is-active' : '') + '" ' + actionAttr + '="qnav-pin" title="' + qEsc(pinned ? tr('取消固定提问索引面板', 'Unpin question index') : tr('固定展开提问索引面板', 'Pin question index panel')) + '">Q<em>' + items.length + '</em></button>' +
          '<button type="button" class="mas-qnav-step-btn" ' + actionAttr + '="qnav-prev" title="' + qEsc(tr('上一条提问', 'Previous question')) + '" aria-label="' + qEsc(tr('上一条提问', 'Previous question')) + '">↑</button>' +
          '<div class="mas-qnav-ticks">' +
          items.map(function (it) {
            var tip = 'Q' + it.idx + ': ' + shortFn(it.text, 64);
            var cls = 'mas-qnav-tick' + (it.hasError ? ' is-error' : '') + (it.loaded ? '' : ' is-remote');
            return '<button type="button" class="' + cls + '" ' + actionAttr + '="jump-msg" ' + keyAttr + '="' + qEsc(it.key) + '" title="' + qEsc(tip) + '" aria-label="' + qEsc(tip) + '"></button>';
          }).join('') +
          '</div>' +
          '<button type="button" class="mas-qnav-step-btn" ' + actionAttr + '="qnav-next" title="' + qEsc(tr('下一条提问', 'Next question')) + '" aria-label="' + qEsc(tr('下一条提问', 'Next question')) + '">↓</button>' +
        '</div>';

        var showSearch = items.length >= 6;
        var panelHtml = '<div class="mas-qnav-panel">' +
          '<div class="mas-qnav-head">' + iconHtml + '<span>' + qEsc(tr('提问导航', 'Questions')) + '</span><em>' + items.length + '</em>' +
            '<button type="button" class="mas-qnav-pin-btn' + (pinned ? ' is-active' : '') + '" ' + actionAttr + '="qnav-pin" title="' + qEsc(pinned ? tr('取消固定', 'Unpin') : tr('固定面板', 'Pin panel')) + '">' + qEsc(pinned ? tr('已固定', 'Pinned') : tr('固定', 'Pin')) + '</button>' +
          '</div>' +
          (showSearch ? '<div class="mas-qnav-search-wrap"><input type="search" class="mas-qnav-search" id="' + qEsc(searchInputId) + '" value="' + qEsc(searchQuery) + '" placeholder="' + qEsc(tr('筛选提问 (Q1 / 关键词)…', 'Filter questions…')) + '"></div>' : '') +
          '<div class="mas-qnav-list"></div>' +
          '<div class="mas-qnav-foot">' +
            '<button type="button" class="btn sm" ' + actionAttr + '="qnav-first">' + qEsc(tr('首问', 'First')) + '</button>' +
            '<button type="button" class="btn sm" ' + actionAttr + '="qnav-prev">↑</button>' +
            '<button type="button" class="btn sm" ' + actionAttr + '="qnav-next">↓</button>' +
            '<button type="button" class="btn sm" ' + actionAttr + '="scroll-bottom">' + qEsc(tr('底部', 'Bottom')) + '</button>' +
          '</div>' +
        '</div>';

        nav.innerHTML = railHtml + panelHtml;
        renderPanelList(nav, items, ctx);
        var sInp = document.getElementById(searchInputId);
        if (sInp) {
          sInp.oninput = function () {
            searchQuery = sInp.value || '';
            renderPanelList(nav, lastItems, ctx);
          };
        }
        syncActive(ctx);
      }

      function syncActive(ctx) {
        var nav = document.getElementById(navId);
        var box = document.getElementById(scrollBoxId);
        if (!nav || !box || nav.hidden) return;
        var ticks = nav.querySelectorAll('.mas-qnav-tick');
        if (!ticks.length) return;
        var rowMap = null;
        if (ticks.length > 6) {
          rowMap = Object.create(null);
          box.querySelectorAll('[data-mas-row-key], .cg-msg[data-msg-id]').forEach(function (el) {
            var rk = el.getAttribute('data-mas-row-key');
            if (rk && rk.indexOf('msg-') === 0) rowMap[rk.slice(4)] = el;
            else {
              var mid = el.getAttribute('data-msg-id');
              if (mid) rowMap[mid] = el;
            }
          });
        }
        var findRow = function (k) {
          if (!k) return null;
          return rowMap ? (rowMap[k] || null) : box.querySelector(rowSelector(k));
        };
        var activeKey = '';
        var boxRect = box.getBoundingClientRect();
        var nearEnd = (box.scrollHeight - box.scrollTop - box.clientHeight) <= 36;
        if (nearEnd && !(ctx && ctx.hasMoreNewer)) {
          for (var k = ticks.length - 1; k >= 0; k--) {
            var tkKey = ticks[k].getAttribute(keyAttr) || '';
            if (findRow(tkKey)) { activeKey = tkKey; break; }
          }
          if (!activeKey) activeKey = ticks[ticks.length - 1].getAttribute(keyAttr) || '';
        } else {
          var anchorY = boxRect.top + boxRect.height * 0.24;
          var bestDist = Infinity;
          ticks.forEach(function (tk) {
            var tkKey = tk.getAttribute(keyAttr) || '';
            var row = findRow(tkKey);
            if (!row) return;
            var d = Math.abs(row.getBoundingClientRect().top - anchorY);
            if (d < bestDist) { bestDist = d; activeKey = tkKey; }
          });
        }
        var changed = activeKey !== lastActiveKey;
        lastActiveKey = activeKey;
        if (changed) {
          nav.querySelectorAll('[' + keyAttr + ']').forEach(function (node) {
            node.classList.toggle('is-active', !!activeKey && node.getAttribute(keyAttr) === activeKey);
          });
          var activeItem = activeKey ? nav.querySelector('.mas-qnav-item[' + keyAttr + '="' + activeKey + '"]') : null;
          var listEl = nav.querySelector('.mas-qnav-list');
          if (activeItem && listEl) {
            var itemTop = activeItem.offsetTop;
            var itemBot = itemTop + activeItem.offsetHeight;
            if (itemTop < listEl.scrollTop) listEl.scrollTop = itemTop;
            else if (itemBot > listEl.scrollTop + listEl.clientHeight) listEl.scrollTop = itemBot - listEl.clientHeight;
          }
        }
      }

      function pinRowPrecise(box, key, ctx) {
        var jRow = box && key ? box.querySelector(rowSelector(key)) : null;
        if (!jRow) return false;
        var getLiveCtx = function () { return (ctx && typeof ctx.getCtx === 'function') ? ctx.getCtx() : ctx; };
        clearCalibrateTimers();
        jumpingUntil = Date.now() + 1000;
        if (ctx && ctx.beforeJump) ctx.beforeJump();
        var boxRect = box.getBoundingClientRect();
        var rowRect = jRow.getBoundingClientRect();
        var offset = 14;
        var maxScroll = Math.max(0, box.scrollHeight - box.clientHeight);
        var targetTop = Math.min(maxScroll, Math.max(0, box.scrollTop + (rowRect.top - boxRect.top) - offset));
        jumpKeyTarget = String(key);
        jumpUserAborted = false;
        box.scrollTop = targetTop;
        syncActive(getLiveCtx());
        jRow.classList.remove(jumpHighlightClass);
        void jRow.offsetWidth;
        jRow.classList.add(jumpHighlightClass);
        setTimeout(function () { if (jRow.isConnected) jRow.classList.remove(jumpHighlightClass); }, 1500);

        var calibrate = function () {
          if (jumpUserAborted || jumpKeyTarget !== String(key)) return;
          var curRow = box.isConnected ? box.querySelector(rowSelector(key)) : null;
          if (!curRow) return;
          var liveCtx = getLiveCtx();
          var err = curRow.getBoundingClientRect().top - (box.getBoundingClientRect().top + offset);
          var curMax = Math.max(0, box.scrollHeight - box.clientHeight);
          var nextTop = Math.min(curMax, Math.max(0, box.scrollTop + err));
          if (Math.abs(nextTop - box.scrollTop) > 1) {
            jumpingUntil = Math.max(jumpingUntil, Date.now() + 350);
            if (liveCtx && liveCtx.beforeJump) liveCtx.beforeJump();
            box.scrollTop = nextTop;
          }
          if (liveCtx && liveCtx.afterJump) liveCtx.afterJump();
          syncActive(liveCtx);
        };
        requestAnimationFrame(calibrate);
        calibrateTimers.push(setTimeout(calibrate, 60));
        calibrateTimers.push(setTimeout(calibrate, 160));
        calibrateTimers.push(setTimeout(calibrate, 320));
        calibrateTimers.push(setTimeout(calibrate, 520));
        return true;
      }

      function jumpTo(key, ctx) {
        var s = String(key || '').trim();
        if (!s || !ctx) return;
        var mySeq = ++jumpSeq;
        jumpingUntil = Date.now() + 1400;
        if (ctx.beforeJump) ctx.beforeJump();
        var box = document.getElementById(scrollBoxId);
        if (box && ctx.flushHead) ctx.flushHead(box);
        if (box && pinRowPrecise(box, s, ctx)) return;
        var loader = ctx.loadAroundKey || ctx.loadAroundSeq;
        if (typeof loader === 'function') {
          loader(Number(s)).then(function () {
            if (mySeq !== jumpSeq) return;
            var b2 = document.getElementById(scrollBoxId);
            if (b2) {
              var liveCtx = (ctx && typeof ctx.getCtx === 'function') ? ctx.getCtx() : ctx;
              jumpingUntil = Date.now() + 1200;
              if (liveCtx && liveCtx.beforeJump) liveCtx.beforeJump();
              if (liveCtx && liveCtx.flushHead) liveCtx.flushHead(b2);
              pinRowPrecise(b2, s, liveCtx);
            }
          }).catch(function (err) {
            if (ctx && typeof ctx.onError === 'function') ctx.onError(err);
          });
        }
      }

      function handleAction(action, btn, ctx) {
        if (action === 'qnav-pin') {
          pinned = !pinned;
          var nav = document.getElementById(navId);
          if (nav) nav.classList.toggle('is-pinned', pinned);
          render(ctx);
          return true;
        }
        if (action === 'jump-msg') {
          jumpTo(btn && btn.getAttribute && btn.getAttribute(keyAttr), ctx);
          return true;
        }
        if (action === 'qnav-first') {
          if (lastItems.length) jumpTo(lastItems[0].key, ctx);
          return true;
        }
        if (action === 'qnav-prev' || action === 'qnav-next') {
          if (!lastItems.length) return true;
          var curIdx = -1;
          for (var i = 0; i < lastItems.length; i++) {
            if (String(lastItems[i].key) === String(lastActiveKey)) { curIdx = i; break; }
          }
          var nextIdx;
          if (action === 'qnav-prev') nextIdx = curIdx > 0 ? curIdx - 1 : 0;
          else nextIdx = (curIdx >= 0 && curIdx + 1 < lastItems.length) ? (curIdx + 1) : (lastItems.length - 1);
          jumpTo(lastItems[nextIdx].key, ctx);
          return true;
        }
        if (action === 'scroll-bottom' && ctx && typeof ctx.scrollToBottom === 'function') {
          ctx.scrollToBottom();
          return true;
        }
        return false;
      }

      function attachAutoLoad(box, ops) {
        if (!box || box._abAutoLoadBound) return;
        box._abAutoLoadBound = true;
        var lastUpFire = 0;
        var lastDownFire = 0;
        var inFlightOlder = false;
        var inFlightNewer = false;
        var olderCooldownUntil = 0;
        var newerCooldownUntil = 0;
        var touchStartY = 0;

        function notifyUserActivity() {
          if (ops.onUserActivity) ops.onUserActivity();
        }

        function maybeLoadOlder() {
          var now = Date.now();
          if (inFlightOlder || now < olderCooldownUntil || now - lastUpFire < 350) return;
          if (ops.isProgrammatic && ops.isProgrammatic()) return;
          if (ops.isLoadingOlder && ops.isLoadingOlder()) return;
          if (!ops.canLoadOlder || !ops.canLoadOlder()) return;
          if (box.scrollHeight <= box.clientHeight + 24 && !(ops.hasMoreOlder && ops.hasMoreOlder())) return;
          if (box.scrollTop <= 180) {
            lastUpFire = now;
            inFlightOlder = true;
            var res = ops.loadOlder();
            if (res && typeof res.then === 'function') {
              res.then(function () {
                inFlightOlder = false;
                olderCooldownUntil = Date.now() + 450;
              }, function () {
                inFlightOlder = false;
                olderCooldownUntil = Date.now() + 450;
              });
            } else {
              inFlightOlder = false;
              olderCooldownUntil = Date.now() + 450;
            }
          }
        }

        function maybeLoadNewer() {
          var now = Date.now();
          if (inFlightNewer || now < newerCooldownUntil || now - lastDownFire < 350) return;
          if (ops.isProgrammatic && ops.isProgrammatic()) return;
          if (!ops.canLoadNewer || !ops.canLoadNewer()) return;
          var dist = box.scrollHeight - box.scrollTop - box.clientHeight;
          if (dist <= 180) {
            lastDownFire = now;
            inFlightNewer = true;
            var res = ops.loadNewer();
            if (res && typeof res.then === 'function') {
              res.then(function () {
                inFlightNewer = false;
                newerCooldownUntil = Date.now() + 450;
              }, function () {
                inFlightNewer = false;
                newerCooldownUntil = Date.now() + 450;
              });
            } else {
              inFlightNewer = false;
              newerCooldownUntil = Date.now() + 450;
            }
          }
        }

        box.addEventListener('scroll', function () {
          if (ops.isProgrammatic && ops.isProgrammatic()) return;
          notifyUserActivity();
          if (box.scrollTop <= 180) maybeLoadOlder();
          if (box.scrollHeight - box.scrollTop - box.clientHeight <= 180) maybeLoadNewer();
        }, { passive: true });

        box.addEventListener('wheel', function (ev) {
          jumpUserAborted = true;
          jumpingUntil = 0;
          clearCalibrateTimers();
          notifyUserActivity();
          if (ev.deltaY < 0 && box.scrollTop <= 48) maybeLoadOlder();
          else if (ev.deltaY > 0 && (box.scrollHeight - box.scrollTop - box.clientHeight) <= 48) maybeLoadNewer();
        }, { passive: true });

        box.addEventListener('touchstart', function (ev) {
          jumpUserAborted = true;
          jumpingUntil = 0;
          clearCalibrateTimers();
          notifyUserActivity();
          if (ev.touches && ev.touches[0]) touchStartY = ev.touches[0].clientY;
        }, { passive: true });

        box.addEventListener('touchmove', function (ev) {
          if (!ev.touches || !ev.touches[0]) return;
          var dy = ev.touches[0].clientY - touchStartY;
          if (dy > 28 && box.scrollTop <= 48) maybeLoadOlder();
          else if (dy < -28 && (box.scrollHeight - box.scrollTop - box.clientHeight) <= 48) maybeLoadNewer();
        }, { passive: true });
      }

      return {
        render: render,
        syncActive: syncActive,
        jumpTo: jumpTo,
        handleAction: handleAction,
        attachAutoLoad: attachAutoLoad,
        isJumping: function () { return Date.now() < jumpingUntil; }
      };
    }
  };

  /* ── AI 对话交接 (#view-chat) 提问引导器与 O(log N) 历史窗口控制器 ── */
  window.cgQNav = (function () {
    var hasMoreOlder = false;
    var hasMoreNewer = false;
    var loadingOlder = false;
    var loadingNewer = false;
    var aroundReqSeq = 0;
    var programmaticScrollUntil = 0;

    var engine = window.AbDialogQNav.create({
      navId: 'cg-qnav',
      scrollBoxId: 'cg-thread-wrap',
      rowSelector: function (id) {
        return '.cg-msg[data-msg-id="' + id + '"]';
      },
      actionAttr: 'data-cg-qnav',
      keyAttr: 'data-msg-id',
      jumpHighlightClass: 'ab-jump-highlight',
      isZh: defaultIsZh,
      formatTime: defaultFormatTime
    });

    function tr(zh, en) {
      return defaultIsZh() ? zh : en;
    }

    function extractUserText(m) {
      if (!m) return '';
      var meta = m.meta || {};
      var txt = String(m.content || '');
      if (txt.length < 300 && !meta.carryoverContext && !(meta.handoffAttachments && meta.handoffAttachments.length) && !meta.contextTransfer) {
        return txt;
      }
      if (typeof cgExtractMessageContextInfo === 'function') {
        var info = cgExtractMessageContextInfo(m);
        if (info && info.userText) return info.userText;
      }
      return txt;
    }

    function buildCtx() {
      var detail = (typeof cgState !== 'undefined' && cgState) ? cgState.detail : null;
      return {
        detail: detail,
        messages: (detail && detail.messages) || [],
        questionIndex: (detail && detail.questionIndex) || [],
        hasMoreNewer: hasMoreNewer,
        shortText: qShort,
        extractText: extractUserText,
        loadAroundKey: loadAroundKey,
        beforeJump: function () {
          programmaticScrollUntil = Math.max(programmaticScrollUntil, Date.now() + 1200);
          if (typeof cgState !== 'undefined' && cgState) {
            cgState.forceScrollBottom = false;
            cgState.userScrolledUp = true;
            cgState.qnavHoldUntil = Math.max(cgState.qnavHoldUntil || 0, Date.now() + 1200);
          }
        },
        afterJump: function () {
          if (typeof cgSyncScrollBtn === 'function') cgSyncScrollBtn(false);
        },
        scrollToBottom: jumpToLatest
      };
    }

    function syncMoreBtn() {
      var btn = document.getElementById('cg-more-older');
      if (!btn) return;
      var hasChat = typeof cgState !== 'undefined' && cgState && Number(cgState.chatId || 0) > 0;
      var hasMsgs = !!(cgState && cgState.detail && Array.isArray(cgState.detail.messages) && cgState.detail.messages.length > 0);
      var shouldHide = !hasChat || !hasMsgs || !hasMoreOlder;
      btn.hidden = shouldHide;
      btn.style.display = shouldHide ? 'none' : '';
      btn.disabled = !!loadingOlder;
      btn.classList.toggle('is-loading', !!loadingOlder);
      btn.textContent = loadingOlder ? tr('正在加载更早历史…', 'Loading older messages…') : tr('加载更早历史消息', 'Load older messages');
    }

    function captureAnchor(wrap) {
      var box = document.getElementById('cg-thread');
      if (!wrap || !box) return { id: '', delta: 0, scrollTop: wrap ? wrap.scrollTop : 0, height: wrap ? wrap.scrollHeight : 0 };
      var wrapRect = wrap.getBoundingClientRect();
      var rows = box.querySelectorAll('.cg-msg[data-msg-id]');
      for (var i = 0; i < rows.length; i++) {
        var r = rows[i];
        var rect = r.getBoundingClientRect();
        if (rect.bottom > wrapRect.top && rect.top < wrapRect.bottom) {
          return { id: r.getAttribute('data-msg-id') || '', delta: rect.top - wrapRect.top, scrollTop: wrap.scrollTop, height: wrap.scrollHeight };
        }
      }
      return { id: '', delta: 0, scrollTop: wrap.scrollTop, height: wrap.scrollHeight };
    }

    function restorePrependScroll(wrap, anchor) {
      if (!wrap || !anchor) return;
      var box = document.getElementById('cg-thread');
      var row = (box && anchor.id) ? box.querySelector('.cg-msg[data-msg-id="' + anchor.id + '"]') : null;
      var target;
      if (row && row.isConnected) {
        var delta = row.getBoundingClientRect().top - wrap.getBoundingClientRect().top;
        target = wrap.scrollTop + delta - anchor.delta;
      } else {
        target = anchor.scrollTop + (wrap.scrollHeight - anchor.height);
      }
      programmaticScrollUntil = Date.now() + 260;
      wrap.scrollTop = Math.max(0, target);
    }

    function mergeMessages(existing, incoming) {
      var byId = Object.create(null);
      (existing || []).forEach(function (m) {
        if (m && m.id != null) byId[String(m.id)] = m;
      });
      (incoming || []).forEach(function (m) {
        if (m && m.id != null) byId[String(m.id)] = m;
      });
      var list = Object.keys(byId).map(function (k) { return byId[k]; });
      list.sort(function (a, b) { return Number(a.id || 0) - Number(b.id || 0); });
      return list;
    }

    function loadOlder() {
      if (loadingOlder || !hasMoreOlder || typeof cgState === 'undefined' || !cgState.chatId || !cgState.detail) {
        return Promise.resolve();
      }
      var msgs = cgState.detail.messages || [];
      var oldestId = msgs.length ? Number(msgs[0].id || 0) : 0;
      if (!oldestId) return Promise.resolve();
      var reqChatId = Number(cgState.chatId);
      loadingOlder = true;
      syncMoreBtn();
      return fetchJson(
        '/_board/api/chat/messages?id=' + encodeURIComponent(reqChatId) + '&beforeId=' + encodeURIComponent(oldestId) + '&limit=80',
        { headers: headers() },
        8000
      ).then(function (res) {
        if (Number(cgState.chatId) !== reqChatId || !res.ok || !res.body || !res.body.ok) return;
        var wrap = document.getElementById('cg-thread-wrap');
        var anchor = captureAnchor(wrap);
        var incoming = Array.isArray(res.body.messages) ? res.body.messages : [];
        var merged = mergeMessages(cgState.detail.messages, incoming);
        cgState.detail.messages = merged;
        if (Array.isArray(res.body.questionIndex)) cgState.detail.questionIndex = res.body.questionIndex;
        var newOldestId = merged.length ? Number(merged[0].id || 0) : 0;
        hasMoreOlder = !!res.body.hasMore && incoming.length > 0 && newOldestId > 0 && newOldestId < oldestId;
        cgState.detail.hasMore = hasMoreOlder;
        syncMoreBtn();
        cgState._suppressAutoBottom = true;
        if (typeof cgRenderThread === 'function') cgRenderThread();
        restorePrependScroll(wrap, anchor);
        if (typeof cgSyncScrollBtn === 'function') cgSyncScrollBtn(false);
        render();
      }).finally(function () {
        loadingOlder = false;
        syncMoreBtn();
      });
    }

    function loadNewer() {
      if (loadingNewer || !hasMoreNewer || typeof cgState === 'undefined' || !cgState.chatId || !cgState.detail) {
        return Promise.resolve();
      }
      var msgs = cgState.detail.messages || [];
      var newestId = msgs.length ? Number(msgs[msgs.length - 1].id || 0) : 0;
      if (!newestId) return Promise.resolve();
      var reqChatId = Number(cgState.chatId);
      loadingNewer = true;
      return fetchJson(
        '/_board/api/chat/messages?id=' + encodeURIComponent(reqChatId) + '&afterId=' + encodeURIComponent(newestId) + '&limit=80',
        { headers: headers() },
        8000
      ).then(function (res) {
        if (Number(cgState.chatId) !== reqChatId || !res.ok || !res.body || !res.body.ok) return;
        var incoming = Array.isArray(res.body.messages) ? res.body.messages : [];
        var merged = mergeMessages(cgState.detail.messages, incoming);
        cgState.detail.messages = merged;
        if (Array.isArray(res.body.questionIndex)) cgState.detail.questionIndex = res.body.questionIndex;
        var newNewestId = merged.length ? Number(merged[merged.length - 1].id || 0) : 0;
        hasMoreNewer = !!res.body.hasNewer && incoming.length > 0 && newNewestId > newestId;
        cgState.detail.hasNewer = hasMoreNewer;
        cgState._suppressAutoBottom = true;
        if (typeof cgRenderThread === 'function') cgRenderThread();
        if (!hasMoreNewer) {
          cgState.lastServerTs = 0;
        }
        if (typeof cgSyncScrollBtn === 'function') cgSyncScrollBtn(false);
        render();
      }).finally(function () {
        loadingNewer = false;
      });
    }

    function loadAroundKey(targetId) {
      if (typeof cgState === 'undefined' || !cgState.chatId) {
        return Promise.resolve();
      }
      var reqChatId = Number(cgState.chatId);
      var myAround = ++aroundReqSeq;
      programmaticScrollUntil = Math.max(programmaticScrollUntil, Date.now() + 1600);
      cgState.forceScrollBottom = false;
      cgState.userScrolledUp = true;
      cgState.qnavHoldUntil = Date.now() + 1600;
      cgState.detailRequest = (cgState.detailRequest || 0) + 1;
      return fetchJson(
        '/_board/api/chat/messages?id=' + encodeURIComponent(reqChatId) + '&aroundId=' + encodeURIComponent(targetId) + '&limit=80',
        { headers: headers() },
        8000
      ).then(function (res) {
        if (myAround !== aroundReqSeq || Number(cgState.chatId) !== reqChatId || !res.ok || !res.body || !res.body.ok) return;
        if (!cgState.detail) cgState.detail = { id: reqChatId };
        cgState.detail.messages = (res.body.messages || []).slice();
        if (Array.isArray(res.body.questionIndex)) cgState.detail.questionIndex = res.body.questionIndex;
        hasMoreOlder = !!res.body.hasMore;
        hasMoreNewer = !!res.body.hasNewer;
        cgState.detail.hasMore = hasMoreOlder;
        cgState.detail.hasNewer = hasMoreNewer;
        programmaticScrollUntil = Math.max(programmaticScrollUntil, Date.now() + 1200);
        cgState.forceScrollBottom = false;
        cgState.userScrolledUp = true;
        cgState.qnavHoldUntil = Math.max(cgState.qnavHoldUntil || 0, Date.now() + 1200);
        var box = document.getElementById('cg-thread');
        if (box) box.innerHTML = '';
        cgState.msgSigs = Object.create(null);
        cgState._suppressAutoBottom = true;
        if (typeof cgRenderThread === 'function') cgRenderThread();
        syncMoreBtn();
        if (typeof cgSyncScrollBtn === 'function') cgSyncScrollBtn(false);
        render();
      });
    }

    function jumpToLatest() {
      if (typeof cgState === 'undefined') return;
      cgState.userScrolledUp = false;
      cgState.qnavHoldUntil = 0;
      if (hasMoreNewer) {
        hasMoreNewer = false;
        cgState.lastServerTs = 0;
        cgState.forceScrollBottom = true;
        var box = document.getElementById('cg-thread');
        if (box) box.innerHTML = '';
        cgState.msgSigs = Object.create(null);
        if (typeof cgRefreshDetail === 'function') cgRefreshDetail();
        return;
      }
      var wrap = document.getElementById('cg-thread-wrap');
      if (!wrap) return;
      programmaticScrollUntil = Date.now() + 450;
      wrap.scrollTop = wrap.scrollHeight;
      var tries = 0;
      (function settle() {
        requestAnimationFrame(function () {
          if (wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight > 2 && tries++ < 3) {
            wrap.scrollTop = wrap.scrollHeight;
            settle();
          } else {
            syncActive();
          }
        });
      })();
    }

    function mount() {
      var wrap = document.getElementById('cg-thread-wrap');
      if (!wrap || !wrap.parentNode) return;
      var stage = document.getElementById('cg-thread-stage');
      if (!stage) {
        stage = document.createElement('div');
        stage.id = 'cg-thread-stage';
        stage.className = 'cg-thread-stage';
        wrap.parentNode.insertBefore(stage, wrap);
        stage.appendChild(wrap);
      }
      if (!document.getElementById('cg-more-older')) {
        var moreBtn = document.createElement('button');
        moreBtn.type = 'button';
        moreBtn.id = 'cg-more-older';
        moreBtn.className = 'btn sm cg-more-btn';
        moreBtn.hidden = true;
        moreBtn.style.display = 'none';
        moreBtn.textContent = tr('加载更早历史消息', 'Load older messages');
        moreBtn.onclick = function () { loadOlder(); };
        stage.parentNode.insertBefore(moreBtn, stage);
      }
      var nav = document.getElementById('cg-qnav');
      if (!nav) {
        nav = document.createElement('nav');
        nav.id = 'cg-qnav';
        nav.className = 'mas-qnav ab-qnav cg-qnav';
        nav.setAttribute('aria-label', tr('提问导航', 'Question navigator'));
        nav.hidden = true;
        nav.addEventListener('click', function (ev) {
          var btn = ev.target && ev.target.closest ? ev.target.closest('[data-cg-qnav]') : null;
          if (!btn) return;
          engine.handleAction(btn.getAttribute('data-cg-qnav'), btn, buildCtx());
        });
        stage.appendChild(nav);
      }
      engine.attachAutoLoad(wrap, {
        hasMoreOlder: function () { return hasMoreOlder; },
        canLoadOlder: function () { return !!hasMoreOlder && !loadingOlder && typeof cgState !== 'undefined' && !!cgState.chatId; },
        loadOlder: loadOlder,
        canLoadNewer: function () { return !!hasMoreNewer && !loadingNewer && typeof cgState !== 'undefined' && !!cgState.chatId; },
        loadNewer: loadNewer,
        isProgrammatic: function () { return Date.now() < programmaticScrollUntil; }
      });
      syncMoreBtn();
    }

    function syncWindowMeta(chat) {
      if (!chat) return;
      if (Array.isArray(chat.messages) && chat.messages.length === 0) {
        hasMoreOlder = false;
        hasMoreNewer = false;
      } else {
        hasMoreOlder = !!chat.hasMore;
        hasMoreNewer = !!chat.hasNewer;
      }
      syncMoreBtn();
    }

    function resetWindow() {
      hasMoreOlder = false;
      hasMoreNewer = false;
      loadingOlder = false;
      loadingNewer = false;
      aroundReqSeq++;
      programmaticScrollUntil = 0;
      syncMoreBtn();
    }

    function render() {
      mount();
      engine.render(buildCtx());
      syncMoreBtn();
    }

    function syncActive() {
      engine.syncActive(buildCtx());
    }

    return {
      mount: mount,
      render: render,
      syncActive: syncActive,
      syncWindowMeta: syncWindowMeta,
      resetWindow: resetWindow,
      isViewingHistory: function () { return !!hasMoreNewer; },
      isJumping: function () { return engine.isJumping() || Date.now() < programmaticScrollUntil; },
      jumpToLatest: jumpToLatest,
      loadOlder: loadOlder,
      loadNewer: loadNewer,
      loadAroundKey: loadAroundKey
    };
  })();
})();
