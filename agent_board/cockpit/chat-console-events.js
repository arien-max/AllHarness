// Chat console event delegation, project binding actions, and error-log inspector.
// Split from chat-console.js to keep each script comfortably within the 2200-line budget;
// concatenated immediately after chat-console.js by page.py.

function cgChangeProjectBinding(nextKey) {
  nextKey = String(nextKey || '').trim();
  if (typeof gpIsLocked === 'function' && gpIsLocked() && nextKey !== gpGetProject()) {
    cgRenderSelectors();
    return;
  }
  if (cgState.projectUpdating) return;
  var prevKey = cgState.projectKey || '';
  var prevCwd = cgState.cwd || '';
  if (nextKey === prevKey) {
    cgRenderSelectors();
    return;
  }
  var proj = nextKey ? (cgState.projectIndex && cgState.projectIndex[nextKey]) : null;
  cgState.projectKey = nextKey;
  if (proj && proj.rootPath) cgState.cwd = proj.rootPath;
  if (!cgState.chatId) {
    cgRenderSelectors();
    cgRenderHeader();
    logOp(nextKey
      ? acpText('已绑定项目：' + (proj && proj.label || nextKey) + '（本会话仅修改该项目，节约 Token）', 'Pinned project: ' + (proj && proj.label || nextKey))
      : acpText('已切回自动判断项目（按对话内容匹配网关注册项目）', 'Switched to auto project detection'));
    return;
  }
  cgState.projectUpdating = true;
  cgRenderSelectors();
  cgRenderHeader();
  acpPost('chat/update', {chatId: cgState.chatId, projectKey: nextKey}, 10000).then(function(res) {
    cgState.projectUpdating = false;
    if (!res.ok || !res.body || !res.body.ok || !res.body.chat) {
      cgState.projectKey = prevKey;
      cgState.cwd = prevCwd;
      cgRenderSelectors();
      cgRenderHeader();
      logOp((res.body && res.body.error) || res.error || acpText('切换绑定项目失败', 'Could not update bound project'), true);
      return;
    }
    var chat = res.body.chat;
    cgState.detail = chat;
    cgState.projectKey = chat.projectKey || '';
    cgState.cwd = chat.cwd || '';
    cgRenderSelectors();
    cgRenderHeader();
    cgRenderSidebar();
    cgRefreshList(false);
    logOp(cgState.projectKey
      ? acpText('已绑定项目：' + ((cgState.projectIndex[cgState.projectKey] && cgState.projectIndex[cgState.projectKey].label) || cgState.projectKey) + '（后续消息将直接定位此项目）', 'Pinned project: ' + cgState.projectKey)
      : acpText('已解除项目绑定（按对话内容自动选择已注册项目）', 'Cleared pinned project; auto-detect enabled'));
  }).catch(function(err) {
    cgState.projectUpdating = false;
    cgState.projectKey = prevKey;
    cgState.cwd = prevCwd;
    cgRenderSelectors();
    cgRenderHeader();
    logOp((err && err.message) || acpText('切换绑定项目失败', 'Could not update bound project'), true);
  });
}

function cgShowErrorLogModal() {
  var chat = cgState.detail || {};
  var entries = Array.isArray(chat.errorLog) ? chat.errorLog : ((chat.meta && chat.meta.errorLog) || []);
  var stderr = Array.isArray(chat.stderrTail) ? chat.stderrTail : ((chat.meta && chat.meta.stderrTail) || []);
  var lines = [];
  if (entries.length) {
    lines.push('=== ' + acpText('结构化异常与自修复日志', 'Structured Error & Self-Heal Log') + ' (' + entries.length + ') ===');
    entries.slice().reverse().forEach(function(e) {
      var tag = e.recovered ? '[RECOVERED]' : '[ERROR]';
      lines.push((e.at || '--') + ' ' + tag + ' [' + (e.stage || 'runtime') + ' / ' + (e.harness || chat.harness || '-') + '] ' + (e.error || ''));
      if (e.detail) lines.push('  detail: ' + e.detail);
      if (Array.isArray(e.stderrTail) && e.stderrTail.length) {
        lines.push('  stderr: ' + e.stderrTail.join(' | '));
      }
    });
  }
  if (stderr.length) {
    if (lines.length) lines.push('');
    lines.push('=== ' + acpText('最近进程 stderr 尾部', 'Recent Process Stderr Tail') + ' (' + stderr.length + ') ===');
    stderr.forEach(function(s) { lines.push(s); });
  }
  var content = lines.join('\n') || acpText('当前会话暂无异常日志。', 'No error logs recorded for this session.');
  if (typeof openModal === 'function') {
    openModal(
      acpText('CLI / ACP 异常与自修复日志', 'CLI / ACP Error & Recovery Log'),
      '<pre class="cg-errlog-pre">' + esc(content) + '</pre>',
      function() { copyText(content, acpText('异常日志', 'Error log')); return true; },
      acpText('复制日志', 'Copy log')
    );
  } else {
    copyText(content, acpText('异常日志', 'Error log'));
  }
}

function cgOpenForkModal() {
  if (!cgState.chatId) { logOp(acpText('请先选择或新建一个对话', 'Select or start a chat first'), true); return; }
  var opts = cgChatHarnesses().filter(function(h) { return h.available; }).map(function(h) {
    return '<option value="' + esc(h.id) + '"' + (h.id === cgState.harness ? ' selected' : '') + '>' + esc(h.label || h.id) + '</option>';
  }).join('');
  openModal(acpText('分叉当前对话 / 切换 CLI', 'Fork chat / Switch CLI'),
    '<div class="field"><label>' + esc(acpText('目标 CLI', 'Target CLI')) + '</label><select id="cg-fork-harness">' + opts + '</select></div>' +
    '<div class="field" style="margin-top:10px"><label>' + esc(acpText('附加新目标（可选）', 'Additional instruction (optional)')) + '</label><textarea id="cg-fork-inst" rows="3" placeholder="' + esc(acpText('例如：换个思路或只做严格代码审查', 'Example: try a different approach or run a strict code review')) + '"></textarea></div>',
    function() {
      var target = ($('cg-fork-harness') && $('cg-fork-harness').value) || cgState.harness;
      var inst = ($('cg-fork-inst') && $('cg-fork-inst').value) || '';
      acpPost('chat/fork', {chatId: cgState.chatId, harness: target, projectKey: cgState.projectKey || '', instruction: inst}, 20000).then(function(res) {
        if (!res.ok || !res.body || !res.body.ok) {
          logOp((res.body && res.body.error) || res.error || 'Fork failed', true);
          return;
        }
        cgRefreshList(false);
        cgSelectSession(res.body.chat.id);
        logOp(acpText('已分叉到新会话 #' + res.body.chat.id, 'Forked to session #' + res.body.chat.id));
      });
    }, acpText('创建分叉会话', 'Create fork'));
}

