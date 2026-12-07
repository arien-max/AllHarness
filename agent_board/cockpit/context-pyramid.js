/* Context Pyramid Viewer + SOTA Repo Context Quick Search */
(function () {
  var _lastPack = null;
  var _chunkSize = 32768;
  var _rawText = '';
  var _rawLimit = _chunkSize;

  function txt(zh, en) {
    if (typeof window.ciText === 'function') return window.ciText(zh, en);
    return zh || en || '';
  }

  function escHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function renderIndexSearch() {
    var html = '<div class="cp-search-bar" id="cp-search-bar">'
      + '<input class="cp-search-input" id="cp-repo-q" type="text" placeholder="'
      + escHtml(txt('SOTA 仓库上下文速查 (BM25F+PPR+Knapsack)...', 'SOTA repo context search (BM25F+PPR+Knapsack)...'))
      + '" />'
      + '<button class="cp-search-btn" id="cp-repo-go" type="button">'
      + escHtml(txt('检索上下文包', 'Pack Context'))
      + '</button>';
    if (_lastPack && _lastPack.ok) {
      var st = _lastPack.stats || {};
      var hits = (_lastPack.codeHits || []).slice(0, 5);
      html += '<div class="cp-pack-result">'
        + '<div class="cp-pack-meta">'
        + '<span class="cp-badge">' + escHtml(_lastPack.engine || 'BM25F+PPR') + '</span>'
        + '<span>' + escHtml(String(st.elapsedMs || 0)) + 'ms</span>'
        + '<span>~' + escHtml(String(_lastPack.estimatedTokens || 0)) + ' tokens</span>'
        + '<span>' + escHtml(String(st.scannedFiles || 0)) + ' files</span>'
        + '<button class="cp-search-btn" id="cp-copy-pack" type="button">' + escHtml(txt('复制 Markdown', 'Copy Markdown')) + '</button>'
        + '</div>'
        + '<div class="cp-hit-list">'
        + hits.map(function (h) {
          var syms = (h.symbols || []).slice(0, 3).map(function (s) {
            return escHtml(s.name + ':' + s.line + '-' + (s.endLine || s.line));
          }).join(', ');
          return '<div class="cp-hit-item"><code>' + escHtml(h.path) + '</code>'
            + (syms ? ' <span style="opacity:.75">[' + syms + ']</span>' : '')
            + '</div>';
        }).join('')
        + '</div></div>';
    }
    html += '</div>';
    return html;
  }

  async function runRepoSearch(query) {
    var q = String(query || '').trim();
    if (!q) return;
    var url = '/_board/api/context/pack?q=' + encodeURIComponent(q) + '&budgetTokens=1800';
    var res = await fetch(url, { credentials: 'same-origin' }).then(function (r) { return r.json(); }).catch(function () { return null; });
    if (res && res.ok) {
      _lastPack = res;
      var bar = document.getElementById('cp-search-bar');
      if (bar && bar.parentNode) {
        var wrap = document.createElement('div');
        wrap.innerHTML = renderIndexSearch();
        if (wrap.firstElementChild) bar.parentNode.replaceChild(wrap.firstElementChild, bar);
      }
    }
  }

  function renderPyramidModalBody(data) {
    var pyr = (data && data.pyramid) || {};
    var raw = String((data && data.rawMarkdown) || '');
    _rawText = raw;
    _rawLimit = _chunkSize;
    var facts = (pyr.facts || []).slice(0, 12);
    var p0 = pyr.p0 || [];
    var p1 = pyr.p1 || [];
    var p2Spans = pyr.p2Spans || [];

    var factsHtml = facts.length
      ? '<div class="cp-facts-bar">' + facts.map(function (f) {
        return '<span class="cp-fact-pill">' + escHtml(f) + '</span>';
      }).join('') + '</div>'
      : '';

    var p0Html = p0.map(function (t) {
      return '<div class="cp-tier-card"><strong>P0 #' + escHtml(String(t.index)) + ' [' + escHtml(t.role) + ']</strong>'
        + '<div style="margin-top:4px;white-space:pre-wrap;font-size:12px">' + escHtml(t.preview || t.text) + '</div></div>';
    }).join('') || '<div class="muted">' + escHtml(txt('暂无 P0 锚点回合', 'No P0 anchor turns')) + '</div>';

    var p1Html = p1.map(function (t) {
      return '<div class="cp-tier-card"><strong>P1 #' + escHtml(String(t.index)) + ' [' + escHtml(t.role) + ']</strong>'
        + '<div style="margin-top:4px;white-space:pre-wrap;font-size:12px">' + escHtml(t.preview || t.text) + '</div></div>';
    }).join('');

    var p2Html = p2Spans.map(function (sp) {
      var inner = (sp.turns || []).map(function (t) {
        return '<div style="margin-top:4px;font-size:11px"><b>#' + escHtml(String(t.index)) + ' ' + escHtml(t.role) + ':</b> ' + escHtml(t.preview) + '</div>';
      }).join('');
      return '<details class="cp-mask-span"><summary class="cp-mask-summary">' + escHtml(sp.label) + '</summary>' + inner + '</details>';
    }).join('');

    var cmp = (data && data.compressed && (data.compressed.markdown || data.compressed.text)) || '';
    var hasMore = raw.length > _rawLimit;

    return '<div class="cp-pyramid-wrap">'
      + factsHtml
      + '<div class="cp-tabs">'
      + '<button type="button" class="cp-tab-btn active" data-cp-tab="pyramid">' + escHtml(txt('金字塔 P0/P1/P2', 'Pyramid P0/P1/P2')) + ' (' + escHtml(String(p0.length + p1.length)) + ')</button>'
      + '<button type="button" class="cp-tab-btn" data-cp-tab="raw">' + escHtml(txt('分块原文', 'Chunked Raw')) + ' (' + escHtml(String(Math.round(raw.length / 1024))) + 'KB)</button>'
      + '<button type="button" class="cp-tab-btn" data-cp-tab="cmp">' + escHtml(txt('压缩视图', 'Compressed')) + '</button>'
      + '</div>'
      + '<div id="cp-pane-pyramid">' + p0Html + p1Html + p2Html + '</div>'
      + '<div id="cp-pane-raw" class="cp-hidden">'
      + '<pre class="ci-pre" id="ci-raw-pre">' + escHtml(raw.slice(0, _rawLimit)) + '</pre>'
      + (hasMore ? '<button type="button" class="cp-search-btn" id="cp-raw-more">' + escHtml(txt('加载下一块 (+32KB)', 'Load next 32KB')) + '</button>' : '')
      + '</div>'
      + '<div id="cp-pane-cmp" class="cp-hidden"><pre class="ci-pre" id="ci-cmp-body">' + escHtml(cmp || txt('点击上方「立即压缩」生成高密摘要', 'Click Instant Compress above to generate')) + '</pre></div>'
      + '</div>';
  }

  document.addEventListener('click', function (ev) {
    var t = ev.target;
    if (!t || !t.closest) return;
    if (t.id === 'cp-repo-go') {
      var inp = document.getElementById('cp-repo-q');
      if (inp) runRepoSearch(inp.value);
      return;
    }
    if (t.id === 'cp-copy-pack' && _lastPack && _lastPack.markdown) {
      if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(_lastPack.markdown);
      return;
    }
    var tabBtn = t.closest('[data-cp-tab]');
    if (tabBtn) {
      var targetTab = tabBtn.getAttribute('data-cp-tab');
      var wrap = tabBtn.closest('.cp-pyramid-wrap');
      if (!wrap) return;
      var btns = wrap.querySelectorAll('[data-cp-tab]');
      for (var i = 0; i < btns.length; i++) btns[i].classList.toggle('active', btns[i] === tabBtn);
      ['pyramid', 'raw', 'cmp'].forEach(function (name) {
        var pane = document.getElementById('cp-pane-' + name);
        if (pane) pane.classList.toggle('cp-hidden', name !== targetTab);
      });
      return;
    }
    if (t.id === 'cp-raw-more') {
      _rawLimit += _chunkSize;
      var pre = document.getElementById('ci-raw-pre');
      if (pre) pre.textContent = _rawText.slice(0, _rawLimit);
      if (_rawLimit >= _rawText.length) t.style.display = 'none';
    }
  });

  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Enter' && ev.target && ev.target.id === 'cp-repo-q') {
      ev.preventDefault();
      runRepoSearch(ev.target.value);
    }
  });

  window.cpRenderIndexSearch = renderIndexSearch;
  window.cpRenderPyramidModalBody = renderPyramidModalBody;
})();
