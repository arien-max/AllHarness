/* Run Inspector & Direct CLI/IDE Dispatch for AllHarness Cockpit */
var riState = {
  runId: null,
  run: null,
  harnessSpec: null,
  task: null,
  ideLaunch: null,
  tab: 'log',
  logText: '',
  logOffset: 0,
  logSize: 0,
  eof: false,
  follow: true,
  search: '',
  timer: 0,
  bound: false
};

function riEnsureStyles() {
  if ($('ri-styles')) return;
  var style = document.createElement('style');
  style.id = 'ri-styles';
  style.textContent = [
    '.modal.run-detail-modal{width:min(1240px,95vw);height:min(88vh,880px);max-height:90vh;display:flex;flex-direction:column;padding:0;overflow:hidden;min-width:0}',
    '.rd-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:14px 18px;border-bottom:1px solid var(--line);flex-wrap:wrap}.rd-actions{display:flex;align-items:center;justify-content:flex-end;gap:6px;flex-wrap:wrap;min-width:0}',
    '.rd-title-wrap{display:flex;align-items:center;gap:10px;min-width:240px;flex:1;flex-wrap:wrap}',
    '.rd-title{font-size:15.5px;font-weight:750;letter-spacing:-.01em}',
    '.rd-live-dot{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--ok);box-shadow:0 0 8px var(--ok);animation:riPulse 1.3s ease-in-out infinite}',
    '@keyframes riPulse{0%,100%{opacity:1;transform:scale(1)}50%{opacity:.45;transform:scale(.82)}}',
    '.rd-meta-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:8px;padding:10px 18px;border-bottom:1px solid var(--line);background:rgba(125,145,180,.05)}',
    '.rd-kv{display:flex;flex-direction:column;gap:2px;min-width:0}',
    '.rd-kv .k{font:700 10px/1.2 var(--mono);color:var(--dim);text-transform:uppercase;letter-spacing:.05em}',
    '.rd-kv .v{font:12px/1.4 var(--mono);color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.rd-kv.wide{grid-column:1/-1}.rd-kv.wide .v{white-space:pre-wrap;overflow-wrap:anywhere;text-overflow:clip}',
    '.rd-banner{margin:10px 18px 0;padding:10px 14px;border-radius:12px;border:1px solid var(--line);background:rgba(56,189,248,.10);display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;font-size:12.5px}',
    '.rd-banner.warn{background:rgba(245,158,11,.12);border-color:rgba(245,158,11,.35)}',
    '.rd-banner.err{background:rgba(244,63,94,.12);border-color:rgba(244,63,94,.35)}',
    '.rd-tabs{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 18px;border-bottom:1px solid var(--line);flex-wrap:wrap}',
    '.rd-tab-btns{display:flex;align-items:center;gap:6px;flex-wrap:wrap}',
    '.rd-toolbar{display:flex;align-items:center;gap:8px;flex-wrap:wrap;flex:1;min-width:220px;justify-content:flex-end}',
    '.rd-search{flex:1 1 170px;width:auto;min-width:150px;max-width:280px;min-height:30px}',
    '.rd-body{flex:1;min-height:0;display:flex;flex-direction:column;overflow:hidden}',
    '.rd-inst-box{margin:12px 18px 0;padding:10px 14px;border-radius:12px;border:1px solid rgba(99,102,241,.35);background:rgba(99,102,241,.09)}',
    '.rd-inst-label{font:700 11px/1.2 var(--mono);color:var(--accent);margin-bottom:4px}',
    '.rd-inst-text{font:13px/1.5 var(--sans);color:var(--ink);white-space:pre-wrap;word-break:break-word}',
    '.rd-pre{flex:1;min-height:0;overflow:auto;overflow-x:hidden;margin:0;padding:14px 18px;font:12.5px/1.6 var(--mono);color:var(--ink-2);white-space:pre-wrap;overflow-wrap:anywhere;word-break:break-word}',
    '.rd-pre mark{background:var(--warn-soft);color:var(--warn);border-radius:3px;padding:0 2px}',
    '.hcell{display:flex;flex-direction:column;gap:4px;min-width:0}',
    '.hcell .hcard{width:100%;cursor:pointer}',
    '.hcard-quick{display:grid;grid-template-columns:1fr 1fr;gap:4px}',
    '.hcard-quick .btn{min-height:24px;padding:3px 5px;font-size:10.5px}',
    '.client-strip{cursor:pointer;transition:background .15s}',
    '.client-strip:hover{background:var(--item-hover)}',
    '.modal.task-context-modal{width:min(1240px,95vw);height:min(88vh,880px);max-height:90vh;display:flex;flex-direction:column;padding:0;overflow:hidden;min-width:0}',
    '.tc-head{display:flex;align-items:flex-start;justify-content:space-between;gap:12px;padding:14px 18px;border-bottom:1px solid var(--line);flex-wrap:wrap}.tc-actions-head{display:flex;align-items:center;justify-content:flex-end;gap:6px;flex-wrap:wrap;min-width:0}',
    '.tc-title-wrap{display:flex;align-items:center;gap:9px;min-width:240px;flex:1;flex-wrap:wrap}',
    '.tc-title{font-size:15.5px;font-weight:750;letter-spacing:-.01em}',
    '.tc-body{flex:1;min-height:0;display:grid;grid-template-columns:minmax(0,1.25fr) minmax(310px,.75fr);overflow:hidden}',
    '.tc-main{min-height:0;overflow:auto;padding:14px 18px;display:flex;flex-direction:column;gap:12px;border-right:1px solid var(--line)}',
    '.tc-side{min-height:0;overflow:auto;padding:14px 16px;display:flex;flex-direction:column;gap:12px;background:rgba(125,145,180,.045)}',
    '.tc-section{border:1px solid var(--glass-card-rim,var(--line));border-radius:14px;padding:12px 13px;background:var(--glass-card-bg,var(--item-bg));box-shadow:var(--glass-card-shadow,none)}',
    '.tc-section-title{font:750 11px/1.2 var(--mono);color:var(--dim);letter-spacing:.06em;text-transform:uppercase;margin-bottom:8px}',
    '.tc-kv-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:7px}',
    '.tc-kv{min-width:0}.tc-kv .k{font:700 10px/1.2 var(--mono);color:var(--dim);text-transform:uppercase}.tc-kv .v{font:12px/1.4 var(--mono);color:var(--ink);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
    '.tc-scope{margin:0;font:11.5px/1.5 var(--mono);color:var(--ink-2);white-space:pre-wrap;word-break:break-word;max-height:112px;overflow:auto}',
    '.tc-chat{display:flex;flex-direction:column;gap:8px;max-height:318px;overflow:auto;padding-right:3px}',
    '.tc-msg{padding:9px 10px;border-radius:12px;background:var(--surface-2);border:1px solid rgba(165,190,230,.10)}',
    '.tc-msg-meta{font:10.5px/1.35 var(--mono);color:var(--dim);margin-bottom:4px}',
    '.tc-msg-text{font:12.5px/1.5 var(--sans);color:var(--ink);white-space:pre-wrap;word-break:break-word}',
    '.tc-run{padding:9px 10px;border-radius:12px;background:var(--surface-2);border:1px solid rgba(165,190,230,.10);margin-top:8px}',
    '.tc-run-head{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font:11.5px/1.35 var(--mono)}',
    '.tc-log{margin:8px 0 0;max-height:128px;overflow:auto;padding:8px;border-radius:9px;background:var(--term-bg);color:var(--term-ink);font:10.8px/1.45 var(--mono);white-space:pre-wrap;word-break:break-word}',
    '.tc-field{display:flex;flex-direction:column;gap:5px;margin-bottom:10px}',
    '.tc-field label{font:700 11px/1.3 var(--sans);color:var(--dim)}',
    '.tc-textarea{width:100%;min-height:112px;resize:vertical;border-radius:12px;border:1px solid var(--line);background:var(--field-bg);color:var(--ink);padding:10px;font:12.5px/1.5 var(--sans);outline:none}',
    '.tc-textarea:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}',
    '.tc-actions{display:grid;grid-template-columns:1fr;gap:7px}',
    '.tc-actions .btn{width:100%;justify-content:center;text-align:center;white-space:nowrap}',
    '.tc-hint{font:11px/1.55 var(--sans);color:var(--dim);padding:9px 10px;border-radius:11px;background:var(--surface-2)}',
    '@media(max-width:900px){.tc-body{grid-template-columns:1fr}.tc-main{border-right:0;border-bottom:1px solid var(--line)}.modal.task-context-modal,.modal.run-detail-modal{width:calc(100vw - 16px);height:94vh}.rd-actions,.tc-actions-head{width:100%;justify-content:flex-start}.rd-toolbar{justify-content:flex-start}.rd-search{max-width:none}}'
  ].join('\n');
  document.head.appendChild(style);
}

function riText(zh, en) {
  return document.documentElement.lang.toLowerCase().startsWith('zh') ? zh : en;
}