function cgOpenSwitchHarnessModal(targetHarness) {
  var sourceChatId = num(cgState.chatId);
  if (!sourceChatId) return;
  var chat = cgState.detail || {};
  var fromHarness = chat.harness || cgState.harness;
  var harnesses = cgChatHarnesses();
  var fromSpec = harnesses.find(function(h) { return h.id === fromHarness; }) || {};
  var toSpec = harnesses.find(function(h) { return h.id === targetHarness; }) || {};
  var fromLabel = fromSpec.label || fromHarness;
  var toLabel = toSpec.label || targetHarness;
  var available = toSpec.available !== false;
  var msgCount = Array.isArray(chat.messages) ? chat.messages.length : 0;
  var tid = num(cgState.taskId || chat.taskId);
  var inp = $('cg-input');
  var draftText = inp ? inp.value : (cgState.draftText || '');
  var draftAtts = (cgState.attachments || []).slice();
  var hasDraft = !!(String(draftText || '').trim() || draftAtts.length);
  var statusBits = [
    msgCount > 0 ? acpText('当前会话已有 ' + msgCount + ' 条消息', msgCount + ' messages in current session') : acpText('当前会话暂无消息', 'No messages yet')
  ];
  if (tid > 0) statusBits.push(acpText('关联任务 #' + tid, 'Task #' + tid));
  if (hasDraft) statusBits.push(acpText('含未发送草稿/附件', 'Has unsent draft/attachments'));
  var html =
    '<div class="notice">' +
      '<div>' + esc(acpText('原会话 #' + sourceChatId + '（' + fromLabel + '）的当前进度与状态将完整保留在左侧列表，可随时切回继续。', 'Session #' + sourceChatId + ' (' + fromLabel + ') and its progress will be preserved in the sidebar.')) + '</div>' +
      '<div class="dim" style="margin-top:4px;font-size:12px">' + esc(statusBits.join(' · ')) + '</div>' +
    '</div>' +
    (!available ? '<div class="notice" style="margin-top:8px;border-color:var(--red,#e55);color:var(--red,#e55)">' + esc(acpText('目标客户端「' + toLabel + '」尚未安装或未就绪，无法切换。', 'Target client "' + toLabel + '" is not installed or unavailable.')) + '</div>' : '') +
    '<label class="cg-src-check" style="display:flex;align-items:flex-start;gap:8px;margin-top:12px;cursor:pointer">' +
      '<input type="checkbox" id="cg-switch-carry-ctx" checked style="margin-top:3px">' +
      '<span><b>' + esc(acpText('连带当前上下文切换过去', 'Carry over current conversation context')) + '</b>' +
      '<div class="dim" style="font-size:12px;margin-top:2px">' + esc(acpText('默认勾选：自动提取当前会话的进展与上下文作为首轮交接内容带入 ' + toLabel + '；取消勾选则在 ' + toLabel + ' 开启全新空白会话（原会话进度仍保留）。', 'Checked by default: carries current progress & context into ' + toLabel + '. Uncheck to start a clean session there while keeping this one.')) + '</div></span>' +
    '</label>' +
    (hasDraft ? '<label class="cg-src-check" style="display:flex;align-items:flex-start;gap:8px;margin-top:8px;cursor:pointer"><input type="checkbox" id="cg-switch-carry-draft" checked style="margin-top:3px"><span><b>' + esc(acpText('同时保留当前输入框草稿与附件', 'Keep current input draft & attachments')) + '</b></span></label>' : '') +
    '<div class="field" id="cg-switch-inst-wrap" style="margin-top:10px"><label for="cg-switch-inst">' + esc(acpText('交接补充指令（可选）', 'Handoff instruction (optional)')) + '</label>' +
      '<textarea id="cg-switch-inst" rows="2" placeholder="' + esc(acpText('例如：基于以上进展继续排查，或换个思路做严格代码审查…', 'Example: continue from current progress or review with a fresh angle…')) + '"></textarea></div>';
  openModal(acpText('切换客户端 · ' + fromLabel + ' → ' + toLabel, 'Switch Client · ' + fromLabel + ' → ' + toLabel), html, function() {
    if (!available) return false;
    var carryCtx = !!($('cg-switch-carry-ctx') && $('cg-switch-carry-ctx').checked);
    var carryDraft = !!($('cg-switch-carry-draft') && $('cg-switch-carry-draft').checked);
    var inst = ($('cg-switch-inst') && $('cg-switch-inst').value || '').trim();
    var curMcp = window.cgMcpPicker ? window.cgMcpPicker.getConfig() : undefined;
    var req = carryCtx
      ? acpPost('chat/fork', {chatId: sourceChatId, harness: targetHarness, cwd: cgState.cwd || '', projectKey: cgState.projectKey || '', permissionMode: 'default', instruction: inst, mcpConfig: curMcp}, 20000)
      : acpPost('chat/open', {taskId: tid, harness: targetHarness, cwd: cgState.cwd || '', projectKey: cgState.projectKey || '', permissionMode: 'default', newSession: true, title: (!tid && chat.title && chat.title !== '新对话') ? chat.title : '', mcpConfig: curMcp}, 20000);
    req.then(function(res) {
      if (!res.ok || !res.body || !res.body.ok || !res.body.chat) {
        logOp((res.body && res.body.error) || res.error || acpText('切换客户端失败', 'Switch client failed'), true);
        return;
      }
      var nextChat = res.body.chat;
      cgRefreshList(false);
      cgSelectSession(nextChat.id, targetHarness, nextChat.taskId);
      if (carryDraft && hasDraft) {
        cgState.draftText = draftText;
        cgState.attachments = draftAtts;
        var curInp = $('cg-input');
        if (curInp) { curInp.value = draftText; curInp.style.height = 'auto'; }
        cgRenderAttachBar();
      }
      logOp(acpText('已保留 #' + sourceChatId + ' 进度并切换到 ' + toLabel + (carryCtx ? '（已连带上下文）' : '（全新会话）'), 'Preserved #' + sourceChatId + ' and switched to ' + toLabel + (carryCtx ? ' (with context)' : ' (fresh session)')));
    });
  }, acpText('立即切换', 'Switch Now'));
  var okBtn = $('m-ok'), carryEl = $('cg-switch-carry-ctx'), instEl = $('cg-switch-inst'), instWrap = $('cg-switch-inst-wrap');
  if (okBtn && !available) okBtn.disabled = true;
  if (carryEl && instEl && instWrap) {
    carryEl.addEventListener('change', function() {
      instEl.disabled = !carryEl.checked;
      instWrap.style.opacity = carryEl.checked ? '1' : '0.5';
    });
  }
}

