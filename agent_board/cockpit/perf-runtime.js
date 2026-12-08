/* AllHarness Cockpit Runtime Perf: keyed DOM patching, single-RTT bootstrap, retry & 3-tier perf */
(function () {
  var _lastSlowProbeAt = 0;
  var _standaloneMode = false;
  var _ccpMissing = false;
  var _deployCache = null;
  var _deployLegacyCache = null;
  var _healthCache = null;
  var _deployFailStreak = 0;
  var _healthFailStreak = 0;
  var _slowInFlight = false;
  var _coreInFlight = null;
  var _coreQueued = false;
  var _coreQueuedForce = false;
  var _coreQueuedLight = true;
  var _coreSeq = 0;
  var _fallbackTimer = 0;
  var PERF_KEY = 'allharness.cockpit.perf';
  var LEGACY_PERF_KEY = 'flow' + 'ops.cockpit.perf';

  function rowSig(task, ctx) {
    if (!task) return '';
    var tid = Number(task.id);
    var sel = ctx && Number(ctx.selectedId) === tid ? 1 : 0;
    var pin = ctx && ctx.pinnedSet && ctx.pinnedSet.has(tid) ? 1 : 0;
    var lang = (ctx && ctx.lang) || '';
    var msgs = task.msgs || task.messageCount || task.msgCount || 0;
    var scopes = task.scopeCount || (task.scope && task.scope.length) || 0;
    var runSt = (task.latestRun && task.latestRun.status) || '';
    var lvSig = (task.liveness && [task.liveness.state, task.liveness.score, task.liveness.lastSignalSec, task.liveness.headline].join(':')) || '';
    return [
      task.id || '',
      task.status || '',
      task.updatedAt || task.updated_at || '',
      task.title || '',
      task.assignee || '',
      task.agent || '',
      task.priority || '',
      task.mode || '',
      task.stale ? 1 : 0,
      task.remainingMin == null ? '' : task.remainingMin,
      msgs,
      scopes,
      task.project || '',
      runSt,
      lvSig,
      sel,
      pin,
      lang
    ].join('|');
  }

  function patchTaskList(container, rows, rowHtmlFn, emptyHtml, ctx) {
    if (!container) return;
    if (!rows || !rows.length) {
      container.innerHTML = emptyHtml || '';
      return;
    }
    var pinnedSet = new Set();
    if (ctx && Array.isArray(ctx.pinnedIds)) {
      for (var p = 0; p < ctx.pinnedIds.length; p++) {
        pinnedSet.add(Number(ctx.pinnedIds[p]));
      }
    }
    var sigCtx = {
      selectedId: ctx && ctx.selectedId,
      pinnedSet: pinnedSet,
      lang: (ctx && ctx.lang) || ''
    };
    var existing = new Map();
    var children = container.children;
    for (var i = 0; i < children.length; i++) {
      var el = children[i];
      var tid = el.getAttribute && el.getAttribute('data-select-task');
      if (tid) existing.set(String(tid), el);
    }
    var frag = document.createDocumentFragment();
    var parser = document.createElement('div');
    for (var j = 0; j < rows.length; j++) {
      var row = rows[j];
      var key = String(row.id);
      var sig = rowSig(row, sigCtx);
      var prev = existing.get(key);
      if (prev && prev.getAttribute('data-row-sig') === sig) {
        frag.appendChild(prev);
        existing.delete(key);
      } else {
        parser.innerHTML = rowHtmlFn(row);
        var node = parser.firstElementChild;
        if (node) {
          node.setAttribute('data-row-sig', sig);
          frag.appendChild(node);
        }
      }
    }
    container.textContent = '';
    container.appendChild(frag);
  }

  function fetchStable(fetchFn, url, opts, timeoutMs, retries) {
    var left = typeof retries === 'number' ? retries : 0;
    var method = (opts && opts.method ? String(opts.method) : 'GET').toUpperCase();
    return fetchFn(url, opts, timeoutMs).then(function (res) {
      var transient = !res || (!res.ok && (res.status === 0 || res.status === 502 || res.status === 503 || res.status === 504));
      if (transient && method === 'GET' && left > 0) {
        var wait = 320 + Math.floor(Math.random() * 180);
        return new Promise(function (resolve) {
          setTimeout(function () {
            resolve(fetchStable(fetchFn, url, opts, timeoutMs, left - 1));
          }, wait);
        });
      }
      return res;
    });
  }

  function buildBootstrapUrl(forceCockpit, ctx) {
    var parts = ['requests=6', 'history=3'];
    if (forceCockpit) {
      parts.push('force=1');
    } else if (ctx && Number(ctx.revision) > 0) {
      parts.push('since_rev=' + encodeURIComponent(String(ctx.revision)));
      if (ctx.light) parts.push('light=1');
    }
    var tq = ctx && ctx.tasksQuery;
    if (tq && typeof tq === 'object') {
      var keys = ['page', 'pageSize', 'sort', 'q', 'client', 'project', 'status'];
      for (var i = 0; i < keys.length; i++) {
        var k = keys[i];
        var v = tq[k];
        if (v !== undefined && v !== null && v !== '') {
          parts.push(encodeURIComponent(k) + '=' + encodeURIComponent(String(v)));
        }
      }
    }
    if (ctx && ctx.selectedTaskId) {
      parts.push('taskId=' + encodeURIComponent(String(ctx.selectedTaskId)));
    }
    return '/_board/api/bootstrap?' + parts.join('&');
  }

  function refreshSlowProbes(fetchFn, hdrs, onSlowUpdate) {
    if (_slowInFlight || _standaloneMode || typeof fetchFn !== 'function') return;
    _slowInFlight = true;
    Promise.all([
      fetchFn('/_deploy/api/status?requests=6&history=3', { headers: hdrs }, 5500).catch(function () { return { ok: false, status: 0 }; }),
      fetchFn('/_deploy/status', {}, 4500).catch(function () { return { ok: false, status: 0 }; }),
      fetchFn('/api/health', {}, 4000).catch(function () { return { ok: false, status: 0 }; })
    ]).then(function (rs) {
      var dFull = rs[0];
      var dLeg = rs[1];
      var hlth = rs[2];
      if (dFull && dFull.ok && dFull.body) {
        _deployCache = dFull.body;
        _deployFailStreak = 0;
      } else {
        _deployFailStreak += 1;
        if (_deployFailStreak >= 2) _deployCache = null;
      }
      if (dLeg && dLeg.ok && dLeg.body) {
        _deployLegacyCache = dLeg.body;
      } else if (_deployFailStreak >= 2) {
        _deployLegacyCache = null;
      }
      if (hlth && hlth.ok && hlth.body) {
        _healthCache = hlth.body;
        _healthFailStreak = 0;
      } else {
        _healthFailStreak += 1;
        if (_healthFailStreak >= 2) _healthCache = null;
      }
      if (typeof onSlowUpdate === 'function') {
        onSlowUpdate({
          deploy: _deployCache,
          deployLegacy: _deployLegacyCache,
          health: _healthCache
        });
      }
    }).finally(function () {
      _slowInFlight = false;
    });
  }

  function refreshBootstrap(forceCockpit, ctx) {
    ctx = ctx || {};
    var url = buildBootstrapUrl(forceCockpit, ctx);
    var fetchFn = typeof ctx.fetchJson === 'function' ? ctx.fetchJson : null;
    var api = typeof ctx.api === 'function' ? ctx.api : null;
    if (!fetchFn && !api) return Promise.resolve(null);

    var hdrs = ctx.headers || {};
    var bootPromise = fetchFn
      ? fetchStable(fetchFn, url, { headers: hdrs }, 8000, 1).then(function (r) {
          return r && r.ok ? r.body : null;
        })
      : api(url);

    return bootPromise.then(function (boot) {
      if (!boot || !boot.ok) return null;
      if (boot.standalone) _standaloneMode = true;
      var now = Date.now();
      var slowGap = ctx.light ? 30000 : 15000;
      var slowDue = !!forceCockpit || !_lastSlowProbeAt || (now - _lastSlowProbeAt) >= slowGap || ctx.view === 'ops';
      if (slowDue && !_standaloneMode && fetchFn) {
        _lastSlowProbeAt = now;
        refreshSlowProbes(fetchFn, hdrs, ctx.onSlowUpdate);
      }
      return {
        unchanged: !!boot.unchanged,
        revision: Number(boot.revision || 0) || 0,
        cockpit: boot.cockpit || null,
        session: boot.session || null,
        tasksPage: boot.tasksPage || null,
        selectedDetail: boot.selectedDetail || null,
        deploy: boot.deploy || _deployCache,
        deployLegacy: boot.deployLegacy || _deployLegacyCache,
        health: boot.health || _healthCache,
        standalone: !!boot.standalone,
        ccpMissing: _ccpMissing
      };
    });
  }

  function runCoreRefresh(forceCockpit, hooks, opts) {
    hooks = hooks || {};
    var isLight = !!(opts && opts.light && !forceCockpit);
    if (_coreInFlight) {
      _coreQueued = true;
      _coreQueuedForce = _coreQueuedForce || !!forceCockpit;
      _coreQueuedLight = _coreQueuedLight && isLight;
      return _coreInFlight;
    }
    var seq = ++_coreSeq;
    var ctx = typeof hooks.getContext === 'function' ? hooks.getContext() : {};
    if (isLight) ctx.light = true;
    _coreInFlight = refreshBootstrap(!!forceCockpit, ctx).then(function (boot) {
      if (seq !== _coreSeq) return null;
      if (boot && boot.cockpit && typeof hooks.applyBootstrap === 'function') {
        return hooks.applyBootstrap(boot, !!forceCockpit);
      }
      if (typeof hooks.refreshLegacy === 'function') {
        return hooks.refreshLegacy(!!forceCockpit);
      }
      return null;
    }).finally(function () {
      _coreInFlight = null;
      if (_coreQueued) {
        var nextForce = _coreQueuedForce;
        var nextLight = _coreQueuedLight;
        _coreQueued = false;
        _coreQueuedForce = false;
        _coreQueuedLight = true;
        runCoreRefresh(nextForce, hooks, { light: nextLight });
      }
    });
    return _coreInFlight;
  }

  function getConfiguredPollMs(opts) {
    var raw = opts && opts.pollMs != null ? Number(opts.pollMs) : 0;
    if (!raw && typeof window.gwGetSettings === 'function') {
      try { raw = Number(window.gwGetSettings().pollMs) || 0; } catch (e) { raw = 0; }
    }
    return (raw >= 2000 && raw <= 120000) ? raw : 0;
  }

  function computeFallbackIntervalMs(opts) {
    opts = opts || {};
    var eco = getPerfMode() === 'eco';
    var sseHealthy = !!opts.sseHealthy;
    var hasActive = !!opts.hasActive;
    var customMs = getConfiguredPollMs(opts);
    var scale = (customMs && customMs !== 10000) ? (customMs / 10000) : 1;
    var clampMs = function (v) { return Math.max(2500, Math.min(180000, Math.round(v * scale))); };
    if (sseHealthy) {
      return clampMs(hasActive ? (eco ? 45000 : 30000) : (eco ? 90000 : 60000));
    }
    return clampMs(hasActive ? (eco ? 15000 : 8000) : (eco ? 30000 : 18000));
  }

  function startAdaptiveFallback(hooks) {
    hooks = hooks || {};
    function clear() {
      if (_fallbackTimer) {
        clearTimeout(_fallbackTimer);
        _fallbackTimer = 0;
      }
    }
    function schedule() {
      clear();
      var sseHealthy = typeof hooks.isSseHealthy === 'function' ? !!hooks.isSseHealthy() : false;
      var hasActive = typeof hooks.hasActiveTasks === 'function' ? !!hooks.hasActiveTasks() : false;
      var waitMs = computeFallbackIntervalMs({ sseHealthy: sseHealthy, hasActive: hasActive });
      _fallbackTimer = setTimeout(function () {
        _fallbackTimer = 0;
        if (!document.hidden && typeof hooks.onTick === 'function') {
          var liveOk = typeof hooks.isSseHealthy === 'function' ? !!hooks.isSseHealthy() : false;
          hooks.onTick({ light: liveOk });
        }
        schedule();
      }, waitMs);
    }
    schedule();
    return { reschedule: schedule, stop: clear };
  }

  function detectDefaultPerfMode() {
    var cores = typeof navigator !== 'undefined' ? (navigator.hardwareConcurrency || 8) : 8;
    var memory = typeof navigator !== 'undefined' ? (navigator.deviceMemory || 8) : 8;
    var reduced = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    if (reduced || cores <= 4 || memory <= 4) return 'eco';
    var isMobile = !!(window.matchMedia && (window.matchMedia('(max-width: 860px)').matches || window.matchMedia('(pointer: coarse)').matches));
    return isMobile ? 'balanced' : 'full';
  }

  function applyPerfMode(mode, persist) {
    var valid = (mode === 'full' || mode === 'balanced' || mode === 'eco') ? mode : detectDefaultPerfMode();
    document.documentElement.dataset.perf = valid;
    if (persist) {
      try { localStorage.setItem(PERF_KEY, valid); } catch (e) {}
    }
    try { window.dispatchEvent(new CustomEvent('cockpit:perfchange', { detail: { mode: valid } })); } catch (e) {}
    return valid;
  }

  function initPerfMode() {
    var saved = '';
    try { saved = localStorage.getItem(PERF_KEY) || localStorage.getItem(LEGACY_PERF_KEY) || ''; } catch (e) {}
    return applyPerfMode(saved || detectDefaultPerfMode(), false);
  }

  function getPerfMode() {
    return document.documentElement.dataset.perf || 'full';
  }

  function cyclePerfMode() {
    var cur = getPerfMode();
    var next = cur === 'balanced' ? 'full' : (cur === 'full' ? 'eco' : 'balanced');
    return applyPerfMode(next, true);
  }

  function bindLifecycle(hooks) {
    if (window.__abLifecycleBound) return;
    window.__abLifecycleBound = true;
    hooks = hooks || {};
    var hiddenAt = 0;
    document.addEventListener('visibilitychange', function () {
      if (document.hidden) {
        hiddenAt = Date.now();
        return;
      }
      var awayMs = hiddenAt ? (Date.now() - hiddenAt) : 0;
      hiddenAt = 0;
      var healthy = typeof hooks.isSseHealthy === 'function' ? hooks.isSseHealthy() : true;
      var pending = typeof hooks.hasPendingRevision === 'function' ? !!hooks.hasPendingRevision() : false;
      if (awayMs > 2500 || !healthy || pending) {
        if (typeof hooks.onResume === 'function') hooks.onResume();
      }
    });
    window.addEventListener('offline', function () {
      if (typeof hooks.onOffline === 'function') hooks.onOffline();
    });
    window.addEventListener('online', function () {
      if (typeof hooks.onOnline === 'function') hooks.onOnline();
    });
    window.addEventListener('pageshow', function (ev) {
      if (ev && ev.persisted && typeof hooks.onResume === 'function') {
        hooks.onResume();
      }
    });
  }

  function markCcpMissing(status) {
    if (status === 404) _ccpMissing = true;
    return _ccpMissing;
  }

  var _periodicJobs = Object.create(null);
  var _periodicClock = 0;

  function _tickPeriodicBus() {
    var now = Date.now();
    var hidden = typeof document !== 'undefined' && !!document.hidden;
    var eco = getPerfMode() === 'eco';
    var keys = Object.keys(_periodicJobs);
    if (!keys.length) {
      if (_periodicClock) {
        clearInterval(_periodicClock);
        _periodicClock = 0;
      }
      return;
    }
    for (var i = 0; i < keys.length; i++) {
      var job = _periodicJobs[keys[i]];
      if (!job) continue;
      if (hidden && !job.runHidden) continue;
      var effMs = eco && job.ecoMultiplier ? Math.round(job.intervalMs * job.ecoMultiplier) : job.intervalMs;
      if (now - job.lastRun >= effMs) {
        job.lastRun = now;
        try { job.fn(); } catch (e) {}
      }
    }
  }

  function schedulePeriodic(id, fn, intervalMs, opts) {
    if (!id || typeof fn !== 'function') return { stop: function () {} };
    opts = opts || {};
    _periodicJobs[String(id)] = {
      fn: fn,
      intervalMs: Math.max(500, Number(intervalMs) || 3000),
      lastRun: opts.immediate ? 0 : Date.now(),
      runHidden: !!opts.runHidden,
      ecoMultiplier: Number(opts.ecoMultiplier) || 1
    };
    if (!_periodicClock) {
      _periodicClock = setInterval(_tickPeriodicBus, 1000);
    }
    return {
      stop: function () {
        delete _periodicJobs[String(id)];
      }
    };
  }

  window.abRowSig = rowSig;
  window.abPatchTaskList = patchTaskList;
  window.abFetchStable = fetchStable;
  window.abRefreshBootstrap = refreshBootstrap;
  window.abRunCoreRefresh = runCoreRefresh;
  window.abComputeFallbackIntervalMs = computeFallbackIntervalMs;
  window.abStartAdaptiveFallback = startAdaptiveFallback;
  window.abInitPerfMode = initPerfMode;
  window.abApplyPerfMode = applyPerfMode;
  window.abGetPerfMode = getPerfMode;
  window.abCyclePerfMode = cyclePerfMode;
  window.abBindLifecycle = bindLifecycle;
  window.abMarkCcpMissing = markCcpMissing;
  window.abSchedulePeriodic = schedulePeriodic;
  window.abShouldSkipCcp = function () { return _standaloneMode || _ccpMissing; };
})();