function riStripAnsi(str) {
  return String(str || '').replace(/\x1b\[[0-9;?]*[ -/]*[@-~]/g, '').replace(/\r\n/g, '\n');
}

function riBuildCopyPackage(task, instruction) {
  var base = typeof contextPackage === 'function' ? contextPackage(task) : '';
  var inst = String(instruction || '').trim();
  if (!inst) return base;
  return base + '\n\n## Operator Instruction\n' + inst;
}

function riAutoSelectExecMode(harnessId, forceDefault) {
  if (!forceDefault && state.execModeManual) return;
  var items = (state.harnesses && state.harnesses.items) || [];
  var h = items.find(function(x) { return x.id === harnessId; });
  if (h && h.supportsExec && h.available) {
    state.execMode = 'exec';
  } else {
    state.execMode = 'handoff';
  }
}

function riConsoleToolbar(activeRun) {
  if (!activeRun) return '';
  var items = (state.harnesses && state.harnesses.items) || [];
  var h = items.find(function(x) { return x.id === activeRun.harness; });
  var isCli = h ? !!h.supportsExec : (activeRun.execMode === 'exec');
  var isIde = h ? (h.kind === 'ide') : false;
  var btns = '<button type="button" class="btn sm primary" data-open-run-detail="' + activeRun.id + '">' +
    riText('查看执行详情', 'Execution Details') + '</button>';
  if (isCli && state.role === 'operator') {
    btns += '<button type="button" class="btn sm" data-open-terminal-run="' + activeRun.id + '">' +
      riText('终端 / 登录', 'Terminal / Login') + '</button>';
  } else if (isIde && state.role === 'operator') {
    btns += '<button type="button" class="btn sm" data-open-ide-run="' + activeRun.id + '">' +
      riText('打开 IDE', 'Open IDE') + '</button>';
  }
  return '<div class="actions" style="gap:6px">' + btns + '</div>';
}

function riSilentClipboard(text) {
  if (!text) return;
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).catch(function() {});
    return;
  }
  try {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    document.execCommand('copy');
    ta.remove();
  } catch (e) {}
}