function ccRenderWorkbench() {
  acpEnsureStyles();
  var d = state.selectedDetail;
  state.workbenchDirty = false;
  if (!d || !d.task) {
    $('wb-meta').textContent = t('workbench.noSelection');
    $('wb-body').innerHTML = '<div class="empty">' + esc(t('workbench.emptyInstructions')) + '</div>';
    return;
  }
  var task = d.task, id = num(task.id), msgs = d.messages || [], runs = d.runs || [];
  var harnesses = (state.harnesses && state.harnesses.items) || [];
  var worktrees = (state.harnesses && state.harnesses.worktrees) || [];
  var chats = d.chats || [];
  var firstChat = harnesses.find(function(h) { return (h.supportsChat || h.supportsAcp) && h.available; });
  var handoffTarget = (task.handoff && task.handoff.active && task.handoff.toHarness) ? task.handoff.toHarness : '';
  var activeH = state.targetHarness || handoffTarget || task.activeHarness || (task.client && task.client.harness) || (chats[0] && chats[0].harness) || (firstChat && firstChat.id) || (harnesses[0] && harnesses[0].id) || 'codex';
  state.targetHarness = activeH;
  if (typeof riAutoSelectExecMode === 'function') riAutoSelectExecMode(activeH);
  var chat = chats.find(function(c) { return c.harness === activeH; }) || chats[0] || null;
  var activeRun = runs.find(function(r) { return num(r.id) === num(state.selectedRunId); }) || runs[0] || null;
  if (activeRun) state.selectedRunId = activeRun.id;
  $('wb-meta').textContent = '#' + id + ' · ' + (task.status || '').toUpperCase();
  var fullScope = task.fullScope || task.scope || [];
  var scopeItemsHtml = fullScope.length
    ? fullScope.map(function(s) { return '<span class="wb-scope-item">' + esc(s) + '</span>'; }).join('')
    : '<span class="wb-subtle">' + esc(t('workbench.scopeUndeclared')) + '</span>';
  var hpills = harnesses.map(function(h) {
    var sel = h.id === activeH ? ' active' : '';
    var cap = h.supportsAcp ? 'ACP' : ((h.supportsChat && h.available) ? 'Chat' : (h.supportsExec ? (h.available ? 'CLI' : 'N/A') : (h.kind === 'ide' ? 'IDE' : 'API')));
    var fullLabel = h.label || h.id;
    var label = typeof harnessShortLabel === 'function' ? harnessShortLabel(h.id, fullLabel) : fullLabel;
    var icon = typeof harnessIconTileHtml === 'function' ? harnessIconTileHtml(h.id, 'cc-hpill-ico', fullLabel) : '';
    var tip = fullLabel + (harnessModelTitle(h) ? ' · ' + harnessModelTitle(h) : '');
    return '<button type="button" class="cc-hpill' + sel + '" data-pick-harness="' + esc(h.id) + '" title="' + esc(tip) + '">' + icon + '<span class="cc-hpill-label">' + esc(label) + '</span><span class="mini">' + esc(cap) + '</span></button>';
  }).join('');
  var activeSpec = harnesses.find(function(h) { return h.id === activeH; }) || {};
  var canChat = !!(activeSpec.supportsAcp || (activeSpec.supportsChat && activeSpec.available));
  var evidence = chat ? (acpEvidenceLabel('acp-transcript') + ' · #' + chat.id + ' · ' + (chat.messageCount || 0) + acpText(' 条消息', ' messages') + ' · ' + (chat.status || '')) : (runs.length ? acpEvidenceLabel('run-log') + ' · #' + runs[0].id + ' · ' + (runs[0].harness || '') : acpEvidenceLabel('board-thread'));
  var wtOpts = worktrees.map(function(w) { return '<option value="' + esc(w.path) + '">' + esc(w.name) + ' (' + esc(short(w.path, 28)) + ')</option>'; }).join('');
  var runPills = runs.slice(0, 6).map(function(r) {
    var act = activeRun && num(activeRun.id) === num(r.id) ? ' primary' : '';
    return '<button type="button" class="btn sm' + act + '" data-pick-run="' + r.id + '">#' + r.id + ' ' + esc(r.harness) + ' (' + esc(r.status) + ')</button>';
  }).join('');
  // outputTail/error 同样可能带 ANSI 序列（run inspector 已剥，这里补平）：否则回退渲染一屏乱码。
  var rawTail = activeRun ? (activeRun.outputTail || activeRun.error || '') : '';
  if (rawTail && typeof riStripAnsi === 'function') rawTail = riStripAnsi(rawTail);
  var logContent = state.logText || (activeRun ? (rawTail || t('workbench.waitingOutput')) : t('workbench.noRun'));
  var isRunning = activeRun && (activeRun.status === 'running' || activeRun.status === 'queued');
  var msgHtml = msgs.slice(-10).map(function(m) {
    var own = (m.from || '') === operator();
    return '<div class="wb-bubble' + (own ? ' own' : '') + '"><div class="wb-bubble-meta">' + esc(m.at || '') + ' · ' + esc(m.from || '?') + (m.to ? ' → ' + esc(m.to) : '') + '</div><div>' + esc(m.text || '') + '</div></div>';
  }).join('') || '<div class="wb-subtle">' + esc(t('workbench.noMessages')) + '</div>';

  var wbBody = $('wb-body');
  var sameTask = wbLastTaskId === id;
  var prevScroll = (sameTask && wbBody) ? wbBody.scrollTop : 0;
  wbLastTaskId = id;

  var scopeOpen = wbSectionState.scope !== undefined ? wbSectionState.scope : fullScope.length > 0;
  var msgOpen = wbSectionState.messages !== undefined ? wbSectionState.messages : msgs.length > 0;
  var advOpen = wbSectionState.advanced !== undefined ? wbSectionState.advanced : false;
  var conOpen = isRunning ? true : (wbSectionState.console !== undefined ? wbSectionState.console : false);
  var modeLabel = state.execMode === 'exec' ? t('mode.exec') : (state.execMode === 'dry_run' ? t('mode.dryRun') : t('mode.handoff'));
  var runStatus = activeRun ? (activeRun.status || '') : '';
  var runChipCls = runStatus === 'succeeded' ? ' green' : ((runStatus === 'running' || runStatus === 'queued') ? ' blue' : (runStatus === 'failed' ? ' red' : ''));

  wbBody.innerHTML = '<div class="wb-stack">' +
    '<section class="wb-card wb-overview-card">' +
      '<div class="wb-overview-head">' +
        '<div class="wb-overview-title-wrap"><span class="wb-task-id">#' + id + '</span><div class="wb-task-title">' + esc(task.title || '') + '</div></div>' +
        '<div class="actions">' +
          '<button class="btn sm" type="button" data-cg-task-ctx="' + id + '">' + esc(acpText('查看上下文', 'Context')) + '</button>' +
          '<button class="btn sm" type="button" data-act="beat" data-id="' + id + '">' + t('action.renew') + '</button>' +
          '<button class="btn sm" type="button" data-act="assign" data-id="' + id + '">' + t('action.assign') + '</button>' +
          (task.status === 'active' ? '<button class="btn sm ok" type="button" data-act="done" data-id="' + id + '">' + t('action.done') + '</button>' : '<button class="btn sm red" type="button" data-act="take" data-id="' + id + '">' + t('action.takeover') + '</button>') +
        '</div>' +
      '</div>' +
      '<div class="wb-overview-body">' +
        '<div class="wb-meta-row"><span>' + t('workbench.owner') + ': <b>' + esc(task.agent) + '</b>' +
        ((task.handoff && task.handoff.active && task.handoff.toAgent && task.handoff.toAgent !== task.agent)
          ? (' <span class="hv-flow-arrow">→</span> ' + esc(acpText('接管', 'Takeover')) + ': <b>' + esc(task.handoff.toAgent) + '</b>')
          : '') +
        '</span>' + statusChip(task) + '</div>' +
        leaseBar(task) +
        '<div class="wb-info-grid">' +
          '<div class="wb-info-tile"><span class="wb-tile-lab">' + esc(acpText('执行客户端', 'Client')) + '</span><div class="client-strip wb-client-strip">' + (typeof hvClientLineHtml === 'function' ? hvClientLineHtml(task, chats) : clientLineHtml(task)) + '</div></div>' +
          '<div class="wb-info-tile"><span class="wb-tile-lab">' + esc(acpText('任务摘要', 'Summary')) + '</span><div class="detail-summary wb-summary-text">' + esc(detailSummary(task)) + '</div></div>' +
        '</div>' +
        (typeof lrWorkbenchHtml === 'function' ? lrWorkbenchHtml(task) : '') +
      '</div>' +
    '</section>' +
    '<section class="wb-card wb-chat-card cc-hero">' +
      '<div class="cc-hero-head"><div><div class="cc-hero-title">' + esc(acpText('AI 对话交接 · 跨客户端多轮接管', 'AI Chat Handoff · Cross-Client Takeover')) + '</div><div class="cc-hero-copy">' + esc(acpText('支持 Codex / Claude Code / Devin / CodeBuddy / AGY CLI / OpenCode / DeepSeek Harness (dsh) 原生多轮会话，支持直接引入本机任意客户端会话上下文、实时状态回显与 Diff 审查。', 'Supports Codex / Claude Code / Devin / CodeBuddy / AGY CLI / OpenCode / DeepSeek Harness (dsh) native multi-turn sessions with local client session import, live status, and diff review.')) + '</div></div>' + (canChat ? '<button type="button" class="btn primary" data-open-chat-harness="' + esc(activeH) + '">' + esc(chat ? acpText('继续对话交接', 'Continue handoff') : acpText('发起对话交接', 'Start handoff')) + '</button>' : '<button type="button" class="btn primary" data-cg-assign-task="' + id + '">' + esc(acpText('指派并转入对话交接 →', 'Assign & Handoff →')) + '</button>') + '</div>' +
      '<div class="cc-harness-pills">' + hpills + '</div>' +
      '<div class="wb-chat-foot">' +
        '<div class="cc-evidence-line"><span class="chip green">' + esc(acpText('证据', 'evidence')) + '</span><span>' + esc(evidence) + '</span><button type="button" class="btn sm" data-cg-task-ctx="' + id + '">' + esc(acpText('查看任务上下文', 'View task context')) + '</button></div>' +
        '<div class="cc-actions"><button type="button" class="btn sm" data-open-context="' + id + '">' + esc(acpText('高级交接', 'Advanced handoff')) + '</button><button type="button" class="btn sm" data-act="copy" data-id="' + id + '">' + t('common.copy') + '</button><button type="button" class="btn sm" data-act="preview" data-id="' + id + '">' + t('ctx.preview') + '</button></div>' +
      '</div>' +
      (chats.length ? ('<div class="wb-chat-links">' + chats.slice(0, 3).map(function(c) {
        return '<div class="wb-chat-link-row"><div class="wb-chat-link-info">' + harnessBadgeHtml(c.harness, {compact:true}) + '<span class="chip">' + esc(acpStatusLabel(c)) + '</span><span class="wb-chat-link-title">' + esc(c.title || ('Chat #' + c.id)) + ' (' + num(c.messageCount) + ')</span></div><div style="display:flex;gap:5px"><button type="button" class="btn sm" data-cg-preview-src="board_chat:' + c.id + '">' + esc(acpText('上下文', 'Context')) + '</button><button type="button" class="btn sm primary" data-cg-open-chat="' + c.id + '" data-cg-open-harness="' + esc(c.harness) + '" data-cg-open-task="' + id + '">' + esc(acpText('进入交接', 'Open')) + '</button></div></div>';
      }).join('') + '</div>') : '') +
    '</section>' +
    (typeof wtRenderTaskCard === 'function' ? wtRenderTaskCard(task) : '') +
    '<details class="wb-card wb-sec" data-wb-sec="scope"' + (scopeOpen ? ' open' : '') + '>' +
      '<summary class="wb-sec-head"><span class="wb-sec-title">' + wbChevronSvg() + '<span>' + esc(acpText('作用范围 (Scope)', 'Scope')) + '</span></span><span class="wb-sec-meta"><span class="chip' + (fullScope.length ? ' blue' : '') + '">' + (fullScope.length ? esc(acpText(fullScope.length + ' 项', String(fullScope.length))) : '0') + '</span></span></summary>' +
      '<div class="wb-sec-body"><div class="task-scope wb-scope wb-scope-list">' + scopeItemsHtml + '</div></div>' +
    '</details>' +
    '<details class="wb-card wb-sec" data-wb-sec="messages"' + (msgOpen ? ' open' : '') + '>' +
      '<summary class="wb-sec-head"><span class="wb-sec-title">' + wbChevronSvg() + '<span>' + esc(acpText('协作留言', 'Collaboration thread')) + '</span></span><span class="wb-sec-meta"><span class="chip' + (msgs.length ? ' blue' : '') + '">' + (msgs.length ? esc(acpText(msgs.length + ' 条', String(msgs.length))) : '0') + '</span></span></summary>' +
      '<div class="wb-sec-body"><div class="wb-chat-list">' + msgHtml + '</div><div class="wb-compose"><input id="wb-say-input" placeholder="' + esc(t('workbench.messagePlaceholder')) + '"><button class="btn" type="button" id="wb-say-send">' + t('common.send') + '</button></div></div>' +
    '</details>' +
    '<details class="wb-card wb-sec" data-wb-sec="advanced"' + (advOpen ? ' open' : '') + '>' +
      '<summary class="wb-sec-head"><span class="wb-sec-title">' + wbChevronSvg() + '<span>' + esc(acpText('高级：一次性执行 / 手动接管', 'Advanced: one-shot execution / manual handoff')) + '</span></span><span class="wb-sec-meta"><span class="chip">' + esc(modeLabel) + '</span><span class="chip blue">' + esc(activeH) + '</span></span></summary>' +
      '<div class="wb-sec-body"><div class="form-grid">' +
        '<div class="field"><label>' + t('workbench.executionMode') + '</label><div class="mode-pills"><button type="button" class="mpill' + (state.execMode === 'handoff' ? ' active' : '') + '" data-exec-mode="handoff">' + t('mode.handoff') + '</button><button type="button" class="mpill' + (state.execMode === 'dry_run' ? ' active' : '') + '" data-exec-mode="dry_run">' + t('mode.dryRun') + '</button><button type="button" class="mpill' + (state.execMode === 'exec' ? ' active' : '') + '" data-exec-mode="exec">' + t('mode.exec') + '</button></div></div>' +
        '<div class="field">' + (cliSetupAvailable ? cliModelControls() : '<label for="wb-model">' + t('workbench.modelOverride') + '</label><input id="wb-model" placeholder="' + esc(t('workbench.modelPlaceholder')) + '">') + '<button class="btn sm" type="button" id="wb-save-model" style="margin-top:5px">' + (cliSetupAvailable ? cliText('保存为默认模型', 'Save as default model') : t('workbench.saveModel')) + '</button></div>' +
        '<div class="field"><label>' + t('workbench.worktree') + '</label><select id="wb-cwd">' + wtOpts + '</select></div>' +
        '<div class="field"><label>' + esc(acpText('隔离模式', 'Isolation')) + '</label><select id="wb-isolation"><option value="shared">' + esc(acpText('共享工作区（锁协调）', 'Shared repo (lock-coordinated)')) + '</option><option value="worktree"' + (task.worktree ? ' selected' : '') + '>' + esc(acpText('自动独立 Worktree（物理无冲突）', 'Auto isolated Worktree (zero-conflict)')) + '</option></select></div>' +
        (cliSetupAvailable ? cliPermissionControls() : '') +
        '<div class="field full"><label>' + t('workbench.instructions') + '</label><input id="wb-inst" placeholder="' + esc(t('workbench.instructionPlaceholder')) + '"></div></div>' +
        '<div class="actions" style="margin-top:10px"><button class="btn primary" type="button" id="wb-dispatch">' + t('workbench.dispatch') + '</button><button class="btn" type="button" id="wb-copy-prompt">' + t('workbench.copyContext') + '</button>' + (isRunning ? '<button class="btn red" type="button" data-cancel-run="' + activeRun.id + '">' + t('workbench.cancelRun', {id: activeRun.id}) + '</button>' : '') + '</div>' +
      '</div>' +
    '</details>' +
    '<details class="wb-card wb-sec" data-wb-sec="console"' + (conOpen ? ' open' : '') + '>' +
      '<summary class="wb-sec-head"><span class="wb-sec-title">' + wbChevronSvg() + '<span>' + esc(t('workbench.liveConsole')) + '</span></span><span class="wb-sec-meta"><span class="chip' + runChipCls + '">' + (activeRun ? esc('#' + activeRun.id + ' · ' + runStatus) : 'IDLE') + '</span>' + (runs.length > 1 ? '<span class="chip">' + runs.length + ' runs</span>' : '') + '</span></summary>' +
      '<div class="wb-sec-body"><div class="task-top" style="margin-bottom:8px"><span class="mono dim" style="font-size:11px">' + (activeRun ? ('#' + activeRun.id + ' · ' + activeRun.status) : 'IDLE') + '</span>' + (typeof riConsoleToolbar === 'function' ? riConsoleToolbar(activeRun) : '') + '<label class="mono dim" style="font-size:11px;display:flex;align-items:center;gap:4px"><input type="checkbox" id="wb-follow" checked> ' + esc(t('workbench.follow')) + '</label></div>' + (runPills ? '<div class="actions" style="margin-bottom:8px">' + runPills + '</div>' : '') + '<pre class="term" id="wb-term">' + esc(logContent) + '</pre></div>' +
    '</details>' +
  '</div>';

  if (wbBody) wbBody.scrollTop = sameTask ? prevScroll : 0;
  if (cliSetupAvailable) { restoreCliWorktree(); cliRenderModels(); if (state.view === 'tasks') cliLoadModels(false); }
}

