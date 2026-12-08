/* Project Wiki Notebook UI: Tree nav, zero-CDN Markdown, Sandboxed Animated HTML Diagrams, Graph & AI Synthesizer */
(function(){
'use strict';

var kbn = {
  project: '',
  tree: null,
  mode: 'home', // home | note | graph | edit | synth
  noteId: '',
  note: null,
  filter: '',
  onlyAttention: false,
  statusForm: null, // null | {target: 'stale'|'deprecated'}
  collapsed: {},
  fullscreen: false,
  job: null,
  jobTimer: null,
  providers: [],
  editor: null,
  graphView: {k: 1, x: 0, y: 0},
  graphPos: null,
  graphDragged: false,
  graphCtrl: null,
  graphInstance: null
};

function t(zh, en){ return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh; }
function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

function renderMd(raw, ctx){
  var text = String(raw || '').replace(/\r\n/g, '\n');
  var codeBlocks = [];
  text = text.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, function(_m, lang, body){
    var idx = codeBlocks.length;
    codeBlocks.push('<pre><code class="lang-' + esc(lang || 'txt') + '">' + esc(body) + '</code></pre>');
    return '\x00CODE' + idx + '\x00';
  });

  var toc = [];
  var lines = text.split('\n');
  var out = [];
  var inUl = false, inOl = false, inTable = false, tableRows = [];

  function closeLists(){
    if(inUl){ out.push('</ul>'); inUl = false; }
    if(inOl){ out.push('</ol>'); inOl = false; }
  }
  function flushTable(){
    if(!inTable) return;
    var h = '<table><thead><tr>' + tableRows[0].map(function(c){ return '<th>' + inlineMd(c) + '</th>'; }).join('') + '</tr></thead><tbody>';
    for(var r = 2; r < tableRows.length; r++){
      h += '<tr>' + tableRows[r].map(function(c){ return '<td>' + inlineMd(c) + '</td>'; }).join('') + '</tr>';
    }
    h += '</tbody></table>';
    out.push(h);
    inTable = false;
    tableRows = [];
  }
  function inlineMd(s){
    var e = esc(s);
    e = e.replace(/`([^`\n]+)`/g, '<code>$1</code>');
    e = e.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
    e = e.replace(/\*([^*]+)\*/g, '<em>$1</em>');
    e = e.replace(/\[\[([^\]|]+?)(?:\|([^\]]+))?\]\]/g, function(_m, target, label){
      return '<a class="kbn-wikilink" data-kbn-wiki="' + esc(target.trim()) + '">' + esc((label || target).trim()) + '</a>';
    });
    return e;
  }

  lines.forEach(function(line){
    var mCode = line.match(/^\x00CODE(\d+)\x00$/);
    if(mCode){ closeLists(); flushTable(); out.push(codeBlocks[parseInt(mCode[1], 10)] || ''); return; }

    if(/^\|.*\|$/.test(line.trim())){
      closeLists();
      var cells = line.trim().slice(1, -1).split('|').map(function(c){ return c.trim(); });
      inTable = true;
      tableRows.push(cells);
      return;
    }
    flushTable();

    var mh = line.match(/^(#{1,4})\s+(.+)$/);
    if(mh){
      closeLists();
      var lvl = mh[1].length;
      var hid = 'h-' + toc.length;
      toc.push({lvl: lvl, id: hid, text: mh[2].trim()});
      out.push('<h' + lvl + ' id="' + hid + '">' + inlineMd(mh[2].trim()) + '</h' + lvl + '>');
      return;
    }
    if(/^>\s?/.test(line)){
      closeLists();
      out.push('<blockquote>' + inlineMd(line.replace(/^>\s?/, '')) + '</blockquote>');
      return;
    }
    var mul = line.match(/^\s*[-*]\s+(.+)$/);
    if(mul){
      if(inOl){ out.push('</ol>'); inOl = false; }
      if(!inUl){ out.push('<ul>'); inUl = true; }
      out.push('<li>' + inlineMd(mul[1]) + '</li>');
      return;
    }
    var mol = line.match(/^\s*\d+\.\s+(.+)$/);
    if(mol){
      if(inUl){ out.push('</ul>'); inUl = false; }
      if(!inOl){ out.push('<ol>'); inOl = true; }
      out.push('<li>' + inlineMd(mol[1]) + '</li>');
      return;
    }
    closeLists();
    if(line.trim()) out.push('<p>' + inlineMd(line) + '</p>');
  });
  closeLists();
  flushTable();
  if(ctx) ctx.toc = toc;
  return out.join('\n').replace(/\x00CODE(\d+)\x00/g, function(_m, i){ return codeBlocks[parseInt(i, 10)] || ''; });
}

function loadTree(){
  if(!kbn.project) return Promise.resolve();
  return fetchJson('/_board/api/kb/wiki/tree?project=' + encodeURIComponent(kbn.project), {headers: headers()}, 8000)
    .then(function(res){
      if(res.ok && res.body && res.body.ok){
        kbn.tree = res.body;
        render();
      }
    });
}

function openNote(noteId){
  kbn.mode = 'note';
  kbn.noteId = noteId;
  fetchJson('/_board/api/kb/wiki/note?project=' + encodeURIComponent(kbn.project) + '&id=' + encodeURIComponent(noteId), {headers: headers()}, 8000)
    .then(function(res){
      if(res.ok && res.body && res.body.ok){
        kbn.note = res.body.note;
        render();
      }else if(typeof logOp === 'function'){
        logOp((res.body && res.body.error) || t('读取笔记失败', 'Failed to load note'), true);
      }
    });
}

function syncIframeTheme(){
  var frame = document.getElementById('kbn-html-frame');
  if(!frame || !frame.contentWindow) return;
  var theme = document.documentElement.dataset.theme === 'light' ? 'light' : 'dark';
  var eco = document.documentElement.dataset.perf === 'eco';
  try{ frame.contentWindow.postMessage({type:'kb-theme', theme: theme, eco: eco}, '*'); }catch(e){}
}

function folderIconDefs(){
  return '<svg class="kbn-svg-defs" width="0" height="0" aria-hidden="true" focusable="false"><defs>' +
    '<linearGradient id="kbn-fi-back-grad" x1="14" y1="4.5" x2="14" y2="24" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" class="kbn-s-back-1"/><stop offset="100%" class="kbn-s-back-2"/>' +
    '</linearGradient>' +
    '<linearGradient id="kbn-fi-back-rim" x1="14" y1="4.5" x2="14" y2="24" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" class="kbn-s-brim-1"/><stop offset="100%" class="kbn-s-brim-2"/>' +
    '</linearGradient>' +
    '<linearGradient id="kbn-fi-sheet-grad" x1="14" y1="8.2" x2="14" y2="15.2" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" class="kbn-s-sheet-1"/><stop offset="100%" class="kbn-s-sheet-2"/>' +
    '</linearGradient>' +
    '<linearGradient id="kbn-fi-front-grad" x1="10" y1="10" x2="18" y2="24" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" class="kbn-s-front-1"/><stop offset="48%" class="kbn-s-front-2"/><stop offset="100%" class="kbn-s-front-3"/>' +
    '</linearGradient>' +
    '<linearGradient id="kbn-fi-sheen-grad" x1="5" y1="10.5" x2="18" y2="18.5" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" class="kbn-s-sheen-1"/><stop offset="55%" class="kbn-s-sheen-2"/><stop offset="100%" class="kbn-s-sheen-3"/>' +
    '</linearGradient>' +
    '<linearGradient id="kbn-fi-rim-grad" x1="14" y1="10.2" x2="14" y2="23.8" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" class="kbn-s-rim-1"/><stop offset="48%" class="kbn-s-rim-2"/><stop offset="100%" class="kbn-s-rim-3"/>' +
    '</linearGradient>' +
    '<linearGradient id="kbn-fi-glint-grad" x1="5" y1="10.8" x2="23" y2="10.8" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" class="kbn-s-glint-0"/><stop offset="28%" class="kbn-s-glint-1"/><stop offset="72%" class="kbn-s-glint-2"/><stop offset="100%" class="kbn-s-glint-0"/>' +
    '</linearGradient>' +
    '<linearGradient id="kbn-fi-caustic-grad" x1="6" y1="22.5" x2="22" y2="22.5" gradientUnits="userSpaceOnUse">' +
      '<stop offset="0%" class="kbn-s-caustic-0"/><stop offset="50%" class="kbn-s-caustic-1"/><stop offset="100%" class="kbn-s-caustic-0"/>' +
    '</linearGradient>' +
  '</defs></svg>';
}

function folderIconSvg(extraCls){
  return '<svg class="kbn-folder-icon' + (extraCls ? (' ' + extraCls) : '') + '" viewBox="0 0 28 28" fill="none" aria-hidden="true" focusable="false">' +
    '<path class="kbn-fi-back" d="M2.2 7.6A2.8 2.8 0 0 1 5 4.8h5.2c1.5 0 2.3 2.5 4.1 2.5H23a2.8 2.8 0 0 1 2.8 2.8v10.5a3.2 3.2 0 0 1-3.2 3.2H5.4a3.2 3.2 0 0 1-3.2-3.2Z" fill="url(#kbn-fi-back-grad)" stroke="url(#kbn-fi-back-rim)" stroke-width="0.75"/>' +
    '<rect class="kbn-fi-sheet" x="4.2" y="8.4" width="19.6" height="6.8" rx="1.8" fill="url(#kbn-fi-sheet-grad)" stroke="var(--kbn-f-sheet-rim)" stroke-width="0.65"/>' +
    '<rect class="kbn-fi-crease" x="2.4" y="10" width="23.2" height="2.4" rx="1.2" fill="var(--kbn-f-crease)"/>' +
    '<g class="kbn-fi-front-wrap">' +
      '<rect class="kbn-fi-front" x="2.2" y="10.2" width="23.6" height="13.6" rx="3.2" fill="url(#kbn-fi-front-grad)"/>' +
      '<path class="kbn-fi-sheen" d="M2.8 13.4a2.6 2.6 0 0 1 2.6-2.6h17.2a2.6 2.6 0 0 1 2.6 2.6v2.1c-5.8 2-14.8-.3-22.4 2.7Z" fill="url(#kbn-fi-sheen-grad)"/>' +
      '<path class="kbn-fi-caustic" d="M6.4 22.5h15.2" stroke="url(#kbn-fi-caustic-grad)" stroke-width="1.25" stroke-linecap="round"/>' +
      '<rect class="kbn-fi-rim" x="2.65" y="10.65" width="22.7" height="12.7" rx="2.75" fill="none" stroke="url(#kbn-fi-rim-grad)" stroke-width="0.9"/>' +
      '<path class="kbn-fi-glint" d="M5.4 10.8h17.2" stroke="url(#kbn-fi-glint-grad)" stroke-width="0.85" stroke-linecap="round"/>' +
    '</g>' +
  '</svg>';
}

function folderCaretSvg(){
  return '<svg class="kbn-folder-caret" viewBox="0 0 16 16" fill="none" aria-hidden="true" focusable="false"><path d="M6 4.2 10 8l-4 3.8" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"/></svg>';
}

function renderSidebar(){
  var tree = kbn.tree || {folders: [], totalNotes: 0};
  var q = (kbn.filter || '').toLowerCase();
  var html = '<aside class="kbn-side">' +
    '<div class="kbn-side-head"><b>' + esc(t('项目知识库', 'Project Wiki')) + '</b><span class="kb-badge">' + (tree.totalNotes || 0) + '</span></div>' +
    '<input class="kbn-side-search" id="kbn-tree-q" type="search" value="' + esc(kbn.filter) + '" placeholder="' + esc(t('筛选目录或笔记…', 'Filter notes…')) + '">' +
    '<button type="button" class="kbn-home-btn' + (kbn.onlyAttention ? ' active' : '') + '" data-kbn-act="only-attention"><span>' + (window.uiIcon ? window.uiIcon('alert') : '') + esc(t('仅看需复核 / 过时', 'Attention Only')) + '</span></button>' +
    '<button type="button" class="kbn-home-btn' + (kbn.mode === 'home' ? ' active' : '') + '" data-kbn-act="home"><span>' + (window.uiIcon ? window.uiIcon('file-text') : '') + esc(t('项目知识库首页', 'Wiki Home')) + '</span></button>';

  (tree.folders || []).forEach(function(grp){
    var items = (grp.items || []).filter(function(it){
      if(kbn.onlyAttention && (!it.freshness || it.freshness === 'fresh')) return false;
      return !q || it.title.toLowerCase().indexOf(q) >= 0 || grp.folder.toLowerCase().indexOf(q) >= 0;
    });
    if(!items.length) return;
    var isCol = !!kbn.collapsed[grp.folder] && !q;
    html += '<div>' +
      '<button type="button" class="kbn-folder-btn' + (isCol ? ' is-collapsed' : ' is-open') + '" aria-expanded="' + (!isCol) + '" data-kbn-folder="' + esc(grp.folder) + '">' +
        '<span class="kbn-folder-left">' + folderIconSvg() + '<span>' + esc(grp.folder) + '</span></span>' +
        folderCaretSvg() +
      '</button>';
    if(!isCol){
      items.forEach(function(it){
        var fr = it.freshness || 'fresh';
        var act = (kbn.mode === 'note' && kbn.noteId === it.id) ? ' active' : '';
        var depCls = fr === 'deprecated' ? ' deprecated' : '';
        html += '<button type="button" class="kbn-note-btn' + act + depCls + '" data-kbn-open="' + esc(it.id) + '">' +
          '<span class="kbn-note-title"><span class="kbn-dot ' + esc(fr) + '" title="' + esc(fr) + '"></span> ' + (it.pinned && window.uiIcon ? window.uiIcon('pin', 'kb-pin-ico') + ' ' : '') + esc(it.title) + '</span>' +
          '<span class="kbn-fmt ' + esc(it.format) + '">' + esc((it.format || 'md').toUpperCase()) + '</span>' +
        '</button>';
      });
    }
    html += '</div>';
  });
  html += '</aside>';
  return html;
}

function renderHome(){
  var tree = kbn.tree || {folders: [], totalNotes: 0};
  var driftBanner = tree.drift
    ? '<div class="kbn-banner aging"><div><b>' + esc(t('代码自上次总结后已更新', 'Code drifted since last synthesis')) + '</b> · ' + esc(t('建议执行增量刷新，仅更新受影响章节（保留人工 Pin 笔记）', 'Run incremental refresh to update affected sections (pinned notes preserved)')) + '</div>' +
      '<button type="button" class="btn sm primary" data-kbn-act="synth-incremental">' + (window.uiIcon ? window.uiIcon('bolt') : '') + esc(t('立即增量刷新', 'Incremental Refresh')) + '</button></div>'
    : '';
  var html = '<div class="kbn-topbar"><div>' +
      '<div class="kbn-hero-title">' + esc(t('项目知识库', 'Project Knowledge Wiki')) + '</div>' +
      '<div class="kb-sub">' + esc(t('本库共有 ', 'This wiki has ') + (tree.totalNotes || 0) + t(' 篇专题笔记，支持 Markdown 与动态 HTML 架构图 · ', ' notes (MD + animated HTML) · ') + (kbn.project || '')) + '</div>' +
    '</div></div>' +
    driftBanner +
    '<div class="kbn-links-bar">' +
      '<button type="button" class="btn sm" data-kbn-act="graph">' + esc(t('查看关系图', 'View Graph')) + '</button>' +
      '<button type="button" class="btn sm" data-kbn-act="go-cards">' + esc(t('搜索知识库', 'Search KB')) + '</button>' +
      '<button type="button" class="btn sm primary" data-kbn-act="synth-open">' + (window.uiIcon ? window.uiIcon('sparkles') : '') + esc(t('全局模型一键总结', 'AI Synthesize')) + '</button>' +
      '<button type="button" class="btn sm" data-kbn-act="new-note">' + esc(t('+ 新建笔记 (MD/HTML)', '+ New Note')) + '</button>' +
    '</div>';

  var h = tree.health || {fresh: 0, aging: 0, stale: 0, deprecated: 0};
  html += '<div class="kbn-health"><div class="kbn-health-pills">' +
    '<span><span class="kbn-dot fresh"></span> ' + esc(t('现行有效 ', 'Fresh ')) + (h.fresh || 0) + '</span>' +
    '<span><span class="kbn-dot aging"></span> ' + esc(t('需复核 ', 'Aging ')) + (h.aging || 0) + '</span>' +
    '<span><span class="kbn-dot stale"></span> ' + esc(t('疑似过时 ', 'Stale ')) + (h.stale || 0) + '</span>' +
    '<span><span class="kbn-dot deprecated"></span> ' + esc(t('已废弃 ', 'Deprecated ')) + (h.deprecated || 0) + '</span>' +
    '</div><button type="button" class="btn sm" data-kbn-act="audit-freshness">' + (window.uiIcon ? window.uiIcon('search') : '') + esc(t('立即时效体检', 'Audit Freshness')) + '</button></div>';

  if(kbn.job){
    html += '<div class="kbn-progress"><b>' + esc(kbn.job.message || kbn.job.status) + '</b><div class="kb-meter"><span style="width:' + (kbn.job.progress || 10) + '%"></span></div></div>';
  }

  if(!(tree.folders || []).length){
    html += '<div class="empty">' + esc(t('当前项目尚未生成笔记。点击上方「全局模型一键总结」立即自动扫描仓库并生成结构化笔记与动态架构图！', 'No wiki notes yet. Click AI Synthesize above to generate architecture notes & diagrams!')) + '</div>';
    return html;
  }

  html += '<div class="kbn-home-grid">';
  (tree.folders || []).forEach(function(grp){
    html += '<div class="kbn-sec-card"><h3 class="kbn-sec-head">' + folderIconSvg('kbn-folder-icon-card') + '<span>' + esc(grp.folder) + '</span></h3><ul class="kbn-sec-list">' +
      (grp.items || []).map(function(it){
        var fr = it.freshness || 'fresh';
        return '<li><span class="kbn-dot ' + esc(fr) + '" title="' + esc(fr) + '"></span> <a data-kbn-open="' + esc(it.id) + '">' + esc(it.title) + '</a> <span class="kbn-fmt ' + esc(it.format) + '">' + esc((it.format || 'md').toUpperCase()) + '</span></li>';
      }).join('') +
    '</ul></div>';
  });
  html += '</div>';
  return html;
}

function renderNoteView(){
  var n = kbn.note;
  if(!n) return '<div class="empty">' + esc(t('加载笔记中…', 'Loading…')) + '</div>';
  var bar = '<div class="kbn-topbar">' +
    '<div class="kb-badges"><span class="kb-badge cat">' + esc(n.folder) + '</span><span class="kbn-fmt ' + esc(n.format) + '">' + esc((n.format || 'md').toUpperCase()) + '</span>' +
      (n.pinned ? '<span class="kb-badge pin">PIN</span>' : '') +
      '<span class="dim" style="font-size:11px">' + esc((n.generatedBy || '') + ' · ' + (n.updatedAt || '')) + '</span></div>' +
    '<div class="kb-actions">' +
      '<button type="button" class="btn sm" data-kbn-act="pin-note">' + esc(n.pinned ? t('取消锁定', 'Unpin') : 'Pin') + '</button>' +
      '<button type="button" class="btn sm" data-kbn-act="edit-note">' + esc(t('编辑', 'Edit')) + '</button>' +
      (n.format === 'html' ? '<button type="button" class="btn sm" data-kbn-act="fullscreen">' + esc(kbn.fullscreen ? t('退出全屏', 'Exit Full') : t('全屏架构图', 'Fullscreen')) + '</button>' : '') +
      '<button type="button" class="btn sm" data-kbn-act="del-note">' + esc(t('删除', 'Delete')) + '</button>' +
    '</div></div>';

  var fr = n.freshness || 'fresh';
  var frLabel = {fresh: t('现行有效', 'Fresh'), aging: t('需复核', 'Aging'), stale: t('疑似过时', 'Stale'), deprecated: t('已废弃', 'Deprecated')}[fr] || fr;
  var commitsTxt = (n.changedCommits && n.changedCommits.length) ? (' · ' + n.changedCommits.slice(0, 2).join('; ')) : '';
  var supBtn = n.supersededBy ? (' <button type="button" class="kbn-link-act" data-kbn-open="' + esc(n.supersededBy) + '">' + (window.uiIcon ? window.uiIcon('arrow-right') : '') + ' ' + esc(t('前往替代笔记', 'Replacement')) + '</button>') : '';
  var banner = '<div class="kbn-banner ' + esc(fr) + '">' +
    '<div><b>' + esc(frLabel) + '</b> · ' + esc(n.staleReason || (t('核验于 ', 'Verified ') + (n.verifiedAt || n.updatedAt || '--') + (n.gitHead ? (' · HEAD ' + n.gitHead) : ''))) + esc(commitsTxt) + supBtn + '</div>' +
    '<div class="kb-actions">' +
      '<button type="button" class="btn sm" data-kbn-act="mark-fresh">' + (window.uiIcon ? window.uiIcon('check') : '') + esc(t('核验有效', 'Verify')) + '</button>' +
      '<button type="button" class="btn sm" data-kbn-act="mark-stale-open">' + (window.uiIcon ? window.uiIcon('alert') : '') + esc(t('标过时', 'Stale')) + '</button>' +
      '<button type="button" class="btn sm red" data-kbn-act="mark-dep-open">' + (window.uiIcon ? window.uiIcon('ban') : '') + esc(t('标废弃', 'Deprecate')) + '</button>' +
    '</div></div>';

  var statusFormHtml = '';
  if(kbn.statusForm){
    var allNotes = [];
    ((kbn.tree && kbn.tree.folders) || []).forEach(function(g){ (g.items || []).forEach(function(it){ if(it.id !== n.id) allNotes.push(it); }); });
    statusFormHtml = '<div class="kbn-status-form">' +
      '<input id="kbn-st-reason" type="text" style="flex:1 1 220px" placeholder="' + esc(t('填写过时/废弃原因…', 'Reason for stale/deprecated…')) + '">' +
      (kbn.statusForm.target === 'deprecated' ? '<select id="kbn-st-sup"><option value="">' + esc(t('可选：选择替代笔记', 'Optional replacement')) + '</option>' + allNotes.map(function(x){ return '<option value="' + esc(x.id) + '">' + esc(x.title) + '</option>'; }).join('') + '</select>' : '') +
      '<button type="button" class="btn sm primary" data-kbn-act="mark-status-submit">' + esc(t('确认标注', 'Confirm')) + '</button>' +
      '<button type="button" class="btn sm" data-kbn-act="mark-status-cancel">' + esc(t('取消', 'Cancel')) + '</button>' +
    '</div>';
  }

  if(n.format === 'html'){
    var fsBar = kbn.fullscreen
      ? '<div class="kbn-fs-bar">' +
          '<div class="kbn-fs-title"><span>' + esc(n.title || t('动态架构图', 'Architecture Diagram')) + '</span><span class="dim" style="font-size:11px;font-weight:500"> · ' + esc(kbn.project || '') + '</span></div>' +
          '<button type="button" class="btn sm primary" data-kbn-act="fullscreen">' + (window.uiIcon ? window.uiIcon('close') : '') + esc(t('退出全屏 (Esc)', 'Exit Fullscreen (Esc)')) + '</button>' +
        '</div>'
      : '';
    return bar + banner + statusFormHtml + '<div class="kbn-iframe-wrap' + (kbn.fullscreen ? ' full' : '') + '">' +
      fsBar +
      '<iframe id="kbn-html-frame" class="kbn-iframe" sandbox="allow-scripts" srcdoc="' + esc(n.content || '') + '"></iframe>' +
    '</div>';
  }

  var ctx = {toc: []};
  var bodyHtml = renderMd(n.content || '', ctx);
  var bl = n.backlinks || [];
  var blHtml = bl.length ? ('<div style="margin-top:20px;padding-top:12px;border-top:1px solid var(--line)"><div class="kb-sub" style="margin-bottom:6px">' + esc(t('反向链接 (Backlinks)', 'Backlinks')) + '</div><div class="kb-actions">' +
    bl.map(function(b){ return '<a class="kbn-wikilink" data-kbn-open="' + esc(b.id) + '">' + esc(b.title) + '</a>'; }).join('') +
  '</div></div>') : '';
  var tocHtml = '<aside class="kbn-toc"><b>' + esc(t('本页目录', 'On This Page')) + '</b>' +
    (ctx.toc || []).map(function(h){
      return '<a style="padding-left:' + ((h.lvl - 1) * 8) + 'px" data-kbn-scroll="' + esc(h.id) + '">' + esc(h.text) + '</a>';
    }).join('') + '</aside>';
  return bar + banner + statusFormHtml + '<div class="kbn-doc-wrap"><article class="kbn-md">' + bodyHtml + blHtml + '</article>' + tocHtml + '</div>';
}

function renderGraphView(){
  var g = (kbn.tree && kbn.tree.graph) || {nodes: [], edges: []};
  var nodes = g.nodes || [];
  return '<div class="kbn-topbar">' +
      '<div class="card-title">' + esc(t('知识库笔记关系图（悬停聚焦邻域 · 点击节点打开笔记）', 'Wiki Knowledge Atlas (Hover to spotlight · Click node to open)')) + '</div>' +
      '<div class="kb-actions"><button type="button" class="btn sm" data-kbn-act="home">' + esc(t('返回首页', 'Back Home')) + '</button></div>' +
    '</div>' +
    '<div class="kbn-graph-host" id="kbn-graph-mount">' +
      (nodes.length ? '' : '<div class="empty">' + esc(t('暂无项目 Wiki 图谱节点', 'No wiki graph nodes yet')) + '</div>') +
    '</div>';
}

function renderEditorView(){
  var ed = kbn.editor || {};
  var preview = ed.format === 'html'
    ? '<iframe class="kbn-iframe" style="height:380px" sandbox="allow-scripts" srcdoc="' + esc(ed.content || '') + '"></iframe>'
    : '<div class="kbn-md" style="padding:10px;border:1px solid var(--line);border-radius:10px;max-height:380px;overflow:auto">' + renderMd(ed.content || '') + '</div>';
  return '<div class="kbn-topbar"><div class="card-title">' + esc(ed.id ? t('编辑笔记', 'Edit Note') : t('新建笔记', 'New Note')) + '</div>' +
    '<div class="kb-actions"><button type="button" class="btn sm" data-kbn-act="home">' + esc(t('取消', 'Cancel')) + '</button>' +
    '<button type="button" class="btn sm primary" data-kbn-act="save-note">' + esc(t('保存笔记', 'Save Note')) + '</button></div></div>' +
    '<div class="kb-form-grid">' +
      '<label class="kb-field">' + esc(t('分组目录', 'Folder')) + '<input id="kbn-ed-folder" type="text" value="' + esc(ed.folder || '核心设计') + '"></label>' +
      '<label class="kb-field">' + esc(t('格式', 'Format')) + '<select id="kbn-ed-fmt"><option value="md"' + (ed.format !== 'html' ? ' selected' : '') + '>Markdown (.md)</option><option value="html"' + (ed.format === 'html' ? ' selected' : '') + '>Interactive HTML (.html)</option></select></label>' +
      '<label class="kb-field wide">' + esc(t('标题', 'Title')) + '<input id="kbn-ed-title" type="text" value="' + esc(ed.title || '') + '"></label>' +
      '<label class="kb-field wide">' + esc(t('摘要', 'Summary')) + '<input id="kbn-ed-summary" type="text" value="' + esc(ed.summary || '') + '"></label>' +
    '</div>' +
    '<div class="kbn-editor-grid">' +
      '<textarea id="kbn-ed-content" rows="16" style="width:100%;padding:10px;border-radius:10px;border:1px solid var(--line);background:var(--input,rgba(0,0,0,.2));color:var(--ink);font-family:var(--mono,monospace);font-size:12px">' + esc(ed.content || '') + '</textarea>' +
      '<div id="kbn-ed-preview">' + preview + '</div>' +
    '</div>';
}

function renderSynthView(){
  var providers = kbn.providers || [];
  return '<div class="kbn-topbar"><div class="card-title">' + (window.uiIcon ? window.uiIcon('sparkles') : '') + esc(t('使用全局模型一键总结项目知识库', 'AI Project Wiki Synthesizer')) + '</div>' +
    '<button type="button" class="btn sm" data-kbn-act="home">' + esc(t('返回首页', 'Back')) + '</button></div>' +
    '<div class="kb-form-grid">' +
      '<label class="kb-field">' + esc(t('生成引擎', 'Mode')) + '<select id="kbn-sy-mode"><option value="auto">' + esc(t('自动（优先全局模型 / 无配置走深度结构扫描）', 'Auto (Global LLM / fallback Structural)')) + '</option><option value="structural">' + esc(t('极速 0-LLM 深度结构扫描', '0-LLM Structural Scan')) + '</option></select></label>' +
      '<label class="kb-field">' + esc(t('全局模型 Provider', 'Global Provider')) + '<select id="kbn-sy-prov"><option value="">' + esc(t('默认压缩/全局模型', 'Default Provider')) + '</option>' +
        providers.map(function(p){ return '<option value="' + esc(p.id) + '">' + esc((p.name || p.id) + ' (' + (p.model || '') + ')') + '</option>'; }).join('') +
      '</select></label>' +
      '<label class="kb-field"><input id="kbn-sy-html" type="checkbox" checked style="width:auto;margin-right:6px">' + esc(t('生成交互式动态 HTML 架构流程图', 'Generate animated HTML architecture diagram')) + '</label>' +
      '<label class="kb-field"><input id="kbn-sy-inc" type="checkbox" checked style="width:auto;margin-right:6px">' + esc(t('保留已 Pin 锁定的人工笔记不被覆盖', 'Preserve pinned notes')) + '</label>' +
    '</div>' +
    '<div class="kb-controls"><button type="button" class="btn primary" data-kbn-act="synth-run">' + esc(t('开始总结并生成笔记', 'Start Synthesize')) + '</button></div>';
}

function render(){
  var host = document.getElementById('kbn-host');
  if(!host) return;
  if(kbn.graphInstance){
    try{ kbn.graphInstance.destroy(); }catch(e){}
    kbn.graphInstance = null;
    kbn.graphCtrl = null;
  }
  var mainHtml = kbn.mode === 'home' ? renderHome() :
    kbn.mode === 'note' ? renderNoteView() :
    kbn.mode === 'graph' ? renderGraphView() :
    kbn.mode === 'edit' ? renderEditorView() : renderSynthView();
  host.innerHTML = '<div class="kbn-wrap">' + folderIconDefs() + renderSidebar() + '<section class="kbn-main">' + mainHtml + '</section></div>';
  if(kbn.mode === 'note' && kbn.note && kbn.note.format === 'html'){
    setTimeout(syncIframeTheme, 80);
  }else if(kbn.mode === 'graph' && typeof window.kbMountKnowledgeGraph === 'function'){
    var g = (kbn.tree && kbn.tree.graph) || {nodes: [], edges: []};
    var mount = document.getElementById('kbn-graph-mount');
    if(mount && g.nodes && g.nodes.length){
      kbn.graphInstance = window.kbMountKnowledgeGraph(mount, {
        mode: 'wiki',
        nodes: g.nodes,
        edges: g.edges || [],
        stateKey: 'wiki:' + (kbn.project || '_global'),
        t: t,
        onOpenNode: function(rawNode){ if(rawNode && rawNode.id) openNote(rawNode.id); }
      });
      kbn.graphCtrl = kbn.graphInstance;
    }
  }
}

function pollJob(jobId){
  clearInterval(kbn.jobTimer);
  kbn.jobTimer = setInterval(function(){
    fetchJson('/_board/api/kb/wiki/job?id=' + encodeURIComponent(jobId), {headers: headers()}, 6000)
      .then(function(res){
        if(!res.ok || !res.body || !res.body.job) return;
        kbn.job = res.body.job;
        if(kbn.job.status !== 'running'){
          clearInterval(kbn.jobTimer);
          if(typeof logOp === 'function') logOp(kbn.job.status === 'completed' ? t('项目知识库总结完成', 'Wiki synthesis completed') : (kbn.job.error || 'Failed'), kbn.job.status !== 'completed');
          kbn.job = null;
          loadTree();
        }else{
          render();
        }
      });
  }, 1000);
}

var bound = false;
function bindEvents(){
  if(bound) return;
  bound = true;
  document.addEventListener('keydown', function(ev){
    if(ev.key === 'Escape' && kbn.fullscreen){
      kbn.fullscreen = false;
      render();
    }
  });
  window.addEventListener('message', function(ev){
    if(ev.data && ev.data.type === 'kb-exit-fullscreen' && kbn.fullscreen){
      kbn.fullscreen = false;
      render();
    }
  });
  document.addEventListener('input', function(ev){
    if(!ev.target) return;
    if(ev.target.id === 'kbn-tree-q'){ kbn.filter = ev.target.value; render(); }
    if(ev.target.id === 'kbn-ed-content' && kbn.editor){
      kbn.editor.content = ev.target.value;
      var pv = document.getElementById('kbn-ed-preview');
      if(pv){
        pv.innerHTML = kbn.editor.format === 'html'
          ? '<iframe class="kbn-iframe" style="height:380px" sandbox="allow-scripts" srcdoc="' + esc(kbn.editor.content) + '"></iframe>'
          : '<div class="kbn-md" style="padding:10px;border:1px solid var(--line);border-radius:10px;max-height:380px;overflow:auto">' + renderMd(kbn.editor.content) + '</div>';
      }
    }
  });
  document.addEventListener('change', function(ev){
    if(ev.target && ev.target.id === 'kbn-ed-fmt' && kbn.editor){
      kbn.editor.format = ev.target.value;
      render();
    }
  });
  document.addEventListener('click', function(ev){
    var host = document.getElementById('kbn-host');
    if(!host || !host.contains(ev.target)) return;
    var fBtn = ev.target.closest('[data-kbn-folder]');
    if(fBtn){ var fn = fBtn.getAttribute('data-kbn-folder'); kbn.collapsed[fn] = !kbn.collapsed[fn]; render(); return; }
    var oBtn = ev.target.closest('[data-kbn-open]');
    if(oBtn){
      if(kbn.graphDragged && oBtn.classList && oBtn.classList.contains('kbn-gnode')){ kbn.graphDragged = false; return; }
      openNote(oBtn.getAttribute('data-kbn-open'));
      return;
    }
    var wBtn = ev.target.closest('[data-kbn-wiki]');
    if(wBtn){
      var title = wBtn.getAttribute('data-kbn-wiki').toLowerCase();
      var folders = (kbn.tree && kbn.tree.folders) || [];
      for(var i=0;i<folders.length;i++){
        var hit = (folders[i].items || []).find(function(x){ return x.title.toLowerCase() === title; });
        if(hit){ openNote(hit.id); return; }
      }
      return;
    }
    var sBtn = ev.target.closest('[data-kbn-scroll]');
    if(sBtn){ var target = document.getElementById(sBtn.getAttribute('data-kbn-scroll')); if(target) target.scrollIntoView({behavior:'smooth'}); return; }
    var aBtn = ev.target.closest('[data-kbn-act]');
    if(!aBtn) return;
    var act = aBtn.getAttribute('data-kbn-act');
    if(act === 'home'){ kbn.mode = 'home'; kbn.fullscreen = false; kbn.statusForm = null; render(); return; }
    if(act === 'g-zoom-in' && kbn.graphCtrl){ kbn.graphCtrl.zoomIn(); return; }
    if(act === 'g-zoom-out' && kbn.graphCtrl){ kbn.graphCtrl.zoomOut(); return; }
    if(act === 'g-fit' && kbn.graphCtrl){ kbn.graphCtrl.fit(); return; }
    if(act === 'g-reset' && kbn.graphCtrl){ kbn.graphCtrl.reset(); return; }
    if(act === 'only-attention'){ kbn.onlyAttention = !kbn.onlyAttention; render(); return; }
    if(act === 'audit-freshness'){
      postBoard('kb/wiki/freshness', {project: kbn.project}, 20000).then(function(res){
        var w = (res.body && res.body.wiki) || {};
        if(typeof logOp === 'function') logOp(t('时效体检完成：现行 ' + (w.fresh||0) + ' · 过时 ' + (w.stale||0) + ' · 废弃 ' + (w.deprecated||0), 'Freshness audit done'));
        loadTree();
      });
      return;
    }
    if(act === 'mark-fresh' && kbn.note){
      postBoard('kb/wiki/note/status', {project: kbn.project, id: kbn.note.id, freshness: 'fresh'}, 15000)
        .then(function(){ kbn.statusForm = null; openNote(kbn.note.id); loadTree(); });
      return;
    }
    if(act === 'mark-stale-open'){ kbn.statusForm = {target: 'stale'}; render(); return; }
    if(act === 'mark-dep-open'){ kbn.statusForm = {target: 'deprecated'}; render(); return; }
    if(act === 'mark-status-cancel'){ kbn.statusForm = null; render(); return; }
    if(act === 'mark-status-submit' && kbn.note && kbn.statusForm){
      var reasonEl = document.getElementById('kbn-st-reason');
      var supEl = document.getElementById('kbn-st-sup');
      postBoard('kb/wiki/note/status', {
        project: kbn.project,
        id: kbn.note.id,
        freshness: kbn.statusForm.target,
        reason: reasonEl ? reasonEl.value.trim() : '',
        supersededBy: supEl ? supEl.value : ''
      }, 15000).then(function(){ kbn.statusForm = null; openNote(kbn.note.id); loadTree(); });
      return;
    }
    if(act === 'graph'){ kbn.mode = 'graph'; render(); return; }
    if(act === 'synth-open'){ kbn.mode = 'synth'; render(); return; }
    if(act === 'go-cards'){
      var cardsTab = document.querySelector('[data-kb-tab="cards"]');
      if(cardsTab) cardsTab.click();
      return;
    }
    if(act === 'new-note'){
      kbn.editor = {folder: '核心设计', format: 'md', title: '', summary: '', content: '# 新笔记标题\n\n> 摘要说明\n\n- 支持 `[[笔记标题]]` 双向链接\n'};
      kbn.mode = 'edit';
      render();
      return;
    }
    if(act === 'edit-note' && kbn.note){ kbn.editor = Object.assign({}, kbn.note); kbn.mode = 'edit'; render(); return; }
    if(act === 'fullscreen'){ kbn.fullscreen = !kbn.fullscreen; render(); return; }
    if(act === 'pin-note' && kbn.note){
      postBoard('kb/wiki/note/save', Object.assign({}, kbn.note, {project: kbn.project, pinned: !kbn.note.pinned}), 15000)
        .then(function(){ openNote(kbn.note.id); loadTree(); });
      return;
    }
    if(act === 'del-note' && kbn.note){
      postBoard('kb/wiki/note/save', {project: kbn.project, id: kbn.note.id, delete: true}, 15000)
        .then(function(){ kbn.mode = 'home'; kbn.note = null; loadTree(); });
      return;
    }
    if(act === 'save-note' && kbn.editor){
      postBoard('kb/wiki/note/save', {
        project: kbn.project,
        id: kbn.editor.id || '',
        folder: document.getElementById('kbn-ed-folder').value.trim(),
        format: document.getElementById('kbn-ed-fmt').value,
        title: document.getElementById('kbn-ed-title').value.trim(),
        summary: document.getElementById('kbn-ed-summary').value.trim(),
        content: document.getElementById('kbn-ed-content').value
      }, 20000).then(function(res){
        if(res.ok && res.body && res.body.note){
          kbn.note = res.body.note; kbn.noteId = res.body.note.id; kbn.mode = 'note'; loadTree();
        }
      });
      return;
    }
    if(act === 'synth-incremental'){
      postBoard('kb/wiki/synthesize', {
        project: kbn.project,
        mode: 'auto',
        includeHtml: true,
        incremental: true
      }, 15000).then(function(res){
        if(res.ok && res.body && res.body.job){
          kbn.job = res.body.job;
          render();
          pollJob(kbn.job.jobId);
        }
      });
      return;
    }
    if(act === 'synth-run'){
      postBoard('kb/wiki/synthesize', {
        project: kbn.project,
        mode: document.getElementById('kbn-sy-mode').value,
        providerId: document.getElementById('kbn-sy-prov').value,
        includeHtml: !!document.getElementById('kbn-sy-html').checked,
        incremental: !!document.getElementById('kbn-sy-inc').checked
      }, 15000).then(function(res){
        if(res.ok && res.body && res.body.job){
          kbn.job = res.body.job;
          kbn.mode = 'home';
          render();
          pollJob(kbn.job.jobId);
        }
      });
      return;
    }
  });
}

window.kbRenderMarkdown = function(text){ return renderMd(text || '', {toc: []}); };

window.kbNotebookMount = function(container, ctx){
  if(!container) return;
  bindEvents();
  var proj = (ctx && ctx.project) || '_global';
  kbn.providers = (ctx && ctx.providers) || [];
  container.innerHTML = '<div id="kbn-host"></div>';
  if(kbn.project !== proj || !kbn.tree){
    kbn.project = proj;
    kbn.mode = 'home';
    kbn.note = null;
    loadTree();
  }else{
    render();
  }
};

window.KbHubHelpers = {
  renderOverview: function(kbState, ctx){
    var kbEsc = ctx.esc, kbT = ctx.t;
    var hl = kbState.health || {score: 100, grade: 'A', counts: {}, inbox: [], lastRun: '--', nextRun: '--', mode: 'structural'};
    var c = hl.counts || {};
    var score = hl.score != null ? hl.score : 100;
    var grade = hl.grade || 'A';
    var gradeCls = (grade === 'A' || grade === 'B') ? 'ok' : (grade === 'C' ? 'warn' : 'bad');
    var r = 21, circ = 2 * Math.PI * r, dash = (score / 100) * circ;
    var ringColor = gradeCls === 'ok' ? 'var(--kb-ok)' : (gradeCls === 'warn' ? 'var(--kb-warn)' : 'var(--kb-bad)');
    var snrPct = hl.snr != null ? Math.round(Number(hl.snr) * 100) : 100;
    var bdText = (hl.scoreBreakdown || []).map(function(b){ return b.label + ' (-' + b.deduct + ')'; }).join(' · ');
    var cfg = (kbState.data && kbState.data.config) || {};
    var sched = (kbState.data && kbState.data.scheduler) || {};
    var amode = cfg.autonomyMode || sched.autonomyMode || 'semi_auto';
    var amodeLbl = amode === 'full_auto' ? kbT('全自动自治', 'Full Auto') : (amode === 'supervised' ? kbT('人工监督', 'Supervised') : kbT('半自动自治', 'Semi-Auto'));
    var reactiveTxt = (cfg.autoEvolveEnabled !== false) ? kbT('实时自进化已开启', 'Reactive On') : kbT('实时自进化已关闭', 'Reactive Off');
    var html = '';
    html += '<div class="kb-kpi-row">' +
      '<button type="button" class="kb-kpi ' + gradeCls + '" data-kb-jump="cards" title="' + kbEsc(bdText || kbT('全部指标健康', 'All healthy')) + '">' +
        '<div class="kb-ring"><svg viewBox="0 0 54 54"><circle cx="27" cy="27" r="' + r + '" fill="none" stroke="var(--line)" stroke-width="5"/><circle cx="27" cy="27" r="' + r + '" fill="none" stroke="' + ringColor + '" stroke-width="5" stroke-dasharray="' + dash.toFixed(1) + ' ' + circ.toFixed(1) + '" stroke-linecap="round"/></svg><span class="kb-ring-grade">' + kbEsc(grade) + '</span></div>' +
        '<div><div class="kb-kpi-num">' + score + '</div><div class="kb-kpi-lbl">' + kbEsc(kbT('健康分 (0-100)', 'Health Score')) + '</div></div>' +
      '</button>' +
      '<button type="button" class="kb-kpi ok" data-kb-jump="cards" data-kb-st="active"><div><div class="kb-kpi-num">' + (c.curatedActive != null ? c.curatedActive : (c.active || 0)) + '</div><div class="kb-kpi-lbl">' + kbEsc(kbT('核心知识卡', 'Core Cards')) + '</div></div></button>' +
      '<button type="button" class="kb-kpi warn" data-kb-jump="cards" data-kb-st="candidate"><div><div class="kb-kpi-num">' + (c.candidate || 0) + '</div><div class="kb-kpi-lbl">' + kbEsc(kbT('待审核候选', 'Candidates')) + '</div></div></button>' +
      '<button type="button" class="kb-kpi bad" data-kb-jump="cards" data-kb-st="stale"><div><div class="kb-kpi-num">' + (c.stale || 0) + '</div><div class="kb-kpi-lbl">' + kbEsc(kbT('疑似过时', 'Stale')) + '</div></div></button>' +
      '<button type="button" class="kb-kpi" data-kb-jump="cards" title="' + kbEsc(kbT('信噪比 = 核心卡 / (核心卡 + 活跃流水)；已归档历史 ', 'SNR = Core / (Core + Active Episodes); Archived ') + (c.archived || 0)) + '"><div><div class="kb-kpi-num">' + snrPct + '%</div><div class="kb-kpi-lbl">' + kbEsc(kbT('信噪比 · 流水 ', 'SNR · Ep ') + (c.episode || 0)) + '</div></div></button>' +
    '</div>';
    if(bdText){
      html += '<div class="kb-sub" style="margin:-4px 0 10px 2px">' + kbEsc(kbT('扣分明细：', 'Score Deductions: ') + bdText) + '</div>';
    }
    html += '<div class="kb-sub" style="margin:0 0 10px 2px;display:flex;gap:8px;flex-wrap:wrap;align-items:center">' +
      '<span class="kb-badge cat">' + kbEsc(kbT('Agent 自治策略：', 'Autonomy: ') + amodeLbl) + '</span>' +
      '<span class="kb-badge fresh">' + kbEsc(reactiveTxt) + (sched.reactiveCount ? (' · ' + sched.reactiveCount + kbT('次', 'x')) : '') + '</span>' +
      '<span>MCP: <code>kb_brief</code> / <code>kb_search</code> / <code>kb_contribute</code> / <code>kb_feedback</code> / <code>kb_govern</code></span>' +
    '</div>';
    var inbox = hl.inbox || [];
    var hasGap = inbox.some(function(it){ return it.type === 'gap'; });
    var inboxHtml = inbox.length ? ('<div class="kb-inbox-list">' + inbox.map(function(it){
      var btns = '';
      if(it.type === 'candidate'){
        btns = '<button class="btn sm primary" type="button" data-kb-act="promote" data-kb-id="' + kbEsc(it.id) + '">' + (window.uiIcon ? window.uiIcon('check') : '') + kbEsc(kbT('采纳', 'Approve')) + '</button>' +
               '<button class="btn sm" type="button" data-kb-act="archive" data-kb-id="' + kbEsc(it.id) + '">' + kbEsc(kbT('驳回', 'Reject')) + '</button>';
      }else if(it.type === 'stale'){
        btns = '<button class="btn sm" type="button" data-kb-act="verify-fresh" data-kb-id="' + kbEsc(it.id) + '">' + (window.uiIcon ? window.uiIcon('check') : '') + kbEsc(kbT('核验有效', 'Verify')) + '</button>' +
               '<button class="btn sm red" type="button" data-kb-act="deprecate" data-kb-id="' + kbEsc(it.id) + '">' + (window.uiIcon ? window.uiIcon('ban') : '') + kbEsc(kbT('废弃', 'Deprecate')) + '</button>' +
               '<button class="btn sm primary" type="button" data-kb-act="heal-run">' + (window.uiIcon ? window.uiIcon('sparkles') : '') + kbEsc(kbT('AI修复', 'AI Fix')) + '</button>';
      }else if(it.type === 'duplicate'){
        btns = '<button class="btn sm primary" type="button" data-kb-act="merge" data-kb-id="' + kbEsc(it.id) + '" data-kb-into="' + kbEsc(it.otherId) + '">' + kbEsc(kbT('合并', 'Merge')) + '</button>';
      }else if(it.type === 'junk'){
        btns = '<button class="btn sm" type="button" data-kb-act="archive" data-kb-id="' + kbEsc(it.id) + '">' + kbEsc(kbT('归档', 'Archive')) + '</button>';
      }else if(it.type === 'wiki_contaminated'){
        btns = '<button class="btn sm primary" type="button" data-kb-act="heal-run">' + (window.uiIcon ? window.uiIcon('bolt') : '') + kbEsc(kbT('立即自愈重建', 'Heal & Rebuild')) + '</button>';
      }else if(it.type === 'low_snr'){
        btns = '<button class="btn sm primary" type="button" data-kb-act="trim-episodes">' + (window.uiIcon ? window.uiIcon('sparkles') : '') + kbEsc(kbT('一键精简流水', 'Trim Episodes')) + '</button>' +
               '<button class="btn sm" type="button" data-kb-act="heal-run">' + (window.uiIcon ? window.uiIcon('bolt') : '') + kbEsc(kbT('一键自愈', 'Self-Heal')) + '</button>';
      }else if(it.type === 'gap'){
        btns = '<button class="btn sm primary" type="button" data-kb-act="ai-fill-gap" data-kb-title="' + kbEsc(it.title) + '">' + (window.uiIcon ? window.uiIcon('sparkles') : '') + kbEsc(kbT('AI 补卡', 'AI Draft')) + '</button>' +
               '<button class="btn sm" type="button" data-kb-act="new-from-gap" data-kb-title="' + kbEsc(it.title) + '">' + kbEsc(kbT('+ 补一张卡', '+ Fill Gap')) + '</button>' +
               '<button class="btn sm" type="button" data-kb-act="dismiss-gap" data-kb-title="' + kbEsc(it.title) + '">' + kbEsc(kbT('忽略', 'Dismiss')) + '</button>';
      }
      var typeLbl = {candidate: kbT('待审核', 'Candidate'), stale: kbT('过时', 'Stale'), duplicate: kbT('重复', 'Duplicate'), junk: kbT('低质', 'Junk'), wiki_contaminated: kbT('Wiki污染', 'Wiki Issue'), low_snr: kbT('信噪比', 'Low SNR'), gap: kbT('缺口', 'Gap')}[it.type] || it.type;
      return '<div class="kb-inbox-item">' +
        '<div class="kb-inbox-main"><div style="display:flex;align-items:center;gap:6px"><span class="kb-badge ' + kbEsc(it.type) + '">' + kbEsc(typeLbl) + '</span>' +
        '<span class="kb-inbox-title"' + (it.id ? (' data-kb-open-card="' + kbEsc(it.id) + '" style="cursor:pointer"') : '') + '>' + kbEsc(it.title) + '</span></div>' +
        '<div class="kb-inbox-reason">' + kbEsc(it.reason) + '</div></div>' +
        '<div class="kb-actions">' + btns + '</div></div>';
    }).join('') + '</div>') : '<div class="empty"><span class="kb-empty-ico">' + (window.uiIcon ? window.uiIcon('check-circle') : '') + '</span>' + kbEsc(kbT('知识库很健康，没有待办', 'Knowledge base is healthy with zero pending items')) + '</div>';
    var tl = kbState.timeline || [];
    var tlHtml = tl.length ? ('<div class="kb-timeline">' + tl.slice(0, 15).map(function(ev){
      var actStr = String(ev.action || '');
      var icoKind = ev.kind === 'run' ? 'run' : (actStr.indexOf('merge') >= 0 ? 'merge' : ((actStr.indexOf('stale') >= 0 || actStr.indexOf('gap') >= 0) ? 'stale' : 'note'));
      var icoId = icoKind === 'run' ? 'bolt' : (icoKind === 'merge' ? 'link' : (icoKind === 'stale' ? 'alert' : 'file-text'));
      var txtBody = ev.entryId
        ? ('<span class="kb-tl-link" data-kb-open-card="' + kbEsc(ev.entryId) + '">' + kbEsc(ev.text) + '</span>')
        : kbEsc(ev.text);
      return '<div class="kb-tl-row"><span class="kb-tl-ico is-' + icoKind + '">' + (window.uiIcon ? window.uiIcon(icoId) : '') + '</span><span class="kb-tl-txt"><b>' + kbEsc(ev.actor || 'system') + '</b> · ' + txtBody + '</span><span class="kb-tl-ts">' + kbEsc((ev.ts || '').slice(5, 16)) + '</span></div>';
    }).join('') + '</div>') : '<div class="empty">' + kbEsc(kbT('暂无进化动态', 'No timeline events yet')) + '</div>';
    var guideHtml = '<details class="kb-panel kb-guide"><summary><span>' + kbEsc(kbT('它是怎么运转的 · 自进化与 Agent 接入指南', 'How It Works · Self-Evolution & Agent Protocol')) + '</span><span class="kb-badge">L0/L1/L2 + Sleep-Time</span></summary>' +
      '<div class="kb-guide-steps">' +
        '<span class="kb-guide-step">1. Agent 贡献</span><span class="kb-guide-step">2. 候选隔离 24h</span><span class="kb-guide-step">3. 夜间治理/合并</span><span class="kb-guide-step">4. 时效体检</span><span class="kb-guide-step">5. 一键自愈</span>' +
      '</div>' +
      '<div class="kb-sub">' + kbEsc(kbT('日常无需手工维护：有空看左侧收件箱，或点右上角「一键自愈」；其余交给凌晨定时治理。', 'Zero-maintenance loop: clear Inbox when free or click Self-Heal; nightly curation handles the rest.')) + '</div>' +
      '<div class="kb-cmd-row"><span>allharness kb brief</span><button class="btn sm" type="button" data-kb-copy="allharness kb brief">' + kbEsc(kbT('复制', 'Copy')) + '</button></div>' +
      '<div class="kb-cmd-row"><span>allharness kb search "&lt;关键词&gt;"</span><button class="btn sm" type="button" data-kb-copy="allharness kb search \"\"">' + kbEsc(kbT('复制', 'Copy')) + '</button></div>' +
      '<div class="kb-cmd-row"><span>allharness kb add --category architecture_rule --title "..." --summary "..."</span><button class="btn sm" type="button" data-kb-copy="allharness kb add --category architecture_rule --title \"\" --summary \"\"">' + kbEsc(kbT('复制', 'Copy')) + '</button></div>' +
      '<div class="kb-sub" style="margin-top:6px">MCP: <code>kb_brief</code> / <code>kb_search</code> / <code>kb_get</code> / <code>kb_contribute</code> / <code>kb_feedback</code> / <code>kb_govern</code> / <code>kb_wiki_*</code></div>' +
    '</details>';
    return html + '<div class="kb-two-col">' +
      '<div class="kb-panel"><div class="kb-panel-title"><span>' + kbEsc(kbT('待处理收件箱', 'Actionable Inbox')) + '</span><div class="kb-actions">' +
        (hasGap ? ('<button class="btn sm" type="button" data-kb-act="dismiss-all-gaps">' + kbEsc(kbT('忽略全部缺口', 'Dismiss All Gaps')) + '</button>') : '') +
        '<span class="kb-badge">' + inbox.length + '</span></div></div>' + inboxHtml + '</div>' +
      '<div style="display:flex;flex-direction:column;gap:12px">' +
        '<div class="kb-panel"><div class="kb-panel-title"><span>' + kbEsc(kbT('进化时间线', 'Evolution Timeline')) + '</span></div>' + tlHtml + '</div>' +
        guideHtml +
      '</div></div>';
  },
  renderOps: function(d, ctx){
    var kbEsc = ctx.esc, kbT = ctx.t;
    var b = d.brief || {};
    var tok = b.estimatedTokens || 0;
    var pct = Math.min(100, Math.round((tok / 300) * 100));
    var runs = d.runs || [];
    var snaps = d.snapshots || [];
    var cfg = d.config || {};
    var providers = d.providers || [];
    return '<div class="kb-two-col">' +
      '<div class="kb-panel">' +
        '<div class="kb-panel-title"><span>' + kbEsc(kbT('L0 极简名片（Agent 开局注入）', 'L0 Compact Brief (<=300 tok)')) + '</span>' +
        '<button class="btn sm" type="button" data-kb-act="copy-brief">' + kbEsc(kbT('复制名片', 'Copy')) + '</button></div>' +
        '<div class="kb-sub">' + kbEsc(kbT('当前预估 Token：', 'Estimated Tokens: ')) + tok + ' / 300</div>' +
        '<div class="kb-meter"><span style="width:' + pct + '%"></span></div>' +
        '<pre class="kb-pre" id="kb-brief-pre">' + kbEsc(b.markdown || '') + '</pre>' +
      '</div>' +
      '<div class="kb-panel">' +
        '<div class="kb-panel-title"><span>' + kbEsc(kbT('夜间治理与快照回滚', 'Curation & Snapshots')) + '</span>' +
        '<div class="kb-actions"><button class="btn sm" type="button" data-kb-act="curate-dry">' + kbEsc(kbT('预览治理', 'Dry-Run')) + '</button>' +
        '<button class="btn sm primary" type="button" data-kb-act="curate-one">' + kbEsc(kbT('立即治理', 'Curate')) + '</button></div></div>' +
        (runs.slice(0, 6).map(function(r){
          return '<div class="kb-row"><div><b>' + kbEsc(r.trigger + ' (' + r.mode + ')') + '</b><div class="kb-sub">' + kbEsc(r.diffSummary || '') + '</div></div><span class="kb-sub">' + kbEsc((r.finishedAt || r.startedAt || '').slice(5, 16)) + '</span></div>';
        }).join('') || '<div class="empty">' + kbEsc(kbT('尚无治理记录', 'No runs')) + '</div>') +
        '<div class="kb-facet-title" style="margin-top:6px">' + kbEsc(kbT('快照回滚', 'Snapshots')) + '</div>' +
        (snaps.slice(0, 6).map(function(s){
          return '<div class="kb-row"><span class="mono">' + kbEsc(s.snapshotId + ' (' + s.entryCount + ')') + '</span><button class="btn sm" type="button" data-kb-act="rollback" data-kb-snap="' + kbEsc(s.snapshotId) + '">' + kbEsc(kbT('回滚', 'Rollback')) + '</button></div>';
        }).join('') || '<div class="empty">' + kbEsc(kbT('暂无快照', 'No snapshots')) + '</div>') +
      '</div>' +
    '</div>' +
    '<div class="kb-panel">' +
      '<div class="kb-panel-title"><span>' + kbEsc(kbT('存储路径与凌晨治理设置', 'Storage & Nightly Schedule')) + '</span></div>' +
      '<div class="kb-form-grid">' +
        '<label class="kb-field wide">' + kbEsc(kbT('知识库根目录', 'KB Storage Root')) +
          '<div style="display:flex;gap:8px"><input id="kb-cfg-root" type="text" value="' + kbEsc(cfg.storageRoot || '') + '">' +
          '<button class="btn sm" type="button" data-kb-act="browse-root">' + kbEsc(kbT('浏览', 'Browse')) + '</button></div></label>' +
        '<label class="kb-field"><input id="kb-cfg-migrate" type="checkbox" checked style="width:auto;margin-right:6px">' + kbEsc(kbT('修改目录时自动迁移', 'Migrate on change')) + '</label>' +
        '<label class="kb-field"><input id="kb-cfg-mirror" type="checkbox"' + (cfg.mirrorToProjectRepo ? ' checked' : '') + ' style="width:auto;margin-right:6px">' + kbEsc(kbT('镜像到项目 .allharness/kb/', 'Mirror to .allharness/kb/')) + '</label>' +
        '<label class="kb-field"><input id="kb-cfg-sched-on" type="checkbox"' + (cfg.scheduleEnabled !== false ? ' checked' : '') + ' style="width:auto;margin-right:6px">' + kbEsc(kbT('启用凌晨定时治理', 'Nightly Schedule')) + '</label>' +
        '<label class="kb-field">' + kbEsc(kbT('执行时间 (HH:MM)', 'Time')) + '<input id="kb-cfg-time" type="text" value="' + kbEsc(cfg.scheduleTime || '03:30') + '"></label>' +
        '<label class="kb-field">' + kbEsc(kbT('治理模型策略', 'LLM Mode')) + '<select id="kb-cfg-llmmode">' +
          '<option value="auto"' + (cfg.llmMode === 'auto' ? ' selected' : '') + '>auto</option>' +
          '<option value="provider"' + (cfg.llmMode === 'provider' ? ' selected' : '') + '>provider</option>' +
          '<option value="structural"' + (cfg.llmMode === 'structural' ? ' selected' : '') + '>structural (0-LLM)</option>' +
        '</select></label>' +
        '<label class="kb-field">' + kbEsc(kbT('指定 Provider', 'Provider')) + '<select id="kb-cfg-provider"><option value="">--</option>' + providers.map(function(p){
          return '<option value="' + kbEsc(p.id) + '"' + (p.id === cfg.providerId ? ' selected' : '') + '>' + kbEsc((p.name || p.id) + ' (' + (p.model || '') + ')') + '</option>';
        }).join('') + '</select></label>' +
        '<label class="kb-field">' + kbEsc(kbT('单次 Token 上限', 'Max Tokens')) + '<input id="kb-cfg-tokens" type="number" value="' + kbEsc(cfg.maxTokensPerRun || 16000) + '"></label>' +
        '<label class="kb-field">' + kbEsc(kbT('活跃卡上限', 'Max Active')) + '<input id="kb-cfg-maxentries" type="number" value="' + kbEsc(cfg.maxActiveEntries || 120) + '"></label>' +
        '<label class="kb-field">' + kbEsc(kbT('Agent 自治模式', 'Autonomy Mode')) + '<select id="kb-cfg-autonomy">' +
          '<option value="supervised"' + (cfg.autonomyMode === 'supervised' ? ' selected' : '') + '>' + kbEsc(kbT('supervised (人工监督)', 'supervised')) + '</option>' +
          '<option value="semi_auto"' + ((!cfg.autonomyMode || cfg.autonomyMode === 'semi_auto') ? ' selected' : '') + '>' + kbEsc(kbT('semi_auto (半自动自治)', 'semi_auto')) + '</option>' +
          '<option value="full_auto"' + (cfg.autonomyMode === 'full_auto' ? ' selected' : '') + '>' + kbEsc(kbT('full_auto (全自动自治)', 'full_auto')) + '</option>' +
        '</select></label>' +
        '<label class="kb-field"><input id="kb-cfg-autoevolve" type="checkbox"' + (cfg.autoEvolveEnabled !== false ? ' checked' : '') + ' style="width:auto;margin-right:6px">' + kbEsc(kbT('启用事件驱动实时自进化', 'Reactive Auto-Evolve')) + '</label>' +
        '<label class="kb-field">' + kbEsc(kbT('实时自进化冷却 (秒)', 'Cooldown (sec)')) + '<input id="kb-cfg-cooldown" type="number" value="' + kbEsc(cfg.autoEvolveCooldownSec || 300) + '"></label>' +
        '<label class="kb-field">' + kbEsc(kbT('共识自动晋升阈值', 'Corroborations')) + '<input id="kb-cfg-corrob" type="number" value="' + kbEsc(cfg.autoPromoteMinCorroborations || 2) + '"></label>' +
      '</div>' +
      '<div class="kb-actions">' +
        '<button class="btn primary" type="button" data-kb-act="save-config">' + kbEsc(kbT('保存配置', 'Save Config')) + '</button>' +
        '<button class="btn" type="button" data-kb-act="rebuild">' + kbEsc(kbT('从 Markdown 重建索引', 'Rebuild Index')) + '</button>' +
        '<button class="btn" type="button" data-kb-act="distill-episodes">' + kbEsc(kbT('提炼高价值流水为知识卡', 'Distill Episodes')) + '</button>' +
        '<button class="btn" type="button" data-kb-act="prune-ghosts">' + kbEsc(kbT('清理空/测试幽灵项目', 'Prune Ghost Projects')) + '</button>' +
      '</div>' +
    '</div>';
  }
};
})();