function riExtractInstruction(prompt) {
  var m = String(prompt || '').match(/## Operator Instruction\s*\n([\s\S]*)$/);
  return m ? m[1].trim() : '';
}

function riCopyByRun(text, label) {
  if (typeof copyText === 'function') {
    copyText(text, label);
  } else {
    riSilentClipboard(text);
  }
}

var tcState = {
  taskId: null,
  detail: null,
  harness: '',
  complete: false,
  instruction: '',
  cwd: '',
  model: '',
  busy: false,
  error: ''
};
var tcDrafts = Object.create(null);

function riHarnessSpecById(id) {
  var items = (state.harnesses && state.harnesses.items) || [];
  for (var i = 0; i < items.length; i++) {
    if (String(items[i].id || '') === String(id || '')) return items[i];
  }
  return null;
}

function riClipHead(text, maxChars) {
  text = String(text || '');
  maxChars = maxChars || 800;
  return text.length > maxChars ? text.slice(0, maxChars) + '\n...[truncated]' : text;
}

function riClipTail(text, maxChars) {
  text = String(text || '');
  maxChars = maxChars || 900;
  return text.length > maxChars ? '[truncated]...\n' + text.slice(-maxChars) : text;
}

function riIndent(text, prefix) {
  prefix = prefix || '  ';
  return String(text || '').split('\n').map(function(line) { return prefix + line; }).join('\n');
}

function riFetchTaskDetail(taskId) {
  return fetchJson('/_board/api/task?id=' + encodeURIComponent(taskId), {headers: headers()}, 8000).then(function(res) {
    if (res.ok && res.body) return res.body;
    throw new Error((res.body && res.body.error) || res.error || ('HTTP ' + res.status));
  });
}

function riCompletionInstruction(complete, instruction) {
  var stateLine = complete
    ? '[Handoff state: COMPLETE - verify and accept the existing implementation; do not redo completed work.]'
    : '[Handoff state: INCOMPLETE - continue from the current implementation and preserve existing work; do not restart from zero.]';
  instruction = String(instruction || '').trim();
  return stateLine + (instruction ? '\n\n' + instruction : '');
}

function riBuildConversationPackage(detail) {
  var task = (detail && detail.task) || {};
  var messages = (detail && detail.messages) || [];
  var lines = [
    '# Task #' + (task.id || '?') + ' collaboration conversation',
    'title: ' + (task.title || ''),
    'status: ' + (task.status || 'unknown'),
    ''
  ];
  if (!messages.length) {
    lines.push('(no collaboration messages yet)');
  } else {
    messages.slice(-160).forEach(function(m) {
      lines.push('[' + (m.at || '') + '] ' + (m.from || '?') + (m.to ? ' -> ' + m.to : '') + ':');
      lines.push(riClipHead(m.text || '', 4000));
      lines.push('');
    });
  }
  return lines.join('\n').trim();
}

function riBuildTaskContextPackage(detail, opts) {
  opts = opts || {};
  var task = (detail && detail.task) || {};
  var messages = (detail && detail.messages) || [];
  var runs = (detail && detail.runs) || [];
  var complete = !!opts.complete;
  var instruction = String(opts.instruction || '').trim();
  var scope = task.fullScope || task.scope || [];
  var client = task.client || {};
  var targetHarness = opts.harness || '';
  var targetSpec = riHarnessSpecById(targetHarness);
  var lines = [
    '# Multi-client task handoff: #' + (task.id || '?') + ' ' + (task.title || 'Untitled'),
    '',
    '## Handoff state',
    '- Completion: ' + (complete ? 'COMPLETE / verification handoff' : 'INCOMPLETE / continuation handoff'),
    '- Board status: `' + (task.status || 'unknown') + '` | mode `' + (task.mode || 'advisory') + '` | priority `P' + (task.priority || 5) + '`',
    '- Owner: `' + (task.agent || 'unknown') + '`' + (task.assignee ? ' | assignee `' + task.assignee + '`' : ''),
    '- Current harness: `' + (task.activeHarness || client.harness || 'unknown') + '`'
  ];
  if (targetHarness) lines.push('- Target harness: `' + ((targetSpec && targetSpec.label) || targetHarness) + '` (`' + targetHarness + '`)');
  lines.push(
    '- Project: `' + (task.project || boardProject()) + '`',
    '- Board API: `/_board/api/task?id=' + (task.id || '') + '`',
    '',
    '## Task metadata',
    '- Created: `' + (task.createdAt || '--') + '` | updated: `' + (task.updatedAt || '--') + '` | closed: `' + (task.closedAt || '--') + '`',
    '- Client: `' + (client.label || 'unknown') + '` | model `' + (client.model || 'unknown') + '`'
  );
  if (task.expireReason) lines.push('- Expire / handoff reason: ' + task.expireReason);
  if (task.note) lines.push('', '## Notes', String(task.note));
  lines.push('');
  lines.push('## Scope');
  if (scope.length) {
    scope.slice(0, 200).forEach(function(path) { lines.push('- `' + path + '`'); });
    if (scope.length > 200) lines.push('- ... (' + scope.length + ' total items)');
  } else {
    lines.push('- (no explicit scope)');
  }
  if (task.acceptance && task.acceptance.length) {
    lines.push('', '## Acceptance criteria');
    task.acceptance.forEach(function(item, idx) { lines.push((idx + 1) + '. ' + item); });
  }
  lines.push('', '## Collaboration conversation');
  if (!messages.length) {
    lines.push('- (no collaboration messages yet)');
  } else {
    messages.slice(-120).forEach(function(m) {
      lines.push('- [' + (m.at || '') + '] **' + (m.from || '?') + '**' + (m.to ? ' -> `' + m.to + '`' : '') + ':');
      lines.push(riIndent(riClipHead(m.text || '', 2500), '  '));
    });
  }
  if (runs.length) {
    lines.push('', '## Harness run chain');
    runs.slice(0, 6).forEach(function(r) {
      lines.push('- Run `#' + r.id + '` `' + (r.harness || '?') + '` `' + (r.execMode || '?') + '` status `' + (r.status || '?') + '` exit `' + (r.exitCode != null ? r.exitCode : '--') + '` model `' + (r.model || 'default') + '`');
      if (r.startedAt || r.finishedAt) lines.push('  time: `' + (r.startedAt || '--') + '` -> `' + (r.finishedAt || '--') + '`');
      if (r.cwd) lines.push('  cwd: `' + r.cwd + '`');
      if (r.cmdPreview) lines.push('  command: `' + riClipHead(r.cmdPreview, 360).replace(/\n/g, ' ') + '`');
      var tail = riClipTail(riStripAnsi(r.outputTail || r.error || ''), 1000).trim();
      if (tail) {
        lines.push('  output tail:');
        lines.push(riIndent(tail, '    '));
      }
    });
  }
  lines.push('', '## Required next action');
  if (complete) {
    lines.push('Treat the implementation as complete. Independently verify the evidence and acceptance criteria, inspect the real diff, and only fix blocking issues. Do not redo work merely because it was written by another client.');
  } else {
    lines.push('Continue the unfinished implementation from the current workspace state. First inspect the existing diff and files in scope, preserve useful work, complete the missing pieces, then run targeted verification and report evidence.');
  }
  lines.push('When finished, write the result back to AllHarness as a collaboration message or close/take over the task according to the repository workflow.');
  var suffix = instruction ? '\n\n## Operator instruction\n' + instruction : '';
  var out = lines.join('\n');
  var remaining = Math.max(0, (num(opts.budget) || 64000) - suffix.length);
  if (out.length > remaining) {
    out = out.slice(0, Math.max(0, remaining - 1300)) + '\n\n...[middle truncated for handoff budget]...\n\n' + out.slice(-1000);
  }
  return out + suffix;
}

function riLoadTaskContextPackage(detail, opts) {
  if (state.role !== 'operator') return Promise.resolve(riBuildTaskContextPackage(detail, opts));
  return postBoard('chat/context', {
    taskId: detail.task.id, harness: opts.harness || '',
    context: {source: 'auto', instruction: riCompletionInstruction(opts.complete, opts.instruction), budget: 64000}
  }, 12000).then(function(res) {
    if (res.ok && res.body && res.body.seed) return res.body.seed;
    return riBuildTaskContextPackage(detail, opts);
  });
}

function riCopyTaskContext(taskId, complete, instruction) {
  riFetchTaskDetail(taskId).then(function(detail) {
    var task = detail.task || {};
    var isComplete = typeof complete === 'boolean' ? complete : task.status === 'done';
    return riLoadTaskContextPackage(detail, {complete: isComplete, instruction: instruction || '', harness: state.targetHarness}).then(function(pkg) {
      riCopyByRun(pkg, riText(isComplete ? '完成交接上下文' : '未完成交接上下文', isComplete ? 'completion handoff context' : 'continuation handoff context'));
    });
  }).catch(function(err) {
    logOp(riText('读取任务上下文失败：', 'Failed to load task context: ') + err.message, true);
  });
}

function riCurrentWorktree() {
  return (($('tc-cwd') && $('tc-cwd').value) || ($('wb-cwd') && $('wb-cwd').value) || tcState.cwd || '').trim();
}

function riCurrentInstruction() {
  if ($('tc-instruction')) return String($('tc-instruction').value || '').trim();
  if (tcState.instruction) return String(tcState.instruction).trim();
  return String(($('wb-inst') && $('wb-inst').value) || '').trim();
}

function riOpenHarnessClient(harnessId, opts) {
  opts = opts || {};
  if (state.role !== 'operator') {
    logOp(riText('viewer 角色只读：不能弹出客户端', 'viewer role is read-only: cannot open clients'), true);
    return;
  }
  var spec = riHarnessSpecById(harnessId);
  if (!spec) {
    logOp(riText('未知 Harness：', 'Unknown harness: ') + harnessId, true);
    return;
  }
  var taskId = num(opts.taskId || tcState.taskId || state.selectedTaskId);
  if (!taskId) {
    logOp(riText('请先选择任务', 'Select a task first'), true);
    return;
  }
  var instruction = opts.instruction != null ? String(opts.instruction) : riCurrentInstruction();
  var hasCompleteOpt = typeof opts.complete === 'boolean';
  var cwd = String(opts.cwd || riCurrentWorktree() || '').trim();
  var model = String(opts.model != null ? opts.model : (($('tc-harness') && tcState.model) || '')).trim();
  var detailPromise = opts.detail ? Promise.resolve(opts.detail) : riFetchTaskDetail(taskId);
  detailPromise.then(function(detail) {
    var complete = hasCompleteOpt ? opts.complete : ((detail.task || {}).status === 'done');
    return riLoadTaskContextPackage(detail, {complete: complete, instruction: instruction, harness: spec.id});
  }).then(function(prompt) {
    if (!spec.supportsExec && spec.kind !== 'ide') {
      riCopyByRun(prompt, riText('API Harness 交接包', 'API harness handoff'));
      logOp(riText('该 Harness 没有可弹出的本机 CLI/IDE，已复制交接包', 'This harness has no local CLI/IDE to open; handoff copied'));
      return;
    }
    riSilentClipboard(prompt);
    if (spec.kind === 'ide') {
      riOpenIde({harness: spec.id, cwd: cwd, prompt: prompt, forceOpen: false});
    } else {
      riOpenTerminal({
        harness: spec.id,
        cwd: cwd,
        model: model,
        permissionMode: 'default',
        prompt: prompt,
        taskId: taskId,
        instruction: instruction
      });
    }
  }).catch(function(err) {
    logOp(riText('生成交接上下文失败：', 'Failed to build handoff context: ') + err.message, true);
  });
}

function riDispatchContextExec() {
  if (!tcState.taskId || !tcState.detail) return;
  var spec = riHarnessSpecById(tcState.harness);
  if (!spec || !spec.supportsExec) {
    logOp(riText('当前目标不是可执行 CLI，请使用手动粘贴交接', 'Target is not an executable CLI; use manual paste handoff'), true);
    return;
  }
  if (tcState.busy) return;
  tcState.busy = true;
  var rawInstruction = riCurrentInstruction();
  var payload = {
    id: tcState.taskId,
    harness: spec.id,
    execMode: 'exec',
    model: String(tcState.model || '').trim(),
    permissionMode: 'default',
    effort: '',
    cwd: riCurrentWorktree(),
    instruction: riCompletionInstruction(tcState.complete, rawInstruction),
    openClient: false,
    agent: operator()
  };
  postBoard('tasks/switch-harness', payload, 20000).then(function(res) {
    tcState.busy = false;
    var b = res.body || {};
    if (res.ok && b.ok) {
      if (b.prompt) riSilentClipboard(b.prompt);
      if (b.run && b.run.id) state.selectedRunId = b.run.id;
      logOp(t('dispatch.done', {harness: payload.harness, mode: payload.execMode}) + riText(' · 上下文已复制，执行详情已打开', ' · Context copied; opening run details'));
      if (state.selectedTaskId) selectTask(state.selectedTaskId);
      refreshCore(true);
      if (b.run && b.run.id) openRunInspector(b.run.id, {initialTab: 'log'});
    } else {
      logOp(b.error || ('HTTP ' + res.status), true);
    }
  });
}

function riHarnessOptions(selected) {
  var items = (state.harnesses && state.harnesses.items) || [];
  if (!items.length) return '<option value="' + esc(selected || '') + '">' + esc(selected || 'harness') + '</option>';
  return items.map(function(h) {
    var label = h.label || h.id;
    var suffix = h.supportsExec ? (h.available ? ' · CLI' : ' · CLI N/A') : (h.kind === 'ide' ? ' · IDE' : '');
    return '<option value="' + esc(h.id) + '"' + (h.id === selected ? ' selected' : '') + '>' + esc(label + suffix) + '</option>';
  }).join('');
}

function riWorktreeOptions(selected) {
  var rows = (state.harnesses && state.harnesses.worktrees) || [];
  if (!rows.length) return '<option value="">' + esc(riText('默认仓库目录', 'Default repository')) + '</option>';
  return rows.map(function(w) {
    return '<option value="' + esc(w.path) + '"' + (w.path === selected ? ' selected' : '') + '>' + esc(w.name + ' (' + short(w.path, 34) + ')') + '</option>';
  }).join('');
}

function riRenderTaskContextStudio() {
  riEnsureStyles();
  var root = $('modal-root');
  if (!root || !tcState.taskId) return;
  if (!tcState.detail) {
    var loadText = tcState.error || riText('正在读取任务上下文与协作对话…', 'Loading task context and collaboration thread…');
    root.innerHTML = '<div class="modal task-context-modal" role="dialog" aria-modal="true"><div class="tc-head"><div class="tc-title-wrap"><span class="tc-title">Task #' + esc(tcState.taskId) + '</span></div><button type="button" class="btn sm" data-zoom-close>' + t('common.close') + '</button></div><div class="tc-main" style="padding:24px">' + esc(loadText) + '</div></div>';
    root.classList.add('open');
    return;
  }

  var detail = tcState.detail;
  var task = detail.task || {};
  var messages = detail.messages || [];
  var runs = detail.runs || [];
  var harnesses = (state.harnesses && state.harnesses.items) || [];
  if (!tcState.harness) {
    tcState.harness = task.activeHarness || (task.client && task.client.harness) || (harnesses[0] && harnesses[0].id) || '';
  }
  var spec = riHarnessSpecById(tcState.harness) || {};
  var worktrees = (state.harnesses && state.harnesses.worktrees) || [];
  if (!tcState.cwd) tcState.cwd = (($('wb-cwd') && $('wb-cwd').value) || (worktrees[0] && worktrees[0].path) || '').trim();
  var modelDefault = spec.effectiveModel || spec.configuredModel || spec.detectedModel || '';
  var modelValue = tcState.model || modelDefault;
  var scopeRows = task.fullScope || task.scope || [];
  var scopeText = scopeRows.length ? scopeRows.join('\n') : riText('(未声明 scope)', '(no explicit scope)');
  var complete = !!tcState.complete;
  var isCliTarget = !!spec.supportsExec;
  var manualLabel = isCliTarget ? riText('弹出 CLI 手动粘贴', 'Open CLI for manual paste') : (spec.kind === 'ide' ? riText('打开 IDE 手动粘贴', 'Open IDE for manual paste') : riText('复制 API 交接包', 'Copy API handoff'));
  var copyLabel = complete ? riText('复制完成交接包', 'Copy completion handoff') : riText('复制未完成交接包', 'Copy continuation handoff');
  var statusClass = task.status === 'done' ? 'green' : (task.status === 'active' ? 'blue' : (task.stale ? 'red' : ''));
  var clientHtml = typeof clientLineHtml === 'function' ? clientLineHtml(task) : '';

  var msgHtml = messages.length ? messages.slice(-24).map(function(m) {
    var mh = actorHarness(m.from || '') || 'unknown';
    return '<div class="tc-msg"><div class="tc-msg-meta">' + harnessBadgeHtml(mh,{compact:true,iconOnly:true,title:harnessShortLabel(mh)}) + ' ' + esc(m.at || '') + ' · <b>' + esc(m.from || '?') + '</b>' + (m.to ? ' → ' + esc(m.to) : '') + '</div><div class="tc-msg-text">' + esc(m.text || '') + '</div></div>';
  }).join('') : '<div class="dim mono" style="font-size:11px">' + esc(riText('暂无协作对话。', 'No collaboration messages yet.')) + '</div>';

  var runHtml = runs.length ? runs.slice(0, 7).map(function(r) {
    var rs = riHarnessSpecById(r.harness) || {};
    var tail = riClipTail(riStripAnsi(r.outputTail || r.error || ''), 1000).trim();
    var canOpenTerm = !!rs.supportsExec && state.role === 'operator';
    return '<div class="tc-run"><div class="tc-run-head"><span><b>#' + esc(r.id) + '</b> ' + harnessBadgeHtml(r.harness || '',{compact:true}) + ' · ' + esc(r.execMode || '?') + ' · ' + esc(r.status || '?') + '</span><span class="actions">' +
      '<button type="button" class="btn sm" data-tc-run-detail="' + esc(r.id) + '">' + esc(riText('详情', 'Details')) + '</button>' +
      (canOpenTerm ? '<button type="button" class="btn sm" data-tc-run-terminal="' + esc(r.id) + '">' + esc(riText('终端', 'Terminal')) + '</button>' : '') +
      '</span></div><div class="dim mono" style="font-size:10.5px;margin-top:4px">' + esc((r.model || 'default') + ' · ' + (r.startedAt || '--') + ' · exit ' + (r.exitCode != null ? r.exitCode : '--')) + '</div>' +
      (tail ? '<pre class="tc-log">' + esc(tail) + '</pre>' : '') + '</div>';
  }).join('') : '<div class="dim mono" style="font-size:11px">' + esc(riText('还没有 Harness 运行链。', 'No harness runs yet.')) + '</div>';

  root.innerHTML =
    '<div class="modal task-context-modal" role="dialog" aria-modal="true">' +
      '<div class="tc-head">' +
        '<div class="tc-title-wrap"><span class="tc-title">#' + esc(task.id) + ' ' + esc(task.title || '') + '</span><span class="chip ' + statusClass + '">' + esc(task.status || 'unknown') + '</span>' + harnessBadgeHtml(spec.id || tcState.harness || '',{label:spec.label || tcState.harness || 'harness'}) + '</div>' +
        '<div class="tc-actions-head">' + (typeof uiModalBackHtml === 'function' ? uiModalBackHtml() : '') + '<button type="button" class="btn sm" data-tc-copy-chat>' + esc(riText('复制对话', 'Copy thread')) + '</button><button type="button" class="btn sm" data-zoom-close>' + t('common.close') + '</button></div>' +
      '</div>' +
      '<div class="tc-body">' +
        '<div class="tc-main">' +
          '<div class="tc-section"><div class="tc-section-title">' + esc(riText('任务状态 / Task state', 'Task state')) + '</div><div class="tc-kv-grid">' +
            '<div class="tc-kv"><div class="k">Owner</div><div class="v">' + esc(task.agent || 'unknown') + '</div></div>' +
            '<div class="tc-kv"><div class="k">Assignee</div><div class="v">' + esc(task.assignee || '--') + '</div></div>' +
            '<div class="tc-kv"><div class="k">Project</div><div class="v">' + esc(task.project || boardProject()) + '</div></div>' +
            '<div class="tc-kv"><div class="k">Mode / Priority</div><div class="v">' + esc((task.mode || 'advisory') + ' / P' + (task.priority || 5)) + '</div></div>' +
            '<div class="tc-kv"><div class="k">Updated</div><div class="v">' + esc(task.updatedAt || '--') + '</div></div>' +
            '<div class="tc-kv"><div class="k">Closed</div><div class="v">' + esc(task.closedAt || '--') + '</div></div>' +
          '</div>' + (clientHtml ? '<div style="margin-top:9px">' + clientHtml + '</div>' : '') + '</div>' +
          '<div class="tc-section"><div class="tc-section-title">Scope</div><pre class="tc-scope">' + esc(scopeText) + '</pre></div>' +
          '<div class="tc-section"><div class="tc-section-title">' + esc(riText('上下文对话 / Collaboration thread', 'Collaboration thread')) + '</div><div class="tc-chat">' + msgHtml + '</div></div>' +
          '<div class="tc-section"><div class="tc-section-title">' + esc(riText('Harness 运行链 / Run chain', 'Harness run chain')) + '</div>' + runHtml + '</div>' +
        '</div>' +
        '<aside class="tc-side">' +
          '<div class="tc-section"><div class="tc-section-title">' + esc(riText('交接编排 / Handoff composer', 'Handoff composer')) + '</div>' +
            '<div class="tc-field"><label>' + esc(riText('目标客户端', 'Target client')) + '</label><select id="tc-harness">' + riHarnessOptions(tcState.harness) + '</select></div>' +
            '<div class="tc-field"><label>' + esc(riText('工作目录 / Worktree', 'Worktree')) + '</label><select id="tc-cwd">' + riWorktreeOptions(tcState.cwd) + '</select></div>' +
            '<div class="tc-field"><label>' + esc(riText('模型覆盖（留空用默认）', 'Model override (blank = default)')) + '</label><input id="tc-model" value="' + esc(modelValue) + '" placeholder="' + esc(modelDefault || 'default') + '"></div>' +
            '<div class="tc-field"><label>' + esc(riText('交接状态', 'Handoff state')) + '</label><div class="mode-pills">' +
              '<button type="button" class="mpill' + (!complete ? ' active' : '') + '" data-tc-state="incomplete">' + esc(riText('未完成续作', 'Continue work')) + '</button>' +
              '<button type="button" class="mpill' + (complete ? ' active' : '') + '" data-tc-state="complete">' + esc(riText('完成验收', 'Verify completion')) + '</button>' +
            '</div></div>' +
            '<div class="tc-field"><label>' + esc(riText('补充任务意图 / Operator instruction', 'Operator instruction')) + '</label><textarea id="tc-instruction" class="tc-textarea" placeholder="' + esc(riText('例如：从上次的失败日志继续，不要重做已完成部分；先跑定向验证。', 'Example: continue from the last failure; do not redo completed work; run targeted verification first.')) + '">' + esc(tcState.instruction) + '</textarea></div>' +
          '</div>' +
          '<div class="tc-section"><div class="tc-section-title">' + esc(riText('动作 / Actions', 'Actions')) + '</div><div class="tc-actions">' +
            '<button type="button" class="btn ok" data-tc-copy>' + esc(copyLabel) + '</button>' +
            '<button type="button" class="btn primary" data-tc-open-client' + (state.role === 'operator' ? '' : ' disabled') + '>' + esc(manualLabel) + '</button>' +
            '<button type="button" class="btn violet" data-tc-dispatch' + ((isCliTarget && spec.available && state.role === 'operator') ? '' : ' disabled') + '>' + esc(riText('异步执行进去', 'Run async in CLI')) + '</button>' +
          '</div><div class="tc-hint" style="margin-top:9px">' + esc(riText('手动串联流程：复制交接包 → 弹出 CLI → 登录后 Ctrl+V 发送；完成后把结果写回协作留言或收工。异步执行会创建 Run 并打开实时详情。', 'Manual chain: copy handoff → open CLI → Ctrl+V after login; write the result back to the board. Async execution creates a Run and opens live details.')) + '</div></div>' +
        '</aside>' +
      '</div>' +
    '</div>';
  root.classList.add('open');
}

function openTaskContextStudio(taskId, opts) {
  opts = opts || {};
  if (typeof uiModalClear === 'function') uiModalClear();
  closeRunInspector();
  tcState.taskId = num(taskId);
  tcState.detail = null;
  tcState.error = '';
  tcState.harness = opts.harness || state.targetHarness || '';
  tcState.complete = typeof opts.complete === 'boolean' ? opts.complete : false;
  tcState.instruction = opts.instruction != null ? String(opts.instruction) : (tcDrafts[tcState.taskId] != null ? tcDrafts[tcState.taskId] : (($('wb-inst') && $('wb-inst').value) || ''));
  tcState.cwd = opts.cwd || (($('wb-cwd') && $('wb-cwd').value) || '');
  tcState.model = '';
  tcState.busy = false;
  riRenderTaskContextStudio();
  riFetchTaskDetail(taskId).then(function(detail) {
    if (num(tcState.taskId) !== num(taskId)) return;
    tcState.detail = detail;
    var task = detail.task || {};
    if (typeof opts.complete !== 'boolean') tcState.complete = task.status === 'done';
    if (!tcState.harness) tcState.harness = task.activeHarness || (task.client && task.client.harness) || '';
    riRenderTaskContextStudio();
  }).catch(function(err) {
    if (num(tcState.taskId) !== num(taskId)) return;
    tcState.error = riText('读取任务上下文失败：', 'Failed to load task context: ') + err.message;
    riRenderTaskContextStudio();
  });
}

function riOpenTerminal(opts) {
  opts = opts || {};
  postBoard('runs/open-terminal', opts, 15000).then(function(res) {
    var b = res.body || {};
    if (res.ok && b.ok) {
      logOp(b.message || riText('已在独立终端启动 CLI', 'CLI opened in external terminal'));
    } else {
      logOp(b.error || riText('打开独立终端失败', 'Failed to open terminal'), true);
    }
  });
}

function riOpenIde(opts) {
  opts = opts || {};
  postBoard('harnesses/open-ide', opts, 15000).then(function(res) {
    var b = res.body || {};
    if (res.ok && b.ok) {
      if (riState.runId && (!opts.runId || num(opts.runId) === num(riState.runId))) {
        riState.ideLaunch = b;
        riRenderModal();
      }
      logOp(b.message || riText('IDE 操作完成', 'IDE action completed'), b.action === 'not_found');
    } else {
      logOp(b.error || riText('打开 IDE 失败', 'Failed to open IDE'), true);
    }
  });
}

function riDispatchAndInspect() {
  if (!state.selectedTaskId) return;
  var items = (state.harnesses && state.harnesses.items) || [];
  var targetH = items.find(function(x) { return x.id === state.targetHarness; });
  var payload = {
    id: state.selectedTaskId,
    harness: state.targetHarness,
    execMode: state.execMode,
    model: cliSetupAvailable ? cliSelectedModel() : ($('wb-model') && $('wb-model').value || '').trim(),
    permissionMode: cliSetupAvailable ? cliSelectedPermission() : 'default',
    effort: cliSetupAvailable && typeof cliSelectedEffort === 'function' ? cliSelectedEffort() : '',
    cwd: ($('wb-cwd') && $('wb-cwd').value || '').trim(),
    isolation: ($('wb-isolation') && $('wb-isolation').value || (state.execMode === 'exec' ? 'auto' : 'shared')).trim(),
    instruction: ($('wb-inst') && $('wb-inst').value || '').trim(),
    openClient: true,
    agent: operator()
  };
  var btn = $('wb-dispatch');
  if (btn) btn.disabled = true;
  postBoard('tasks/switch-harness', payload, 20000).then(function(res) {
    if (btn) btn.disabled = false;
    var b = res.body || {};
    if (res.ok && b.ok) {
      if (b.prompt) riSilentClipboard(b.prompt);
      var msg = t('dispatch.done', {harness: payload.harness, mode: payload.execMode});
      if (b.ideLaunch && b.ideLaunch.message) {
        msg = b.ideLaunch.message;
      } else if (b.clipboardCopied) {
        msg += riText(' · 已复制上下文与需求', ' · Prompt copied');
      }
      logOp(msg, !!(b.ideLaunch && b.ideLaunch.action === 'not_found'));
      if (b.run && b.run.id) state.selectedRunId = b.run.id;
      selectTask(state.selectedTaskId);
      refreshCore(true);
      if (b.run && b.run.id) {
        var isIde = targetH && targetH.kind === 'ide';
        openRunInspector(b.run.id, {
          ideLaunch: b.ideLaunch || null,
          initialTab: isIde ? 'prompt' : 'log'
        });
      }
    } else {
      logOp(b.error || ('HTTP ' + res.status), true);
    }
  });
}

function riFormatDuration(run) {
  if (!run) return '--';
  if (run.durationMs) return (run.durationMs / 1000).toFixed(1) + 's';
  if ((run.status === 'running' || run.status === 'queued') && run.startedAt) {
    var ms = Date.now() - Date.parse(String(run.startedAt).replace(' ', 'T'));
    if (isFinite(ms) && ms >= 0) return (ms / 1000).toFixed(1) + 's';
  }
  return '--';
}

function riHighlightText(rawText, query) {
  var clean = riStripAnsi(rawText || '');
  if (!query) return {html: esc(clean), count: 0};
  var re = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'gi');
  var n = 0;
  var html = esc(clean).replace(re, function(m) { n++; return '<mark>' + m + '</mark>'; });
  return {html: html, count: n};
}

