// @ts-check
/* Collapsible File Diff Review + Line Comments + Turn Snapshots + Evidence-Backed PR Modal */
(function () {
  'use strict';

  var _drStylesInjected = false;

  /**
   * @param {string} zh
   * @param {string} en
   * @returns {string}
   */
  function drText(zh, en) {
    return (typeof currentLang === 'function' ? currentLang() : 'zh') === 'en' ? en : zh;
  }

  function drEnsureStyles() {
    if (_drStylesInjected) return;
    _drStylesInjected = true;
    var css = [
      '.dr-modal{width:min(1020px,96vw);max-height:88vh;display:flex;flex-direction:column}',
      '.dr-tabs{display:flex;gap:6px;padding:8px 16px;border-bottom:1px solid var(--line,rgba(148,163,184,.2));flex-wrap:wrap}',
      '.dr-tab{padding:5px 11px;border-radius:8px;border:1px solid var(--line,rgba(148,163,184,.25));background:transparent;color:var(--ink,#e2e8f0);font-size:12px;cursor:pointer}',
      '.dr-tab.active{background:var(--accent,#38bdf8);color:#0b141d;border-color:transparent;font-weight:700}',
      '.dr-body{padding:14px 16px;overflow:auto;display:flex;flex-direction:column;gap:10px}',
      '.dr-file{border:1px solid var(--line,rgba(148,163,184,.22));border-radius:10px;overflow:hidden}',
      '.dr-file-head{display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:var(--panel-soft,rgba(148,163,184,.08));cursor:pointer;font-size:12px}',
      '.dr-lines{font-family:var(--mono,monospace);font-size:11.5px;line-height:1.45;overflow-x:auto}',
      '.dr-line{display:grid;grid-template-columns:42px 42px 24px 1fr;align-items:start;padding:0 6px}',
      '.dr-line.add{background:rgba(34,197,94,.12)}',
      '.dr-line.del{background:rgba(239,68,68,.12)}',
      '.dr-ln{color:var(--dim,#94a3b8);user-select:none;text-align:right;padding-right:6px}',
      '.dr-add-btn{border:none;background:transparent;color:var(--accent,#38bdf8);cursor:pointer;font-weight:700;opacity:.65}',
      '.dr-add-btn:hover{opacity:1}',
      '.dr-cmt{margin:4px 12px 6px 88px;padding:6px 10px;border-radius:8px;border:1px solid var(--line,rgba(148,163,184,.25));background:var(--panel-soft,rgba(15,23,42,.35));font-size:11.5px;display:flex;justify-content:space-between;gap:8px;align-items:center}',
      '.dr-snap-row{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 10px;border:1px solid var(--line,rgba(148,163,184,.2));border-radius:8px;font-size:12px;flex-wrap:wrap}',
      '.dr-pre{margin:0;padding:10px;border-radius:8px;border:1px solid var(--line,rgba(148,163,184,.2));background:var(--code-bg,rgba(15,23,42,.5));color:var(--ink,#e2e8f0);font-family:var(--mono,monospace);font-size:11.5px;white-space:pre-wrap;max-height:42vh;overflow:auto}',
      'html[data-theme="light"] .dr-pre{background:var(--panel-soft,#f8fafc);color:var(--ink,#0f172a)}'
    ].join('\n');
    var st = document.createElement('style');
    st.id = 'dr-panel-styles';
    st.textContent = css;
    document.head.appendChild(st);
  }

  /**
   * @param {string} url
   * @returns {Promise<{ok:boolean, status:number, body:any}>}
   */
  function drGet(url) {
    return fetch(url, { headers: typeof authHeaders === 'function' ? authHeaders() : {} }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body }; });
    });
  }

  /**
   * @param {any} data
   * @param {number} taskId
   */
  window.ahOpenDiffReviewModal = function (data, taskId) {
    drEnsureStyles();
    var root = $('modal-root');
    if (!root) return;
    var tid = Number(taskId || 0);
    var activeTab = 'diff';
    /** @type {any[]} */
    var comments = [];
    /** @type {any[]} */
    var snapshots = [];
    /** @type {any} */
    var prPreview = null;

    /** @type {{filePath:string, lineNo:number, side:string}|null} */
    var pendingComment = null;
    /** @type {number} */
    var pendingRevertId = 0;

    function render() {
      var tabBar =
        '<div class="dr-tabs">' +
          '<button type="button" class="dr-tab' + (activeTab === 'diff' ? ' active' : '') + '" data-dr-tab="diff">' + esc(drText('文件 Diff 与行级评审', 'File Diff & Line Review')) + '</button>' +
          '<button type="button" class="dr-tab' + (activeTab === 'snapshots' ? ' active' : '') + '" data-dr-tab="snapshots">' + esc(drText('Turn 快照回退', 'Turn Snapshots')) + '</button>' +
          '<button type="button" class="dr-tab' + (activeTab === 'pr' ? ' active' : '') + '" data-dr-tab="pr">' + esc(drText('证据链 PR 报告', 'Evidence-Backed PR')) + '</button>' +
        '</div>';

      var bodyHtml = '';
      if (activeTab === 'diff') {
        var parsed = Array.isArray(data.parsedFiles) ? data.parsedFiles : [];
        if (parsed.length) {
          var cmtBar = pendingComment
            ? '<div class="dr-cmt" style="margin:0;border-color:var(--accent,#38bdf8)">' +
                '<span class="mono">' + esc(pendingComment.filePath + ':' + pendingComment.lineNo) + '</span>' +
                '<input id="dr-cmt-input" class="input" style="flex:1;min-width:180px" placeholder="' + esc(drText('输入行级评审意见…', 'Enter line review comment…')) + '" />' +
                '<button type="button" class="btn sm primary" data-dr-cmt-save="1">' + esc(drText('提交', 'Post')) + '</button>' +
                '<button type="button" class="btn sm" data-dr-cmt-cancel="1">' + esc(drText('取消', 'Cancel')) + '</button>' +
              '</div>'
            : '';
          bodyHtml = cmtBar + parsed.map(function (f, idx) {
            var fileComments = comments.filter(function (c) { return c.filePath === f.path; });
            var linesHtml = (f.hunks || []).map(function (h) {
              var hHead = '<div class="dr-line" style="background:rgba(56,189,248,.08);color:var(--dim,#94a3b8)"><span class="dr-ln"></span><span class="dr-ln"></span><span></span><span>' + esc(h.header || '') + '</span></div>';
              var rows = (h.lines || []).map(function (ln) {
                var cls = ln.type === 'add' ? ' add' : (ln.type === 'del' ? ' del' : '');
                var targetLine = Number(ln.newLine || ln.oldLine || 0);
                var side = ln.type === 'del' ? 'old' : 'new';
                var matched = fileComments.filter(function (c) { return Number(c.lineNo) === targetLine && c.side === side; });
                var cmtsHtml = matched.map(function (c) {
                  return '<div class="dr-cmt"><span><b>' + esc(c.author) + '</b>: ' + esc(c.body) + (c.resolved ? ' <span class="chip green">resolved</span>' : '') + '</span>' +
                    '<button type="button" class="btn sm" data-dr-resolve="' + c.id + '" data-dr-val="' + (c.resolved ? '0' : '1') + '">' + esc(c.resolved ? drText('重开', 'Reopen') : drText('已解决', 'Resolve')) + '</button></div>';
                }).join('');
                return '<div class="dr-line' + cls + '">' +
                  '<span class="dr-ln">' + (ln.oldLine != null ? ln.oldLine : '') + '</span>' +
                  '<span class="dr-ln">' + (ln.newLine != null ? ln.newLine : '') + '</span>' +
                  '<button type="button" class="dr-add-btn" title="' + esc(drText('添加行级评审意见', 'Add line comment')) + '" data-dr-add-cmt="' + esc(f.path) + '" data-dr-ln="' + targetLine + '" data-dr-side="' + side + '">+</button>' +
                  '<span>' + esc(ln.text || '') + '</span>' +
                '</div>' + cmtsHtml;
              }).join('');
              return hHead + rows;
            }).join('');
            return '<details class="dr-file"' + (idx < 3 ? ' open' : '') + '>' +
              '<summary class="dr-file-head"><span class="mono"><b>' + esc(f.path) + '</b></span><span><span class="chip green">+' + (f.added || 0) + '</span> <span class="chip red">-' + (f.deleted || 0) + '</span></span></summary>' +
              '<div class="dr-lines">' + linesHtml + '</div>' +
            '</details>';
          }).join('');
        } else {
          bodyHtml = '<pre class="dr-pre">' + esc(data.patchPreview || drText('(无改动)', '(No changes)')) + '</pre>';
        }
      } else if (activeTab === 'snapshots') {
        var snapRows = snapshots.length ? snapshots.map(function (s) {
          return '<div class="dr-snap-row">' +
            '<div><b>#' + s.id + '</b> · ' + esc(s.label || ('Turn ' + s.turnNo)) + ' <span class="chip mono">' + esc(String(s.treeSha || '').slice(0, 8)) + '</span> <span class="dim">' + (s.fileCount || 0) + ' dirty</span>' + (s.revertedAt ? ' <span class="chip warn">' + esc(drText('已回退', 'Reverted')) + '</span>' : '') + '</div>' +
            '<div style="display:flex;gap:6px">' +
              '<button type="button" class="btn sm" data-dr-snap-diff="' + s.id + '">' + esc(drText('对比当前', 'Diff')) + '</button>' +
              '<button type="button" class="btn sm red" data-dr-snap-revert="' + s.id + '">' + esc(pendingRevertId === s.id ? drText('再次点击确认回退', 'Confirm Revert?') : drText('一键回退', 'Revert')) + '</button>' +
            '</div></div>';
        }).join('') : '<div class="dim">' + esc(drText('暂无快照，可点击下方立即捕获工作区快照。', 'No snapshots yet. Capture one below.')) + '</div>';
        bodyHtml =
          '<div style="display:flex;justify-content:space-between;align-items:center">' +
            '<span class="dim" style="font-size:12px">' + esc(drText('基于临时 Git Index，零侵入真实暂存区；回退前自动备份当前状态。', 'Uses temporary Git index without touching your real index or stash.')) + '</span>' +
            '<button type="button" class="btn sm primary" data-dr-snap-capture="' + tid + '">' + esc(drText('立即快照', 'Capture Snapshot')) + '</button>' +
          '</div>' + snapRows + '<pre id="dr-snap-diff-out" class="dr-pre" style="display:none"></pre>';
      } else {
        if (!prPreview) {
          bodyHtml = '<div class="dim">' + esc(drText('正在生成证据链 PR 报告…', 'Building evidence-backed PR report…')) + '</div>';
        } else {
          var es = prPreview.evidenceSummary || {};
          var cli = prPreview.cli || {};
          var hasGh = !!(cli.gh && cli.gh.available);
          var hasGlab = !!(cli.glab && cli.glab.available);
          bodyHtml =
            '<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">' +
              '<span class="chip ' + (es.chainStatus === 'valid' ? 'green' : 'warn') + '">Chain: ' + esc(es.chainStatus || 'empty') + '</span>' +
              '<span class="chip green">gateway_verified: ' + (es.gatewayVerifiedPassed || 0) + ' pass</span>' +
              '<span class="chip">stage: ' + esc(es.workflowStage || 'implement') + '</span>' +
              '<span class="chip">gh: ' + (hasGh ? 'ready' : 'missing') + '</span>' +
              '<span class="chip">glab: ' + (hasGlab ? 'ready' : 'missing') + '</span>' +
            '</div>' +
            '<input id="dr-pr-title" class="input" value="' + esc(prPreview.title || '') + '" style="width:100%" />' +
            '<textarea id="dr-pr-body" class="dr-pre" style="width:100%;min-height:220px">' + esc(prPreview.body || '') + '</textarea>' +
            '<div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap">' +
              '<button type="button" class="btn sm" data-dr-pr-copy="1">' + esc(drText('复制 Markdown', 'Copy Markdown')) + '</button>' +
              ((hasGh || hasGlab) ? '<button type="button" class="btn sm primary" data-dr-pr-create="1">' + esc(drText('一键创建 PR (Draft)', 'Create Draft PR')) + '</button>' : '') +
            '</div>';
        }
      }

      root.innerHTML =
        '<div class="modal dr-modal" role="dialog" aria-modal="true">' +
          '<div class="tc-head"><div class="tc-title-wrap"><span class="tc-title">' + esc(drText('Worktree Diff 审阅 · 快照 · 证据 PR', 'Diff Review · Snapshots · Evidence PR')) + '</span><span class="chip blue mono">' + esc(data.branch || 'HEAD') + '</span></div><button type="button" class="btn sm" data-zoom-close>' + t('common.close') + '</button></div>' +
          tabBar +
          '<div class="dr-body">' + bodyHtml + '</div>' +
        '</div>';
      root.classList.add('open');

      var modalEl = root.querySelector('.dr-modal');
      if (modalEl) {
        modalEl.addEventListener('click', function (ev) {
          var el = /** @type {HTMLElement|null} */ (ev.target);
          if (!el || !el.closest) return;
          var tabBtn = el.closest('[data-dr-tab]');
          if (tabBtn) {
            activeTab = String(tabBtn.getAttribute('data-dr-tab') || 'diff');
            if (activeTab === 'snapshots') loadSnapshots();
            else if (activeTab === 'pr') loadPrPreview();
            else render();
            return;
          }
          var addBtn = el.closest('[data-dr-add-cmt]');
          if (addBtn && tid > 0) {
            pendingComment = {
              filePath: addBtn.getAttribute('data-dr-add-cmt') || '',
              lineNo: Number(addBtn.getAttribute('data-dr-ln') || 0),
              side: addBtn.getAttribute('data-dr-side') || 'new'
            };
            render();
            var inp = document.getElementById('dr-cmt-input');
            if (inp) inp.focus();
            return;
          }
          if (el.closest('[data-dr-cmt-cancel]')) {
            pendingComment = null;
            render();
            return;
          }
          if (el.closest('[data-dr-cmt-save]') && pendingComment && tid > 0) {
            var cInp = /** @type {HTMLInputElement|null} */ (document.getElementById('dr-cmt-input'));
            var cMsg = cInp ? cInp.value.trim() : '';
            if (cMsg) {
              var pc = pendingComment;
              pendingComment = null;
              postBoard('diff-comments', { taskId: tid, filePath: pc.filePath, lineNo: pc.lineNo, side: pc.side, body: cMsg, author: operator() }, 10000).then(function () {
                loadComments();
              });
            }
            return;
          }
          var resBtn = el.closest('[data-dr-resolve]');
          if (resBtn) {
            var cid = Number(resBtn.getAttribute('data-dr-resolve') || 0);
            var resolved = resBtn.getAttribute('data-dr-val') === '1';
            postBoard('diff-comments/resolve', { id: cid, resolved: resolved }, 10000).then(function () { loadComments(); });
            return;
          }
          var capBtn = el.closest('[data-dr-snap-capture]');
          if (capBtn) {
            postBoard('snapshots/capture', { taskId: tid, worktreePath: data.path || '', actor: operator() }, 20000).then(function () { loadSnapshots(); });
            return;
          }
          var sdBtn = el.closest('[data-dr-snap-diff]');
          if (sdBtn) {
            var sid = Number(sdBtn.getAttribute('data-dr-snap-diff') || 0);
            drGet('/_board/api/snapshots/diff?id=' + sid).then(function (r) {
              var out = document.getElementById('dr-snap-diff-out');
              if (out) {
                out.style.display = 'block';
                out.textContent = (r.ok && r.body && r.body.patchPreview) ? r.body.patchPreview : drText('(无差异)', '(No diff)');
              }
            });
            return;
          }
          var rvBtn = el.closest('[data-dr-snap-revert]');
          if (rvBtn) {
            var rsid = Number(rvBtn.getAttribute('data-dr-snap-revert') || 0);
            if (pendingRevertId !== rsid) {
              pendingRevertId = rsid;
              render();
              return;
            }
            pendingRevertId = 0;
            postBoard('snapshots/revert', { id: rsid, actor: operator() }, 25000).then(function (r) {
              if (r.ok && r.body && r.body.ok) {
                logOp(drText('已回退到快照 #' + rsid, 'Reverted to snapshot #' + rsid));
                loadSnapshots();
              } else {
                logOp((r.body && r.body.error) || 'Revert failed', true);
              }
            });
            return;
          }
          if (el.closest('[data-dr-pr-copy]')) {
            var ta = /** @type {HTMLTextAreaElement|null} */ (document.getElementById('dr-pr-body'));
            if (ta && navigator.clipboard) navigator.clipboard.writeText(ta.value);
            logOp(drText('已复制证据链 PR Markdown', 'Copied evidence PR Markdown'));
            return;
          }
          if (el.closest('[data-dr-pr-create]') && tid > 0) {
            var ti = /** @type {HTMLInputElement|null} */ (document.getElementById('dr-pr-title'));
            postBoard('pr/create', { taskId: tid, title: ti ? ti.value : '', draft: true, push: true, dryRun: false, actor: operator() }, 45000).then(function (r) {
              if (r.ok && r.body && r.body.ok) logOp(drText('PR 已创建: ', 'PR created: ') + (r.body.prUrl || 'OK'));
              else logOp((r.body && r.body.error) || 'PR create failed', true);
            });
          }
        });
      }
    }

    function loadComments() {
      if (tid <= 0) { render(); return; }
      drGet('/_board/api/diff-comments?taskId=' + tid).then(function (r) {
        comments = (r.ok && r.body && r.body.items) || [];
        render();
      });
    }

    function loadSnapshots() {
      drGet('/_board/api/snapshots?taskId=' + tid).then(function (r) {
        snapshots = (r.ok && r.body && r.body.items) || [];
        render();
      });
    }

    function loadPrPreview() {
      if (tid <= 0) { render(); return; }
      drGet('/_board/api/pr/preview?taskId=' + tid).then(function (r) {
        prPreview = r.ok ? r.body : { title: '', body: (r.body && r.body.error) || 'Failed' };
        render();
      });
    }

    loadComments();
  };
})();
