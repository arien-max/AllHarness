/* AllHarness Gateway Turbo: global fetch SWR+ETag+dedup & nav-hover API prefetch */
(function () {
  'use strict';

  var MAX_CACHE_ENTRIES = 96;
  var cacheMap = new Map();
  var inflightMap = Object.create(null);
  var bgRevalidating = Object.create(null);
  var prefetchedViews = Object.create(null);
  var stats = {
    swrHits: 0,
    etag304Hits: 0,
    dedupHits: 0,
    netFetches: 0,
    writeInvalidations: 0,
    prefetches: 0
  };

  function isEcoMode() {
    try {
      var mode = document.documentElement.getAttribute('data-perf') || '';
      if (mode === 'eco') return true;
      return (localStorage.getItem('allharness.cockpit.perf') || '') === 'eco';
    } catch (e) {
      return false;
    }
  }

  function lruSet(key, val) {
    if (cacheMap.has(key)) cacheMap.delete(key);
    cacheMap.set(key, val);
    while (cacheMap.size > MAX_CACHE_ENTRIES) {
      var oldest = cacheMap.keys().next();
      if (oldest.done) break;
      cacheMap.delete(oldest.value);
    }
  }

  function normalizePath(urlStr) {
    try {
      var u = new URL(urlStr, window.location.origin);
      if (u.origin !== window.location.origin) return '';
      return u.pathname + u.search;
    } catch (e) {
      return String(urlStr || '');
    }
  }

  function shouldBypassGet(pathWithQuery) {
    if (!pathWithQuery) return true;
    var isApi = pathWithQuery.indexOf('/_board/api/') === 0
      || pathWithQuery.indexOf('/_board/mcp/admin/') === 0
      || pathWithQuery.indexOf('/_deploy/api/') === 0;
    if (!isApi) return true;
    if (pathWithQuery.indexOf('/events') >= 0
      || pathWithQuery.indexOf('/stream') >= 0
      || pathWithQuery.indexOf('/sse') >= 0) {
      return true;
    }
    if (/[?&](force|refresh|nocache)=1\b/i.test(pathWithQuery)) return true;
    if (/[?&](afterId|sinceSeq|sinceRev)=/i.test(pathWithQuery)) return true;
    return false;
  }

  function ttlForPath(pathWithQuery) {
    if (pathWithQuery.indexOf('/_board/api/harnesses') === 0
      || pathWithQuery.indexOf('/_board/api/skills') === 0
      || pathWithQuery.indexOf('/_board/api/kb/') === 0
      || pathWithQuery.indexOf('/_board/api/usage') === 0
      || pathWithQuery.indexOf('/_board/api/context/index') === 0
      || pathWithQuery.indexOf('/_board/api/auth/status') === 0
      || pathWithQuery.indexOf('/_board/api/shared/context') === 0
      || pathWithQuery.indexOf('/_board/api/projects') === 0
      || pathWithQuery.indexOf('/_board/mcp/admin/') === 0) {
      return 10000;
    }
    if (pathWithQuery.indexOf('/_board/api/worktrees') === 0
      || pathWithQuery.indexOf('/_board/api/collaboration') === 0
      || pathWithQuery.indexOf('/_board/api/traces') === 0
      || pathWithQuery.indexOf('/_board/api/chat/list') === 0
      || pathWithQuery.indexOf('/_deploy/api/') === 0) {
      return 4500;
    }
    if (pathWithQuery.indexOf('/_board/api/bootstrap') === 0
      || pathWithQuery.indexOf('/_board/api/cockpit') === 0
      || pathWithQuery.indexOf('/_board/api/summary') === 0
      || pathWithQuery.indexOf('/_board/api/tasks') === 0) {
      return 1500;
    }
    return 2500;
  }

  function writePrefixesForUrl(pathWithQuery) {
    var path = pathWithQuery.split('?')[0];
    if (path.indexOf('/_board/api/kb') === 0) return ['/_board/api/kb'];
    if (path.indexOf('/_board/api/harnesses') === 0) return ['/_board/api/harnesses', '/_board/api/cockpit', '/_board/api/bootstrap', '/_board/api/collaboration'];
    if (path.indexOf('/_board/api/skills') === 0) return ['/_board/api/skills', '/_board/api/shared', '/_board/api/cockpit'];
    if (path.indexOf('/_board/api/projects') === 0) return ['/_board/api/projects', '/_board/api/shared', '/_board/api/skills', '/_board/api/cockpit', '/_board/api/kb'];
    if (path.indexOf('/_board/api/worktrees') === 0) return ['/_board/api/worktrees', '/_board/api/harnesses', '/_board/api/cockpit'];
    if (path.indexOf('/_board/api/collaboration') === 0) return ['/_board/api/collaboration', '/_board/api/cockpit'];
    if (path.indexOf('/_board/api/chat') === 0) return ['/_board/api/chat'];
    if (path.indexOf('/_board/api/usage') === 0) return ['/_board/api/usage'];
    if (path.indexOf('/_board/api/traces') === 0) return ['/_board/api/traces'];
    if (path.indexOf('/_board/api/auth') === 0) return ['/_board/api/auth'];
    if (path.indexOf('/_board/mcp/') === 0) return ['/_board/mcp/', '/_board/api/collaboration'];
    if (path.indexOf('/_deploy/') === 0) return ['/_deploy/'];
    if (path.indexOf('/_board/api/') === 0) {
      return ['/_board/api/bootstrap', '/_board/api/cockpit', '/_board/api/tasks', '/_board/api/summary', '/_board/api/worktrees'];
    }
    return [];
  }

  function invalidateByWriteUrl(pathWithQuery) {
    var prefixes = writePrefixesForUrl(pathWithQuery);
    if (!prefixes.length) return;
    stats.writeInvalidations++;
    cacheMap.forEach(function (_val, key) {
      for (var i = 0; i < prefixes.length; i++) {
        if (key.indexOf(prefixes[i]) === 0) {
          cacheMap.delete(key);
          break;
        }
      }
    });
  }

  function buildResponseFromEntry(entry) {
    var hdrs = new Headers(entry.headers || {});
    hdrs.set('X-Gateway-Turbo-Cache', 'HIT');
    return new Response(entry.bodyText, {
      status: entry.status || 200,
      statusText: entry.statusText || 'OK',
      headers: hdrs
    });
  }

  function cloneHeadersObj(hdrs) {
    var out = {};
    if (!hdrs) return out;
    if (typeof hdrs.forEach === 'function') {
      hdrs.forEach(function (v, k) { out[k] = v; });
    } else {
      Object.keys(hdrs).forEach(function (k) { out[k] = hdrs[k]; });
    }
    return out;
  }

  function installFetchAccelerator() {
    if (typeof window.fetch !== 'function' || window.fetch._gwTurboWrapped) return;
    var origFetch = window.fetch.bind(window);

    function networkFetchWithEtag(input, init, key, existingEntry) {
      if (inflightMap[key]) {
        stats.dedupHits++;
        return inflightMap[key].then(function (r) { return r.clone(); });
      }
      var nextInit = init ? Object.assign({}, init) : {};
      var hdrs = new Headers(nextInit.headers || (input && typeof input === 'object' && input.headers) || undefined);
      if (existingEntry && existingEntry.etag && !hdrs.has('If-None-Match')) {
        hdrs.set('If-None-Match', existingEntry.etag);
      }
      nextInit.headers = hdrs;
      stats.netFetches++;

      var p = origFetch(input, nextInit).then(function (resp) {
        if (resp.status === 304 && existingEntry) {
          stats.etag304Hits++;
          existingEntry.ts = Date.now();
          lruSet(key, existingEntry);
          return buildResponseFromEntry(existingEntry);
        }
        if (resp.ok && resp.status === 200) {
          var ctype = (resp.headers.get('Content-Type') || '').toLowerCase();
          if (ctype.indexOf('application/json') >= 0 || ctype.indexOf('text/') >= 0) {
            var etag = resp.headers.get('ETag') || '';
            var snapHdrs = cloneHeadersObj(resp.headers);
            var cloneForCache = resp.clone();
            cloneForCache.text().then(function (txt) {
              lruSet(key, {
                status: resp.status,
                statusText: resp.statusText,
                headers: snapHdrs,
                bodyText: txt,
                etag: etag,
                ts: Date.now()
              });
            }).catch(function () {});
          }
        }
        return resp;
      }).finally(function () {
        delete inflightMap[key];
      });

      inflightMap[key] = p;
      return p.then(function (r) { return r.clone(); });
    }

    var wrappedFetch = function (input, init) {
      var method = ((init && init.method) || (input && typeof input === 'object' && input.method) || 'GET').toUpperCase();
      var rawUrl = typeof input === 'string' ? input : (input && input.url ? input.url : String(input || ''));
      var pathKey = normalizePath(rawUrl);

      if (method !== 'GET') {
        if (method === 'POST' || method === 'PUT' || method === 'PATCH' || method === 'DELETE') {
          invalidateByWriteUrl(pathKey);
        }
        return origFetch(input, init);
      }

      if (shouldBypassGet(pathKey)) {
        return origFetch(input, init);
      }

      var cached = cacheMap.get(pathKey);
      var ttl = ttlForPath(pathKey);
      if (cached) {
        var age = Date.now() - cached.ts;
        if (age <= ttl) {
          stats.swrHits++;
          if (age > ttl * 0.55 && !bgRevalidating[pathKey] && !inflightMap[pathKey]) {
            bgRevalidating[pathKey] = true;
            networkFetchWithEtag(input, init, pathKey, cached).catch(function () {}).finally(function () {
              delete bgRevalidating[pathKey];
            });
          }
          return Promise.resolve(buildResponseFromEntry(cached));
        }
      }

      return networkFetchWithEtag(input, init, pathKey, cached || null);
    };

    wrappedFetch._gwTurboWrapped = true;
    window.fetch = wrappedFetch;
  }

  installFetchAccelerator();

  /* ── 2. Nav-Hover Predictive API Prefetch ── */
  var VIEW_PREFETCH_APIS = {
    chat: ['/_board/api/chat/list?includeClosed=0&limit=60', '/_board/api/chat/sources'],
    collaboration: ['/_board/api/collaboration'],
    harnesses: ['/_board/api/harnesses/matrix'],
    projects: ['/_board/api/projects', '/_board/api/skills/local?page=1&pageSize=60'],
    kb: ['/_board/api/kb/overview', '/_board/api/kb/health'],
    mcp: ['/_board/mcp/admin/status', '/_board/mcp/admin/external/servers'],
    ops: ['/_board/api/usage', '/_board/api/worktrees'],
    settings: ['/_board/api/auth/status', '/_board/api/gateway/status']
  };

  function prefetchViewApis(viewName) {
    if (!viewName || isEcoMode()) return;
    var now = Date.now();
    if (prefetchedViews[viewName] && (now - prefetchedViews[viewName]) < 8000) return;
    var urls = VIEW_PREFETCH_APIS[viewName];
    if (!urls || !urls.length) return;
    prefetchedViews[viewName] = now;
    var hdrs = {};
    var k = (typeof KEY === 'string' && KEY) || window.__ALLHARNESS_KEY__ || '';
    if (k) hdrs['X-Maintenance-Key'] = k;
    urls.forEach(function (u) {
      if (cacheMap.has(u) || inflightMap[u]) return;
      stats.prefetches++;
      window.fetch(u, { headers: hdrs }).catch(function () {});
    });
  }

  function bindHoverPrefetch() {
    document.addEventListener('pointerenter', function (ev) {
      var nav = ev.target && ev.target.closest ? ev.target.closest('.nav-item[data-view]') : null;
      if (nav) prefetchViewApis(nav.getAttribute('data-view'));
    }, true);
    document.addEventListener('focusin', function (ev) {
      var nav = ev.target && ev.target.closest ? ev.target.closest('.nav-item[data-view]') : null;
      if (nav) prefetchViewApis(nav.getAttribute('data-view'));
    }, true);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', bindHoverPrefetch);
  } else {
    bindHoverPrefetch();
  }

  window.__abGatewayTurboStats = function () {
    return Object.assign({}, stats, { cacheEntries: cacheMap.size });
  };
})();