function riSyncFollowBox() {
  var cb = $('ri-follow');
  if (cb) cb.checked = !!riState.follow;
}

function riBindFollowScroll(pre) {
  if (pre._followBound) return;
  pre._followBound = true;
  // 用户主动向上滚 = 暂停跟随（等效于取消勾选"跟随滚动"）；回到底部自动恢复。
  pre.addEventListener('wheel', function(ev) {
    if (ev.deltaY < 0 && riState.follow) {
      riState.follow = false;
      riSyncFollowBox();
    }
  }, {passive: true});
  pre.addEventListener('scroll', function() {
    var near = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
    if (near && !riState.follow) {
      riState.follow = true;
      riSyncFollowBox();
    }
  });
}

function riRenderBodyContent() {
  var pre = $('ri-pre');
  var cnt = $('ri-match-count');
  if (!pre) return;
  riBindFollowScroll(pre);
  var run = riState.run || {};
  var raw = riState.tab === 'prompt'
    ? (run.prompt || riText('（无交接上下文）', '(No handoff prompt)'))
    : (riState.logText || run.outputTail || run.error || riText('等待输出…', 'Waiting for output…'));
  var res = riHighlightText(raw, (riState.search || '').trim());
  pre.innerHTML = res.html;
  if (cnt) cnt.textContent = riState.search.trim() ? riText(res.count + ' 处命中', res.count + ' matches') : '';
  if (riState.tab === 'log' && riState.follow) {
    pre.scrollTop = pre.scrollHeight;
  }
}

