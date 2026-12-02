/* Worktree Isolation, Diff Review & Safe Integration Panel for AllHarness Cockpit */
(function () {
  var _wtStylesInjected = false;

  function wtText(zh, en) {
    return (typeof currentLang === 'function' ? currentLang() : 'zh') === 'en' ? en : zh;
  }

  function wtEnsureStyles() {
    if (_wtStylesInjected) return;
    _wtStylesInjected = true;
    var css = [
      '.wt-card{border:1px solid var(--line,rgba(148,163,184,.22));border-radius:12px;padding:12px 14px;background:var(--panel-soft,rgba(148,163,184,.06));display:flex;flex-direction:column;gap:10px}',
      '.wt-head{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}',
      '.wt-title{font-size:13px;font-weight:700;display:flex;align-items:center;gap:8px}',
      '.wt-meta{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:11px}',
      '.wt-path{font-family:var(--mono,monospace);font-size:11px;color:var(--dim,#94a3b8);word-break:break-all}',
      '.wt-actions{display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
      '.wt-orphan{border:1px dashed var(--warn,#f59e0b);border-radius:8px;padding:8px 10px;background:color-mix(in srgb,var(--warn,#f59e0b) 8%,transparent);display:flex;flex-direction:column;gap:6px}',
      '.wt-orphan-row{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:11.5px}',
      '.wt-diff-modal{width:min(920px,95vw);max-height:86vh;display:flex;flex-direction:column}',
      '.wt-diff-body{padding:14px 16px;overflow:auto;display:flex;flex-direction:column;gap:10px}',
      '.wt-diff-files{display:flex;flex-wrap:wrap;gap:6px}',
      '.wt-diff-pre{margin:0;padding:12px;border-radius:8px;border:1px solid var(--line,rgba(148,163,184,.2));background:var(--code-bg,rgba(15,23,42,.55));color:var(--ink,#e2e8f0);font-family:var(--mono,monospace);font-size:11.5px;line-height:1.5;overflow:auto;max-height:48vh;white-space:pre}',
      'html[data-theme="light"] .wt-diff-pre{background:var(--panel-soft,#f8fafc);color:var(--ink,#0f172a)}'
    ].join('\n');
    var st = document.createElement('style');
    st.id = 'wt-panel-styles';
    st.textContent = css;
    document.head.appendChild(st);
  }

  function wtWorktrees() {
    return (typeof state !== 'undefined' && state.harnesses && state.harnesses.worktrees) || [];
  }

  function wtFindForTask(task) {
    var rows = wtWorktrees();
    var wtPath = String((task && task.worktree) || '').trim().toLowerCase().replace(/\\/g, '/').replace(/\/+$/, '');
    if (!wtPath) return null;
    for (var i = 0; i < rows.length; i++) {
      var p = String(rows[i].path || '').trim().toLowerCase().replace(/\\/g, '/').replace(/\/+$/, '');
      if (p && p === wtPath) return rows[i];
    }
    return { path: task.worktree, branch: '', dirtyCount: 0, aheadCount: 0, source: 'board', name: task.worktree };
  }

  function wtOrphans() {
    return wtWorktrees().filter(function (w) { return !w.isMain && w.orphan; });
  }

  window.wtRenderTaskCard = function (task) {
    if (!task) return '';
    wtEnsureStyles();
    var id = Number(task.id || 0);
    var wtInfo = wtFindForTask(task);
    var orphans = wtOrphans();
    var isOp = typeof state !== 'undefined' && state.role === 'operator';
    var badge = wtInfo
      ? '<span class="chip green">' + esc(wtText('物理隔离 Worktree', 'Isolated Worktree')) + '</span>'
      : '<span class="chip">' + esc(wtText('共享主工作区', 'Shared Repo')) + '</span>';
    var statsHtml = '';
    if (wtInfo) {
      if (wtInfo.branch) statsHtml += '<span class="chip blue mono">' + esc(wtInfo.branch) + '</span>';
      if (Number(wtInfo.dirtyCount || 0) > 0) statsHtml += '<span class="chip warn">' + esc(wtText('未提交 ', 'Dirty ') + wtInfo.dirtyCount) + '</span>';
      if (Number(wtInfo.aheadCount || 0) > 0) statsHtml += '<span class="chip blue">' + esc(wtText('领先提交 ', 'Ahead ') + wtInfo.aheadCount) + '</span>';
    }
    var actionsHtml = '';
    if (wtInfo) {
      actionsHtml =
        '<button type="button" class="btn sm" data-wt-diff="' + id + '">' + esc(wtText('查看 Diff', 'Inspect Diff')) + '</button>' +
        (isOp ? (
          '<button type="button" class="btn sm" data-wt-check="' + id + '">' + esc(wtText('冲突预检', 'Conflict Check')) + '</button>' +
          '<button type="button" class="btn sm primary" data-wt-integrate="' + id + '">' + esc(wtText('集成回主仓', 'Integrate')) + '</button>' +
          '<button type="button" class="btn sm ok" data-wt-integrate-clean="' + id + '">' + esc(wtText('集成并清理', 'Integrate & Clean')) + '</button>' +
          '<button type="button" class="btn sm red" data-wt-remove="' + id + '">' + esc(wtText('清理 Worktree', 'Remove')) + '</button>'
        ) : '');
    } else if (isOp) {
      actionsHtml = '<button type="button" class="btn sm primary" data-wt-create="' + id + '">' + esc(wtText('创建独立 Worktree', 'Create Isolated Worktree')) + '</button>';
    }

    var orphanHtml = '';
    if (orphans.length) {
      orphanHtml = '<div class="wt-orphan">' +
        '<div class="wt-meta"><b>' + esc(wtText('发现游离 Worktree（外部 CLI / 未认领）', 'Unlinked / External Worktrees Detected')) + '</b><span class="chip warn">' + orphans.length + '</span></div>' +
        orphans.slice(0, 4).map(function (w) {
          return '<div class="wt-orphan-row">' +
            '<span class="mono">' + esc(w.name || w.path) + (w.branch ? ' · ' + esc(w.branch) : '') + (w.dirtyCount ? ' (' + w.dirtyCount + ' dirty)' : '') + '</span>' +
            '<span class="wt-actions">' +
              '<button type="button" class="btn sm" data-wt-diff-path="' + esc(w.path) + '">' + esc(wtText('Diff', 'Diff')) + '</button>' +
              (isOp ? '<button type="button" class="btn sm primary" data-wt-adopt="' + id + '" data-wt-path="' + esc(w.path) + '">' + esc(wtText('绑定到本任务', 'Adopt')) + '</button>' : '') +
            '</span></div>';
        }).join('') +
      '</div>';
    }

    return '<section class="wb-card wt-card">' +
      '<div class="wt-head">' +
        '<div class="wt-title">' + esc(wtText('工作区隔离 · Diff 与安全集成', 'Workspace Isolation · Diff & Integration')) + ' ' + badge + '</div>' +
        '<div class="wt-meta">' + statsHtml + '</div>' +
      '</div>' +
      (wtInfo ? '<div class="wt-path" title="' + esc(wtInfo.path) + '">' + esc(wtInfo.path) + '</div>' : '<div class="dim" style="font-size:11.5px">' + esc(wtText('当前在主工作区运行，多 Agent 并发改大块代码时建议一键创建独立 Git Worktree 实现物理零冲突。', 'Running in shared repo. Create an isolated Git Worktree for zero-conflict parallel edits.')) + '</div>') +
      '<div class="wt-actions">' + actionsHtml + '</div>' +
      orphanHtml +
    '</section>';
  };

  function wtShowDiffModal(data) {
    wtEnsureStyles();
    var root = $('modal-root');
    if (!root) return;
    var filesHtml = (data.files || []).map(function (f) {
      var stat = f.status === 'untracked' ? 'new' : ('+' + (f.added || 0) + '/-' + (f.deleted || 0));
      return '<span class="chip mono">' + esc(f.path) + ' (' + esc(stat) + ')</span>';
    }).join('') || '<span class="dim">' + esc(wtText('无文件改动', 'No changed files')) + '</span>';
    var patch = data.patchPreview || wtText('(无 tracked diff；若有新增未跟踪文件请见上方列表)', '(No tracked diff; see untracked list above)');
    root.innerHTML =
      '<div class="modal wt-diff-modal" role="dialog" aria-modal="true">' +
        '<div class="tc-head"><div class="tc-title-wrap"><span class="tc-title">' + esc(wtText('Worktree Diff 审阅', 'Worktree Diff Review')) + '</span><span class="chip blue mono">' + esc(data.branch || 'HEAD') + '</span><span class="chip">' + esc(wtText('文件 ', 'Files ') + (data.fileCount || 0)) + '</span></div><button type="button" class="btn sm" data-zoom-close>' + t('common.close') + '</button></div>' +
        '<div class="wt-diff-body">' +
          '<div class="wt-path">' + esc(data.path || '') + '</div>' +
          '<div class="wt-diff-files">' + filesHtml + '</div>' +
          '<pre class="wt-diff-pre">' + esc(patch) + '</pre>' +
        '</div>' +
      '</div>';
    root.classList.add('open');
  }

  function wtGet(url) {
    return fetch(url, { headers: typeof authHeaders === 'function' ? authHeaders() : {} }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body }; });
    });
  }

  document.addEventListener('click', function (ev) {
    var target = ev.target;
    if (!target || !target.closest) return;

    var createBtn = target.closest('[data-wt-create]');
    if (createBtn) {
      var tid = Number(createBtn.getAttribute('data-wt-create') || 0);
      createBtn.disabled = true;
      postBoard('worktrees/create', { taskId: tid, agent: operator() }, 30000).then(function (res) {
        createBtn.disabled = false;
        var b = res.body || {};
        if (res.ok && b.ok) {
          logOp(wtText('已为任务 #' + tid + ' 创建独立 Worktree', 'Created isolated worktree for #' + tid));
          refreshCore(true);
          selectTask(tid);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      });
      return;
    }

    var adoptBtn = target.closest('[data-wt-adopt]');
    if (adoptBtn) {
      var tid2 = Number(adoptBtn.getAttribute('data-wt-adopt') || 0);
      var wtPath = adoptBtn.getAttribute('data-wt-path') || '';
      postBoard('worktrees/adopt', { taskId: tid2, path: wtPath, agent: operator() }, 15000).then(function (res) {
        var b = res.body || {};
        if (res.ok && b.ok) {
          logOp(wtText('已将外部 Worktree 绑定到 #' + tid2, 'Adopted worktree into #' + tid2));
          refreshCore(true);
          selectTask(tid2);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      });
      return;
    }

    var diffBtn = target.closest('[data-wt-diff], [data-wt-diff-path]');
    if (diffBtn) {
      var dTid = diffBtn.getAttribute('data-wt-diff');
      var dPath = diffBtn.getAttribute('data-wt-diff-path');
      var q = dPath ? ('path=' + encodeURIComponent(dPath)) : ('taskId=' + encodeURIComponent(dTid || ''));
      wtGet('/_board/api/worktrees/diff?' + q).then(function (res) {
        var b = res.body || {};
        if (res.ok && b.ok) wtShowDiffModal(b);
        else logOp(b.error || ('HTTP ' + res.status), true);
      });
      return;
    }

    var chkBtn = target.closest('[data-wt-check], [data-wt-integrate], [data-wt-integrate-clean]');
    if (chkBtn) {
      var isDry = chkBtn.hasAttribute('data-wt-check');
      var isClean = chkBtn.hasAttribute('data-wt-integrate-clean');
      var iTid = Number(chkBtn.getAttribute(isDry ? 'data-wt-check' : (isClean ? 'data-wt-integrate-clean' : 'data-wt-integrate')) || 0);
      chkBtn.disabled = true;
      postBoard('worktrees/integrate', { taskId: iTid, mode: 'patch', dryRun: isDry, cleanup: isClean, agent: operator() }, 30000).then(function (res) {
        chkBtn.disabled = false;
        var b = res.body || {};
        if (res.ok && b.ok) {
          if (b.noop) logOp(wtText('Worktree 无待集成改动', 'No pending changes in worktree'));
          else if (isDry) logOp(wtText('冲突预检通过：无冲突（补丁 ' + (b.patchBytes || 0) + ' B）', 'Conflict pre-check passed (' + (b.patchBytes || 0) + ' B)'));
          else logOp(wtText('已安全集成回主仓' + (b.cleanedUp ? '并清理 Worktree' : ''), 'Integrated into main repo' + (b.cleanedUp ? ' & cleaned up' : '')));
          refreshCore(true);
          if (state.selectedTaskId) selectTask(state.selectedTaskId);
        } else {
          logOp((b.error || ('HTTP ' + res.status)) + (b.conflictDetails ? ': ' + b.conflictDetails.slice(0, 120) : ''), true);
        }
      });
      return;
    }

    var remBtn = target.closest('[data-wt-remove]');
    if (remBtn) {
      var rTid = Number(remBtn.getAttribute('data-wt-remove') || 0);
      remBtn.disabled = true;
      postBoard('worktrees/remove', { taskId: rTid, force: true, deleteBranch: true, agent: operator() }, 20000).then(function (res) {
        remBtn.disabled = false;
        var b = res.body || {};
        if (res.ok && b.ok) {
          logOp(wtText('已清理 Worktree', 'Worktree removed'));
          refreshCore(true);
          if (state.selectedTaskId) selectTask(state.selectedTaskId);
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      });
    }
  });
})();