document.addEventListener('click', function(ev) {
  var target = ev.target;
  if (!target || !target.closest) return;
  var open = target.closest('[data-open-chat-harness]');
  if (open) {
    ev.preventDefault();
    ev.stopImmediatePropagation();
    var chatTaskId = state.selectedTaskId;
    var nestedContext = open.closest('.cg-context-shell');
    var nestedAssign = open.closest('.cg-assign-shell');
    if ((nestedContext || nestedAssign) && typeof uiModalPush === 'function') {
      uiModalPush(nestedAssign ? acpText('指派交接', 'Assign handoff') : acpText('任务上下文', 'Task context'), function() {
        if (nestedAssign) cgOpenAssignHandoffModal(chatTaskId, {preserveNav: true});
        else cgOpenTaskContextModal(chatTaskId, {preserveNav: true});
      });
    }
    acpOpenChat(chatTaskId, open.getAttribute('data-open-chat-harness'));
    return;
  }
  if (!target.closest('.cg-harness-picker')) cgCloseHarnessPicker();
  if (target.closest('#cg-harness-trigger')) {
    ev.preventDefault();
    cgToggleHarnessPicker();
    return;
  }
  var harnessChoice = target.closest('[data-cg-harness-choice]');
  if (harnessChoice) {
    ev.preventDefault();
    var nextHarnessChoice = harnessChoice.getAttribute('data-cg-harness-choice') || '';
    cgCloseHarnessPicker();
    var hSelHidden = $('cg-harness-sel');
    if (hSelHidden) hSelHidden.value = nextHarnessChoice;
    cgApplyHarnessChoice(nextHarnessChoice);
    var triggerBtn = $('cg-harness-trigger');
    if (triggerBtn) triggerBtn.focus();
    return;
  }
  if (target.closest('[data-cg-back-preview]')) {
    ev.preventDefault();
    if (cgState.previewReturn) cgState.previewReturn();
    return;
  }
  if (target.closest('[data-acp-close]')) { ev.preventDefault(); acpClose(); return; }
  if (target.closest('[data-acp-retry]')) { ev.preventDefault(); acpChatUi.phase = 'transfer'; acpRenderTransfer(); acpPreviewContext(); return; }
  if (target.closest('[data-acp-start-transfer]')) { ev.preventDefault(); acpConnectChat(true); return; }
  if (target.closest('[data-acp-start-empty]')) { ev.preventDefault(); acpConnectChat(false); return; }
  var perm = target.closest('[data-acp-permission]');
  if (perm) {
    ev.preventDefault();
    acpPost('chat/permission', {permissionId: num(perm.getAttribute('data-acp-permission')), optionId: perm.getAttribute('data-acp-option') || ''}, 10000).then(function() { cgRefreshDetail(); });
    return;
  }
  if (target.closest('#cg-new-chat')) { cgNewChat(); return; }
  if (target.closest('#cg-toggle-side')) {
    cgState.sidebarCollapsed = !cgState.sidebarCollapsed;
    var root = $('chat-workspace-root'); if (root) root.classList.toggle('sidebar-collapsed', cgState.sidebarCollapsed);
    cgSyncChromeButtons(); return;
  }
  if (target.closest('#cg-toggle-right')) {
    cgState.rightPaneTouched = true; cgState.rightCollapsed = !cgState.rightCollapsed;
    var rootR = $('chat-workspace-root'); if (rootR) rootR.classList.toggle('right-collapsed', cgState.rightCollapsed);
    cgSyncChromeButtons(); return;
  }
  if (target.closest('#cg-close-right')) {
    cgState.rightPaneTouched = true; cgState.rightCollapsed = true;
    var rootC = $('chat-workspace-root'); if (rootC) rootC.classList.add('right-collapsed');
    cgSyncChromeButtons(); return;
  }
  var rtabEl = target.closest('[data-cg-rtab]');
  if (rtabEl) {
    cgState.rightTab = rtabEl.getAttribute('data-cg-rtab') || 'sources';
    cgState.rightPaneTouched = true; cgState.rightCollapsed = false;
    var rootT = $('chat-workspace-root'); if (rootT) rootT.classList.remove('right-collapsed');
    cgRenderRightTabs(); return;
  }
  if (target.closest('#cg-src-refresh')) { cgState.sourcePage = 1; cgRefreshSources(true); return; }
  if (target.closest('#cg-src-filter-toggle')) {
    if (typeof cgSetSourceFiltersCollapsed === 'function' && typeof cgSourceFiltersCollapsed === 'function') {
      cgSetSourceFiltersCollapsed(!cgSourceFiltersCollapsed());
    }
    return;
  }
  if (target.closest('#cg-src-filter-clear')) {
    cgState.sourceClient = '';
    cgState.sourceProjectOnly = false;
    cgState.sourceMatchesOnly = false;
    cgState.sourcePage = 1;
    var projCb = $('cg-src-proj'), matchCb = $('cg-src-match');
    if (projCb) projCb.checked = false;
    if (matchCb) matchCb.checked = false;
    cgRefreshSources(false);
    if (typeof window.ciRenderIndexBar === 'function') window.ciRenderIndexBar();
    return;
  }
  var chatPageBtn = target.closest('[data-cg-chat-page]');
  if (chatPageBtn) { cgState.chatPage = Math.max(1, num(chatPageBtn.getAttribute('data-cg-chat-page'))); cgRefreshList(false); return; }
  var srcPageBtn = target.closest('[data-cg-src-page]');
  if (srcPageBtn) { cgState.sourcePage = Math.max(1, num(srcPageBtn.getAttribute('data-cg-src-page'))); cgRefreshSources(false); return; }
  var clientBtn = target.closest('#cg-history-clients [data-client-filter], #cg-source-clients [data-client-filter]');
  if (clientBtn) {
    var family = clientBtn.getAttribute('data-client-filter');
    if (clientBtn.closest('#cg-history-clients')) {
      cgState.historyClient = family; cgState.chatPage = 1; cgRefreshList(false);
      if (!cgState.chatId && !cgState.sending && family && typeof cgHarnessForFamily === 'function') {
        var mappedHarness = cgHarnessForFamily(family);
        if (mappedHarness && mappedHarness !== cgState.harness) {
          cgState.harness = mappedHarness; cgState.model = ''; cgState.effort = ''; cgState.permissionMode = 'default';
          cgLoadModels(mappedHarness); cgRenderSelectors(); cgRenderHeader();
        }
      }
    }
    else { cgState.sourceClient = family; cgState.sourcePage = 1; cgRefreshSources(false); }
    return;
  }
  var attachBtn = target.closest('[data-cg-attach-src]');
  if (attachBtn) { cgAttachSource(attachBtn.getAttribute('data-cg-attach-src')); return; }
  var detachBtn = target.closest('[data-cg-detach-src]');
  if (detachBtn) { ev.stopPropagation(); cgAttachSource(detachBtn.getAttribute('data-cg-detach-src')); return; }
  if (target.id === 'cg-clear-ctx') {
    cgState.attachments = [];
    cgState.expandedContextKeys = Object.create(null);
    cgRenderAttachBar();
    cgRenderSources();
    return;
  }
  var openCtxModalBtn = target.closest('[data-cg-open-ctx-modal]');
  if (openCtxModalBtn && typeof cgOpenMessageContextModal === 'function') {
    ev.stopPropagation();
    cgOpenMessageContextModal(openCtxModalBtn.getAttribute('data-cg-open-ctx-modal'));
    return;
  }
  var copyHandoffBtn = target.closest('[data-cg-copy-handoff]');
  if (copyHandoffBtn) {
    ev.stopPropagation();
    var hMid = copyHandoffBtn.getAttribute('data-cg-copy-handoff');
    var hMsg = ((cgState.detail && cgState.detail.messages) || []).find(function(x) { return String(x.id) === String(hMid); });
    if (hMsg && hMsg.meta && hMsg.meta.handoffPayload) {
      copyText(hMsg.meta.handoffPayload, acpText('交接上下文原文', 'Handoff context'));
    }
    return;
  }
  var parentPreview = target.closest('[data-cg-assign-preview], [data-cg-task-preview]');
  if (parentPreview) {
    cgOpenSourcePreviewModal(parentPreview.getAttribute('data-cg-assign-preview') || parentPreview.getAttribute('data-cg-task-preview'), true);
    return;
  }
  var prevSrcBtn = target.closest('[data-cg-preview-src]');
  if (prevSrcBtn) {
    ev.stopPropagation();
    cgOpenSourcePreviewModal(prevSrcBtn.getAttribute('data-cg-preview-src'), false, state.view === 'tasks' ? state.selectedTaskId : 0);
    return;
  }
  var cmpSrcBtn = target.closest('[data-cg-compress-src]');
  if (cmpSrcBtn && typeof openCardCompressModal === 'function') {
    ev.stopPropagation();
    var sk = cmpSrcBtn.getAttribute('data-cg-compress-src');
    var kind = cmpSrcBtn.getAttribute('data-cg-compress-kind') || 'handoff';
    var srcObj = (cgState.sources || []).find(function(x) { return x.key === sk; }) || {key: sk, title: sk};
    openCardCompressModal(srcObj, kind);
    return;
  }
  var copyCompBtn = target.closest('[data-cg-copy-comp]');
  if (copyCompBtn) {
    ev.stopPropagation();
    var csk = copyCompBtn.getAttribute('data-cg-copy-comp');
    var csrc = (cgState.sources || []).find(function(x) { return x.key === csk; });
    if (csrc && csrc.compressed && csrc.compressed.compressedText) {
      copyText(csrc.compressed.compressedText, acpText('已绑定压缩上下文', 'Compressed context'));
    }
    return;
  }
  var viewCompBtn = target.closest('[data-cg-view-comp]');
  if (viewCompBtn && typeof openModal === 'function') {
    ev.stopPropagation();
    var vsk = viewCompBtn.getAttribute('data-cg-view-comp');
    var vsrc = (cgState.sources || []).find(function(x) { return x.key === vsk; });
    if (vsrc && vsrc.compressed && vsrc.compressed.compressedText) {
      openModal(acpText('已绑定压缩上下文', 'Bound Compressed Context') + ' · ' + (vsrc.title || vsk),
        '<pre style="white-space:pre-wrap;word-break:break-word;max-height:60vh;overflow:auto;font-size:12.5px;line-height:1.6">' + esc(vsrc.compressed.compressedText) + '</pre>',
        function() { copyText(vsrc.compressed.compressedText, acpText('已绑定压缩上下文', 'Compressed context')); return true; },
        acpText('复制内容', 'Copy'));
    }
    return;
  }
  var toggleCtxBlock = target.closest('[data-cg-toggle-ctx-block]');
  if (toggleCtxBlock) {
    cgToggleComposerContextBlock(toggleCtxBlock.getAttribute('data-cg-toggle-ctx-block'));
    return;
  }
  var attachModalBtn = target.closest('[data-cg-attach-modal]');
  if (attachModalBtn) {
    var mkey = attachModalBtn.getAttribute('data-cg-attach-modal');
    var pendingTask = num(attachModalBtn.getAttribute('data-cg-attach-task'));
    var source = cgState.previewSource && cgState.previewSource.key === mkey ? cgState.previewSource : null;
    if (pendingTask) cgOpenTaskDraft(pendingTask, source || {key: mkey, title: attachModalBtn.getAttribute('data-cg-attach-title') || mkey, harness: attachModalBtn.getAttribute('data-cg-attach-harness') || ''});
    else {
      if (!cgState.attachments.some(function(a) { return a.key === mkey; })) cgAttachSource(mkey, source);
      acpClose();
      if (typeof switchView === 'function' && state.view !== 'chat') switchView('chat');
    }
    return;
  }
  var taskCtxBtn = target.closest('[data-cg-task-ctx]');
  if (taskCtxBtn) {
    ev.preventDefault();
    ev.stopPropagation();
    cgOpenTaskContextModal(num(taskCtxBtn.getAttribute('data-cg-task-ctx')));
    return;
  }
  var assignTaskBtn = target.closest('[data-cg-assign-task]');
  if (assignTaskBtn) {
    ev.preventDefault();
    ev.stopPropagation();
    var assignId = num(assignTaskBtn.getAttribute('data-cg-assign-task'));
    var nestedInContext = !!assignTaskBtn.closest('.cg-context-shell');
    if (nestedInContext && typeof uiModalPush === 'function') {
      uiModalPush(acpText('任务上下文', 'Task context'), function() {
        cgOpenTaskContextModal(assignId, {preserveNav: true});
      });
    }
    cgOpenAssignHandoffModal(assignId, {preserveNav: nestedInContext});
    return;
  }
  var handoffTaskBtn = target.closest('[data-cg-handoff-task]');
  if (handoffTaskBtn) {
    ev.preventDefault();
    cgOpenTaskDraft(num(handoffTaskBtn.getAttribute('data-cg-handoff-task')));
    return;
  }
  var openChatBtn = target.closest('[data-cg-open-chat]');
  if (openChatBtn) {
    acpClose();
    cgOpenSessionInView(num(openChatBtn.getAttribute('data-cg-open-chat')), openChatBtn.getAttribute('data-cg-open-harness') || '', num(openChatBtn.getAttribute('data-cg-open-task')));
    return;
  }
  if (target.closest('#cg-bypass-toggle')) {
    var nextBy = cgIsBypass(cgState.permissionMode, cgState.harness) ? 'default' : cgBypassModeFor(cgState.harness);
    cgState.permissionMode = nextBy;
    cgRenderSelectors();
    if (cgState.chatId) {
      acpPost('chat/update', {chatId: cgState.chatId, permissionMode: nextBy}, 10000).then(function(res) {
        if (res.ok && res.body && res.body.chat) {
          cgState.detail = res.body.chat;
          cgRenderHeader();
          cgRenderSelectors();
        }
        logOp(cgIsBypass(nextBy, cgState.harness) ? acpText('已开启 Bypass 自动放行（无需反复点击确认）', 'Bypass auto-approve enabled') : acpText('已切回默认权限模式', 'Switched back to default permission mode'));
      });
    } else {
      logOp(cgIsBypass(nextBy, cgState.harness) ? acpText('已预设 Bypass 自动放行模式', 'Bypass mode pre-selected') : acpText('已切回默认权限模式', 'Default permission mode selected'));
    }
    return;
  }
  if (target.closest('#cg-live-stop') || target.closest('#cg-send-btn')) { cgSendOrStop(); return; }
  if (target.closest('[data-cg-cancel-boot]')) {
    if (cgState.chatId) {
      acpPost('chat/cancel', {chatId: cgState.chatId}, 10000).then(function() { cgRefreshDetail(); });
    }
    return;
  }
  if (target.closest('[data-cg-show-errlog]')) { cgShowErrorLogModal(); return; }
  if (target.closest('#cg-file-btn')) { var fi = $('cg-file-input'); if (fi) fi.click(); return; }
  var rmFile = target.closest('[data-cg-rmfile]');
  if (rmFile) {
    var items = cgStateInitFiles(), ri = num(rmFile.getAttribute('data-cg-rmfile'));
    if (items[ri]) { if (items[ri].previewUrl) URL.revokeObjectURL(items[ri].previewUrl); items.splice(ri, 1); cgRenderFileBar(); }
    return;
  }
  if (target.closest('[data-cg-retry-last]')) {
    if (cgState.lastSentChatId === cgState.chatId && (cgState.lastSentText || cgState.lastSentAttachments.length)) {
      cgSendOrStop(cgState.lastSentText, cgState.lastSentAttachments);
    }
    return;
  }
  if (target.id === 'cg-btn-diff') { cgToggleDiff(); return; }
  if (target.closest('#cg-diff-refresh')) { cgLoadDiff(); return; }
  if (target.id === 'cg-diff-ask') {
    var inp = $('cg-input');
    if (inp && cgState.diffData) {
      var files = (cgState.diffData.files || []).slice(0, 12).join('\n');
      inp.value = (inp.value ? inp.value + '\n\n' : '') + acpText('请检查以下工作区改动：\n', 'Please review these workspace changes:\n') + files;
      inp.focus();
    }
    return;
  }
  if (target.closest('[data-cg-connect-dismiss]')) {
    cgState.connectPromptDismissed[num(cgState.chatId)] = true;
    cgRenderConnectPrompt();
    return;
  }
  var cliLoginBtn = target.closest('[data-cg-cli-login]');
  if (cliLoginBtn) {
    var lHarness = cliLoginBtn.getAttribute('data-cg-cli-login') || cgState.harness || '';
    acpPost('harnesses/login', {harness: lHarness, cwd: cgState.cwd || ''}, 15000).then(function(res) {
      if (res.ok && res.body && res.body.ok) logOp(res.body.message || acpText('已拉起登录终端', 'Login terminal launched'));
      else logOp((res.body && res.body.error) || acpText('自动发起登录失败', 'Failed to launch login terminal'), true);
    });
    return;
  }
  var cliInstallBtn = target.closest('[data-cg-cli-install]');
  if (cliInstallBtn) {
    cgCliInstall(cliInstallBtn.getAttribute('data-cg-cli-install') || cgState.harness || '');
    return;
  }
  if (target.closest('[data-cg-reconnect]')) {
    cgReconnectSession(cgState.chatId, false);
    return;
  }
  if (target.id === 'cg-btn-fork') { cgOpenForkModal(); return; }
  if (target.id === 'cg-btn-inject') { cgOpenTaskInjectModal(); return; }
  if (target.id === 'cg-btn-term') {
    if (!cgState.chatId) { logOp(acpText('请先选择或创建对话', 'Select a chat first'), true); return; }
    acpPost('chat/open-terminal', {chatId: cgState.chatId}, 10000).then(function(res) {
      if (res.ok && res.body && res.body.ok) logOp(res.body.message || acpText('已在独立终端打开', 'Opened in terminal'));
      else logOp((res.body && res.body.error) || 'Failed to open terminal', true);
    });
    return;
  }
  if (target.id === 'cg-btn-copy' || target.closest('[data-cg-copy-chat]')) {
    var msgs = (cgState.detail && cgState.detail.messages) || [];
    if (!msgs.length) return;
    copyText(msgs.map(function(m) { return '### ' + m.role + '\n' + (m.content || ''); }).join('\n\n'), acpText('对话记录', 'Chat transcript'));
    cgFlashCopied(target.closest('[data-cg-copy-chat]') || target);
    return;
  }
  var copySrcBtn = target.closest('[data-cg-copy-src]');
  if (copySrcBtn) {
    ev.stopPropagation();
    cgCopySourceContext(copySrcBtn.getAttribute('data-cg-copy-src'), copySrcBtn);
    return;
  }
  var copyHandoffTextBtn = target.closest('[data-cg-copy-handoff-text]');
  if (copyHandoffTextBtn) {
    var idxH = num(copyHandoffTextBtn.getAttribute('data-cg-copy-handoff-text'));
    var hList = [];
    ((cgState.detail && cgState.detail.messages) || []).forEach(function(m) {
      var mm = m.meta || {};
      if (mm.contextTransfer) hList.push(m.content || '');
      (mm.handoffAttachments || []).forEach(function() { hList.push(mm.handoffPayload || ''); });
    });
    if (hList[idxH]) {
      copyText(hList[idxH], acpText('交接上下文', 'Handoff context'));
      cgFlashCopied(copyHandoffTextBtn);
    }
    return;
  }
  if (target.closest && target.closest('#cg-scroll-bottom')) {
    cgJumpToBottom();
    return;
  }
  var delBtn = target.closest('[data-cg-del]');
  if (delBtn) {
    ev.stopPropagation();
    var did = num(delBtn.getAttribute('data-cg-del'));
    acpPost('chat/close', {chatId: did}, 10000).then(function() {
      if (num(cgState.chatId) === did) cgNewChat();
      cgRefreshList(true);
    });
    return;
  }
  var sessEl = target.closest('[data-cg-sess]');
  if (sessEl) {
    cgSelectSession(num(sessEl.getAttribute('data-cg-sess')));
    return;
  }
  var starterEl = target.closest('[data-cg-starter]');
  if (starterEl) {
    var inp2 = $('cg-input');
    if (inp2) { inp2.value = starterEl.getAttribute('data-cg-starter') || ''; inp2.focus(); cgSyncSendBtnState(); }
    return;
  }
  var copyCode = target.closest('[data-cg-copy-code]');
  if (copyCode) {
    var pre = copyCode.closest('.cg-code-wrap').querySelector('pre');
    if (pre) copyText(pre.textContent || '', acpText('代码', 'Code'));
    return;
  }
  var copyMsg = target.closest('[data-cg-copy-msg]');
  if (copyMsg) {
    var mid = copyMsg.getAttribute('data-cg-copy-msg');
    var found = ((cgState.detail && cgState.detail.messages) || []).find(function(x) { return String(x.id) === String(mid); });
    if (found) {
      copyText(found.content || '', acpText('消息', 'Message'));
      cgFlashCopied(copyMsg);
    }
    return;
  }
  var fillInputBtn = target.closest('[data-cg-fill-input]');
  if (fillInputBtn) {
    var fMid = fillInputBtn.getAttribute('data-cg-fill-input');
    var fFound = ((cgState.detail && cgState.detail.messages) || []).find(function(x) { return String(x.id) === String(fMid); });
    var inpFill = $('cg-input');
    if (fFound && inpFill) {
      var val = String(fFound.content || '');
      inpFill.value = inpFill.value.trim() ? (inpFill.value.replace(/\s+$/, '') + '\n\n' + val) : val;
      inpFill.style.height = 'auto';
      inpFill.style.height = Math.min(200, Math.max(46, inpFill.scrollHeight)) + 'px';
      inpFill.focus();
      cgSyncSendBtnState();
      cgFlashCopied(fillInputBtn);
    }
    return;
  }
  var editMsgBtn = target.closest('[data-cg-edit-msg]');
  if (editMsgBtn) {
    cgState.editingMsgId = String(editMsgBtn.getAttribute('data-cg-edit-msg') || '');
    cgRenderThread();
    var ta = document.querySelector('[data-cg-edit-ta="' + cgState.editingMsgId + '"]');
    if (ta) { ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length); }
    return;
  }
  if (target.closest('[data-cg-edit-cancel]')) {
    cgState.editingMsgId = '';
    cgRenderThread();
    return;
  }
  var editSubmitBtn = target.closest('[data-cg-edit-submit]');
  if (editSubmitBtn) {
    var eMid = editSubmitBtn.getAttribute('data-cg-edit-submit');
    var eTa = document.querySelector('[data-cg-edit-ta="' + eMid + '"]');
    cgRollbackAndResend(eMid, eTa ? eTa.value : '');
    return;
  }
  var resendBtn = target.closest('[data-cg-resend-msg]');
  if (resendBtn) {
    cgRollbackAndResend(resendBtn.getAttribute('data-cg-resend-msg'));
    return;
  }
  var regenBtn = target.closest('[data-cg-regen-msg]');
  if (regenBtn) {
    var prevUid = cgFindPrecedingUserMsgId(regenBtn.getAttribute('data-cg-regen-msg'));
    if (prevUid) cgRollbackAndResend(prevUid);
    else logOp(acpText('未找到对应的前序用户消息', 'No preceding user message found'), true);
    return;
  }
}, true);

