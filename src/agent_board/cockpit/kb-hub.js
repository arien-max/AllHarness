/* AllHarness Knowledge Base Hub: self-mounting view for L0/L1/L2 KB, nightly curation & storage config */
(function(){
'use strict';

var kbState = {
  mounted: false,
  tab: 'wiki',
  project: '',
  category: '',
  status: '',
  query: '',
  loading: false,
  data: null,
  expanded: {},
  editing: null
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
    pitfall_fix: kbT('排障配方', 'Pitfall Fix')
  };
  return map[cat] || cat;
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

function kbFetchOverview(){
  kbState.loading = true;
  if(typeof gpIsLocked === 'function' && gpIsLocked()){
    kbState.project = gpGetProject();
  }
  var qs = [];
  if(kbState.project) qs.push('project=' + encodeURIComponent(kbState.project));
  if(kbState.category) qs.push('category=' + encodeURIComponent(kbState.category));
  if(kbState.status) qs.push('status=' + encodeURIComponent(kbState.status));
  if(kbState.query) qs.push('q=' + encodeURIComponent(kbState.query));
  return fetchJson('/_board/api/kb/overview' + (qs.length ? '?' + qs.join('&') : ''), {headers: headers()}, 10000)
    .then(function(res){
      kbState.loading = false;
      if(res.ok && res.body && res.body.ok){
        kbState.data = res.body;
        if(!kbState.project) kbState.project = res.body.projectKey || '_global';
        var badge = kbEl('nb-kb');
        if(badge && res.body.brief && res.body.brief.stats){
          badge.textContent = String(res.body.brief.stats.active || 0);
        }
        kbRender();
      }else{
        var msg = (res.body && res.body.error) || res.error || kbT('加载知识库失败', 'Failed to load KB');
        if(typeof logOp === 'function') logOp(msg, true);
      }
      return res;
    });
}

function kbPost(route, payload, msgOk){
  return postBoard('kb/' + route, payload, 45000).then(function(res){
    var b = res.body || {};
    if(res.ok && b.ok){
      if(typeof logOp === 'function' && msgOk) logOp(msgOk);
      return kbFetchOverview();
    }else{
      var err = b.error || ('HTTP ' + res.status);
      if(typeof logOp === 'function') logOp(err, true);
    }
    return res;
  });
}

function kbRenderCards(d){
  var entries = d.entries || [];
  var cats = ['', 'user_habit', 'hotspot', 'backtest_workflow', 'architecture_rule', 'pitfall_fix'];
  var statuses = ['', 'active', 'candidate', 'stale', 'archived'];
  var html = '<div class="kb-toolbar">' +
    '<input class="kb-search" id="kb-q-input" type="search" value="' + kbEsc(kbState.query) + '" placeholder="' + kbEsc(kbT('混合检索（中英文 / 文件名 / 错误码）…', 'Hybrid search (CJK / symbol / file)…')) + '">' +
    '<select id="kb-cat-sel">' + cats.map(function(c){
      return '<option value="' + kbEsc(c) + '"' + (c === kbState.category ? ' selected' : '') + '>' + kbEsc(c ? kbCatLabel(c) : kbT('全部分类', 'All Categories')) + '</option>';
    }).join('') + '</select>' +
    '<select id="kb-st-sel">' + statuses.map(function(s){
      return '<option value="' + kbEsc(s) + '"' + (s === kbState.status ? ' selected' : '') + '>' + kbEsc(s || kbT('全部状态', 'All Status')) + '</option>';
    }).join('') + '</select>' +
    '<button class="btn sm primary" type="button" data-kb-act="new-card">' + kbEsc(kbT('+ 新增知识卡', '+ New Card')) + '</button>' +
    '</div>';

  if(!entries.length){
    html += '<div class="empty">' + kbEsc(kbT('当前条件下暂无知识卡。可点击「新增知识卡」或触发一次治理自动沉淀。', 'No cards yet. Add one or run curation.')) + '</div>';
    return html;
  }

  html += '<div class="kb-grid">';
  entries.forEach(function(e){
    var open = !!kbState.expanded[e.id];
    var refs = (e.fileRefs || []).slice(0, 4).map(function(r){ return '<span class="kb-ref">' + kbEsc(r) + '</span>'; }).join('');
    html += '<article class="kb-card' + (e.pinned ? ' pinned' : '') + '">' +
      '<div class="kb-card-top"><div class="kb-badges">' +
        '<span class="kb-badge cat">' + kbEsc(kbCatLabel(e.category)) + '</span>' +
        (e.pinned ? '<span class="kb-badge pin">PIN</span>' : '') +
        (e.status !== 'active' ? '<span class="kb-badge ' + kbEsc(e.status) + '">' + kbEsc(e.status) + '</span>' : '') +
      '</div><span class="dim mono" style="font-size:11px">' + kbEsc(e.id) + '</span></div>' +
      '<div class="kb-card-title">' + kbEsc(e.title) + '</div>' +
      '<div class="kb-card-summary">' + kbEsc(e.summary) + '</div>' +
      (refs ? '<div class="kb-refs">' + refs + '</div>' : '') +
      (open ? '<div class="kb-card-body">' + kbEsc(e.body || '') + '</div>' : '') +
      '<div class="kb-card-foot"><span>' + kbEsc((e.sourceHarness || 'gateway') + ' · conf ' + Math.round((e.confidence || 0.7) * 100) + '% · hits ' + (e.hitCount || 0) + ' · 👍' + (e.usefulCount || 0)) + '</span>' +
      '<div class="kb-actions">' +
        '<button class="btn sm" type="button" data-kb-act="toggle" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(open ? kbT('收起', 'Hide') : kbT('详情', 'Read')) + '</button>' +
        '<button class="btn sm" type="button" data-kb-act="pin" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(e.pinned ? kbT('解锁', 'Unpin') : 'Pin') + '</button>' +
        (e.status !== 'active' ? '<button class="btn sm" type="button" data-kb-act="promote" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(kbT('采纳', 'Promote')) + '</button>' : '') +
        '<button class="btn sm" type="button" data-kb-act="edit" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(kbT('编辑', 'Edit')) + '</button>' +
        '<button class="btn sm" type="button" data-kb-act="archive" data-kb-id="' + kbEsc(e.id) + '">' + kbEsc(e.status === 'archived' ? kbT('删除', 'Delete') : kbT('归档', 'Archive')) + '</button>' +
      '</div></div></article>';
  });
  html += '</div>';
  return html;
}

function kbRenderBrief(d){
  var b = d.brief || {};
  var tok = b.estimatedTokens || 0;
  var pct = Math.min(100, Math.round((tok / 300) * 100));
  var hotspots = b.hotspots || [];
  return '<div class="kb-two-col">' +
    '<div class="kb-panel">' +
      '<div class="card-head"><div class="card-title">' + kbEsc(kbT('L0 极简名片（Agent 开局注入）', 'L0 Compact Brief (<=300 tok)')) + '</div>' +
      '<button class="btn sm" type="button" data-kb-act="copy-brief">' + kbEsc(kbT('复制名片', 'Copy Brief')) + '</button></div>' +
      '<div class="kb-sub">' + kbEsc(kbT('当前预估 Token：', 'Estimated Tokens: ')) + tok + ' / 300</div>' +
      '<div class="kb-meter"><span style="width:' + pct + '%"></span></div>' +
      '<pre class="kb-pre" id="kb-brief-pre">' + kbEsc(b.markdown || '') + '</pre>' +
    '</div>' +
    '<div class="kb-panel">' +
      '<div class="card-head"><div class="card-title">' + kbEsc(kbT('Git 30天高频修改热点', '30-Day Git Hotspots')) + '</div>' +
      '<button class="btn sm" type="button" data-kb-act="rebuild">' + kbEsc(kbT('刷新热点 & 索引', 'Refresh Hotspots')) + '</button></div>' +
      (hotspots.length ? hotspots.map(function(h){
        return '<div class="kb-row"><div><b>' + kbEsc(h.title) + '</b><div class="dim" style="font-size:11px">' + kbEsc(h.summary) + '</div></div><span class="kb-badge cat">' + kbEsc(h.id) + '</span></div>';
      }).join('') : '<div class="empty">' + kbEsc(kbT('暂无热点记录，点击右上角「刷新热点 & 索引」立即生成。', 'No hotspots yet. Click refresh to scan git log.')) + '</div>') +
    '</div></div>';
}

function kbRenderCurate(d){
  var sched = d.scheduler || {};
  var runs = d.runs || [];
  var snaps = d.snapshots || [];
  return '<div class="kb-panel">' +
    '<div class="card-head"><div><div class="card-title">' + kbEsc(kbT('夜间自我治理 & 快照回滚', 'Sleep-Time Curation & Rollback')) + '</div>' +
    '<div class="kb-sub">' + kbEsc(kbT('定时策略：', 'Schedule: ') + (sched.enabled ? (sched.scheduleTime || '03:30') : kbT('已关闭', 'Disabled')) + ' · ' + kbT('上次夜间：', 'Last nightly: ') + (sched.lastNightlyDate || '--')) + '</div></div>' +
    '<div class="kb-controls">' +
      '<button class="btn sm" type="button" data-kb-act="curate-dry">' + kbEsc(kbT('预览治理 (Dry-Run)', 'Dry-Run')) + '</button>' +
      '<button class="btn sm primary" type="button" data-kb-act="curate-one">' + kbEsc(kbT('立即治理当前项目', 'Curate Project')) + '</button>' +
      '<button class="btn sm" type="button" data-kb-act="curate-all"' + ((typeof gpIsLocked === 'function' && gpIsLocked()) ? (' disabled data-global-locked="1" title="' + kbEsc(gpLockTitle()) + '"') : '') + '>' + kbEsc(kbT('治理全部项目', 'Curate All')) + '</button>' +
    '</div></div>' +
    '<div class="kb-two-col">' +
      '<div><div class="kb-sub" style="margin-bottom:6px">' + kbEsc(kbT('最近治理记录', 'Recent Curation Runs')) + '</div>' +
      (runs.length ? runs.map(function(r){
        return '<div class="kb-row" style="margin-bottom:6px"><div><b>' + kbEsc(r.projectKey + ' · ' + r.trigger + ' (' + r.mode + ')') + '</b>' +
          '<div class="dim" style="font-size:11px">' + kbEsc(r.diffSummary || '') + (r.error ? ' · ' + r.error : '') + '</div></div>' +
          '<span class="dim mono" style="font-size:11px">' + kbEsc((r.finishedAt || r.startedAt || '').slice(5, 16)) + '</span></div>';
      }).join('') : '<div class="empty">' + kbEsc(kbT('尚无治理记录', 'No curation runs yet')) + '</div>') + '</div>' +
      '<div><div class="kb-sub" style="margin-bottom:6px">' + kbEsc(kbT('可回滚快照', 'Snapshots')) + '</div>' +
      (snaps.length ? snaps.map(function(s){
        return '<div class="kb-row" style="margin-bottom:6px"><div><b class="mono">' + kbEsc(s.snapshotId) + '</b><div class="dim" style="font-size:11px">' + kbEsc(s.createdAt + ' · ' + s.entryCount + ' entries') + '</div></div>' +
          '<button class="btn sm" type="button" data-kb-act="rollback" data-kb-snap="' + kbEsc(s.snapshotId) + '">' + kbEsc(kbT('回滚', 'Rollback')) + '</button></div>';
      }).join('') : '<div class="empty">' + kbEsc(kbT('暂无快照', 'No snapshots')) + '</div>') + '</div>' +
    '</div></div>';
}

function kbRenderConfig(d){
  var cfg = d.config || {};
  var providers = d.providers || [];
  return '<div class="kb-panel">' +
    '<div class="card-head"><div class="card-title">' + kbEsc(kbT('知识库存储路径与凌晨治理配置', 'Storage Location & Nightly Config')) + '</div>' +
    '<div class="kb-sub">' + kbEsc(kbT('未自定义时默认落盘在 C 盘用户目录：', 'Default if unset (C: user home): ') + (cfg.defaultStorageRoot || '')) + '</div></div>' +
    '<div class="kb-form-grid">' +
      '<label class="kb-field wide">' + kbEsc(kbT('知识库根目录（可自由选择 D 盘等任意目录）', 'Knowledge Base Root Directory')) +
        '<div style="display:flex;gap:8px"><input id="kb-cfg-root" type="text" value="' + kbEsc(cfg.storageRoot || '') + '">' +
        '<button class="btn sm" type="button" data-kb-act="browse-root">' + kbEsc(kbT('浏览目录', 'Browse')) + '</button></div></label>' +
      '<label class="kb-field"><input id="kb-cfg-migrate" type="checkbox" checked style="width:auto;margin-right:6px">' + kbEsc(kbT('修改目录时自动迁移已有 Markdown 知识库', 'Migrate existing KB files when root changes')) + '</label>' +
      '<label class="kb-field"><input id="kb-cfg-mirror" type="checkbox"' + (cfg.mirrorToProjectRepo ? ' checked' : '') + ' style="width:auto;margin-right:6px">' + kbEsc(kbT('同步镜像一份到各项目 .flowops/kb/', 'Mirror active markdown to <repo>/.flowops/kb/')) + '</label>' +
      '<label class="kb-field"><input id="kb-cfg-sched-on" type="checkbox"' + (cfg.scheduleEnabled !== false ? ' checked' : '') + ' style="width:auto;margin-right:6px">' + kbEsc(kbT('启用每天凌晨定时自我治理', 'Enable nightly auto-curation')) + '</label>' +
      '<label class="kb-field">' + kbEsc(kbT('凌晨执行时间 (HH:MM)', 'Nightly Time (HH:MM)')) + '<input id="kb-cfg-time" type="text" value="' + kbEsc(cfg.scheduleTime || '03:30') + '"></label>' +
      '<label class="kb-field">' + kbEsc(kbT('治理模型策略', 'Curator LLM Mode')) +
        '<select id="kb-cfg-llmmode">' +
          '<option value="auto"' + (cfg.llmMode === 'auto' ? ' selected' : '') + '>' + kbEsc(kbT('自动复用网关压缩模型（无配置则0-LLM）', 'Auto (reuse compressor API / fallback 0-LLM)')) + '</option>' +
          '<option value="provider"' + (cfg.llmMode === 'provider' ? ' selected' : '') + '>' + kbEsc(kbT('指定 API Provider', 'Specific Provider')) + '</option>' +
          '<option value="structural"' + (cfg.llmMode === 'structural' ? ' selected' : '') + '>' + kbEsc(kbT('纯 0-LLM 结构化治理', 'Pure 0-LLM Structural')) + '</option>' +
        '</select></label>' +
      '<label class="kb-field">' + kbEsc(kbT('指定 Provider（仅 provider 模式生效）', 'Provider (when mode=provider)')) +
        '<select id="kb-cfg-provider"><option value="">--</option>' + providers.map(function(p){
          return '<option value="' + kbEsc(p.id) + '"' + (p.id === cfg.providerId ? ' selected' : '') + '>' + kbEsc((p.name || p.id) + ' (' + (p.model || '') + ')') + '</option>';
        }).join('') + '</select></label>' +
      '<label class="kb-field">' + kbEsc(kbT('单项目单次治理 Token 上限', 'Max Tokens Per Run')) + '<input id="kb-cfg-tokens" type="number" value="' + kbEsc(cfg.maxTokensPerRun || 16000) + '"></label>' +
      '<label class="kb-field">' + kbEsc(kbT('单项目最大活跃卡数', 'Max Active Entries')) + '<input id="kb-cfg-maxentries" type="number" value="' + kbEsc(cfg.maxActiveEntries || 120) + '"></label>' +
    '</div>' +
    '<div class="kb-controls" style="margin-top:6px">' +
      '<button class="btn primary" type="button" data-kb-act="save-config">' + kbEsc(kbT('保存配置', 'Save Config')) + '</button>' +
      '<button class="btn" type="button" data-kb-act="rebuild">' + kbEsc(kbT('从 Markdown 重建 SQLite 索引', 'Rebuild SQLite Index')) + '</button>' +
    '</div></div>';
}

function kbRenderEditor(){
  var ed = kbState.editing;
  if(!ed) return '';
  var cats = ['user_habit', 'hotspot', 'backtest_workflow', 'architecture_rule', 'pitfall_fix'];
  return '<div class="kb-panel">' +
    '<div class="card-head"><div class="card-title">' + kbEsc(ed.id ? kbT('编辑知识卡 · ', 'Edit Card · ') + ed.id : kbT('新增知识卡', 'New Knowledge Card')) + '</div>' +
    '<button class="btn sm" type="button" data-kb-act="cancel-edit">' + kbEsc(kbT('取消', 'Cancel')) + '</button></div>' +
    '<div class="kb-form-grid">' +
      '<label class="kb-field">' + kbEsc(kbT('作用域/项目', 'Project Scope')) + '<input id="kb-ed-proj" type="text" value="' + kbEsc((typeof gpIsLocked === 'function' && gpIsLocked()) ? gpGetProject() : (ed.projectKey || kbState.project || '_global')) + '"' + ((typeof gpIsLocked === 'function' && gpIsLocked()) ? (' disabled data-global-locked="1" title="' + kbEsc(gpLockTitle()) + '"') : '') + '></label>' +
      '<label class="kb-field">' + kbEsc(kbT('分类', 'Category')) + '<select id="kb-ed-cat">' + cats.map(function(c){
        return '<option value="' + c + '"' + (c === ed.category ? ' selected' : '') + '>' + kbEsc(kbCatLabel(c)) + '</option>';
      }).join('') + '</select></label>' +
      '<label class="kb-field wide">' + kbEsc(kbT('标题 (<=120字)', 'Title')) + '<input id="kb-ed-title" type="text" value="' + kbEsc(ed.title || '') + '"></label>' +
      '<label class="kb-field wide">' + kbEsc(kbT('一句话摘要 (L1检索展示, <=240字)', 'One-line Summary')) + '<input id="kb-ed-summary" type="text" value="' + kbEsc(ed.summary || '') + '"></label>' +
      '<label class="kb-field wide">' + kbEsc(kbT('正文详情 (L2按需加载, <=1600字)', 'Body Details')) + '<textarea id="kb-ed-body" rows="5">' + kbEsc(ed.body || '') + '</textarea></label>' +
      '<label class="kb-field">' + kbEsc(kbT('关联文件 (逗号分隔)', 'File Refs (comma-sep)')) + '<input id="kb-ed-refs" type="text" value="' + kbEsc((ed.fileRefs || []).join(', ')) + '"></label>' +
      '<label class="kb-field">' + kbEsc(kbT('标签 (逗号分隔)', 'Tags (comma-sep)')) + '<input id="kb-ed-tags" type="text" value="' + kbEsc((ed.tags || []).join(', ')) + '"></label>' +
      '<label class="kb-field"><input id="kb-ed-pin" type="checkbox"' + (ed.pinned ? ' checked' : '') + ' style="width:auto;margin-right:6px">' + kbEsc(kbT('Pin 锁定（夜间治理不可覆盖）', 'Pin Lock')) + '</label>' +
    '</div>' +
    '<div class="kb-controls"><button class="btn primary" type="button" data-kb-act="save-card">' + kbEsc(kbT('保存知识卡', 'Save Card')) + '</button></div>' +
  '</div>';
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
  var cfg = d.config || {};
  var tabs = [
    ['wiki', kbT('项目知识库 (Wiki)', 'Project Wiki')],
    ['cards', kbT('原子知识卡', 'Cards')],
    ['brief', kbT('L0 名片 & 热点', 'L0 Brief & Hotspots')],
    ['curate', kbT('凌晨治理 & 回滚', 'Curation & Snapshots')],
    ['config', kbT('存储路径 & 设置', 'Storage & Settings')]
  ];

  var header = '<div class="kb-header">' +
    '<div class="kb-title-wrap"><div class="kb-title">' + kbEsc(kbT('AllHarness 轻量级开发知识库', 'AllHarness Lightweight Knowledge Base')) + '</div>' +
    '<div class="kb-sub">' + kbEsc(kbT('存储目录：', 'Storage: ') + (cfg.storageRoot || '')) + '</div></div>' +
    '<div class="kb-controls">' +
      '<select id="kb-proj-sel"' + (gp ? (' disabled data-global-locked="1" title="' + kbEsc(gpLockTitle(gp)) + '"') : '') + '>' + projects.map(function(p){
        return '<option value="' + kbEsc(p.key) + '"' + (p.key === kbState.project ? ' selected' : '') + '>' + kbEsc(p.label || p.key) + '</option>';
      }).join('') + '</select>' +
      '<button class="btn sm" type="button" data-kb-act="refresh">' + kbEsc(kbT('刷新', 'Refresh')) + '</button>' +
    '</div></div>' +
    '<div class="kb-tabs">' + tabs.map(function(t){
      return '<button type="button" class="kb-tab' + (kbState.tab === t[0] ? ' active' : '') + '" data-kb-tab="' + t[0] + '">' + kbEsc(t[1]) + '</button>';
    }).join('') + '</div>';

  var body = kbState.editing ? kbRenderEditor() : (
    kbState.tab === 'wiki' ? '<div id="kb-wiki-mount"></div>' :
    kbState.tab === 'cards' ? kbRenderCards(d) :
    kbState.tab === 'brief' ? kbRenderBrief(d) :
    kbState.tab === 'curate' ? kbRenderCurate(d) : kbRenderConfig(d)
  );
  root.innerHTML = '<div class="kb-shell">' + header + body + '</div>';
  if(!kbState.editing && kbState.tab === 'wiki' && typeof window.kbNotebookMount === 'function'){
    window.kbNotebookMount(kbEl('kb-wiki-mount'), {project: kbState.project, providers: d.providers || []});
  }
}

function kbBind(){
  kbEnsureMount();
  window.addEventListener('cockpit:viewchange', function(ev){
    if(ev && ev.detail && ev.detail.view === 'kb') kbFetchOverview();
  });
  window.addEventListener('cockpit:projectchange', function(ev){
    var gp = (ev && ev.detail && ev.detail.project) || '';
    if(gp) kbState.project = gp;
    kbState.editing = null;
    if(typeof state !== 'undefined' && state.view === 'kb') kbFetchOverview();
    else if(kbState.data) kbRender();
  });
  var langBtn = kbEl('lang-toggle');
  if(langBtn) langBtn.addEventListener('click', function(){ setTimeout(kbRender, 20); });

  document.addEventListener('change', function(ev){
    var el = ev.target;
    if(!el) return;
    if(el.id === 'kb-proj-sel'){
      if(typeof gpIsLocked === 'function' && gpIsLocked()){ kbRender(); return; }
      kbState.project = el.value; kbState.editing = null; kbFetchOverview();
    }
    if(el.id === 'kb-cat-sel'){ kbState.category = el.value; kbFetchOverview(); }
    if(el.id === 'kb-st-sel'){ kbState.status = el.value; kbFetchOverview(); }
  });

  document.addEventListener('keydown', function(ev){
    if(ev.key === 'Enter' && ev.target && ev.target.id === 'kb-q-input'){
      kbState.query = ev.target.value.trim();
      kbFetchOverview();
    }
  });

  document.addEventListener('click', function(ev){
    var tabBtn = ev.target.closest('[data-kb-tab]');
    if(tabBtn){
      kbState.tab = tabBtn.getAttribute('data-kb-tab');
      kbState.editing = null;
      kbRender();
      return;
    }
    var actEl = ev.target.closest('[data-kb-act]');
    if(!actEl) return;
    var act = actEl.getAttribute('data-kb-act');
    var eid = actEl.getAttribute('data-kb-id') || '';
    var entries = (kbState.data && kbState.data.entries) || [];
    var card = entries.find(function(x){ return x.id === eid; });

    if(act === 'refresh'){ kbFetchOverview(); return; }
    if(act === 'toggle'){ kbState.expanded[eid] = !kbState.expanded[eid]; kbRender(); return; }
    if(act === 'new-card'){ kbState.editing = {projectKey: kbState.project || '_global', category: 'user_habit', pinned: true}; kbRender(); return; }
    if(act === 'edit' && card){ kbState.editing = Object.assign({}, card); kbRender(); return; }
    if(act === 'cancel-edit'){ kbState.editing = null; kbRender(); return; }

    if(act === 'save-card'){
      var ed = kbState.editing || {};
      var proj = (kbEl('kb-ed-proj').value || '_global').trim();
      kbPost('entry/save', {
        id: ed.id || '',
        scope: proj === '_global' ? 'global' : 'project',
        projectKey: proj,
        category: kbEl('kb-ed-cat').value,
        title: kbEl('kb-ed-title').value.trim(),
        summary: kbEl('kb-ed-summary').value.trim(),
        body: kbEl('kb-ed-body').value.trim(),
        fileRefs: kbEl('kb-ed-refs').value,
        tags: kbEl('kb-ed-tags').value,
        pinned: !!kbEl('kb-ed-pin').checked,
        status: ed.status || 'active'
      }, kbT('知识卡已保存', 'Card saved')).then(function(){ kbState.editing = null; kbRender(); });
      return;
    }

    if(act === 'pin' && card){
      kbPost('entry/save', Object.assign({}, card, {pinned: !card.pinned}), kbT('Pin 状态已更新', 'Pin updated'));
      return;
    }
    if(act === 'promote' && card){
      kbPost('entry/save', Object.assign({}, card, {status: 'active'}), kbT('已采纳为活跃知识', 'Promoted to active'));
      return;
    }
    if(act === 'archive' && card){
      var payload = card.status === 'archived' ? {id: card.id, delete: true} : Object.assign({}, card, {status: 'archived'});
      kbPost('entry/save', payload, card.status === 'archived' ? kbT('已删除知识卡', 'Card deleted') : kbT('已归档知识卡', 'Card archived'));
      return;
    }
    if(act === 'copy-brief'){
      var pre = kbEl('kb-brief-pre');
      if(pre && navigator.clipboard){ navigator.clipboard.writeText(pre.textContent || ''); if(typeof logOp === 'function') logOp(kbT('已复制 L0 名片', 'L0 brief copied')); }
      return;
    }
    if(act === 'curate-dry'){ kbPost('curate', {project: kbState.project, dryRun: true}, kbT('Dry-Run 预览完成', 'Dry-run finished')); return; }
    if(act === 'curate-one'){ kbPost('curate', {project: kbState.project, dryRun: false}, kbT('项目知识库治理完成', 'Project curated')); return; }
    if(act === 'curate-all'){ kbPost('curate', {all: true, dryRun: false}, kbT('全项目治理完成', 'All projects curated')); return; }
    if(act === 'rebuild'){ kbPost('rebuild', {project: kbState.project}, kbT('索引与热点已刷新', 'Index rebuilt')); return; }
    if(act === 'rollback'){
      var snapId = actEl.getAttribute('data-kb-snap') || '';
      kbPost('rollback', {project: kbState.project, snapshotId: snapId}, kbT('已回滚到快照 ' + snapId, 'Rolled back to ' + snapId));
      return;
    }
    if(act === 'browse-root' && typeof openFolderPicker === 'function'){
      openFolderPicker((kbEl('kb-cfg-root').value || '').trim(), {
        mode: 'skill',
        onPick: function(picked){ if(kbEl('kb-cfg-root')) kbEl('kb-cfg-root').value = picked; }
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
        maxTokensPerRun: parseInt(kbEl('kb-cfg-tokens').value || '16000', 10),
        maxActiveEntries: parseInt(kbEl('kb-cfg-maxentries').value || '120', 10)
      }, kbT('知识库配置已保存', 'KB config saved'));
      return;
    }
  });
}

if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', kbBind);
else kbBind();
})();
