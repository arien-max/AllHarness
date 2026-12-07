/* Client Skills Hub: two-pane workbench, shared strip, per-client navigation, custom dir import, and SKILL.md preview. */
(function(){
'use strict';

function shT(zh, en){
  return state.lang === 'zh' ? zh : en;
}

function shEnsureState(){
  if(typeof state.hubSkillView === 'undefined') state.hubSkillView = 'all';
  if(typeof state.hubSkillHarness === 'undefined') state.hubSkillHarness = '';
  if(typeof state.hubSkillRoot === 'undefined') state.hubSkillRoot = '';
  if(typeof state.hubSkillOrigin === 'undefined') state.hubSkillOrigin = '';
  if(typeof state.hubSkillShared === 'undefined') state.hubSkillShared = '';
  if(typeof state.hubSkillQ === 'undefined') state.hubSkillQ = '';
  if(typeof state.hubSkillPage === 'undefined') state.hubSkillPage = 1;
  if(typeof state.hubSkillReqId === 'undefined') state.hubSkillReqId = 0;
  if(typeof state.hubSkillTimer === 'undefined') state.hubSkillTimer = null;
  if(typeof state.hubSkillFollowup === 'undefined') state.hubSkillFollowup = null;
}

function shSkillQueryString(forceScan){
  shEnsureState();
  var parts = [
    'page=' + (state.hubSkillPage || 1),
    'pageSize=60'
  ];
  var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
  if(gp){
    parts.push('project=' + encodeURIComponent(gp));
    parts.push('origin=project');
  } else if(state.hubSkillOrigin){
    parts.push('origin=' + encodeURIComponent(state.hubSkillOrigin));
  }
  if(state.hubSkillQ) parts.push('q=' + encodeURIComponent(state.hubSkillQ));
  if(state.hubSkillHarness) parts.push('harness=' + encodeURIComponent(state.hubSkillHarness));
  if(state.hubSkillRoot) parts.push('root=' + encodeURIComponent(state.hubSkillRoot));
  if(state.hubSkillShared === '1' || state.hubSkillShared === '0'){
    parts.push('shared=' + state.hubSkillShared);
  }
  if(forceScan) parts.push('refresh=1');
  return parts.join('&');
}

function refreshHubSkills(forceScan){
  shEnsureState();
  var reqId = ++state.hubSkillReqId;
  var scanBtn = $('hub-scan-skills');
  if(forceScan && scanBtn){
    scanBtn.disabled = true;
    scanBtn.textContent = shT('扫描中…', 'Scanning…');
  }
  return fetchJson('/_board/api/skills/local?' + shSkillQueryString(forceScan), {headers: headers()}, forceScan ? 15000 : 8000)
    .then(function(res){
      if(reqId !== state.hubSkillReqId) return res;
      if(res.ok && res.body){
        state.hubSkills = res.body;
        renderHubSkills();
        if(res.body.scanning && !forceScan){
          clearTimeout(state.hubSkillFollowup);
          state.hubSkillFollowup = setTimeout(function(){ refreshHubSkills(false); }, 850);
        }
      }else{
        logOp((res.body && res.body.error) || res.error || shT('加载 Skills 失败', 'Failed to load skills'), true);
      }
      return res;
    })
    .finally(function(){
      if(scanBtn && reqId === state.hubSkillReqId){
        scanBtn.disabled = false;
        scanBtn.textContent = t('hub.scan');
      }
    });
}

function shOriginLabel(origin, projectKey){
  if(origin === 'custom') return shT('导入目录', 'Imported');
  if(origin === 'project') return (shT('项目: ', 'Project: ') + (projectKey || 'repo'));
  return shT('本机', 'User');
}

function shSyncControls(){
  var qEl = $('hub-skill-q'), clrEl = $('sh-q-clear'), shEl = $('hub-skill-shared'), orgEl = $('hub-skill-origin');
  if(qEl && qEl.value !== (state.hubSkillQ || '')) qEl.value = state.hubSkillQ || '';
  if(clrEl) clrEl.classList.toggle('show', !!(state.hubSkillQ || '').trim());
  if(shEl && shEl.value !== (state.hubSkillShared || '')) shEl.value = state.hubSkillShared || '';
  if(orgEl){
    var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
    if(typeof gpApplyLockState === 'function'){
      gpApplyLockState(orgEl, gp ? { value: 'project' } : { value: state.hubSkillOrigin || '', baseDisabled: false, unlockedTitle: '' });
    } else {
      orgEl.value = gp ? 'project' : (state.hubSkillOrigin || '');
      orgEl.disabled = !!gp;
    }
  }
}

function shRenderRail(hs){
  var rail = $('sh-rail');
  if(!rail) return;
  var totalAll = typeof hs.totalAll === 'number' ? hs.totalAll : (num(hs.total) || (hs.items || []).length);
  var sharedCount = typeof hs.sharedCount === 'number' ? hs.sharedCount : 0;
  var facets = hs.harnessFacets || [];
  var customRoots = hs.customRoots || [];

  var isSharedView = state.hubSkillView === 'shared' || (state.hubSkillShared === '1' && !state.hubSkillHarness && !state.hubSkillRoot);
  var isAllView = !isSharedView && !state.hubSkillHarness && !state.hubSkillRoot;

  var sec1 =
    '<div class="sh-rail-sec">' +
      '<div class="sh-rail-head"><span>' + esc(shT('视图', 'Views')) + '</span></div>' +
      '<button type="button" class="sh-rail-btn shared-tab' + (isSharedView ? ' active' : '') + '" data-sh-view="shared">' +
        '<span class="sh-rail-name"><span class="sh-rail-ico" style="--hc:var(--ok)">' + gatewayIcon('share') + '</span><span class="lbl">' + esc(shT('当前共享', 'Currently Shared')) + '</span></span>' +
        '<span class="sh-rail-badges"><span class="sh-cnt' + (sharedCount > 0 ? ' ok' : '') + '">' + num(sharedCount) + '</span></span>' +
      '</button>' +
      '<button type="button" class="sh-rail-btn' + (isAllView ? ' active' : '') + '" data-sh-view="all">' +
        '<span class="sh-rail-name"><span class="sh-rail-ico">' + gatewayIcon('grid') + '</span><span class="lbl">' + esc(shT('全部 Skills', 'All Skills')) + '</span></span>' +
        '<span class="sh-rail-badges"><span class="sh-cnt">' + num(totalAll) + '</span></span>' +
      '</button>' +
    '</div>';

  var clientBtns = facets.map(function(f){
    var active = state.hubSkillHarness === f.harness && !state.hubSkillRoot;
    var ico = harnessIconTileHtml(f.harness, '', f.clientLabel);
    var shBadge = f.shared > 0 ? ('<span class="sh-cnt ok" title="' + esc(shT('已共享', 'Shared')) + '">' + num(f.shared) + '</span>') : '';
    return '<button type="button" class="sh-rail-btn' + (active ? ' active' : '') + '" data-sh-harness="' + esc(f.harness) + '" title="' + esc(f.clientLabel || f.harness) + '">' +
      '<span class="sh-rail-name">' + ico + '<span class="lbl">' + esc(f.clientLabel || f.harness) + '</span></span>' +
      '<span class="sh-rail-badges">' + shBadge + '<span class="sh-cnt">' + num(f.total) + '</span></span>' +
    '</button>';
  }).join('') || '<div class="dim" style="font-size:11px;padding:4px 6px">' + esc(shT('暂无客户端数据', 'No clients yet')) + '</div>';

  var sec2 =
    '<div class="sh-rail-sec">' +
      '<div class="sh-rail-head"><span>' + esc(shT('各客户端 Skills', 'Client Skills')) + '</span><span>' + facets.length + '</span></div>' +
      clientBtns +
    '</div>';

  var dirRows = customRoots.map(function(r){
    var active = state.hubSkillRoot && state.hubSkillRoot.toLowerCase() === String(r.rootPath || '').toLowerCase();
    return '<div class="sh-dir-row">' +
      '<button type="button" class="sh-rail-btn' + (active ? ' active' : '') + '" data-sh-root="' + esc(r.rootPath) + '" title="' + esc(r.rootPath) + '">' +
        '<span class="sh-rail-name"><span class="sh-rail-ico">' + gatewayIcon('folder') + '</span><span class="lbl">' + esc(r.clientLabel || r.rootPath) + '</span></span>' +
        '<span class="sh-rail-badges"><span class="sh-cnt">' + num(r.skillCount) + '</span></span>' +
      '</button>' +
      (state.role === 'operator' ? '<button type="button" class="sh-dir-del" data-sh-del-root="' + esc(r.id) + '" title="' + esc(shT('移除该导入目录', 'Remove imported directory')) + '">' + gatewayIcon('close') + '</button>' : '') +
    '</div>';
  }).join('');

  var sec3 =
    '<div class="sh-rail-sec">' +
      '<div class="sh-rail-head"><span>' + esc(shT('已导入目录', 'Imported Dirs')) + '</span>' +
        (state.role === 'operator' ? '<button type="button" class="btn sm" data-sh-open-import style="padding:1px 6px;min-height:20px;font-size:10.5px">+ ' + esc(shT('导入', 'Import')) + '</button>' : '') +
      '</div>' +
      (dirRows || '<div class="dim" style="font-size:11px;padding:4px 6px">' + esc(shT('可导入任意本地 Skills 文件夹', 'Import any local skills folder')) + '</div>') +
    '</div>';

  rail.innerHTML = sec1 + sec2 + sec3;
}

function shRenderSharedStrip(hs, rows){
  var strip = $('sh-shared-strip');
  if(!strip) return;
  var sharedCount = typeof hs.sharedCount === 'number' ? hs.sharedCount : 0;
  var sharedItems = rows.filter(function(x){ return x.shared; });
  if(!sharedCount || state.hubSkillShared === '1'){
    strip.className = 'sh-shared-strip empty';
    strip.innerHTML = '';
    return;
  }
  strip.className = 'sh-shared-strip';
  var pills = sharedItems.slice(0, 12).map(function(s){
    return '<button type="button" class="sh-shared-pill" data-sh-preview="' + esc(s.id) + '" title="' + esc(s.sourcePath || '') + '">' +
      '<span>' + esc(s.name) + '</span><small>' + esc(s.harness || '') + '</small></button>';
  }).join('');
  var more = sharedCount > sharedItems.length || sharedCount > 12
    ? '<button type="button" class="btn sm" data-sh-view="shared">' + esc(shT('查看全部 ', 'View all ')) + num(sharedCount) + '</button>'
    : '';
  strip.innerHTML =
    '<span class="sh-shared-label">' + (window.uiIcon ? window.uiIcon('star') : '') + ' ' + esc(shT('当前共享 (' + sharedCount + ')', 'Shared (' + sharedCount + ')')) + '</span>' +
    pills + more;
}

function shRenderScopeBar(hs, rows){
  var bar = $('sh-scope-bar');
  if(!bar) return;
  var total = num(hs.total) || rows.length;
  var scopeParts = [];
  if(state.hubSkillShared === '1') scopeParts.push(shT('当前共享', 'Shared only'));
  else if(state.hubSkillShared === '0') scopeParts.push(shT('未共享', 'Local only'));
  if(state.hubSkillHarness) scopeParts.push(shT('客户端: ', 'Client: ') + state.hubSkillHarness);
  if(state.hubSkillOrigin) scopeParts.push(shT('来源: ', 'Origin: ') + state.hubSkillOrigin);
  if(state.hubSkillRoot) scopeParts.push(shT('目录: ', 'Dir: ') + short(state.hubSkillRoot, 36));
  if(state.hubSkillQ) scopeParts.push(shT('检索: ', 'Query: ') + state.hubSkillQ);
  var title = scopeParts.length ? scopeParts.join(' · ') : shT('全部客户端 Skills', 'All Client Skills');
  var hasFilter = scopeParts.length > 0;
  var canShareCount = rows.filter(function(r){ return !r.shared; }).length;
  var canUnshareCount = rows.filter(function(r){ return !!r.shared; }).length;
  var ms = typeof hs.queryMs === 'number' ? ('<span class="sh-latency">' + hs.queryMs + ' ms</span>') : '';
  var scanNote = hs.scanning ? ('<span class="sh-latency">' + esc(shT('后台增量刷新中…', 'Refreshing…')) + '</span>') : '';

  bar.innerHTML =
    '<div class="sh-scope-left">' +
      '<b>' + esc(title) + '</b>' +
      '<span class="dim mono">' + num(total) + ' ' + esc(shT('项', 'items')) + '</span>' +
      ms + scanNote +
      (hasFilter ? '<button type="button" class="btn sm" data-sh-reset>' + esc(shT('重置筛选', 'Clear filters')) + '</button>' : '') +
    '</div>' +
    '<div class="sh-scope-right">' +
      (state.role === 'operator' && canShareCount ? '<button type="button" class="btn sm" data-sh-batch="1">' + esc(shT('本页全部共享', 'Share page')) + '</button>' : '') +
      (state.role === 'operator' && canUnshareCount ? '<button type="button" class="btn sm" data-sh-batch="0">' + esc(shT('取消本页共享', 'Unshare page')) + '</button>' : '') +
    '</div>';
}

function renderHubSkills(){
  shEnsureState();
  shSyncControls();
  var hs = state.hubSkills || {}, rows = hs.items || [];
  var total = num(hs.total) || rows.length;
  var totalAll = typeof hs.totalAll === 'number' ? hs.totalAll : total;
  var shared = typeof hs.sharedCount === 'number' ? hs.sharedCount : rows.filter(function(x){ return x.shared; }).length;

  var metaEl = $('hub-skill-meta');
  if(metaEl) metaEl.textContent = shared + ' / ' + totalAll + ' SHARED';

  shRenderRail(hs);
  shRenderSharedStrip(hs, rows);
  shRenderScopeBar(hs, rows);

  var db = $('hub-discovery'), clients = hs.clients || [], roots = hs.skillRoots || [], extra = hs.extraOwners || [];
  if(db){
    var det = clients.filter(function(c){ return c.detected; }).length;
    var chips = roots.slice(0, 24).map(function(r){
      var isAct = state.hubSkillRoot && state.hubSkillRoot.toLowerCase() === String(r.root || '').toLowerCase();
      return '<button class="btn sm' + (isAct ? ' sh-root-chip-active' : '') + '" type="button" data-root-filter="' + esc(r.root) + '" title="' + esc(r.root) + '">' +
        esc(r.clientLabel || r.harness) + ' · ' + num(r.skillCount) + '</button>';
    }).join('');
    db.innerHTML =
      '<details class="sh-discovery-details">' +
        '<summary>' + esc(t('hub.discoverySummary', {detected: det, total: clients.length, roots: roots.length, extra: extra.length})) + '</summary>' +
        '<div class="hub-root-chips">' + chips + '</div>' +
      '</details>';
  }

  var pager = $('hub-skill-pager');
  if(pager) pager.innerHTML = hubPagerHtml('skill', hs.page || 1, hs.pages || 1, total);

  var box = $('hub-skills');
  if(!box) return;
  if(!rows.length){
    var emptyKey = (state.hubSkillShared === '1' && !state.hubSkillQ && !state.hubSkillHarness && !state.hubSkillRoot)
      ? 'hub.noSharedSkills' : 'hub.noSkills';
    box.innerHTML = '<div class="empty">' + esc(t(emptyKey)) + '</div>';
    return;
  }

  function renderItemHtml(s){
    var miss = s.available ? '' : (' · <span class="red-text">missing</span>');
    var originCls = s.origin === 'custom' ? ' custom' : (s.origin === 'project' ? ' project' : '');
    var originTxt = shOriginLabel(s.origin, s.projectKey);
    var badge = typeof harnessBadgeHtml === 'function'
      ? harnessBadgeHtml(s.harness || 'shared', {label: s.clientLabel || s.harness, compact: true})
      : '';
    return '<div class="share-item">' +
      '<label class="share-check" title="' + esc(t('hub.shareToggle')) + '"><input type="checkbox" data-hub-skill-share="' + esc(s.id) + '"' + (s.shared ? ' checked' : '') + '></label>' +
      '<div class="share-body">' +
        '<div class="share-title">' +
          '<b>' + esc(s.name) + '</b>' +
          badge +
          '<span class="sh-origin-tag' + originCls + '">' + esc(originTxt) + '</span>' +
          '<span class="share-state' + (s.shared ? ' on' : '') + '">' + (s.shared ? 'SHARED' : 'local') + '</span>' +
        '</div>' +
        (s.description ? '<div class="dim share-desc">' + esc(short(s.description, 160)) + '</div>' : '') +
        '<div class="dim mono share-path" title="' + esc(s.sourcePath || '') + '">' + esc(short(s.sourcePath, 96)) + miss + '</div>' +
        '<div class="sh-item-actions">' +
          '<button type="button" class="btn sm" data-sh-preview="' + esc(s.id) + '">' + esc(shT('预览 SKILL.md', 'Preview')) + '</button>' +
          '<button type="button" class="btn sm" data-sh-copy-path="' + esc(s.sourcePath || '') + '">' + esc(shT('复制路径', 'Copy path')) + '</button>' +
        '</div>' +
      '</div>' +
    '</div>';
  }

  if(state.hubSkillHarness || state.hubSkillRoot){
    box.innerHTML = rows.map(renderItemHtml).join('');
    return;
  }

  var groups = {}, order = [];
  rows.forEach(function(s){
    var g = s.clientLabel || s.harness || 'other';
    if(!groups[g]){ groups[g] = []; order.push(g); }
    groups[g].push(s);
  });
  order.sort(function(a, b){ var x = a.toLowerCase(), y = b.toLowerCase(); return x < y ? -1 : (x > y ? 1 : 0); });
  box.innerHTML = order.map(function(g){
    var list = groups[g], gShared = list.filter(function(x){ return x.shared; }).length;
    var body = list.map(renderItemHtml).join('');
    return '<div class="skill-group"><div class="skill-group-head"><b>' + esc(g) + '</b><span class="dim mono">' + list.length + ' SKILLS · ' + gShared + ' SHARED</span></div>' + body + '</div>';
  }).join('');
}

function shToggleShare(sid, checked, el){
  var hs = state.hubSkills || {}, items = hs.items || [], prevShared = null;
  for(var i = 0; i < items.length; i++){
    if(items[i].id === sid){
      prevShared = !!items[i].shared;
      items[i].shared = !!checked;
      break;
    }
  }
  if(prevShared !== null && prevShared !== !!checked && typeof hs.sharedCount === 'number'){
    hs.sharedCount = Math.max(0, hs.sharedCount + (checked ? 1 : -1));
  }
  renderHubSkills();

  postBoard('skills/share', {id: sid, shared: !!checked, actor: operator()}).then(function(res){
    var b = res.body || {};
    if(res.ok && b.ok){
      logOp(b.message || t('copy.copied', {label: 'skill share state'}));
      refreshHubSkills(false);
    }else{
      if(prevShared !== null){
        for(var j = 0; j < items.length; j++){ if(items[j].id === sid){ items[j].shared = prevShared; break; } }
        if(typeof hs.sharedCount === 'number') hs.sharedCount = Math.max(0, hs.sharedCount + (prevShared ? 1 : -1));
      }
      if(el) el.checked = !!prevShared;
      renderHubSkills();
      logOp((b.error || 'skill share failed'), true);
    }
  });
}

function shBatchShare(shared){
  var rows = (state.hubSkills && state.hubSkills.items) || [];
  var ids = rows.filter(function(r){ return !!r.shared !== !!shared; }).map(function(r){ return r.id; });
  if(!ids.length) return;
  postBoard('skills/share/bulk', {ids: ids, shared: !!shared, actor: operator()}).then(function(res){
    var b = res.body || {};
    if(res.ok && b.ok){
      logOp(b.message || shT('批量更新完成', 'Bulk update complete'));
      refreshHubSkills(false);
    }else{
      logOp(b.error || ('HTTP ' + res.status), true);
    }
  });
}

function shOpenPreview(sid){
  fetchJson('/_board/api/skills/detail?id=' + encodeURIComponent(sid), {headers: headers()}, 8000)
    .then(function(res){
      var b = res.body || {};
      if(!(res.ok && b.ok && b.skill)){
        logOp((b.error || 'load skill detail failed'), true);
        return;
      }
      var sk = b.skill;
      var root = $('modal-root');
      root.innerHTML =
        '<div class="modal sh-preview-modal">' +
          '<div class="sh-modal-head">' +
            '<div class="sh-modal-title">' +
              '<span>' + esc(sk.name) + '</span>' +
              '<span class="share-state' + (sk.shared ? ' on' : '') + '">' + (sk.shared ? 'SHARED' : 'local') + '</span>' +
            '</div>' +
            '<button class="btn sm" type="button" data-zoom-close>' + esc(t('modal.close')) + '</button>' +
          '</div>' +
          '<div class="sh-modal-body">' +
            '<div class="sh-modal-meta">' +
              '<div><b>' + esc(shT('客户端: ', 'Client: ')) + '</b>' + esc(sk.clientLabel || sk.harness) + ' (' + esc(sk.harness) + ') · ' + esc(shOriginLabel(sk.origin, sk.projectKey)) + '</div>' +
              '<div><b>' + esc(shT('路径: ', 'Path: ')) + '</b>' + esc(sk.sourcePath || '') + '</div>' +
            '</div>' +
            '<pre class="sh-code-pre" id="sh-preview-pre">' + esc(sk.content || shT('（内容为空或不可读）', '(empty or unreadable)')) + '</pre>' +
          '</div>' +
          '<div class="sh-modal-foot">' +
            '<div style="display:flex;gap:6px;flex-wrap:wrap">' +
              '<button class="btn sm" type="button" id="sh-pv-copy">' + esc(shT('复制内容', 'Copy content')) + '</button>' +
              '<button class="btn sm" type="button" data-sh-copy-path="' + esc(sk.sourcePath || '') + '">' + esc(shT('复制路径', 'Copy path')) + '</button>' +
            '</div>' +
            '<div style="display:flex;gap:6px">' +
              (state.role === 'operator' ? '<button class="btn primary" type="button" id="sh-pv-toggle">' + esc(sk.shared ? shT('取消共享', 'Unshare') : shT('设为共享', 'Share Skill')) + '</button>' : '') +
              '<button class="btn" type="button" data-zoom-close>' + esc(t('modal.close')) + '</button>' +
            '</div>' +
          '</div>' +
        '</div>';
      root.classList.add('open');
      var copyBtn = $('sh-pv-copy');
      if(copyBtn) copyBtn.onclick = function(){ copyText(sk.content || '', sk.name); };
      var togBtn = $('sh-pv-toggle');
      if(togBtn) togBtn.onclick = function(){
        var next = !sk.shared;
        postBoard('skills/share', {id: sk.id, shared: next, actor: operator()}).then(function(r2){
          var b2 = r2.body || {};
          if(r2.ok && b2.ok){
            logOp(b2.message || 'ok');
            root.classList.remove('open');
            root.innerHTML = '';
            refreshHubSkills(false);
          }else{
            logOp(b2.error || 'failed', true);
          }
        });
      };
    });
}

function shOpenImportDirModal(initialPath){
  var body =
    '<div class="form-grid">' +
      '<div class="field full">' +
        '<label for="sh-imp-path">' + esc(shT('本地 Skills 目录路径', 'Local skills folder path')) + '</label>' +
        '<div class="input-action">' +
          '<input id="sh-imp-path" value="' + esc(initialPath || '') + '" placeholder="D:\\skills 或 C:\\Users\\...\\.custom\\skills">' +
          '<button class="btn sm" type="button" id="sh-imp-browse">' + esc(t('hub.browse')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div class="field">' +
        '<label for="sh-imp-label">' + esc(shT('显示名称（可选）', 'Display label (optional)')) + '</label>' +
        '<input id="sh-imp-label" placeholder="' + esc(shT('例如：团队通用 Skills', 'e.g. Team Skills')) + '">' +
      '</div>' +
      '<div class="field">' +
        '<label for="sh-imp-harness">' + esc(shT('归属客户端（可选）', 'Client category (optional)')) + '</label>' +
        '<select id="sh-imp-harness">' +
          '<option value="custom">' + esc(shT('自定义导入 (custom)', 'Custom (custom)')) + '</option>' +
          '<option value="shared">Shared Agent Skills</option>' +
          '<option value="antigravity">Antigravity</option>' +
          '<option value="claude-code">Claude Code</option>' +
          '<option value="codex">Codex / ChatGPT</option>' +
          '<option value="devin">Devin</option>' +
          '<option value="opencode">OpenCode</option>' +
          '<option value="cursor">Cursor</option>' +
          '<option value="workbuddy">WorkBuddy</option>' +
          '<option value="codebuddy">CodeBuddy</option>' +
          '<option value="gemini-cli">Gemini CLI</option>' +
          '<option value="deepseek-harness">DeepSeek Harness</option>' +
          '<option value="mimo-harness">Mimo Harness</option>' +
        '</select>' +
      '</div>' +
    '</div>' +
    '<div class="dim" style="font-size:11.5px;margin-top:8px">' + esc(shT('支持直接包含 SKILL.md 的目录，或包含多个子 skill 文件夹的根目录（最多扫描 5 层）。', 'Supports a folder containing SKILL.md or a root containing multiple skill subfolders (up to 5 levels).')) + '</div>';

  openModal(shT('导入本地 Skills 目录', 'Import Local Skills Directory'), body, function(close){
    var p = ($('sh-imp-path').value || '').trim();
    var lbl = ($('sh-imp-label').value || '').trim();
    var h = ($('sh-imp-harness').value || 'custom').trim();
    if(!p){ logOp(shT('请先输入或选择目录路径', 'Please enter or browse a folder path'), true); return false; }
    postBoard('skills/dirs/import', {path: p, label: lbl, harness: h, actor: operator()}).then(function(res){
      var b = res.body || {};
      if(res.ok && b.ok){
        logOp(b.message || shT('目录已导入', 'Directory imported'));
        close();
        state.hubSkillView = 'root';
        state.hubSkillRoot = (b.root && b.root.rootPath) || p;
        state.hubSkillHarness = '';
        state.hubSkillShared = '';
        state.hubSkillOrigin = '';
        state.hubSkillPage = 1;
        refreshHubSkills(false);
      }else{
        logOp(b.error || ('HTTP ' + res.status), true);
      }
    });
    return false;
  }, shT('导入并扫描', 'Import & Scan'), true);

  var browseBtn = $('sh-imp-browse');
  if(browseBtn){
    browseBtn.onclick = function(){
      var curPath = ($('sh-imp-path') && $('sh-imp-path').value || '').trim();
      openFolderPicker(curPath, {
        mode: 'skill',
        onPick: function(picked){
          shOpenImportDirModal(picked);
        }
      });
    };
  }
}

function shRemoveCustomDir(rootId){
  postBoard('skills/dirs/remove', {id: rootId, actor: operator()}).then(function(res){
    var b = res.body || {};
    if(res.ok && b.ok){
      logOp(b.message || shT('已移除目录', 'Directory removed'));
      var remPath = String((b.removed && b.removed.rootPath) || '').toLowerCase();
      if(state.hubSkillRoot && state.hubSkillRoot.toLowerCase() === remPath){
        state.hubSkillRoot = '';
        state.hubSkillView = 'all';
      }
      state.hubSkillPage = 1;
      refreshHubSkills(false);
    }else{
      logOp(b.error || ('HTTP ' + res.status), true);
    }
  });
}

function skillsHubBind(){
  shEnsureState();
  var qEl = $('hub-skill-q');
  if(qEl){
    qEl.addEventListener('input', function(){
      state.hubSkillQ = qEl.value || '';
      state.hubSkillPage = 1;
      var clr = $('sh-q-clear');
      if(clr) clr.classList.toggle('show', !!state.hubSkillQ.trim());
      clearTimeout(state.hubSkillTimer);
      state.hubSkillTimer = setTimeout(function(){ refreshHubSkills(false); }, 140);
    });
  }
  var clrEl = $('sh-q-clear');
  if(clrEl){
    clrEl.addEventListener('click', function(){
      state.hubSkillQ = '';
      if($('hub-skill-q')) $('hub-skill-q').value = '';
      clrEl.classList.remove('show');
      state.hubSkillPage = 1;
      refreshHubSkills(false);
    });
  }
  var shEl = $('hub-skill-shared');
  if(shEl){
    shEl.addEventListener('change', function(){
      state.hubSkillShared = shEl.value;
      if(shEl.value === '1' && !state.hubSkillHarness && !state.hubSkillRoot) state.hubSkillView = 'shared';
      else if(!state.hubSkillHarness && !state.hubSkillRoot) state.hubSkillView = 'all';
      state.hubSkillPage = 1;
      refreshHubSkills(false);
    });
  }
  var orgEl = $('hub-skill-origin');
  if(orgEl){
    orgEl.addEventListener('change', function(){
      if(typeof gpIsLocked === 'function' && gpIsLocked()){ shSyncControls(); return; }
      state.hubSkillOrigin = orgEl.value || '';
      state.hubSkillPage = 1;
      refreshHubSkills(false);
    });
  }
  window.addEventListener('cockpit:projectchange', function(ev){
    var gp = (ev && ev.detail && ev.detail.project) || '';
    state.hubSkillPage = 1;
    if(!gp) state.hubSkillOrigin = '';
    shSyncControls();
    if(typeof state !== 'undefined' && state.view === 'projects') refreshHubSkills(false);
  });
  var scanBtn = $('hub-scan-skills');
  if(scanBtn){
    scanBtn.addEventListener('click', function(){ refreshHubSkills(true); });
  }
  var impBtn = $('hub-import-skill-dir');
  if(impBtn){
    impBtn.addEventListener('click', function(){ shOpenImportDirModal(''); });
  }
  var copyCtxBtn = $('sh-copy-ctx-url');
  if(copyCtxBtn){
    copyCtxBtn.addEventListener('click', function(){
      var proj = state.hubSelectedProject || '';
      var url = location.origin + '/_board/api/shared/context' + (proj ? ('?project=' + encodeURIComponent(proj)) : '');
      copyText(url, shT('共享上下文地址', 'Shared context URL'));
    });
  }

  document.addEventListener('change', function(ev){
    var el = ev.target;
    if(!el || !el.getAttribute) return;
    var sid = el.getAttribute('data-hub-skill-share');
    if(sid){
      shToggleShare(sid, !!el.checked, el);
    }
  });

  document.addEventListener('click', function(ev){
    var target = ev.target;
    if(!target || !target.closest) return;

    var vw = target.closest('[data-sh-view]');
    if(vw){
      var v = vw.getAttribute('data-sh-view');
      state.hubSkillView = v;
      state.hubSkillHarness = '';
      state.hubSkillRoot = '';
      state.hubSkillShared = (v === 'shared') ? '1' : '';
      state.hubSkillPage = 1;
      refreshHubSkills(false);
      return;
    }
    var hr = target.closest('[data-sh-harness]');
    if(hr){
      state.hubSkillView = 'harness';
      state.hubSkillHarness = hr.getAttribute('data-sh-harness') || '';
      state.hubSkillRoot = '';
      state.hubSkillShared = '';
      state.hubSkillPage = 1;
      refreshHubSkills(false);
      return;
    }
    var rt = target.closest('[data-sh-root]');
    if(rt){
      state.hubSkillView = 'root';
      state.hubSkillRoot = rt.getAttribute('data-sh-root') || '';
      state.hubSkillHarness = '';
      state.hubSkillShared = '';
      state.hubSkillPage = 1;
      refreshHubSkills(false);
      return;
    }
    var rf = target.closest('[data-root-filter]');
    if(rf){
      state.hubSkillView = 'root';
      state.hubSkillRoot = rf.getAttribute('data-root-filter') || '';
      state.hubSkillHarness = '';
      state.hubSkillShared = '';
      state.hubSkillPage = 1;
      refreshHubSkills(false);
      return;
    }
    var dr = target.closest('[data-sh-del-root]');
    if(dr){
      shRemoveCustomDir(dr.getAttribute('data-sh-del-root'));
      return;
    }
    if(target.closest('[data-sh-open-import]')){
      shOpenImportDirModal('');
      return;
    }
    if(target.closest('[data-sh-reset]')){
      state.hubSkillView = 'all';
      state.hubSkillHarness = '';
      state.hubSkillRoot = '';
      state.hubSkillOrigin = '';
      state.hubSkillShared = '';
      state.hubSkillQ = '';
      state.hubSkillPage = 1;
      refreshHubSkills(false);
      return;
    }
    var bt = target.closest('[data-sh-batch]');
    if(bt){
      shBatchShare(bt.getAttribute('data-sh-batch') === '1');
      return;
    }
    var pv = target.closest('[data-sh-preview]');
    if(pv){
      shOpenPreview(pv.getAttribute('data-sh-preview'));
      return;
    }
    var cp = target.closest('[data-sh-copy-path]');
    if(cp){
      copyText(cp.getAttribute('data-sh-copy-path') || '', shT('Skill 路径', 'Skill path'));
      return;
    }
  });
}

window.refreshHubSkills = refreshHubSkills;
window.renderHubSkills = renderHubSkills;
window.skillsHubBind = skillsHubBind;
window.shSkillQueryString = shSkillQueryString;
})();
