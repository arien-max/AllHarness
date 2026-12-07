/* All-Harness Local Context Indexer & Full-Fidelity Reader / Handoff Studio */
(function () {
  var _ciStylesInjected = false;
  var ciState = {
    report: null,
    loading: false,
    modalSourceKey: '',
    fullData: null,
    compressedText: '',
    compressStats: null,
    collapsed: (function () {
      try {
        var v = localStorage.getItem('allharness.cockpit.ciBarCollapsed');
        return v === null ? true : v === '1';
      } catch (e) { return true; }
    })()
  };

  function ciSetCollapsed(next) {
    ciState.collapsed = !!next;
    try { localStorage.setItem('allharness.cockpit.ciBarCollapsed', ciState.collapsed ? '1' : '0'); } catch (e) {}
    if (typeof window.ciRenderIndexBar === 'function') window.ciRenderIndexBar();
  }

  function ciText(zh, en) {
    return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh;
  }

  function ciEnsureStyles() {
    if (_ciStylesInjected) return;
    _ciStylesInjected = true;
    var css = [
      '.ci-bar{display:flex;flex-direction:column;padding:6px 10px;border:0;border-bottom:1px solid var(--line,rgba(148,163,184,.2));border-radius:0;background:var(--surface,transparent);margin:0}',
      '.ci-bar-head{display:flex;align-items:center;justify-content:space-between;gap:6px;font-size:11.5px;min-width:0}',
      '.ci-toggle-btn{display:inline-flex;align-items:center;gap:6px;flex:1;min-width:0;padding:3px 4px;margin:-2px 0 -2px -4px;border:0;border-radius:6px;background:transparent;color:var(--ink,#e2e8f0);font:600 11.5px/1.25 var(--sans);cursor:pointer;text-align:left;transition:background .12s}',
      '.ci-toggle-btn:hover{background:var(--surface-3,rgba(148,163,184,.12))}',
      '.ci-toggle-btn:focus-visible{outline:2px solid var(--accent,#6366f1);outline-offset:1px}',
      '.ci-chev{width:13px;height:13px;color:var(--dim,#94a3b8);transition:transform .16s ease;flex:none}',
      '.ci-bar.is-collapsed .ci-chev{transform:rotate(-90deg)}',
      'html[data-perf="eco"] .ci-chev{transition:none}',
      '@media(prefers-reduced-motion:reduce){.ci-chev{transition:none}}',
      '.ci-title{font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.ci-stat{padding:1px 6px;border-radius:999px;background:var(--surface-2,rgba(148,163,184,.12));color:var(--dim,#94a3b8);font:600 10.5px/1.35 var(--mono);flex:none}',
      '#ci-reindex-btn{flex:none;height:24px;min-height:24px;padding:0 7px;font-size:11px;gap:4px}',
      '.ci-toggle-btn svg,#ci-reindex-btn svg{pointer-events:none;flex:none}',
      '.ci-body-wrap{display:flex;flex-direction:column;gap:6px;padding-top:7px;margin-top:6px;border-top:1px solid color-mix(in srgb,var(--line,rgba(148,163,184,.2)) 75%,transparent);max-height:min(42vh,310px);overflow-y:auto}',
      '.ci-body-wrap[hidden]{display:none}',
      '.ci-chips{display:flex;flex-wrap:wrap;gap:4px}',
      '.ci-chip{display:inline-flex;align-items:center;gap:4px;padding:2px 7px;border-radius:6px;border:1px solid var(--line,rgba(148,163,184,.24));background:var(--card,transparent);color:var(--ink,#e2e8f0);font-size:10.5px;cursor:pointer}',
      '.ci-chip.active{border-color:var(--accent,#6366f1);background:color-mix(in srgb,var(--accent,#6366f1) 16%,transparent);font-weight:600}',
      '.ci-chip .cnt{font-family:var(--mono,monospace);opacity:.8}',
      '.ci-chip .harness-ico{width:14px;height:14px}.ci-chip .harness-ico svg{width:12px;height:12px}',
      '.ci-scanbox{display:flex;flex-direction:column;gap:5px;padding-top:6px;border-top:1px solid color-mix(in srgb,var(--line,rgba(148,163,184,.22)) 70%,transparent)}',
      '.ci-scan-row{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:5px;align-items:center}.ci-scan-row input{grid-column:1/-1}',
      '.ci-scan-row input,.ci-scan-row select{min-height:28px;padding:4px 8px;border-radius:7px;border:1px solid var(--line,rgba(148,163,184,.28));background:var(--surface,transparent);color:var(--ink,#e2e8f0);font-size:11.5px}',
      '.ci-scan-row input:focus,.ci-scan-row select:focus{outline:none;border-color:var(--accent,#6366f1);box-shadow:0 0 0 2px color-mix(in srgb,var(--accent,#6366f1) 18%,transparent)}',
      '.ci-root-list{display:flex;flex-direction:column;gap:4px;max-height:118px;overflow:auto}',
      '.ci-root-item{display:grid;grid-template-columns:auto minmax(0,1fr) auto;gap:6px;align-items:center;padding:4px 6px;border-radius:7px;background:var(--card,rgba(148,163,184,.05));font-size:11px}',
      '.ci-root-item .harness-ico{width:18px;height:18px}.ci-root-item .harness-ico svg{width:14px;height:14px}',
      '.ci-root-main{min-width:0;display:flex;flex-direction:column;gap:1px}.ci-root-name{font-weight:650;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}.ci-root-path{color:var(--dim,#94a3b8);font-family:var(--mono,monospace);font-size:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}',
      '.ci-root-meta{color:var(--dim,#94a3b8);font-size:10.5px;white-space:nowrap}.ci-root-error{color:var(--danger,#ef4444)}',
      '@media(max-width:620px){.ci-scan-row{grid-template-columns:1fr}.ci-scan-row .btn{justify-content:center}}',
      '.ci-modal{width:min(980px,96vw);max-height:88vh;display:flex;flex-direction:column}',
      '.ci-body{padding:14px 16px;overflow:auto;display:flex;flex-direction:column;gap:10px}',
      '.ci-toolbar{display:flex;flex-wrap:wrap;gap:6px;align-items:center}',
      '.ci-split{display:grid;grid-template-columns:1fr 1fr;gap:10px}',
      '@media(max-width:780px){.ci-split{grid-template-columns:1fr}}',
      '.ci-pane{display:flex;flex-direction:column;gap:6px}',
      '.ci-pre{margin:0;padding:10px 12px;border-radius:8px;border:1px solid var(--line,rgba(148,163,184,.22));background:var(--code-bg,rgba(15,23,42,.55));color:var(--ink,#e2e8f0);font-family:var(--mono,monospace);font-size:11.5px;line-height:1.5;overflow:auto;height:44vh;white-space:pre-wrap;word-break:break-word}',
      'html[data-theme="light"] .ci-pre{background:var(--panel-soft,#f8fafc);color:var(--ink,#0f172a)}'
    ].join('\n');
    var st = document.createElement('style');
    st.id = 'ci-panel-styles';
    st.textContent = css;
    document.head.appendChild(st);
  }

  function ciFetchIndex(force) {
    if (ciState.loading) return;
    ciState.loading = true;
    var url = '/_board/api/context/index?refresh=' + (force ? '1' : '0');
    fetchJson(url, { headers: headers() }, 45000).then(function (res) {
      ciState.loading = false;
      if (res.ok && res.body && res.body.ok) {
        ciState.report = res.body;
        window.ciRenderIndexBar();
      }
    }).catch(function () {
      ciState.loading = false;
    });
  }

  function ciHarnessIcon(id, label) {
    return typeof harnessIconTileHtml === 'function' ? harnessIconTileHtml(id, 'ci-hicon', label || id) : '';
  }

  function ciScanRootHtml(root) {
    var rootPathText = String(root.rootPath || '');
    var pathParts = rootPathText.split(/[\/]/).filter(Boolean);
    var label = root.label || pathParts[pathParts.length - 1] || root.rootPath || root.id;
    var meta = root.lastError
      ? '<span class="ci-root-meta ci-root-error" title="' + esc(root.lastError) + '">' + esc(ciText('扫描失败', 'Scan failed')) + '</span>'
      : '<span class="ci-root-meta">' + num(root.lastScanCount) + ciText(' 条', ' rows') + (root.lastScanAt ? ' · ' + esc(String(root.lastScanAt).slice(5, 16)) : '') + '</span>';
    return '<div class="ci-root-item" data-ci-root-item="' + esc(root.id) + '">' +
      ciHarnessIcon(root.harness === 'auto' ? 'console' : root.harness, label) +
      '<div class="ci-root-main"><span class="ci-root-name" title="' + esc(label) + '">' + esc(label) + '</span><span class="ci-root-path" title="' + esc(root.rootPath || '') + '">' + esc(root.rootPath || '') + '</span></div>' +
      '<span style="display:flex;align-items:center;gap:5px">' + meta + '<button type="button" class="btn sm" data-ci-root-remove="' + esc(root.id) + '" title="' + esc(ciText('移除该扫描目录及其索引行，不删除磁盘文件', 'Remove scan root and index rows; files are not deleted')) + '">' + esc(ciText('移除', 'Remove')) + '</button></span>' +
    '</div>';
  }

  function ciScanRootEditorHtml(rep) {
    var roots = (rep && rep.scanRoots) || [];
    return '<div class="ci-scanbox">' +
      '<div class="ci-scan-row">' +
        '<input id="ci-root-path" placeholder="' + esc(ciText('添加扫描目录，如 D:\\AI\\sessions 或 ~/.claude/projects', 'Add scan folder, e.g. D:\\AI\\sessions')) + '">' +
        '<select id="ci-root-type" title="' + esc(ciText('会话格式', 'Session format')) + '">' +
          '<option value="auto">' + esc(ciText('自动识别', 'Auto detect')) + '</option>' +
          '<option value="codex">Codex</option><option value="claude">Claude Code</option>' +
          '<option value="antigravity">Antigravity</option><option value="agy">Antigravity CLI</option>' +
          '<option value="generic">' + esc(ciText('通用 JSONL', 'Generic JSONL')) + '</option>' +
        '</select>' +
        '<button type="button" class="btn sm primary" id="ci-root-add">' + esc(ciText('加入索引', 'Add index')) + '</button>' +
      '</div>' +
      (roots.length ? '<div class="ci-root-list">' + roots.map(ciScanRootHtml).join('') + '</div>' : '') +
    '</div>';
  }

  function ciSubmitScanRoot() {
    var input = $('ci-root-path'), type = $('ci-root-type');
    var rootPath = input ? input.value.trim() : '';
    if (!rootPath) {
      logOp(ciText('请先填写扫描目录', 'Enter a scan folder first'), true);
      return;
    }
    var btn = $('ci-root-add');
    if (btn) btn.disabled = true;
    postBoard('context/scan-root', {action: 'add', rootPath: rootPath, harness: type ? type.value : 'auto'}, 20000).then(function (res) {
      if (btn) btn.disabled = false;
      var b = res.body || {};
      if (res.ok && b.ok) {
        if (ciState.report) ciState.report.scanRoots = b.scanRoots || [];
        logOp(b.message || ciText('扫描目录已加入索引', 'Scan root added') + (typeof b.scanCount === 'number' ? ' · ' + b.scanCount + ciText(' 条已入索引', ' indexed') : ''));
        ciFetchIndex(false);
      } else {
        logOp(b.error || ciText('添加扫描目录失败', 'Failed to add scan root'), true);
      }
    }).catch(function () {
      if (btn) btn.disabled = false;
      logOp(ciText('添加扫描目录失败', 'Failed to add scan root'), true);
    });
  }

  window.ciRenderIndexBar = function () {
    var host = $('ci-index-bar');
    if (!host) return;
    ciEnsureStyles();
    if (!ciState.report && !ciState.loading) {
      ciFetchIndex(false);
    }
    var rep = ciState.report;
    if (!rep) {
      host.innerHTML = '<div class="ci-bar"><div class="ci-bar-head"><span class="dim">' + esc(ciText('正在索引本机全部 Harness 客户端…', 'Indexing all local harnesses…')) + '</span></div></div>';
      return;
    }
    var prevRootEl = $('ci-root-path');
    var prevRepoEl = $('cp-repo-q');
    var prevRootVal = prevRootEl ? prevRootEl.value : '';
    var prevRepoVal = prevRepoEl ? prevRepoEl.value : '';
    var activeFilter = (typeof cgState !== 'undefined' && cgState.sourceClient) || '';
    var clients = (rep.clients || []).filter(function (c) { return c.rootExists || c.indexedCount > 0; });
    var collapsed = !!ciState.collapsed;
    var chevSvg = '<svg class="ci-chev" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6l4 4 4-4"/></svg>';
    host.innerHTML =
      '<div class="ci-bar' + (collapsed ? ' is-collapsed' : '') + '">' +
        '<div class="ci-bar-head">' +
          '<button type="button" class="ci-toggle-btn" id="ci-toggle-collapse" aria-expanded="' + (!collapsed) + '" title="' + esc(ciText('展开/收起全机索引、自定义目录与仓库速查', 'Expand/collapse machine index, scan folders & repo search')) + '">' +
            chevSvg +
            '<span class="ci-title">' + esc(ciText('全机客户端索引', 'Machine Harness Index')) + '</span>' +
            '<span class="ci-stat">' + num(rep.activeClients) + '/' + num((rep.clients || []).length) + ' · ' + num(rep.totalSessions) + ciText(' 会话', ' sessions') + '</span>' +
          '</button>' +
          '<button type="button" class="btn sm" id="ci-reindex-btn" title="' + esc(ciText('重建全机索引', 'Re-index all local harnesses')) + '"' + (ciState.loading ? ' disabled' : '') + '>' + gatewayIcon('refresh') + '<span>' + esc(ciState.loading ? ciText('索引中…', 'Indexing…') : ciText('重建', 'Re-index')) + '</span></button>' +
        '</div>' +
        '<div class="ci-body-wrap"' + (collapsed ? ' hidden' : '') + '>' +
          '<div class="ci-chips">' +
            '<button type="button" class="ci-chip' + (!activeFilter ? ' active' : '') + '" data-ci-filter="">' + esc(ciText('全部', 'All')) + '<span class="cnt">' + num(rep.totalSessions) + '</span></button>' +
            clients.map(function (c) {
              var act = activeFilter === c.id ? ' active' : '';
              return '<button type="button" class="ci-chip' + act + '" data-ci-filter="' + esc(c.id) + '" title="' + esc(c.rootPath || c.label) + '">' + ciHarnessIcon(c.id, c.label) + esc(c.label) + '<span class="cnt">' + num(c.indexedCount) + '</span></button>';
            }).join('') +
          '</div>' +
          ciScanRootEditorHtml(rep) +
          (typeof window.cpRenderIndexSearch === 'function' ? window.cpRenderIndexSearch() : '') +
        '</div>' +
      '</div>';
    if (prevRootVal && $('ci-root-path')) $('ci-root-path').value = prevRootVal;
    if (prevRepoVal && $('cp-repo-q')) $('cp-repo-q').value = prevRepoVal;
  };

  function ciRenderModal() {
    ciEnsureStyles();
    var root = $('modal-root');
    if (!root) return;
    var d = ciState.fullData;
    var src = (d && d.source) || {};
    var rawText = (d && d.rawMarkdown) || '';
    var q = ($('ci-full-search') && $('ci-full-search').value || '').trim().toLowerCase();
    var displayRaw = rawText;
    if (q && rawText) {
      displayRaw = rawText.split(/\n{2,}/).filter(function (b) { return b.toLowerCase().indexOf(q) >= 0; }).join('\n\n---\n\n') || ciText('未命中搜索关键词', 'No matches');
    }
    var st = ciState.compressStats;
    var validation = st && st.validation;
    var validationText = validation ? ' · ' + esc(ciText('保真校验', 'Fidelity')) + ' ' + esc(validation.status || 'unknown') + ' ' + num(validation.score).toFixed(1) : '';
    var hasCmp = !!String(ciState.compressedText || '').trim();
    root.innerHTML =
      '<div class="modal ci-modal" role="dialog" aria-modal="true">' +
        '<div class="tc-head">' +
          '<div class="tc-title-wrap">' +
            '<span class="tc-title">' + esc(src.title || ciState.modalSourceKey) + '</span>' +
            (d ? '<span class="chip blue">' + esc(d.evidenceLevel || 'full') + '</span>' : '') +
            (d ? '<span class="chip mono">' + num(d.messageCount) + ciText(' 条 · ', ' msgs · ') + num(d.rawChars).toLocaleString() + ciText(' 字 · ~', ' chars · ~') + num(d.estimatedTokens).toLocaleString() + ' tok</span>' : '') +
          '</div>' +
          '<button type="button" class="btn sm" data-zoom-close>' + t('common.close') + '</button>' +
        '</div>' +
        '<div class="ci-body">' +
          '<div class="ci-toolbar">' +
            '<input id="ci-full-search" value="' + esc(q) + '" placeholder="' + esc(ciText('在全量上下文内搜索关键词…', 'Search inside full context…')) + '" style="flex:1;min-width:180px">' +
            '<button type="button" class="btn sm" id="ci-copy-full"' + (rawText ? '' : ' disabled') + '>' + gatewayIcon('copy') + esc(ciText('复制全量', 'Copy Full')) + '</button>' +
            '<button type="button" class="btn sm primary" id="ci-compress-instant"' + (rawText ? '' : ' disabled') + '>' + cgIconSvg('bolt') + esc(ciText('极速压缩 (<0.1s)', 'Instant Compress')) + '</button>' +
            '<button type="button" class="btn sm" id="ci-compress-ai"' + (rawText ? '' : ' disabled') + '>' + gatewayIcon('model') + esc(ciText('AI 精压', 'AI Compress')) + '</button>' +
            '<button type="button" class="btn sm ok" id="ci-handoff-raw"' + (rawText ? '' : ' disabled') + '>' + esc(ciText('全量交接', 'Handoff Full')) + '</button>' +
            '<button type="button" class="btn sm primary" id="ci-handoff-cmp"' + (hasCmp ? '' : ' disabled') + '>' + esc(ciText('压缩精华交接', 'Handoff Compressed')) + '</button>' +
          '</div>' +
          (d ? (typeof window.cpRenderPyramidModalBody === 'function' && !q && d.pyramid
            ? window.cpRenderPyramidModalBody({ rawMarkdown: displayRaw, compressed: hasCmp ? { text: ciState.compressedText } : d.compressed, pyramid: d.pyramid })
            : '<div class="ci-split">' +
            '<div class="ci-pane"><span class="dim" style="font-size:11.5px">' + esc(ciText('真实全量上下文（Raw Full Transcript）', 'Raw Full Transcript')) + '</span><pre class="ci-pre">' + esc(displayRaw || ciText('(该会话暂无文本记录)', '(No text messages)')) + '</pre></div>' +
            '<div class="ci-pane"><span class="dim" style="font-size:11.5px">' + esc(ciText('压缩交接精华', 'Compressed Essence')) + (st ? ' · -' + st.reductionPct + '% (' + num(st.rawChars) + '→' + num(st.compressedChars) + ')' : '') + validationText + '</span><pre class="ci-pre" id="ci-cmp-preview">' + esc(ciState.compressedText || ciText('点击上方「极速压缩 (<0.1s)」或「AI 精压」生成高信噪比交接包…', 'Click Instant Compress or AI Compress above…')) + '</pre></div>' +
          '</div>') : '<div class="empty">' + esc(ciText('正在直读客户端全量上下文…', 'Reading full client context…')) + '</div>') +
        '</div>' +
      '</div>';
    root.classList.add('open');
  }

  window.ciOpenFullContextModal = function (sourceKey) {
    ciState.modalSourceKey = String(sourceKey || '');
    ciState.fullData = null;
    ciState.compressedText = '';
    ciState.compressStats = null;
    ciRenderModal();
    var url = '/_board/api/context/full?sourceKey=' + encodeURIComponent(ciState.modalSourceKey) + '&full=1';
    fetchJson(url, { headers: headers() }, 25000).then(function (res) {
      if (res.ok && res.body && res.body.ok) {
        ciState.fullData = res.body;
        if (res.body.compressed && res.body.compressed.compressedText) {
          ciState.compressedText = res.body.compressed.compressedText;
          ciState.compressStats = res.body.compressed;
          if (!ciState.compressStats.reductionPct && num(ciState.compressStats.rawChars) > 0) {
            ciState.compressStats.reductionPct = Math.max(0, (1 - num(ciState.compressStats.compressedChars) / Math.max(1, num(ciState.compressStats.rawChars))) * 100).toFixed(1);
          }
        }
        ciRenderModal();
      } else {
        logOp((res.body && res.body.error) || ciText('读取全量上下文失败', 'Failed to load full context'), true);
      }
    });
  };

  function ciRunCompress(backend) {
    if (!ciState.modalSourceKey) return;
    var preview = $('ci-cmp-preview');
    if (preview) preview.textContent = ciText('正在压缩…', 'Compressing…');
    postBoard('context/compress', {
      sourceKey: ciState.modalSourceKey,
      taskId: (typeof cgState !== 'undefined' && cgState.taskId) || 0,
      compressKind: 'handoff',
      backend: backend,
      mode: 'balanced',
      targetHarness: (typeof cgState !== 'undefined' && cgState.harness) || ''
    }, 30000).then(function (res) {
      var b = res.body || {};
      if (res.ok && b.ok) {
        ciState.compressedText = b.compressedText || '';
        ciState.compressStats = b;
        ciRenderModal();
        logOp(ciText('压缩完成（-' + (b.reductionPct || 0) + '% · ' + (b.elapsedMs || 0) + 'ms）', 'Compressed (-' + (b.reductionPct || 0) + '%)'));
      } else {
        logOp(b.error || ('HTTP ' + res.status), true);
        if (preview) preview.textContent = b.error || ciText('压缩失败', 'Compression failed');
      }
    });
  }

  document.addEventListener('click', function (ev) {
    var tEl = ev.target;
    if (!tEl || !tEl.closest) return;
    if (tEl.closest('#ci-toggle-collapse')) { ciSetCollapsed(!ciState.collapsed); return; }
    if (tEl.closest('#ci-reindex-btn')) { ciFetchIndex(true); return; }
    if (tEl.closest('#ci-root-add')) { ciSubmitScanRoot(); return; }
    var rmRoot = tEl.closest('[data-ci-root-remove]');
    if (rmRoot) {
      var rid = rmRoot.getAttribute('data-ci-root-remove') || '';
      rmRoot.disabled = true;
      postBoard('context/scan-root', {action: 'remove', id: rid}, 20000).then(function (res) {
        var b = res.body || {};
        if (res.ok && b.ok) {
          if (ciState.report) ciState.report.scanRoots = b.scanRoots || [];
          logOp(ciText('已移除扫描目录与对应索引', 'Scan root and indexed rows removed'));
          ciFetchIndex(false);
        } else {
          rmRoot.disabled = false;
          logOp(b.error || ciText('移除扫描目录失败', 'Failed to remove scan root'), true);
        }
      }).catch(function () {
        rmRoot.disabled = false;
        logOp(ciText('移除扫描目录失败', 'Failed to remove scan root'), true);
      });
      return;
    }
    var fBtn = tEl.closest('[data-ci-filter]');
    if (fBtn && typeof cgState !== 'undefined') {
      cgState.sourceClient = fBtn.getAttribute('data-ci-filter') || '';
      cgState.sourcePage = 1;
      if (typeof cgRefreshSources === 'function') cgRefreshSources(false);
      window.ciRenderIndexBar();
      return;
    }
    var fullBtn = tEl.closest('[data-ci-full-src]');
    if (fullBtn) {
      window.ciOpenFullContextModal(fullBtn.getAttribute('data-ci-full-src'));
      return;
    }
    if (tEl.closest('#ci-copy-full') && ciState.fullData && navigator.clipboard) {
      navigator.clipboard.writeText(ciState.fullData.rawMarkdown || '');
      logOp(ciText('已复制全量上下文到剪贴板', 'Copied full context'));
      return;
    }
    if (tEl.closest('#ci-compress-instant')) { ciRunCompress('instant'); return; }
    if (tEl.closest('#ci-compress-ai')) { ciRunCompress('api'); return; }
    if (tEl.closest('#ci-handoff-raw') && ciState.modalSourceKey) {
      if (typeof cgAttachSource === 'function') cgAttachSource(ciState.modalSourceKey);
      var root = $('modal-root'); if (root) root.classList.remove('open');
      logOp(ciText('已将全量会话加入交接池', 'Attached full session to handoff'));
      return;
    }
    if (tEl.closest('#ci-handoff-cmp') && ciState.compressedText) {
      var inp = $('cg-input');
      if (inp) {
        inp.value = (inp.value ? inp.value + '\n\n' : '') + ciState.compressedText;
        inp.focus();
      }
      var root2 = $('modal-root'); if (root2) root2.classList.remove('open');
      logOp(ciText('已填入压缩精华，可直接发送交接', 'Inserted compressed essence into composer'));
    }
  });

  document.addEventListener('keydown', function (ev) {
    if (ev.target && ev.target.id === 'ci-root-path' && ev.key === 'Enter') {
      ev.preventDefault();
      ciSubmitScanRoot();
    }
  }, true);

  document.addEventListener('input', function (ev) {
    if (ev.target && ev.target.id === 'ci-full-search') {
      ciRenderModal();
      var el = $('ci-full-search');
      if (el) { el.focus(); el.setSelectionRange(el.value.length, el.value.length); }
    }
  });
})();
