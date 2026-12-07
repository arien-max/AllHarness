/* AllHarness AI 对话交接 · 10x 运行时性能加速器（LRU 缓存 / SWR 去重 / 悬停预加载 / 0ms 冷启动快照） */
(function () {
  'use strict';

  var MD_CACHE_MAX = 400;
  var CTX_CACHE_MAX = 200;
  var SESS_CACHE_MAX = 20;
  var SWR_CACHE_MAX = 48;
  var SNAP_KEY = 'allharness.chat.snap.v1';
  var SNAP_MAX_BYTES = 160 * 1024;

  var mdCache = new Map();
  var ctxCache = new Map();
  var sessCache = new Map();
  var swrCache = new Map();
  var inflightGet = Object.create(null);

  var stats = {
    mdHits: 0,
    mdMisses: 0,
    ctxHits: 0,
    ctxMisses: 0,
    sessHits: 0,
    swrHits: 0,
    netDedup: 0,
    prefetches: 0
  };

  function lruGet(map, key) {
    if (!map.has(key)) return undefined;
    var val = map.get(key);
    map.delete(key);
    map.set(key, val);
    return val;
  }

  function lruSet(map, key, val, maxLen) {
    if (map.has(key)) map.delete(key);
    map.set(key, val);
    while (map.size > maxLen) {
      var oldest = map.keys().next().value;
      map.delete(oldest);
    }
  }

  function escPlain(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  var HAS_MD_SYNTAX = /[`*_#>\[\]|~-]|^\s*\d+\./m;

  function installMarkdownPerf() {
    if (typeof window.cgRenderMarkdown !== 'function' || window.cgRenderMarkdown._cgPerfWrapped) return;
    var origMd = window.cgRenderMarkdown;
    var fastMd = function (text, streaming) {
      var raw = String(text == null ? '' : text);
      if (streaming) return origMd(raw, streaming);
      if (!raw) return '';
      if (raw.length < 480 && !HAS_MD_SYNTAX.test(raw)) {
        stats.mdHits++;
        return '<div class="cg-md"><p>' + escPlain(raw).replace(/\n/g, '<br>') + '</p></div>';
      }
      var key = raw.length + ':' + raw.slice(0, 64) + ':' + raw.slice(-32);
      var hit = lruGet(mdCache, key);
      if (hit && hit.raw === raw) {
        stats.mdHits++;
        return hit.html;
      }
      stats.mdMisses++;
      var html = origMd(raw, false);
      lruSet(mdCache, key, { raw: raw, html: html }, MD_CACHE_MAX);
      return html;
    };
    fastMd._cgPerfWrapped = true;
    window.cgRenderMarkdown = fastMd;
  }

  function installContextInfoPerf() {
    if (typeof window.cgExtractMessageContextInfo !== 'function' || window.cgExtractMessageContextInfo._cgPerfWrapped) return;
    var origExtract = window.cgExtractMessageContextInfo;
    var fastExtract = function (m) {
      if (!m) return null;
      var meta = m.meta || {};
      var raw = String(m.content || '');
      if (
        raw.length < 240 &&
        !meta.carryoverContext &&
        !(meta.handoffAttachments && meta.handoffAttachments.length) &&
        !meta.contextTransfer
      ) {
        stats.ctxHits++;
        return null;
      }
      var key = String(m.id || '') + ':' + String(m.updatedAt || '') + ':' + raw.length + ':' + (meta.contextTransfer ? '1' : '0') + ':' + (meta.handoffAttachments ? meta.handoffAttachments.length : 0);
      var hit = lruGet(ctxCache, key);
      if (hit !== undefined && hit.rawLen === raw.length) {
        stats.ctxHits++;
        return hit.val;
      }
      stats.ctxMisses++;
      var val = origExtract(m);
      lruSet(ctxCache, key, { rawLen: raw.length, val: val }, CTX_CACHE_MAX);
      return val;
    };
    fastExtract._cgPerfWrapped = true;
    window.cgExtractMessageContextInfo = fastExtract;
  }

  function writeSessionCache(chat) {
    if (!chat || !chat.id || chat._fromCache) return;
    var cid = Number(chat.id);
    if (!cid) return;
    var copy = Object.assign({}, chat, {
      messages: Array.isArray(chat.messages) ? chat.messages.slice(-60) : []
    });
    lruSet(sessCache, cid, copy, SESS_CACHE_MAX);
    scheduleSnapshotSave(copy);
  }

  function readSessionCache(chatId) {
    var cid = Number(chatId || 0);
    if (!cid) return null;
    var hit = lruGet(sessCache, cid);
    return hit ? Object.assign({}, hit, { _fromCache: true }) : null;
  }

  function invalidateSessionCache(chatId) {
    var cid = Number(chatId || 0);
    if (cid) sessCache.delete(cid);
    else sessCache.clear();
  }

  var snapTimer = 0;
  function scheduleSnapshotSave(activeChat) {
    if (snapTimer) clearTimeout(snapTimer);
    snapTimer = setTimeout(function () {
      snapTimer = 0;
      try {
        if (typeof cgState === 'undefined' || !cgState) return;
        var chats = Array.isArray(cgState.chats) ? cgState.chats.slice(0, 15).map(function (c) {
          return {
            id: c.id, taskId: c.taskId, taskTitle: c.taskTitle, harness: c.harness,
            title: c.title, status: c.status, running: !!c.running, disconnected: !!c.disconnected,
            projectKey: c.projectKey, messageCount: c.messageCount,
            lastMessage: String(c.lastMessage || '').slice(0, 140),
            lastMessageAt: c.lastMessageAt, updatedAt: c.updatedAt
          };
        }) : [];
        var chatSnap = null;
        if (activeChat && activeChat.id && !activeChat.running && !activeChat.booting) {
          var tailMsgs = (activeChat.messages || []).slice(-25).map(function (m) {
            var content = String(m.content || '');
            if (content.length > 4000) content = content.slice(0, 4000) + '…';
            return {
              id: m.id, chatId: m.chatId, role: m.role, kind: m.kind,
              messageKey: m.messageKey, content: content, status: m.status,
              createdAt: m.createdAt, updatedAt: m.updatedAt, meta: {}
            };
          });
          chatSnap = Object.assign({}, activeChat, {
            messages: tailMsgs,
            questionIndex: Array.isArray(activeChat.questionIndex) ? activeChat.questionIndex.slice(-80) : []
          });
        }
        var raw = JSON.stringify({ ts: Date.now(), chats: chats, activeChat: chatSnap });
        if (raw.length <= SNAP_MAX_BYTES) localStorage.setItem(SNAP_KEY, raw);
      } catch (e) {}
    }, 280);
  }

  function hydrateColdStart() {
    if (typeof cgState === 'undefined' || !cgState) return false;
    try {
      var raw = localStorage.getItem(SNAP_KEY);
      if (!raw) return false;
      var parsed = JSON.parse(raw);
      if (!parsed || typeof parsed !== 'object') return false;
      if (Array.isArray(parsed.chats) && parsed.chats.length && !cgState.chats.length) {
        cgState.chats = parsed.chats;
      }
      if (parsed.activeChat && parsed.activeChat.id) {
        var ac = parsed.activeChat;
        lruSet(sessCache, Number(ac.id), ac, SESS_CACHE_MAX);
        if (Number(cgState.chatId || 0) === Number(ac.id) && !cgState.detail) {
          cgState.detail = Object.assign({}, ac, { _fromCache: true });
          cgState.harness = ac.harness || cgState.harness;
          cgState.projectKey = ac.projectKey || '';
          cgState.taskId = Number(ac.taskId || 0);
        }
      }
      return true;
    } catch (e) {
      return false;
    }
  }

  function getChatSwrTtl(url) {
    if (!url || url.indexOf('refresh=1') >= 0 || url.indexOf('updatedAfter=') >= 0 || url.indexOf('afterId=') >= 0) return 0;
    if (url.indexOf('/_board/api/chat/list') >= 0) return 3000;
    if (url.indexOf('/_board/api/chat/detail') >= 0) return 3000;
    if (url.indexOf('/_board/api/chat/messages') >= 0) return 15000;
    if (url.indexOf('/_board/api/chat/chains') >= 0) return 3000;
    return 0;
  }

  function invalidateChatSwr(prefix) {
    Array.from(swrCache.keys()).forEach(function (k) {
      if (!prefix || k.indexOf(prefix) >= 0) swrCache.delete(k);
    });
  }

  function cloneRes(res) {
    try { return { ok: res.ok, status: res.status, body: res.body }; } catch (e) { return res; }
  }

  function installFetchPerf() {
    if (typeof window.fetchJson !== 'function' || window.fetchJson._cgPerfWrapped) return;
    var origFetch = window.fetchJson;
    var fastFetch = function (url, opts, timeoutMs) {
      var method = String((opts && opts.method) || 'GET').toUpperCase();
      var u = String(url || '');
      if (method !== 'GET') {
        if (u.indexOf('/_board/api/chat/') >= 0) {
          invalidateChatSwr('/_board/api/chat/');
          if (opts && opts.body) {
            try {
              var b = typeof opts.body === 'string' ? JSON.parse(opts.body) : null;
              if (b && (b.chatId || b.id)) invalidateSessionCache(b.chatId || b.id);
            } catch (e) {}
          }
        }
        return origFetch(url, opts, timeoutMs);
      }
      var ttl = getChatSwrTtl(u);
      if (ttl <= 0) return origFetch(url, opts, timeoutMs);
      var now = Date.now();
      var hit = swrCache.get(u);
      if (hit && (now - hit.ts) <= ttl) {
        stats.swrHits++;
        return Promise.resolve(cloneRes(hit.res));
      }
      if (inflightGet[u]) {
        stats.netDedup++;
        return inflightGet[u].then(cloneRes);
      }
      var p = origFetch(url, opts, timeoutMs).then(function (res) {
        var b = res && res.body;
        var chatObj = b && b.chat;
        var isLive = !!(chatObj && (chatObj.running || chatObj.booting || chatObj.status === 'starting'));
        if (res && res.ok && b && b.ok !== false && !isLive) {
          lruSet(swrCache, u, { ts: Date.now(), res: cloneRes(res) }, SWR_CACHE_MAX);
          if (chatObj && chatObj.id && !chatObj.incremental) writeSessionCache(chatObj);
        }
        return res;
      }).finally(function () {
        delete inflightGet[u];
      });
      inflightGet[u] = p;
      return p;
    };
    fastFetch._cgPerfWrapped = true;
    window.fetchJson = fastFetch;
  }

  function installSessionSwitchAndPrefetch() {
    if (typeof window.cgSelectSession === 'function' && !window.cgSelectSession._cgPerfWrapped) {
      var origSelect = window.cgSelectSession;
      var fastSelect = function (chatId, harness, taskId) {
        var cid = Number(chatId || 0);
        origSelect(chatId, harness, taskId);
        if (cid && typeof cgState !== 'undefined' && cgState && !cgState.detail) {
          var cached = readSessionCache(cid);
          if (cached) {
            stats.sessHits++;
            cgState.detail = cached;
            cgState.harness = cached.harness || cgState.harness;
            cgState.projectKey = cached.projectKey || '';
            if (window.cgQNav && window.cgQNav.syncWindowMeta) window.cgQNav.syncWindowMeta(cached);
            if (typeof cgRenderHeader === 'function') cgRenderHeader();
            if (typeof cgRenderThread === 'function') cgRenderThread();
          }
        }
      };
      fastSelect._cgPerfWrapped = true;
      window.cgSelectSession = fastSelect;
    }

    if (typeof window.__abOnChatDelta === 'function' && !window.__abOnChatDelta._cgPerfWrapped) {
      var origDelta = window.__abOnChatDelta;
      var wrappedDelta = function (ev) {
        if (ev && ev.chatId && (ev.kind === 'state' || ev.kind === 'tool' || ev.kind === 'plan')) {
          invalidateChatSwr('id=' + ev.chatId);
          invalidateSessionCache(ev.chatId);
        }
        return origDelta(ev);
      };
      wrappedDelta._cgPerfWrapped = true;
      window.__abOnChatDelta = wrappedDelta;
    }

    var hoverTimer = 0;
    if (!document._cgHoverPrefetchBound) {
      document._cgHoverPrefetchBound = true;
      document.addEventListener('pointerenter', function (ev) {
        var el = ev.target && ev.target.closest ? ev.target.closest('#cg-sess-list [data-cg-sess]') : null;
        if (!el) return;
        var cid = Number(el.getAttribute('data-cg-sess') || 0);
        if (!cid || (typeof cgState !== 'undefined' && cgState && Number(cgState.chatId) === cid)) return;
        if (readSessionCache(cid)) return;
        if (hoverTimer) clearTimeout(hoverTimer);
        hoverTimer = setTimeout(function () {
          hoverTimer = 0;
          var url = '/_board/api/chat/detail?id=' + encodeURIComponent(cid) + '&limit=60';
          if (inflightGet[url] || swrCache.has(url)) return;
          stats.prefetches++;
          var hdrs = typeof window.headers === 'function' ? window.headers() : { 'Content-Type': 'application/json' };
          window.fetchJson(url, { method: 'GET', headers: hdrs }, 6000).catch(function () {});
        }, 65);
      }, true);
    }
  }

  function init() {
    installMarkdownPerf();
    installContextInfoPerf();
    installFetchPerf();
    installSessionSwitchAndPrefetch();
  }

  window.CgPerf = {
    init: init,
    writeSessionCache: writeSessionCache,
    readSessionCache: readSessionCache,
    invalidateSessionCache: invalidateSessionCache,
    hydrateColdStart: hydrateColdStart,
    stats: function () {
      return Object.assign({}, stats, {
        mdCache: mdCache.size,
        ctxCache: ctxCache.size,
        sessCache: sessCache.size,
        swrCache: swrCache.size
      });
    }
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
