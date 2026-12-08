/* AllHarness Self-Evolving Knowledge Base Hub v2 */
(function(){
'use strict';

var SAVED_TAB = '';
try{ SAVED_TAB = localStorage.getItem('kb.tab') || ''; }catch(e){}
if(['overview','wiki','cards','graph','ops'].indexOf(SAVED_TAB) < 0) SAVED_TAB = 'overview';

var kbState = {
  mounted: false,
  tab: SAVED_TAB,
  project: '',
  category: '',
  status: '',
  freshness: '',
  source: '',
  query: '',
  loading: false,
  data: null,
  health: null,
  timeline: null,
  graph: null,
  selectedId: '',
  detail: null,
  editing: null,
  healJob: null,
  showEpisodes: false,
  searchTimer: null,
  graphView: {k: 1, x: 0, y: 0},
  graphPos: null,
  graphDragged: false,
  graphCtrl: null,
  graphInstance: null
};

function kbT(zh, en){
  return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh;
}

function kbEsc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

function kbEl(id){ return document.getElementById(id); }

function kbCatLabel(cat){
  var map = {
    user_habit: kbT('用户习惯', 'User Habit'),
    hotspot: kbT('热点模块', 'Hotspot'),
    backtest_workflow: kbT('回测工作流', 'Backtest'),
    architecture_rule: kbT('架构约定', 'Architecture'),
    pitfall_fix: kbT('排障配方', 'Pitfall Fix'),
    episode: kbT('对话归档', 'Episode')
  };
  return map[cat] || cat;
}

function kbCatColor(cat){
  var map = {
    user_habit: '#8b5cf6',
    hotspot: '#f59e0b',
    backtest_workflow: '#10b981',
    architecture_rule: '#3b82f6',
    pitfall_fix: '#ef4444',
    episode: '#64748b'
  };
  return map[cat] || '#64748b';
}

function kbFreshColor(fr){
  if(fr === 'stale' || fr === 'deprecated') return '#dc2626';
  if(fr === 'aging') return '#d97706';
  return '#16a34a';
}

function kbSaveTab(tab){
  kbState.tab = tab;
  try{ localStorage.setItem('kb.tab', tab); }catch(e){}
}

function kbEnsureMount(){
  if(kbState.mounted && kbEl('view-kb')) return;
  var nav = document.querySelector('.nav');
  var main = document.querySelector('main');
  if(!nav || !main) return;
  if(!document.querySelector('.nav-item[data-view="kb"]')){
    var btn = document.createElement('button');
    btn.className = 'nav-item';
    btn.type = 'button';
    btn.setAttribute('data-view', 'kb');
    btn.innerHTML = '<span class="nav-left"><span class="nav-ico" aria-hidden="true"><svg viewBox="0 0 18 18"><path d="M4 3.5h8.5a2 2 0 0 1 2 2v9H5.5a1.5 1.5 0 0 0-1.5 1.5z"/><path d="M4 14.5A1.5 1.5 0 0 1 5.5 13H14.5"/><path d="M7 6.5h4.5M7 9.2h3.5"/></svg></span><span class="nav-label" id="kb-nav-label">' + kbEsc(kbT('知识库', 'Knowledge')) + '</span></span><span class="nav-badge" id="nb-kb">KB</span>';
    var settingsNav = nav.querySelector('.nav-item[data-view="settings"]');
    if(settingsNav) nav.insertBefore(btn, settingsNav);
    else nav.appendChild(btn);
  }
  if(!kbEl('view-kb')){
    var sec = document.createElement('section');
    sec.className = 'view';
    sec.id = 'view-kb';
    sec.innerHTML = '<div id="kb-root"></div>';
    main.appendChild(sec);
  }
  kbState.mounted = true;
}

function kbUpdateBadge(health){
  var badge = kbEl('nb-kb');
  if(!badge || !health) return;
  var n = (health.inbox || []).length;
  if(n > 0){
    badge.textContent = String(n);
    badge.classList.add('warn');
  }else{
    badge.innerHTML = window.uiIcon ? window.uiIcon('check') : '';
    badge.classList.remove('warn');
  }
}

var KBG_DATA_CACHE = {};
function kbGraphSig(g){
  if(!g || !Array.isArray(g.nodes)) return '';
  var n = g.nodes, e = g.edges || [], ids = [];
  for(var i = 0; i < n.length; i++) ids.push(n[i].id + ':' + (n[i].freshness || '') + ':' + (n[i].pinned ? 1 : 0));
  return (g.projectKey || '') + '|' + n.length + '|' + e.length + '|' + ids.join(',');
}
function kbSyncHeaderInPlace(){
  var hl = kbState.health || {lastRun: '--', nextRun: '--', mode: 'structural', inbox: []};
  var sub = document.querySelector('#kb-root .kb-sub');
  if(sub){
    sub.textContent = kbT('自进化：上次治理 ', 'Self-Evolving · Last: ') + (hl.lastRun || '--') + kbT(' · 下次 ', ' · Next: ') + (hl.nextRun || '--') + kbT(' · 模式 ', ' · Mode: ') + (hl.mode === 'llm' ? 'LLM' : '0-LLM');
  }
  var sel = kbEl('kb-proj-sel'), d = kbState.data;
  if(sel && d && Array.isArray(d.projects) && d.projects.length && sel.options.length !== d.projects.length){
    sel.innerHTML = d.projects.map(function(p){
      return '<option value="' + kbEsc(p.key) + '"' + (p.key === kbState.project ? ' selected' : '') + '>' + kbEsc(p.label || p.key) + '</option>';
    }).join('');
  }
  var ovTab = document.querySelector('#kb-root .kb-tab[data-kb-tab="overview"]');
  if(ovTab){
    var cnt = (hl.inbox || []).length, pill = ovTab.querySelector('.kb-tab-pill');
    if(cnt > 0){
      if(!pill){ pill = document.createElement('span'); pill.className = 'kb-tab-pill'; ovTab.appendChild(pill); }
      pill.textContent = String(cnt);
    }else if(pill){
      pill.remove();
    }
  }
}
function kbApplyMetaResponses(rOv, rHl, projKey){
  var realProj = (rOv.ok && rOv.body && rOv.body.projectKey) || projKey;
  var cEntry = KBG_DATA_CACHE[realProj] = KBG_DATA_CACHE[realProj] || {};
  if(rOv.ok && rOv.body && rOv.body.ok){
    kbState.data = rOv.body; cEntry.data = rOv.body;
    if(!kbState.project) kbState.project = rOv.body.projectKey || '_global';
  }else if(typeof logOp === 'function'){
    logOp((rOv.body && rOv.body.error) || rOv.error || kbT('加载知识库失败', 'Failed to load KB'), true);
  }
  if(rHl.ok && rHl.body && rHl.body.ok){
    kbState.health = rHl.body; cEntry.health = rHl.body;
    kbUpdateBadge(rHl.body);
  }
  return cEntry;
}

function kbFetchAll(forceRefresh){
  kbState.loading = true;
  if(typeof gpIsLocked === 'function' && gpIsLocked()){
    kbState.project = gpGetProject();
  }
  var projKey = kbState.project || '_global';
  var qs = [];
  if(kbState.project) qs.push('project=' + encodeURIComponent(kbState.project));
  if(kbState.category) qs.push('category=' + encodeURIComponent(kbState.category));
  if(kbState.status) qs.push('status=' + encodeURIComponent(kbState.status));
  if(kbState.query) qs.push('q=' + encodeURIComponent(kbState.query));
  var pq = kbState.project ? ('?project=' + encodeURIComponent(kbState.project)) : '';

  var cached = !forceRefresh ? KBG_DATA_CACHE[projKey] : null;
  var isGraphTab = kbState.tab === 'graph';
  var freshMeta = !!(isGraphTab && cached && cached.data && cached.health && cached.ts && (Date.now() - cached.ts < 15000));
  if(isGraphTab && cached && cached.graph){
    if(!kbState.data && cached.data) kbState.data = cached.data;
    if(!kbState.health && cached.health) kbState.health = cached.health;
    kbState.graph = cached.graph;
    kbRender();
  }

  var pOverview = freshMeta
    ? Promise.resolve({ok: true, body: cached.data})
    : fetchJson('/_board/api/kb/overview' + (qs.length ? '?' + qs.join('&') : ''), {headers: headers()}, 10000);
  var pHealth = freshMeta
    ? Promise.resolve({ok: true, body: cached.health})
    : fetchJson('/_board/api/kb/health' + pq, {headers: headers()}, 10000);
  var pExtra = isGraphTab
    ? fetchJson('/_board/api/kb/graph' + pq, {headers: headers()}, 10000)
    : fetchJson('/_board/api/kb/timeline' + (pq ? pq + '&limit=30' : '?limit=30'), {headers: headers()}, 10000);

  if(isGraphTab){
    var mountedSig = kbState.graphInstance ? kbGraphSig(kbState.graph) : '';
    pExtra.then(function(rEx){
      if(!rEx.ok || !rEx.body || !rEx.body.ok) return;
      var newSig = kbGraphSig(rEx.body);
      kbState.graph = rEx.body;
      var cEntry = KBG_DATA_CACHE[rEx.body.projectKey || projKey] = KBG_DATA_CACHE[rEx.body.projectKey || projKey] || {};
      cEntry.graph = rEx.body; cEntry.ts = Date.now();
      if(!kbState.data){
        kbState.data = {ok: true, projectKey: rEx.body.projectKey || projKey, projects: [{key: rEx.body.projectKey || projKey, label: rEx.body.projectKey || projKey}], entries: [], providers: []};
      }
      if(!kbState.graphInstance || newSig !== mountedSig){
        mountedSig = newSig;
        if(kbState.tab === 'graph') kbRender();
      }
    });
    return Promise.all([pOverview, pHealth, pExtra]).then(function(arr){
      kbState.loading = false;
      var cEntry = kbApplyMetaResponses(arr[0], arr[1], projKey), rEx = arr[2];
      if(rEx.ok && rEx.body && rEx.body.ok){
        var finalSig = kbGraphSig(rEx.body);
        kbState.graph = rEx.body; cEntry.graph = rEx.body; cEntry.ts = Date.now();
        if(kbState.tab === 'graph' && kbState.graphInstance && finalSig === mountedSig){
          kbSyncHeaderInPlace();
          return;
        }
      }
      if(kbState.tab === 'graph') kbRender();
    });
  }

  return Promise.all([pOverview, pHealth, pExtra]).then(function(arr){
    kbState.loading = false;
    var cEntry = kbApplyMetaResponses(arr[0], arr[1], projKey), rEx = arr[2];
    cEntry.ts = Date.now();
    if(rEx.ok && rEx.body && rEx.body.ok){
      kbState.timeline = rEx.body.items || [];
    }
    kbRender();
  });
}

function kbFetchDetail(id){
  if(!id) return;
  kbState.selectedId = id;
  var pq = '?project=' + encodeURIComponent(kbState.project || '_global') + '&ids=' + encodeURIComponent(id);
  fetchJson('/_board/api/kb/entry' + pq, {headers: headers()}, 8000).then(function(res){
    if(res.ok && res.body && res.body.ok){
      var item = (res.body.items || [])[0] || null;
      kbState.detail = item ? {entry: item, links: res.body.links || [], events: res.body.events || []} : null;
      kbRender();
    }
  });
}

function kbPost(route, payload, msgOk){
  return postBoard('kb/' + route, payload, 45000).then(function(res){
    var b = res.body || {};
    if(res.ok && b.ok){
      if(typeof logOp === 'function' && msgOk) logOp(msgOk);
      delete KBG_DATA_CACHE[kbState.project || '_global'];
      return kbFetchAll(true);
    }else{
      var err = b.error || ('HTTP ' + res.status);
      if(typeof logOp === 'function') logOp(err, true);
    }
    return res;
  });
}

function kbPollHeal(jobId){
  if(!jobId) return;
  setTimeout(function(){
    fetchJson('/_board/api/kb/job?id=' + encodeURIComponent(jobId), {headers: headers()}, 6000).then(function(res){
      if(!res.ok || !res.body || !res.body.job) return;
      kbState.healJob = res.body.job;
      kbRender();
      if(kbState.healJob.status === 'running'){
        kbPollHeal(jobId);
      }else{
        if(typeof logOp === 'function') logOp(kbState.healJob.message || kbT('自愈完成', 'Heal completed'), kbState.healJob.status === 'failed');
        setTimeout(function(){ kbState.healJob = null; kbFetchAll(); }, 1500);
      }
    });
  }, 1500);
}

function kbCopyText(txt){
  if(navigator.clipboard && navigator.clipboard.writeText){
    navigator.clipboard.writeText(txt).then(function(){
      if(typeof logOp === 'function') logOp(kbT('已复制到剪贴板', 'Copied'));
    });
  }
}

function kbRenderOverview(){
  return (window.KbHubHelpers && window.KbHubHelpers.renderOverview)
    ? window.KbHubHelpers.renderOverview(kbState, {esc: kbEsc, t: kbT})
    : '';
}

function kbRenderEditor(){
  var ed = kbState.editing;
  var cats = ['user_habit', 'hotspot', 'backtest_workflow', 'architecture_rule', 'pitfall_fix', 'episode'];
  return '<div class="kb-drawer">' +
    '<div class="kb-panel-title"><span>' + kbEsc(ed.id ? kbT('编辑知识卡 · ', 'Edit · ') + ed.id : kbT('新增知识卡', 'New Card')) + '</span>' +
    '<button class="btn sm" type="button" data-kb-act="cancel-edit">' + kbEsc(kbT('取消', 'Cancel')) + '</button></div>' +
    '<div class="kb-form-grid">' +
      '<label class="kb-field">' + kbEsc(kbT('作用域/项目', 'Scope')) + '<input id="kb-ed-proj" type="text" value="' + kbEsc((typeof gpIsLocked === 'function' && gpIsLocked()) ? gpGetProject() : (ed.projectKey || kbState.project || '_global')) + '"' + ((typeof gpIsLocked === 'function' && gpIsLocked()) ? ' disabled' : '') + '></label>' +
      '<label class="kb-field">' + kbEsc(kbT('分类', 'Category')) + '<select id="kb-ed-cat">' + cats.map(function(c){
        return '<option value="' + c + '"' + (c === (ed.category || 'architecture_rule') ? ' selected' : '') + '>' + kbEsc(kbCatLabel(c)) + '</option>';
      }).join('') + '</select></label>' +
      '<label class="kb-field wide">' + kbEsc(kbT('标题 (<=120字)', 'Title')) + '<input id="kb-ed-title" type="text" value="' + kbEsc(ed.title || '') + '"></label>' +
      '<label class="kb-field wide">' + kbEsc(kbT('一句话摘要 (L1展示)', 'One-line Summary')) + '<input id="kb-ed-summary" type="text" value="' + kbEsc(ed.summary || '') + '"></label>' +
      '<label class="kb-field wide">' + kbEsc(kbT('正文详情 (Markdown)', 'Body (Markdown)')) + '<textarea id="kb-ed-body" rows="7">' + kbEsc(ed.body || '') + '</textarea></label>' +
      '<label class="kb-field wide">' + kbEsc(kbT('关联文件 (逗号分隔)', 'File Refs')) + '<input id="kb-ed-refs" type="text" value="' + kbEsc((ed.fileRefs || []).join(', ')) + '"></label>' +
      '<label class="kb-field wide">' + kbEsc(kbT('标签 (逗号分隔)', 'Tags')) + '<input id="kb-ed-tags" type="text" value="' + kbEsc((ed.tags || []).join(', ')) + '"></label>' +
      '<label class="kb-field"><input id="kb-ed-pin" type="checkbox"' + (ed.pinned ? ' checked' : '') + ' style="width:auto;margin-right:6px">' + kbEsc(kbT('Pin 锁定', 'Pin Lock')) + '</label>' +
    '</div>' +
    '<div class="kb-actions"><button class="btn primary" type="button" data-kb-act="save-card">' + kbEsc(kbT('保存知识卡', 'Save')) + '</button></div>' +
  '</div>';
}

function kbRenderDrawer(d){
  if(kbState.editing) return kbRenderEditor();
  if(!kbState.selectedId) return '';
  var det = kbState.detail;
  var e = (det && det.entry) ? det.entry : (d.entries || []).filter(function(x){ return x.id === kbState.selectedId; })[0];
  if(!e) return '';
  var links = (det && det.links) || [];
  var events = (det && det.events) || [];
  var bodyHtml = (typeof window.kbRenderMarkdown === 'function')
    ? ('<div class="kbn-md">' + window.kbRenderMarkdown(e.body || e.summary || '') + '</div>')
    : ('<pre class="kb-pre">' + kbEsc(e.body || '') + '</pre>');
  var refs = (e.fileRefs || []).map(function(r){ return '<span class="kb-ref">' + kbEsc(r) + '</span>'; }).join('');
  var evs = (e.evidence || []).map(function(x){ return '<li>' + kbEsc(x) + '</li>'; }).join('');
  var linkHtml = links.map(function(lk){
    var target = lk.srcId === e.id ? lk.dstId : lk.srcId;
    return '<button type="button" class="btn sm" data-kb-open-card="' + kbEsc(target) + '">' + kbEsc(lk.rel + ' → ' + target) + '</button>';
  }).join('');
  var evtHtml = events.slice(0, 8).map(function(ev){
    return '<div class="kb-sub">' + kbEsc((ev.createdAt || '').slice(5, 16) + ' · ' + ev.action + ' (' + (ev.actor || ev.harness || 'sys') + ')') + '</div>';
  }).join('');

  return '<aside class="kb-drawer">' +
    '<div class="kb-panel-title"><span style="font-size:14px">' + kbEsc(e.title) + '</span><button class="btn sm" type="button" data-kb-act="close-drawer" aria-label="' + kbEsc(kbT('关闭', 'Close')) + '">' + (window.uiIcon ? window.uiIcon('close') : '') + '</button></div>' +
    '<div class="kb-controls">' +
      '<span class="kb-badge cat">' + kbEsc(kbCatLabel(e.category)) + '</span>' +
      '<span class="kb-badge ' + kbEsc(e.freshness || 'fresh') + '">' + kbEsc(e.freshness || 'fresh') + '</span>' +
      (e.pinned ? '<span class="kb-badge pin">PIN</span>' : '') +
      '<span class="kb-sub mono">' + kbEsc(e.id) + '</span>' +
    '</div>' +
    '<div class="kb-sub">' + kbEsc(e.summary) + '</div>' +
    '<div class="kb-drawer-body">' + bodyHtml + '</div>' +
    (refs ? '<div><div class="kb-facet-title">' + kbEsc(kbT('关联文件', 'Files')) + '</div><div class="kb-refs">' + refs + '</div></div>' : '') +
    (evs ? '<div><div class="kb-facet-title">' + kbEsc(kbT('证据', 'Evidence')) + '</div><ul style="margin:0;padding-left:16px;font-size:12px;color:var(--dim)">' + evs + '</ul></div>' : '') +
    (linkHtml ? '<div><div class="kb-facet-title">' + kbEsc(kbT('关系边', 'Links')) + '</div><div class="kb-actions">' + linkHtml + '</div></div>' : '') +
    (evtHtml ? '<div><div class="kb-facet-title">' + kbEsc(kbT('最近事件', 'History')) + '</div>' + evtHtml + '</div>' : '') +
    '<div class="kb-actions">' +
      '<button class="btn sm" type="button" data-kb-act="pin" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(e.pinned ? kbT('解锁', 'Unpin') : 'Pin') + '</button>' +
      (e.status !== 'active' ? '<button class="btn sm primary" type="button" data-kb-act="promote" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(kbT('采纳', 'Promote')) + '</button>' : '') +
      '<button class="btn sm" type="button" data-kb-act="edit" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(kbT('编辑', 'Edit')) + '</button>' +
      '<button class="btn sm" type="button" data-kb-act="archive" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(e.status === 'archived' ? kbT('删除', 'Delete') : kbT('归档', 'Archive')) + '</button>' +
    '</div>' +
  '</aside>';
}

function kbRenderCards(d){
  var all = d.entries || [];
  var epCount = all.filter(function(e){ return e.category === 'episode'; }).length;
  var filtered = all.filter(function(e){
    if(kbState.category !== 'episode' && !kbState.showEpisodes && e.category === 'episode') return false;
    if(kbState.freshness && (e.freshness || 'fresh') !== kbState.freshness) return false;
    if(kbState.source && (e.sourceHarness || 'gateway') !== kbState.source) return false;
    return true;
  });

  var catCounts = {}, stCounts = {}, frCounts = {};
  all.forEach(function(e){
    catCounts[e.category] = (catCounts[e.category] || 0) + 1;
    stCounts[e.status] = (stCounts[e.status] || 0) + 1;
    var fr = e.freshness || 'fresh';
    frCounts[fr] = (frCounts[fr] || 0) + 1;
  });

  var toolbar = '<div class="kb-toolbar">' +
    '<input class="kb-search" id="kb-q-input" type="search" value="' + kbEsc(kbState.query) + '" placeholder="' + kbEsc(kbT('按 / 聚焦搜索：中英文 / 文件名 / 错误码…', 'Press / to search: CJK / symbol / file…')) + '">' +
    (epCount > 0 && kbState.category !== 'episode'
      ? '<button class="btn sm" type="button" data-kb-act="toggle-episodes">' + kbEsc(kbState.showEpisodes ? kbT('隐藏对话归档', 'Hide Episodes') : kbT('显示对话归档 (+' + epCount + ')', 'Show Episodes (+' + epCount + ')')) + '</button>'
      : '') +
    '<button class="btn sm primary" type="button" data-kb-act="new-card">' + kbEsc(kbT('+ 新增知识卡', '+ New Card')) + '</button>' +
  '</div>';

  var facets = '<aside class="kb-facets">' +
    '<div class="kb-facet-group"><div class="kb-facet-title">' + kbEsc(kbT('分类', 'Category')) + '</div>' +
    ['', 'user_habit', 'hotspot', 'backtest_workflow', 'architecture_rule', 'pitfall_fix', 'episode'].map(function(c){
      var cnt = c ? (catCounts[c] || 0) : all.length;
      return '<button type="button" class="kb-facet-btn' + (kbState.category === c ? ' active' : '') + '" data-kb-facet="category" data-kb-val="' + kbEsc(c) + '"><span>' + kbEsc(c ? kbCatLabel(c) : kbT('全部', 'All')) + '</span><span class="kb-sub">' + cnt + '</span></button>';
    }).join('') + '</div>' +
    '<div class="kb-facet-group"><div class="kb-facet-title">' + kbEsc(kbT('状态', 'Status')) + '</div>' +
    ['', 'active', 'candidate', 'stale', 'archived'].map(function(s){
      var cnt = s ? (stCounts[s] || 0) : all.length;
      return '<button type="button" class="kb-facet-btn' + (kbState.status === s ? ' active' : '') + '" data-kb-facet="status" data-kb-val="' + kbEsc(s) + '"><span>' + kbEsc(s || kbT('全部', 'All')) + '</span><span class="kb-sub">' + cnt + '</span></button>';
    }).join('') + '</div>' +
    '<div class="kb-facet-group"><div class="kb-facet-title">' + kbEsc(kbT('时效', 'Freshness')) + '</div>' +
    ['', 'fresh', 'aging', 'stale', 'deprecated'].map(function(f){
      var cnt = f ? (frCounts[f] || 0) : all.length;
      return '<button type="button" class="kb-facet-btn' + (kbState.freshness === f ? ' active' : '') + '" data-kb-facet="freshness" data-kb-val="' + kbEsc(f) + '"><span>' + kbEsc(f || kbT('全部', 'All')) + '</span><span class="kb-sub">' + cnt + '</span></button>';
    }).join('') + '</div>' +
  '</aside>';

  var listHtml = filtered.length ? ('<div class="kb-row-list">' + filtered.map(function(e){
    var sel = (kbState.selectedId === e.id) ? ' selected' : '';
    return '<div class="kb-card-row' + sel + '" data-kb-open-card="' + kbEsc(e.id) + '">' +
      '<div class="kb-card-row-top">' +
        '<div class="kb-card-row-title"><span class="kb-dot ' + kbEsc(e.freshness || 'fresh') + '"></span>' + (e.pinned && window.uiIcon ? window.uiIcon('pin', 'kb-pin-ico') : '') + '<span>' + kbEsc(e.title) + '</span></div>' +
        '<span class="kb-badge cat">' + kbEsc(kbCatLabel(e.category)) + '</span>' +
      '</div>' +
      '<div class="kb-card-row-sum">' + kbEsc(e.summary) + '</div>' +
      '<div class="kb-card-row-meta"><span>' + kbEsc(e.status + ' · ' + (e.sourceHarness || 'gateway')) + '</span><span class="kb-meta-likes">hits ' + (e.hitCount || 0) + ' · ' + (window.uiIcon ? window.uiIcon('thumbs-up', 'kb-meta-ico') : '') + ' ' + (e.usefulCount || 0) + '</span></div>' +
    '</div>';
  }).join('') + '</div>') : '<div class="empty">' + kbEsc(kbT('当前筛选无匹配知识卡', 'No matching cards')) + '</div>';

  var drawerHtml = kbRenderDrawer(d);
  return toolbar + '<div class="kb-cards-pane' + (drawerHtml ? '' : ' no-drawer') + '">' + facets + listHtml + drawerHtml + '</div>';
}

function kbHashId(s){
  var h = 2166136261, str = String(s || '');
  for(var i = 0; i < str.length; i++){ h ^= str.charCodeAt(i); h = Math.imul(h, 16777619); }
  return (h >>> 0) / 4294967296;
}
function kbClamp(v, lo, hi){ return Math.max(lo, Math.min(hi, v)); }

/* AllHarness Atlas Knowledge Graph Engine · Canvas 2D · Zero-Idle · HiDPI */
var KBG_LAYOUT_CACHE = {}, KBG_CAM_CACHE = {};
var KBG_CAT_PALETTE = {
  architecture_rule: {light: '#4f46e5', dark: '#6366f1', tint: '#e0e7ff', deep: '#312e81', glyph: 'layers'},
  backtest_workflow: {light: '#059669', dark: '#10b981', tint: '#d1fae5', deep: '#064e3b', glyph: 'pulse'},
  hotspot:           {light: '#d97706', dark: '#f59e0b', tint: '#fef3c7', deep: '#78350f', glyph: 'spark'},
  pitfall_fix:       {light: '#e11d48', dark: '#f43f5e', tint: '#ffe4e6', deep: '#881337', glyph: 'shield'},
  user_habit:        {light: '#7c3aed', dark: '#8b5cf6', tint: '#ede9fe', deep: '#4c1d95', glyph: 'star'},
  episode:           {light: '#475569', dark: '#64748b', tint: '#e2e8f0', deep: '#1e293b', glyph: 'archive'}
};
var KBG_WIKI_PALETTES = [
  {light: '#2563eb', dark: '#38bdf8', tint: '#dbeafe', deep: '#1e3a8a', glyph: 'doc'},
  {light: '#4f46e5', dark: '#818cf8', tint: '#e0e7ff', deep: '#312e81', glyph: 'layers'},
  {light: '#059669', dark: '#34d399', tint: '#d1fae5', deep: '#064e3b', glyph: 'pulse'},
  {light: '#d97706', dark: '#fbbf24', tint: '#fef3c7', deep: '#78350f', glyph: 'spark'},
  {light: '#7c3aed', dark: '#c084fc', tint: '#ede9fe', deep: '#4c1d95', glyph: 'star'},
  {light: '#e11d48', dark: '#fb7185', tint: '#ffe4e6', deep: '#881337', glyph: 'shield'},
  {light: '#0d9488', dark: '#2dd4bf', tint: '#ccfbf1', deep: '#115e59', glyph: 'doc'}
];

function kbgIsLight(){
  var attr = document.documentElement.getAttribute('data-theme');
  if(attr === 'light') return true;
  if(attr === 'dark') return false;
  return !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches);
}
function kbgPerfTier(){
  if(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return 'eco';
  var tier = document.documentElement.getAttribute('data-perf') || 'full';
  return (tier === 'eco' || tier === 'balanced') ? tier : 'full';
}
var KBG_HEX_CACHE = {};
function kbgHexRgba(hex, a){
  var key = String(hex || '#6366f1'), rgb = KBG_HEX_CACHE[key];
  if(!rgb){
    var h = key.charCodeAt(0) === 35 ? key.slice(1) : key;
    if(h.length === 3) h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    var n = parseInt(h, 16);
    rgb = isNaN(n) ? '99,102,241' : (((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ',' + (n & 255));
    KBG_HEX_CACHE[key] = rgb;
  }
  return 'rgba(' + rgb + ',' + a + ')';
}
function kbgVisualUnits(str){
  var u = 0;
  for(var i = 0; i < str.length; i++) u += str.charCodeAt(i) > 255 ? 1.85 : 1.0;
  return u;
}
function kbgTruncVisual(str, maxUnits){
  var s = String(str || '').trim(), u = 0;
  if(!s) return '';
  for(var i = 0; i < s.length; i++){
    var w = s.charCodeAt(i) > 255 ? 1.85 : 1.0;
    if(u + w > maxUnits) return s.slice(0, Math.max(1, i - 1)).trim() + '…';
    u += w;
  }
  return s;
}
function kbgParseTitle(raw){
  var s = String(raw || '').trim();
  var mW = s.match(/^\[Wiki:([^\]]+)\]\s*(.+)$/);
  if(mW) return {clean: mW[2].trim(), subBadge: 'Wiki · ' + mW[1].trim(), isWiki: true};
  var mC = s.match(/^收工\[#(\d+)\]\s*(.+)$/);
  if(mC) return {clean: '#' + mC[1] + ' ' + mC[2].trim(), subBadge: '收工归档', isWiki: false};
  return {clean: s, subBadge: '', isWiki: false};
}
function kbgRoundRect(ctx, x, y, w, h, r){
  var rr = Math.min(r, w / 2, h / 2);
  ctx.beginPath(); ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr); ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr); ctx.arcTo(x, y, x + w, y, rr); ctx.closePath();
}
function kbgDrawMicroGlyph(ctx, glyph, x, y, r, color){
  var s = r * 0.44;
  ctx.save(); ctx.strokeStyle = color; ctx.fillStyle = color;
  ctx.lineWidth = kbClamp(r * 0.105, 1.2, 2.05); ctx.lineCap = 'round'; ctx.lineJoin = 'round';
  ctx.beginPath();
  if(glyph === 'layers'){
    ctx.moveTo(x, y - s); ctx.lineTo(x + s * 1.12, y - s * 0.14); ctx.lineTo(x, y + s * 0.56); ctx.lineTo(x - s * 1.12, y - s * 0.14); ctx.closePath();
    ctx.moveTo(x - s * 0.9, y + s * 0.5); ctx.lineTo(x, y + s * 1.04); ctx.lineTo(x + s * 0.9, y + s * 0.5); ctx.stroke();
  }else if(glyph === 'pulse'){
    ctx.moveTo(x - s * 1.15, y + s * 0.1); ctx.lineTo(x - s * 0.45, y + s * 0.1); ctx.lineTo(x - s * 0.12, y - s * 0.85);
    ctx.lineTo(x + s * 0.28, y + s * 0.85); ctx.lineTo(x + s * 0.6, y + s * 0.1); ctx.lineTo(x + s * 1.15, y + s * 0.1); ctx.stroke();
  }else if(glyph === 'spark' || glyph === 'star'){
    for(var i = 0; i < 4; i++){
      var a = (i * Math.PI) / 2, a2 = a + Math.PI / 4;
      if(i === 0) ctx.moveTo(x + Math.cos(a) * s * 1.12, y + Math.sin(a) * s * 1.12);
      else ctx.lineTo(x + Math.cos(a) * s * 1.12, y + Math.sin(a) * s * 1.12);
      ctx.lineTo(x + Math.cos(a2) * s * 0.34, y + Math.sin(a2) * s * 0.34);
    }
    ctx.closePath(); if(glyph === 'star') ctx.fill(); else ctx.stroke();
  }else if(glyph === 'shield'){
    ctx.moveTo(x, y - s * 1.05); ctx.lineTo(x + s * 0.94, y - s * 0.55); ctx.lineTo(x + s * 0.78, y + s * 0.35);
    ctx.quadraticCurveTo(x, y + s * 1.12, x, y + s * 1.12); ctx.quadraticCurveTo(x, y + s * 1.12, x - s * 0.78, y + s * 0.35);
    ctx.lineTo(x - s * 0.94, y - s * 0.55); ctx.closePath(); ctx.stroke();
  }else if(glyph === 'html'){
    ctx.moveTo(x, y - s * 1.08); ctx.lineTo(x + s * 1.08, y); ctx.lineTo(x, y + s * 1.08); ctx.lineTo(x - s * 1.08, y); ctx.closePath(); ctx.stroke();
    ctx.beginPath(); ctx.arc(x, y, Math.max(1.2, s * 0.28), 0, Math.PI * 2); ctx.fill();
  }else if(glyph === 'doc'){
    ctx.moveTo(x - s * 0.78, y - s * 0.45); ctx.lineTo(x + s * 0.78, y - s * 0.45);
    ctx.moveTo(x - s * 0.78, y + s * 0.08); ctx.lineTo(x + s * 0.78, y + s * 0.08);
    ctx.moveTo(x - s * 0.78, y + s * 0.6); ctx.lineTo(x + s * 0.28, y + s * 0.6); ctx.stroke();
  }else{
    ctx.arc(x, y, s * 0.55, 0, Math.PI * 2); ctx.stroke();
    ctx.beginPath(); ctx.arc(x, y, Math.max(1.1, s * 0.18), 0, Math.PI * 2); ctx.fill();
  }
  ctx.restore();
}
function kbgBuildAuraSprite(pal, light, isHub, isEco, dpr){
  if(isEco) return null;
  var S = 128, R = 24, cx = S / 2, cy = S / 2, core = light ? pal.light : pal.dark;
  var sdpr = Math.max(dpr || 1, 2);
  var c = document.createElement('canvas');
  c.width = Math.round(S * sdpr); c.height = Math.round(S * sdpr);
  var ctx = c.getContext('2d');
  ctx.scale(sdpr, sdpr);
  var auraR = isHub ? R * 2.38 : R * 1.98;
  var aura = ctx.createRadialGradient(cx, cy, R * 0.50, cx, cy, auraR);
  aura.addColorStop(0, kbgHexRgba(core, light ? (isHub ? 0.22 : 0.14) : (isHub ? 0.34 : 0.22)));
  aura.addColorStop(0.55, kbgHexRgba(core, light ? 0.05 : 0.08));
  aura.addColorStop(1, kbgHexRgba(core, 0));
  ctx.fillStyle = aura; ctx.beginPath(); ctx.arc(cx, cy, auraR, 0, Math.PI * 2); ctx.fill();
  if(light){
    var sh = ctx.createRadialGradient(cx, cy + 5.2, R * 0.25, cx, cy + 5.2, R * 1.24);
    sh.addColorStop(0, kbgHexRgba(core, 0.20));
    sh.addColorStop(0.55, 'rgba(15,23,42,0.08)');
    sh.addColorStop(1, 'rgba(15,23,42,0)');
    ctx.fillStyle = sh; ctx.beginPath(); ctx.arc(cx, cy + 5.2, R * 1.24, 0, Math.PI * 2); ctx.fill();
  }
  return {canvas: c, size: S, orbR: R};
}
function kbgDrawOrbVector(ctx, nd, x, y, sr, light, isEco){
  var pal = nd.pal, core = light ? pal.light : pal.dark;
  ctx.lineCap = 'round'; ctx.lineJoin = 'round';
  if(nd.isHub && sr >= 7){
    var orbR = sr + Math.max(4.2, sr * 0.28);
    ctx.strokeStyle = kbgHexRgba(core, light ? 0.34 : 0.44);
    ctx.lineWidth = kbClamp(sr * 0.062, 1.0, 1.35);
    ctx.beginPath(); ctx.arc(x, y, orbR, 0, Math.PI * 2); ctx.stroke();
    ctx.fillStyle = light ? core : pal.tint;
    var satR = Math.max(1.5, sr * 0.095);
    for(var ti = 0; ti < 2; ti++){
      var ta = -Math.PI / 4 + ti * Math.PI;
      ctx.beginPath(); ctx.arc(x + Math.cos(ta) * orbR, y + Math.sin(ta) * orbR, satR, 0, Math.PI * 2); ctx.fill();
    }
  }
  var bg = ctx.createRadialGradient(x - sr * 0.32, y - sr * 0.34, sr * 0.06, x, y, sr);
  bg.addColorStop(0, light ? 'rgba(255,255,255,0.96)' : 'rgba(255,255,255,0.88)');
  bg.addColorStop(0.24, kbgHexRgba(pal.tint, light ? 0.86 : 0.78));
  bg.addColorStop(0.64, kbgHexRgba(core, light ? 0.68 : 0.72));
  bg.addColorStop(1, kbgHexRgba(pal.deep, light ? 0.46 : 0.62));
  ctx.fillStyle = bg; ctx.beginPath(); ctx.arc(x, y, sr, 0, Math.PI * 2); ctx.fill();
  if(!isEco && sr >= 6){
    var caus = ctx.createRadialGradient(x + sr * 0.36, y + sr * 0.40, Math.max(0.5, sr * 0.05), x + sr * 0.25, y + sr * 0.28, sr * 0.78);
    caus.addColorStop(0, kbgHexRgba(pal.tint, light ? 0.56 : 0.42));
    caus.addColorStop(1, kbgHexRgba(pal.tint, 0));
    ctx.fillStyle = caus; ctx.beginPath(); ctx.arc(x, y, Math.max(1, sr - 0.8), 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = light ? 'rgba(255,255,255,0.84)' : 'rgba(255,255,255,0.62)';
    ctx.lineWidth = kbClamp(sr * 0.09, 1.1, 2.0);
    ctx.beginPath(); ctx.arc(x, y, sr * 0.74, -2.55, -1.15); ctx.stroke();
    ctx.fillStyle = 'rgba(255,255,255,0.88)';
    ctx.beginPath(); ctx.arc(x - sr * 0.38, y - sr * 0.40, Math.max(1.0, sr * 0.08), 0, Math.PI * 2); ctx.fill();
  }
  ctx.strokeStyle = light ? 'rgba(255,255,255,0.94)' : 'rgba(226,236,255,0.48)';
  ctx.lineWidth = kbClamp(sr * 0.082, 1.0, 1.6);
  ctx.beginPath(); ctx.arc(x, y, Math.max(1, sr - 0.55), 0, Math.PI * 2); ctx.stroke();
  ctx.strokeStyle = kbgHexRgba(core, light ? 0.24 : 0.34);
  ctx.lineWidth = 0.9;
  ctx.beginPath(); ctx.arc(x, y, sr + 0.15, 0, Math.PI * 2); ctx.stroke();
  if(nd.glyph && sr >= 9.5){
    kbgDrawMicroGlyph(ctx, nd.glyph, x, y, sr, light ? kbgHexRgba(pal.deep, 0.88) : 'rgba(255,255,255,0.95)');
  }
}

function kbgResolveOverlaps(nodes, padXScale, padYExtra, iters){
  var n = nodes.length, loops = iters || 70, pxs = padXScale || 0.42, pye = padYExtra || 50;
  if(n < 2) return;
  // Flat typed arrays + uniform spatial hash grid turn O(N^2) overlap resolution into ~O(N)
  var xs = new Float64Array(n), ys = new Float64Array(n), rs = new Float64Array(n), lws = new Float64Array(n), pins = new Uint8Array(n);
  var maxR = 22, maxLw = 166;
  for(var i = 0; i < n; i++){
    var nd = nodes[i]; xs[i] = nd.x; ys[i] = nd.y; rs[i] = nd.r; lws[i] = nd.labelW; pins[i] = nd.pinnedLayout ? 1 : 0;
    if(nd.r > maxR) maxR = nd.r; if(nd.labelW > maxLw) maxLw = nd.labelW;
  }
  var cellSz = Math.max(maxR * 2 + 64, maxLw * pxs * 2 + 16), invCell = 1 / cellSz;
  var useGrid = n > 48;
  for(var iter = 0; iter < loops; iter++){
    var moved = false;
    if(!useGrid){
      for(var a = 0; a < n; a++){
        for(var b = a + 1; b < n; b++){
          var dx = xs[b] - xs[a], dy = ys[b] - ys[a];
          var rx = Math.max(rs[a] + rs[b] + 58, (lws[a] + lws[b]) * pxs), ry = rs[a] + rs[b] + pye;
          if(Math.abs(dx) >= rx || Math.abs(dy) >= ry) continue;
          var nx = dx / rx, ny = dy / ry, u2 = nx * nx + ny * ny;
          if(u2 < 1.0){
            moved = true;
            var u = Math.sqrt(u2);
            if(u < 0.001){ var ang = ((a * 73 + b * 197) % 360) * 0.0174533; nx = Math.cos(ang); ny = Math.sin(ang); u = 0.01; }
            var push = (1.04 - u) * 0.52, px = (nx / u) * rx * push, py = (ny / u) * ry * push;
            var wa = pins[a] ? 0 : (pins[b] ? 1 : 0.5), wb = 1 - wa;
            xs[a] -= px * wa; ys[a] -= py * wa; xs[b] += px * wb; ys[b] += py * wb;
          }
        }
      }
    }else{
      var buckets = new Map();
      for(var k = 0; k < n; k++){
        var cx = Math.floor(xs[k] * invCell), cy = Math.floor(ys[k] * invCell);
        var key = cx * 73856093 ^ cy * 19349663;
        var arr = buckets.get(key);
        if(arr) arr.push(k); else buckets.set(key, [k]);
      }
      for(var a2 = 0; a2 < n; a2++){
        var gcx = Math.floor(xs[a2] * invCell), gcy = Math.floor(ys[a2] * invCell);
        for(var ox = -1; ox <= 1; ox++){
          for(var oy = -1; oy <= 1; oy++){
            var list = buckets.get((gcx + ox) * 73856093 ^ (gcy + oy) * 19349663);
            if(!list) continue;
            for(var li = 0; li < list.length; li++){
              var b2 = list[li];
              if(b2 <= a2) continue;
              var dx2 = xs[b2] - xs[a2], dy2 = ys[b2] - ys[a2];
              var rx2 = Math.max(rs[a2] + rs[b2] + 58, (lws[a2] + lws[b2]) * pxs), ry2 = rs[a2] + rs[b2] + pye;
              if(Math.abs(dx2) >= rx2 || Math.abs(dy2) >= ry2) continue;
              var nx2 = dx2 / rx2, ny2 = dy2 / ry2, u22 = nx2 * nx2 + ny2 * ny2;
              if(u22 < 1.0){
                moved = true;
                var u0 = Math.sqrt(u22);
                if(u0 < 0.001){ var ang2 = ((a2 * 73 + b2 * 197) % 360) * 0.0174533; nx2 = Math.cos(ang2); ny2 = Math.sin(ang2); u0 = 0.01; }
                var p2 = (1.04 - u0) * 0.52, px2 = (nx2 / u0) * rx2 * p2, py2 = (ny2 / u0) * ry2 * p2;
                var wa2 = pins[a2] ? 0 : (pins[b2] ? 1 : 0.5), wb2 = 1 - wa2;
                xs[a2] -= px2 * wa2; ys[a2] -= py2 * wa2; xs[b2] += px2 * wb2; ys[b2] += py2 * wb2;
              }
            }
          }
        }
      }
    }
    if(!moved) break;
  }
  for(var m = 0; m < n; m++){ nodes[m].x = xs[m]; nodes[m].y = ys[m]; }
}
function kbgCenterNodes(nodes){
  if(!nodes.length) return;
  var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
  for(var i = 0; i < nodes.length; i++){
    var n = nodes[i];
    if(n.x < minX) minX = n.x; if(n.x > maxX) maxX = n.x;
    if(n.y < minY) minY = n.y; if(n.y > maxY) maxY = n.y;
  }
  var cx = (minX + maxX) / 2, cy = (minY + maxY) / 2;
  for(var j = 0; j < nodes.length; j++){ nodes[j].x -= cx; nodes[j].y -= cy; }
}
function kbgComputeForceLayout(nodes, edges, groups){
  var N = nodes.length, gCount = Math.max(1, groups.length), sectorCenters = {};
  var sectorR = Math.max(175, Math.sqrt(N) * 56);
  groups.forEach(function(g, idx){
    var ang = -Math.PI / 2 + (idx * Math.PI * 2) / gCount;
    // Landscape aspect bias (1.42x wide) so constellations fill widescreen canvases gracefully
    sectorCenters[g.key] = {x: Math.cos(ang) * sectorR * 0.88, y: Math.sin(ang) * sectorR * 0.56, ang: ang};
  });
  var perGroupIdx = {}, idToIdx = {};
  var xs = new Float64Array(N), ys = new Float64Array(N), vxs = new Float64Array(N), vys = new Float64Array(N);
  var rs = new Float64Array(N), lws = new Float64Array(N), degs = new Float64Array(N);
  var secX = new Float64Array(N), secY = new Float64Array(N);
  for(var idx0 = 0; idx0 < N; idx0++) idToIdx[nodes[idx0].id] = idx0;
  nodes.slice().sort(function(a, b){ return (b.importance - a.importance) || (a.id < b.id ? -1 : 1); }).forEach(function(n){
    var i = idToIdx[n.id], sc = sectorCenters[n.groupKey] || {x: 0, y: 0, ang: 0}, k = perGroupIdx[n.groupKey] || 0;
    perGroupIdx[n.groupKey] = k + 1;
    var spread = (Math.PI * 1.45) / gCount;
    var subAng = sc.ang + (((k % 2 === 0 ? 1 : -1) * Math.ceil(k / 2) * 0.38) % Math.max(0.55, spread));
    var dist = n.deg === 0 ? sectorR * 1.08 : (62 + Math.sqrt(k + 0.5) * 80);
    xs[i] = sc.x * 0.48 + Math.cos(subAng) * dist * 1.32 + (kbHashId(n.id + ':x') - 0.5) * 18;
    ys[i] = sc.y * 0.42 + Math.sin(subAng) * dist * 0.84 + (kbHashId(n.id + ':y') - 0.5) * 18;
    rs[i] = n.r; lws[i] = n.labelW; degs[i] = n.deg; secX[i] = sc.x; secY[i] = sc.y;
  });

  var E = edges.length;
  var eFrom = new Int32Array(E), eTo = new Int32Array(E), eRest = new Float64Array(E), eK = new Float64Array(E);
  var eValid = 0;
  for(var ei = 0; ei < E; ei++){
    var e = edges[ei], ai = idToIdx[e.from], bi = idToIdx[e.to];
    if(ai === undefined || bi === undefined) continue;
    eFrom[eValid] = ai; eTo[eValid] = bi;
    eRest[eValid] = (e.kind === 'strong' ? 156 : (e.kind === 'dup' ? 132 : 204)) + rs[ai] + rs[bi];
    eK[eValid] = (e.kind === 'strong' ? 0.040 : (e.kind === 'dup' ? 0.046 : 0.019)) / Math.sqrt(Math.max(1, degs[ai], degs[bi]));
    eValid++;
  }

  var iters = N <= 60 ? 160 : (N <= 140 ? 90 : 58), repBase = 11500 + N * 90;
  var useGridApprox = N > 64, invGrid = 1 / 260;
  for(var it = 0; it < iters; it++){
    var cool = 1 - (it / iters) * 0.84;
    if(!useGridApprox){
      for(var i = 0; i < N; i++){
        var xi = xs[i], yi = ys[i], ri = rs[i], lwi = lws[i];
        for(var j = i + 1; j < N; j++){
          var dx = xs[j] - xi, dy = ys[j] - yi, d2 = dx * dx + dy * dy + 64, d = Math.sqrt(d2);
          var f = repBase / d2, needX = (lwi + lws[j]) * 0.46 + 16, needY = ri + rs[j] + 52;
          if(Math.abs(dx) < needX && Math.abs(dy) < needY) f += 6.0 * (1 - Math.min(1, d / Math.max(needX, needY)));
          var fx = (dx / d) * f, fy = (dy / d) * f;
          vxs[i] -= fx; vys[i] -= fy; vxs[j] += fx; vys[j] += fy;
        }
      }
    }else{
      // Cell-centroid Barnes-Hut approximation: exact near-field + dipole far-field
      var cells = new Map(), cellArr = [];
      for(var ci = 0; ci < N; ci++){
        var gcx = Math.floor(xs[ci] * invGrid), gcy = Math.floor(ys[ci] * invGrid);
        var ck = gcx * 73856093 ^ gcy * 19349663, cell = cells.get(ck);
        if(!cell){ cell = {gx: gcx, gy: gcy, sx: 0, sy: 0, cnt: 0, ids: []}; cells.set(ck, cell); cellArr.push(cell); }
        cell.sx += xs[ci]; cell.sy += ys[ci]; cell.cnt++; cell.ids.push(ci);
      }
      for(var ca = 0; ca < cellArr.length; ca++){
        var c0 = cellArr[ca]; c0.mx = c0.sx / c0.cnt; c0.my = c0.sy / c0.cnt;
      }
      for(var i2 = 0; i2 < N; i2++){
        var x2 = xs[i2], y2 = ys[i2], r2 = rs[i2], lw2 = lws[i2];
        var gx2 = Math.floor(x2 * invGrid), gy2 = Math.floor(y2 * invGrid);
        for(var cb = 0; cb < cellArr.length; cb++){
          var cl = cellArr[cb];
          if(Math.abs(cl.gx - gx2) <= 1 && Math.abs(cl.gy - gy2) <= 1){
            var ids = cl.ids;
            for(var ii = 0; ii < ids.length; ii++){
              var j2 = ids[ii];
              if(j2 <= i2) continue;
              var dx2 = xs[j2] - x2, dy2 = ys[j2] - y2, dd2 = dx2 * dx2 + dy2 * dy2 + 64, d0 = Math.sqrt(dd2);
              var f2 = repBase / dd2, nx2 = (lw2 + lws[j2]) * 0.46 + 16, ny2 = r2 + rs[j2] + 52;
              if(Math.abs(dx2) < nx2 && Math.abs(dy2) < ny2) f2 += 6.0 * (1 - Math.min(1, d0 / Math.max(nx2, ny2)));
              var fx2 = (dx2 / d0) * f2, fy2 = (dy2 / d0) * f2;
              vxs[i2] -= fx2; vys[i2] -= fy2; vxs[j2] += fx2; vys[j2] += fy2;
            }
          }else{
            var cdx = cl.mx - x2, cdy = cl.my - y2, cd2 = cdx * cdx + cdy * cdy + 128, cd = Math.sqrt(cd2);
            var cf = (repBase * cl.cnt) / cd2;
            vxs[i2] -= (cdx / cd) * cf; vys[i2] -= (cdy / cd) * cf;
          }
        }
      }
    }
    for(var g = 0; g < N; g++){
      var grav = degs[g] === 0 ? 0.015 : 0.0048;
      // Anisotropic gravity (softer X, stronger Y) keeps graph balanced for wide landscape viewports
      vxs[g] += (secX[g] - xs[g]) * 0.007 - xs[g] * (grav * 0.55);
      vys[g] += (secY[g] - ys[g]) * 0.007 - ys[g] * (grav * 1.55);
    }
    for(var eIdx = 0; eIdx < eValid; eIdx++){
      var a3 = eFrom[eIdx], b3 = eTo[eIdx], edx = xs[b3] - xs[a3], edy = ys[b3] - ys[a3];
      var ed = Math.sqrt(edx * edx + edy * edy) || 1, frc = (ed - eRest[eIdx]) * eK[eIdx];
      var efx = (edx / ed) * frc, efy = (edy / ed) * frc;
      vxs[a3] += efx; vys[a3] += efy; vxs[b3] -= efx; vys[b3] -= efy;
    }
    var step = 0.48 * cool, cap = 30 * cool + 2, maxDelta = 0;
    for(var m = 0; m < N; m++){
      var dvx = kbClamp(vxs[m] * step, -cap, cap), dvy = kbClamp(vys[m] * step, -cap, cap);
      xs[m] += dvx; ys[m] += dvy; vxs[m] *= 0.52; vys[m] *= 0.52;
      var mv = Math.abs(dvx) + Math.abs(dvy); if(mv > maxDelta) maxDelta = mv;
    }
    if(it > 24 && maxDelta < 0.45) break;
  }
  for(var out = 0; out < N; out++){ nodes[out].x = xs[out]; nodes[out].y = ys[out]; }
  kbgResolveOverlaps(nodes, 0.42, 50, N > 120 ? 36 : 70);
  kbgCenterNodes(nodes);
  return {clusters: [], rings: []};
}
function kbgComputeClusterLayout(nodes, edges, groups){
  var byG = {};
  nodes.forEach(function(n){ (byG[n.groupKey] = byG[n.groupKey] || []).push(n); });
  var active = groups.filter(function(g){ return byG[g.key] && byG[g.key].length; });
  var gCount = active.length, cols = gCount <= 4 ? gCount : (gCount <= 6 ? 3 : Math.ceil(Math.sqrt(gCount)));
  var rows = Math.ceil(gCount / Math.max(1, cols)), maxR = 115, islandMeta = [];
  var radii = active.map(function(g){
    var c = byG[g.key].length;
    var r = c === 1 ? 88 : (c <= 4 ? 132 : (108 + Math.sqrt(c) * 56));
    if(r > maxR) maxR = r;
    return r;
  });
  var cellW = maxR * 2 + 70, cellH = maxR * 2 + 64;
  active.forEach(function(g, gi){
    var col = gi % cols, row = Math.floor(gi / cols), inRow = Math.min(cols, gCount - row * cols);
    var cx = (col - (cols - 1) / 2) * cellW + ((cols - inRow) * cellW) / 2;
    var cy = (row - (rows - 1) / 2) * cellH;
    var list = byG[g.key].slice().sort(function(a, b){ return b.importance - a.importance; }), R = radii[gi];
    if(list.length === 1){ list[0].x = cx; list[0].y = cy + 6; }
    else if(list.length <= 7){
      var hasC = list.length >= 5, sIdx = hasC ? 1 : 0, rCnt = list.length - sIdx;
      var ringR = Math.min(R * 0.64, 72 + list.length * 14);
      if(hasC){ list[0].x = cx; list[0].y = cy + 4; }
      for(var i = sIdx; i < list.length; i++){
        var a = -Math.PI / 2 + ((i - sIdx) * Math.PI * 2) / rCnt;
        list[i].x = cx + Math.cos(a) * ringR; list[i].y = cy + 6 + Math.sin(a) * ringR * 0.86;
      }
    }else{
      for(var j = 0; j < list.length; j++){
        var rr = R * 0.78 * Math.sqrt((j + 0.5) / list.length), aa = j * 2.399963229728653;
        list[j].x = cx + Math.cos(aa) * rr; list[j].y = cy + 8 + Math.sin(aa) * rr * 0.88;
      }
    }
    islandMeta.push({key: g.key, label: g.label, pal: g.pal, cx: cx, cy: cy, radius: R + 16, count: list.length});
  });
  kbgResolveOverlaps(nodes, 0.38, 46, 55);
  islandMeta.forEach(function(im){
    var list = byG[im.key] || [];
    if(!list.length) return;
    var sx = 0, sy = 0, mr = 68;
    list.forEach(function(n){ sx += n.x; sy += n.y; });
    im.cx = sx / list.length; im.cy = sy / list.length;
    list.forEach(function(n){ var d = Math.hypot(n.x - im.cx, n.y - im.cy) + n.r + 38; if(d > mr) mr = d; });
    im.radius = mr;
  });
  if(nodes.length){
    var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    for(var ni = 0; ni < nodes.length; ni++){
      var nd = nodes[ni];
      if(nd.x < minX) minX = nd.x; if(nd.x > maxX) maxX = nd.x;
      if(nd.y < minY) minY = nd.y; if(nd.y > maxY) maxY = nd.y;
    }
    var ocx = (minX + maxX) / 2, ocy = (minY + maxY) / 2;
    for(var nj = 0; nj < nodes.length; nj++){ nodes[nj].x -= ocx; nodes[nj].y -= ocy; }
    islandMeta.forEach(function(im){ im.cx -= ocx; im.cy -= ocy; });
  }
  return {clusters: islandMeta, rings: []};
}
function kbgComputeRadialLayout(nodes, edges, adjMap){
  var N = nodes.length, sorted = nodes.slice().sort(function(a, b){ return (b.importance - a.importance) || (a.id < b.id ? -1 : 1); });
  var rings = N <= 6 ? [sorted] : (N <= 22 ? [sorted.slice(0, Math.max(1, Math.min(5, Math.round(N * 0.22)))), sorted.slice(Math.max(1, Math.min(5, Math.round(N * 0.22))))] : (function(){
    var r1 = Math.max(3, Math.min(7, Math.round(N * 0.14))), r2 = Math.max(6, Math.round(N * 0.36));
    return [sorted.slice(0, r1), sorted.slice(r1, r1 + r2), sorted.slice(r1 + r2)];
  })());
  var ringRadii = [], angById = {};
  rings.forEach(function(ring, rIdx){
    if(!ring.length) return;
    var rad = (rIdx === 0 && ring.length === 1) ? 0 : Math.max(rIdx === 0 ? 120 : (ringRadii[ringRadii.length - 1] + 162), (ring.length * 142) / (Math.PI * 2));
    if(rad > 0) ringRadii.push(rad);
    if(rIdx > 0){
      ring.sort(function(a, b){
        function avgA(nd){
          var nbs = adjMap[nd.id] || [], sx = 0, sy = 0, cnt = 0;
          for(var i = 0; i < nbs.length; i++){ var an = angById[nbs[i].id]; if(an !== undefined){ sx += Math.cos(an); sy += Math.sin(an); cnt++; } }
          return cnt ? Math.atan2(sy, sx) : (kbHashId(nd.id) * Math.PI * 2 - Math.PI);
        }
        return avgA(a) - avgA(b);
      });
    }
    for(var i = 0; i < ring.length; i++){
      var a = -Math.PI / 2 + (i * Math.PI * 2) / ring.length + (rIdx % 2 ? Math.PI / Math.max(2, ring.length) : 0);
      angById[ring[i].id] = a; ring[i].x = Math.cos(a) * rad * 1.24; ring[i].y = Math.sin(a) * rad * 0.78;
    }
  });
  kbgResolveOverlaps(nodes, 0.38, 46, 50);
  kbgCenterNodes(nodes);
  return {clusters: [], rings: ringRadii};
}

// Exposed pure layout helper for automated geometry/perf verification
window.kbGraphLayoutCompute = function(rawNodes, rawEdges, modeName){
  var deg = {}, adj = {}, idSet = {}, edges = [];
  (rawNodes || []).forEach(function(n){ idSet[n.id] = true; deg[n.id] = 0; adj[n.id] = []; });
  (rawEdges || []).forEach(function(e){
    if(!idSet[e.from] || !idSet[e.to] || e.from === e.to) return;
    var rel = e.rel || e.kind || 'shares_file';
    var kind = (rel === 'supersedes' || rel === 'link') ? 'strong' : (rel === 'possible_dup' ? 'dup' : 'soft');
    var obj = {from: e.from, to: e.to, rel: rel, kind: kind};
    edges.push(obj); deg[e.from]++; deg[e.to]++;
    adj[e.from].push({id: e.to, edge: obj}); adj[e.to].push({id: e.from, edge: obj});
  });
  var gMap = {}, groups = [];
  var nodes = (rawNodes || []).map(function(n){
    var gk = n.folder || n.category || 'episode';
    if(!gMap[gk]){ gMap[gk] = {key: gk, label: gk, pal: KBG_CAT_PALETTE[gk] || KBG_CAT_PALETTE.episode, count: 0}; groups.push(gMap[gk]); }
    gMap[gk].count++;
    var parsed = kbgParseTitle(n.title), d = deg[n.id] || 0, hits = Number(n.hitCount || 0);
    var isEp = gk === 'episode';
    var r = isEp ? kbClamp(8.5 + Math.sqrt(d) * 1.6, 8.5, 13.5) : kbClamp(10.5 + Math.sqrt(d) * 2.55 + Math.sqrt(hits) * 1.15 + (n.pinned ? 2.4 : 0), 10.5, 21.5);
    var shortLbl = kbgTruncVisual(parsed.clean || n.title || '', 17);
    return {id: n.id, groupKey: gk, deg: d, r: r, labelW: kbClamp(kbgVisualUnits(shortLbl) * 6.8 + 24, 66, 166),
      importance: (n.pinned ? 14 : 0) + d * 3.2 + Math.min(20, hits * 1.4) + (isEp ? -5 : 4),
      cleanTitle: parsed.clean, subBadge: parsed.subBadge, x: 0, y: 0, vx: 0, vy: 0};
  });
  var ex = modeName === 'cluster' ? kbgComputeClusterLayout(nodes, edges, groups)
    : (modeName === 'radial' ? kbgComputeRadialLayout(nodes, edges, adj) : kbgComputeForceLayout(nodes, edges, groups));
  return {nodes: nodes, edges: edges, extras: ex};
};

function kbgEdgeCurveGeom(pa, pb, srA, srB, curveBias){
  var dx = pb.x - pa.x, dy = pb.y - pa.y, dist = Math.hypot(dx, dy);
  if(dist < 6 || dist <= srA + srB) return null;
  var bend = Math.min(32, dist * 0.14) * curveBias;
  var mx = (pa.x + pb.x) / 2 - (dy / dist) * bend;
  var my = (pa.y + pb.y) / 2 + (dx / dist) * bend;
  var aA = Math.atan2(my - pa.y, mx - pa.x), aB = Math.atan2(my - pb.y, mx - pb.x);
  var x1 = pa.x + Math.cos(aA) * srA, y1 = pa.y + Math.sin(aA) * srA;
  var x2 = pb.x + Math.cos(aB) * srB, y2 = pb.y + Math.sin(aB) * srB;
  return {x1: x1, y1: y1, mx: mx, my: my, x2: x2, y2: y2, midX: 0.25 * x1 + 0.5 * mx + 0.25 * x2, midY: 0.25 * y1 + 0.5 * my + 0.25 * y2};
}
function kbgDrawArrow(ctx, x2, y2, mx, my, len, color){
  var ang = Math.atan2(y2 - my, x2 - mx);
  ctx.setLineDash([]); ctx.fillStyle = color;
  ctx.beginPath(); ctx.moveTo(x2, y2);
  ctx.lineTo(x2 - Math.cos(ang - 0.44) * len, y2 - Math.sin(ang - 0.44) * len);
  ctx.lineTo(x2 - Math.cos(ang + 0.44) * len, y2 - Math.sin(ang + 0.44) * len);
  ctx.closePath(); ctx.fill();
}

window.kbMountKnowledgeGraph = function(container, cfg){
  if(!container) return null;
  var opts = cfg || {}, tr = typeof opts.t === 'function' ? opts.t : kbT, mode = opts.mode || 'kb';
  var rawNodes = Array.isArray(opts.nodes) ? opts.nodes : [], rawEdges = Array.isArray(opts.edges) ? opts.edges : [];
  var stateKey = String(opts.stateKey || (mode + ':default'));
  if(!rawNodes.length){
    container.innerHTML = '<div class="empty">' + kbEsc(tr('暂无知识图谱节点', 'No graph nodes yet')) + '</div>';
    return null;
  }

  var degMap = {}, adjMap = {}, edges = [], nodeIdSet = {}, pairCounts = {};
  rawNodes.forEach(function(n){ nodeIdSet[n.id] = true; degMap[n.id] = 0; adjMap[n.id] = []; });
  rawEdges.forEach(function(e){
    if(!nodeIdSet[e.from] || !nodeIdSet[e.to] || e.from === e.to) return;
    var rel = e.rel || e.kind || 'shares_file';
    var kind = (rel === 'supersedes' || rel === 'link') ? 'strong' : (rel === 'possible_dup' ? 'dup' : 'soft');
    var pk = e.from < e.to ? (e.from + '|' + e.to) : (e.to + '|' + e.from);
    var pIdx = pairCounts[pk] || 0; pairCounts[pk] = pIdx + 1;
    var baseSign = kbHashId(pk) > 0.5 ? 1 : -1;
    var curveBias = pIdx === 0 ? baseSign : ((pIdx % 2 === 1 ? -baseSign : baseSign) * (1 + Math.floor(pIdx / 2) * 0.75));
    var edgeObj = {from: e.from, to: e.to, rel: rel, kind: kind, weight: Number(e.weight || 1), bias: curveBias};
    edges.push(edgeObj); degMap[e.from]++; degMap[e.to]++;
    adjMap[e.from].push({id: e.to, edge: edgeObj}); adjMap[e.to].push({id: e.from, edge: edgeObj});
  });

  var groupOrder = [], groupMap = {};
  rawNodes.forEach(function(n){
    var gk = mode === 'wiki' ? (n.folder || '核心设计') : (n.category || 'episode');
    if(!groupMap[gk]){
      var pal = mode === 'wiki' ? KBG_WIKI_PALETTES[groupOrder.length % KBG_WIKI_PALETTES.length] : (KBG_CAT_PALETTE[gk] || KBG_CAT_PALETTE.episode);
      groupMap[gk] = {key: gk, label: mode === 'wiki' ? gk : kbCatLabel(gk), pal: pal, count: 0};
      groupOrder.push(groupMap[gk]);
    }
    groupMap[gk].count++;
  });
  if(mode === 'kb'){
    var cRank = {architecture_rule: 0, backtest_workflow: 1, hotspot: 2, pitfall_fix: 3, user_habit: 4, episode: 5};
    groupOrder.sort(function(a, b){ return (cRank[a.key] != null ? cRank[a.key] : 9) - (cRank[b.key] != null ? cRank[b.key] : 9); });
  }

  var hasEpisodes = mode === 'kb' && rawNodes.some(function(n){ return n.category === 'episode'; });
  var nodeById = {};
  var nodes = rawNodes.map(function(n){
    var gk = mode === 'wiki' ? (n.folder || '核心设计') : (n.category || 'episode'), grp = groupMap[gk];
    var parsed = kbgParseTitle(n.title), deg = degMap[n.id] || 0, hits = Number(n.hitCount || 0), pinned = !!n.pinned;
    var isEp = (mode === 'kb' && gk === 'episode');
    var r = isEp ? kbClamp(8.5 + Math.sqrt(deg) * 1.6, 8.5, 13.5) : kbClamp(10.5 + Math.sqrt(deg) * 2.55 + Math.sqrt(hits) * 1.15 + (pinned ? 2.4 : 0), 10.5, 21.5);
    var shortLbl = kbgTruncVisual(parsed.clean || n.title || '', 17);
    var obj = {
      id: n.id, raw: n, title: n.title || '', cleanTitle: parsed.clean || n.title || '',
      subBadge: parsed.subBadge || (mode === 'wiki' ? (n.format === 'html' ? 'HTML 图解' : 'Markdown') : ''),
      isWiki: parsed.isWiki || mode === 'wiki', summary: n.summary || '', tags: Array.isArray(n.tags) ? n.tags : [],
      fileRefsCount: Number(n.fileRefsCount || 0), groupKey: gk, groupLabel: grp.label, pal: grp.pal,
      glyph: (mode === 'wiki' && n.format === 'html') ? 'html' : grp.pal.glyph,
      freshness: n.freshness || 'fresh', status: n.status || 'active', pinned: pinned, hitCount: hits,
      isEpisode: isEp, deg: deg, r: r, isHub: (!isEp && (pinned || deg >= 4 || hits >= 5)),
      importance: (pinned ? 14 : 0) + deg * 3.2 + Math.min(20, hits * 1.4) + (isEp ? -5 : 4) + (n.format === 'html' ? 3 : 0),
      shortLbl: shortLbl, labelW: kbClamp(kbgVisualUnits(shortLbl) * 6.8 + 24, 66, 166),
      x: 0, y: 0, sx: 0, sy: 0, tx: 0, ty: 0, vx: 0, vy: 0, pinnedLayout: false
    };
    nodeById[obj.id] = obj;
    return obj;
  });
  for(var ei0 = 0; ei0 < edges.length; ei0++){
    edges[ei0].a = nodeById[edges[ei0].from];
    edges[ei0].b = nodeById[edges[ei0].to];
  }

  var saved = KBG_CAM_CACHE[stateKey] || {};
  var layoutMode = saved.layoutMode || 'force', hideEpisodes = !!saved.hideEpisodes;
  var sig = stateKey + '|' + nodes.map(function(n){ return n.id; }).sort().join(',') + '|' + edges.length;
  var layoutExtras = {clusters: [], rings: []}, morphT = 1, morphStart = 0;

  function applyLayout(modeName, animate){
    layoutMode = modeName;
    (KBG_CAM_CACHE[stateKey] = KBG_CAM_CACHE[stateKey] || {}).layoutMode = layoutMode;
    var cacheKey = sig + '|' + modeName, cached = KBG_LAYOUT_CACHE[cacheKey];
    nodes.forEach(function(n){ n.sx = n.x; n.sy = n.y; n.pinnedLayout = false; });
    if(cached && !animate){
      nodes.forEach(function(n){ var p = cached.pos[n.id]; if(p){ n.x = n.tx = p.x; n.y = n.ty = p.y; } });
      layoutExtras = cached.extras || {clusters: [], rings: []}; morphT = 1; return;
    }
    var extras = modeName === 'cluster' ? kbgComputeClusterLayout(nodes, edges, groupOrder)
      : (modeName === 'radial' ? kbgComputeRadialLayout(nodes, edges, adjMap) : kbgComputeForceLayout(nodes, edges, groupOrder));
    var snap = {};
    nodes.forEach(function(n){ snap[n.id] = {x: n.x, y: n.y}; n.tx = n.x; n.ty = n.y; });
    KBG_LAYOUT_CACHE[cacheKey] = {pos: snap, extras: extras}; layoutExtras = extras;
    if(animate && kbgPerfTier() !== 'eco'){ nodes.forEach(function(n){ n.x = n.sx; n.y = n.sy; }); morphT = 0; morphStart = performance.now(); }
    else morphT = 1;
  }

  var chipsHtml = groupOrder.map(function(g){
    var col = kbgIsLight() ? g.pal.light : g.pal.dark;
    return '<button type="button" class="kbg-chip" data-kbg-group="' + kbEsc(g.key) + '" style="--kbg-c:' + col + '" title="' + kbEsc(tr('点击高亮/筛选：', 'Filter: ') + g.label) + '"><i class="kbg-chip-gem"></i><span>' + kbEsc(g.label) + '</span><span class="kbg-chip-cnt">' + g.count + '</span></button>';
  }).join('');
  var edgeKeyHtml = mode === 'wiki'
    ? '<div class="kbg-edge-key"><span><i class="kbg-edge-line"></i>' + kbEsc(tr('双链引用', 'Wikilink')) + '</span><span><i class="kbg-edge-line dashed"></i>' + kbEsc(tr('共享文件', 'Shared file')) + '</span></div>'
    : '<div class="kbg-edge-key"><span><i class="kbg-edge-line"></i>' + kbEsc(tr('演进替代', 'Supersedes')) + '</span><span><i class="kbg-edge-line dashed"></i>' + kbEsc(tr('共享文件', 'Shared file')) + '</span><span><i class="kbg-edge-line dotted"></i>' + kbEsc(tr('疑似重复', 'Possible dup')) + '</span></div>';

  container.innerHTML =
    '<div class="kbg-stage" tabindex="0" role="application" aria-label="' + kbEsc(tr('知识关系图谱画布', 'Knowledge Graph Canvas')) + '">' +
      '<canvas class="kbg-canvas"></canvas>' +
      '<div class="kbg-hud kbg-hud-tl">' +
        '<div class="kbg-search-box"><svg class="kbg-search-ico" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="8" cy="8" r="5.2"/><path d="M12.2 12.2L15.8 15.8"/></svg>' +
          '<input type="text" class="kbg-search-input" placeholder="' + kbEsc(tr('搜索定位节点…', 'Find node…')) + '" aria-label="' + kbEsc(tr('搜索图谱节点', 'Search graph nodes')) + '">' +
          '<button type="button" class="kbg-search-clear" title="' + kbEsc(tr('清除', 'Clear')) + '" aria-label="' + kbEsc(tr('清除', 'Clear')) + '">' + (window.uiIcon ? window.uiIcon('close') : '') + '</button></div>' +
        '<span class="kbg-stat-sep"></span><span class="kbg-stat"><i class="kbg-stat-dot"></i><span data-kbg-stat></span></span>' +
      '</div>' +
      '<div class="kbg-hud kbg-hud-tr">' +
        '<button type="button" class="kbg-btn' + (layoutMode === 'force' ? ' active' : '') + '" data-kbg-layout="force" title="' + kbEsc(tr('星图力导布局', 'Constellation Force')) + '"><svg viewBox="0 0 18 18"><circle cx="9" cy="9" r="2.2"/><circle cx="3.8" cy="5.5" r="1.4"/><circle cx="14.4" cy="5.8" r="1.4"/><circle cx="5.2" cy="14" r="1.4"/><circle cx="13.8" cy="13.5" r="1.4"/><path d="M7.2 7.8L5 6.3M10.9 7.9L13.1 6.5M7.6 10.6L6 12.8M10.8 10.4L12.7 12.4"/></svg><span>' + kbEsc(tr('星图', 'Constellation')) + '</span></button>' +
        '<button type="button" class="kbg-btn' + (layoutMode === 'cluster' ? ' active' : '') + '" data-kbg-layout="cluster" title="' + kbEsc(tr('按分类分组轨道', 'Cluster Islands')) + '"><svg viewBox="0 0 18 18"><circle cx="6" cy="6.2" r="3"/><circle cx="12.5" cy="6.8" r="2.5"/><circle cx="9.2" cy="12.8" r="2.7"/></svg><span>' + kbEsc(tr('分组', 'Cluster')) + '</span></button>' +
        '<button type="button" class="kbg-btn' + (layoutMode === 'radial' ? ' active' : '') + '" data-kbg-layout="radial" title="' + kbEsc(tr('星环中心层级', 'Concentric Radial')) + '"><svg viewBox="0 0 18 18"><circle cx="9" cy="9" r="2"/><circle cx="9" cy="9" r="5" stroke-dasharray="2.2 2"/><circle cx="9" cy="9" r="7.5" stroke-opacity=".55"/></svg><span>' + kbEsc(tr('星环', 'Radial')) + '</span></button>' +
        (hasEpisodes ? ('<span class="kbg-div"></span><button type="button" class="kbg-btn' + (hideEpisodes ? ' active' : '') + '" data-kbg-act="toggle-ep" title="' + kbEsc(tr('显示或隐藏对话归档节点', 'Toggle Episode Nodes')) + '">' + kbEsc(hideEpisodes ? tr('仅核心', 'Core Only') : tr('含归档', '+Episodes')) + '</button>') : '') +
        '<span class="kbg-div"></span><button type="button" class="kbg-btn" data-kbg-act="fullscreen" title="' + kbEsc(tr('全屏沉浸查看 (Esc 退出)', 'Toggle Fullscreen (Esc)')) + '"><svg viewBox="0 0 18 18"><path d="M3.5 7V3.5H7M11 3.5h3.5V7M14.5 11v3.5H11M7 14.5H3.5V11"/></svg></button>' +
      '</div>' +
      '<div class="kbg-hud kbg-hud-bl">' + chipsHtml + edgeKeyHtml + '</div>' +
      '<div class="kbg-hud kbg-hud-br">' +
        '<button type="button" class="kbg-btn" data-kbg-act="zoom-out" title="' + kbEsc(tr('缩小 (-)', 'Zoom Out')) + '">−</button>' +
        '<button type="button" class="kbg-btn mono" data-kbg-act="fit" data-kbg-zoom-lbl title="' + kbEsc(tr('点击适配全图 (0)', 'Fit to View')) + '">100%</button>' +
        '<button type="button" class="kbg-btn" data-kbg-act="zoom-in" title="' + kbEsc(tr('放大 (+)', 'Zoom In')) + '">+</button>' +
        '<span class="kbg-div"></span><button type="button" class="kbg-btn" data-kbg-act="fit">' + kbEsc(tr('适配', 'Fit')) + '</button>' +
        '<button type="button" class="kbg-btn" data-kbg-act="relayout">' + kbEsc(tr('重排', 'Relayout')) + '</button>' +
      '</div><div class="kbg-tooltip"></div></div>';

  var stage = container.querySelector('.kbg-stage'), canvas = container.querySelector('.kbg-canvas');
  var ctx = canvas.getContext('2d', {alpha: true}), tipEl = container.querySelector('.kbg-tooltip');
  var zoomLblEl = container.querySelector('[data-kbg-zoom-lbl]'), statEl = container.querySelector('[data-kbg-stat]');
  var searchInput = container.querySelector('.kbg-search-input'), searchClear = container.querySelector('.kbg-search-clear');

  var width = 900, height = 540, dpr = Math.min(window.devicePixelRatio || 1, 3), scaleX = dpr, scaleY = dpr;
  var hasRealSize = false, userMovedCam = false;
  var cam = {x: 0, y: 0, k: 1}, targetCam = {x: 0, y: 0, k: 1}, panVel = {x: 0, y: 0};
  var hoverNode = null, hoverNeighbors = null, hoverEdges = null, hoverMix = 0;
  var activeGroup = '', searchQuery = '', searchMatches = null, hitLabels = [];
  var spriteCache = {}, textWidthCache = {}, dotTileCache = {}, cachedTheme = kbgIsLight(), cachedPerf = kbgPerfTier();
  var rafId = 0, lastFrameTs = 0, destroyed = false, dragState = null;
  var pointers = new Map(), pinchStartDist = 0, pinchStartK = 1, lastPointer = {x: 0, y: 0};
  var tipW = 240, tipH = 96;
  var SANS = '-apple-system,BlinkMacSystemFont,"Inter","Segoe UI","PingFang SC","Microsoft YaHei",sans-serif';

  function invalidateSprites(){
    spriteCache = {}; textWidthCache = {}; dotTileCache = {}; cachedTheme = kbgIsLight(); cachedPerf = kbgPerfTier();
    stage.querySelectorAll('.kbg-chip[data-kbg-group]').forEach(function(ch){
      var g = groupMap[ch.getAttribute('data-kbg-group')];
      if(g) ch.style.setProperty('--kbg-c', cachedTheme ? g.pal.light : g.pal.dark);
    });
  }
  function getSprite(node){
    var key = node.groupKey + ':' + (node.isHub ? 'h' : 'n') + ':' + (cachedTheme ? 'L' : 'D') + ':' + (cachedPerf === 'eco' ? 'E' : 'F');
    return (key in spriteCache) ? spriteCache[key] : (spriteCache[key] = kbgBuildAuraSprite(node.pal, cachedTheme, node.isHub, cachedPerf === 'eco', dpr));
  }
  function getDotPattern(isMajor, light){
    if(typeof DOMMatrix !== 'function') return null;
    var key = (isMajor ? 'M' : 'm') + ':' + (light ? 'L' : 'D');
    if(dotTileCache[key] !== undefined) return dotTileCache[key];
    var sz = 64, tc = document.createElement('canvas');
    tc.width = sz; tc.height = sz;
    var tctx = tc.getContext('2d');
    tctx.fillStyle = isMajor ? (light ? 'rgba(99,102,241,0.22)' : 'rgba(148,163,184,0.34)') : (light ? 'rgba(148,163,184,1)' : 'rgba(100,116,139,1)');
    var rr = isMajor ? 2.1 : 1.7;
    tctx.beginPath(); tctx.arc(sz / 2, sz / 2, rr * 0.65, 0, Math.PI * 2); tctx.fill();
    var pat = ctx.createPattern(tc, 'repeat');
    dotTileCache[key] = (pat && typeof pat.setTransform === 'function') ? {pat: pat, sz: sz} : null;
    return dotTileCache[key];
  }
  function measureTextCached(text, font){
    var key = font + '|' + text, w = textWidthCache[key];
    if(w === undefined){ ctx.font = font; w = ctx.measureText(text).width; textWidthCache[key] = w; }
    return w;
  }
  function isNodeVisible(n){ return !(hideEpisodes && n.isEpisode); }
  function isNodeHighlighted(n){
    if(hoverNode) return !!(hoverNeighbors && hoverNeighbors[n.id]);
    if(searchMatches) return !!searchMatches[n.id];
    if(activeGroup) return n.groupKey === activeGroup;
    return true;
  }
  function updateStat(){
    var vn = 0, ve = 0, vSet = {};
    nodes.forEach(function(n){ if(isNodeVisible(n)){ vn++; vSet[n.id] = true; } });
    edges.forEach(function(e){ if(vSet[e.from] && vSet[e.to]) ve++; });
    if(statEl){
      var mTxt = (searchMatches && searchQuery) ? (' · ' + Object.keys(searchMatches).length + ' ' + tr('命中', 'hit')) : '';
      statEl.textContent = vn + ' ' + tr('节点', 'nodes') + ' · ' + ve + ' ' + tr('关系', 'edges') + mTxt + (opts.truncated ? ' (300+)' : '');
    }
  }
  function worldToScreen(wx, wy){ return {x: wx * cam.k + cam.x, y: wy * cam.k + cam.y}; }

  function fitToNodes(subset, instant){
    var list = (subset && subset.length) ? subset : nodes.filter(isNodeVisible);
    if(!list.length) return;
    if(!subset || !subset.length) userMovedCam = false;
    var minX = Infinity, maxX = -Infinity, minY = Infinity, maxY = -Infinity;
    list.forEach(function(n){
      var nx = morphT < 1 ? n.tx : n.x, ny = morphT < 1 ? n.ty : n.y;
      var px = Math.max(n.r + 24, n.labelW * 0.56), pyTop = n.r + 18, pyBot = n.r + 36;
      if(nx - px < minX) minX = nx - px; if(nx + px > maxX) maxX = nx + px;
      if(ny - pyTop < minY) minY = ny - pyTop; if(ny + pyBot > maxY) maxY = ny + pyBot;
    });
    if(layoutMode === 'cluster' && (!subset || !subset.length)){
      layoutExtras.clusters.forEach(function(im){
        minX = Math.min(minX, im.cx - im.radius); maxX = Math.max(maxX, im.cx + im.radius);
        minY = Math.min(minY, im.cy - im.radius - 18); maxY = Math.max(maxY, im.cy + im.radius);
      });
    }
    var bw = Math.max(140, maxX - minX), bh = Math.max(120, maxY - minY);
    var hudTl = stage.querySelector('.kbg-hud-tl'), hudBl = stage.querySelector('.kbg-hud-bl');
    var padX = 52;
    var padT = Math.max(60, (hudTl ? hudTl.offsetHeight : 34) + 24);
    var padB = Math.max(64, (hudBl ? hudBl.offsetHeight : 34) + 28);
    var avW = Math.max(180, width - padX * 2), avH = Math.max(160, height - padT - padB);
    var k = kbClamp(Math.min(avW / bw, avH / bh), 0.18, (subset && subset.length <= 3) ? 1.52 : 1.28);
    targetCam.k = k; targetCam.x = padX + avW / 2 - ((minX + maxX) / 2) * k; targetCam.y = padT + avH / 2 - ((minY + maxY) / 2) * k;
    panVel.x = 0; panVel.y = 0;
    if(instant || cachedPerf === 'eco'){ cam.x = targetCam.x; cam.y = targetCam.y; cam.k = targetCam.k; }
    scheduleDraw();
  }
  function zoomAt(sx, sy, factor, instant){
    userMovedCam = true;
    var k2 = kbClamp(targetCam.k * factor, 0.16, 5.2);
    var wx = (sx - targetCam.x) / targetCam.k, wy = (sy - targetCam.y) / targetCam.k;
    targetCam.k = k2; targetCam.x = sx - wx * k2; targetCam.y = sy - wy * k2;
    panVel.x = 0; panVel.y = 0;
    if(instant || cachedPerf === 'eco'){ cam.x = targetCam.x; cam.y = targetCam.y; cam.k = targetCam.k; }
    scheduleDraw();
  }

  function positionTooltip(){
    if(tipEl.style.display === 'none') return;
    var px = lastPointer.x + 16, py = lastPointer.y + 14;
    if(px + tipW > width - 12) px = lastPointer.x - tipW - 14;
    if(py + tipH > height - 12) py = lastPointer.y - tipH - 14;
    var cx = Math.round(kbClamp(px, 10, Math.max(10, width - tipW - 10)));
    var cy = Math.round(kbClamp(py, 10, Math.max(10, height - tipH - 10)));
    tipEl.style.transform = 'translate3d(' + cx + 'px,' + cy + 'px,0)';
  }
  function updateTooltip(node){
    if(!node || dragState){ tipEl.style.display = 'none'; return; }
    var col = cachedTheme ? node.pal.light : node.pal.dark, frCls = node.freshness || 'fresh';
    var frTxt = ({fresh: tr('现行', 'Fresh'), aging: tr('待核验', 'Aging'), stale: tr('已过时', 'Stale'), deprecated: tr('已废弃', 'Deprecated')})[frCls] || frCls;
    var badges = '<span class="kbg-tip-cat" style="--kbg-c:' + col + '">' + kbEsc(node.groupLabel) + '</span>' +
      (node.subBadge ? '<span class="kbg-tip-tag">' + kbEsc(node.subBadge) + '</span>' : '') +
      '<span class="kbg-tip-tag ' + kbEsc(frCls) + '">' + kbEsc(frTxt) + '</span>' +
      (node.pinned ? '<span class="kbg-tip-tag pin">PIN</span>' : '');
    var meta = [node.deg + ' ' + tr('条关联', 'links')];
    if(node.hitCount > 0) meta.push(node.hitCount + ' ' + tr('命中', 'hits'));
    if(node.fileRefsCount > 0) meta.push(node.fileRefsCount + ' ' + tr('文件引用', 'files'));
    var hint = mode === 'wiki' ? tr('单击打开 · 拖拽固定', 'Click to read · Drag') : tr('单击打开 · 拖拽固定', 'Click · Drag to pin');
    tipEl.style.setProperty('--kbg-c', col);
    tipEl.innerHTML = '<div class="kbg-tip-head">' + badges + '</div><div class="kbg-tip-title">' + kbEsc(node.cleanTitle) + '</div>' +
      (node.summary ? '<div class="kbg-tip-sum">' + kbEsc(node.summary) + '</div>' : '') +
      '<div class="kbg-tip-foot"><span>' + kbEsc(meta.join(' · ')) + '</span><span>' + kbEsc(hint) + '</span></div>';
    tipEl.style.display = 'block';
    tipW = tipEl.offsetWidth || 240;
    tipH = tipEl.offsetHeight || 96;
    positionTooltip();
  }
  function setHover(node){
    if(hoverNode === node) return;
    hoverNode = node;
    if(node){
      hoverNeighbors = {}; hoverEdges = {}; hoverNeighbors[node.id] = true;
      (adjMap[node.id] || []).forEach(function(it){
        hoverNeighbors[it.id] = true;
        hoverEdges[it.edge.from + '->' + it.edge.to + ':' + it.edge.rel] = true;
      });
      stage.classList.add('is-hovering'); updateTooltip(node);
    }else{
      hoverNeighbors = null; hoverEdges = null;
      stage.classList.remove('is-hovering'); tipEl.style.display = 'none';
    }
    scheduleDraw();
  }
  function hitTest(sx, sy){
    var best = null, bestD2 = Infinity;
    for(var i = nodes.length - 1; i >= 0; i--){
      var n = nodes[i];
      if(!isNodeVisible(n)) continue;
      var p = worldToScreen(n.x, n.y), hitR = Math.max(14, n.r * cam.k + 6);
      var d2 = (sx - p.x) * (sx - p.x) + (sy - p.y) * (sy - p.y);
      if(d2 <= hitR * hitR && d2 < bestD2){ bestD2 = d2; best = n; }
    }
    if(best) return best;
    for(var j = hitLabels.length - 1; j >= 0; j--){
      var lb = hitLabels[j];
      if(sx >= lb.x && sx <= lb.x + lb.w && sy >= lb.y && sy <= lb.y + lb.h) return lb.node;
    }
    return null;
  }

  function drawInfiniteDotGrid(){
    var logK = -Math.log2(Math.max(0.05, cam.k)), oct = Math.floor(logK), frac = logK - oct;
    var pxMinor = 28 * Math.pow(2, oct) * cam.k, pxMajor = pxMinor * 2, light = cachedTheme;
    var minorAlpha = (1 - frac) * (light ? 0.42 : 0.48);
    var pMin = (minorAlpha > 0.04 && pxMinor >= 14) ? getDotPattern(false, light) : null;
    var pMaj = pxMajor >= 18 ? getDotPattern(true, light) : null;
    if(pMin || pMaj){
      ctx.save();
      if(pMin){
        var ox0 = ((cam.x % pxMinor) + pxMinor) % pxMinor, oy0 = ((cam.y % pxMinor) + pxMinor) % pxMinor;
        pMin.pat.setTransform(new DOMMatrix().translate(ox0 - pxMinor / 2, oy0 - pxMinor / 2).scale(pxMinor / pMin.sz));
        ctx.globalAlpha = minorAlpha; ctx.fillStyle = pMin.pat; ctx.fillRect(0, 0, width, height);
      }
      if(pMaj){
        var mx0 = ((cam.x % pxMajor) + pxMajor) % pxMajor, my0 = ((cam.y % pxMajor) + pxMajor) % pxMajor;
        pMaj.pat.setTransform(new DOMMatrix().translate(mx0 - pxMajor / 2, my0 - pxMajor / 2).scale(pxMajor / pMaj.sz));
        ctx.globalAlpha = 1; ctx.fillStyle = pMaj.pat; ctx.fillRect(0, 0, width, height);
      }
      ctx.restore();
      return;
    }
    if(minorAlpha > 0.04 && pxMinor >= 14){
      var ox = ((cam.x % pxMinor) + pxMinor) % pxMinor, oy = ((cam.y % pxMinor) + pxMinor) % pxMinor;
      ctx.fillStyle = light ? ('rgba(148,163,184,' + minorAlpha.toFixed(3) + ')') : ('rgba(100,116,139,' + minorAlpha.toFixed(3) + ')');
      for(var x = ox; x < width; x += pxMinor) for(var y = oy; y < height; y += pxMinor) ctx.fillRect(x - 0.85, y - 0.85, 1.7, 1.7);
    }
    if(pxMajor >= 18){
      var mx = ((cam.x % pxMajor) + pxMajor) % pxMajor, my = ((cam.y % pxMajor) + pxMajor) % pxMajor;
      ctx.fillStyle = light ? 'rgba(99,102,241,0.22)' : 'rgba(148,163,184,0.34)';
      for(var x2 = mx; x2 < width; x2 += pxMajor) for(var y2 = my; y2 < height; y2 += pxMajor) ctx.fillRect(x2 - 1.05, y2 - 1.05, 2.1, 2.1);
    }
  }
  function drawBackdropGuides(){
    var light = cachedTheme;
    if(cachedPerf !== 'eco'){
      var c0 = worldToScreen(0, 0), auraR = Math.max(160, 290 * cam.k);
      if(c0.x + auraR > 0 && c0.x - auraR < width && c0.y + auraR > 0 && c0.y - auraR < height){
        var g = ctx.createRadialGradient(c0.x, c0.y, 0, c0.x, c0.y, auraR);
        g.addColorStop(0, light ? 'rgba(99,102,241,0.11)' : 'rgba(99,102,241,0.16)');
        g.addColorStop(0.5, light ? 'rgba(14,165,233,0.045)' : 'rgba(6,182,212,0.06)');
        g.addColorStop(1, 'rgba(99,102,241,0)');
        ctx.fillStyle = g; ctx.beginPath(); ctx.arc(c0.x, c0.y, auraR, 0, Math.PI * 2); ctx.fill();
      }
    }
    if(layoutMode === 'cluster' && layoutExtras.clusters.length){
      ctx.save();
      layoutExtras.clusters.forEach(function(im){
        var p = worldToScreen(im.cx, im.cy), sr = im.radius * cam.k;
        if(p.x + sr < -20 || p.x - sr > width + 20 || p.y + sr < -20 || p.y - sr > height + 20) return;
        var col = light ? im.pal.light : im.pal.dark;
        ctx.globalAlpha = (activeGroup && activeGroup !== im.key) ? 0.25 : 1;
        var ig = ctx.createRadialGradient(p.x - sr * 0.2, p.y - sr * 0.25, sr * 0.08, p.x, p.y, sr);
        ig.addColorStop(0, light ? 'rgba(255,255,255,0.42)' : kbgHexRgba(col, 0.14));
        ig.addColorStop(0.65, kbgHexRgba(col, light ? 0.08 : 0.09));
        ig.addColorStop(1, kbgHexRgba(col, light ? 0.03 : 0.04));
        ctx.fillStyle = ig; ctx.beginPath(); ctx.arc(p.x, p.y, sr, 0, Math.PI * 2); ctx.fill();
        ctx.setLineDash([4, 4]); ctx.strokeStyle = kbgHexRgba(col, light ? 0.32 : 0.38); ctx.lineWidth = 1.1; ctx.stroke(); ctx.setLineDash([]);
        if(sr > 42){
          var hdrTxt = im.label + ' (' + im.count + ')', hf = '700 11px ' + SANS, hw = measureTextCached(hdrTxt, hf) + 16;
          var hx = p.x - hw / 2, hy = p.y - sr - 26;
          kbgRoundRect(ctx, hx, hy, hw, 20, 7);
          ctx.fillStyle = light ? 'rgba(255,255,255,0.72)' : 'rgba(14,22,44,0.62)'; ctx.fill();
          ctx.strokeStyle = light ? 'rgba(255,255,255,0.90)' : kbgHexRgba(col, 0.36); ctx.lineWidth = 0.95; ctx.stroke();
          ctx.font = hf; ctx.fillStyle = col; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
          ctx.fillText(hdrTxt, p.x, hy + 10.5);
          im._hdrBox = {x: hx - 4, y: hy - 3, w: hw + 8, h: 25};
        }else{
          im._hdrBox = null;
        }
      });
      ctx.restore();
    }
    if(layoutMode === 'radial' && layoutExtras.rings.length){
      var c = worldToScreen(0, 0);
      ctx.save(); ctx.setLineDash([3, 5]); ctx.strokeStyle = light ? 'rgba(99,102,241,0.18)' : 'rgba(148,163,184,0.18)'; ctx.lineWidth = 1;
      layoutExtras.rings.forEach(function(rr){ ctx.beginPath(); ctx.ellipse(c.x, c.y, rr * cam.k * 1.24, rr * cam.k * 0.78, 0, 0, Math.PI * 2); ctx.stroke(); });
      ctx.restore();
    }
  }
  function drawEdges(nowTs){
    var light = cachedTheme, hasFocus = !!(hoverNode || searchMatches || activeGroup);
    var dimBase = hoverNode ? (1 - hoverMix * 0.86) : 0.12, hiList = [];
    ctx.save(); ctx.lineCap = 'round';
    for(var i = 0; i < edges.length; i++){
      var e = edges[i], a = e.a || nodeById[e.from], b = e.b || nodeById[e.to];
      if(!a || !b || !isNodeVisible(a) || !isNodeVisible(b)) continue;
      var pa = worldToScreen(a.x, a.y), pb = worldToScreen(b.x, b.y);
      if(Math.max(pa.x, pb.x) < -40 || Math.min(pa.x, pb.x) > width + 40 || Math.max(pa.y, pb.y) < -40 || Math.min(pa.y, pb.y) > height + 40) continue;
      var eKey = e.from + '->' + e.to + ':' + e.rel;
      var isHi = hoverNode ? !!(hoverEdges && hoverEdges[eKey]) : (hasFocus && isNodeHighlighted(a) && isNodeHighlighted(b));
      if(isHi && hasFocus){ hiList.push({e: e, a: a, b: b, pa: pa, pb: pb}); continue; }
      var gm = kbgEdgeCurveGeom(pa, pb, a.r * cam.k + 4, b.r * cam.k + 5, e.bias);
      if(!gm) continue;
      var op = (e.kind === 'strong' ? (light ? 0.46 : 0.52) : (e.kind === 'dup' ? 0.55 : (light ? 0.22 : 0.24))) * (hasFocus ? dimBase : 1);
      if(op < 0.025) continue;
      var col = e.kind === 'strong' ? kbgHexRgba(light ? '#4f46e5' : '#60a5fa', op)
        : (e.kind === 'dup' ? kbgHexRgba('#f59e0b', op) : kbgHexRgba(light ? '#64748b' : '#94a3b8', op));
      ctx.strokeStyle = col; ctx.lineWidth = e.kind === 'strong' ? 1.55 : (e.kind === 'dup' ? 1.45 : 1.05);
      ctx.setLineDash(e.kind === 'dup' ? [3, 4] : (e.kind === 'soft' ? [4, 4] : []));
      ctx.beginPath(); ctx.moveTo(gm.x1, gm.y1); ctx.quadraticCurveTo(gm.mx, gm.my, gm.x2, gm.y2); ctx.stroke();
      if(e.kind === 'strong' && cam.k > 0.35 && op > 0.12) kbgDrawArrow(ctx, gm.x2, gm.y2, gm.mx, gm.my, kbClamp(5.5 * Math.sqrt(cam.k), 4.5, 7.5), col);
    }
    var relNames = {supersedes: tr('替代', 'supersedes'), link: tr('双链', 'link'), possible_dup: tr('疑似重复', 'dup'), shares_file: tr('共享文件', 'file'), file: tr('共享文件', 'file')};
    for(var h = 0; h < hiList.length; h++){
      var it = hiList[h], e2 = it.e, a2 = it.a, b2 = it.b;
      var gm2 = kbgEdgeCurveGeom(it.pa, it.pb, a2.r * cam.k + 4, b2.r * cam.k + 5, e2.bias);
      if(!gm2) continue;
      var colA = light ? a2.pal.light : a2.pal.dark, colB = light ? b2.pal.light : b2.pal.dark;
      var grad = ctx.createLinearGradient(gm2.x1, gm2.y1, gm2.x2, gm2.y2);
      grad.addColorStop(0, e2.kind === 'dup' ? '#f59e0b' : kbgHexRgba(colA, 0.90));
      grad.addColorStop(1, e2.kind === 'dup' ? '#fbbf24' : kbgHexRgba(colB, 0.90));
      ctx.strokeStyle = grad; ctx.lineWidth = e2.kind === 'strong' ? 2.25 : 1.75;
      ctx.setLineDash(e2.kind === 'dup' ? [4, 4] : (e2.kind === 'soft' ? [5, 4] : []));
      ctx.beginPath(); ctx.moveTo(gm2.x1, gm2.y1); ctx.quadraticCurveTo(gm2.mx, gm2.my, gm2.x2, gm2.y2); ctx.stroke();
      if(e2.kind === 'strong') kbgDrawArrow(ctx, gm2.x2, gm2.y2, gm2.mx, gm2.my, 7.5, colB);
      if(hoverNode && cachedPerf === 'full' && hiList.length <= 16){
        var tp = (nowTs * 0.00055 + h * 0.19) % 1, inv = 1 - tp;
        var bx = inv * inv * gm2.x1 + 2 * inv * tp * gm2.mx + tp * tp * gm2.x2;
        var by = inv * inv * gm2.y1 + 2 * inv * tp * gm2.my + tp * tp * gm2.y2;
        ctx.setLineDash([]); ctx.fillStyle = light ? colA : '#ffffff';
        ctx.beginPath(); ctx.arc(bx, by, 2.3, 0, Math.PI * 2); ctx.fill();
      }
      if(hoverNode && hiList.length <= 6 && cam.k >= 0.65){
        var rLbl = relNames[e2.rel] || e2.rel, rf = '600 9.5px ' + SANS, rw = measureTextCached(rLbl, rf) + 10;
        ctx.setLineDash([]); kbgRoundRect(ctx, gm2.midX - rw / 2, gm2.midY - 8.5, rw, 17, 5);
        ctx.fillStyle = light ? 'rgba(255,255,255,0.88)' : 'rgba(9,14,28,0.84)'; ctx.fill();
        ctx.strokeStyle = kbgHexRgba(e2.kind === 'dup' ? '#f59e0b' : colA, 0.35); ctx.lineWidth = 0.85; ctx.stroke();
        ctx.font = rf; ctx.fillStyle = light ? '#475569' : '#cbd5e1'; ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
        ctx.fillText(rLbl, gm2.midX, gm2.midY + 0.5);
      }
    }
    ctx.restore();
  }
  function drawNodes(){
    var light = cachedTheme, hasFocus = !!(hoverNode || searchMatches || activeGroup), visible = [];
    for(var i = 0; i < nodes.length; i++){
      var n = nodes[i];
      if(!isNodeVisible(n)) continue;
      var p = worldToScreen(n.x, n.y), sr = n.r * cam.k;
      if(p.x + sr * 2.5 < -20 || p.x - sr * 2.5 > width + 20 || p.y + sr * 2.5 < -20 || p.y - sr * 2.5 > height + 20) continue;
      var isHi = isNodeHighlighted(n);
      visible.push({n: n, x: p.x, y: p.y, sr: sr, isHi: isHi, z: n === hoverNode ? 4 : (isHi ? (n.isHub ? 3 : 2) : 1)});
    }
    visible.sort(function(a, b){ return a.z - b.z; });
    for(var v = 0; v < visible.length; v++){
      var it = visible[v], nd = it.n, x = it.x, y = it.y;
      var boost = nd === hoverNode ? (1 + 0.14 * hoverMix) : ((hoverNode && it.isHi) ? (1 + 0.05 * hoverMix) : 1);
      var sr = Math.max(3.5, it.sr * boost), col = light ? nd.pal.light : nd.pal.dark;
      var alpha = (hasFocus && !it.isHi) ? (hoverNode ? (1 - hoverMix * 0.80) : 0.20) : (nd.freshness === 'deprecated' ? 0.62 : 1);
      ctx.save(); ctx.globalAlpha = alpha;
      var sp = getSprite(nd);
      if(sp){
        var ds = sr * (sp.size / sp.orbR);
        ctx.drawImage(sp.canvas, x - ds / 2, y - ds / 2, ds, ds);
      }
      kbgDrawOrbVector(ctx, nd, x, y, sr, light, cachedPerf === 'eco');
      if(nd === hoverNode || (searchMatches && searchMatches[nd.id])){
        ctx.strokeStyle = col; ctx.lineWidth = nd === hoverNode ? 2.0 : 1.8;
        ctx.beginPath(); ctx.arc(x, y, sr + 4.5, 0, Math.PI * 2); ctx.stroke();
        if(cachedPerf !== 'eco'){
          ctx.strokeStyle = kbgHexRgba(col, 0.28); ctx.lineWidth = 4.5;
          ctx.beginPath(); ctx.arc(x, y, sr + 7.5, 0, Math.PI * 2); ctx.stroke();
        }
      }
      if((nd.freshness === 'stale' || nd.freshness === 'deprecated') && sr >= 5){
        ctx.save(); ctx.setLineDash([3, 3.2]);
        ctx.strokeStyle = kbgHexRgba(nd.freshness === 'deprecated' ? '#94a3b8' : '#f43f5e', light ? 0.56 : 0.68);
        ctx.lineWidth = 1.25; ctx.beginPath(); ctx.arc(x, y, sr + 3.8, 0, Math.PI * 2); ctx.stroke(); ctx.restore();
      }
      if(sr >= 6 && (nd.freshness === 'aging' || nd.freshness === 'stale' || nd.freshness === 'deprecated')){
        var px = x + sr * 0.72, py = y - sr * 0.72;
        ctx.fillStyle = light ? '#eef3fc' : '#080e1d'; ctx.beginPath(); ctx.arc(px, py, 4.1, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = nd.freshness === 'aging' ? '#f59e0b' : (nd.freshness === 'deprecated' ? '#94a3b8' : '#f43f5e');
        ctx.beginPath(); ctx.arc(px, py, 2.7, 0, Math.PI * 2); ctx.fill();
      }
      if(sr >= 6 && nd.pinned){
        var gx = x - sr * 0.72, gy = y - sr * 0.72;
        ctx.fillStyle = light ? '#eef3fc' : '#080e1d'; ctx.beginPath(); ctx.arc(gx, gy, 4.1, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = '#f59e0b'; ctx.beginPath(); ctx.arc(gx, gy, 2.6, 0, Math.PI * 2); ctx.fill();
      }
      ctx.restore();
    }
    return visible;
  }
  function drawLabels(visibleItems){
    var light = cachedTheme, hasFocus = !!(hoverNode || searchMatches || activeGroup), occupied = [];
    hitLabels = [];
    for(var i = 0; i < visibleItems.length; i++){
      var it = visibleItems[i], pad = Math.max(4, it.sr + 4);
      occupied.push({x: it.x - pad, y: it.y - pad, w: pad * 2, h: pad * 2});
    }
    if(layoutMode === 'cluster' && layoutExtras.clusters.length){
      layoutExtras.clusters.forEach(function(im){ if(im._hdrBox) occupied.push(im._hdrBox); });
    }
    var sorted = visibleItems.slice().sort(function(a, b){
      function p(o){
        var n = o.n;
        return n.importance + (n === hoverNode ? 10000 : 0) + (searchMatches && searchMatches[n.id] ? 5000 : 0) +
          (hoverNode && o.isHi ? 3000 : 0) + (activeGroup && o.isHi ? 1200 : 0) + (n.pinned ? 600 : 0);
      }
      return p(b) - p(a);
    });
    var maxU = cam.k > 1.35 ? 26 : (cam.k > 0.72 ? 20 : 16);
    for(var j = 0; j < sorted.length; j++){
      var item = sorted[j], nd = item.n, isHov = nd === hoverNode, isHi = item.isHi;
      if(hasFocus && !isHi && cam.k < 1.05) continue;
      if(!isHov && !(hoverNode && isHi) && !(searchMatches && searchMatches[nd.id]) && cam.k < 0.36 && !nd.isHub && !nd.pinned) continue;
      var fs = isHov ? 12 : ((nd.isHub || (hoverNode && isHi)) ? 11.5 : 11);
      var font = ((isHov || nd.isHub || (hoverNode && isHi)) ? '650 ' : '500 ') + fs + 'px ' + SANS;
      var uLim = isHov ? 30 : maxU, lblKey = uLim + '|' + font;
      var lc = (nd._lblCache && nd._lblCache[lblKey]);
      if(!lc){
        var txt0 = kbgTruncVisual(nd.cleanTitle, uLim);
        lc = {text: txt0, tw: txt0 ? measureTextCached(txt0, font) : 0};
        (nd._lblCache = nd._lblCache || {})[lblKey] = lc;
      }
      var text = lc.text;
      if(!text) continue;
      var tw = lc.tw, padX = 8, dotGap = 9;
      var pillW = Math.ceil(tw + padX * 2 + dotGap), pillH = isHov ? 23 : 21, gap = Math.max(7, item.sr + 7);
      var cands = [
        {x: item.x - pillW / 2, y: item.y + gap, side: 'b'},
        {x: item.x - pillW / 2, y: item.y - gap - pillH, side: 't'},
        {x: item.x + gap, y: item.y - pillH / 2, side: 'r'},
        {x: item.x - gap - pillW, y: item.y - pillH / 2, side: 'l'}
      ];
      var chosen = null;
      for(var c = 0; c < cands.length; c++){
        var cd = cands[c];
        if(cd.x < 6 || cd.x + pillW > width - 6 || cd.y < 6 || cd.y + pillH > height - 6) continue;
        var box = {x: cd.x - 3, y: cd.y - 2, w: pillW + 6, h: pillH + 4}, clash = false;
        for(var k = 0; k < occupied.length; k++){
          var o = occupied[k];
          if(!(box.x + box.w <= o.x || o.x + o.w <= box.x || box.y + box.h <= o.y || o.y + o.h <= box.y)){ clash = true; break; }
        }
        if(!clash){ chosen = cd; occupied.push(box); break; }
      }
      if(!chosen && isHov){
        chosen = {x: kbClamp(item.x - pillW / 2, 8, Math.max(8, width - pillW - 8)), y: kbClamp(item.y + gap, 8, Math.max(8, height - pillH - 8)), side: 'b'};
      }
      if(!chosen) continue;

      var col = light ? nd.pal.light : nd.pal.dark;
      ctx.save(); ctx.globalAlpha = (hasFocus && !isHi) ? 0.22 : 1;
      // Optical stem + color-keyed micro-dot tie each frosted glass pill unambiguously to its orb
      ctx.strokeStyle = kbgHexRgba(col, isHov ? 0.68 : (light ? 0.28 : 0.34)); ctx.lineWidth = isHov ? 1.25 : 0.9;
      ctx.beginPath();
      if(chosen.side === 'b'){ ctx.moveTo(item.x, item.y + item.sr + 2); ctx.lineTo(item.x, chosen.y); }
      else if(chosen.side === 't'){ ctx.moveTo(item.x, item.y - item.sr - 2); ctx.lineTo(item.x, chosen.y + pillH); }
      else if(chosen.side === 'r'){ ctx.moveTo(item.x + item.sr + 2, item.y); ctx.lineTo(chosen.x, item.y); }
      else{ ctx.moveTo(item.x - item.sr - 2, item.y); ctx.lineTo(chosen.x + pillW, item.y); }
      ctx.stroke();

      kbgRoundRect(ctx, chosen.x, chosen.y, pillW, pillH, 8);
      if(!dragState && (isHov || (hoverNode && isHi))){
        ctx.shadowColor = light ? 'rgba(15,23,42,0.14)' : 'rgba(2,6,23,0.48)';
        ctx.shadowBlur = isHov ? 12 : 7;
        ctx.shadowOffsetY = 3;
      }
      var pg = ctx.createLinearGradient(chosen.x, chosen.y, chosen.x, chosen.y + pillH);
      if(light){
        pg.addColorStop(0, isHov ? 'rgba(255,255,255,0.88)' : 'rgba(255,255,255,0.72)');
        pg.addColorStop(1, isHov ? 'rgba(241,247,255,0.74)' : 'rgba(238,245,255,0.50)');
      }else{
        pg.addColorStop(0, isHov ? 'rgba(22,34,64,0.84)' : 'rgba(16,26,50,0.68)');
        pg.addColorStop(1, isHov ? 'rgba(12,19,38,0.72)' : 'rgba(9,14,28,0.48)');
      }
      ctx.fillStyle = pg; ctx.fill();
      ctx.shadowBlur = 0; ctx.shadowOffsetY = 0;
      ctx.strokeStyle = isHov ? kbgHexRgba(col, 0.72) : ((hoverNode && isHi) ? kbgHexRgba(col, 0.46) : (light ? 'rgba(255,255,255,0.90)' : 'rgba(199,210,254,0.22)'));
      ctx.lineWidth = isHov ? 1.2 : 0.95; ctx.stroke();
      // Subtle top inner glass specular sheen
      ctx.strokeStyle = light ? 'rgba(255,255,255,0.86)' : 'rgba(255,255,255,0.16)';
      ctx.lineWidth = 0.8;
      ctx.beginPath(); ctx.moveTo(chosen.x + 7, chosen.y + 1.1); ctx.lineTo(chosen.x + pillW - 7, chosen.y + 1.1); ctx.stroke();

      var tx = chosen.x + padX;
      ctx.fillStyle = col; ctx.beginPath(); ctx.arc(tx + 2.6, chosen.y + pillH / 2, 2.5, 0, Math.PI * 2); ctx.fill();
      ctx.font = font; ctx.fillStyle = isHov ? (light ? '#0f172a' : '#ffffff') : (light ? '#1e293b' : '#e2e8f0');
      ctx.textAlign = 'left'; ctx.textBaseline = 'middle';
      ctx.fillText(text, tx + dotGap, chosen.y + pillH / 2 + 0.5);
      ctx.restore();
      hitLabels.push({x: chosen.x, y: chosen.y, w: pillW, h: pillH, node: nd});
    }
  }

  function renderFrame(ts){
    rafId = 0; if(destroyed) return;
    var now = ts || performance.now(), dt = lastFrameTs ? Math.min(0.05, (now - lastFrameTs) / 1000) : 0.016;
    lastFrameTs = now;
    if(kbgIsLight() !== cachedTheme || kbgPerfTier() !== cachedPerf) invalidateSprites();
    var needMore = false;
    if(morphT < 1){
      morphT = Math.min(1, (now - morphStart) / 420);
      var ease = 1 - Math.pow(1 - morphT, 3);
      for(var i = 0; i < nodes.length; i++){ var n = nodes[i]; n.x = n.sx + (n.tx - n.sx) * ease; n.y = n.sy + (n.ty - n.sy) * ease; }
      if(morphT < 1) needMore = true;
    }
    if(!dragState && (Math.abs(panVel.x) > 0.15 || Math.abs(panVel.y) > 0.15)){
      targetCam.x += panVel.x; targetCam.y += panVel.y;
      var dec = Math.pow(0.86, dt * 60); panVel.x *= dec; panVel.y *= dec; needMore = true;
    }else{ panVel.x = 0; panVel.y = 0; }
    var aCam = cachedPerf === 'eco' ? 1 : (1 - Math.exp(-dt * 18));
    if(Math.abs(targetCam.x - cam.x) > 0.15 || Math.abs(targetCam.y - cam.y) > 0.15 || Math.abs(targetCam.k - cam.k) > 0.0006){
      cam.x += (targetCam.x - cam.x) * aCam; cam.y += (targetCam.y - cam.y) * aCam; cam.k += (targetCam.k - cam.k) * aCam; needMore = true;
    }else{ cam.x = targetCam.x; cam.y = targetCam.y; cam.k = targetCam.k; }
    var tMix = hoverNode ? 1 : 0;
    if(cachedPerf === 'eco' || Math.abs(tMix - hoverMix) < 0.02) hoverMix = tMix;
    else{ hoverMix += (tMix - hoverMix) * (1 - Math.exp(-dt * 16)); needMore = true; }
    if(hoverNode && cachedPerf === 'full' && !dragState) needMore = true;

    var cc = KBG_CAM_CACHE[stateKey] = KBG_CAM_CACHE[stateKey] || {};
    cc.sig = sig;
    if(hasRealSize && userMovedCam){
      cc.cam = {x: cam.x, y: cam.y, k: cam.k}; cc.w = width; cc.h = height; cc.userMoved = true;
    }else{
      delete cc.cam; cc.userMoved = false;
    }
    if(zoomLblEl) zoomLblEl.textContent = Math.round(cam.k * 100) + '%';
    ctx.setTransform(scaleX, 0, 0, scaleY, 0, 0);
    ctx.imageSmoothingEnabled = true; ctx.imageSmoothingQuality = 'high';
    ctx.clearRect(0, 0, width, height);
    drawInfiniteDotGrid(); drawBackdropGuides(); drawEdges(now); drawLabels(drawNodes());
    if(needMore) rafId = requestAnimationFrame(renderFrame); else lastFrameTs = 0;
  }
  function scheduleDraw(){ if(!destroyed && !rafId) rafId = requestAnimationFrame(renderFrame); }
  function resizeCanvas(fitFirst){
    var rect = stage.getBoundingClientRect();
    var cssW = rect.width || stage.clientWidth || 0;
    var cssH = rect.height || stage.clientHeight || 0;
    if(cssW < 40 || cssH < 40) return;
    var ndpr = Math.min(window.devicePixelRatio || 1, 3);
    var bwPx = Math.max(1, Math.round(cssW * ndpr));
    var bhPx = Math.max(1, Math.round(cssH * ndpr));
    if(hasRealSize && Math.abs(cssW - width) < 0.5 && Math.abs(cssH - height) < 0.5 && canvas.width === bwPx && canvas.height === bhPx) return;
    var pw = width, ph = height, firstMount = !hasRealSize;
    hasRealSize = true; width = cssW; height = cssH;
    scaleX = bwPx / cssW; scaleY = bhPx / cssH;
    if(ndpr !== dpr){ dpr = ndpr; spriteCache = {}; dotTileCache = {}; }
    canvas.width = bwPx; canvas.height = bhPx;
    if(firstMount || fitFirst){
      if(saved && saved.userMoved && saved.cam && saved.sig === sig && Number.isFinite(saved.cam.k) && saved.cam.k > 0.1 && Math.abs((saved.w || 0) - width) < 48 && Math.abs((saved.h || 0) - height) < 48){
        userMovedCam = true;
        cam.x = targetCam.x = saved.cam.x; cam.y = targetCam.y = saved.cam.y; cam.k = targetCam.k = saved.cam.k;
        scheduleDraw();
      }else{
        fitToNodes(null, true);
      }
    }else if(!userMovedCam){
      fitToNodes(null, true);
    }else if(pw > 0 && ph > 0){
      cam.x += (cssW - pw) / 2; cam.y += (cssH - ph) / 2; targetCam.x += (cssW - pw) / 2; targetCam.y += (cssH - ph) / 2;
      scheduleDraw();
    }
  }

  applyLayout(layoutMode, false); updateStat(); resizeCanvas(true);
  if(!hasRealSize) requestAnimationFrame(function(){ if(!destroyed && !hasRealSize) resizeCanvas(true); });

  function onWheel(ev){
    ev.preventDefault();
    var r = stage.getBoundingClientRect(), scale = ev.ctrlKey ? 0.0065 : (ev.deltaMode === 1 ? 0.045 : 0.00145);
    zoomAt(ev.clientX - r.left, ev.clientY - r.top, Math.exp(-ev.deltaY * scale), false);
  }
  function onPointerDown(ev){
    if((ev.target && ev.target.closest && ev.target.closest('.kbg-hud')) || (ev.button !== 0 && ev.pointerType === 'mouse')) return;
    stage.focus({preventScroll: true}); pointers.set(ev.pointerId, {x: ev.clientX, y: ev.clientY});
    try{ canvas.setPointerCapture(ev.pointerId); }catch(e){}
    if(pointers.size === 2){
      var pts = Array.from(pointers.values());
      pinchStartDist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y) || 1; pinchStartK = targetCam.k; dragState = null; return;
    }
    var r = stage.getBoundingClientRect(), sx = ev.clientX - r.left, sy = ev.clientY - r.top;
    lastPointer.x = sx; lastPointer.y = sy; panVel.x = 0; panVel.y = 0;
    var hit = hitTest(sx, sy);
    if(hit){ dragState = {type: 'node', node: hit, startX: ev.clientX, startY: ev.clientY, origX: hit.x, origY: hit.y, moved: false}; tipEl.style.display = 'none'; }
    else{ dragState = {type: 'pan', startX: ev.clientX, startY: ev.clientY, lastX: ev.clientX, lastY: ev.clientY, origX: targetCam.x, origY: targetCam.y, moved: false}; stage.classList.add('is-panning'); }
  }
  function onPointerMove(ev){
    var r = stage.getBoundingClientRect(), sx = ev.clientX - r.left, sy = ev.clientY - r.top;
    lastPointer.x = sx; lastPointer.y = sy;
    if(pointers.has(ev.pointerId)){
      pointers.set(ev.pointerId, {x: ev.clientX, y: ev.clientY});
      if(pointers.size === 2){
        var pts = Array.from(pointers.values()), dist = Math.hypot(pts[1].x - pts[0].x, pts[1].y - pts[0].y) || 1;
        zoomAt((pts[0].x + pts[1].x) / 2 - r.left, (pts[0].y + pts[1].y) / 2 - r.top, (pinchStartK * (dist / pinchStartDist)) / targetCam.k, true);
        return;
      }
    }
    if(dragState){
      var dx = ev.clientX - dragState.startX, dy = ev.clientY - dragState.startY;
      if(Math.abs(dx) + Math.abs(dy) > 4) dragState.moved = true;
      if(dragState.type === 'pan'){
        if(dragState.moved) userMovedCam = true;
        panVel.x = (ev.clientX - dragState.lastX) * 0.45; panVel.y = (ev.clientY - dragState.lastY) * 0.45;
        dragState.lastX = ev.clientX; dragState.lastY = ev.clientY;
        cam.x = targetCam.x = dragState.origX + dx; cam.y = targetCam.y = dragState.origY + dy; scheduleDraw();
      }else if(dragState.type === 'node' && dragState.moved){
        var nd = dragState.node; nd.x = nd.tx = dragState.origX + dx / cam.k; nd.y = nd.ty = dragState.origY + dy / cam.k; nd.pinnedLayout = true;
        var ck = sig + '|' + layoutMode;
        if(KBG_LAYOUT_CACHE[ck] && KBG_LAYOUT_CACHE[ck].pos) KBG_LAYOUT_CACHE[ck].pos[nd.id] = {x: nd.x, y: nd.y};
        scheduleDraw();
      }
      return;
    }
    if(ev.target && ev.target.closest && ev.target.closest('.kbg-hud')){ setHover(null); return; }
    var hit = hitTest(sx, sy); setHover(hit); if(hit) positionTooltip();
  }
  function onPointerUp(ev){
    pointers.delete(ev.pointerId); try{ canvas.releasePointerCapture(ev.pointerId); }catch(e){}
    if(!dragState) return;
    var ds = dragState; dragState = null; stage.classList.remove('is-panning');
    if(ds.type === 'node' && !ds.moved && typeof opts.onOpenNode === 'function') opts.onOpenNode(ds.node.raw, ds.node);
    else if(ds.type === 'pan' && cachedPerf !== 'eco') scheduleDraw();
    else if(ds.type === 'node' && hoverNode) updateTooltip(hoverNode);
  }
  function onPointerLeave(){ if(!dragState) setHover(null); }
  function onDblClick(ev){
    if(ev.target && ev.target.closest && ev.target.closest('.kbg-hud')) return;
    var r = stage.getBoundingClientRect();
    if(!hitTest(ev.clientX - r.left, ev.clientY - r.top)) fitToNodes(null, false);
  }
  function applySearch(q, flyTo){
    searchQuery = String(q || '').trim().toLowerCase(); searchClear.classList.toggle('show', !!searchQuery);
    if(!searchQuery){ searchMatches = null; updateStat(); scheduleDraw(); return; }
    var map = {}, hits = [];
    nodes.forEach(function(n){
      if(!isNodeVisible(n)) return;
      if((n.title + ' ' + n.cleanTitle + ' ' + n.summary + ' ' + n.groupLabel + ' ' + n.tags.join(' ')).toLowerCase().indexOf(searchQuery) >= 0){ map[n.id] = true; hits.push(n); }
    });
    searchMatches = map; updateStat();
    if(flyTo && hits.length) fitToNodes(hits, false); else scheduleDraw();
  }
  function onHudClick(ev){
    var lBtn = ev.target.closest && ev.target.closest('[data-kbg-layout]');
    if(lBtn){
      var nm = lBtn.getAttribute('data-kbg-layout');
      if(nm && nm !== layoutMode){
        stage.querySelectorAll('[data-kbg-layout]').forEach(function(b){ b.classList.toggle('active', b === lBtn); });
        applyLayout(nm, true); fitToNodes(null, false);
      }
      return;
    }
    var gBtn = ev.target.closest && ev.target.closest('[data-kbg-group]');
    if(gBtn){
      var gk = gBtn.getAttribute('data-kbg-group'); activeGroup = activeGroup === gk ? '' : gk;
      stage.querySelectorAll('.kbg-chip[data-kbg-group]').forEach(function(b){
        var k = b.getAttribute('data-kbg-group'); b.classList.toggle('active', !!activeGroup && k === activeGroup); b.classList.toggle('dimmed', !!activeGroup && k !== activeGroup);
      });
      var sub = activeGroup ? nodes.filter(function(n){ return isNodeVisible(n) && n.groupKey === activeGroup; }) : null;
      fitToNodes(sub && sub.length ? sub : null, false); return;
    }
    var aBtn = ev.target.closest && ev.target.closest('[data-kbg-act]');
    if(!aBtn) return;
    var act = aBtn.getAttribute('data-kbg-act');
    if(act === 'zoom-in') zoomAt(width / 2, height / 2, 1.28, false);
    else if(act === 'zoom-out') zoomAt(width / 2, height / 2, 1 / 1.28, false);
    else if(act === 'fit') fitToNodes(null, false);
    else if(act === 'relayout'){ delete KBG_LAYOUT_CACHE[sig + '|' + layoutMode]; applyLayout(layoutMode, true); fitToNodes(null, false); }
    else if(act === 'toggle-ep'){
      hideEpisodes = !hideEpisodes; (KBG_CAM_CACHE[stateKey] = KBG_CAM_CACHE[stateKey] || {}).hideEpisodes = hideEpisodes;
      aBtn.classList.toggle('active', hideEpisodes); aBtn.textContent = hideEpisodes ? tr('仅核心', 'Core Only') : tr('含归档', '+Episodes');
      updateStat(); fitToNodes(null, false);
    }else if(act === 'fullscreen'){
      stage.classList.toggle('is-fullscreen'); aBtn.classList.toggle('active', stage.classList.contains('is-fullscreen'));
      requestAnimationFrame(function(){ resizeCanvas(false); fitToNodes(null, false); });
    }
  }
  function onStageKeyDown(ev){
    if(ev.target && ev.target.tagName === 'INPUT') return;
    if(ev.key === '+' || ev.key === '='){ ev.preventDefault(); zoomAt(width / 2, height / 2, 1.25, false); }
    else if(ev.key === '-' || ev.key === '_'){ ev.preventDefault(); zoomAt(width / 2, height / 2, 1 / 1.25, false); }
    else if(ev.key === '0'){ ev.preventDefault(); fitToNodes(null, false); }
    else if(ev.key === 'Escape'){
      if(stage.classList.contains('is-fullscreen')){
        stage.classList.remove('is-fullscreen');
        var fb = stage.querySelector('[data-kbg-act="fullscreen"]'); if(fb) fb.classList.remove('active');
        requestAnimationFrame(function(){ resizeCanvas(false); fitToNodes(null, false); });
      }else if(activeGroup || searchQuery){
        activeGroup = ''; searchInput.value = ''; searchMatches = null; searchClear.classList.remove('show');
        stage.querySelectorAll('.kbg-chip').forEach(function(b){ b.classList.remove('active', 'dimmed'); });
        updateStat(); fitToNodes(null, false);
      }
    }
  }
  function onSearchInput(){ applySearch(searchInput.value, false); }
  function onSearchKeyDown(ev){
    if(ev.key === 'Enter'){ ev.preventDefault(); applySearch(searchInput.value, true); }
    else if(ev.key === 'Escape'){ searchInput.value = ''; applySearch('', false); searchInput.blur(); }
  }
  function onSearchClear(){ searchInput.value = ''; applySearch('', false); fitToNodes(null, false); }

  stage.addEventListener('wheel', onWheel, {passive: false});
  stage.addEventListener('pointerdown', onPointerDown); stage.addEventListener('pointermove', onPointerMove);
  stage.addEventListener('pointerup', onPointerUp); stage.addEventListener('pointercancel', onPointerUp);
  stage.addEventListener('pointerleave', onPointerLeave); stage.addEventListener('dblclick', onDblClick);
  stage.addEventListener('click', onHudClick); stage.addEventListener('keydown', onStageKeyDown);
  searchInput.addEventListener('input', onSearchInput); searchInput.addEventListener('keydown', onSearchKeyDown);
  searchClear.addEventListener('click', onSearchClear);

  var ro = typeof ResizeObserver === 'function' ? new ResizeObserver(function(){ resizeCanvas(false); }) : null;
  if(ro) ro.observe(stage);
  var mo = typeof MutationObserver === 'function' ? new MutationObserver(function(){ invalidateSprites(); scheduleDraw(); }) : null;
  if(mo) mo.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme', 'data-perf']});
  var mqL = window.matchMedia ? window.matchMedia('(prefers-color-scheme: light)') : null;
  function onThemeM(){ invalidateSprites(); scheduleDraw(); }
  if(mqL && mqL.addEventListener) mqL.addEventListener('change', onThemeM);

  return {
    zoomIn: function(){ zoomAt(width / 2, height / 2, 1.28, false); },
    zoomOut: function(){ zoomAt(width / 2, height / 2, 1 / 1.28, false); },
    fit: function(){ fitToNodes(null, false); },
    reset: function(){ delete KBG_LAYOUT_CACHE[sig + '|' + layoutMode]; applyLayout(layoutMode, true); fitToNodes(null, false); },
    destroy: function(){
      if(destroyed) return; destroyed = true;
      if(rafId){ cancelAnimationFrame(rafId); rafId = 0; }
      if(ro){ try{ ro.disconnect(); }catch(e){} ro = null; }
      if(mo){ try{ mo.disconnect(); }catch(e){} mo = null; }
      if(mqL && mqL.removeEventListener) mqL.removeEventListener('change', onThemeM);
      stage.removeEventListener('wheel', onWheel); stage.removeEventListener('pointerdown', onPointerDown);
      stage.removeEventListener('pointermove', onPointerMove); stage.removeEventListener('pointerup', onPointerUp);
      stage.removeEventListener('pointercancel', onPointerUp); stage.removeEventListener('pointerleave', onPointerLeave);
      stage.removeEventListener('dblclick', onDblClick); stage.removeEventListener('click', onHudClick);
      stage.removeEventListener('keydown', onStageKeyDown);
      spriteCache = {}; textWidthCache = {};
    }
  };
};

window.kbAttachGraphZoom = function(){
  return {apply: function(){}, fit: function(){}, reset: function(){}, zoomAt: function(){}, zoomIn: function(){}, zoomOut: function(){}};
};

function kbRenderGraph(){
  var g = kbState.graph || {nodes: [], edges: [], truncated: false};
  if(!(g.nodes && g.nodes.length)){
    return '<div class="kb-graph-wrap"><div class="empty">' + kbEsc(kbT('暂无知识图谱节点', 'No graph nodes yet')) + '</div></div>';
  }
  return '<div class="kb-graph-wrap">' +
    '<div class="kb-panel-title kbg-head">' +
      '<span>' + kbEsc(kbT('知识关系图谱（悬停聚焦邻域 · 点击节点打开知识卡）', 'Knowledge Atlas (Hover to spotlight · Click node to inspect)')) + '</span>' +
      '<span class="kbg-head-sub">' + kbEsc(kbT('滚轮缩放 · 拖拽平移/固定节点 · 双击适配全图', 'Wheel zoom · Drag pan/pin · DblClick fit')) + '</span>' +
    '</div><div id="kb-graph-mount"></div></div>';
}
function kbMountGraphView(){
  var mount = kbEl('kb-graph-mount'), g = kbState.graph || {nodes: [], edges: [], truncated: false};
  if(!mount || !(g.nodes && g.nodes.length)) return;
  kbState.graphInstance = window.kbMountKnowledgeGraph(mount, {
    mode: 'kb', nodes: g.nodes, edges: g.edges || [], truncated: !!g.truncated,
    stateKey: 'kb:' + (kbState.project || '_global'), t: kbT,
    onOpenNode: function(rawNode){ if(!rawNode || !rawNode.id) return; kbSaveTab('cards'); kbState.editing = null; kbFetchDetail(rawNode.id); }
  });
  kbState.graphCtrl = kbState.graphInstance;
}

function kbRenderOps(d){
  return (window.KbHubHelpers && window.KbHubHelpers.renderOps)
    ? window.KbHubHelpers.renderOps(d, {esc: kbEsc, t: kbT})
    : '';
}

function kbRender(){
  kbEnsureMount();
  var root = kbEl('kb-root');
  if(!root) return;
  var navLabel = kbEl('kb-nav-label');
  if(navLabel) navLabel.textContent = kbT('知识库', 'Knowledge');
  var d = kbState.data;
  if(!d){
    root.innerHTML = '<div class="empty">' + kbEsc(kbT('正在加载知识库…', 'Loading Knowledge Base…')) + '</div>';
    return;
  }
  var projects = (d.projects || []).slice();
  var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
  if(gp){
    kbState.project = gp;
    if(!projects.some(function(p){ return p && p.key === gp; })){
      projects.unshift({key: gp, label: typeof gpProjectLabel === 'function' ? gpProjectLabel(gp) : gp});
    }
  }
  var hl = kbState.health || {lastRun: '--', nextRun: '--', mode: 'structural', inbox: []};
  var inboxCnt = (hl.inbox || []).length;
  var tabs = [
    ['overview', kbT('总览', 'Overview'), inboxCnt],
    ['wiki', kbT('项目 Wiki', 'Project Wiki'), 0],
    ['cards', kbT('知识卡', 'Cards'), 0],
    ['graph', kbT('图谱', 'Graph'), 0],
    ['ops', kbT('治理与设置', 'Ops & Settings'), 0]
  ];

  var healing = !!(kbState.healJob && kbState.healJob.status === 'running');
  var modeText = hl.mode === 'llm' ? kbT('全局大模型', 'LLM') : kbT('本地结构引擎', 'Local Engine');
  var header = '<div class="kb-header">' +
    '<div class="kb-title-wrap"><div class="kb-title">' + kbEsc(kbT('知识库 · ', 'Knowledge Base · ') + (kbState.project || '_global')) + '</div>' +
    '<div class="kb-sub">' + kbEsc(kbT('自进化：上次治理 ', 'Self-Evolving · Last: ') + (hl.lastRun || '--') + kbT(' · 下次 ', ' · Next: ') + (hl.nextRun || '--') + kbT(' · 模式 ', ' · Mode: ') + modeText) + '</div></div>' +
    '<div class="kb-controls">' +
      '<select id="kb-proj-sel"' + (gp ? (' disabled title="' + kbEsc(gpLockTitle(gp)) + '"') : '') + '>' + projects.map(function(p){
        return '<option value="' + kbEsc(p.key) + '"' + (p.key === kbState.project ? ' selected' : '') + '>' + kbEsc(p.label || p.key) + '</option>';
      }).join('') + '</select>' +
      '<button class="btn sm" type="button" data-kb-act="heal-dry"' + (healing ? ' disabled' : '') + '>' + (window.uiIcon ? window.uiIcon('eye') : '') + kbEsc(kbT('预览自愈', 'Dry-Run Heal')) + '</button>' +
      '<button class="btn sm primary" type="button" data-kb-act="heal-run"' + (healing ? ' disabled' : '') + '>' + (window.uiIcon ? window.uiIcon('bolt') : '') + kbEsc(healing ? kbT('自愈中…', 'Healing…') : kbT('一键自愈', 'Self-Heal')) + '</button>' +
      '<button class="btn sm" type="button" data-kb-act="refresh">' + (window.uiIcon ? window.uiIcon('refresh') : '') + kbEsc(kbT('刷新', 'Refresh')) + '</button>' +
    '</div></div>' +
    (kbState.healJob ? ('<div class="kb-progress" style="margin:6px 0 10px"><b>' + kbEsc(kbState.healJob.message || kbT('自愈执行中…', 'Healing…')) + '</b><div class="kb-meter"><span style="width:' + (kbState.healJob.progress || 10) + '%"></span></div></div>') : '') +
    '<div class="kb-tabs">' + tabs.map(function(t){
      var pill = t[2] > 0 ? ('<span class="kb-tab-pill">' + t[2] + '</span>') : '';
      return '<button type="button" class="kb-tab' + (kbState.tab === t[0] ? ' active' : '') + '" data-kb-tab="' + t[0] + '">' + kbEsc(t[1]) + pill + '</button>';
    }).join('') + '</div>';

  var body = kbState.tab === 'overview' ? kbRenderOverview() :
    kbState.tab === 'wiki' ? '<div id="kb-wiki-mount"></div>' :
    kbState.tab === 'cards' ? kbRenderCards(d) :
    kbState.tab === 'graph' ? kbRenderGraph() : kbRenderOps(d);

  var hadSearchFocus = document.activeElement && document.activeElement.id === 'kb-q-input';
  var selPos = hadSearchFocus ? (document.activeElement.selectionStart || 0) : 0;
  if(kbState.graphInstance){
    try{ kbState.graphInstance.destroy(); }catch(e){}
    kbState.graphInstance = null;
    kbState.graphCtrl = null;
  }
  root.innerHTML = '<div class="kb-shell">' + header + body + '</div>';
  if(hadSearchFocus){
    var qi = kbEl('kb-q-input');
    if(qi){ qi.focus(); try{ qi.setSelectionRange(selPos, selPos); }catch(e){} }
  }
  if(kbState.tab === 'wiki' && typeof window.kbNotebookMount === 'function'){
    window.kbNotebookMount(kbEl('kb-wiki-mount'), {project: kbState.project, providers: d.providers || []});
  }else if(kbState.tab === 'graph'){
    kbMountGraphView();
  }
}

function kbBind(){
  kbEnsureMount();
  window.addEventListener('cockpit:viewchange', function(ev){
    if(ev && ev.detail && ev.detail.view === 'kb') kbFetchAll();
  });
  window.addEventListener('cockpit:projectchange', function(ev){
    var gp = (ev && ev.detail && ev.detail.project) || '';
    if(gp){
      kbState.project = gp;
      kbState.selectedId = '';
      kbState.detail = null;
      kbState.graphView = {k: 1, x: 0, y: 0};
      var ck0 = 'kb:' + (kbState.project || '_global'); if(KBG_CAM_CACHE[ck0]){ delete KBG_CAM_CACHE[ck0].cam; KBG_CAM_CACHE[ck0].userMoved = false; }
      kbFetchAll();
    }
  });
  document.addEventListener('keydown', function(ev){
    var view = kbEl('view-kb');
    if(!view || !view.classList.contains('active')) return;
    if(ev.key === '/' && document.activeElement && ['INPUT','TEXTAREA','SELECT'].indexOf(document.activeElement.tagName) < 0){
      var inp = kbEl('kb-q-input');
      if(inp){ ev.preventDefault(); inp.focus(); }
    }else if(ev.key === 'Escape'){
      if(kbState.editing || kbState.selectedId){
        kbState.editing = null; kbState.selectedId = ''; kbState.detail = null; kbRender();
      }
    }
  });
  document.addEventListener('change', function(ev){
    var t = ev.target;
    if(!t) return;
    if(t.id === 'kb-proj-sel'){ kbState.project = t.value; kbState.selectedId = ''; kbState.detail = null; kbState.graphView = {k: 1, x: 0, y: 0}; var ck1 = 'kb:' + (kbState.project || '_global'); if(KBG_CAM_CACHE[ck1]){ delete KBG_CAM_CACHE[ck1].cam; KBG_CAM_CACHE[ck1].userMoved = false; } kbFetchAll(); }
  });
  document.addEventListener('input', function(ev){
    var t = ev.target;
    if(!t || t.id !== 'kb-q-input') return;
    kbState.query = t.value;
    clearTimeout(kbState.searchTimer);
    kbState.searchTimer = setTimeout(function(){ kbFetchAll(); }, 300);
  });
  document.addEventListener('click', function(ev){
    var tabBtn = ev.target.closest ? ev.target.closest('[data-kb-tab]') : null;
    if(tabBtn){
      kbSaveTab(tabBtn.getAttribute('data-kb-tab'));
      kbState.editing = null;
      if(kbState.tab === 'graph' || kbState.tab === 'overview'){
        if(kbState.tab === 'graph'){
          var ck2 = 'kb:' + (kbState.project || '_global');
          if(KBG_CAM_CACHE[ck2]){ delete KBG_CAM_CACHE[ck2].cam; KBG_CAM_CACHE[ck2].userMoved = false; }
        }
        if(kbState.tab === 'graph' && kbState.graph && kbState.data && !KBG_DATA_CACHE[kbState.project || '_global']){
          KBG_DATA_CACHE[kbState.project || '_global'] = {data: kbState.data, health: kbState.health, graph: kbState.graph, ts: Date.now()};
        }
        kbFetchAll();
      }else{
        kbRender();
      }
      return;
    }
    var jumpBtn = ev.target.closest ? ev.target.closest('[data-kb-jump]') : null;
    if(jumpBtn){
      kbSaveTab(jumpBtn.getAttribute('data-kb-jump'));
      kbState.status = jumpBtn.getAttribute('data-kb-st') || '';
      kbFetchAll();
      return;
    }
    var facetBtn = ev.target.closest ? ev.target.closest('[data-kb-facet]') : null;
    if(facetBtn){
      var fk = facetBtn.getAttribute('data-kb-facet');
      var fv = facetBtn.getAttribute('data-kb-val') || '';
      kbState[fk] = fv;
      if(fk === 'category' || fk === 'status') kbFetchAll();
      else kbRender();
      return;
    }
    var openCard = ev.target.closest ? ev.target.closest('[data-kb-open-card]') : null;
    if(openCard){
      var cid = openCard.getAttribute('data-kb-open-card');
      kbSaveTab('cards');
      kbState.editing = null;
      kbFetchDetail(cid);
      return;
    }
    var gnode = ev.target.closest ? ev.target.closest('[data-kb-graph-node]') : null;
    if(gnode){
      if(kbState.graphDragged){ kbState.graphDragged = false; return; }
      kbSaveTab('cards');
      kbState.editing = null;
      kbFetchDetail(gnode.getAttribute('data-kb-graph-node'));
      return;
    }
    var cpBtn = ev.target.closest ? ev.target.closest('[data-kb-copy]') : null;
    if(cpBtn){
      kbCopyText(cpBtn.getAttribute('data-kb-copy') || '');
      return;
    }
    var actBtn = ev.target.closest ? ev.target.closest('[data-kb-act]') : null;
    if(!actBtn) return;
    var act = actBtn.getAttribute('data-kb-act');
    var eid = actBtn.getAttribute('data-kb-id') || '';
    var entries = (kbState.data && kbState.data.entries) || [];
    var entry = entries.filter(function(x){ return x.id === eid; })[0];

    if(act === 'refresh'){ kbFetchAll(true); return; }
    if(act === 'toggle-episodes'){ kbState.showEpisodes = !kbState.showEpisodes; kbRender(); return; }
    if(act === 'g-zoom-in' && kbState.graphCtrl){ kbState.graphCtrl.zoomIn(); return; }
    if(act === 'g-zoom-out' && kbState.graphCtrl){ kbState.graphCtrl.zoomOut(); return; }
    if(act === 'g-fit' && kbState.graphCtrl){ kbState.graphCtrl.fit(); return; }
    if(act === 'g-reset' && kbState.graphCtrl){ kbState.graphCtrl.reset(); return; }
    if(act === 'close-drawer'){ kbState.selectedId = ''; kbState.detail = null; kbRender(); return; }
    if(act === 'heal-run' || act === 'heal-dry'){
      postBoard('kb/heal', {project: kbState.project, dryRun: act === 'heal-dry'}, 30000).then(function(res){
        if(res.ok && res.body && res.body.job){
          kbState.healJob = res.body.job;
          kbRender();
          kbPollHeal(res.body.job.id);
        }else if(typeof logOp === 'function'){
          logOp((res.body && res.body.error) || kbT('启动自愈失败', 'Heal failed'), true);
        }
      });
      return;
    }
    if(act === 'copy-brief'){
      var pre = kbEl('kb-brief-pre');
      if(pre) kbCopyText(pre.textContent || '');
      return;
    }
    if(act === 'new-card'){
      kbState.editing = {projectKey: kbState.project || '_global', category: 'architecture_rule', title: '', summary: '', body: '', fileRefs: [], tags: [], pinned: false};
      kbSaveTab('cards');
      kbRender();
      return;
    }
    if(act === 'new-from-gap'){
      var gt = actBtn.getAttribute('data-kb-title') || '';
      kbState.editing = {projectKey: kbState.project || '_global', category: 'architecture_rule', title: gt, summary: '', body: '', fileRefs: [], tags: ['from-gap'], pinned: false, fromGap: gt};
      kbSaveTab('cards');
      kbRender();
      return;
    }
    if(act === 'dismiss-gap'){
      kbPost('gap/resolve', {project: kbState.project, query: actBtn.getAttribute('data-kb-title') || '', action: 'dismiss'}, kbT('已忽略该缺口', 'Gap dismissed'));
      return;
    }
    if(act === 'dismiss-all-gaps'){
      if(!window.confirm(kbT('确定忽略收件箱中的全部零命中缺口？若后续再次检索且未命中会自动重新提醒。', 'Dismiss all zero-hit gaps?'))) return;
      kbPost('gap/resolve', {project: kbState.project, all: true, action: 'dismiss'}, kbT('已批量忽略全部缺口', 'All gaps dismissed'));
      return;
    }
    if(act === 'trim-episodes'){
      kbPost('episodes/trim', {project: kbState.project}, kbT('已精简超额流水，信噪比已提升', 'Episodes trimmed'));
      return;
    }
    if(act === 'ai-fill-gap'){
      var gq = actBtn.getAttribute('data-kb-title') || '';
      actBtn.disabled = true;
      actBtn.textContent = kbT('起草中…', 'Drafting…');
      postBoard('kb/gap/draft', {project: kbState.project, query: gq}, 45000).then(function(res){
        actBtn.disabled = false;
        var b = res && res.body;
        if(res && res.ok && b && b.relevant && b.draft){
          kbState.editing = Object.assign({projectKey: kbState.project || '_global', fromGap: gq}, b.draft);
          kbSaveTab('cards'); kbRender();
          if(typeof logOp === 'function') logOp(kbT('已基于仓库代码起草知识卡草稿，请核对后保存', 'Drafted card from repo'));
        }else if(b && b.alreadyCovered){
          if(typeof logOp === 'function') logOp(b.reason || kbT('已有知识卡覆盖该缺口', 'Already covered'));
          kbFetchAll(true);
        }else if(res && res.ok && b && b.relevant === false){
          if(window.confirm((b.reason || kbT('与当前项目关联度低，是否忽略该缺口？', 'Irrelevant gap, dismiss?')) + '\n\n' + kbT('点击确定立即忽略。', 'Click OK to dismiss.'))) kbPost('gap/resolve', {project: kbState.project, query: gq, action: 'dismiss', reason: b.reason || ''}, kbT('已忽略该缺口', 'Gap dismissed'));
          else kbRender();
        }else if(typeof logOp === 'function'){
          logOp((b && b.error) || kbT('AI 起草失败', 'Draft failed'), true);
          kbRender();
        }
      });
      return;
    }
    if(act === 'edit' && entry){ kbState.editing = Object.assign({}, entry); kbRender(); return; }
    if(act === 'cancel-edit'){ kbState.editing = null; kbRender(); return; }
    if(act === 'save-card'){
      var ed = kbState.editing || {};
      var refs = (kbEl('kb-ed-refs').value || '').split(',').map(function(s){ return s.trim(); }).filter(Boolean);
      var tags = (kbEl('kb-ed-tags').value || '').split(',').map(function(s){ return s.trim(); }).filter(Boolean);
      kbPost('entry/save', {
        id: ed.id || '',
        projectKey: kbEl('kb-ed-proj').value.trim() || kbState.project,
        category: kbEl('kb-ed-cat').value,
        title: kbEl('kb-ed-title').value.trim(),
        summary: kbEl('kb-ed-summary').value.trim(),
        body: kbEl('kb-ed-body').value.trim(),
        fileRefs: refs, tags: tags, pinned: !!kbEl('kb-ed-pin').checked,
        status: ed.status || 'active',
        fromGap: ed.fromGap || ''
      }, kbT('知识卡已保存', 'Card saved')).then(function(r){
        if(r && r.ok !== false){ kbState.editing = null; kbRender(); }
      });
      return;
    }
    if(act === 'pin' && entry){
      kbPost('entry/save', Object.assign({}, entry, {pinned: !entry.pinned}), kbT('已更新 Pin', 'Pin updated'));
      return;
    }
    if(act === 'promote'){
      var targetPromote = entry || {id: eid, projectKey: kbState.project};
      kbPost('entry/save', Object.assign({}, targetPromote, {status: 'active', freshness: 'fresh'}), kbT('已采纳为生效知识', 'Promoted'));
      return;
    }
    if(act === 'verify-fresh'){
      var targetVer = entry || {id: eid, projectKey: kbState.project};
      kbPost('entry/save', Object.assign({}, targetVer, {status: 'active', freshness: 'fresh', staleReason: ''}), kbT('已核验为有效', 'Verified fresh'));
      return;
    }
    if(act === 'deprecate'){
      var targetDep = entry || {id: eid, projectKey: kbState.project};
      kbPost('entry/save', Object.assign({}, targetDep, {status: 'stale', freshness: 'deprecated'}), kbT('已标记废弃', 'Deprecated'));
      return;
    }
    if(act === 'merge'){
      var intoId = actBtn.getAttribute('data-kb-into') || '';
      kbPost('merge', {project: kbState.project, id: eid, intoId: intoId}, kbT('已合并重复知识卡', 'Merged cards'));
      return;
    }
    if(act === 'archive'){
      var targetArch = entry || {id: eid, projectKey: kbState.project, status: 'active'};
      if(targetArch.status === 'archived') kbPost('entry/save', {id: eid, projectKey: targetArch.projectKey, delete: true}, kbT('已删除', 'Deleted'));
      else kbPost('entry/save', Object.assign({}, targetArch, {status: 'archived'}), kbT('已归档', 'Archived'));
      return;
    }
    if(act === 'curate-dry' || act === 'curate-one'){
      kbPost('curate', {project: kbState.project, dryRun: act === 'curate-dry'}, kbT('治理完成', 'Curation finished'));
      return;
    }
    if(act === 'rollback'){
      if(!window.confirm(kbT('确定回滚到此快照？当前未快照改动将被覆盖。', 'Rollback to this snapshot?'))) return;
      kbPost('rollback', {project: kbState.project, snapshotId: actBtn.getAttribute('data-kb-snap')}, kbT('已回滚快照', 'Rolled back'));
      return;
    }
    if(act === 'rebuild'){ kbPost('rebuild', {project: kbState.project}, kbT('索引已重建', 'Index rebuilt')); return; }
    if(act === 'distill-episodes'){ kbPost('govern', {project: kbState.project, action: 'distill_episodes'}, kbT('已完成流水提炼', 'Episodes distilled')); return; }
    if(act === 'prune-ghosts'){ kbPost('govern', {project: kbState.project, action: 'prune_ghost_projects'}, kbT('已清理幽灵项目', 'Ghost projects pruned')); return; }
    if(act === 'browse-root'){
      postBoard('projects/browse-dir', {title: kbT('选择知识库根目录', 'Select KB Root'), initialDir: kbEl('kb-cfg-root').value || ''}, 120000).then(function(res){
        if(res.ok && res.body && res.body.path) kbEl('kb-cfg-root').value = res.body.path;
      });
      return;
    }
    if(act === 'save-config'){
      kbPost('config', {
        storageRoot: kbEl('kb-cfg-root').value.trim(),
        migrateExisting: !!kbEl('kb-cfg-migrate').checked,
        mirrorToProjectRepo: !!kbEl('kb-cfg-mirror').checked,
        scheduleEnabled: !!kbEl('kb-cfg-sched-on').checked,
        scheduleTime: kbEl('kb-cfg-time').value.trim(),
        llmMode: kbEl('kb-cfg-llmmode').value,
        providerId: kbEl('kb-cfg-provider').value,
        maxTokensPerRun: Number(kbEl('kb-cfg-tokens').value || 16000),
        maxActiveEntries: Number(kbEl('kb-cfg-maxentries').value || 120),
        autonomyMode: kbEl('kb-cfg-autonomy') ? kbEl('kb-cfg-autonomy').value : 'semi_auto',
        autoEvolveEnabled: kbEl('kb-cfg-autoevolve') ? !!kbEl('kb-cfg-autoevolve').checked : true,
        autoEvolveCooldownSec: Number((kbEl('kb-cfg-cooldown') && kbEl('kb-cfg-cooldown').value) || 300),
        autoPromoteMinCorroborations: Number((kbEl('kb-cfg-corrob') && kbEl('kb-cfg-corrob').value) || 2)
      }, kbT('配置已保存', 'Config saved'));
      return;
    }
  });
}

if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', kbBind);
else kbBind();
})();