function riRenderModal() {
  riEnsureStyles();
  var root = $('modal-root');
  if (!root || !riState.runId) return;
  var run = riState.run || {id: riState.runId, status: 'loading', harness: '', execMode: ''};
  var spec = riState.harnessSpec || {};
  var task = riState.task || {};
  var isRunning = run.status === 'running' || run.status === 'queued';
  var isCli = !!spec.supportsExec || run.execMode === 'exec';
  var isIde = spec.kind === 'ide';
  var chipCls = run.status === 'succeeded' ? 'green' : (isRunning ? 'blue' : (run.status === 'failed' ? 'red' : ''));
  var kindLabel = isCli ? 'CLI' : (isIde ? 'IDE' : (spec.kind ? String(spec.kind).toUpperCase() : 'RUN'));

  var actionBtns = [];
  if (isRunning && state.role === 'operator') {
    actionBtns.push('<button type="button" class="btn sm red" data-ri-cancel="' + run.id + '">' + riText('终止运行', 'Terminate') + '</button>');
  }
  if (isCli && state.role === 'operator') {
    actionBtns.push('<button type="button" class="btn sm primary" data-ri-terminal="' + run.id + '">' + riText('在独立终端打开 / 登录', 'Open in Terminal / Login') + '</button>');
  }
  if (isIde && state.role === 'operator') {
    actionBtns.push('<button type="button" class="btn sm primary" data-ri-open-ide="' + run.id + '">' + riText('打开 IDE', 'Open IDE') + '</button>');
  }
  actionBtns.push('<button type="button" class="btn sm" data-ri-copy-prompt>' + riText('复制交接上下文+需求', 'Copy Context + Instruction') + '</button>');
  actionBtns.push('<button type="button" class="btn sm" data-ri-copy-log>' + riText('复制日志', 'Copy Log') + '</button>');
  actionBtns.push('<button type="button" class="btn sm" data-zoom-close>' + t('common.close') + '</button>');

  var bannerHtml = '';
  if (riState.ideLaunch) {
    var il = riState.ideLaunch;
    var bCls = il.action === 'not_found' ? ' warn' : (il.ok === false ? ' err' : '');
    bannerHtml = '<div class="rd-banner' + bCls + '"><div><b>' + esc(spec.label || run.harness) + '</b> · ' +
      esc(il.message || il.error || '') +
      (il.executable ? ' <span class="mono dim">(' + esc(il.executable) + ')</span>' : '') +
      '</div><div class="actions" style="gap:6px">' +
      (state.role === 'operator' ? '<button type="button" class="btn sm" data-ri-force-ide="' + run.id + '">' + riText('强制新开窗口', 'Launch New Window') + '</button>' : '') +
      '</div></div>';
  } else if (run.error) {
    bannerHtml = '<div class="rd-banner err"><div><b>' + riText('执行异常', 'Execution Error') + ':</b> ' + esc(run.error) + '</div></div>';
  }

  var instText = riExtractInstruction(run.prompt);
  var instHtml = (riState.tab === 'prompt' && instText)
    ? '<div class="rd-inst-box"><div class="rd-inst-label">' + riText('附加需求语句 (Operator Instruction)', 'Operator Instruction') + '</div><div class="rd-inst-text">' + esc(instText) + '</div></div>'
    : '';

  root.innerHTML =
    '<div class="modal card-zoom run-detail-modal" role="dialog" aria-modal="true">' +
      '<div class="rd-head">' +
        '<div class="rd-title-wrap">' +
          (isRunning ? '<span class="rd-live-dot" title="LIVE"></span>' : '') +
          '<span class="rd-title">Run #' + esc(run.id) + (run.taskId ? ' · Task #' + esc(run.taskId) : '') + (task.title ? ' · ' + esc(short(task.title, 44)) : '') + '</span>' +
          harnessBadgeHtml(spec.id || run.harness || '',{label:spec.label || run.harness || 'harness'}) + '<span class="chip violet">' + esc(kindLabel) + '</span>' +
          '<span class="chip ' + chipCls + '">' + esc(run.status || 'unknown') + '</span>' +
          '<span class="mono dim" style="font-size:11.5px" id="ri-duration">' + esc(riFormatDuration(run)) + '</span>' +
        '</div>' +
        '<div class="rd-actions">' + (typeof uiModalBackHtml === 'function' ? uiModalBackHtml() : '') + actionBtns.join('') + '</div>' +
      '</div>' +
      '<div class="rd-meta-grid">' +
        '<div class="rd-kv"><span class="k">' + riText('执行模式', 'Mode') + '</span><span class="v">' + esc(run.execMode || '--') + '</span></div>' +
        '<div class="rd-kv"><span class="k">' + riText('模型', 'Model') + '</span><span class="v" title="' + esc(run.model || '') + '">' + esc(run.model || 'default') + '</span></div>' +
        '<div class="rd-kv"><span class="k">PID / Exit</span><span class="v">' + esc(run.pid || '--') + ' / ' + esc(run.exitCode != null ? run.exitCode : '--') + '</span></div>' +
        '<div class="rd-kv"><span class="k">' + riText('工作目录', 'CWD') + '</span><span class="v" title="' + esc(run.cwd || '') + '">' + esc(run.cwd || '--') + '</span></div>' +
        '<div class="rd-kv wide"><span class="k">' + riText('命令行预览', 'Command') + '</span><span class="v" title="' + esc(run.cmdPreview || '') + '">' + esc(run.cmdPreview || '--') + '</span></div>' +
      '</div>' +
      bannerHtml +
      '<div class="rd-tabs">' +
        '<div class="rd-tab-btns">' +
          '<button type="button" class="btn sm' + (riState.tab === 'log' ? ' primary' : '') + '" data-ri-tab="log">' + riText('实时执行日志', 'Live Log') + (riState.logSize ? ' (' + Math.round(riState.logSize / 1024) + 'KB)' : '') + '</button>' +
          '<button type="button" class="btn sm' + (riState.tab === 'prompt' ? ' primary' : '') + '" data-ri-tab="prompt">' + riText('交接上下文 & 需求语句', 'Handoff Context & Instruction') + '</button>' +
        '</div>' +
        '<div class="rd-toolbar">' +
          '<input id="ri-search" class="rd-search" value="' + esc(riState.search) + '" placeholder="' + esc(riText('检索日志或上下文…', 'Search log or context…')) + '">' +
          '<span class="mono dim" style="font-size:11px" id="ri-match-count"></span>' +
          (riState.tab === 'log' ? '<label class="mono dim" style="font-size:11px;display:flex;align-items:center;gap:4px"><input type="checkbox" id="ri-follow"' + (riState.follow ? ' checked' : '') + '> ' + esc(riText('跟随滚动', 'Follow')) + '</label>' : '') +
          (riState.tab === 'log' ? '<button type="button" class="btn sm" id="ri-bottom">' + riText('跳到底部', 'Bottom') + '</button>' : '') +
        '</div>' +
      '</div>' +
      '<div class="rd-body">' +
        instHtml +
        '<pre class="rd-pre" id="ri-pre"></pre>' +
      '</div>' +
    '</div>';
  root.classList.add('open');
  riRenderBodyContent();
}