document.addEventListener('change', function(ev) {
  var target = ev.target;
  if (!target || !target.matches) return;
  if (target.id === 'cg-file-input') {
    cgAddFiles(target.files);
    target.value = '';
    return;
  }
  if (target.id === 'cg-project-sel') {
    cgChangeProjectBinding(target.value || '');
    return;
  }
  if (target.matches('[data-acp-source]')) {
    acpChatUi.selectedSource = target.value || 'auto';
    acpPreviewContext();
    return;
  }
  if (target.id === 'cg-src-match') {
    cgState.sourceMatchesOnly = target.checked;
    cgState.sourcePage = 1;
    cgRefreshSources(false);
    return;
  }
  if (target.id === 'cg-src-proj') {
    if (typeof gpIsLocked === 'function' && gpIsLocked()) { target.checked = true; return; }
    cgState.sourceProjectOnly = !!target.checked;
    cgState.sourcePage = 1;
    cgRefreshSources(false);
    return;
  }
  if (target.id === 'cg-harness-sel') {
    var nextHarness = target.value;
    var curHarness = (cgState.detail && cgState.detail.harness) || cgState.harness;
    if (cgState.chatId) {
      target.value = curHarness;
      if (nextHarness && nextHarness !== curHarness) {
        cgOpenSwitchHarnessModal(nextHarness);
      }
      return;
    }
    cgState.harness = nextHarness;
    cgState.model = '';
    cgState.effort = '';
    cgState.permissionMode = 'default';
    cgLoadModels(cgState.harness);
    cgRenderSelectors();
    cgRenderHeader();
    return;
  }
  if (target.id === 'cg-model-sel' || target.id === 'cg-perm-sel' || target.id === 'cg-effort-sel' || target.id === 'cg-cwd-sel') {
    if (target.id === 'cg-cwd-sel' && String(target.value || '').indexOf('project:') === 0) {
      cgChangeProjectBinding(String(target.value).slice(8));
      return;
    }
    if (target.id === 'cg-perm-sel') {
      var prevPerm = cgState.permissionMode || 'default';
      var nextPerm = target.value;
      if (cgIsBypass(nextPerm, cgState.harness) && prevPerm !== nextPerm) {
        openModal(
          acpText('确认开启高危权限模式', 'Confirm high-risk permission mode'),
          '<div class="notice">' + esc(acpText('所选模式（' + nextPerm + '）将跳过部分或全部沙箱/审批保护，CLI 可直接执行文件修改与终端命令。确认继续？', 'Mode "' + nextPerm + '" bypasses approval/sandbox protections. Continue?')) + '</div>',
          function() {
            cgState.permissionMode = nextPerm;
            target.value = nextPerm;
            cgRenderSelectors();
            if (cgState.chatId) {
              acpPost('chat/update', {chatId: cgState.chatId, permissionMode: nextPerm}, 10000).then(function() { cgRefreshDetail(); });
            }
          },
          acpText('确认启用', 'Enable')
        );
        target.value = prevPerm;
        return;
      }
      cgState.permissionMode = nextPerm;
      cgRenderSelectors();
    }
    if (target.id === 'cg-model-sel') {
      cgState.model = target.value;
      var mSpec = (typeof cgChatHarnesses === 'function' ? cgChatHarnesses().find(function(x) { return x.id === cgState.harness; }) : null) || {};
      var effM = cgState.model || mSpec.effectiveModel || mSpec.configuredModel || '';
      var mPol = typeof cgModelEffortPolicy === 'function' ? cgModelEffortPolicy(cgState.harness, effM, cgState.modelsByHarness[cgState.harness] || []) : null;
      if (mPol && (!mPol.supported || (mPol.efforts && cgState.effort && !mPol.efforts.some(function(x) { return (typeof x === 'string' ? x : x.id) === cgState.effort; })))) {
        cgState.effort = '';
      }
      cgRenderSelectors();
    }
    if (target.id === 'cg-effort-sel') cgState.effort = target.value;
    if (target.id === 'cg-cwd-sel') {
      if (typeof gpIsLocked === 'function' && gpIsLocked()) { cgRenderSelectors(); return; }
      cgState.cwd = target.value;
      if (cgState.projectKey) cgState.projectKey = '';
    }
    if (cgState.chatId) {
      var payload = {
        chatId: cgState.chatId,
        model: cgState.model,
        permissionMode: cgState.permissionMode,
        effort: cgState.effort,
        cwd: cgState.cwd
      };
      if (target.id === 'cg-cwd-sel') payload.projectKey = '';
      acpPost('chat/update', payload, 10000).then(function(res) {
        if (res.ok && res.body && res.body.chat) {
          cgState.detail = res.body.chat;
          cgState.projectKey = res.body.chat.projectKey || '';
          cgState.cwd = res.body.chat.cwd || cgState.cwd;
          cgRenderSelectors();
          cgRenderHeader();
        }
      });
    }
  }
}, true);

