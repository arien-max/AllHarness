/* AllHarness Multi-Agent Collaboration · 10x Runtime Perf Accelerator & Personal Avatar Wiring */
(function(){
'use strict';

var MAX_RICH_CACHE = 300;
var MAX_MSG_CACHE = 400;
var MAX_FULL_ROOMS = 6;
var MAX_SWR_CACHE = 40;

var richCache = new Map();
var mdCache = new Map();
var msgHtmlLru = new Map();
var fullRoomMap = Object.create(null);
var fullRoomOrder = [];
var swrCache = new Map();
var inflightGet = Object.create(null);
var perfStats = { richHits: 0, richMiss: 0, mdHits: 0, msgHits: 0, swrHits: 0, netDedup: 0, prefetches: 0 };

function lruSet(map, key, val, max){
  if(map.has(key)) map.delete(key);
  map.set(key, val);
  if(map.size > max){
    var first = map.keys().next();
    if(!first.done) map.delete(first.value);
  }
}

function escHtml(s){
  return String(s==null?'':s).replace(/[&<>"']/g,function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

/* ── 1. 富文本与 Markdown 10x 短路 + LRU 缓存 ── */
window.__masRichCache = richCache;

function installRichPerf(){
  if(typeof window === 'undefined') return;
  if(typeof window.masEnhanceRichHtml === 'function' && !window.masEnhanceRichHtml._masPerfWrapped){
    var origEnhance = window.masEnhanceRichHtml;
    var fastEnhance = function(html){
      var out = String(html || '');
      if(!out) return out;
      if(out.indexOf('<strong') < 0 && out.indexOf('<b') < 0 && out.indexOf('<blockquote') < 0 && out.indexOf('<h') < 0 && out.indexOf('[') < 0){
        perfStats.richHits++;
        return out;
      }
      if(out.length <= 24000 && richCache.has(out)){
        perfStats.richHits++;
        var hit = richCache.get(out);
        richCache.delete(out); richCache.set(out, hit);
        return hit;
      }
      perfStats.richMiss++;
      var res = origEnhance(out);
      if(out.length <= 24000) lruSet(richCache, out, res, MAX_RICH_CACHE);
      return res;
    };
    fastEnhance._masPerfWrapped = true;
    window.masEnhanceRichHtml = fastEnhance;
  }
  if(typeof window.cgRenderMarkdown === 'function' && !window.cgRenderMarkdown._masPerfWrapped){
    var origMd = window.cgRenderMarkdown;
    var fastMd = function(raw, streaming){
      var s = String(raw || '');
      if(!streaming && s.length <= 20000){
        if(mdCache.has(s)){
          perfStats.mdHits++;
          var hit = mdCache.get(s);
          mdCache.delete(s); mdCache.set(s, hit);
          return hit;
        }
        var rendered = origMd(s, false);
        lruSet(mdCache, s, rendered, MAX_RICH_CACHE);
        return rendered;
      }
      return origMd(s, streaming);
    };
    fastMd._masPerfWrapped = true;
    window.cgRenderMarkdown = fastMd;
  }
}

/* ── 2. 网关个人头像无缝接入 & 消息 HTML 跨房间缓存 ── */
function patchUserMessageHtml(html, m){
  if(!html) return html;
  var out = String(html);
  if(m && m.sender === 'user' && window.MasAvatars && typeof MasAvatars.renderUserSvg === 'function'){
    var userSvg = MasAvatars.renderUserSvg(30);
    out = out.replace(/<div class="mas-avatar" aria-hidden="true">[\s\S]*?<\/div>/, '<div class="mas-avatar is-svg" aria-hidden="true">' + userSvg + '</div>');
    if(typeof MasAvatars.getUserDisplayName === 'function'){
      var customName = MasAvatars.getUserDisplayName('');
      if(customName){
        out = out.replace(/(<div class="mas-msg-main"><header><strong>)[^<]*(<\/strong>)/, '$1' + escHtml(customName) + '$2');
      }
    }
  } else if(out.indexOf('class="mas-av-svg"') >= 0 && out.indexOf('class="mas-avatar"') >= 0){
    out = out.replace('<div class="mas-avatar"', '<div class="mas-avatar is-svg"');
  }
  return out;
}

function installMessagePerf(){
  if(typeof window === 'undefined' || !window.masMsgViews || typeof window.masMsgViews.messageHtml !== 'function') return;
  if(window.masMsgViews.messageHtml._masPerfWrapped) return;
  var origMsgHtml = window.masMsgViews.messageHtml;
  var wrappedMsgHtml = function(m, procEntries, ctx, c){
    ctx = ctx || {};
    var pVer = (m && m.sender === 'user' && window.MasAvatars && typeof MasAvatars.personalVersion === 'function')
      ? MasAvatars.personalVersion() : 0;
    if(!ctx.isEditing && m && m.seq){
      var lang = typeof state !== 'undefined' ? (state.lang || '') : '';
      var procCount = procEntries ? procEntries.length : 0;
      var lastProc = procCount ? procEntries[procCount - 1] : null;
      var procSig = procCount ? (procCount + ':' + (lastProc.seq || 0) + ':' + String(lastProc.text || '').length) : '0';
      var ctxSig = [ctx.isLastUserFailed?1:0, ctx.isLatestError?1:0, ctx.hasPrevUser?1:0].join(':');
      var cacheKey = [m.seq, m.sender || '', lang, String(m.text || '').length, ctxSig, procSig, pVer].join('|');
      if(msgHtmlLru.has(cacheKey)){
        perfStats.msgHits++;
        var cached = msgHtmlLru.get(cacheKey);
        msgHtmlLru.delete(cacheKey); msgHtmlLru.set(cacheKey, cached);
        return cached;
      }
      var res = patchUserMessageHtml(origMsgHtml(m, procEntries, ctx, c), m);
      lruSet(msgHtmlLru, cacheKey, res, MAX_MSG_CACHE);
      return res;
    }
    return patchUserMessageHtml(origMsgHtml(m, procEntries, ctx, c), m);
  };
  wrappedMsgHtml._masPerfWrapped = true;
  window.masMsgViews.messageHtml = wrappedMsgHtml;
}

window.__masInvalidateUserMsgCache = function(){
  Array.from(msgHtmlLru.keys()).forEach(function(k){
    if(k.indexOf('|user|') >= 0) msgHtmlLru.delete(k);
  });
  Object.keys(fullRoomMap).forEach(function(rid){
    var d = fullRoomMap[rid];
    if(d && Array.isArray(d.messages)){
      d.messages.forEach(function(m){ if(m && m.sender === 'user') delete m._msgHtml; });
    }
  });
};

/* ── 3. 全量内存 LRU 房间缓存 + 原地 Keyed 列表 diff ── */
function installFastHelpers(){
  if(typeof window === 'undefined' || !window.__masFastHelpers) return;
  var fh = window.__masFastHelpers;

  fh.readFullRoomCache = function(rid){
    if(!rid) return null;
    var hit = fullRoomMap[rid];
    if(!hit || !hit.room) return fh.readRoomCache ? fh.readRoomCache(rid) : null;
    var copy = Object.assign({}, hit);
    copy._fromCache = true;
    return copy;
  };

  fh.writeFullRoomCache = function(detailObj, msgsArr){
    if(!detailObj || !detailObj.room || !detailObj.room.id) return;
    var rid = detailObj.room.id;
    fullRoomMap[rid] = Object.assign({}, detailObj, {
      messages: Array.isArray(msgsArr) ? msgsArr.slice() : (detailObj.messages || []).slice(),
      _cachedAt: Date.now()
    });
    var idx = fullRoomOrder.indexOf(rid);
    if(idx >= 0) fullRoomOrder.splice(idx, 1);
    fullRoomOrder.unshift(rid);
    while(fullRoomOrder.length > MAX_FULL_ROOMS){
      var ev = fullRoomOrder.pop();
      if(ev) delete fullRoomMap[ev];
    }
    if(typeof fh._origWriteRoomCache === 'function') fh._origWriteRoomCache(detailObj, msgsArr);
  };
  if(!fh._origWriteRoomCache && typeof fh.writeRoomCache === 'function'){
    fh._origWriteRoomCache = fh.writeRoomCache;
    fh.writeRoomCache = fh.writeFullRoomCache;
  }

  fh.updateFullRoomMessages = function(rid, detailObj, msgsArr, hasMoreOlder){
    if(!rid) return;
    var existing = fullRoomMap[rid] || {};
    var next = Object.assign({}, existing, detailObj || {});
    if(Array.isArray(msgsArr)) next.messages = msgsArr.slice();
    if(typeof hasMoreOlder === 'boolean') next.hasMore = hasMoreOlder;
    next._cachedAt = Date.now();
    delete next._stale;
    fullRoomMap[rid] = next;
    var idx = fullRoomOrder.indexOf(rid);
    if(idx >= 0) fullRoomOrder.splice(idx, 1);
    fullRoomOrder.unshift(rid);
    while(fullRoomOrder.length > MAX_FULL_ROOMS){
      var ev = fullRoomOrder.pop();
      if(ev) delete fullRoomMap[ev];
    }
  };

  fh.evictFullRoomCache = function(rid){
    if(!rid) return;
    delete fullRoomMap[rid];
    var idx = fullRoomOrder.indexOf(rid);
    if(idx >= 0) fullRoomOrder.splice(idx, 1);
    if(typeof fh.evictRoomCache === 'function') fh.evictRoomCache(rid);
  };

  fh.prefetchRoom = function(rid){
    if(!rid) return Promise.resolve(null);
    return prefetchUrl('/_board/api/collaboration/room?id=' + encodeURIComponent(rid) + '&tail=1&limit=100', 4000, function(body){
      if(body && body.room) fh.writeFullRoomCache(body, body.messages || []);
    });
  };

  // 原地 Keyed DOM diff：位置与签名未变时不触碰 DOM，消除列表闪烁；按精确节点集合清理旧节点，杜绝重复渲染
  fh.patchRoomList = function(container, rooms, emptyHtml, ctx){
    if(!container) return;
    if(!rooms || !rooms.length){
      if(container.dataset.emptySig !== emptyHtml){
        container.innerHTML = emptyHtml;
        container.dataset.emptySig = emptyHtml;
      }
      return;
    }
    delete container.dataset.emptySig;
    var existing = Object.create(null);
    Array.prototype.forEach.call(container.children, function(ch){
      var rid = ch.dataset && ch.dataset.id;
      if(rid && !existing[rid]) existing[rid] = ch;
    });
    var seenIds = Object.create(null);
    var nodes = [];
    var keepSet = typeof Set === 'function' ? new Set() : null;
    var parser = document.createElement('div');
    var minuteBucket = Math.floor(Date.now() / 60000);
    var dedupedRooms = [];
    rooms.forEach(function(r){
      if(!r || !r.id || seenIds[r.id]) return;
      seenIds[r.id] = true;
      dedupedRooms.push(r);
      var sum = window.MasUnread ? window.MasUnread.getSummary(r.id) : null;
      var unread = window.MasUnread ? window.MasUnread.unreadInfo(r.id).count : 0;
      var liveMap = window.__abGetCollabLiveExperts ? window.__abGetCollabLiveExperts(r.id) : null;
      var liveKeys = liveMap ? Object.keys(liveMap).sort().join(',') : '';
      var sig = [
        r.id, r.version || 0, r.name || '', r.archived ? 1 : 0, r.projectId || '',
        (r.members || []).join(','), r.id === ctx.roomId ? 1 : 0,
        unread, sum ? (sum.lastDialogSeq || 0) : 0, sum ? Math.round(sum.lastAt || 0) : 0,
        Math.round(r.createdAt || 0), minuteBucket, sum ? (sum.runStatus || '') : '',
        sum ? (sum.inFlightExpertId || '') : '', liveKeys, ctx.lang || '', ctx.projectsRev || 0
      ].join('|');
      var prev = existing[r.id];
      var picked = null;
      if(prev && prev.dataset.roomSig === sig){
        picked = prev;
      } else {
        parser.innerHTML = fh.renderRoomCardHtml(r, ctx);
        picked = parser.firstElementChild;
        if(picked) picked.dataset.roomSig = sig;
      }
      if(picked){
        nodes.push(picked);
        if(keepSet) keepSet.add(picked);
      }
    });
    Array.prototype.slice.call(container.children).forEach(function(ch){
      if(keepSet ? !keepSet.has(ch) : nodes.indexOf(ch) < 0) ch.remove();
    });
    var cur = container.firstElementChild;
    for(var i = 0; i < nodes.length; i++){
      var target = nodes[i];
      if(cur === target){ cur = cur.nextElementSibling; continue; }
      container.insertBefore(target, cur);
    }
    if(window.MasCompaction && typeof window.MasCompaction.syncRoomListBadge === 'function'){
      dedupedRooms.forEach(function(r){
        if(window.MasCompaction.isCompacting && window.MasCompaction.isCompacting(r.id)){
          window.MasCompaction.syncRoomListBadge(r.id, {status: 'running', pct: 12});
        }
      });
    }
  };
}

/* ── 4. 网络层去重 + SWR 缓存 + 悬停预加载 ── */
function getCacheTtlMs(url){
  if(!url) return 0;
  if(url.indexOf('refresh=1') >= 0 || url.indexOf('sinceRev=') >= 0 || url.indexOf('after=') >= 0) return 0;
  if(url.indexOf('/_board/api/collaboration/options') >= 0) return 10000;
  if(url.indexOf('/_board/api/collaboration/mcp/servers') >= 0) return 10000;
  if(url.indexOf('/_board/api/collaboration/skills') >= 0) return 15000;
  if(url.indexOf('/_board/api/collaboration/web-search/config') >= 0) return 10000;
  if(url.indexOf('/_board/api/projects') >= 0) return 10000;
  if(url.indexOf('/_board/api/chat/chains/targets') >= 0) return 15000;
  if(url.indexOf('/_board/api/tasks') >= 0 || url.indexOf('/_board/api/chat/sources') >= 0) return 12000;
  if(url.indexOf('/_board/api/collaboration/room?') >= 0 && url.indexOf('tail=1') >= 0) return 4000;
  if(url.indexOf('/_board/api/collaboration?lite=1') >= 0) return 4000;
  return 0;
}

function invalidateSwrByPrefix(prefix){
  Array.from(swrCache.keys()).forEach(function(k){
    if(!prefix || k.indexOf(prefix) >= 0) swrCache.delete(k);
  });
}

function cloneRes(res){
  try{ return { ok: res.ok, httpOk: res.httpOk, status: res.status, body: res.body, error: res.error }; }catch(e){ return res; }
}

var _origFetchJson = null;

function installFetchPerf(){
  if(typeof window === 'undefined' || typeof window.fetchJson !== 'function') return;
  if(window.fetchJson._masPerfWrapped) return;
  _origFetchJson = window.fetchJson;
  var fastFetchJson = function(url, opts, timeoutMs){
    var method = String((opts && opts.method) || 'GET').toUpperCase();
    var u = String(url || '');
    if(method !== 'GET'){
      if(u.indexOf('/_board/api/collaboration') >= 0){
        invalidateSwrByPrefix('/_board/api/collaboration');
        if(u.indexOf('/send') >= 0 || u.indexOf('/resend') >= 0 || u.indexOf('/control') >= 0 || u.indexOf('/archive') >= 0 || u.indexOf('/context/clear') >= 0){
          fullRoomMap = Object.create(null); fullRoomOrder = [];
        }
      }
      return _origFetchJson(url, opts, timeoutMs);
    }
    var ttl = getCacheTtlMs(u);
    if(ttl <= 0) return _origFetchJson(url, opts, timeoutMs);
    var now = Date.now();
    var hit = swrCache.get(u);
    if(hit && (now - hit.ts) <= ttl){
      perfStats.swrHits++;
      return Promise.resolve(cloneRes(hit.res));
    }
    if(inflightGet[u]){
      perfStats.netDedup++;
      return inflightGet[u].then(cloneRes);
    }
    var p = _origFetchJson(url, opts, timeoutMs).then(function(res){
      var b = res && res.body;
      var activeRoomObj = (b && b.activeRoom) || b;
      var isLiveRun = !!(activeRoomObj && activeRoomObj.runs && activeRoomObj.runs[0] && ['queued','running','awaiting_approval'].indexOf(activeRoomObj.runs[0].status) >= 0);
      var hasLiveLanes = !!(activeRoomObj && Array.isArray(activeRoomObj.liveLanes) && activeRoomObj.liveLanes.length > 0);
      var hasLiveComp = !!(activeRoomObj && activeRoomObj.compactionProgress && activeRoomObj.compactionProgress.status === 'running');
      if(res && res.ok && b && b.ok !== false && !isLiveRun && !hasLiveLanes && !hasLiveComp){
        lruSet(swrCache, u, { ts: Date.now(), res: cloneRes(res) }, MAX_SWR_CACHE);
      }
      return res;
    }).finally(function(){ delete inflightGet[u]; });
    inflightGet[u] = p;
    return p;
  };
  fastFetchJson._masPerfWrapped = true;
  window.fetchJson = fastFetchJson;
}

function prefetchUrl(url, ttlMs, onBody){
  if(typeof window === 'undefined' || typeof window.fetchJson !== 'function') return Promise.resolve(null);
  var hit = swrCache.get(url);
  if(hit && (Date.now() - hit.ts) <= (ttlMs || 6000)) return Promise.resolve(hit.res && hit.res.body);
  if(inflightGet[url]) return inflightGet[url].then(function(r){ return r && r.body; });
  perfStats.prefetches++;
  var hdrs = typeof window.headers === 'function' ? window.headers() : {'Content-Type':'application/json'};
  return window.fetchJson(url, {method:'GET', headers: hdrs}, 12000).then(function(res){
    if(res && res.ok && res.body && typeof onBody === 'function') onBody(res.body);
    return res && res.body;
  }).catch(function(){ return null; });
}

function installDeltaAndHover(){
  if(typeof window === 'undefined') return;
  if(typeof window.__masOnRoomDelta === 'function' && !window.__masOnRoomDelta._masPerfWrapped){
    var origDelta = window.__masOnRoomDelta;
    var wrappedDelta = function(ev){
      if(ev && ev.roomId){
        if(fullRoomMap[ev.roomId]) fullRoomMap[ev.roomId]._stale = true;
        invalidateSwrByPrefix(encodeURIComponent(ev.roomId));
        invalidateSwrByPrefix('/_board/api/collaboration?lite=1');
      }
      return origDelta(ev);
    };
    wrappedDelta._masPerfWrapped = true;
    window.__masOnRoomDelta = wrappedDelta;
  }

  if(typeof window.__masSyncLiveHeaderAvatars === 'function' && !window.__masSyncLiveHeaderAvatars._masPerfWrapped){
    var origHeader = window.__masSyncLiveHeaderAvatars;
    var lastHeaderSig = '';
    var wrappedHeader = function(rid){
      var sig = String(rid || '') + '|' + (window.MasAvatars && MasAvatars.personalVersion ? MasAvatars.personalVersion() : 0);
      var host = document.getElementById('mas-head-roster-host');
      if(host && host.dataset.perfSig === sig && host.firstElementChild) return;
      origHeader(rid);
      if(host) host.dataset.perfSig = sig;
    };
    wrappedHeader._masPerfWrapped = true;
    window.__masSyncLiveHeaderAvatars = wrappedHeader;
  }

  if(typeof document === 'undefined') return;
  var hoverTimer = 0;
  document.addEventListener('pointerenter', function(ev){
    var t = ev.target;
    if(!t || !t.closest) return;
    var navCollab = t.closest('[data-view="collaboration"]');
    var roomBtn = t.closest('.mas-room[data-mas="open-room"]');
    var expBtn = t.closest('[data-mas="experts"], [data-mas="new-room"], [data-mas="edit-room"]');
    var ctxTab = t.closest('[data-mas-ctx="switch-tab"][data-tab="context"]');
    var capBtn = t.closest('[data-mas-cap="open-hub"]');
    if(!navCollab && !roomBtn && !expBtn && !ctxTab && !capBtn) return;
    clearTimeout(hoverTimer);
    hoverTimer = setTimeout(function(){
      if(navCollab){
        var storedRid = '';
        try{ storedRid = localStorage.getItem('allharness.mas.roomId') || ''; }catch(e){}
        prefetchUrl('/_board/api/collaboration?lite=1&limit=100' + (storedRid ? '&roomId=' + encodeURIComponent(storedRid) : ''), 4000);
      }else if(roomBtn && roomBtn.dataset.id){
        if(window.__masFastHelpers && window.__masFastHelpers.prefetchRoom) window.__masFastHelpers.prefetchRoom(roomBtn.dataset.id);
      }else if(expBtn){
        prefetchUrl('/_board/api/collaboration/options', 10000);
      }else if(ctxTab){
        prefetchUrl('/_board/api/tasks?page=1&pageSize=12&sort=updated_desc&includeClosed=1', 12000);
      }else if(capBtn){
        prefetchUrl('/_board/api/collaboration/mcp/servers', 10000);
        prefetchUrl('/_board/api/collaboration/skills?limit=300', 15000);
      }
    }, 65);
  }, true);

  var ensurePillRaf = 0;
  function schedulePillSync(){
    if(ensurePillRaf) return;
    ensurePillRaf = requestAnimationFrame(function(){
      ensurePillRaf = 0;
      if(window.MasAvatars && typeof MasAvatars.ensurePersonalToolbarPill === 'function'){
        MasAvatars.ensurePersonalToolbarPill();
      }
    });
  }

  var masRoot = document.getElementById('mas-root');
  if(masRoot && typeof MutationObserver === 'function' && !masRoot._masPerfObs){
    masRoot._masPerfObs = new MutationObserver(schedulePillSync);
    masRoot._masPerfObs.observe(masRoot, { childList: true, subtree: false });
  }

  if(typeof window.addEventListener === 'function'){
    window.addEventListener('cockpit:viewchange', function(e){
      if(e && e.detail && e.detail.view === 'collaboration'){
        schedulePillSync();
        var idle = typeof requestIdleCallback === 'function' ? requestIdleCallback : function(fn){ return setTimeout(fn, 350); };
        idle(function(){ prefetchUrl('/_board/api/collaboration/options', 10000); });
      }
    });
  }
}

function init(){
  installRichPerf();
  installMessagePerf();
  installFastHelpers();
  installFetchPerf();
  installDeltaAndHover();
  if(typeof document !== 'undefined' && window.MasAvatars && typeof MasAvatars.ensurePersonalToolbarPill === 'function'){
    MasAvatars.ensurePersonalToolbarPill();
  }
}

if(typeof document !== 'undefined'){
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
}

window.MasPerf = {
  init: init,
  stats: function(){ return Object.assign({ richCacheSize: richCache.size, mdCacheSize: mdCache.size, msgCacheSize: msgHtmlLru.size, fullRooms: fullRoomOrder.length, swrSize: swrCache.size }, perfStats); },
  clearCache: function(){ richCache.clear(); mdCache.clear(); msgHtmlLru.clear(); swrCache.clear(); fullRoomMap = Object.create(null); fullRoomOrder = []; },
  prefetchUrl: prefetchUrl
};

/* ── 5. 历史分批加载与活跃窗口治理 ── */
window.MasHistory = (function(){
  var VISIBLE_BATCH_SIZE = 10;
  var RAW_FETCH_LIMIT = 200;
  var MAX_FETCH_PAGES = 8;
  var IDLE_HIDE_MS = 30 * 60 * 1000;
  var ACTIVITY_KEY = 'allharness.mas.roomActivity.v1';

  var activityMap = Object.create(null);
  var activityHydrated = false;
  var persistTimer = 0;
  var roomOlderBuf = Object.create(null);

  function isProcessMessage(m){
    return !!m && m.sender === 'system' && m.step !== 'error' && m.step !== 'compact' && (!!m.agentId || !!m.step || /^(开始|完成|Start|Done)\s/.test(String(m.text || '')));
  }

  function isVisibleMessage(m){
    return !!m && !isProcessMessage(m);
  }

  function countVisible(msgs){
    var n = 0;
    if(!Array.isArray(msgs)) return 0;
    for(var i = 0; i < msgs.length; i++){
      if(isVisibleMessage(msgs[i])) n++;
    }
    return n;
  }

  function mergeSortedUnique(olderMsgs, newerMsgs){
    var bySeq = Object.create(null);
    var out = [];
    var add = function(list){
      if(!Array.isArray(list)) return;
      for(var i = 0; i < list.length; i++){
        var m = list[i];
        if(!m || m.seq == null) continue;
        var k = Number(m.seq);
        if(!bySeq[k]){
          bySeq[k] = m;
          out.push(m);
        }
      }
    };
    add(olderMsgs);
    add(newerMsgs);
    out.sort(function(a, b){ return Number(a.seq) - Number(b.seq); });
    return out;
  }

  function takeOlderBatch(buf, targetVisible, serverHasMore){
    var arr = Array.isArray(buf) ? buf : [];
    var target = Math.max(1, Number(targetVisible) || VISIBLE_BATCH_SIZE);
    var visCount = 0;
    for(var i = arr.length - 1; i >= 0; i--){
      if(isVisibleMessage(arr[i])){
        if(visCount === target){
          var cut = i + 1;
          return { ready: true, batch: arr.slice(cut), rest: arr.slice(0, cut), visibleCount: visCount };
        }
        visCount++;
      }
    }
    if(!serverHasMore){
      return { ready: true, batch: arr.slice(), rest: [], visibleCount: visCount };
    }
    if(visCount === target && arr[0] && arr[0].sender === 'user'){
      return { ready: true, batch: arr.slice(), rest: [], visibleCount: visCount };
    }
    return { ready: false, batch: [], rest: arr, visibleCount: visCount };
  }

  function splitLatestVisible(msgs, targetVisible){
    var arr = Array.isArray(msgs) ? msgs : [];
    var target = Math.max(1, Number(targetVisible) || VISIBLE_BATCH_SIZE);
    var visCount = 0;
    for(var i = arr.length - 1; i >= 0; i--){
      if(isVisibleMessage(arr[i])){
        if(visCount === target){
          var cut = i + 1;
          return { head: arr.slice(0, cut), tail: arr.slice(cut), trimmed: true, visibleCount: visCount };
        }
        visCount++;
      }
    }
    return { head: [], tail: arr.slice(), trimmed: false, visibleCount: visCount };
  }

  function ensureActivityHydrated(){
    if(activityHydrated) return;
    activityHydrated = true;
    try{
      var raw = localStorage.getItem(ACTIVITY_KEY);
      if(!raw) return;
      var parsed = JSON.parse(raw);
      if(parsed && typeof parsed === 'object'){
        Object.keys(parsed).forEach(function(k){
          var rec = parsed[k];
          if(rec && Number(rec.lastOpAt) > 0){
            activityMap[k] = { lastOpAt: Number(rec.lastOpAt) };
          }
        });
      }
    }catch(e){}
  }

  function schedulePersistActivity(){
    if(persistTimer) return;
    persistTimer = setTimeout(function(){
      persistTimer = 0;
      try{
        var keys = Object.keys(activityMap);
        keys.sort(function(a, b){ return (activityMap[b].lastOpAt || 0) - (activityMap[a].lastOpAt || 0); });
        var slim = {};
        for(var i = 0; i < Math.min(30, keys.length); i++){
          slim[keys[i]] = activityMap[keys[i]];
        }
        localStorage.setItem(ACTIVITY_KEY, JSON.stringify(slim));
      }catch(e){}
    }, 4000);
  }

  function touchRoom(rid, nowMs){
    if(!rid) return;
    ensureActivityHydrated();
    var ts = Number(nowMs) || Date.now();
    var prev = activityMap[rid];
    activityMap[rid] = { lastOpAt: ts };
    if(!prev || (ts - prev.lastOpAt) >= 4000) schedulePersistActivity();
  }

  function isRecentlyActive(rid, nowMs){
    if(!rid) return false;
    ensureActivityHydrated();
    var rec = activityMap[rid];
    if(!rec || !rec.lastOpAt) return false;
    var now = Number(nowMs) || Date.now();
    return (now - rec.lastOpAt) < IDLE_HIDE_MS;
  }

  function clearOlderBuffer(rid){
    if(rid) delete roomOlderBuf[rid];
  }

  function seedOlderBuffer(rid, headMsgs, serverHasMore){
    if(!rid) return;
    var arr = Array.isArray(headMsgs) ? headMsgs.slice() : [];
    roomOlderBuf[rid] = {
      buf: arr,
      serverHasMore: !!serverHasMore,
      minFetchedSeq: arr.length ? Number(arr[0].seq) : 0
    };
  }

  function prepareTailLoad(rid, incomingMsgs, serverHasMore, nowMs, clearedSeq){
    var arr = Array.isArray(incomingMsgs) ? incomingMsgs.slice() : [];
    var cSeq = Number(clearedSeq) || 0;
    if(cSeq > 0 && arr.length){
      var cutIdx = -1;
      for(var ci = 0; ci < arr.length; ci++){
        if(Number(arr[ci] && arr[ci].seq) >= cSeq){ cutIdx = ci; break; }
      }
      if(cutIdx >= 0){
        var preClear = arr.slice(0, cutIdx);
        var postClear = arr.slice(cutIdx);
        var activePost = isRecentlyActive(rid, nowMs);
        if(!activePost){
          var splitPost = splitLatestVisible(postClear, VISIBLE_BATCH_SIZE);
          if(splitPost.trimmed){
            seedOlderBuffer(rid, preClear.concat(splitPost.head), serverHasMore);
            return { messages: splitPost.tail, hasMoreOlder: preClear.length > 0 || splitPost.head.length > 0 || !!serverHasMore, needTopUp: false };
          }
        }
        seedOlderBuffer(rid, preClear, serverHasMore);
        return { messages: postClear, hasMoreOlder: preClear.length > 0 || !!serverHasMore, needTopUp: false };
      }
      seedOlderBuffer(rid, arr, serverHasMore);
      return { messages: [], hasMoreOlder: true, needTopUp: false };
    }
    var active = isRecentlyActive(rid, nowMs);
    if(!active){
      var split = splitLatestVisible(arr, VISIBLE_BATCH_SIZE);
      if(split.trimmed){
        seedOlderBuffer(rid, split.head, serverHasMore);
        return {
          messages: split.tail,
          hasMoreOlder: split.head.length > 0 || !!serverHasMore,
          needTopUp: split.visibleCount < VISIBLE_BATCH_SIZE && !!serverHasMore
        };
      }
      seedOlderBuffer(rid, [], serverHasMore);
      return {
        messages: split.tail,
        hasMoreOlder: !!serverHasMore,
        needTopUp: split.visibleCount < VISIBLE_BATCH_SIZE && !!serverHasMore
      };
    }
    seedOlderBuffer(rid, [], serverHasMore);
    return {
      messages: arr,
      hasMoreOlder: !!serverHasMore,
      needTopUp: countVisible(arr) < VISIBLE_BATCH_SIZE && !!serverHasMore
    };
  }

  function fetchOlderBatch(opts){
    opts = opts || {};
    var rid = opts.roomId;
    var target = Math.max(1, Number(opts.targetVisible) || VISIBLE_BATCH_SIZE);
    var oldestSeq = Number(opts.oldestSeq) || 0;
    if(!rid || !oldestSeq) return Promise.resolve({ res: null, messages: [], hasMore: false, visibleCount: 0 });
    var st = roomOlderBuf[rid];
    if(!st){
      st = { buf: [], serverHasMore: !!opts.hasMoreOlder, minFetchedSeq: oldestSeq };
      roomOlderBuf[rid] = st;
    } else if(opts.hasMoreOlder && !st.buf.length && !st.serverHasMore){
      st.serverHasMore = true;
    }
    var lastRes = null;
    var pages = 0;

    function step(){
      if(opts.isStale && opts.isStale()) return Promise.resolve(null);
      var parsed = takeOlderBatch(st.buf, target, st.serverHasMore);
      if(parsed.ready || !st.serverHasMore || pages >= MAX_FETCH_PAGES){
        if(!parsed.ready){
          var all = st.buf.slice();
          st.buf = [];
          return Promise.resolve({
            res: lastRes,
            messages: all,
            hasMore: !!st.serverHasMore,
            visibleCount: countVisible(all)
          });
        }
        st.buf = parsed.rest;
        return Promise.resolve({
          res: lastRes,
          messages: parsed.batch,
          hasMore: parsed.rest.length > 0 || !!st.serverHasMore,
          visibleCount: parsed.visibleCount
        });
      }
      var cursorBefore = st.buf.length ? Number(st.buf[0].seq) : (st.minFetchedSeq || oldestSeq);
      if(!cursorBefore || cursorBefore <= 1){
        st.serverHasMore = false;
        return step();
      }
      pages++;
      var qs = '/room?id=' + encodeURIComponent(rid) + '&before=' + encodeURIComponent(cursorBefore) + '&limit=' + RAW_FETCH_LIMIT + (opts.includeArchived ? '&includeArchived=1' : '');
      return opts.request(qs).then(function(res){
        if(opts.isStale && opts.isStale()) return null;
        if(!res || !res.room){
          st.serverHasMore = false;
          return step();
        }
        lastRes = res;
        var inc = Array.isArray(res.messages) ? res.messages : [];
        if(!inc.length){
          st.serverHasMore = false;
        } else {
          st.buf = mergeSortedUnique(inc, st.buf);
          st.minFetchedSeq = Number(st.buf[0].seq) || cursorBefore;
          st.serverHasMore = !!res.hasMore;
        }
        return step();
      });
    }

    return step();
  }

  function ensureInitialVisibleCount(opts){
    opts = opts || {};
    var msgs = opts.messages || [];
    var curVis = countVisible(msgs);
    if(curVis >= VISIBLE_BATCH_SIZE || !opts.hasMoreOlder || !opts.oldestSeq) return Promise.resolve(null);
    return fetchOlderBatch({
      roomId: opts.roomId,
      oldestSeq: opts.oldestSeq,
      hasMoreOlder: opts.hasMoreOlder,
      includeArchived: opts.includeArchived,
      request: opts.request,
      isStale: opts.isStale,
      targetVisible: VISIBLE_BATCH_SIZE - curVis
    });
  }

  function checkIdleAutoHide(ctx){
    if(!ctx) return false;
    var rid = ctx.getRoomId ? ctx.getRoomId() : '';
    if(!rid) return false;
    if(typeof state !== 'undefined' && state.view !== 'collaboration') return false;
    if(ctx.getTab && ctx.getTab() !== 'rooms') return false;
    if(ctx.isEditing && ctx.isEditing()) return false;
    if(typeof document !== 'undefined' && document.getElementById('mas-room-form')) return false;
    var detail = ctx.getDetail ? ctx.getDetail() : null;
    if(!detail || !detail.room || detail.room.id !== rid) return false;
    if(isRecentlyActive(rid, ctx.nowMs)) return false;

    if(ctx.hasMoreNewer && ctx.hasMoreNewer()){
      clearOlderBuffer(rid);
      if(window.__masFastHelpers && window.__masFastHelpers.evictFullRoomCache) window.__masFastHelpers.evictFullRoomCache(rid);
      if(ctx.reloadLatestSilent) ctx.reloadLatestSilent();
      return true;
    }

    var msgs = ctx.getMessages ? ctx.getMessages() : [];
    if(countVisible(msgs) > VISIBLE_BATCH_SIZE){
      var split = splitLatestVisible(msgs, VISIBLE_BATCH_SIZE);
      if(split.trimmed){
        var prevSt = roomOlderBuf[rid];
        var srvMore = prevSt ? !!prevSt.serverHasMore : !!(ctx.hasMoreOlder && ctx.hasMoreOlder());
        var nextBuf = (prevSt && prevSt.buf && prevSt.buf.length) ? mergeSortedUnique(prevSt.buf, split.head) : split.head;
        seedOlderBuffer(rid, nextBuf, srvMore);
        if(window.__masFastHelpers && window.__masFastHelpers.updateFullRoomMessages){
          window.__masFastHelpers.updateFullRoomMessages(rid, detail, split.tail, true);
        }
        if(ctx.applySilentCollapse) ctx.applySilentCollapse(split.tail, true);
        return true;
      }
    }

    if(ctx.isUserScrolledUp && ctx.isUserScrolledUp()){
      if(ctx.snapLatestSilent) ctx.snapLatestSilent();
      return true;
    }
    return false;
  }

  function bindActivityTracking(rootEl, getRoomId, onVisibilityReturn){
    if(!rootEl || rootEl._masActivityBound) return;
    rootEl._masActivityBound = true;
    var onOp = function(ev){
      var rid = getRoomId ? getRoomId() : '';
      if(!rid) return;
      var t = ev && ev.target;
      if(t && t.closest && !t.closest('#mas-conversation, #mas-inspector')) return;
      touchRoom(rid);
    };
    rootEl.addEventListener('pointerdown', onOp, { passive: true });
    rootEl.addEventListener('keydown', onOp, { passive: true });
    rootEl.addEventListener('input', onOp, { passive: true });
    if(typeof document !== 'undefined' && !document._masHistoryVisBound){
      document._masHistoryVisBound = true;
      document.addEventListener('visibilitychange', function(){
        if(!document.hidden && typeof onVisibilityReturn === 'function'){
          onVisibilityReturn();
        }
      });
    }
  }

  return {
    VISIBLE_BATCH_SIZE: VISIBLE_BATCH_SIZE,
    RAW_FETCH_LIMIT: RAW_FETCH_LIMIT,
    IDLE_HIDE_MS: IDLE_HIDE_MS,
    ACTIVITY_KEY: ACTIVITY_KEY,
    isProcessMessage: isProcessMessage,
    isVisibleMessage: isVisibleMessage,
    countVisible: countVisible,
    takeOlderBatch: takeOlderBatch,
    splitLatestVisible: splitLatestVisible,
    touchRoom: touchRoom,
    isRecentlyActive: isRecentlyActive,
    clearOlderBuffer: clearOlderBuffer,
    seedOlderBuffer: seedOlderBuffer,
    prepareTailLoad: prepareTailLoad,
    fetchOlderBatch: fetchOlderBatch,
    ensureInitialVisibleCount: ensureInitialVisibleCount,
    checkIdleAutoHide: checkIdleAutoHide,
    bindActivityTracking: bindActivityTracking
  };
})();
window.MasExpertsHelper = (function(){
  function tr(zh,en){ return typeof state!=='undefined' && state.lang==='en' ? en : zh; }
  function h(s){ return String(s==null?'':s).replace(/[&<>"']/g,function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function option(v,label,sel){ return '<option value="'+h(v)+'"'+(sel?' selected':'')+'>'+h(label)+'</option>'; }
  function permissionOptions(e){
    var value=e.permissionMode||'read-only';
    var modes=[
      ['read-only',tr('只读研究','Read-only research'),tr('最安全的分析与审查模式（新建默认）','Safest mode for analysis and review (default)')],
      ['read-write',tr('读写工作区','Read-write workspace'),tr('映射到当前客户端最高写入档','Maps to the client’s highest write tier')],
      ['bypass',tr('Bypass','Bypass'),tr('跳过 CLI 审批/沙箱 · 高危操作','Skip CLI approvals/sandbox · high risk')],
      ['default',tr('客户端默认','Client default'),tr('沿用该 CLI/harness 的原始权限策略','Use the CLI/harness native policy')]
    ];
    var current=modes.find(function(x){ return x[0]===value; })||modes[0];
    return '<div class="mas-field mas-permission-field"><span class="mas-field-label">'+h(tr('执行权限','Execution permission'))+'</span>'
      +'<select id="mas-permission" class="mas-sr" tabindex="-1" aria-hidden="true">'
      +modes.map(function(x){ return option(x[0],x[1],x[0]===value); }).join('')+'</select>'
      +'<div class="mas-perm-segmented" role="radiogroup" aria-label="'+h(tr('执行权限','Execution permission'))+'">'
      +modes.map(function(x){
        var selected=x[0]===value;
        return '<button type="button" role="radio" class="mas-perm-choice'+(selected?' selected':'')+'" data-perm-choice="'+h(x[0])+'" data-label="'+h(x[1])+'" data-desc="'+h(x[2])+'" aria-checked="'+(selected?'true':'false')+'">'
          +'<span class="mas-perm-dot" aria-hidden="true"></span><span>'+h(x[1])+'</span></button>';
      }).join('')+'</div><div class="mas-perm-detail"><strong>'+h(current[1])+'</strong><span>'+h(current[2])+'</span></div></div>';
  }
  function syncPermissionChoices(value){
    var input=document.getElementById('mas-permission'), selectedButton=null;
    if(input) input.value=value;
    document.querySelectorAll('[data-perm-choice]').forEach(function(btn){
      var selected=btn.dataset.permChoice===value;
      if(selected) selectedButton=btn;
      btn.classList.toggle('selected',selected);
      btn.setAttribute('aria-checked',selected?'true':'false');
    });
    var detail=document.querySelector('.mas-perm-detail');
    if(detail&&selectedButton){
      detail.querySelector('strong').textContent=selectedButton.dataset.label||'';
      detail.querySelector('span').textContent=selectedButton.dataset.desc||'';
    }
  }
  function attrType(value){
    if(typeof value==='boolean') return 'boolean';
    if(typeof value==='number') return 'number';
    if(typeof value==='string') return 'string';
    return 'json';
  }
  function attrRowsFromObject(attrs){
    return Object.keys(attrs||{}).map(function(key){ var value=attrs[key], type=attrType(value); return {key:key,type:type,value:type==='json'?JSON.stringify(value):String(value)}; });
  }
  function attrValueControl(row){
    if(row.type==='boolean') return '<select class="mas-attr-value"><option value="true"'+(row.value==='true'?' selected':'')+'>true</option><option value="false"'+(row.value==='false'?' selected':'')+'>false</option></select>';
    if(row.type==='json') return '<textarea class="mas-attr-value" rows="2" maxlength="1800" placeholder="{…}">'+h(row.value)+'</textarea>';
    return '<input class="mas-attr-value" type="text" maxlength="1800" value="'+h(row.value)+'" placeholder="'+(row.type==='number'?'123':tr('属性值','Value'))+'">';
  }
  function renderAttrEditor(rows, buttonFn){
    var root=document.getElementById('mas-attr-editor'); if(!root) return;
    root.innerHTML=(rows||[]).map(function(row,index){ return '<div class="mas-attr-row" data-index="'+index+'"><input class="mas-attr-key" type="text" maxlength="80" value="'+h(row.key)+'" placeholder="'+h(tr('属性名','Key'))+'"><select class="mas-attr-type"><option value="string"'+(row.type==='string'?' selected':'')+'>'+tr('文本','Text')+'</option><option value="number"'+(row.type==='number'?' selected':'')+'>'+tr('数字','Number')+'</option><option value="boolean"'+(row.type==='boolean'?' selected':'')+'>'+tr('布尔','Boolean')+'</option><option value="json"'+(row.type==='json'?' selected':'')+'>JSON</option></select><div class="mas-attr-value-wrap">'+attrValueControl(row)+'</div>'+buttonFn('attr-remove',tr('删除','Remove'),'data-index="'+index+'"')+'</div>'; }).join('')||'<div class="mas-attr-empty">'+h(tr('暂无属性。可添加擅长框架、语气、输出格式、质量门槛等。','No attributes yet. Add frameworks, tone, output format or quality gates.'))+'</div>';
  }
  function collectAttrRows(){
    return Array.from(document.querySelectorAll('#mas-attr-editor .mas-attr-row')).map(function(row){ return {key:row.querySelector('.mas-attr-key').value.trim(),type:row.querySelector('.mas-attr-type').value,value:row.querySelector('.mas-attr-value').value}; });
  }
  function rowsToAttributes(rows,strict){
    if(rows.length>30) throw new Error(tr('属性最多 30 项','At most 30 attributes'));
    var out={};
    rows.forEach(function(row){
      if(!row.key&&!strict&&!row.value) return;
      if(!row.key) throw new Error(tr('属性名不能为空','Attribute key is required'));
      if(row.key==='__proto__'||row.key==='constructor'||row.key==='prototype') throw new Error(tr('属性名不安全','Unsafe attribute key'));
      if(Object.prototype.hasOwnProperty.call(out,row.key)) throw new Error(tr('属性名不能重复：','Duplicate attribute key: ')+row.key);
      if(row.type==='number'){
        var number=Number(row.value);
        if(!Number.isFinite(number)) throw new Error(row.key+tr(' 必须是有效数字',' must be a valid number'));
        out[row.key]=number;
      }else if(row.type==='boolean') out[row.key]=row.value==='true';
      else if(row.type==='json'){
        try{ out[row.key]=JSON.parse(row.value||'null'); }catch(err){ throw new Error(row.key+tr(' 的 JSON 无效',' has invalid JSON')); }
      }else out[row.key]=row.value;
    });
    return out;
  }
  return {
    permissionOptions: permissionOptions,
    syncPermissionChoices: syncPermissionChoices,
    attrType: attrType,
    attrRowsFromObject: attrRowsFromObject,
    renderAttrEditor: renderAttrEditor,
    collectAttrRows: collectAttrRows,
    rowsToAttributes: rowsToAttributes
  };
})();
})();