function riPollDetailAndLog(resetLog) {
  if (!riState.runId) return;
  var rid = riState.runId;
  if (resetLog) {
    riState.logOffset = 0;
    riState.logText = '';
    riState.eof = false;
  }
  fetchJson('/_board/api/runs/detail?id=' + encodeURIComponent(rid), {headers: headers()}, 7000).then(function(res) {
    if (!res.ok || num(riState.runId) !== num(rid)) return;
    var b = res.body || {};
    var prevStatus = riState.run ? riState.run.status : '';
    riState.run = b.run || riState.run;
    riState.harnessSpec = b.harnessSpec || riState.harnessSpec;
    riState.task = b.task || riState.task;
    riState.logSize = num(b.logSize);
    if (!$('ri-pre') || prevStatus !== (riState.run && riState.run.status)) {
      riRenderModal();
    } else {
      var dur = $('ri-duration');
      if (dur) dur.textContent = riFormatDuration(riState.run);
    }
  });
  fetchJson('/_board/api/runs/log?id=' + encodeURIComponent(rid) + '&offset=' + riState.logOffset, {headers: headers()}, 7000).then(function(res) {
    if (!res.ok || num(riState.runId) !== num(rid)) return;
    var b = res.body || {};
    if (b.run) riState.run = Object.assign({}, riState.run || {}, b.run);
    if (b.size != null) riState.logSize = num(b.size);
    riState.eof = !!b.eof;
    if (b.chunk) {
      riState.logText += b.chunk;
      if (riState.logText.length > 96000) riState.logText = riState.logText.slice(-80000);
      riState.logOffset = num(b.nextOffset);
      if (riState.tab === 'log') riRenderBodyContent();
    }
    var status = riState.run && riState.run.status;
    if (riState.eof && status !== 'running' && status !== 'queued' && riState.timer) {
      clearInterval(riState.timer);
      riState.timer = 0;
      riRenderModal();
    }
  });
}

function openRunInspector(runId, opts) {
  opts = opts || {};
  var rootEl = $('modal-root');
  var nestedInStudio = !!(rootEl && rootEl.classList.contains('open') && rootEl.querySelector('.task-context-modal') && tcState.detail);
  if (nestedInStudio && typeof uiModalPush === 'function') {
    uiModalPush(riText('任务交接上下文', 'Task context'), function() {
      closeRunInspector();
      riRenderTaskContextStudio();
    });
  } else if (!nestedInStudio && typeof uiModalClear === 'function') {
    uiModalClear();
  }
  if (riState.timer) { clearInterval(riState.timer); riState.timer = 0; }
  riState.runId = num(runId);
  riState.run = null;
  riState.harnessSpec = null;
  riState.task = null;
  riState.ideLaunch = opts.ideLaunch || null;
  riState.tab = opts.initialTab || 'log';
  riState.logText = '';
  riState.logOffset = 0;
  riState.logSize = 0;
  riState.eof = false;
  riState.follow = true;
  riState.search = '';
  riRenderModal();
  riPollDetailAndLog(true);
  riState.timer = setInterval(function() {
    if (!riState.runId) { clearInterval(riState.timer); riState.timer = 0; return; }
    if (!document.hidden) riPollDetailAndLog(false);
  }, 850);
}

function closeRunInspector() {
  if (riState.timer) { clearInterval(riState.timer); riState.timer = 0; }
  riState.runId = null;
}

/* Deploy Publisher：运维页一键发布入口。只把请求交给网关里的官方 deployq CLI，
   不在浏览器复制发布规则；scope 必须显式确认，避免共享工作区误带别人改动。 */
var dpState = {
  bound: false,
  pollTimer: 0,
  job: null,
  submitting: false,
  suggestion: null,
  dirtyForm: false
};

function dpText(zh, en) {
  return document.documentElement.lang.toLowerCase().indexOf('zh') === 0 ? zh : en;
}

function dpEnsureStyles() {
  if ($('dp-styles')) return;
  var style = document.createElement('style');
  style.id = 'dp-styles';
  style.textContent = [
    '.deploy-publish-modal{width:min(760px,94vw);max-height:88vh;display:flex;flex-direction:column;padding:0;overflow:hidden}',
    '.dp-head{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:14px 18px;border-bottom:1px solid var(--line)}',
    '.dp-title{font-size:15.5px;font-weight:750;letter-spacing:-.01em}',
    '.dp-body{padding:14px 18px;overflow:auto;min-height:0}',
    '.dp-warn{border:1px solid rgba(245,158,11,.36);background:rgba(245,158,11,.10);color:var(--ink);border-radius:12px;padding:10px 12px;font-size:12.5px;line-height:1.55;margin-bottom:12px}',
    '.dp-note{font-size:11.5px;line-height:1.55;color:var(--dim);margin-top:6px}',
    '.dp-error{min-height:18px;color:var(--danger);font-size:12px;margin-top:8px;white-space:pre-wrap}',
    '.dp-job{margin-top:12px;border-top:1px solid var(--line);padding-top:12px}',
    '.dp-job-status{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:8px}',
    '.dp-log{max-height:220px;overflow:auto;margin:8px 0 0;padding:10px 12px;border-radius:10px;background:var(--term-bg);color:var(--term-ink);font:11px/1.5 var(--mono);white-space:pre-wrap;word-break:break-word}',
    '.dp-actions{display:flex;align-items:center;justify-content:flex-end;gap:8px;flex-wrap:wrap;margin-top:12px}',
    '.dp-confirm{display:flex;align-items:flex-start;gap:7px;font-size:12px;line-height:1.45;color:var(--ink-2)}',
    '.dp-confirm input{margin-top:2px}',
    '@media(max-width:640px){.deploy-publish-modal{width:calc(100vw - 16px);max-height:94vh}.dp-actions{justify-content:stretch}.dp-actions .btn{width:100%}}'
  ].join('\n');
  document.head.appendChild(style);
}

function dpUpdateButton(btn) {
  btn = btn || document.querySelector('[data-deploy-publish-open]');
  if (!btn) return;
  var operatorRole = state.role !== 'viewer';
  btn.disabled = !operatorRole;
  btn.textContent = dpText('发布项目', 'Publish project');
  btn.title = operatorRole
    ? dpText('通过官方 deployq 队列发布本项目改动', 'Publish project changes through the official deployq queue')
    : dpText('viewer 只读，不能发布', 'Viewer role is read-only and cannot publish');
}

function dpEnsureButton() {
  var meta = $('deploy-meta');
  if (!meta) return;
  var head = meta.closest ? meta.closest('.card-head') : meta.parentElement;
  if (!head) return;
  var right = head.querySelector('.card-head-right');
  if (!right) {
    right = document.createElement('div');
    right.className = 'card-head-right';
    head.appendChild(right);
    if (meta.parentElement === head) right.appendChild(meta);
  }
  var btn = head.querySelector('[data-deploy-publish-open]');
  if (!btn) {
    btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn sm primary';
    btn.setAttribute('data-deploy-publish-open', '');
    right.insertBefore(btn, right.firstChild);
  }
  dpUpdateButton(btn);
}

function dpProjectTasks() {
  var rows = (state.board && state.board.tasks) || [];
  return rows.filter(function(task) {
    return (task.project || boardProject()) === boardProject();
  });
}

function dpJobStatusText(job) {
  if (!job) return '';
  if (job.status === 'running') return dpText('前置闸门 / 排队申请进行中', 'Preflight gate / queue request running');
  if (job.status === 'submitted') return dpText('申请已提交（不代表已上线）', 'Request submitted (not online yet)');
  if (job.status === 'failed') return dpText('发布申请失败或被拦截', 'Publish request failed or was blocked');
  return job.status || '--';
}