document.addEventListener('input', function(ev) {
  var target = ev.target;
  if (!target) return;
  if (target.id === 'acp-transfer-instruction') {
    acpChatUi.instruction = target.value;
    acpSchedulePreview();
  }
  if (target.id === 'cg-src-q') {
    cgState.sourceSearch = target.value.trim();
    cgState.sourcePage = 1;
    clearTimeout(cgState.sourceTimer);
    cgState.sourceTimer = setTimeout(function() { cgRefreshSources(false); }, 120);
  }
  if (target.id === 'cg-sess-search') {
    cgState.search = target.value || '';
    cgState.chatPage = 1;
    clearTimeout(cgState.chatTimer);
    cgState.chatTimer = setTimeout(function() { cgRefreshList(false); }, 120);
  }
  if (target.id === 'cg-input') {
    target.style.height = 'auto';
    target.style.height = Math.min(200, Math.max(46, target.scrollHeight)) + 'px';
    cgSyncSendBtnState();
  }
}, true);

// 回到底部：低配档或长距离一律瞬时跳转（平滑滚动要逐帧布局整段长对话，低配机明显卡顿）；
// .cg-msg 开了 content-visibility:auto，首跳后视口内消息才按真实高度布局、scrollHeight 会变，所以后续几帧补跳到真正的底部。
var cgScrollBtnRaf = 0;
function cgSyncScrollBtn(forceHide) {
  var btn = $('cg-scroll-bottom'), w = $('cg-thread-wrap');
  if (!btn || !w) return;
  var viewingHist = !!(window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory());
  var show = !forceHide && (viewingHist || (w.scrollHeight - w.scrollTop - w.clientHeight > 140));
  if (btn.hidden === show) btn.hidden = !show; // 状态不变就不写 DOM，避免滚动中反复触发样式计算
}
function cgJumpToBottom() {
  if (typeof cgState !== 'undefined' && cgState) {
    cgState.userScrolledUp = false;
    cgState.qnavHoldUntil = 0;
  }
  if (window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory()) {
    cgSyncScrollBtn(true);
    window.cgQNav.jumpToLatest();
    return;
  }
  var wrap = $('cg-thread-wrap');
  if (!wrap) return;
  var perf = document.documentElement.dataset.perf || 'full';
  var dist = wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight;
  cgSyncScrollBtn(true);
  if (perf === 'full' && dist < wrap.clientHeight * 1.5 && wrap.scrollTo) {
    wrap.scrollTo({top: wrap.scrollHeight, behavior: 'smooth'});
    return;
  }
  wrap.scrollTop = wrap.scrollHeight;
  var tries = 0;
  (function settle() {
    requestAnimationFrame(function() {
      if ((typeof cgState !== 'undefined' && cgState && cgState.userScrolledUp) || (window.cgQNav && window.cgQNav.isJumping && window.cgQNav.isJumping())) return;
      if (wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight > 2 && tries++ < 3) { wrap.scrollTop = wrap.scrollHeight; settle(); }
    });
  })();
}

