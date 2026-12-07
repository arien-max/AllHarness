/* 多Agent协作 · 引用上下文管理、不可变快照弹窗与评审结论闭环 */
(function(){
  'use strict';

  var MAX_REFS = 6;
  var DEFAULT_BUDGET_CHARS = 28000;
  var STORAGE_KEY = 'allharness.mas.ctx.v1';
  var LEGACY_STORAGE_KEY = 'flow' + 'ops.mas.ctx.v1';

  var masCtxState = { byRoom: {}, snapshotCache: {}, inlineCache: {}, previewCache: {} };
  var callbacks = {};

  function safeCall(fnName, fallback) {
    var fn = typeof window !== 'undefined' ? window[fnName] : null;
    return typeof fn === 'function' ? fn : fallback;
  }

  function h(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c) {
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }

  function tr(zh, en) {
    return (typeof window.state !== 'undefined' && window.state && window.state.lang === 'en') ? en : zh;
  }

  function headersJson() {
    var fn = safeCall('headers', null);
    return fn ? fn() : {'Content-Type': 'application/json'};
  }

  function apiFetch(url, opts, timeoutMs) {
    var fn = safeCall('fetchJson', null);
    if (fn) return fn(url, opts || {headers: headersJson()}, timeoutMs || 12000);
    return fetch(url, opts || {headers: headersJson()}).then(function(r) {
      return r.json().catch(function() { return {}; }).then(function(body) {
        return {ok: r.ok, status: r.status, body: body};
      });
    });
  }

  function loadPersistedCtx() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY) || localStorage.getItem(LEGACY_STORAGE_KEY);
      var parsed = raw ? JSON.parse(raw) : null;
      return (parsed && typeof parsed === 'object') ? parsed : {};
    } catch (e) { return {}; }
  }

  function savePersistedCtx() {
    try {
      var all = {};
      var keys = Object.keys(masCtxState.byRoom).slice(-12);
      keys.forEach(function(rid) {
        var st = masCtxState.byRoom[rid];
        if (!st) return;
        all[rid] = {
          tab: st.tab || 'workspace',
          pool: st.pool || 'tasks',
          client: st.client || '',
          taskStatus: st.taskStatus || 'all',
          allProjects: !!st.allProjects,
          reviewMode: st.reviewMode || 'review',
          attachments: (st.attachments || []).slice(0, MAX_REFS).map(function(a) {
            return {
              key: a.key,
              sourceType: a.sourceType,
              sourceId: a.sourceId,
              harness: a.harness,
              clientFamily: a.clientFamily,
              title: a.title,
              preview: a.preview,
              updatedAt: a.updatedAt,
              taskStatus: a.taskStatus,
              project: a.project,
              agent: a.agent,
              messageCount: a.messageCount,
              useCompressed: !!a.useCompressed
            };
          })
        };
      });
      localStorage.setItem(STORAGE_KEY, JSON.stringify(all));
    } catch (e) {}
  }

  function roomState(roomId) {
    var rid = String(roomId || '_default');
    if (!masCtxState.byRoom[rid]) {
      var saved = loadPersistedCtx()[rid] || {};
      masCtxState.byRoom[rid] = {
        roomId: rid,
        tab: saved.tab === 'context' ? 'context' : 'workspace',
        pool: saved.pool === 'sessions' ? 'sessions' : 'tasks',
        attachments: Array.isArray(saved.attachments) ? saved.attachments.slice(0, MAX_REFS) : [],
        expandedKeys: {},
        reviewMode: saved.reviewMode === 'discussion' ? 'discussion' : 'review',
        searchOpen: false,
        filterOpen: false,
        q: '',
        client: String(saved.client || ''),
        taskStatus: String(saved.taskStatus || 'all'),
        allProjects: !!saved.allProjects,
        page: 1,
        loading: false,
        error: '',
        items: [],
        total: 0,
        clients: [],
        clientCounts: {},
        clientsProbed: false
      };
    }
    return masCtxState.byRoom[rid];
  }

  function currentRoomProjectId() {
    if (typeof window.gpGetProject === 'function') {
      var gp = window.gpGetProject();
      if (gp) return gp;
    }
    return (callbacks.getRoomProjectId && callbacks.getRoomProjectId()) || '';
  }

  function activeRoomId() {
    return (callbacks.getRoomId && callbacks.getRoomId()) || '';
  }

  function badgeHtmlSafe(harness) {
    var fn = safeCall('harnessBadgeHtml', null);
    if (fn) {
      try { return fn(harness || 'cli', {compact: true}); } catch (e) {}
    }
    return '<span class="mas-ctx-pill">' + h(harness || 'CLI') + '</span>';
  }

  function familyBadgeSafe(src) {
    var famFn = safeCall('clientFamilyOf', null);
    var bFn = safeCall('clientFamilyBadge', null);
    if (famFn && bFn) {
      try { return bFn(famFn(src.clientFamily || src.harness)); } catch (e) {}
    }
    return badgeHtmlSafe(src.harness || src.clientFamily || 'CLI');
  }

  function charsLabel(n) {
    n = Number(n) || 0;
    if (n >= 1000) return (n / 1000).toFixed(1) + 'k';
    return String(n);
  }

  function approxTokens(chars) {
    return Math.ceil((Number(chars) || 0) / 2.2);
  }

  function estimateAttachmentChars(att) {
    if (att.useCompressed && att.compressed && att.compressed.compressedText) {
      return att.compressed.compressedText.length;
    }
    var cached = masCtxState.inlineCache[att.key];
    if (cached && cached.ok && cached.charCount) return cached.charCount;
    if (att.sourceType === 'board_task') return 1800;
    return Math.min(12000, Math.max(1600, (Number(att.messageCount) || 8) * 320));
  }

  function normalizeTaskSource(t) {
    var scopes = Array.isArray(t.scope) ? t.scope : (t.scope ? [t.scope] : []);
    var scopeSummary = scopes.slice(0, 3).map(function(s) {
      var parts = String(s).split(/[\\/]/);
      return parts[parts.length - 1] || s;
    }).join(', ');
    if (scopes.length > 3) scopeSummary += ' +' + (scopes.length - 3);
    return {
      key: 'board_task:' + t.id,
      sourceType: 'board_task',
      sourceId: String(t.id),
      harness: t.activeHarness || (t.client && t.client.harness) || 'board',
      clientFamily: t.activeHarness || 'board',
      title: '#' + t.id + ' ' + (t.title || tr('未命名任务', 'Untitled task')),
      preview: scopeSummary ? tr('范围: ', 'Scope: ') + scopeSummary : (t.agent ? tr('负责人: ', 'Owner: ') + t.agent : ''),
      updatedAt: t.updatedAt || t.createdAt || '',
      taskStatus: t.status || '',
      project: t.project || t.projectId || '',
      agent: t.agent || '',
      messageCount: null,
      compressed: null,
      rawTask: t
    };
  }

  function syncTabBadge(rid) {
    var st = roomState(rid);
    var badge = document.getElementById('mas-ctx-tab-badge');
    if (!badge) return;
    var n = st.attachments.length;
    badge.textContent = String(n);
    badge.hidden = n <= 0;
  }

  function syncTabsDom(root, rid) {
    if (!root) return;
    var st = roomState(rid);
    root.querySelectorAll('[data-mas-ctx="switch-tab"]').forEach(function(btn) {
      btn.classList.toggle('is-active', btn.dataset.tab === st.tab);
    });
    var ws = root.querySelector('#mas-insp-pane-workspace');
    var cx = root.querySelector('#mas-insp-pane-context');
    if (ws) ws.hidden = st.tab !== 'workspace';
    if (cx) cx.hidden = st.tab !== 'context';
    syncTabBadge(rid);
  }

  function ensureInspectorShell(root, roomId) {
    if (!root) return null;
    var existing = root.querySelector('#mas-insp-pane-workspace');
    if (!existing || root.dataset.masShellRoom !== String(roomId || '')) {
      root.dataset.masShellRoom = String(roomId || '');
      root.innerHTML =
        '<div class="mas-insp-tabs" id="mas-insp-tabs">' +
          '<button type="button" class="mas-insp-tab" data-mas-ctx="switch-tab" data-tab="workspace">' + h(tr('工作台与审计', 'Workspace & Review')) + '</button>' +
          '<button type="button" class="mas-insp-tab" data-mas-ctx="switch-tab" data-tab="context">' + h(tr('引用上下文', 'Context')) + '<span id="mas-ctx-tab-badge" class="mas-ctx-tab-badge" hidden>0</span></button>' +
        '</div>' +
        '<div id="mas-insp-approval-pin" class="mas-insp-approval-pin" hidden></div>' +
        '<div id="mas-insp-pane-workspace" class="mas-insp-pane"></div>' +
        '<div id="mas-insp-pane-context" class="mas-insp-pane" hidden></div>';
    }
    syncTabsDom(root, roomId);
    if (roomState(roomId).tab === 'context') {
      renderContextPane(roomId);
      probeClientCounts(roomId);
      if (!roomState(roomId).items.length && !roomState(roomId).loading) fetchContextPool(roomId, false);
    }
    return root.querySelector('#mas-insp-pane-workspace');
  }

  function formatCtxTime(raw) {
    if (!raw) return {short: '', full: ''};
    var d = typeof raw === 'number' ? new Date(raw * 1000) : new Date(String(raw));
    if (isNaN(d.getTime())) return {short: String(raw).slice(5, 16), full: String(raw)};
    var pad = function(n) { return n < 10 ? '0' + n : String(n); };
    var full = d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
    var now = new Date();
    var sameDay = d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
    var shortTxt = sameDay
      ? tr('今天 ', 'Today ') + pad(d.getHours()) + ':' + pad(d.getMinutes())
      : (d.getFullYear() === now.getFullYear()
          ? pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes())
          : d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()));
    return {short: shortTxt, full: full};
  }

  function taskStatusMeta(status) {
    var s = String(status || 'open').toLowerCase();
    if (s === 'in_progress' || s === 'running' || s === 'claimed') return {cls: 'is-active', label: tr('进行中', 'Active')};
    if (s === 'done' || s === 'closed' || s === 'completed') return {cls: 'is-done', label: tr('已完成', 'Done')};
    if (s === 'blocked' || s === 'failed') return {cls: 'is-blocked', label: tr('阻塞', 'Blocked')};
    if (s === 'review') return {cls: 'is-review', label: tr('待评审', 'Review')};
    return {cls: '', label: tr('待办', 'Open')};
  }

  function resolveAvailableClients(st) {
    var preferred = ['antigravity', 'codex', 'devin', 'claude-code', 'opencode', 'deepseek-harness', 'gemini-cli', 'aider'];
    var famFn = safeCall('clientFamilyOf', function(x) { return String(x || '').toLowerCase(); });
    var seen = Object.create(null);
    var counts = st.clientCounts || {};
    var list = [];
    function add(rawId) {
      if (!rawId) return;
      var fam = famFn(rawId);
      if (!fam || fam === 'other' || fam === 'board' || seen[fam]) return;
      seen[fam] = true;
      list.push(fam);
    }
    Object.keys(counts).forEach(add);
    (st.clients || []).forEach(add);
    if (typeof window !== 'undefined' && window.state && window.state.harnesses && Array.isArray(window.state.harnesses.items)) {
      window.state.harnesses.items.forEach(function(item) {
        if (item && item.available !== false) add(item.id);
      });
    }
    preferred.forEach(add);
    list.sort(function(a, b) {
      var ca = Number(counts[a] || 0) > 0 ? 0 : 1;
      var cb = Number(counts[b] || 0) > 0 ? 0 : 1;
      if (ca !== cb) return ca - cb;
      var ra = preferred.indexOf(a), rb = preferred.indexOf(b);
      return (ra < 0 ? 99 : ra) - (rb < 0 ? 99 : rb) || a.localeCompare(b);
    });
    return list.slice(0, 8);
  }

  function clientChipLabel(id) {
    var fn = safeCall('clientFamilyLabel', null);
    if (fn) { try { return fn(id); } catch (e) {} }
    return id;
  }

  function clientChipIcon(id) {
    var fn = safeCall('harnessIconTileHtml', null);
    if (fn) { try { return fn(id); } catch (e) {} }
    return '';
  }

  function probeClientCounts(rid) {
    var st = roomState(rid);
    if (st.clientsProbed) return;
    st.clientsProbed = true;
    var proj = currentRoomProjectId();
    var sqs = new URLSearchParams();
    sqs.set('limit', '1');
    if (proj && !st.allProjects) {
      sqs.set('projectOnly', '1');
      sqs.set('project', proj);
    }
    apiFetch('/_board/api/chat/sources?' + sqs.toString(), {headers: headersJson()}, 10000).then(function(res) {
      if (!res || !res.ok || !res.body || !res.body.ok) return;
      st.clientCounts = res.body.clientCounts || {};
      var keys = Object.keys(st.clientCounts);
      if (keys.length) st.clients = keys;
      if (roomState(activeRoomId()).tab === 'context' && activeRoomId() === rid) {
        renderContextPane(rid);
      }
    }).catch(function() {});
  }

  function syncApprovalPin(root, run, isHistorical) {
    if (!root) return;
    var pin = root.querySelector('#mas-insp-approval-pin');
    if (!pin) return;
    var st = roomState(activeRoomId());
    var pending = run && run.pendingApproval && !isHistorical;
    if (pending && st.tab === 'context') {
      pin.hidden = false;
      pin.innerHTML = '<span>' + h(tr('有 1 项待审批调用等待批准', '1 call awaiting approval')) + '</span>' +
        '<button type="button" class="btn sm primary" data-mas-ctx="goto-approval">' + h(tr('去审批', 'Review')) + '</button>';
    } else {
      pin.hidden = true;
      pin.innerHTML = '';
    }
  }

  function fetchContextPool(rid, force) {
    var st = roomState(rid);
    st.loading = true;
    st.error = '';
    renderContextPane(rid);
    var proj = currentRoomProjectId();
    var useProj = !!(proj && !st.allProjects);
    var reqPromise;
    if (st.pool === 'tasks') {
      var tqs = new URLSearchParams();
      tqs.set('page', String(st.page || 1));
      tqs.set('pageSize', '12');
      tqs.set('sort', 'updated_desc');
      if (st.taskStatus === 'active') {
        tqs.set('includeClosed', '0');
      } else if (st.taskStatus === 'closed') {
        tqs.set('includeClosed', '1');
        tqs.set('status', 'done');
      } else {
        tqs.set('includeClosed', '1');
      }
      if (useProj) tqs.set('project', proj);
      if (st.q) tqs.set('q', st.q);
      reqPromise = apiFetch('/_board/api/tasks?' + tqs.toString(), {headers: headersJson()}, 12000).then(function(res) {
        if (!res.ok || !res.body) throw new Error((res.body && res.body.error) || tr('读取任务板失败', 'Failed to load tasks'));
        var rows = (res.body.items || res.body.tasks || []).map(normalizeTaskSource);
        return {items: rows, total: Number(res.body.total != null ? res.body.total : rows.length), clients: []};
      });
    } else {
      var sqs = new URLSearchParams();
      sqs.set('limit', '12');
      sqs.set('offset', String(((st.page || 1) - 1) * 12));
      if (useProj) {
        sqs.set('projectOnly', '1');
        sqs.set('project', proj);
      }
      if (st.client) sqs.set('client', st.client);
      if (st.q) sqs.set('q', st.q);
      if (force) sqs.set('refresh', '1');
      reqPromise = apiFetch('/_board/api/chat/sources?' + sqs.toString(), {headers: headersJson()}, 12000).then(function(res) {
        if (!res.ok || !res.body || !res.body.ok) {
          throw new Error((res.body && res.body.error) || tr('读取本机 Harness 会话失败', 'Failed to load sessions'));
        }
        return {
          items: res.body.items || [],
          total: Number(res.body.total != null ? res.body.total : (res.body.items || []).length),
          clients: Object.keys(res.body.clientCounts || {}),
          clientCounts: res.body.clientCounts || {}
        };
      });
    }
    return reqPromise.then(function(out) {
      st.loading = false;
      st.items = out.items || [];
      st.total = out.total || 0;
      if (out.clients && out.clients.length) st.clients = out.clients;
      if (out.clientCounts) { st.clientCounts = out.clientCounts; st.clientsProbed = true; }
      renderContextPane(rid);
    }).catch(function(err) {
      st.loading = false;
      st.items = [];
      st.error = (err && err.message) || tr('加载失败', 'Load failed');
      renderContextPane(rid);
    });
  }

  function renderContextPane(rid) {
    var pane = document.getElementById('mas-insp-pane-context');
    if (!pane) return;
    try {
      var st = roomState(rid);
      var proj = currentRoomProjectId();
      var attachedSet = new Set(st.attachments.map(function(a) { return a.key; }));
      var toolbarHtml =
        '<div class="mas-ctx-head-wrap">' +
          '<div class="mas-ctx-toolbar">' +
            '<div class="mas-ctx-seg">' +
              '<button type="button" class="mas-ctx-seg-btn' + (st.pool === 'tasks' ? ' is-active' : '') + '" data-mas-ctx="set-pool" data-pool="tasks">' + h(tr('任务看板', 'Board Tasks')) + '</button>' +
              '<button type="button" class="mas-ctx-seg-btn' + (st.pool === 'sessions' ? ' is-active' : '') + '" data-mas-ctx="set-pool" data-pool="sessions">' + h(tr('客户端会话', 'Client Sessions')) + '</button>' +
            '</div>' +
            '<button type="button" class="mas-ctx-tool-btn' + (st.searchOpen || st.q ? ' is-active' : '') + '" data-mas-ctx="toggle-search" title="' + h(tr('搜索', 'Search')) + '">' +
              '<svg viewBox="0 0 16 16"><circle cx="7" cy="7" r="4.5"/><path d="m10.5 10.5 3 3"/></svg>' +
            '</button>' +
            '<button type="button" class="mas-ctx-tool-btn' + (st.filterOpen || st.allProjects || (st.pool === 'tasks' && st.taskStatus !== 'all') ? ' is-active' : '') + '" data-mas-ctx="toggle-filter" title="' + h(tr('筛选条件', 'Filters')) + '">' +
              '<svg viewBox="0 0 16 16"><path d="M2.5 3.5h11l-4.2 5v4l-2.6 1V8.5z"/></svg>' +
            '</button>' +
            '<button type="button" class="mas-ctx-tool-btn" data-mas-ctx="refresh-pool" title="' + h(tr('重新扫描', 'Rescan')) + '">' +
              '<svg viewBox="0 0 16 16"><path d="M13 7a5 5 0 1 0-1.2 4.3M13 3.5v3.6H9.4"/></svg>' +
            '</button>' +
          '</div>' +
          '<div class="mas-ctx-client-rail" role="group" aria-label="' + h(tr('选择上下文来源', 'Context source')) + '">' +
            '<button type="button" class="mas-ctx-client-chip' + (st.pool === 'tasks' && !st.client ? ' is-active' : '') + '" data-mas-ctx="set-pool" data-pool="tasks" title="' + h(tr('默认展示任务看板上下文列表', 'Default: task board context list')) + '">' +
              '<span class="mas-ctx-client-dot is-board" aria-hidden="true"></span><span>' + h(tr('任务看板', 'Board')) + '</span>' +
            '</button>' +
            resolveAvailableClients(st).map(function(cid) {
              var active = st.pool === 'sessions' && st.client === cid;
              var cnt = Number((st.clientCounts && st.clientCounts[cid]) || 0);
              return '<button type="button" class="mas-ctx-client-chip' + (active ? ' is-active' : '') + '" data-mas-ctx="pick-client" data-client="' + h(cid) + '" title="' + h(active ? tr('再次点击取消客户端筛选，回到任务看板', 'Click again to return to task board') : tr('查看 ' + clientChipLabel(cid) + ' 上下文', 'Cite from ' + clientChipLabel(cid))) + '">' +
                clientChipIcon(cid) +
                '<span>' + h(clientChipLabel(cid)) + '</span>' +
                (cnt > 0 ? '<em class="mas-ctx-client-cnt">' + cnt + '</em>' : '') +
              '</button>';
            }).join('') +
          '</div>' +
        '</div>';

      var searchHtml = st.searchOpen
        ? '<div class="mas-ctx-search-row"><input id="mas-ctx-q-inp" type="search" value="' + h(st.q) + '" placeholder="' + h(tr('搜索标题、目录或关键词 (Esc收起)…', 'Search title, path, keyword…')) + '"></div>'
        : '';

      var filterHtml = '';
      if (st.filterOpen) {
        var chips = '';
        if (st.pool === 'sessions') {
          chips = [''].concat(resolveAvailableClients(st)).map(function(c) {
            return '<button type="button" class="mas-ctx-chip' + (st.client === c ? ' is-active' : '') + '" data-mas-ctx="set-client" data-client="' + h(c) + '">' + h(c ? clientChipLabel(c) : tr('全部客户端', 'All Clients')) + '</button>';
          }).join('');
        } else {
          chips = [['all', tr('全部状态', 'All')], ['active', tr('进行中', 'Active')], ['closed', tr('已结清', 'Done')]].map(function(pair) {
            return '<button type="button" class="mas-ctx-chip' + (st.taskStatus === pair[0] ? ' is-active' : '') + '" data-mas-ctx="set-task-status" data-status="' + h(pair[0]) + '">' + h(pair[1]) + '</button>';
          }).join('');
        }
        filterHtml = '<div class="mas-ctx-filter-box"><div class="mas-ctx-filter-chips">' + chips + '</div>' +
          (proj ? '<label class="mas-ctx-proj-toggle"><input type="checkbox" data-mas-ctx="toggle-all-proj"' + (st.allProjects ? ' checked' : '') + '><span>' + h(tr('跨项目查看全部（默认仅当前项目）', 'Show all projects (default current)')) + '</span></label>' : '') +
          '</div>';
      }

      var bodyHtml = '';
      if (st.loading) {
        bodyHtml = '<div class="empty">' + h(tr('正在加载上下文来源…', 'Loading context sources…')) + '</div>';
      } else if (st.error) {
        bodyHtml = '<div class="empty">' + h(st.error) + ' <button type="button" class="btn sm" data-mas-ctx="refresh-pool">' + h(tr('重试', 'Retry')) + '</button></div>';
      } else if (!st.items.length) {
        bodyHtml = '<div class="empty mas-ctx-empty">' +
          '<p>' + h(proj && !st.allProjects ? tr('当前项目暂无匹配项。', 'No items in current project.') : tr('暂无匹配项，可切换来源或清除筛选重试。', 'No matching items.')) + '</p>' +
          '<div class="mas-ctx-empty-acts">' +
            (proj && !st.allProjects ? '<button type="button" class="btn sm" data-mas-ctx="show-all-proj">' + h(tr('查看全部项目', 'Show all projects')) + '</button>' : '') +
            (st.pool === 'tasks' ? '<button type="button" class="btn sm" data-mas-ctx="set-pool" data-pool="sessions">' + h(tr('浏览客户端会话', 'Browse client sessions')) + '</button>' : '') +
          '</div></div>';
      } else {
        bodyHtml = '<div class="mas-ctx-list">' + st.items.map(function(item) {
          var attached = attachedSet.has(item.key);
          var hasComp = !!(item.compressed && item.compressed.compressedText);
          var itemProj = item.project || (item.cwd ? String(item.cwd).split(/[\\/]/).filter(Boolean).pop() : '');
          var crossProj = !!(proj && st.allProjects && item.project && item.project !== proj);
          var tInfo = formatCtxTime(item.updatedAt);
          var isTask = item.sourceType === 'board_task';
          var topLeft = '';
          var metaLeft = '';
          if (isTask) {
            var sm = taskStatusMeta(item.taskStatus);
            var hasHarness = item.harness && item.harness !== 'board' && item.harness !== 'unknown';
            topLeft = '<span class="mas-ctx-status-pill ' + sm.cls + '">' + h(sm.label) + '</span>' +
              (hasHarness ? ' ' + familyBadgeSafe(item) : '') +
              ' <span class="mas-ctx-task-id">#' + h(item.sourceId) + '</span>';
            metaLeft = (item.agent ? tr('负责人 ', 'Owner: ') + item.agent : tr('任务看板', 'Task board')) + (item.project ? ' · ' + item.project : '');
          } else {
            topLeft = familyBadgeSafe(item) + (hasComp ? ' <span class="mas-ctx-pill ok">✦' + h(tr('已压缩', 'Compressed')) + '</span>' : '');
            metaLeft = item.messageCount ? (item.messageCount + tr(' 条消息', ' msgs') + (item.cwd ? ' · ' + String(item.cwd).split(/[\\/]/).filter(Boolean).pop() : '')) : (item.cwd || tr('本机会话', 'Local'));
          }
          if (crossProj) topLeft += ' <span class="mas-ctx-pill warn">⚠' + h(tr('非本项目', 'Other')) + '</span>';
          else if (itemProj && st.allProjects) topLeft += ' <span class="mas-ctx-pill">' + h(itemProj) + '</span>';

          var cleanTitle = isTask ? String(item.title || '').replace(/^#\d+\s+/, '') : (item.title || item.key);
          return '<article class="mas-ctx-card' + (attached ? ' is-attached' : '') + '">' +
            '<div class="mas-ctx-card-top"><span class="mas-ctx-card-badges">' + topLeft + '</span><time class="mono" title="' + h(tInfo.full) + '">' + h(tInfo.short) + '</time></div>' +
            '<div class="mas-ctx-card-title" title="' + h(item.title || item.key) + '">' + h(cleanTitle || item.key) + '</div>' +
            (item.preview ? '<div class="mas-ctx-card-preview">' + h(item.preview) + '</div>' : '') +
            '<div class="mas-ctx-card-meta"><span>' + h(metaLeft) + '</span></div>' +
            '<div class="mas-ctx-card-acts">' +
              '<button type="button" class="btn sm" data-mas-ctx="preview-src" data-key="' + h(item.key) + '">' + h(tr('预览', 'Preview')) + '</button>' +
              '<button type="button" class="btn sm ' + (attached ? 'ok' : 'primary') + '" data-mas-ctx="toggle-attach" data-key="' + h(item.key) + '">' + h(attached ? tr('✓ 已引入', '✓ Cited') : tr('+ 引入评审', '+ Cite')) + '</button>' +
            '</div>' +
          '</article>';
        }).join('') + '</div>';
      }

      var totalPages = Math.max(1, Math.ceil((st.total || 0) / 12));
      var pagerHtml = totalPages > 1
        ? '<div class="mas-ctx-pager"><button type="button" class="btn sm" data-mas-ctx="page-prev"' + (st.page <= 1 ? ' disabled' : '') + '>‹</button><span>' + st.page + ' / ' + totalPages + '</span><button type="button" class="btn sm" data-mas-ctx="page-next"' + (st.page >= totalPages ? ' disabled' : '') + '>›</button></div>'
        : '';

      pane.innerHTML = '<div class="mas-ctx-picker">' + toolbarHtml + searchHtml + filterHtml + bodyHtml + pagerHtml + '</div>';
      if (st.searchOpen) {
        var qi = document.getElementById('mas-ctx-q-inp');
        if (qi) {
          qi.oninput = function() {
            st.q = qi.value;
            st.page = 1;
            clearTimeout(st._qTimer);
            st._qTimer = setTimeout(function() { fetchContextPool(rid, false); }, 280);
          };
          qi.onkeydown = function(ev) {
            if (ev.key === 'Escape') {
              st.searchOpen = false;
              if (st.q) { st.q = ''; st.page = 1; fetchContextPool(rid, false); }
              else renderContextPane(rid);
            }
          };
        }
      }
    } catch (err) {
      pane.innerHTML = '<div class="empty">' + h(tr('引用面板渲染失败：', 'Context panel error: ') + (err && err.message || err)) + ' <button type="button" class="btn sm" data-mas-ctx="refresh-pool">' + h(tr('重试', 'Retry')) + '</button></div>';
    }
  }

  function ensureInlinePreview(rid, key) {
    var cached = masCtxState.inlineCache[key];
    if (cached && (cached.loading || cached.ok || cached.error)) return;
    masCtxState.inlineCache[key] = {loading: true};
    apiFetch('/_board/api/chat/source-detail?sourceKey=' + encodeURIComponent(key) + '&limit=40', {headers: headersJson()}, 12000).then(function(res) {
      if (!res.ok || !res.body || !res.body.ok) {
        masCtxState.inlineCache[key] = {error: (res.body && res.body.error) || tr('读取失败', 'Load failed')};
      } else {
        var msgs = res.body.messages || [];
        var txt = msgs.map(function(m) { return '[' + String(m.role || '').toUpperCase() + '] ' + (m.content || ''); }).join('\n\n');
        masCtxState.inlineCache[key] = {ok: true, text: txt, charCount: txt.length, messageCount: res.body.messageCount};
      }
      renderAttachBar(rid);
    }).catch(function(err) {
      masCtxState.inlineCache[key] = {error: (err && err.message) || tr('读取失败', 'Load failed')};
      renderAttachBar(rid);
    });
  }

  function scheduleServerPreview(rid, st) {
    if (!st.attachments.length || typeof callbacks.request !== 'function') return;
    var refs = st.attachments.map(function(a) {
      return {key: a.key, sourceType: a.sourceType, sourceId: a.sourceId, harness: a.harness, title: a.title, useCompressed: !!a.useCompressed};
    });
    var sig = JSON.stringify([rid, st.reviewMode || 'review', refs.map(function(r) { return [r.key, r.useCompressed]; })]);
    if (masCtxState.previewCache[sig]) return;
    clearTimeout(st._prevTimer);
    st._prevTimer = setTimeout(function() {
      if (masCtxState.previewCache[sig]) return;
      masCtxState.previewCache[sig] = {loading: true};
      callbacks.request('/context/preview', {roomId: rid, contextRefs: refs, reviewMode: st.reviewMode || 'review'}).then(function(res) {
        masCtxState.previewCache[sig] = {ok: true, data: (res && res.preview) || {}};
        renderAttachBar(rid);
      }).catch(function(err) {
        masCtxState.previewCache[sig] = {error: (err && err.message) || tr('预检失败', 'Preview failed')};
        renderAttachBar(rid);
      });
    }, 220);
  }

  function renderAttachBar(rid) {
    var bar = document.getElementById('mas-attach-bar');
    if (!bar) {
      if (typeof console !== 'undefined' && console.warn) console.warn('[masCtx] #mas-attach-bar missing');
      return;
    }
    var st = roomState(rid);
    syncTabBadge(rid);
    if (!st.attachments.length) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    var sig = JSON.stringify([rid, st.reviewMode || 'review', st.attachments.map(function(a) { return [a.key, !!a.useCompressed]; })]);
    var pEntry = masCtxState.previewCache[sig];
    if (!pEntry) scheduleServerPreview(rid, st);
    var pData = pEntry && pEntry.ok ? pEntry.data : null;
    var cov = (pData && pData.coverage) || {};
    var est = (pData && pData.estimate) || {};
    var fallbackChars = st.attachments.reduce(function(sum, a) { return sum + estimateAttachmentChars(a); }, 0);
    var budgetChars = (pData && pData.budgetChars) || DEFAULT_BUDGET_CHARS;
    var isWarn = !!(est.timeoutRisk || cov.omittedCount > 0 || cov.unreadableCount > 0 || (pEntry && pEntry.error));
    var budgetLabel = pData
      ? tr('已引入 ', 'Cited ') + st.attachments.length + '/' + MAX_REFS + tr(' 项 · 约 ', ' · ~') + charsLabel(cov.totalChars || 0) + tr(' 字 / 上限 ', ' chars / cap ') + charsLabel(budgetChars) + tr(' · 估算最坏 ', ' · est worst ') + Math.round(est.estimatedWorstSec || 0) + 's/' + Math.round(est.timeoutSec || 180) + 's'
      : (pEntry && pEntry.error
          ? tr('已引入 ', 'Cited ') + st.attachments.length + '/' + MAX_REFS + tr(' 项 · 预检异常：', ' · Preview error: ') + pEntry.error
          : tr('已引入 ', 'Cited ') + st.attachments.length + '/' + MAX_REFS + tr(' 项 · 约 ', ' · ~') + charsLabel(fallbackChars) + tr(' 字 (服务端预检中…)', ' chars (checking…)'));
    var budgetTitle = pData
      ? tr('服务端单一口径 · 约 ', 'Server estimate · ~') + charsLabel(est.approxTokens || 0) + tr(' tok · 按串行与全部返工轮次估算', ' tok · worst-case serial + repair')
      : tr('等待服务端按当前群聊预算与专家数核算真实体积', 'Waiting for server budget & timeout estimate');
    bar.hidden = false;
    bar.innerHTML =
      '<div class="mas-attach-head">' +
        '<span class="mas-attach-budget' + (isWarn ? ' is-warn' : '') + '" title="' + h(budgetTitle) + '">' +
          h(budgetLabel) +
        '</span>' +
        '<button type="button" class="cg-ctx-block-btn" data-mas-ctx="clear-attach">' + h(tr('清空', 'Clear')) + '</button>' +
      '</div>' +
      '<div class="mas-attach-list">' + st.attachments.map(function(a, idx) {
        var open = !!st.expandedKeys[a.key];
        var hasComp = !!(a.compressed && a.compressed.compressedText);
        var meta = (a.useCompressed ? tr('✦压缩精华', '✦Compressed') : (a.sourceType === 'board_task' ? tr('任务板', 'Task') : (a.messageCount ? a.messageCount + tr('条', 'm') : tr('原文', 'Raw')))) + (a.useCompressed ? '' : ' ≈');
        var bodyHtml = '';
        if (open) {
          if (a.useCompressed && hasComp) {
            bodyHtml = '<div class="mas-ctx-inline-preview"><div class="mas-ctx-inline-note">' + h(tr('实时预览（压缩精华）· 发送后将固化为不可变快照', 'Preview (compressed) · snapshot freezes on send')) + '</div>' + h(a.compressed.compressedText.slice(0, 2000)) + '</div>';
          } else {
            var ic = masCtxState.inlineCache[a.key];
            if (!ic || ic.loading) bodyHtml = '<div class="mas-ctx-inline-preview">' + h(tr('正在加载预览…', 'Loading preview…')) + '</div>';
            else if (ic.error) bodyHtml = '<div class="mas-ctx-inline-preview mas-finding-blk">' + h(ic.error) + '</div>';
            else bodyHtml = '<div class="mas-ctx-inline-preview"><div class="mas-ctx-inline-note">' + h(tr('实时预览 · 发送后将固化为不可变快照', 'Live preview · snapshot freezes on send')) + '</div>' + h((ic.text || '').slice(0, 2000)) + '</div>';
          }
        }
        return '<div class="cg-ctx-block' + (open ? ' open' : '') + '">' +
          '<div class="cg-ctx-block-head" data-mas-ctx="toggle-block" data-key="' + h(a.key) + '" role="button" tabindex="0" aria-expanded="' + open + '">' +
            '<div class="cg-ctx-block-main"><span class="mas-ctx-pill">' + (idx + 1) + '</span>' + badgeHtmlSafe(a.harness) + '<span class="cg-ctx-block-title">' + h(a.title || a.key) + '</span><span class="cg-ctx-block-meta">' + h(meta) + '</span></div>' +
            '<div class="cg-ctx-block-acts">' +
              (idx > 0 ? '<button type="button" class="cg-ctx-block-btn" data-mas-ctx="move-up" data-key="' + h(a.key) + '" title="' + h(tr('提高优先级', 'Move up')) + '" onclick="event.stopPropagation()">↑</button>' : '') +
              (hasComp ? '<button type="button" class="cg-ctx-block-btn" data-mas-ctx="toggle-comp" data-key="' + h(a.key) + '">' + h(a.useCompressed ? tr('切原文', 'Raw') : tr('切压缩', 'Comp')) + '</button>' : '') +
              '<button type="button" class="cg-ctx-block-btn" data-mas-ctx="preview-src" data-key="' + h(a.key) + '">' + h(tr('弹窗', 'View')) + '</button>' +
              '<button type="button" class="cg-ctx-block-btn rm" data-mas-ctx="detach" data-key="' + h(a.key) + '">×</button>' +
              '<span class="cg-ctx-block-chev">›</span>' +
            '</div>' +
          '</div>' + bodyHtml +
        '</div>';
      }).join('') + '</div>' +
      '<div class="mas-attach-foot">' +
        '<div class="mas-quick-chips">' +
          '<button type="button" class="mas-ctx-chip" data-mas-ctx="fill-tpl" data-tpl="cross">' + h(tr('全面交叉评审', 'Cross-review')) + '</button>' +
          '<button type="button" class="mas-ctx-chip" data-mas-ctx="fill-tpl" data-tpl="ux">' + h(tr('实用与体验验收', 'UX & Value')) + '</button>' +
        '</div>' +
        '<label class="mas-mode-check"><input type="checkbox" data-mas-ctx="toggle-mode"' + (st.reviewMode === 'discussion' ? ' checked' : '') + '><span>' + h(tr('仅作普通讨论背景', 'Discussion only')) + '</span></label>' +
      '</div>';
  }

  function sentContextCardHtml(m) {
    var atts = Array.isArray(m && m.contextAttachments) ? m.contextAttachments : [];
    if (!atts.length) return '';
    var cov = m.contextCoverage || {};
    var rid = m.runId || '';
    var pills = atts.map(function(a) {
      var tag = a.status === 'unreadable' ? tr('读取失败', 'Failed') : (a.status === 'omitted' ? tr('超预算未纳入', 'Omitted') : (a.useCompressed ? '✦' + tr('压缩', 'Comp') : (a.includedCount ? a.includedCount + tr('条', 'm') : '')));
      return '<span class="mas-sent-ctx-pill" title="' + h(a.title || a.key) + '">' + badgeHtmlSafe(a.harness) + '<span>' + h(a.title || a.key) + '</span>' + (tag ? '<em>' + h(tag) + '</em>' : '') + '</span>';
    }).join('');
    return '<div class="mas-sent-ctx" data-mas-ctx="open-snapshot" data-run-id="' + h(rid) + '" role="button" tabindex="0">' +
      '<div class="mas-sent-ctx-head"><span>' + h(tr('已引入评审上下文 (' + atts.length + ') · 点击查看不可变快照', 'Cited Context (' + atts.length + ') · Inspect snapshot')) + '</span>' +
      '<button type="button" class="btn sm" data-mas-ctx="reattach-msg" data-seq="' + h(m.seq) + '" onclick="event.stopPropagation()">' + h(tr('再次引用', 'Re-cite')) + '</button></div>' +
      '<div class="mas-sent-ctx-pills">' + pills + '</div>' +
      (cov.evidenceLine ? '<div class="mas-sent-ctx-cov">' + h(cov.evidenceLine) + '</div>' : '') +
    '</div>';
  }

  function openSourcePreviewModal(key) {
    if (!key) return;
    var rid = activeRoomId();
    var st = roomState(rid);
    var ensureFn = safeCall('acpEnsureStyles', null);
    var rootFn = safeCall('acpModalRoot', null);
    if (ensureFn) ensureFn();
    var root = rootFn ? rootFn() : null;
    if (!root) return;
    root.classList.add('open');
    root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell cg-context-shell" role="dialog" aria-modal="true"><div class="acp-loading">' + h(tr('正在读取上下文预览…', 'Loading preview…')) + '</div></div>';
    var shell = root.lastElementChild;
    apiFetch('/_board/api/chat/source-detail?sourceKey=' + encodeURIComponent(key) + '&limit=150', {headers: headersJson()}, 15000).then(function(res) {
      if (!root.contains(shell)) return;
      if (!res.ok || !res.body || !res.body.ok) {
        shell.innerHTML = '<div class="acp-head"><span role="alert">' + h((res.body && res.body.error) || tr('读取上下文失败', 'Failed to load context')) + '</span><button type="button" class="btn sm" data-acp-close>' + h(tr('关闭', 'Close')) + '</button></div>';
        return;
      }
      var src = res.body.source || {};
      var msgs = res.body.messages || [];
      var attached = st.attachments.some(function(a) { return a.key === key; });
      var rowsHtml = msgs.length ? msgs.map(function(m) {
        return '<article class="cg-preview-message' + (m.role === 'user' ? ' user' : '') + '"><div class="mono dim">' +
          h(String(m.role || 'assistant').toUpperCase() + (m.at ? ' · ' + m.at : '')) + '</div><div class="cg-preview-text">' + h(m.content || '') + '</div></article>';
      }).join('') : '<div class="empty">' + h(tr('该来源暂无可展示的文本消息。', 'No text messages available.')) + '</div>';
      shell.innerHTML =
        '<div class="acp-head"><div><div class="acp-title">' + h(src.title || key) + '</div><div class="acp-sub">' + familyBadgeSafe(src) + '<span>' + h(src.cwd || '') + '</span></div></div>' +
        '<div class="acp-actions"><button type="button" class="btn sm ' + (attached ? 'ok' : 'primary') + '" id="mas-prev-toggle">' + h(attached ? tr('已引入 · 移除', 'Attached · Remove') : tr('+ 引入评审', '+ Cite for review')) + '</button><button type="button" class="btn sm" data-acp-close>' + h(tr('关闭', 'Close')) + '</button></div></div>' +
        '<div class="acp-body"><div class="acp-thread">' + rowsHtml + '</div></div>';
      var tBtn = document.getElementById('mas-prev-toggle');
      if (tBtn) tBtn.onclick = function() {
        var fake = document.createElement('button');
        fake.dataset.masCtx = 'toggle-attach';
        fake.dataset.key = key;
        handleActionClick({target: fake});
        var nowAttached = roomState(rid).attachments.some(function(a) { return a.key === key; });
        tBtn.className = 'btn sm ' + (nowAttached ? 'ok' : 'primary');
        tBtn.textContent = nowAttached ? tr('已引入 · 移除', 'Attached · Remove') : tr('+ 引入评审', '+ Cite for review');
      };
    }).catch(function(err) {
      if (root.contains(shell)) shell.innerHTML = '<div class="acp-head"><span role="alert">' + h((err && err.message) || err) + '</span><button type="button" class="btn sm" data-acp-close>' + h(tr('关闭', 'Close')) + '</button></div>';
    });
  }

  function openSnapshotModal(runId) {
    var rid = activeRoomId();
    if (!runId) return;
    var ensureFn = safeCall('acpEnsureStyles', null);
    var rootFn = safeCall('acpModalRoot', null);
    if (ensureFn) ensureFn();
    var root = rootFn ? rootFn() : null;
    if (!root) return;
    root.classList.add('open');
    root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell cg-context-shell" role="dialog" aria-modal="true"><div class="acp-loading">' + h(tr('正在读取不可变评审快照…', 'Loading immutable snapshot…')) + '</div></div>';
    var shell = root.lastElementChild;
    apiFetch('/_board/api/collaboration/run-context?runId=' + encodeURIComponent(runId) + '&roomId=' + encodeURIComponent(rid), {headers: headersJson()}, 15000).then(function(res) {
      if (!root.contains(shell)) return;
      if (!res.ok || !res.body || !res.body.ok) throw new Error((res.body && res.body.error) || tr('读取快照失败', 'Failed to load snapshot'));
      var ctx = res.body.context || {};
      if (ctx.missing) {
        shell.innerHTML = '<div class="acp-head"><div class="acp-title">' + h(tr('评审上下文快照', 'Context Snapshot')) + '</div><button type="button" class="btn sm" data-acp-close>' + h(tr('关闭', 'Close')) + '</button></div><div class="acp-body"><div class="empty">' + h(tr('该历史任务未记录上下文快照。', 'No context snapshot recorded for this run.')) + '</div></div>';
        return;
      }
      var sources = ctx.sources || [];
      var stale = new Set(ctx.sourceStaleKeys || []);
      var activeKey = sources[0] ? sources[0].key : '';
      var expDate = ctx.expiresAt ? new Date(ctx.expiresAt * 1000).toISOString().slice(0, 10) : '';
      var hiFn = safeCall('cgHighlightSearchHtml', function(t) { return h(t); });

      function renderSnapBody(q) {
        var src = sources.find(function(s) { return s.key === activeKey; }) || sources[0];
        var text = src ? (src.text || (src.warnings || []).join('；') || tr('无内容', 'Empty')) : '';
        var staleHtml = (src && stale.has(src.key))
          ? '<div class="mas-snap-banner">' + h(tr('本地源在快照捕获后已有更新；当前展示的是评审当时固化给专家的不可变快照。', 'Local source changed after capture; showing the immutable snapshot frozen at review time.')) + '</div>'
          : '';
        return staleHtml + '<pre class="mas-json" style="max-width:none;white-space:pre-wrap">' + hiFn(text, q) + '</pre>' +
          (expDate ? '<div class="mas-snap-foot">' + h(tr('本快照已做敏感凭据脱敏，保留至 ' + expDate, 'Secrets redacted · retained until ' + expDate)) + '</div>' : '');
      }

      var tabsHtml = sources.map(function(s) {
        return '<button type="button" class="btn sm' + (s.key === activeKey ? ' primary' : '') + '" data-snap-key="' + h(s.key) + '">' + h((s.title || s.key).slice(0, 22)) + '</button>';
      }).join('');
      shell.innerHTML =
        '<div class="acp-head"><div><div class="acp-title">' + h(tr('评审上下文不可变快照 (v' + (ctx.contextVersion || 1) + ')', 'Immutable Review Snapshot')) + '</div><div class="acp-sub">' + h((ctx.coverage && ctx.coverage.evidenceLine) || '') + '</div></div>' +
        '<div class="acp-actions"><button type="button" class="btn sm" id="mas-snap-copy">' + h(tr('复制全文', 'Copy')) + '</button><button type="button" class="btn sm" data-acp-close>' + h(tr('关闭', 'Close')) + '</button></div></div>' +
        '<div class="cg-context-toolbar"><div class="cg-context-tabs">' + tabsHtml + '</div><input id="mas-snap-q" class="cg-context-search" placeholder="' + h(tr('检索快照关键词…', 'Search snapshot…')) + '"></div>' +
        '<div class="acp-body"><div class="acp-thread" id="mas-snap-body">' + renderSnapBody('') + '</div></div>';

      var qInp = document.getElementById('mas-snap-q');
      if (qInp) qInp.oninput = function() {
        var b = document.getElementById('mas-snap-body');
        if (b) b.innerHTML = renderSnapBody(qInp.value);
      };
      shell.querySelectorAll('[data-snap-key]').forEach(function(btn) {
        btn.onclick = function() {
          activeKey = btn.getAttribute('data-snap-key');
          shell.querySelectorAll('[data-snap-key]').forEach(function(b) { b.classList.toggle('primary', b === btn); });
          var b = document.getElementById('mas-snap-body');
          if (b) b.innerHTML = renderSnapBody(qInp ? qInp.value : '');
        };
      });
      var copyBtn = document.getElementById('mas-snap-copy');
      if (copyBtn) copyBtn.onclick = function() {
        if (typeof window.copyText === 'function') window.copyText(ctx.bundleText || '', tr('评审快照', 'Review snapshot'));
        else if (navigator.clipboard) navigator.clipboard.writeText(ctx.bundleText || '');
      };
    }).catch(function(err) {
      if (root.contains(shell)) shell.innerHTML = '<div class="acp-head"><span role="alert">' + h((err && err.message) || err) + '</span><button type="button" class="btn sm" data-acp-close>' + h(tr('关闭', 'Close')) + '</button></div>';
    });
  }

  function formatFindingHtml(x) {
    var s = String(x || '');
    if (s.indexOf('[阻断]') === 0) return '<span class="mas-finding-blk">[阻断]</span> ' + h(s.slice(4).trim());
    if (s.indexOf('[建议]') === 0) return '<span class="mas-finding-adv">[建议]</span> ' + h(s.slice(4).trim());
    return h(s);
  }

  function reviewHtml(rev, run) {
    if (!rev) return '';
    var v = String(rev.verdict || '').toUpperCase();
    var verdictMap = {
      PASS: {label: tr('审计通过 PASS', 'PASS'), attr: 'PASS'},
      REJECT: {label: tr('审计驳回 REJECT', 'REJECT'), attr: 'REJECT'}
    };
    var meta = verdictMap[v] || {label: tr('未知审计状态', 'UNKNOWN'), attr: 'UNKNOWN'};
    var cov = (run && (run.contextCoverage || run.coverage)) || null;
    var atts = (run && (run.contextAttachments || run.contextRefs)) || [];
    var covHtml = '';
    if (!atts.length) {
      covHtml = '<div class="mas-review-cov">' + h(cov && cov.evidenceLine ? cov.evidenceLine : tr('未引用外部上下文，基于对话与绑定项目评审', 'Based on conversation & bound project')) + '</div>';
    } else if (!cov || !cov.evidenceLine) {
      covHtml = '<div class="mas-review-cov is-warn">' + h(tr('⚠ 本次评审的上下文覆盖率未能读取，请查看评审快照确认依据', '⚠ Context coverage unavailable; inspect review snapshot')) + '</div>';
    } else {
      var warnCov = (cov.truncatedCount || cov.unreadableCount || cov.omittedCount) > 0;
      covHtml = '<div class="mas-review-cov' + (warnCov ? ' is-warn' : '') + '"><div>' + h(cov.evidenceLine) + '</div><div>' + h(cov.synthesisLine || '') + '</div></div>';
    }

    var findings = (rev.findings || []).map(function(x) { return '<li>' + formatFindingHtml(x) + '</li>'; }).join('');
    var limits = (rev.limitations || []).map(function(x) { return '<li>' + h(x) + '</li>'; }).join('');
    var consensus = (rev.consensus || []).map(function(x) { return '<li>' + h(x) + '</li>'; }).join('');
    var divergences = (rev.divergences || []).map(function(x) { return '<li>' + h(x) + '</li>'; }).join('');

    var taskRefs = atts.filter(function(a) { return String(a.key || '').indexOf('board_task:') === 0; });
    var writeBacks = (run && run.writeBacks) || {};
    var wbKeys = Object.keys(writeBacks);
    var wbLabel = wbKeys.length > 2 ? tr('✓ 已回写 ' + wbKeys.length + ' 处', '✓ Written ' + wbKeys.length) : tr('✓ 已回写 #' + wbKeys.join(',#'), '✓ Written #' + wbKeys.join(',#'));
    var wbBtn = (taskRefs.length && run && !run.archived)
      ? '<button type="button" class="btn sm" data-mas-ctx="open-writeback" data-run-id="' + h(run.id) + '">' +
        h(wbKeys.length ? wbLabel : tr('回写任务板', 'Write to task')) + '</button>'
      : '';

    return '<h4>' + h(tr('多专家评审与独立审计', 'Multi-Expert Review')) + '</h4><div class="mas-review-card">' +
      '<span class="mas-verdict-pill" data-verdict="' + h(meta.attr) + '">' + h(meta.label) + '</span>' +
      covHtml +
      (findings ? '<ul class="mas-review-list">' + findings + '</ul>' : '<p class="mas-note">' + h(tr('无阻断或新增发现', 'No findings')) + '</p>') +
      (limits ? '<details class="mas-review-details"><summary>' + h(tr('局限与边界 (' + (rev.limitations || []).length + ')', 'Limitations (' + (rev.limitations || []).length + ')')) + '</summary><ul class="mas-review-list muted">' + limits + '</ul></details>' : '') +
      (consensus ? '<details class="mas-review-details"><summary>' + h(tr('专家共识 (' + rev.consensus.length + ')', 'Consensus')) + '</summary><ul class="mas-review-list">' + consensus + '</ul></details>' : '') +
      (divergences ? '<details class="mas-review-details"><summary>' + h(tr('关键分歧 (' + rev.divergences.length + ')', 'Divergences')) + '</summary><ul class="mas-review-list muted">' + divergences + '</ul></details>' : '') +
      (run ? '<div class="mas-review-actions">' +
        '<button type="button" class="btn sm" data-mas-ctx="copy-report" data-run-id="' + h(run.id) + '">' + h(tr('复制报告 (MD)', 'Copy MD')) + '</button>' +
        wbBtn +
        '<button type="button" class="btn sm primary" data-mas-ctx="handoff-fix" data-run-id="' + h(run.id) + '">' + h(tr('转入交接整改 →', 'Handoff Fix →')) + '</button>' +
      '</div>' : '') +
    '</div>';
  }

  function buildMarkdownReport(run) {
    var rev = (run && run.review) || {};
    var cov = (run && run.contextCoverage) || {};
    var lines = ['# 多Agent评审结论 (' + (rev.verdict || 'UNKNOWN') + ')'];
    if (cov.evidenceLine) lines.push('- ' + cov.evidenceLine);
    if (cov.synthesisLine) lines.push('- ' + cov.synthesisLine);
    if (rev.findings && rev.findings.length) {
      lines.push('\n## 关键发现');
      rev.findings.forEach(function(f) { lines.push('- ' + f); });
    }
    if (rev.limitations && rev.limitations.length) {
      lines.push('\n## 局限与边界');
      rev.limitations.forEach(function(l) { lines.push('- ' + l); });
    }
    if (rev.consensus && rev.consensus.length) {
      lines.push('\n## 专家共识');
      rev.consensus.forEach(function(c) { lines.push('- ' + c); });
    }
    if (rev.divergences && rev.divergences.length) {
      lines.push('\n## 关键分歧');
      rev.divergences.forEach(function(d) { lines.push('- ' + d); });
    }
    return lines.join('\n');
  }

  function openWriteBackModal(run) {
    var atts = (run && (run.contextAttachments || run.contextRefs)) || [];
    var taskRefs = atts.filter(function(a) { return String(a.key || '').indexOf('board_task:') === 0; });
    if (!taskRefs.length) return;
    var defaultText = buildMarkdownReport(run).slice(0, 1850);
    if (typeof callbacks.openModal !== 'function') {
      if (typeof window.copyText === 'function') window.copyText(defaultText, tr('评审回写内容', 'Review write-back'));
      if (callbacks.toast) callbacks.toast(tr('弹窗组件未就绪，已复制回写文本到剪贴板', 'Modal unavailable; copied text'));
      return;
    }
    var writeBacks = run.writeBacks || {};
    var firstId = String(taskRefs[0].key).split(':')[1] || '';
    var targetsHtml = taskRefs.map(function(a, idx) {
      var tid = String(a.key).split(':')[1] || '';
      var done = writeBacks[tid];
      return '<label class="mas-wb-target"><input type="radio" name="mas-wb-tid" value="' + h(tid) + '"' + (idx === 0 ? ' checked' : '') + '><span>' + h(a.title || a.key) + '</span>' +
        (done ? '<span class="mas-ctx-pill ok">' + h(tr('已回写', 'Written')) + '</span>' : '') + '</label>';
    }).join('');
    var body = '<div class="mas-wb-form">' +
      '<div><strong>' + h(tr('选择回写目标任务（单选防污染）：', 'Target task (single):')) + '</strong><div class="mas-wb-targets" style="margin-top:6px">' + targetsHtml + '</div></div>' +
      '<label class="mas-field"><span>' + h(tr('将写入任务板评论的内容预览（自动附加 REVIEW_ONLY 隔离头与防误执行尾注，上限 2000 字）：', 'Comment preview (max 2000 chars):')) + '</span>' +
      '<textarea id="mas-wb-text" rows="7" maxlength="1900">' + h(defaultText) + '</textarea></label></div>';
    callbacks.openModal(tr('回写评审结论到任务板', 'Write Review to Task'), body, function(close) {
      var sel = document.querySelector('input[name="mas-wb-tid"]:checked');
      var tid = sel ? Number(sel.value) : Number(firstId);
      var txt = (document.getElementById('mas-wb-text') || {}).value || '';
      var okBtn = document.getElementById('m-ok');
      if (okBtn) okBtn.disabled = true;
      callbacks.request('/review/write-back', {runId: run.id, taskId: tid, text: txt}).then(function(res) {
        var nextWb = (res && res.writeBacks) || (res && res.writeBack && res.writeBack.writeBacks);
        if (nextWb) run.writeBacks = nextWb;
        close();
        var alreadyWritten = !!(res && (res.alreadyWritten || (res.writeBack && res.writeBack.alreadyWritten)));
        if (callbacks.toast) callbacks.toast(alreadyWritten ? tr('该任务此前已回写过（幂等跳过）', 'Already written (idempotent)') : tr('已回写到任务 #' + tid, 'Written to #' + tid));
        if (callbacks.refreshInspector) callbacks.refreshInspector();
      }).catch(function(err) {
        if (callbacks.fail) callbacks.fail(err);
        if (okBtn) okBtn.disabled = false;
      });
      return false;
    }, tr('确认回写', 'Confirm Write-Back'));
  }

  function handoffToFix(run) {
    var report = buildMarkdownReport(run);
    var refs = (run && (run.contextRefs || run.contextAttachments)) || [];
    var fixText = tr('请依据以下多专家评审结论逐条整改并给出实测证据：\n\n', 'Fix issues from multi-expert review:\n\n') + report;
    if (typeof window.cgState === 'object' && window.cgState) {
      var atts = Array.isArray(window.cgState.attachments) ? window.cgState.attachments : (window.cgState.attachments = []);
      var existing = new Set(atts.map(function(a) { return a.key; }));
      var skipped = 0;
      refs.forEach(function(r) {
        if (existing.has(r.key)) return;
        if (atts.length >= MAX_REFS) { skipped++; return; }
        atts.push({key: r.key, sourceType: r.sourceType || String(r.key || '').split(':')[0], sourceId: r.sourceId || String(r.key || '').split(':')[1] || '', harness: r.harness, title: r.title, origin: 'review', runId: run.id});
        existing.add(r.key);
      });
      var liveDom = document.getElementById('cg-input');
      var prevDraft = String((liveDom && liveDom.value) || window.cgState.draftText || '');
      window.cgState.draftText = prevDraft.trim() ? (prevDraft.trim() + '\n\n---\n\n' + fixText) : fixText;
      if (skipped && callbacks.toast) callbacks.toast(tr('已忽略 ' + skipped + ' 项来源（超出 6 项上限）', 'Skipped ' + skipped + ' refs (max 6)'));
      else if (prevDraft.trim() && callbacks.toast) callbacks.toast(tr('已将评审整改清单追加到交接草稿末尾', 'Appended review report to existing draft'));
      if (typeof window.cgRenderAttachBar === 'function') window.cgRenderAttachBar();
    }
    if (typeof window.switchView === 'function') {
      window.switchView('chat');
      var tries = 0;
      var syncInp = function() {
        var inp = document.getElementById('cg-input');
        if (inp) {
          var domVal = String(inp.value || '').trim();
          if (!domVal) inp.value = (window.cgState && window.cgState.draftText) || fixText;
          else if (domVal.indexOf(fixText) < 0) inp.value = domVal + '\n\n---\n\n' + fixText;
          inp.focus();
          return;
        }
        if (++tries < 20) requestAnimationFrame(syncInp);
        else if (typeof window.copyText === 'function') window.copyText(fixText, tr('评审整改报告（请手动粘贴）', 'Review report'));
      };
      requestAnimationFrame(syncInp);
    } else if (typeof window.copyText === 'function') {
      window.copyText(fixText, tr('评审整改报告', 'Review report'));
    }
  }

  function syncTimeoutBtn(failBar, run) {
    if (!failBar) return;
    var oldBtn = failBar.querySelector('[data-mas-ctx="shrink-resend"]');
    if (!run || run.errorKind !== 'context_timeout' || !(run.contextRefs && run.contextRefs.length)) {
      if (oldBtn) oldBtn.remove();
      return;
    }
    if (oldBtn) return;
    var acts = failBar.querySelector('.mas-continue-actions');
    if (!acts) return;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn sm';
    btn.style.marginRight = '8px';
    btn.setAttribute('data-mas-ctx', 'shrink-resend');
    btn.title = tr('将仅发送前 3 项压缩版，原选择保留', 'Send top 3 compressed; keep selection');
    btn.textContent = tr('缩容重发', 'Shrink & Resend');
    acts.insertBefore(btn, acts.firstChild);
  }

  function handleActionClick(ev) {
    var target = ev.target && ev.target.closest ? ev.target.closest('[data-mas-ctx]') : null;
    if (!target) return false;
    var act = target.dataset.masCtx;
    var rid = activeRoomId();
    var st = roomState(rid);

    if (act === 'switch-tab') {
      st.tab = target.dataset.tab === 'context' ? 'context' : 'workspace';
      savePersistedCtx();
      syncTabsDom(document.getElementById('mas-inspector'), rid);
      if (st.tab === 'context') {
        probeClientCounts(rid);
        if (!st.items.length && !st.loading) fetchContextPool(rid, false);
      }
      if (callbacks.syncApprovalPin) callbacks.syncApprovalPin();
      return true;
    }
    if (act === 'open-picker') {
      if (callbacks.expandInspector) callbacks.expandInspector();
      st.tab = 'context';
      savePersistedCtx();
      var inspEl = document.getElementById('mas-inspector');
      if (inspEl) ensureInspectorShell(inspEl, rid);
      return true;
    }
    if (act === 'goto-approval') {
      st.tab = 'workspace';
      syncTabsDom(document.getElementById('mas-inspector'), rid);
      if (callbacks.syncApprovalPin) callbacks.syncApprovalPin();
      return true;
    }
    if (act === 'set-pool') {
      st.pool = target.dataset.pool === 'sessions' ? 'sessions' : 'tasks';
      if (st.pool === 'tasks') st.client = '';
      st.page = 1;
      savePersistedCtx();
      fetchContextPool(rid, false);
      return true;
    }
    if (act === 'pick-client') {
      var picked = target.dataset.client || '';
      if (st.pool === 'sessions' && st.client === picked) {
        st.client = '';
        st.pool = 'tasks';
      } else {
        st.pool = 'sessions';
        st.client = picked;
      }
      st.page = 1;
      savePersistedCtx();
      fetchContextPool(rid, false);
      return true;
    }
    if (act === 'toggle-search') {
      st.searchOpen = !st.searchOpen;
      renderContextPane(rid);
      if (st.searchOpen) { var inp = document.getElementById('mas-ctx-q-inp'); if (inp) inp.focus(); }
      return true;
    }
    if (act === 'toggle-filter') {
      st.filterOpen = !st.filterOpen;
      renderContextPane(rid);
      return true;
    }
    if (act === 'refresh-pool') { fetchContextPool(rid, true); return true; }
    if (act === 'set-client') { st.client = target.dataset.client || ''; st.page = 1; fetchContextPool(rid, false); return true; }
    if (act === 'set-task-status') { st.taskStatus = target.dataset.status || 'active'; st.page = 1; fetchContextPool(rid, false); return true; }
    if (act === 'show-all-proj') { st.allProjects = true; st.page = 1; fetchContextPool(rid, false); return true; }
    if (act === 'page-prev') { if (st.page > 1) { st.page--; fetchContextPool(rid, false); } return true; }
    if (act === 'page-next') { st.page++; fetchContextPool(rid, false); return true; }
    if (act === 'preview-src') {
      openSourcePreviewModal(target.dataset.key);
      return true;
    }
    if (act === 'toggle-attach') {
      var key = target.dataset.key;
      var idx = st.attachments.findIndex(function(a) { return a.key === key; });
      if (idx >= 0) {
        st.attachments.splice(idx, 1);
      } else {
        if (st.attachments.length >= MAX_REFS) {
          if (callbacks.toast) callbacks.toast(tr('单轮最多引用 ' + MAX_REFS + ' 项上下文', 'Max ' + MAX_REFS + ' context refs'));
          return true;
        }
        var item = (st.items || []).find(function(x) { return x.key === key; }) || {key: key, sourceType: key.split(':')[0], sourceId: key.split(':')[1] || '', title: key};
        var clone = Object.assign({}, item, {useCompressed: !!(item.compressed && item.compressed.compressedText)});
        st.attachments.push(clone);
      }
      savePersistedCtx();
      renderAttachBar(rid);
      renderContextPane(rid);
      return true;
    }
    if (act === 'detach') {
      st.attachments = st.attachments.filter(function(a) { return a.key !== target.dataset.key; });
      savePersistedCtx();
      renderAttachBar(rid);
      renderContextPane(rid);
      return true;
    }
    if (act === 'clear-attach') {
      st.attachments = [];
      savePersistedCtx();
      renderAttachBar(rid);
      renderContextPane(rid);
      return true;
    }
    if (act === 'toggle-block') {
      var bk = target.dataset.key;
      st.expandedKeys[bk] = !st.expandedKeys[bk];
      if (st.expandedKeys[bk]) ensureInlinePreview(rid, bk);
      renderAttachBar(rid);
      return true;
    }
    if (act === 'move-up') {
      var mk = target.dataset.key;
      var mi = st.attachments.findIndex(function(a) { return a.key === mk; });
      if (mi > 0) {
        var tmp = st.attachments[mi - 1];
        st.attachments[mi - 1] = st.attachments[mi];
        st.attachments[mi] = tmp;
        renderAttachBar(rid);
      }
      return true;
    }
    if (act === 'toggle-comp') {
      ev.stopPropagation();
      var ck = target.dataset.key;
      var att = st.attachments.find(function(a) { return a.key === ck; });
      if (att) att.useCompressed = !att.useCompressed;
      renderAttachBar(rid);
      return true;
    }
    if (act === 'fill-tpl') {
      var comp = document.getElementById('mas-composer');
      if (comp) {
        comp.value = target.dataset.tpl === 'ux'
          ? tr('请从业务实用性、普通使用者可读性与前后端体感性能角度，对引入上下文开展多专家评审并输出阻断项与整改清单。', 'Review cited context for practical value, UX clarity, and performance.')
          : tr('请结合引入的上下文开展多专家交叉评审，分别核查逻辑漏洞、边界风险与可核验证据，最终由独立审计给出结论。', 'Cross-review cited context across specialists for defects, risks, and verifiable evidence.');
        comp.focus();
      }
      return true;
    }
    if (act === 'open-snapshot') {
      openSnapshotModal(target.dataset.runId);
      return true;
    }
    if (act === 'reattach-msg') {
      var msg = callbacks.findMessageBySeq ? callbacks.findMessageBySeq(target.dataset.seq) : null;
      var refs = (msg && msg.contextRefs) || [];
      if (refs.length) {
        st.attachments = refs.slice(0, MAX_REFS).map(function(r) { return Object.assign({}, r); });
        renderAttachBar(rid);
        renderContextPane(rid);
        if (callbacks.toast) callbacks.toast(tr('已重新引入 ' + st.attachments.length + ' 项上下文', 'Re-cited ' + st.attachments.length + ' refs'));
      }
      return true;
    }
    if (act === 'copy-report' || act === 'open-writeback' || act === 'handoff-fix') {
      var run = callbacks.findRunById ? callbacks.findRunById(target.dataset.runId) : null;
      if (!run) return true;
      if (act === 'copy-report') {
        var md = buildMarkdownReport(run);
        if (typeof window.copyText === 'function') window.copyText(md, tr('评审报告', 'Review report'));
        else if (navigator.clipboard) navigator.clipboard.writeText(md);
      } else if (act === 'open-writeback') {
        openWriteBackModal(run);
      } else {
        handoffToFix(run);
      }
      return true;
    }
    if (act === 'shrink-resend') {
      if (window.confirm(tr('将仅保留前 3 项引用并全部切换为压缩精华模式重新发送（当前面板原选择保持不变），是否继续？', 'Resend with top 3 refs in compressed mode (panel selection unchanged). Continue?'))) {
        if (callbacks.shrinkResend) callbacks.shrinkResend();
      }
      return true;
    }
    return false;
  }

  function handleActionChange(ev) {
    var target = ev.target;
    if (!target || !target.dataset || !target.dataset.masCtx) return;
    var rid = activeRoomId();
    var st = roomState(rid);
    if (target.dataset.masCtx === 'toggle-all-proj') {
      st.allProjects = !!target.checked;
      st.page = 1;
      savePersistedCtx();
      fetchContextPool(rid, false);
    } else if (target.dataset.masCtx === 'toggle-mode') {
      st.reviewMode = target.checked ? 'discussion' : 'review';
      savePersistedCtx();
    }
  }

  window.masCtxInit = function(opts) {
    callbacks = opts || {};
  };
  window.masCtxEnsureInspectorShell = ensureInspectorShell;
  window.masCtxSyncApprovalPin = syncApprovalPin;
  window.masCtxOnConversationRendered = function(rid) { renderAttachBar(rid); };
  window.masCtxOnRoomChange = function(rid) {
    var st = roomState(rid);
    st.items = [];
    st.page = 1;
    renderAttachBar(rid);
    syncTabsDom(document.getElementById('mas-inspector'), rid);
    if (st.tab === 'context') fetchContextPool(rid, false);
  };
  window.masCtxGetSendPayload = function(rid) {
    var st = roomState(rid);
    if (st.roomId !== String(rid || '_default')) return {contextRefs: [], reviewMode: 'normal', signature: ''};
    var refs = st.attachments.map(function(a) {
      return {key: a.key, sourceType: a.sourceType, sourceId: a.sourceId, harness: a.harness, title: a.title, useCompressed: !!a.useCompressed};
    });
    var mode = refs.length ? (st.reviewMode || 'review') : 'normal';
    var sig = JSON.stringify([mode, refs.map(function(r) { return [r.key, r.useCompressed]; })]);
    return {contextRefs: refs, reviewMode: mode, signature: sig};
  };
  window.masCtxPrepareSend = function(rid, composer, latestRun) {
    var ctx = window.masCtxGetSendPayload(rid);
    var hasCtx = ctx.contextRefs && ctx.contextRefs.length > 0;
    if (!String((composer && composer.value) || '').trim()) {
      if (!hasCtx) {
        if (composer) composer.focus();
        return {cancel: true, error: tr('请输入任务要求或先引用上下文', 'Enter task requirements or cite context first')};
      }
      if (composer) composer.value = tr('请结合引入的上下文开展多专家交叉评审，分别核查逻辑漏洞、边界风险与可核验证据，最终由独立审计给出结论。', 'Cross-review cited context across specialists for defects, risks, and verifiable evidence.');
    }
    var autoAccept = !!(latestRun && latestRun.status === 'awaiting_acceptance');
    if (autoAccept && hasCtx && !window.confirm(tr('上一轮交付尚未人工验收；发送带引用上下文的新评审将自动结清上一轮，是否继续？', 'Previous run is awaiting acceptance; sending will auto-accept it. Continue?'))) {
      return {cancel: true};
    }
    return {cancel: false, ctx: ctx, autoAccept: autoAccept};
  };
  window.masCtxClearRoomAttachments = function(rid) {
    var st = roomState(rid);
    st.attachments = [];
    renderAttachBar(rid);
    renderContextPane(rid);
  };
  window.masCtxSentCardHtml = sentContextCardHtml;
  window.masCtxReviewHtml = function(rev, run) {
    try { return reviewHtml(rev, run); }
    catch (err) { return '<div class="mas-review-card mas-note">' + h(tr('评审卡片渲染异常：', 'Review render error: ') + ((err && err.message) || err)) + '</div>'; }
  };
  window.masCtxSyncTimeoutBtn = syncTimeoutBtn;
  window.masCtxHandleClick = handleActionClick;
  window.masCtxHandleChange = handleActionChange;

  /* ── 多Agent协作：自动续租配置、一键手动续租与状态展示 ── */
  function isLeaseExhausted(run) {
    if (!run) return false;
    var ek = String(run.errorKind || '');
    if (ek === 'timeout' || ek === 'context_timeout' || ek === 'orphan_worker') return true;
    var active = Number(run.activeSeconds || 0);
    var limit = Number((run.room && run.room.timeoutSec) || 900);
    if (limit > 0 && Math.ceil(active) >= limit) return true;
    return /时间预算耗尽|超出时限|后台执行线程已退出/.test(String(run.error || ''));
  }

  function formatLeaseSummary(run) {
    if (!run) return '0 / 0';
    var active = Math.ceil(Number(run.activeSeconds || 0));
    var limit = Number((run.room && run.room.timeoutSec) || 900);
    var autoCnt = Number(run.autoExtendCount || 0);
    var maxAuto = (run.room && run.room.maxAutoExtends != null) ? Number(run.room.maxAutoExtends) : 2;
    var manCnt = Number(run.manualExtendCount || 0);
    var parts = [active + ' / ' + limit + 's'];
    if (autoCnt > 0 || manCnt > 0) {
      var tags = [];
      if (autoCnt > 0) tags.push(tr('自动续租 ', 'Auto ') + autoCnt + '/' + maxAuto);
      if (manCnt > 0) tags.push(tr('手动 +', 'Manual +') + manCnt);
      parts.push('(' + tags.join(' · ') + ')');
    }
    return parts.join(' ');
  }

  function leaseRoomFieldsHtml(room) {
    var autoSec = (room && room.autoExtendSec != null) ? Number(room.autoExtendSec) : 600;
    var maxAuto = (room && room.maxAutoExtends != null) ? Number(room.maxAutoExtends) : 2;
    var maxThought = (room && room.maxThoughtChars != null) ? Number(room.maxThoughtChars) : 80000;
    return '<label class="mas-field"><span>' + h(tr('自动续租步长（秒，0=关闭）', 'Auto-extend step (sec, 0=off)')) + '</span><input id="mas-auto-extend-sec" type="number" value="' + h(autoSec) + '" min="0" max="1800" step="60" required></label>'
      + '<label class="mas-field"><span>' + h(tr('自动续租次数上限', 'Max auto-extends')) + '</span><input id="mas-max-auto-extends" type="number" value="' + h(maxAuto) + '" min="0" max="6" step="1" required></label>'
      + '<label class="mas-field" title="' + h(tr('控制单次调用纯思考字数熔断上限；设为 0 表示不限字数（仍保留重复自语死循环保护），默认 80000', 'Single-turn pure thinking character budget; 0 disables the char cap while keeping repetition loop guard (default 80000)')) + '"><span>' + h(tr('单段思考额度上限（字，0=不限）', 'Single-turn thinking cap (chars, 0=unlimited)')) + '</span><input id="mas-max-thought-chars" type="number" value="' + h(maxThought) + '" min="0" max="300000" step="1" required></label>';
  }

  function readLeaseRoomFields() {
    var secEl = document.getElementById('mas-auto-extend-sec');
    var maxEl = document.getElementById('mas-max-auto-extends');
    var thEl = document.getElementById('mas-max-thought-chars');
    return {
      autoExtendSec: secEl ? Number(secEl.value) : 600,
      maxAutoExtends: maxEl ? Number(maxEl.value) : 2,
      maxThoughtChars: (thEl && thEl.value !== '' && isFinite(Number(thEl.value))) ? Number(thEl.value) : 80000
    };
  }

  function syncLeaseFailedBar(failBar, run) {
    if (!failBar) return;
    var btn = failBar.querySelector('[data-mas="resume-direct"]');
    if (!btn) return;
    var exhausted = isLeaseExhausted(run);
    var labelNode = btn.querySelector('span:last-child') || btn;
    if (exhausted) {
      btn.dataset.extendSec = '900';
      labelNode.textContent = tr('续租 +15m 并继续', 'Extend +15m & resume');
      btn.title = tr('追加 15 分钟时间预算并从检查点恢复执行', 'Add 15 minutes and resume from checkpoint');
    } else {
      delete btn.dataset.extendSec;
      labelNode.textContent = tr('继续', 'Resume');
      btn.title = tr('保留已完成步骤并继续', 'Resume from checkpoint');
    }
  }

  function leaseInspectorBtnHtml(run, isHistorical) {
    if (!run || isHistorical) return '';
    if (['failed', 'interrupted', 'running', 'queued'].indexOf(run.status) < 0) return '';
    var running = run.status === 'running' || run.status === 'queued';
    var label = running ? tr('手动续租', 'Extend lease') : tr('续租并继续', 'Extend & resume');
    return '<button type="button" class="btn sm primary" data-mas="extend-lease">' + h(label) + '</button>';
  }

  function openLeaseExtendModal(run, requestFn, onDone, onFail) {
    if (!run || typeof window.openModal !== 'function') return Promise.resolve();
    var running = run.status === 'running' || run.status === 'queued';
    var body = '<p>' + h(running
      ? tr('当前任务正在执行，可在线追加时间预算并刷新计时器（不中断在途调用）。', 'Run is active. Add time budget live without interrupting in-flight calls.')
      : tr('选择要追加的时间预算，追加后将保留已完成步骤并从检查点恢复执行。', 'Choose extra time budget to add before resuming from saved checkpoints.')) + '</p>'
      + '<p class="mas-note">' + h(tr('当前耗时/预算：', 'Current usage/budget: ') + formatLeaseSummary(run)) + '</p>'
      + '<label class="mas-field"><span>' + h(tr('追加时长', 'Extension duration')) + '</span>'
      + '<select id="mas-lease-extend-sec">'
      + '<option value="600">' + h(tr('+10 分钟 (600s)', '+10 min (600s)')) + '</option>'
      + '<option value="900" selected>' + h(tr('+15 分钟 (900s)', '+15 min (900s)')) + '</option>'
      + '<option value="1800">' + h(tr('+30 分钟 (1800s)', '+30 min (1800s)')) + '</option>'
      + '</select></label>';
    window.openModal(tr('手动续租时间预算', 'Extend Run Time Budget'), body, function(close) {
      var sel = document.getElementById('mas-lease-extend-sec');
      var sec = sel ? Number(sel.value) : 900;
      var okBtn = document.getElementById('m-ok');
      if (okBtn) okBtn.disabled = true;
      requestFn('/control', {runId: run.id, action: 'extend', extendTimeoutSec: sec}).then(function() {
        close();
        if (typeof window.toast === 'function') window.toast(tr('已续租 +' + Math.round(sec / 60) + ' 分钟', 'Extended by +' + Math.round(sec / 60) + ' min'));
        if (onDone) return onDone();
      }).catch(function(err) {
        if (onFail) onFail(err);
        if (okBtn) okBtn.disabled = false;
      });
      return false;
    }, running ? tr('确认续租', 'Confirm extend') : tr('续租并继续', 'Extend & resume'));
    return Promise.resolve();
  }

  window.MasLease = {
    isBudgetExhausted: isLeaseExhausted,
    leaseSummary: formatLeaseSummary,
    roomFieldsHtml: leaseRoomFieldsHtml,
    readRoomFields: readLeaseRoomFields,
    syncFailedBar: syncLeaseFailedBar,
    inspectorBtnHtml: leaseInspectorBtnHtml,
    openExtendModal: openLeaseExtendModal
  };

  window.MasDagUi = (function(){
    function esc(s){
      return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
        return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
      });
    }
    function buildDagSvg(run, ctx){
      var tasks = (run && Array.isArray(run.tasks)) ? run.tasks : [];
      if (!tasks.length) return '';
      var results = (run && run.results) || {};
      var lanes = (run && run.laneWorktrees) || {};
      var errs = (run && run.taskErrors) || {};
      var inFlight = (run && run.inFlightMap) || {};
      var depthMap = {};
      tasks.forEach(function(t){ depthMap[t.id] = 0; });
      for (var pass = 0; pass < tasks.length; pass++) {
        tasks.forEach(function(t){
          (t.dependsOn || []).forEach(function(d){
            if (depthMap[d] != null) depthMap[t.id] = Math.max(depthMap[t.id], depthMap[d] + 1);
          });
        });
      }
      var cols = {};
      var maxCol = 0;
      tasks.forEach(function(t){
        var c = depthMap[t.id] || 0;
        maxCol = Math.max(maxCol, c);
        (cols[c] = cols[c] || []).push(t);
      });
      var maxRows = 1;
      Object.keys(cols).forEach(function(k){ maxRows = Math.max(maxRows, cols[k].length); });
      var colW = 148, rowH = 58, padX = 12, padY = 12, nodeW = 122, nodeH = 42;
      var svgW = (maxCol + 1) * colW + padX * 2;
      var svgH = maxRows * rowH + padY * 2;
      var pos = {};
      Object.keys(cols).forEach(function(ck){
        var ci = Number(ck);
        cols[ck].forEach(function(t, ri){
          pos[t.id] = { x: padX + ci * colW, y: padY + ri * rowH };
        });
      });
      var edgesHtml = '';
      tasks.forEach(function(t){
        var p2 = pos[t.id];
        (t.dependsOn || []).forEach(function(dep){
          var p1 = pos[dep];
          if (!p1 || !p2) return;
          var x1 = p1.x + nodeW, y1 = p1.y + nodeH / 2, x2 = p2.x, y2 = p2.y + nodeH / 2;
          var mx = (x1 + x2) / 2;
          edgesHtml += '<path class="mas-dag-edge" d="M' + x1 + ' ' + y1 + ' C' + mx + ' ' + y1 + ',' + mx + ' ' + y2 + ',' + x2 + ' ' + y2 + '"/>';
        });
      });
      var nodesHtml = '';
      tasks.forEach(function(t){
        var p = pos[t.id];
        var done = !!results[t.id], hasErr = !!errs[t.id];
        var live = !!(inFlight['task:' + t.id] || (run.inFlight && run.inFlight.key === 'task:' + t.id));
        var st = hasErr ? 'err' : (done ? 'done' : (live ? 'run' : 'wait'));
        var expName = ctx.name ? ctx.name(t.expertId) : t.expertId;
        var wt = lanes[t.id];
        var wtBadge = wt && wt.branch ? ('WT:' + (wt.changedFiles ? wt.changedFiles.length : 0)) : '';
        nodesHtml += '<g class="mas-dag-node is-' + st + '" transform="translate(' + p.x + ',' + p.y + ')">'
          + '<rect width="' + nodeW + '" height="' + nodeH + '" rx="8"/>'
          + '<text x="8" y="16" class="mas-dag-tid">' + esc(t.id) + (wtBadge ? (' · ' + esc(wtBadge)) : '') + '</text>'
          + '<text x="8" y="32" class="mas-dag-exp">' + esc(String(expName || '').slice(0, 14)) + '</text>'
          + '</g>';
      });
      var laneCards = Object.keys(lanes).map(function(tid){
        var ln = lanes[tid];
        if (!ln || !ln.worktreePath) return '';
        return '<div class="mas-lane-wt-row">'
          + '<span><strong>' + esc(tid) + '</strong> · ' + esc(ln.branch || '') + ' (' + esc((ln.changedFiles || []).length) + tr(' 文件', ' files') + ')</span>'
          + (ln.integrated
            ? '<span class="mas-perm-mini">' + esc(tr('已合入', 'Merged')) + '</span>'
            : '<button type="button" class="btn sm primary" data-mas-lane-integrate="' + esc(tid) + '" data-run-id="' + esc(run.id) + '">' + esc(tr('安全合入主树', 'Integrate')) + '</button>')
          + '</div>';
      }).join('');
      return '<div class="mas-dag-card">'
        + '<div class="mas-dag-head"><strong>' + esc(tr('任务执行 DAG 拓扑', 'Task DAG Topology')) + '</strong><span>' + tasks.length + tr(' 节点', ' nodes') + '</span></div>'
        + '<div class="mas-dag-scroll"><svg class="mas-dag-svg" viewBox="0 0 ' + svgW + ' ' + svgH + '" width="' + svgW + '" height="' + svgH + '">' + edgesHtml + nodesHtml + '</svg></div>'
        + (laneCards ? ('<div class="mas-lane-wt-list">' + laneCards + '</div>') : '')
        + '</div>';
    }
    function buildQuantGateCard(run){
      var qg = run && run.quantPreGate;
      if (!qg || !qg.quantDetected) return '';
      var blockers = qg.blockers || [], warns = qg.warnings || [];
      var card = qg.evidenceCard || {};
      var obj = card.objective || {};
      return '<div class="mas-qgate-card ' + (qg.passed ? 'is-pass' : 'is-block') + '">'
        + '<div class="mas-qgate-head"><strong>' + esc(tr('确定性量化门禁预审', 'Quant Deterministic Gate')) + '</strong>'
        + '<span class="mas-perm-mini">' + (qg.passed ? 'PASS' : ('BLOCK ' + blockers.length)) + '</span></div>'
        + (obj.fillableNetExpectancy != null ? '<div class="mas-qgate-meta">E[net|fill]: ' + esc(obj.fillableNetExpectancy) + ' · fillRate: ' + esc(obj.fillRate) + '</div>' : '')
        + (blockers.length ? ('<ul class="mas-qgate-list">' + blockers.slice(0, 4).map(function(b){ return '<li>' + esc(b.detail || b.rule) + '</li>'; }).join('') + '</ul>') : '')
        + (!blockers.length && warns.length ? ('<div class="mas-qgate-meta">' + esc(tr('告警：', 'Warnings: ')) + warns.length + '</div>') : '')
        + '</div>';
    }
    function buildAutonomyCard(room, project){
      return '<div class="mas-autonomy-card" id="mas-autonomy-card">'
        + '<div class="mas-autonomy-head"><strong>' + esc(tr('后台自治 DAG 编排', 'Autonomy Hybrid DAG')) + '</strong>'
        + '<button type="button" class="btn sm" data-mas-autonomy="refresh">' + esc(tr('刷新', 'Refresh')) + '</button></div>'
        + '<div class="mas-autonomy-list" id="mas-autonomy-list"><small>' + esc(tr('点击刷新查看或派发隔离 Worktree 自治任务', 'Refresh or launch isolated worktree missions')) + '</small></div>'
        + '<div class="mas-autonomy-acts"><button type="button" class="btn sm primary" data-mas-autonomy="launch">' + esc(tr('新建自治 DAG 任务', 'New Autonomy Mission')) + '</button></div>'
        + '</div>';
    }
    function refreshAutonomyList(){
      var box = document.getElementById('mas-autonomy-list');
      if (!box) return;
      fetch('/_board/api/autonomy/missions?limit=5', { headers: { 'X-Maintenance-Key': (typeof state !== 'undefined' && state.token) || '' } })
        .then(function(r){ return r.ok ? r.json() : null; })
        .then(function(res){
          if (!box.isConnected || !res || !res.ok) return;
          var items = res.items || [];
          if (!items.length) { box.innerHTML = '<small>' + esc(tr('暂无自治任务', 'No autonomy missions')) + '</small>'; return; }
          box.innerHTML = items.slice(0, 4).map(function(m){
            return '<div class="mas-autonomy-item"><span><strong>' + esc(m.title || m.id) + '</strong> · ' + esc(m.status || '') + '</span></div>';
          }).join('');
        }).catch(function(){});
    }
    document.addEventListener('click', function(ev){
      var intBtn = ev.target && ev.target.closest && ev.target.closest('[data-mas-lane-integrate]');
      if (intBtn) {
        var tid = intBtn.getAttribute('data-mas-lane-integrate') || '';
        var rid = intBtn.getAttribute('data-run-id') || '';
        intBtn.disabled = true;
        fetch('/_board/api/collaboration/integrate-lane', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-Maintenance-Key': (typeof state !== 'undefined' && state.token) || '' },
          body: JSON.stringify({ runId: rid, taskId: tid })
        }).then(function(r){ return r.json(); }).then(function(res){
          if (res && res.ok) {
            if (typeof window.toast === 'function') window.toast(tr('泳道改动已安全合入主树', 'Worktree lane integrated'));
            if (typeof window.__masTriggerIncrementalLoad === 'function') window.__masTriggerIncrementalLoad();
          } else {
            intBtn.disabled = false;
            if (typeof window.toast === 'function') window.toast((res && res.error) || tr('合入失败', 'Integrate failed'));
          }
        }).catch(function(){ intBtn.disabled = false; });
        return;
      }
      var autoBtn = ev.target && ev.target.closest && ev.target.closest('[data-mas-autonomy]');
      if (autoBtn) {
        var act = autoBtn.getAttribute('data-mas-autonomy');
        if (act === 'refresh') { refreshAutonomyList(); return; }
        if (act === 'launch' && typeof window.openModal === 'function') {
          var body = '<div class="field"><label>' + esc(tr('自治任务目标', 'Mission Goal')) + '</label><textarea id="mas-auto-goal" rows="3" placeholder="' + esc(tr('输入跨模块并发开发/科研目标…', 'Describe multi-step goal…')) + '"></textarea></div>';
          window.openModal(tr('派发自治 Hybrid DAG 任务', 'Launch Autonomy DAG Mission'), body, function(close){
            var g = (document.getElementById('mas-auto-goal').value || '').trim();
            if (!g) return false;
            fetch('/_board/api/autonomy/missions', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json', 'X-Maintenance-Key': (typeof state !== 'undefined' && state.token) || '' },
              body: JSON.stringify({
                title: g.slice(0, 80), goal: g,
                nodes: [
                  { key: 'plan', title: '架构拆解', role: 'planner', dispatchMode: 'push', harness: 'codex', isolation: 'none' },
                  { key: 'impl', title: '隔离泳道实现', role: 'coder', dispatchMode: 'push', harness: 'codex', isolation: 'worktree', dependsOn: ['plan'] },
                  { key: 'review', title: '独立审计验收', role: 'reviewer', dispatchMode: 'push', harness: 'codex', isolation: 'none', dependsOn: ['impl'] }
                ]
              })
            }).then(function(r){ return r.json(); }).then(function(res){
              close();
              if (res && res.ok) {
                if (typeof window.toast === 'function') window.toast(tr('已派发自治 DAG 任务', 'Mission launched'));
                refreshAutonomyList();
              }
            }).catch(function(){ close(); });
            return false;
          }, tr('派发任务', 'Launch'));
        }
      }
    });
    return {
      enhanceInspectorDom: function(pane, ctx){
        if (!pane || !ctx) return;
        var run = ctx.r;
        var inspRun = pane.querySelector('.mas-inspector-run');
        if (inspRun && run) {
          var dagHtml = buildDagSvg(run, ctx);
          var qgHtml = buildQuantGateCard(run);
          if (dagHtml || qgHtml) {
            var wrap = document.createElement('div');
            wrap.className = 'mas-dag-mount';
            wrap.innerHTML = qgHtml + dagHtml;
            var h4 = inspRun.querySelector('h4');
            if (h4) inspRun.insertBefore(wrap, h4);
            else inspRun.appendChild(wrap);
          }
        }
        var ctxSec = pane.querySelector('.mas-context');
        if (ctxSec && !ctxSec.querySelector('#mas-autonomy-card')) {
          var ac = document.createElement('div');
          ac.innerHTML = buildAutonomyCard(ctx.room, ctx.project);
          ctxSec.appendChild(ac.firstElementChild);
        }
      }
    };
  })();
})();