function dpRenderJob() {
  var box = $('dp-jobbox');
  if (!box) return;
  var job = dpState.job;
  if (!job) {
    box.innerHTML = '<div class="empty">' + esc(dpText('还没有一键发布记录。', 'No one-click publish run yet.')) + '</div>';
    return;
  }
  var chips = '<span class="chip' + (job.status === 'failed' ? ' red' : (job.status === 'submitted' ? ' green' : '')) + '">' + esc(dpJobStatusText(job)) + '</span>';
  if (job.requestId) chips += '<span class="chip blue">REQ #' + esc(job.requestId) + '</span>';
  if (job.round) chips += '<span class="chip blue">ROUND #' + esc(job.round) + '</span>';
  if (job.exitCode !== undefined && job.exitCode !== null) chips += '<span class="chip">exit ' + esc(job.exitCode) + '</span>';
  var detail = '';
  if (job.status === 'submitted') {
    detail = '<div class="dp-note">' + esc(dpText('官方 deployq 已完成排队申请。是否真正上线以下方“发布流水线”的轮次进度为准；构建完成后仍需验证/自动探活放行。', 'The official deployq request has been queued. Use the Deploy Pipeline progress below as source of truth; verification or automatic health release still applies after the build.')) + '</div>';
  } else if (job.status === 'failed') {
    detail = '<div class="dp-note">' + esc(dpText('常见原因：前置闸门 FAIL、scope 拼写错误、工作区有未认领 Java 改动。请按日志修正后重新发起。', 'Common causes: audit gate failure, misspelled scope, or unclaimed Java changes in the shared worktree. Fix according to the log before retrying.')) + '</div>';
  }
  box.innerHTML = '<div class="dp-job-status"><b>#' + esc(job.id) + ' ' + esc(job.task || '') + '</b><span>' + chips + '</span></div>' +
    '<div class="dim mono" style="font-size:11px">' + esc(job.createdAt || '') + (job.finishedAt ? ' → ' + esc(job.finishedAt) : '') + '</div>' +
    detail +
    (job.outputTail ? '<pre class="dp-log">' + esc(job.outputTail) + '</pre>' : '<div class="dp-note">' + esc(dpText('日志尚未写入；deployq 正在启动或闸门仍在运行。', 'No log yet; deployq is starting or the gate is still running.')) + '</div>');
}

function dpStopPolling() {
  if (dpState.pollTimer) {
    clearInterval(dpState.pollTimer);
    dpState.pollTimer = 0;
  }
}

function dpPollJob() {
  if (!$('dp-modal') || !dpState.job || !dpState.job.id) {
    dpStopPolling();
    return;
  }
  fetchJson('/_deploy/api/publish?id=' + encodeURIComponent(dpState.job.id), {headers: headers()}, 7000).then(function(res) {
    if (!res.ok || !res.body || !res.body.job) return;
    var wasRunning = dpState.job && dpState.job.status === 'running';
    dpState.job = res.body.job;
    dpRenderJob();
    if (dpState.job.status !== 'running') {
      dpStopPolling();
      if (wasRunning && dpState.job.status === 'submitted') refreshCore(true);
    }
  });
}

function dpStartPolling() {
  dpStopPolling();
  dpState.pollTimer = setInterval(dpPollJob, 2200);
  setTimeout(dpPollJob, 250);
}

function dpSetAutofillNote(text) {
  var note = $('dp-autofill-note');
  if (note) note.textContent = text || '';
}

function dpApplySuggestion(sug, force) {
  if (!sug) return;
  dpState.suggestion = sug;
  if (!force && dpState.dirtyForm) return;
  var pick = $('dp-taskpick');
  if (!force && pick && pick.value) return;
  var changed = sug.changed || [];
  if (changed.length) {
    if ($('dp-task') && (force || !($('dp-task').value || '').trim())) {
      $('dp-task').value = sug.task || dpText('发布未上线改动', 'Publish undeployed changes');
    }
    if ($('dp-scope') && (force || !($('dp-scope').value || '').trim())) {
      $('dp-scope').value = changed.join('\n');
    }
    if ($('dp-confirm')) $('dp-confirm').checked = true;
    var extra = sug.truncated
      ? dpText('（已截取前 ' + changed.length + ' 项）', ' (showing first ' + changed.length + ')')
      : '';
    dpSetAutofillNote(dpText(
      '已自动填入第 #' + (sug.refRound || '?') + ' 轮后 ' + (sug.totalChanged || changed.length) + ' 个未上线改动（' + (sug.tier || 'auto') + '）' + extra + '，可直接点击「申请发布」或按需微调。',
      'Auto-filled ' + (sug.totalChanged || changed.length) + ' undeployed change(s) since round #' + (sug.refRound || '?') + ' (' + (sug.tier || 'auto') + ')' + extra + '. Review and click Request publish.'
    ));
  } else if (sug.upToDate) {
    dpSetAutofillNote(dpText(
      '当前源码与第 #' + (sug.refRound || '?') + ' 轮已上线快照一致，暂无未上线改动。',
      'Working tree matches deployed round #' + (sug.refRound || '?') + '; no undeployed source changes detected.'
    ));
  } else {
    dpSetAutofillNote(dpText(
      '未检测到待发布改动；如需发布请手动填写说明与 scope。',
      'No undeployed changes detected; fill summary and scope manually if needed.'
    ));
  }
}

function dpLoadJobs(withSuggest) {
  var url = '/_deploy/api/publish?limit=3' + (withSuggest ? '&suggest=1' : '');
  fetchJson(url, {headers: headers()}, withSuggest ? 15000 : 7000).then(function(res) {
    if (!res.ok || !res.body) {
      if (withSuggest) dpSetAutofillNote(dpText('自动检测未上线改动失败，可手动填写或从任务板选择。', 'Failed to auto-detect changes; fill manually or pick a board task.'));
      return;
    }
    if (res.body.active) {
      dpState.job = res.body.active;
      dpRenderJob();
      dpStartPolling();
    } else if (!dpState.job && res.body.jobs && res.body.jobs.length) {
      dpState.job = res.body.jobs[0];
      dpRenderJob();
    }
    if (res.body.suggestion) {
      dpApplySuggestion(res.body.suggestion, false);
    }
  });
}

function dpFillFromTask(id) {
  var rows = dpProjectTasks();
  var task = null;
  for (var i = 0; i < rows.length; i++) {
    if (num(rows[i].id) === num(id)) { task = rows[i]; break; }
  }
  if (!task) return;
  dpState.dirtyForm = false;
  $('dp-task').value = task.title || '';
  var initialScope = (task.scope || []).join('\n');
  $('dp-scope').value = initialScope;
  if ($('dp-confirm') && initialScope.trim()) $('dp-confirm').checked = true;
  dpSetAutofillNote(dpText(
    '已从任务 #' + task.id + ' 自动填入说明与 scope，可直接点击「申请发布」。',
    'Auto-filled summary and scope from task #' + task.id + '. Ready to request publish.'
  ));
  fetchJson('/_board/api/task?id=' + encodeURIComponent(id), {headers: headers()}, 7000).then(function(res) {
    if (!res.ok || !res.body || !res.body.task) return;
    var full = res.body.task.fullScope || res.body.task.scope || [];
    var box = $('dp-scope');
    if (box && box.value === initialScope && full.length) {
      box.value = full.join('\n');
      if ($('dp-confirm')) $('dp-confirm').checked = true;
    }
  });
}

function dpSubmit() {
  if (dpState.submitting) return;
  var err = $('dp-error');
  err.textContent = '';
  var task = ($('dp-task').value || '').trim();
  var scope = splitScope($('dp-scope').value || '');
  if (task.length < 4) {
    err.textContent = dpText('请填写这次要发布的功能说明。', 'Describe the feature being published.');
    return;
  }
  if (!scope.length) {
    err.textContent = dpText('必须显式填写 scope；空 scope 会把共享工作区里别人的改动一起带上。', 'Scope is required; an empty scope can pick up other agents’ changes in the shared worktree.');
    return;
  }
  if (!$('dp-confirm').checked) {
    err.textContent = dpText('请先确认只发布填写的 scope。', 'Confirm that only the listed scope should be published.');
    return;
  }
  dpState.submitting = true;
  var btn = $('dp-submit');
  btn.disabled = true;
  btn.textContent = dpText('正在启动…', 'Starting…');
  fetchJson('/_deploy/api/publish', {
    method: 'POST',
    headers: headers({'Content-Type': 'application/json'}),
    body: JSON.stringify({task: task, scope: scope, agent: operator()})
  }, 15000).then(function(res) {
    var body = res.body || {};
    if (res.ok && body.ok) {
      dpState.job = body.job || null;
      dpRenderJob();
      dpStartPolling();
      logOp(dpText('一键发布已启动官方 deployq 申请', 'One-click publish started the official deployq request'));
      return;
    }
    if (body.active) {
      dpState.job = body.active;
      dpRenderJob();
      dpStartPolling();
    }
    err.textContent = body.error || res.error || ('HTTP ' + res.status);
  }).finally(function() {
    dpState.submitting = false;
    btn.disabled = false;
    btn.textContent = dpText('申请发布', 'Request publish');
  });
}