document.addEventListener('scroll', function(ev) {
  if (ev.target && ev.target.id === 'cg-thread-wrap') {
    var w = ev.target;
    if (typeof cgState !== 'undefined' && cgState && !(window.cgQNav && window.cgQNav.isJumping && window.cgQNav.isJumping())) {
      var dist = w.scrollHeight - w.scrollTop - w.clientHeight;
      if (dist > 60) cgState.userScrolledUp = true;
      else if (dist < 36) cgState.userScrolledUp = false;
    }
    if (!cgScrollBtnRaf) cgScrollBtnRaf = requestAnimationFrame(function() {
      cgScrollBtnRaf = 0;
      cgSyncScrollBtn(false);
      if (window.cgQNav && window.cgQNav.syncActive) window.cgQNav.syncActive();
    });
  }
  var tb = ev.target;
  if (tb && tb.classList && tb.classList.contains('cg-activity-body')) {
    var fd = tb.closest('details.cg-activity-fold'), host = fd && fd.closest('.cg-msg');
    if (host) {
      var key = host.getAttribute('data-msg-id') + ':' + Array.prototype.indexOf.call(host.querySelectorAll('details'), fd);
      cgState.activityPin = cgState.activityPin || {};
      cgState.activityPin[key] = (tb.scrollHeight - tb.scrollTop - tb.clientHeight < 40);
    }
  }
}, {capture: true, passive: true});

