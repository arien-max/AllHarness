/* Global Topbar Project Coordinator: unified project catalog, view sync, and downstream scope locking. */
(function(){
  'use strict';

  var GLOBAL_PROJECT_STORAGE_KEY = 'allharness.cockpit.globalProject';
  var LEGACY_GLOBAL_PROJECT_KEY = 'flow' + 'ops.cockpit.globalProject';

  function gpZh(){
    if (typeof state !== 'undefined' && state && state.lang) return state.lang !== 'en';
    return String((document.documentElement && document.documentElement.lang) || '').toLowerCase().indexOf('zh') === 0;
  }

  function gpGetProject(){
    return String((typeof state !== 'undefined' && state && state.globalProject) || '').trim();
  }

  function gpIsLocked(){
    return !!gpGetProject();
  }

  function gpCatalog(){
    return (typeof state !== 'undefined' && state && Array.isArray(state.projectCatalog)) ? state.projectCatalog : [];
  }

  function gpProjectInfo(key){
    var k = String(key || '').trim();
    if (!k) return null;
    var list = gpCatalog();
    for (var i = 0; i < list.length; i++){
      if (list[i] && list[i].key === k) return list[i];
    }
    return null;
  }

  function gpProjectLabel(key){
    var k = String(key || '').trim();
    if (!k) return '';
    var info = gpProjectInfo(k);
    if (!info) return k;
    return info.displayLabel || info.label || info.key || k;
  }

  function gpLockTitle(key){
    var k = String(key || gpGetProject() || '').trim();
    var lbl = gpProjectLabel(k) || k;
    if (typeof state !== 'undefined' && state && state.lang === 'both'){
      return '已由顶部全局项目锁定：' + lbl + '（切换顶部为「全部项目」后可手动选择范围） / Locked by topbar project: ' + lbl + ' (switch topbar to All projects to select manually)';
    }
    return gpZh()
      ? ('已由顶部全局项目锁定：' + lbl + '（切换顶部为「全部项目」后可手动选择范围）')
      : ('Locked by topbar project: ' + lbl + ' (switch topbar to All projects to select manually)');
  }

  function gpEnsureOption(sel, value, label){
    if (!sel || sel.nodeName !== 'SELECT') return;
    var val = String(value == null ? '' : value);
    for (var i = 0; i < sel.options.length; i++){
      if (sel.options[i].value === val) return;
    }
    var opt = document.createElement('option');
    opt.value = val;
    opt.textContent = label || val;
    sel.appendChild(opt);
  }

  function gpApplyLockState(el, opts){
    if (!el) return;
    opts = opts || {};
    var locked = gpIsLocked();
    var proj = gpGetProject();
    if (locked){
      if (opts.value !== undefined){
        if (el.nodeName === 'SELECT'){
          gpEnsureOption(el, opts.value, opts.label || gpProjectLabel(opts.value) || opts.value);
        }
        el.value = String(opts.value);
      }
      el.disabled = true;
      el.setAttribute('data-global-locked', '1');
      el.title = opts.lockedTitle || gpLockTitle(proj);
    } else {
      el.removeAttribute('data-global-locked');
      el.disabled = !!opts.baseDisabled;
      if (opts.unlockedTitle !== undefined){
        if (opts.unlockedTitle) el.title = opts.unlockedTitle;
        else el.removeAttribute('title');
      } else if (el.title && (el.title.indexOf('已由顶部全局项目锁定') === 0 || el.title.indexOf('Locked by topbar project') === 0)){
        el.removeAttribute('title');
      }
    }
    if (el.nodeName === 'SELECT' && typeof window.uiSelectSync === 'function'){
      window.uiSelectSync(el);
    }
  }

  function gpSyncTopWrapper(){
    var topSel = $('top-project');
    if (!topSel) return;
    var scoped = gpIsLocked();
    topSel.classList.toggle('is-scoped', scoped);
    if (topSel._uiSelWrap){
      topSel._uiSelWrap.classList.toggle('is-scoped', scoped);
    }
    if (typeof window.uiSelectSync === 'function') window.uiSelectSync(topSel);
  }

  function gpSyncClaimInput(){
    var inp = $('f-project');
    if (!inp) return;
    if (gpIsLocked()){
      gpApplyLockState(inp, { value: gpGetProject() });
    } else {
      gpApplyLockState(inp, { baseDisabled: false, unlockedTitle: '' });
    }
  }

  function gpCollectCatalog(boardData, hubData){
    var map = Object.create(null);
    var order = [];

    function upsert(raw, isRegistered){
      if (!raw) return;
      var key = typeof raw === 'string' ? raw : (raw.key || raw.project || raw.name || '');
      key = String(key || '').trim();
      if (!key) return;
      var entry = map[key];
      if (!entry){
        entry = { key: key, label: '', rootPath: '', available: true, registered: false };
        map[key] = entry;
        order.push(entry);
      }
      if (isRegistered) entry.registered = true;
      if (typeof raw === 'object'){
        if (raw.label && (!entry.label || isRegistered)) entry.label = String(raw.label).trim();
        if (raw.rootPath && !entry.rootPath) entry.rootPath = String(raw.rootPath).trim();
        if (raw.available === false) entry.available = false;
      }
    }

    var bd = boardData || (typeof state !== 'undefined' && state ? state.board : null) || {};
    var hd = hubData || (typeof state !== 'undefined' && state ? state.hubProjects : null) || {};
    (bd.registeredProjects || []).forEach(function(p){ upsert(p, true); });
    (hd.items || []).forEach(function(p){ upsert(p, true); });
    (bd.projects || []).forEach(function(p){ upsert(p, false); });
    (bd.tasks || []).concat(bd.queue || [], bd.recent || []).forEach(function(tk){
      if (tk && tk.project) upsert(tk.project, false);
    });

    var labelCounts = Object.create(null);
    order.forEach(function(item){
      var lbl = item.label || item.key;
      labelCounts[lbl] = (labelCounts[lbl] || 0) + 1;
    });
    order.forEach(function(item){
      var lbl = item.label || item.key;
      item.displayLabel = (labelCounts[lbl] > 1 && lbl !== item.key) ? (lbl + ' (' + item.key + ')') : lbl;
    });

    order.sort(function(a, b){
      if (!!a.registered !== !!b.registered) return a.registered ? -1 : 1;
      return String(a.displayLabel || a.key).localeCompare(String(b.displayLabel || b.key));
    });
    return order;
  }

  function gpPopulateSelect(el, catalog, opts){
    if (!el) return;
    opts = opts || {};
    var allLabel = opts.allLabel != null ? opts.allLabel : (typeof t === 'function' ? t('common.allProjects') : 'All projects');
    var cur = opts.selected !== undefined ? String(opts.selected || '') : String(el.value || '');
    var html = '<option value="">' + esc(allLabel) + '</option>';
    var hasCur = !cur;
    (catalog || []).forEach(function(p){
      if (p.key === cur) hasCur = true;
      var tip = p.rootPath ? (p.key + ' · ' + p.rootPath) : p.key;
      html += '<option value="' + esc(p.key) + '" title="' + esc(tip) + '">' + esc(p.displayLabel || p.label || p.key) + '</option>';
    });
    if (cur && !hasCur){
      html += '<option value="' + esc(cur) + '">' + esc(cur) + '</option>';
    }
    el.innerHTML = html;
    el.value = cur;
    if (typeof window.uiSelectSync === 'function') window.uiSelectSync(el);
  }

  function gpSyncCatalog(boardData, hubData){
    if (typeof state === 'undefined' || !state) return;
    var catalog = gpCollectCatalog(boardData, hubData);
    state.projectCatalog = catalog;

    var curGlobal = gpGetProject();
    if (curGlobal && state.board && catalog.length){
      var exists = catalog.some(function(p){ return p.key === curGlobal; });
      if (!exists){
        state.globalProject = '';
        state.project = '';
        try { localStorage.removeItem(GLOBAL_PROJECT_STORAGE_KEY); } catch (e) {}
      }
    }

    var allLabel = typeof t === 'function' ? t('common.allProjects') : 'All projects';
    var topSel = $('top-project');
    if (topSel){
      gpPopulateSelect(topSel, catalog, { allLabel: allLabel, selected: gpGetProject() });
    }
    var fltSel = $('flt-project');
    if (fltSel){
      var fltVal = gpIsLocked() ? gpGetProject() : (state.project || fltSel.value || '');
      gpPopulateSelect(fltSel, catalog, { allLabel: allLabel, selected: fltVal });
      gpApplyLockState(fltSel, {
        value: fltVal,
        baseDisabled: false,
        unlockedTitle: ''
      });
    }
    gpSyncTopWrapper();
    gpSyncClaimInput();
  }

  function gpFilterBoardData(data){
    if (!data || !gpIsLocked()) return data;
    var proj = gpGetProject();
    var defProj = (typeof boardProject === 'function' ? boardProject() : '') || data.defaultProject || 'default';
    function taskProj(tk){ return String((tk && tk.project) || defProj).trim(); }

    var tasks = (data.tasks || []).filter(function(tk){ return taskProj(tk) === proj; });
    var queue = (data.queue || []).filter(function(tk){ return taskProj(tk) === proj; });
    var recent = (data.recent || []).filter(function(tk){ return taskProj(tk) === proj; });

    var taskIds = Object.create(null);
    var activeTaskAgents = Object.create(null);
    tasks.concat(queue).forEach(function(tk){
      if (tk && tk.id != null) taskIds[String(tk.id)] = true;
      if (tk && tk.agent) activeTaskAgents[tk.agent] = true;
    });

    var links = (data.links || []).filter(function(l){ return String((l && l.project) || '').trim() === proj; });
    var linkAgents = Object.create(null);
    links.forEach(function(l){ if (l && l.agent) linkAgents[l.agent] = true; });

    var agents = (data.agents || []).filter(function(a){
      if (!a) return false;
      if (Array.isArray(a.projects) && a.projects.indexOf(proj) >= 0) return true;
      return !!(activeTaskAgents[a.name] || linkAgents[a.name]);
    });
    var allowedAgents = Object.create(null);
    agents.forEach(function(a){ if (a && a.name) allowedAgents[a.name] = true; });

    var conflicts = (data.conflicts || []).filter(function(c){
      if (!c) return false;
      if ((c.a != null && taskIds[String(c.a)]) || (c.b != null && taskIds[String(c.b)])) return true;
      return (c.agents || []).some(function(name){ return !!allowedAgents[name]; });
    });

    var conflictClusters = (data.conflictClusters || []).filter(function(cl){
      if (!cl) return false;
      return (cl.tasks || []).some(function(tk){
        return (tk.id != null && taskIds[String(tk.id)]) || (tk.agent && allowedAgents[tk.agent]);
      });
    });

    var projects = (data.projects || []).filter(function(p){ return p && p.key === proj; });
    if (!projects.length){
      var info = gpProjectInfo(proj);
      if (info){
        projects = [{
          key: proj, label: info.label || proj,
          active: 0, waiting: 0, locks: 0, stale: 0,
          agents: [], modules: [], taskIds: [], scopeCount: 0
        }];
      }
    }

    var registeredProjects = (data.registeredProjects || []).filter(function(p){
      return p && (p.key === proj || p.project === proj);
    });

    var activeRuns = (data.activeRuns || []).filter(function(r){
      if (!r) return false;
      if (r.project && String(r.project).trim() === proj) return true;
      return r.taskId != null && !!taskIds[String(r.taskId)];
    });

    var heat = {};
    tasks.forEach(function(tk){
      var mods = tk.modules || [];
      mods.forEach(function(m){
        if (!heat[m]) heat[m] = [];
        if (tk.agent && heat[m].indexOf(tk.agent) < 0) heat[m].push(tk.agent);
      });
    });

    var directory = (data.directory || []).filter(function(d){ return d && allowedAgents[d.name]; });
    var activeCount = tasks.filter(function(tk){ return tk.status === 'active'; }).length;
    var lockCount = tasks.filter(function(tk){ return tk.status === 'active' && tk.mode === 'exclusive'; }).length;

    var liveConflictsCount = conflicts.filter(function(c){ return !c.isolated; }).length;
    var mergeWatchCount = conflicts.filter(function(c){ return !!c.isolated; }).length;
    var liveClusterCount = conflictClusters.filter(function(cl){ return cl.relation !== 'merge_watch'; }).length;

    return Object.assign({}, data, {
      tasks: tasks,
      queue: queue,
      recent: recent,
      links: links,
      agents: agents,
      conflicts: conflicts,
      conflictClusters: conflictClusters,
      projects: projects,
      registeredProjects: registeredProjects,
      activeRuns: activeRuns,
      heat: heat,
      directory: directory,
      counts: Object.assign({}, data.counts || {}, {
        active: activeCount,
        waiting: queue.length,
        locked: lockCount,
        agents: agents.length,
        liveConflicts: liveConflictsCount,
        mergeWatch: mergeWatchCount,
        liveConflictClusters: liveClusterCount,
        conflictClusters: conflictClusters.length
      })
    });
  }

  function gpSetProject(nextKey, opts){
    if (typeof state === 'undefined' || !state) return;
    opts = opts || {};
    var proj = String(nextKey || '').trim();
    var prev = gpGetProject();
    state.globalProject = proj;
    try {
      if (proj) localStorage.setItem(GLOBAL_PROJECT_STORAGE_KEY, proj);
      else { localStorage.removeItem(GLOBAL_PROJECT_STORAGE_KEY); localStorage.removeItem(LEGACY_GLOBAL_PROJECT_KEY); }
    } catch (e) {}

    var topSel = $('top-project');
    if (topSel){
      if (proj) gpEnsureOption(topSel, proj, gpProjectLabel(proj) || proj);
      topSel.value = proj;
    }
    gpSyncTopWrapper();

    var fltSel = $('flt-project');
    if (proj){
      state.project = proj;
      state.hubSelectedProject = proj;
      if (fltSel){
        gpApplyLockState(fltSel, { value: proj, label: gpProjectLabel(proj) || proj });
      }
    } else {
      if (opts.fromUser){
        state.project = '';
        if (fltSel) fltSel.value = '';
      }
      if (fltSel){
        gpApplyLockState(fltSel, { baseDisabled: false, unlockedTitle: '' });
      }
    }

    gpSyncClaimInput();

    if (prev !== proj || opts.force){
      state.page = 1;
      state.recentPageNo = 1; state.recentRevision = 0;
      state.eventsPageNo = 1; state.eventsRevision = 0;
      state.hubProjectPage = 1; state.hubSkillPage = 1; state.hubMcpPage = 1;
      state.dirtyViews = { overview: true, topology: true, harnesses: true, ops: true };
      state.tasksDirty = true;
      if (typeof topoState !== 'undefined' && topoState) topoState.fitted = false;

      if (state.board){
        if (typeof renderBoard === 'function') renderBoard(state.board);
        if (state.view === 'projects' && typeof renderHubProjects === 'function') renderHubProjects();
      }
      if (state.view === 'tasks'){
        state.tasksDirty = false;
        if (typeof refreshTasksPage === 'function') refreshTasksPage();
      } else if (state.view === 'overview'){
        if (typeof refreshOverviewPanel === 'function') refreshOverviewPanel(true);
      } else if (state.view === 'harnesses'){
        if (typeof refreshRunsPage === 'function') refreshRunsPage();
      } else if (state.view === 'projects'){
        if (typeof refreshHub === 'function') refreshHub(false);
      }
      if (state.selectedTaskId && typeof selectTask === 'function' && state.view === 'tasks' && !state.supportsPagedApi){
        applyClientFallbackTasks();
      }
      try {
        window.dispatchEvent(new CustomEvent('cockpit:projectchange', {
          detail: { project: proj, prevProject: prev, info: gpProjectInfo(proj), fromUser: !!opts.fromUser }
        }));
      } catch (e) {}
    }
  }

  function gpInit(){
    if (typeof state === 'undefined' || !state) return;
    var saved = '';
    try { saved = localStorage.getItem(GLOBAL_PROJECT_STORAGE_KEY) || localStorage.getItem(LEGACY_GLOBAL_PROJECT_KEY) || ''; } catch (e) {}
    saved = String(saved || '').trim();
    state.globalProject = saved;
    state.projectCatalog = state.projectCatalog || [];
    if (saved){
      state.project = saved;
      state.hubSelectedProject = saved;
    }
    gpSyncCatalog(state.board, state.hubProjects);
    var topSel = $('top-project');
    if (topSel){
      if (saved) gpEnsureOption(topSel, saved, saved);
      topSel.value = saved;
    }
    gpSyncTopWrapper();
    gpSyncClaimInput();
  }

  function gpRefreshUi(){
    gpSyncCatalog(typeof state !== 'undefined' ? state.board : null, typeof state !== 'undefined' ? state.hubProjects : null);
  }

  window.gpGetProject = gpGetProject;
  window.gpIsLocked = gpIsLocked;
  window.gpProjectInfo = gpProjectInfo;
  window.gpProjectLabel = gpProjectLabel;
  window.gpLockTitle = gpLockTitle;
  window.gpEnsureOption = gpEnsureOption;
  window.gpApplyLockState = gpApplyLockState;
  window.gpSyncCatalog = gpSyncCatalog;
  window.gpFilterBoardData = gpFilterBoardData;
  window.gpSyncClaimInput = gpSyncClaimInput;
  window.gpSetProject = gpSetProject;
  window.gpInit = gpInit;
  window.gpRefreshUi = gpRefreshUi;
})();