function dpOpenModal() {
  if (state.role === 'viewer') {
    logOp(dpText('viewer 只读，不能发布项目', 'Viewer role is read-only and cannot publish'), true);
    return;
  }
  dpEnsureStyles();
  dpState.dirtyForm = false;
  dpState.suggestion = null;
  var rows = dpProjectTasks();
  var options = '<option value="">' + esc(dpText('自动检测未上线改动（或手动输入）', 'Auto-detect undeployed changes (or manual)')) + '</option>' + rows.map(function(task) {
    return '<option value="' + esc(task.id) + '">#' + esc(task.id) + ' ' + esc(task.agent) + ' · ' + esc(short(task.title || '', 46)) + '</option>';
  }).join('');
  var root = $('modal-root');
  root.innerHTML = '<div class="modal deploy-publish-modal" id="dp-modal" role="dialog" aria-modal="true">' +
    '<div class="dp-head"><div><div class="dp-title">' + esc(dpText('发布项目到线上', 'Publish project online')) + '</div><div class="dim mono" style="font-size:11px">deployq request · audit gate · serial queue</div></div><button type="button" class="btn sm" data-zoom-close>' + esc(t('common.close')) + '</button></div>' +
    '<div class="dp-body">' +
      '<div class="dp-warn">' + esc(dpText('这会触发真实线上发布流程。页面不会绕过规则：网关会异步执行官方 deployq request，前置闸门失败会拒发； scope 必须显式填写，避免把共享工作区里其他 agent 的改动一起带上。', 'This starts a real production deployment. The page does not bypass the rules: the gateway asynchronously runs the official deployq request, gate failures reject the publish, and scope must be explicit so other agents’ shared-worktree changes are not swept in.')) + '</div>' +
      '<div class="form-grid">' +
        '<div class="field full"><label for="dp-taskpick">' + esc(dpText('填充来源（可选）', 'Fill source (optional)')) + '</label><select id="dp-taskpick">' + options + '</select><div class="dp-note" id="dp-autofill-note">' + esc(dpText('正在检测未上线改动…', 'Detecting undeployed changes…')) + '</div></div>' +
        '<div class="field full"><label for="dp-task">' + esc(dpText('发布说明', 'Publish summary')) + '</label><input id="dp-task" maxlength="300" placeholder="' + esc(dpText('例如：运维页新增一键发布入口', 'Example: add one-click publish entry in Ops page')) + '"></div>' +
        '<div class="field full"><label for="dp-scope">' + esc(dpText('发布 scope（每行一个文件/目录，必填）', 'Publish scope (one file/directory per line, required)')) + '</label><textarea id="dp-scope" rows="7" placeholder="tools/deploy_queue/api.py&#10;tools/agent_board/cockpit/run-inspector.js"></textarea><div class="dp-note">' + esc(dpText('请使用仓库相对路径；目录会按 deployq 规则展开。不要填仓库根目录。', 'Use repository-relative paths. Directories are expanded by deployq rules. Do not use the repository root.')) + '</div></div>' +
        '<div class="field full"><label class="dp-confirm"><input type="checkbox" id="dp-confirm"><span>' + esc(dpText('我确认只发布上面列出的 scope，并理解这可能触发前端构建、后端打包与后端服务重启。', 'I confirm only the listed scope should be published, and understand this may trigger a frontend build, backend package, and backend service restart.')) + '</span></label></div>' +
      '</div>' +
      '<div class="dp-actions"><button type="button" class="btn" data-zoom-close>' + esc(t('common.cancel')) + '</button><button type="button" class="btn primary" id="dp-submit">' + esc(dpText('申请发布', 'Request publish')) + '</button></div>' +
      '<div class="dp-error" id="dp-error"></div>' +
      '<div class="dp-job" id="dp-jobbox"></div>' +
    '</div></div>';
  root.classList.add('open');
  $('dp-task').addEventListener('input', function() { dpState.dirtyForm = true; });
  $('dp-scope').addEventListener('input', function() { dpState.dirtyForm = true; });
  $('dp-taskpick').addEventListener('change', function(ev) {
    if (ev.target.value) {
      dpFillFromTask(ev.target.value);
    } else if (dpState.suggestion) {
      dpState.dirtyForm = false;
      dpApplySuggestion(dpState.suggestion, true);
    }
  });
  $('dp-submit').addEventListener('click', dpSubmit);
  dpState.job = null;
  dpRenderJob();
  if (rows.length === 1) {
    $('dp-taskpick').value = String(rows[0].id);
    dpFillFromTask(rows[0].id);
    dpLoadJobs(false);
  } else {
    dpLoadJobs(true);
  }
}

function dpBind() {
  if (dpState.bound) return;
  dpState.bound = true;
  dpEnsureStyles();
  dpEnsureButton();
  document.addEventListener('click', function(ev) {
    var targetEl = ev.target;
    if (!targetEl || !targetEl.closest) return;
    var opener = targetEl.closest('[data-deploy-publish-open]');
    if (!opener) return;
    ev.preventDefault();
    ev.stopPropagation();
    dpOpenModal();
  });
  if (window.MutationObserver) {
    new MutationObserver(function() { dpEnsureButton(); }).observe(document.documentElement, {attributes: true, attributeFilter: ['lang']});
  }
  setInterval(dpEnsureButton, 4000);
}

function riBind() {
  if (riState.bound) return;
  riState.bound = true;
  riEnsureStyles();
  if (typeof dpBind === 'function') dpBind();
  document.addEventListener('input', function(ev) {
    if (ev.target && ev.target.id === 'ri-search') {
      riState.search = ev.target.value || '';
      riRenderBodyContent();
    }
    if (ev.target && ev.target.id === 'tc-instruction') {
      tcState.instruction = ev.target.value || '';
      if (tcState.taskId) tcDrafts[tcState.taskId] = tcState.instruction;
    }
    if (ev.target && ev.target.id === 'tc-model') {
      tcState.model = ev.target.value || '';
    }
  });
  document.addEventListener('change', function(ev) {
    if (ev.target && ev.target.id === 'ri-follow') {
      riState.follow = !!ev.target.checked;
      if (riState.follow) riRenderBodyContent();
    }
    if (ev.target && ev.target.id === 'tc-harness') {
      tcState.harness = ev.target.value || '';
      tcState.model = '';
      riRenderTaskContextStudio();
    }
    if (ev.target && ev.target.id === 'tc-cwd') {
      tcState.cwd = ev.target.value || '';
    }
  });
  document.addEventListener('click', function(ev) {
    var targetEl = ev.target;
    if (!targetEl || !targetEl.closest) return;
    var stateEl = targetEl.closest('[data-tc-state]');
    if (stateEl) {
      tcState.complete = stateEl.getAttribute('data-tc-state') === 'complete';
      riRenderTaskContextStudio();
      return;
    }
    if (targetEl.closest('[data-tc-copy]')) {
      if (!tcState.detail) return;
      var complete = !!tcState.complete;
      riLoadTaskContextPackage(tcState.detail, {
        complete: complete,
        instruction: riCurrentInstruction(),
        harness: tcState.harness
      }).then(function(pkg) {
        riCopyByRun(pkg, riText(complete ? '完成交接上下文' : '未完成交接上下文', complete ? 'completion handoff context' : 'continuation handoff context'));
      }).catch(function(err) {
        logOp(riText('读取任务上下文失败：', 'Failed to load task context: ') + err.message, true);
      });
      return;
    }
    if (targetEl.closest('[data-tc-copy-chat]')) {
      if (!tcState.detail) return;
      riCopyByRun(riBuildConversationPackage(tcState.detail), riText('上下文对话', 'collaboration thread'));
      return;
    }
    if (targetEl.closest('[data-tc-open-client]')) {
      riOpenHarnessClient(tcState.harness, {
        taskId: tcState.taskId,
        detail: tcState.detail,
        instruction: riCurrentInstruction(),
        complete: !!tcState.complete,
        cwd: riCurrentWorktree(),
        model: tcState.model
      });
      return;
    }
    if (targetEl.closest('[data-tc-dispatch]')) {
      riDispatchContextExec();
      return;
    }
    var tcRunDetail = targetEl.closest('[data-tc-run-detail]');
    if (tcRunDetail) {
      openRunInspector(num(tcRunDetail.getAttribute('data-tc-run-detail')), {initialTab: 'log'});
      return;
    }
    var tcRunTerminal = targetEl.closest('[data-tc-run-terminal]');
    if (tcRunTerminal) {
      riOpenTerminal({runId: num(tcRunTerminal.getAttribute('data-tc-run-terminal'))});
      return;
    }
    var tabEl = targetEl.closest('[data-ri-tab]');
    if (tabEl) {
      riState.tab = tabEl.getAttribute('data-ri-tab') || 'log';
      riRenderModal();
      return;
    }
    if (targetEl.id === 'ri-bottom') {
      var pre = $('ri-pre');
      if (pre) pre.scrollTop = pre.scrollHeight;
      return;
    }
    if (targetEl.closest('[data-ri-copy-prompt]')) {
      var p = (riState.run && riState.run.prompt) || '';
      riCopyByRun(p, riText('交接上下文与需求', 'handoff prompt'));
      return;
    }
    if (targetEl.closest('[data-ri-copy-log]')) {
      var lg = riStripAnsi(riState.logText || (riState.run && riState.run.outputTail) || '');
      riCopyByRun(lg, riText('执行日志', 'execution log'));
      return;
    }
    var termEl = targetEl.closest('[data-ri-terminal]');
    if (termEl) {
      riOpenTerminal({runId: num(termEl.getAttribute('data-ri-terminal'))});
      return;
    }
    var ideEl = targetEl.closest('[data-ri-open-ide]');
    if (ideEl) {
      riOpenIde({runId: num(ideEl.getAttribute('data-ri-open-ide')), forceOpen: false});
      return;
    }
    var fIdeEl = targetEl.closest('[data-ri-force-ide]');
    if (fIdeEl) {
      riOpenIde({runId: num(fIdeEl.getAttribute('data-ri-force-ide')), forceOpen: true});
      return;
    }
    var cEl = targetEl.closest('[data-ri-cancel]');
    if (cEl) {
      var rid = num(cEl.getAttribute('data-ri-cancel'));
      postBoard('runs/cancel', {id: rid, agent: operator()}).then(function(res) {
        if (res.ok) logOp(t('run.cancelSent', {id: rid}));
        else logOp((res.body && res.body.error) || t('run.cancelFailed'), true);
        riPollDetailAndLog(false);
      });
    }
  });
}