document.addEventListener('keydown', function(ev) {
  if (ev.target && ev.target.id === 'cg-harness-trigger' && ev.key === 'ArrowDown') {
    ev.preventDefault();
    cgToggleHarnessPicker(true);
    return;
  }
  if (ev.key === 'Escape' && $('cg-harness-menu') && !$('cg-harness-menu').hidden) {
    ev.preventDefault();
    cgCloseHarnessPicker();
    var hpTrigger = $('cg-harness-trigger');
    if (hpTrigger) hpTrigger.focus();
    return;
  }
  if (ev.target && ev.target.matches && ev.target.matches('[data-cg-edit-ta]')) {
    if (ev.key === 'Enter' && (ev.ctrlKey || ev.metaKey) && !ev.isComposing) {
      ev.preventDefault();
      cgRollbackAndResend(ev.target.getAttribute('data-cg-edit-ta'), ev.target.value);
      return;
    }
    if (ev.key === 'Escape') {
      ev.preventDefault();
      cgState.editingMsgId = '';
      cgRenderThread();
      return;
    }
  }
  if (ev.target && ev.target.id === 'cg-input' && ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing && ev.keyCode !== 229) {
    ev.preventDefault();
    cgSendOrStop();
  }
  if (ev.key === 'Escape' && cgState.previewReturn) cgState.previewReturn();
  else if (ev.key === 'Escape' && acpChatUi.phase === 'transfer') acpClose();
}, true);

document.addEventListener('toggle', function(ev) {
  var d = ev.target;
  if (d && d.matches && d.matches('details[data-wb-sec]')) {
    wbSectionState[d.getAttribute('data-wb-sec')] = !!d.open;
  }
  // 展开"后台活动"时定位到最新的思考/工具条目
  if (d && d.matches && d.matches('details.cg-activity-fold')) {
    var host = d.closest('.cg-msg'), key = '';
    if (host) key = host.getAttribute('data-msg-id') + ':' + Array.prototype.indexOf.call(host.querySelectorAll('details'), d);
    cgState.activityPin = cgState.activityPin || {};
    if (d.open) {
      if (key) cgState.activityPin[key] = true;
      var body = d.querySelector('.cg-activity-body');
      if (body) body.scrollTop = body.scrollHeight;
    } else if (key) {
      delete cgState.activityPin[key];
    }
  }
}, true);

document.addEventListener('paste', function(ev) {
  var t = ev.target;
  if (t && (t.id === 'cg-input' || (t.closest && t.closest('.cg-composer')))) {
    var files = (ev.clipboardData && ev.clipboardData.files) || [];
    if (files.length) { ev.preventDefault(); cgAddFiles(files); }
  }
}, true);

document.addEventListener('dragover', function(ev) {
  if (ev.target && ev.target.closest && ev.target.closest('.cg-composer')) ev.preventDefault();
}, true);

document.addEventListener('drop', function(ev) {
  if (ev.target && ev.target.closest && ev.target.closest('.cg-composer')) {
    ev.preventDefault();
    var files = (ev.dataTransfer && ev.dataTransfer.files) || [];
    if (files.length) cgAddFiles(files);
  }
}, true);

document.addEventListener('visibilitychange', function() {
  if (!document.hidden && cgState.mounted) { if (cgState.chatId) cgRefreshDetail(); else cgSchedulePoll(); }
});

window.addEventListener('online', function() {
  if (cgState.mounted && cgState.chatId) { cgRefreshDetail(); cgRefreshList(false); }
});
