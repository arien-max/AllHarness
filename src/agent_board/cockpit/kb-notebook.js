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
  editor: null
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

function renderSidebar(){
  var tree = kbn.tree || {folders: [], totalNotes: 0};
  var q = (kbn.filter || '').toLowerCase();
  var html = '<aside class="kbn-side">' +
    '<div class="kbn-side-head"><b>' + esc(t('项目知识库', 'Project Wiki')) + '</b><span class="kb-badge">' + (tree.totalNotes || 0) + '</span></div>' +
    '<input class="kbn-side-search" id="kbn-tree-q" type="search" value="' + esc(kbn.filter) + '" placeholder="' + esc(t('筛选目录或笔记…', 'Filter notes…')) + '">' +
    '<button type="button" class="kbn-home-btn' + (kbn.onlyAttention ? ' active' : '') + '" data-kbn-act="only-attention"><span>⚠ ' + esc(t('仅看需复核 / 过时', 'Attention Only')) + '</span></button>' +
    '<button type="button" class="kbn-home-btn' + (kbn.mode === 'home' ? ' active' : '') + '" data-kbn-act="home"><span>📄 ' + esc(t('项目知识库首页', 'Wiki Home')) + '</span></button>';

  (tree.folders || []).forEach(function(grp){
    var items = (grp.items || []).filter(function(it){
      if(kbn.onlyAttention && (!it.freshness || it.freshness === 'fresh')) return false;
      return !q || it.title.toLowerCase().indexOf(q) >= 0 || grp.folder.toLowerCase().indexOf(q) >= 0;
    });
    if(!items.length) return;
    var isCol = !!kbn.collapsed[grp.folder] && !q;
    html += '<div>' +
      '<button type="button" class="kbn-folder-btn" data-kbn-folder="' + esc(grp.folder) + '">' +
        '<span class="kbn-folder-left"><svg class="kbn-folder-icon" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M3.5 7.5a2 2 0 0 1 2-2h4.2l2.1 2.2h6.7a2 2 0 0 1 2 2v8.8a2 2 0 0 1-2 2h-13a2 2 0 0 1-2-2z"/><path d="M3.5 10.5h17M8 14.5h8M12 12.5v4"/></svg><span>' + esc(grp.folder) + '</span></span>' +
        '<span>' + (isCol ? '›' : '⌄') + '</span>' +
      '</button>';
    if(!isCol){
      items.forEach(function(it){
        var fr = it.freshness || 'fresh';
        var act = (kbn.mode === 'note' && kbn.noteId === it.id) ? ' active' : '';
        var depCls = fr === 'deprecated' ? ' deprecated' : '';
        html += '<button type="button" class="kbn-note-btn' + act + depCls + '" data-kbn-open="' + esc(it.id) + '">' +
          '<span class="kbn-note-title"><span class="kbn-dot ' + esc(fr) + '" title="' + esc(fr) + '"></span> ' + (it.pinned ? '📌 ' : '') + esc(it.title) + '</span>' +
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
  var driftTag = tree.drift ? '<span class="kb-badge stale">' + esc(t('代码已更新，建议增量刷新', 'Code drifted since last synth')) + '</span>' : '';
  var html = '<div class="kbn-topbar"><div>' +
      '<div class="kbn-hero-title">' + esc(t('项目知识库', 'Project Knowledge Wiki')) + '</div>' +
      '<div class="kb-sub">' + esc(t('本库共有 ', 'This wiki has ') + (tree.totalNotes || 0) + t(' 篇专题笔记，支持 Markdown 与动态 HTML 架构图 · ', ' notes (MD + animated HTML) · ') + (kbn.project || '')) + '</div>' +
    '</div>' + driftTag + '</div>' +
    '<div class="kbn-links-bar">' +
      '<button type="button" class="kbn-link-act" data-kbn-act="graph">' + esc(t('查看关系图', 'View Graph')) + '</button> · ' +
      '<button type="button" class="kbn-link-act" data-kbn-act="go-cards">' + esc(t('搜索知识库', 'Search KB')) + '</button> · ' +
      '<button type="button" class="kbn-link-act" data-kbn-act="synth-open">' + esc(t('✨ 全局模型一键总结', '✨ AI Synthesize')) + '</button> · ' +
      '<button type="button" class="kbn-link-act" data-kbn-act="new-note">' + esc(t('+ 新建笔记 (MD/HTML)', '+ New Note')) + '</button>' +
    '</div>';

  var h = tree.health || {fresh: 0, aging: 0, stale: 0, deprecated: 0};
  html += '<div class="kbn-health"><div class="kbn-health-pills">' +
    '<span><span class="kbn-dot fresh"></span> ' + esc(t('现行有效 ', 'Fresh ')) + (h.fresh || 0) + '</span>' +
    '<span><span class="kbn-dot aging"></span> ' + esc(t('需复核 ', 'Aging ')) + (h.aging || 0) + '</span>' +
    '<span><span class="kbn-dot stale"></span> ' + esc(t('疑似过时 ', 'Stale ')) + (h.stale || 0) + '</span>' +
    '<span><span class="kbn-dot deprecated"></span> ' + esc(t('已废弃 ', 'Deprecated ')) + (h.deprecated || 0) + '</span>' +
    '</div><button type="button" class="btn sm" data-kbn-act="audit-freshness">' + esc(t('🔍 立即时效体检', '🔍 Audit Freshness')) + '</button></div>';

  if(kbn.job){
    html += '<div class="kbn-progress"><b>' + esc(kbn.job.message || kbn.job.status) + '</b><div class="kb-meter"><span style="width:' + (kbn.job.progress || 10) + '%"></span></div></div>';
  }

  if(!(tree.folders || []).length){
    html += '<div class="empty">' + esc(t('当前项目尚未生成笔记。点击上方「✨ 全局模型一键总结」立即自动扫描仓库并生成结构化笔记与动态架构图！', 'No wiki notes yet. Click AI Synthesize above to generate architecture notes & diagrams!')) + '</div>';
    return html;
  }

  html += '<div class="kbn-home-grid">';
  (tree.folders || []).forEach(function(grp){
    html += '<div class="kbn-sec-card"><h3>' + esc(grp.folder) + '</h3><ul class="kbn-sec-list">' +
      (grp.items || []).map(function(it){
        return '<li><a data-kbn-open="' + esc(it.id) + '">' + esc(it.title) + '</a> <span class="kbn-fmt ' + esc(it.format) + '">' + esc((it.format || 'md').toUpperCase()) + '</span></li>';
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
  var supBtn = n.supersededBy ? (' <button type="button" class="kbn-link-act" data-kbn-open="' + esc(n.supersededBy) + '">' + esc(t('👉 前往替代笔记', '👉 Replacement')) + '</button>') : '';
  var banner = '<div class="kbn-banner ' + esc(fr) + '">' +
    '<div><b>' + esc(frLabel) + '</b> · ' + esc(n.staleReason || (t('核验于 ', 'Verified ') + (n.verifiedAt || n.updatedAt || '--') + (n.gitHead ? (' · HEAD ' + n.gitHead) : ''))) + esc(commitsTxt) + supBtn + '</div>' +
    '<div class="kb-actions">' +
      '<button type="button" class="btn sm" data-kbn-act="mark-fresh">' + esc(t('✓ 核验有效', '✓ Verify')) + '</button>' +
      '<button type="button" class="btn sm" data-kbn-act="mark-stale-open">' + esc(t('⚠ 标过时', '⚠ Stale')) + '</button>' +
      '<button type="button" class="btn sm" data-kbn-act="mark-dep-open">' + esc(t('⛔ 标废弃', '⛔ Deprecate')) + '</button>' +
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
          '<button type="button" class="btn sm primary" data-kbn-act="fullscreen">✕ ' + esc(t('退出全屏 (Esc)', 'Exit Fullscreen (Esc)')) + '</button>' +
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
  var edges = g.edges || [];
  var W = 920, H = 520;
  var folders = [];
  var byFolder = {};
  nodes.forEach(function(n){
    var f = n.folder || '核心设计';
    if(!byFolder[f]){ byFolder[f] = []; folders.push(f); }
    byFolder[f].push(n);
  });
  var palette = ['#38bdf8', '#818cf8', '#34d399', '#f59e0b', '#c084fc', '#fb7185', '#2dd4bf'];
  var folderColor = {};
  folders.forEach(function(f, i){ folderColor[f] = palette[i % palette.length]; });

  // Group nodes cleanly into columns by folder so labels never collide
  var pos = {};
  var deg = {};
  edges.forEach(function(e){ deg[e.from] = (deg[e.from] || 0) + 1; deg[e.to] = (deg[e.to] || 0) + 1; });
  var cols = Math.max(1, Math.min(4, folders.length));
  var rows = Math.ceil(folders.length / cols);
  var cellW = (W - 80) / cols;
  var cellH = (H - 80) / Math.max(1, rows);
  folders.forEach(function(f, fi){
    var col = fi % cols, row = Math.floor(fi / cols);
    var gx = 40 + col * cellW + cellW / 2;
    var gy = 48 + row * cellH + cellH / 2;
    var list = byFolder[f];
    var subR = Math.min(cellW, cellH) * (list.length > 1 ? 0.30 : 0);
    list.forEach(function(n, ni){
      var ang = (2 * Math.PI * ni) / Math.max(1, list.length) - Math.PI / 2;
      pos[n.id] = {
        x: gx + subR * Math.cos(ang),
        y: gy + subR * Math.sin(ang),
        color: n.format === 'html' ? '#38bdf8' : folderColor[f],
        node: n
      };
    });
  });

  var svg = '<svg class="kbn-graph-svg" viewBox="0 0 ' + W + ' ' + H + '">' +
    '<defs><marker id="kbn-arr" viewBox="0 0 10 10" refX="26" refY="5" markerWidth="6" markerHeight="6" orient="auto"><path d="M0 1.5L9 5L0 8.5z" fill="#60a5fa"/></marker></defs>';

  // Folder cluster subtle halos
  folders.forEach(function(f, fi){
    var col = fi % cols, row = Math.floor(fi / cols);
    var bx = 46 + col * cellW, by = 36 + row * cellH;
    svg += '<rect x="' + bx + '" y="' + by + '" width="' + (cellW - 12) + '" height="' + (cellH - 12) + '" rx="12" fill="rgba(148,163,184,0.04)" stroke="' + folderColor[f] + '" stroke-opacity="0.22" stroke-dasharray="4 4"/>' +
      '<text x="' + (bx + 10) + '" y="' + (by + 16) + '" fill="' + folderColor[f] + '" font-size="10.5" font-weight="700">' + esc(f) + '</text>';
  });

  edges.forEach(function(e){
    var a = pos[e.from], b = pos[e.to];
    if(!a || !b) return;
    var mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2 - (e.kind === 'link' ? 18 : -14);
    var isLink = e.kind === 'link';
    svg += '<path d="M ' + a.x + ' ' + a.y + ' Q ' + mx + ' ' + my + ' ' + b.x + ' ' + b.y + '" fill="none" stroke="' + (isLink ? '#60a5fa' : '#94a3b8') + '" stroke-opacity="' + (isLink ? '0.68' : '0.32') + '" stroke-width="' + (isLink ? '1.8' : '1.2') + '"' + (isLink ? ' marker-end="url(#kbn-arr)"' : ' stroke-dasharray="4 4"') + '/>';
  });
  nodes.forEach(function(n){
    var p = pos[n.id];
    var r = Math.min(24, 15 + (deg[n.id] || 0) * 1.4);
    var lbl = n.title.length > 16 ? (n.title.slice(0, 15) + '…') : n.title;
    svg += '<g class="kbn-gnode" style="cursor:pointer" data-kbn-open="' + esc(n.id) + '">' +
      '<title>' + esc(n.title + ' (' + (n.folder || '') + ')') + '</title>' +
      '<circle cx="' + p.x + '" cy="' + p.y + '" r="' + (r + 4) + '" fill="' + p.color + '" fill-opacity="0.14"/>' +
      '<circle cx="' + p.x + '" cy="' + p.y + '" r="' + r + '" fill="' + p.color + '" fill-opacity="0.9" stroke="#f8fafc" stroke-width="1.6"/>' +
      '<text x="' + p.x + '" y="' + (p.y + 3.5) + '" text-anchor="middle" fill="#ffffff" font-size="9.5" font-weight="700">' + esc((n.format || 'md').toUpperCase()) + '</text>' +
      '<rect x="' + (p.x - Math.min(72, lbl.length * 5.2 + 8)) + '" y="' + (p.y + r + 5) + '" width="' + Math.min(144, lbl.length * 10.4 + 16) + '" height="18" rx="6" fill="rgba(15,23,42,0.78)" stroke="rgba(148,163,184,0.28)"/>' +
      '<text x="' + p.x + '" y="' + (p.y + r + 17) + '" text-anchor="middle" fill="#e2e8f0" font-size="10.5">' + esc(lbl) + '</text></g>';
  });
  svg += '</svg>';
  var legend = '<div class="kbn-graph-legend">' +
    '<span><i style="background:#60a5fa"></i>' + esc(t('双链引用 [[...]]', 'Wikilink')) + '</span>' +
    '<span><i style="background:#94a3b8;opacity:.6"></i>' + esc(t('共享文件关联', 'Shared File Ref')) + '</span>' +
    '<span class="dim">' + esc(nodes.length + t(' 篇笔记 · ', ' notes · ') + edges.length + t(' 条关系', ' edges')) + '</span>' +
  '</div>';
  return '<div class="kbn-topbar"><div class="card-title">' + esc(t('知识库笔记关系图（点击节点打开笔记）', 'Knowledge Graph (Click node to open)')) + '</div>' +
    '<button type="button" class="btn sm" data-kbn-act="home">' + esc(t('返回首页', 'Back Home')) + '</button></div>' + legend + svg;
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
  return '<div class="kbn-topbar"><div class="card-title">' + esc(t('✨ 使用全局模型一键总结项目知识库', '✨ AI Project Wiki Synthesizer')) + '</div>' +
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
  var mainHtml = kbn.mode === 'home' ? renderHome() :
    kbn.mode === 'note' ? renderNoteView() :
    kbn.mode === 'graph' ? renderGraphView() :
    kbn.mode === 'edit' ? renderEditorView() : renderSynthView();
  host.innerHTML = '<div class="kbn-wrap">' + renderSidebar() + '<section class="kbn-main">' + mainHtml + '</section></div>';
  if(kbn.mode === 'note' && kbn.note && kbn.note.format === 'html'){
    setTimeout(syncIframeTheme, 80);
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
    if(oBtn){ openNote(oBtn.getAttribute('data-kbn-open')); return; }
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
})();
