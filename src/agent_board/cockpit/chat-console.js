/* ChatGPT-style multi-turn CLI chat workspace + Orca-inspired Diff/Fork/Terminal + Task Workbench. */
var acpChatUi = {
  chatId: 0, taskId: 0, harness: '', timer: 0, previewTimer: 0,
  detail: null, taskDetail: null, contextPreview: null, contextError: '',
  selectedSource: 'auto', instruction: '', draft: '', phase: 'loading',
  sending: false, starting: false, previewSeq: 0, lastRenderAt: 0
};

var cgState = {
  mounted: false, chats: [], chatId: 0, detail: null, harness: '', model: '', permissionMode: 'default', effort: '', cwd: '', taskId: 0,
  search: '', historyClient: '', chatPage: 1, chatPageSize: 20, chatTotal: 0, chatTimer: 0, modelsByHarness: Object.create(null),
  diffOpen: false, diffData: null, diffLoading: false, pollTimer: 0, msgSigs: Object.create(null), renderedChatId: 0, sending: false,
  sidebarCollapsed: false, rightCollapsed: false, rightPaneTouched: false, rightTab: 'sources', sources: [], sourcesLoading: false,
  sourceClient: '', sourceProjectOnly: false, sourceMatchesOnly: false, sourceSearch: '', sourcePage: 1, sourcePageSize: 20, sourceTotal: 0,
  sourceClients: [], sourceRequest: 0, sourceTimer: 0, sourceError: '', previewReturn: null, previewSource: null,
  draftKey: 'new', draftText: '', drafts: Object.create(null), attachments: [], lastSentText: '', lastSentChatId: 0, lastSentAttachments: [],
  autoReconnectChatId: 0, reconnectingChatId: 0, reconnectAttemptedChatId: 0, connectPromptDismissed: Object.create(null),
  sourceDetailCache: Object.create(null), expandedContextKeys: Object.create(null),
  editingMsgId: ''
};

var CG_AUTO_RECONNECT_MS = 30 * 60 * 1000;
function cgTimeMs(v) { if (!v) return 0; if (typeof v === 'number') return v > 1e12 ? v : v * 1000; var s = String(v).trim(); if (!s) return 0; if (/^\d+(\.\d+)?$/.test(s)) { var n = Number(s); return n > 1e12 ? n : n * 1000; } var t = Date.parse(s.indexOf('T') >= 0 ? s : s.replace(' ', 'T')); return isNaN(t) ? 0 : t; }
function cgStoredConnectMs(id) { try { return cgTimeMs(localStorage.getItem('flowops.cockpit.chatConn.' + num(id)) || 0); } catch (e) { return 0; } }
function cgMarkConnectMs(id) { try { if (num(id) > 0) localStorage.setItem('flowops.cockpit.chatConn.' + num(id), String(Date.now())); } catch (e) {} }
function cgActivityMs(chat) { var msgs = (chat && chat.messages) || [], ts = 0; for (var i = msgs.length - 1; i >= 0; i--) { ts = cgTimeMs(msgs[i] && (msgs[i].updatedAt || msgs[i].createdAt)); if (ts) break; } return Math.max(ts || cgTimeMs(chat && chat.lastMessageAt) || cgTimeMs(chat && chat.createdAt) || cgTimeMs(chat && chat.updatedAt), cgStoredConnectMs(chat && chat.id)); }
function cgReconnectable(chat) { return !!(chat && (cgNeedsReconnect(chat) || chat.status === 'error') && !chat.running && !chat.booting && chat.status !== 'starting' && chat.status !== 'closed'); }
function cgShouldAutoReconnect(chat) { var ts = cgActivityMs(chat); return cgReconnectable(chat) && !!ts && (Date.now() - ts) <= CG_AUTO_RECONNECT_MS; }
function cgCompactTime(v) { var s = String(v || ''); return s.length >= 16 ? s.slice(5, 16) : short(s, 16); }
function cgActivityLabel(chat) { var msgs = (chat && chat.messages) || [], m = msgs.length ? msgs[msgs.length - 1] : null; return cgCompactTime((m && (m.updatedAt || m.createdAt)) || (chat && (chat.lastMessageAt || chat.createdAt || chat.updatedAt)) || ''); }

function cgPersistChatId(id) { try { if (num(id) > 0) localStorage.setItem('flowops.cockpit.chatId', String(num(id))); else localStorage.removeItem('flowops.cockpit.chatId'); } catch (e) {} }

var wbSectionState = Object.create(null);
var wbLastTaskId = 0;

function acpText(zh, en) { return document.documentElement.lang.toLowerCase().indexOf('zh') === 0 ? zh : en; }

function acpEnsureStyles() {
  if (document.getElementById('acp-chat-styles')) return;
  var st = document.createElement('style');
  st.id = 'acp-chat-styles';
  st.textContent = '' +
    '.acp-clickshield{position:fixed;inset:0;z-index:0}.acp-shell{position:relative;z-index:1;width:min(1080px,96vw);height:min(820px,92vh);display:flex;flex-direction:column;overflow:hidden;border-radius:22px;border:1px solid var(--glass-rim,var(--line));background:var(--glass-bg,var(--surface));backdrop-filter:blur(26px) saturate(185%);-webkit-backdrop-filter:blur(26px) saturate(185%);box-shadow:var(--glass-shadow);color:var(--ink)}.acp-shell.acp-transfer-shell{height:auto;min-height:0}.acp-shell.acp-transfer-shell .acp-body{overflow:auto}' +
    '.acp-shell.cg-context-shell{width:min(1180px,96vw)}.acp-shell.cg-assign-shell{width:min(860px,96vw);height:auto;max-height:min(820px,92vh)}' +
    '.acp-head{display:flex;align-items:flex-start;justify-content:space-between;gap:14px;padding:15px 20px;border-bottom:1px solid var(--line);background:var(--glass-head,var(--surface-2))}.acp-head>div:first-child{min-width:0;flex:1}.acp-title{font-size:15.5px;font-weight:750;letter-spacing:-.015em;line-height:1.35;text-wrap:balance;overflow-wrap:anywhere}.acp-sub{margin-top:5px;color:var(--dim);font-size:12px;display:flex;gap:7px;flex-wrap:wrap;align-items:center;min-width:0}.acp-actions{display:flex;gap:7px;align-items:center;flex-wrap:wrap;justify-content:flex-end;flex:0 0 auto}.acp-actions .btn{white-space:nowrap}.nav-back{color:var(--accent);border-color:var(--accent-line,var(--line))}' +
    '.acp-body{flex:1;min-height:0;overflow:auto;overflow-x:hidden;padding:16px 20px 18px;scroll-behavior:smooth}.acp-thread{width:min(880px,100%);margin:0 auto;display:flex;flex-direction:column}' +
    '.acp-empty{margin:auto;max-width:580px;text-align:center;color:var(--dim);line-height:1.7;padding:28px}.acp-empty strong{display:block;color:var(--ink);font-size:16px;margin-bottom:8px}.acp-loading{display:flex;align-items:center;justify-content:center;gap:10px;min-height:280px;color:var(--dim)}.acp-loading::before{content:"";width:18px;height:18px;border-radius:50%;border:2px solid var(--line-strong);border-top-color:var(--accent);animation:acpSpin .8s linear infinite}@keyframes acpSpin{to{transform:rotate(360deg)}}' +
    '.acp-perm{position:sticky;bottom:0;z-index:4;margin:12px 0 4px;padding:12px 14px;border-radius:10px;border:1px solid rgba(217,119,6,.45);background:var(--surface-2);box-shadow:0 -8px 24px rgba(0,0,0,.18)}' +
    '.acp-perm-title{font-weight:700;margin-bottom:5px;font-size:13px}.acp-perm-desc{color:var(--dim);font-size:12px;line-height:1.5;white-space:pre-wrap;max-height:110px;overflow:auto}.acp-perm-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}.acp-perm-actions .btn.allow{border-color:rgba(16,185,129,.45);color:var(--ok)}.acp-perm-actions .btn.reject{border-color:rgba(239,68,68,.45);color:var(--danger)}' +
    '.acp-setup{width:min(700px,100%);margin:24px auto;padding:0 4px}.acp-setup h2{margin:0 0 8px;font-size:20px;line-height:1.25;letter-spacing:-.02em}.acp-setup p{margin:0 0 16px;color:var(--dim);line-height:1.6;font-size:13px}.acp-setup-card{border:1px solid var(--line);border-radius:12px;background:var(--surface-2);padding:16px;display:flex;flex-direction:column;gap:12px}.acp-setup-card label{font:650 11.5px/1.3 var(--sans);color:var(--dim);display:block;margin-bottom:5px}' +
    '.acp-evidence{display:flex;align-items:flex-start;justify-content:space-between;gap:10px;padding:11px 12px;border-radius:12px;background:var(--surface);border:1px solid var(--line)}.acp-evidence-main{min-width:0}.acp-evidence-title{font-weight:680;font-size:12.5px}.acp-evidence-sub{margin-top:3px;color:var(--dim);font-size:11.5px;line-height:1.5}.acp-preview{border:1px solid var(--line);border-radius:12px;padding:10px 12px;background:var(--surface)}.acp-preview summary{cursor:pointer;color:var(--dim);font-size:12px}.acp-preview pre{max-height:210px;overflow:auto;overflow-x:hidden;margin:9px 0 0;font:11px/1.5 var(--mono);white-space:pre-wrap;overflow-wrap:anywhere;color:var(--ink-2)}' +
    '.cg-context-toolbar{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:9px 20px;border-bottom:1px solid var(--line);background:var(--glass-bg-2,var(--surface-2));flex-wrap:wrap}.cg-context-tabs{display:flex;gap:6px;flex-wrap:wrap}.cg-context-search{width:min(260px,100%);min-height:30px;padding:5px 10px;font-size:12px}' +
    '.cg-context-message{margin-bottom:10px;padding:12px 14px;border-radius:14px;border:1px solid var(--glass-card-rim,var(--line));background:var(--glass-card-bg,var(--surface-2));box-shadow:var(--glass-card-shadow,var(--control-shadow))}.cg-context-message.user{background:var(--accent-soft);border-color:var(--accent-line,var(--line))}.cg-context-meta{font:10.5px/1.35 var(--mono);color:var(--dim);margin-bottom:5px;letter-spacing:.03em}.cg-context-text{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12.5px;line-height:1.58}' +
    '.cg-assign-content{width:min(740px,100%);margin:0 auto;display:grid;gap:12px}.cg-assign-card{border:1px solid var(--glass-card-rim,var(--line));border-radius:15px;background:var(--glass-card-bg,var(--surface-2));box-shadow:var(--glass-card-shadow,var(--control-shadow));padding:13px 14px}.cg-assign-card h3{margin:0 0 9px;font:700 12px/1.35 var(--sans);color:var(--ink)}.cg-assign-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px}.cg-assign-note{font-size:11.5px;color:var(--dim);line-height:1.5}.cg-assign-options{display:grid;gap:7px;margin-top:10px;padding-top:10px;border-top:1px solid var(--line)}.cg-assign-footer{display:flex;align-items:center;justify-content:flex-end;gap:10px;flex-wrap:wrap;padding:11px 20px;border-top:1px solid var(--line);background:var(--surface-2)}' +
    '.cg-msg-col{display:flex;flex-direction:column;min-width:0;max-width:100%}.cg-msg-col.user{align-items:flex-end;max-width:min(76%,640px)}.cg-msg-col.user .cg-bubble{max-width:100%}.cg-msg-col.assistant{flex:1;align-items:stretch}' +
    '.cg-msg-foot{display:flex;align-items:center;gap:5px;margin-top:5px;flex-wrap:wrap;opacity:0;transition:opacity .14s ease}.cg-msg.user .cg-msg-foot{justify-content:flex-end}.cg-msg.assistant .cg-msg-foot{justify-content:flex-start}.cg-msg:hover .cg-msg-foot,.cg-msg:focus-within .cg-msg-foot,.cg-msg.is-last .cg-msg-foot,.cg-msg.is-editing .cg-msg-foot{opacity:1}' +
    '.cg-act-btn{height:25px;padding:0 8px;border-radius:7px;border:1px solid var(--line);background:var(--surface);color:var(--dim);font:500 11.5px/1 var(--sans);display:inline-flex;align-items:center;justify-content:center;gap:4px;cursor:pointer;white-space:nowrap;transition:background .12s,border-color .12s,color .12s}.cg-act-btn:hover{color:var(--ink);border-color:var(--line-strong);background:var(--surface-2)}.cg-act-btn.primary{color:var(--accent);border-color:var(--accent-line,var(--line))}.cg-act-btn.copied{color:var(--ok,#16a34a);border-color:rgba(22,163,74,.4);background:rgba(22,163,74,.08)}.cg-act-btn svg{width:12.5px;height:12.5px;stroke:currentColor;fill:none;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex:none}' +
    '.cg-msg-status{display:inline-flex;align-items:center;gap:5px;height:24px;padding:0 8px;border-radius:999px;font:500 11px/1 var(--sans);border:1px solid var(--line);background:var(--surface-2);color:var(--dim);white-space:nowrap}.cg-msg-status.running{color:var(--accent);border-color:rgba(59,130,246,.35);background:rgba(59,130,246,.08)}.cg-msg-status.err{color:var(--danger,#dc2626);border-color:rgba(220,38,38,.35);background:rgba(220,38,38,.08)}' +
    '.cg-spin{display:inline-block;width:11px;height:11px;border-radius:50%;border:1.8px solid currentColor;border-top-color:transparent;animation:acpSpin .75s linear infinite;flex:none}' +
    '.cg-edit-box{width:min(560px,100%);display:flex;flex-direction:column;gap:8px;padding:10px 12px;border-radius:14px;border:1px solid var(--accent);background:var(--surface);box-shadow:0 0 0 3px var(--accent-soft)}.cg-edit-ta{width:100%;min-height:74px;max-height:220px;resize:vertical;border:1px solid var(--line);border-radius:9px;padding:8px 10px;background:var(--surface-2);color:var(--ink);font:13px/1.5 var(--sans)}.cg-edit-ta:focus{outline:none;border-color:var(--accent)}.cg-edit-bar{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap}.cg-edit-hint{font-size:11px;color:var(--dim)}.cg-edit-acts{display:flex;align-items:center;gap:6px;margin-left:auto}' +
    '.cg-send-group{display:flex;align-items:center;gap:8px;margin-left:auto}.cg-send-progress{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 10px;border-radius:999px;border:1px solid rgba(59,130,246,.32);background:rgba(59,130,246,.08);color:var(--accent);font:500 11.5px/1 var(--sans);white-space:nowrap}' +
    '.cg-src-acts .btn.sm,.cg-ctx-box .btn.sm{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}.cg-src-acts .btn.sm svg,.cg-ctx-box .btn.sm svg,.acp-actions .btn.sm svg{width:12.5px;height:12.5px;stroke:currentColor;fill:none;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex:none}' +
    '.cg-harness-picker{position:relative;display:inline-flex;min-width:184px;flex:none}.cg-harness-trigger{width:100%;min-height:30px;padding:3px 8px;border:1px solid var(--line);border-radius:9px;background:var(--surface);color:var(--ink);font:600 12px/1.2 var(--sans);display:flex;align-items:center;gap:7px;cursor:pointer;text-align:left;transition:border-color .12s,box-shadow .12s,background .12s}.cg-harness-trigger:hover{border-color:var(--line-strong);background:var(--surface-2)}.cg-harness-trigger:focus-visible{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}.cg-harness-trigger:disabled{opacity:.55;cursor:not-allowed}.cg-harness-current{display:flex;align-items:center;gap:7px;min-width:0;flex:1}.cg-harness-current .harness-ico,.cg-harness-option .harness-ico{width:20px;height:20px;flex:none}.cg-harness-current .harness-ico svg,.cg-harness-option .harness-ico svg{width:16px;height:16px}.cg-harness-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.cg-harness-tag{margin-left:auto;padding:1px 5px;border-radius:999px;background:var(--accent-soft);color:var(--accent);font:700 9.5px/1.4 var(--mono);letter-spacing:.03em;flex:none}.cg-harness-chevron{width:12px;height:12px;color:var(--dim);transition:transform .14s ease;flex:none}.cg-harness-picker.open .cg-harness-chevron{transform:rotate(90deg)}.cg-harness-menu{position:absolute;top:calc(100% + 6px);left:0;z-index:80;width:max(100%,248px);max-height:326px;overflow:auto;padding:5px;border:1px solid var(--glass-rim,var(--line));border-radius:12px;background:var(--glass-bg,var(--surface));box-shadow:0 14px 36px rgba(2,8,23,.24);backdrop-filter:blur(18px) saturate(160%);-webkit-backdrop-filter:blur(18px) saturate(160%)}.cg-harness-option{width:100%;padding:7px 8px;border:0;border-radius:8px;background:transparent;color:var(--ink);font:600 12px/1.25 var(--sans);display:flex;align-items:center;gap:8px;cursor:pointer;text-align:left}.cg-harness-option:hover,.cg-harness-option:focus-visible{background:var(--surface-2);outline:none}.cg-harness-option.active{background:var(--accent-soft);color:var(--accent)}.cg-harness-option.active .cg-harness-tag{background:var(--accent);color:var(--accent-contrast,#fff)}' +
    '@media(max-width:720px){.acp-shell{width:calc(100vw - 16px);height:calc(100vh - 16px);border-radius:16px}.acp-head{padding:13px 14px;flex-wrap:wrap}.acp-actions{width:100%;justify-content:flex-start}.acp-body{padding:13px 14px 16px}.cg-context-toolbar{padding:8px 14px}.cg-context-search{flex:1 1 170px;width:auto}.cg-assign-grid{grid-template-columns:1fr}.cg-assign-footer{justify-content:flex-start}.cg-msg-col.user{max-width:92%}.cg-msg-foot{opacity:1}}';
  document.head.appendChild(st);
}

function wbChevronSvg() { return '<span class="wb-sec-chevron" aria-hidden="true"><svg viewBox="0 0 16 16" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 3.5 10.5 8 6 12.5"/></svg></span>'; }

function acpPost(route, payload, timeout) {
  payload = payload || {};
  payload.actor = operator();
  return postBoard(route, payload, timeout || 15000);
}

function acpModalRoot() { return $('modal-root'); }

function acpClose() {
  if (typeof uiModalClear === 'function') uiModalClear();
  clearInterval(acpChatUi.timer);
  clearTimeout(acpChatUi.previewTimer);
  acpChatUi.timer = 0;
  acpChatUi.chatId = 0;
  acpChatUi.phase = 'loading';
  cgState.previewReturn = null;
  cgState.previewSource = null;
  var root = acpModalRoot();
  if (root) {
    root.classList.remove('open');
    root.innerHTML = '';
  }
}

function acpStatusLabel(chat) {
  var status = (chat && chat.status) || 'created';
  var map = {
    created: acpText('已创建', 'created'),
    starting: acpText('连接中', 'connecting'),
    ready: acpText('就绪', 'ready'),
    running: acpText('生成中', 'running'),
    error: acpText('错误', 'error'),
    interrupted: acpText('已中断', 'interrupted'),
    closed: acpText('已关闭', 'closed')
  };
  return map[status] || status;
}

function acpEvidenceLabel(level) {
  if (level === 'acp-transcript') return acpText('真实客户端对话', 'real client transcript');
  if (level === 'run-log') return acpText('真实运行日志', 'real run log');
  if (level === 'board-thread') return acpText('看板上下文', 'board context');
  return level || acpText('未选择', 'not selected');
}

function acpSourceOptions(detail) {
  var rows = [{value:'auto', label:acpText('自动选择最可信上下文', 'Auto-select strongest context')}];
  (detail && detail.chats || []).forEach(function(c) {
    if (!c.messageCount) return;
    rows.push({value:'chat:' + c.id, label:'Chat #' + c.id + ' · ' + (c.harness || 'cli') + ' · ' + c.messageCount + acpText(' 条消息', ' messages')});
  });
  (detail && detail.runs || []).slice(0, 10).forEach(function(r) {
    rows.push({value:'run:' + r.id, label:'Run #' + r.id + ' · ' + (r.harness || 'harness') + ' · ' + (r.status || '?')});
  });
  rows.push({value:'board', label:acpText('仅看板元数据与留言（非客户端原文）', 'Board metadata/messages only (not client transcript)')});
  return rows;
}

function acpFindExistingChat(detail, harness) {
  var rows = (detail && detail.chats) || [];
  for (var i = 0; i < rows.length; i++) {
    if (rows[i].harness === harness && rows[i].status !== 'closed' && rows[i].messageCount > 0) return rows[i];
  }
  return null;
}

function acpPermissionHtml(p) {
  var desc = p.description || '';
  if (!desc && p.subject) desc = acpSubjectText(p.subject);
  var html = '<div class="acp-perm"><div class="acp-perm-title">' + esc(p.title || acpText('CLI 请求权限', 'CLI requests permission')) + '</div>';
  if (desc) html += '<div class="acp-perm-desc">' + esc(desc) + '</div>';
  html += '<div class="acp-perm-actions">';
  (p.options || []).forEach(function(o) {
    var oid = o.optionId || o.id || '';
    var kind = String(o.kind || '');
    var cls = oid === 'switch_bypass' ? 'primary' : (kind.indexOf('allow') === 0 ? 'allow' : 'reject');
    html += '<button type="button" class="btn sm ' + cls + '" data-acp-permission="' + p.id + '" data-acp-option="' + esc(oid) + '">' + esc(o.name || oid || 'choose') + '</button>';
  });
  return html + '<button type="button" class="btn sm reject" data-acp-permission="' + p.id + '" data-acp-option="">' + esc(acpText('取消请求', 'Cancel request')) + '</button></div></div>';
}

function acpSubjectText(subject) {
  try {
    var bits = [];
    if (subject.title) bits.push(subject.title);
    if (subject.kind) bits.push('kind: ' + subject.kind);
    if (subject.rawInput) bits.push(JSON.stringify(subject.rawInput, null, 2).slice(0, 900));
    return bits.join('\n');
  } catch (e) { return ''; }
}

function acpOpenChat(taskId, harness, opts) {
  opts = opts || {};
  taskId = num(taskId || state.selectedTaskId);
  harness = harness || state.targetHarness || 'codex';
  if (!taskId) {
    logOp(acpText('请先选择任务', 'Select a task first'), true);
    return;
  }
  acpEnsureStyles();
  clearInterval(acpChatUi.timer);
  clearTimeout(acpChatUi.previewTimer);
  acpChatUi.chatId = 0;
  acpChatUi.taskId = taskId;
  acpChatUi.harness = harness;
  acpChatUi.detail = null;
  acpChatUi.taskDetail = null;
  acpChatUi.contextPreview = null;
  acpChatUi.contextError = '';
  acpChatUi.selectedSource = 'auto';
  acpChatUi.instruction = '';
  acpChatUi.draft = '';
  acpChatUi.phase = 'loading';
  var root = acpModalRoot();
  if (!root) return;
  root.classList.add('open');
  root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell" role="dialog" aria-modal="true"><div class="acp-empty">' + esc(acpText('正在读取客户端上下文…', 'Reading client context…')) + '</div></div>';
  riFetchTaskDetail(taskId).then(function(detail) {
    acpChatUi.taskDetail = detail;
    var existing = acpFindExistingChat(detail, harness);
    if (existing && !opts.forceTransfer) {
      acpClose();
      logOp(acpText('已恢复会话 #' + existing.id + '（可在左侧栏新建独立会话）', 'Resumed session #' + existing.id));
      cgOpenSessionInView(existing.id, harness, taskId);
    } else {
      acpChatUi.phase = 'transfer';
      acpRenderTransfer();
      acpPreviewContext();
    }
  }).catch(function(err) {
    acpRenderFatal(err.message || acpText('读取任务上下文失败', 'Failed to read task context'));
  });
}

function acpRenderFatal(message) {
  var root = acpModalRoot();
  if (!root) return;
  var retryBtn = acpChatUi.taskDetail ? '<button type="button" class="btn sm primary" data-acp-retry>' + esc(acpText('返回重试', 'Retry')) + '</button>' : '';
  root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell" role="dialog" aria-modal="true"><div class="acp-head"><div><div class="acp-title">' + esc(acpText('CLI 对话', 'CLI Chat')) + '</div></div><div class="acp-actions">' + (typeof uiModalBackHtml === 'function' ? uiModalBackHtml() : '') + retryBtn + '<button type="button" class="btn sm" data-acp-close>' + esc(acpText('关闭', 'Close')) + '</button></div></div><div class="acp-empty"><strong>' + esc(acpText('无法打开实时会话', 'Could not open interactive session')) + '</strong>' + esc(message || '') + '</div></div>';
}

function acpEvidenceSlotHtml() {
  var ev = (acpChatUi.contextPreview && acpChatUi.contextPreview.evidence) || null;
  var warnings = ev && ev.warnings && ev.warnings.length ? ev.warnings.join('；') : '';
  var badgeText = ev ? (ev.level === 'acp-transcript' ? acpText('真实对话', 'Transcript') : (ev.level === 'run-log' ? acpText('运行日志', 'Run Log') : acpText('看板兜底', 'Fallback'))) : '';
  var evidenceHtml = ev ? '<div class="acp-evidence"><div class="acp-evidence-main"><div class="acp-evidence-title">' + esc(acpEvidenceLabel(ev.level)) + '</div><div class="acp-evidence-sub">' + esc((ev.sourceHarness || 'auto') + ' · ' + (ev.messageCount || 0) + ' messages · ' + (ev.chars || 0) + ' chars') + (warnings ? '<br>' + esc(warnings) : '') + '</div></div><span class="chip ' + (ev.level === 'acp-transcript' ? 'green' : (ev.level === 'run-log' ? 'blue' : 'warn')) + '">' + esc(badgeText) + '</span></div>' : '<div class="acp-evidence"><div class="acp-evidence-main"><div class="acp-evidence-title" style="color:' + (acpChatUi.contextError ? 'var(--danger)' : 'var(--dim)') + '">' + esc(acpChatUi.contextError || acpText('正在分析可迁移上下文…', 'Analyzing transferable context…')) + '</div></div></div>';
  var preview = acpChatUi.contextPreview && acpChatUi.contextPreview.seed ? '<details class="acp-preview"><summary>' + esc(acpText('审计将注入的上下文（默认折叠，不会刷屏）', 'Audit the injected context (collapsed; does not flood the chat)')) + '</summary><pre>' + esc(acpChatUi.contextPreview.seed.slice(0, 5000)) + '</pre></details>' : '';
  return evidenceHtml + preview;
}

function acpPreviewContext() {
  if (!acpChatUi.taskDetail) return;
  acpChatUi.contextError = '';
  var seq = ++acpChatUi.previewSeq;
  acpPost('chat/context', {
    taskId: acpChatUi.taskId,
    harness: acpChatUi.harness,
    context: {source: acpChatUi.selectedSource, instruction: acpChatUi.instruction, budget: 64000}
  }, 12000).then(function(res) {
    if (seq !== acpChatUi.previewSeq) return;
    if (res.ok && res.body && res.body.ok) {
      acpChatUi.contextPreview = res.body;
    } else {
      acpChatUi.contextError = (res.body && res.body.error) || res.error || acpText('上下文预览失败', 'Context preview failed');
    }
    if (acpChatUi.phase === 'transfer') {
      var slot = $('acp-evidence-slot');
      if (slot) slot.innerHTML = acpEvidenceSlotHtml();
      else acpRenderTransfer();
    }
  }).catch(function(err) {
    if (seq !== acpChatUi.previewSeq) return;
    acpChatUi.contextError = (err && err.message) || acpText('上下文预览失败', 'Context preview failed');
    if (acpChatUi.phase === 'transfer') {
      var slot = $('acp-evidence-slot');
      if (slot) slot.innerHTML = acpEvidenceSlotHtml();
      else acpRenderTransfer();
    }
  });
}

function acpSchedulePreview() {
  clearTimeout(acpChatUi.previewTimer);
  acpChatUi.previewTimer = setTimeout(acpPreviewContext, 350);
}

function acpConnectChat(withContext) {
  if (acpChatUi.starting) return;
  acpChatUi.starting = true;
  var payload = {
    taskId: acpChatUi.taskId,
    harness: acpChatUi.harness,
    cwd: ($('wb-cwd') && $('wb-cwd').value) || cgState.cwd || '',
    permissionMode: ($('wb-perm') && $('wb-perm').value) || cgState.permissionMode || 'default'
  };
  if (withContext) {
    payload.context = {source: acpChatUi.selectedSource || 'auto', instruction: acpChatUi.instruction || ''};
    payload.forceSeed = !!acpChatUi.chatId;
  }
  acpPost('chat/open', payload, 20000).then(function(res) {
    acpChatUi.starting = false;
    if (!res.ok || !res.body || !res.body.ok) {
      acpRenderFatal((res.body && res.body.error) || res.error || acpText('打开会话失败', 'Failed to open chat'));
      return;
    }
    var chat = res.body.chat;
    acpClose();
    cgOpenSessionInView(chat.id, chat.harness, chat.taskId);
  }).catch(function(err) {
    acpChatUi.starting = false;
    acpRenderFatal((err && err.message) || acpText('打开会话失败', 'Failed to open chat'));
  });
}

function acpRenderTransfer() {
  var root = acpModalRoot();
  var detail = acpChatUi.taskDetail || {};
  var task = detail.task || {};
  if (!root) return;
  var opts = acpSourceOptions(detail).map(function(o) {
    return '<option value="' + esc(o.value) + '"' + (o.value === acpChatUi.selectedSource ? ' selected' : '') + '>' + esc(o.label) + '</option>';
  }).join('');
  root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell acp-transfer-shell" role="dialog" aria-modal="true">' +
    '<div class="acp-head"><div><div class="acp-title">#' + esc(task.id || acpChatUi.taskId) + ' ' + esc(task.title || '') + '</div><div class="acp-sub"><span class="chip violet">' + esc(acpChatUi.harness) + '</span><span>' + esc(acpText('上下文迁移前的确认', 'Confirm before context transfer')) + '</span></div></div><div class="acp-actions">' + (typeof uiModalBackHtml === 'function' ? uiModalBackHtml() : '') + '<button type="button" class="btn sm" data-acp-close>' + esc(acpText('关闭', 'Close')) + '</button></div></div>' +
    '<div class="acp-body"><div class="acp-setup"><h2>' + esc(acpText('把哪个客户端的现场接过来？', 'Which client context should continue?')) + '</h2><p>' + esc(acpText('优先使用真实对话转录；没有时使用真实运行日志；看板留言只作为兜底并明确标记。注入后它就是第一轮上下文，之后可在 AI 对话工作台里多轮追问。', 'Prefer real transcripts; fall back to real run logs; board notes are clearly marked. After injection it becomes turn 1 in the AI Chat workspace.')) + '</p>' +
    '<div class="acp-setup-card"><div><label for="acp-source">' + esc(acpText('上下文来源', 'Context source')) + '</label><select id="acp-source" data-acp-source>' + opts + '</select></div><div id="acp-evidence-slot">' + acpEvidenceSlotHtml() + '</div>' +
    '<div><label for="acp-transfer-instruction">' + esc(acpText('补充当前目标（可选）', 'Add current objective (optional)')) + '</label><textarea id="acp-transfer-instruction" class="tc-textarea" placeholder="' + esc(acpText('例如：从上次失败继续，不要重做已完成部分', 'Example: continue from the last failure; do not redo completed work')) + '">' + esc(acpChatUi.instruction || '') + '</textarea></div>' +
    '<div class="cc-actions"><button type="button" class="btn primary" data-acp-start-transfer>' + esc(acpText('注入上下文并进入对话', 'Inject context & open chat')) + '</button><button type="button" class="btn" data-acp-start-empty>' + esc(acpText('不注入，直接开始', 'Start without injection')) + '</button></div>' +
    '</div></div></div></div>';
}

/* ---------------- Safe Zero-Dependency Markdown Renderer ---------------- */
function cgInlineMd(raw) {
  var s = esc(raw);
  s = s.replace(/`([^`\n]+)`/g, '<code>$1</code>');
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  return s;
}

function cgRenderMarkdown(src, streaming) {
  var text = String(src || '').replace(/\r\n/g, '\n');
  var blocks = [];
  var idx = 0;
  // Close any unclosed fenced code block during live streaming so raw ``` never leaks.
  var fenceMatches = text.match(/```/g);
  if (fenceMatches && fenceMatches.length % 2 === 1) {
    text += '\n```';
  }
  text = text.replace(/```([a-zA-Z0-9_+-]*)\n([\s\S]*?)```/g, function(_, lang, code) {
    var token = '@@CGCODE_' + (idx++) + '@@';
    var cleanLang = esc(lang || 'text');
    var cleanCode = esc(code.replace(/\n$/, ''));
    blocks.push({
      token: token,
      html: '<div class="cg-code-wrap"><div class="cg-code-head"><span>' + cleanLang + '</span><button type="button" class="cg-code-copy" data-cg-copy-code>' + esc(acpText('复制代码', 'Copy')) + '</button></div><pre><code>' + cleanCode + '</code></pre></div>'
    });
    return '\n' + token + '\n';
  });
  var lines = text.split('\n');
  var out = [];
  var inUl = false, inOl = false, inTable = false, tableHeadDone = false;
  function closeLists() {
    if (inUl) { out.push('</ul>'); inUl = false; }
    if (inOl) { out.push('</ol>'); inOl = false; }
    if (inTable) { out.push('</tbody></table>'); inTable = false; tableHeadDone = false; }
  }
  for (var i = 0; i < lines.length; i++) {
    var line = lines[i];
    var trimmed = line.trim();
    if (!trimmed) { closeLists(); continue; }
    if (/^@@CGCODE_\d+@@$/.test(trimmed)) {
      closeLists();
      out.push(trimmed);
      continue;
    }
    var h = trimmed.match(/^(#{1,4})\s+(.+)$/);
    if (h) {
      closeLists();
      var lvl = h[1].length;
      out.push('<h' + lvl + '>' + cgInlineMd(h[2]) + '</h' + lvl + '>');
      continue;
    }
    if (/^---+$/.test(trimmed)) {
      closeLists();
      out.push('<hr style="border:0;border-top:1px solid var(--line);margin:12px 0">');
      continue;
    }
    if (trimmed.indexOf('> ') === 0) {
      closeLists();
      out.push('<blockquote>' + cgInlineMd(trimmed.slice(2)) + '</blockquote>');
      continue;
    }
    if (trimmed.indexOf('|') === 0 && trimmed.lastIndexOf('|') > 0) {
      var cells = trimmed.slice(1, -1).split('|').map(function(c) { return c.trim(); });
      if (cells.every(function(c) { return /^:?-{2,}:?$/.test(c); })) continue;
      if (!inTable) {
        closeLists();
        inTable = true;
        tableHeadDone = false;
        out.push('<table><thead><tr>' + cells.map(function(c) { return '<th>' + cgInlineMd(c) + '</th>'; }).join('') + '</tr></thead><tbody>');
        tableHeadDone = true;
      } else {
        out.push('<tr>' + cells.map(function(c) { return '<td>' + cgInlineMd(c) + '</td>'; }).join('') + '</tr>');
      }
      continue;
    }
    var ul = trimmed.match(/^[-*]\s+(.+)$/);
    if (ul) {
      if (inOl) { out.push('</ol>'); inOl = false; }
      if (inTable) { out.push('</tbody></table>'); inTable = false; }
      if (!inUl) { out.push('<ul>'); inUl = true; }
      out.push('<li>' + cgInlineMd(ul[1]) + '</li>');
      continue;
    }
    var ol = trimmed.match(/^\d+\.\s+(.+)$/);
    if (ol) {
      if (inUl) { out.push('</ul>'); inUl = false; }
      if (inTable) { out.push('</tbody></table>'); inTable = false; }
      if (!inOl) { out.push('<ol>'); inOl = true; }
      out.push('<li>' + cgInlineMd(ol[1]) + '</li>');
      continue;
    }
    closeLists();
    out.push('<p>' + cgInlineMd(line) + '</p>');
  }
  closeLists();
  var html = out.join('');
  blocks.forEach(function(b) { html = html.replace(b.token, b.html); });
  if (streaming) html += '<span class="cg-cursor"></span>';
  return '<div class="cg-md">' + html + '</div>';
}

/* ---------------- ChatGPT-Style Workspace (#view-chat) ---------------- */
function cgChatHarnesses() {
  var items = (state.harnesses && state.harnesses.items) || [];
  return items.filter(function(h) { return h.supportsChat || h.supportsAcp || (h.supportsExec && h.kind === 'cli'); });
}

function cgHarnessTag(h) {
  return h.supportsApiStream ? 'API' : (h.available ? (h.supportsAcp ? 'ACP' : 'CLI') : acpText('未安装', 'N/A'));
}

function cgHarnessIconHtml(id, label) {
  return typeof harnessIconTileHtml === 'function' ? harnessIconTileHtml(id, 'cg-harness-ico', label) : '';
}

function cgRenderHarnessPicker(items, selected) {
  var trigger = $('cg-harness-trigger'), menu = $('cg-harness-menu');
  if (!trigger || !menu) return;
  var active = items.find(function(h) { return h.id === selected; }) || items[0] || {id: selected || 'unknown', label: selected || 'CLI'};
  var tag = cgHarnessTag(active);
  trigger.innerHTML = '<span class="cg-harness-current">' + cgHarnessIconHtml(active.id, active.label) +
    '<span class="cg-harness-name">' + esc(active.label || active.id) + '</span><span class="cg-harness-tag">' + esc(tag) + '</span></span>' +
    '<svg class="cg-harness-chevron" viewBox="0 0 16 16" aria-hidden="true"><path d="M6 3.5 10.5 8 6 12.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  trigger.disabled = !!cgState.sending;
  trigger.title = cgState.chatId
    ? acpText('切换目标客户端（保留当前会话进度，可选择是否连带上下文切换）', 'Switch destination client (preserves current session; optionally carry context)')
    : acpText('选择目标客户端', 'Select destination client');
  menu.innerHTML = items.map(function(h) {
    var on = h.id === selected;
    return '<button type="button" class="cg-harness-option' + (on ? ' active' : '') + '" role="option" aria-selected="' + on + '" data-cg-harness-choice="' + esc(h.id) + '">' +
      cgHarnessIconHtml(h.id, h.label) + '<span class="cg-harness-name">' + esc(h.label || h.id) + '</span><span class="cg-harness-tag">' + esc(cgHarnessTag(h)) + '</span></button>';
  }).join('');
}

function cgCloseHarnessPicker() {
  var picker = $('cg-harness-picker'), menu = $('cg-harness-menu'), trigger = $('cg-harness-trigger');
  if (menu) menu.hidden = true;
  if (picker) picker.classList.remove('open');
  if (trigger) trigger.setAttribute('aria-expanded', 'false');
}

function cgToggleHarnessPicker(forceOpen) {
  var picker = $('cg-harness-picker'), menu = $('cg-harness-menu'), trigger = $('cg-harness-trigger');
  if (!picker || !menu || !trigger || trigger.disabled) return;
  var open = forceOpen === true ? true : menu.hidden;
  menu.hidden = !open;
  picker.classList.toggle('open', open);
  trigger.setAttribute('aria-expanded', String(open));
  if (open) {
    var current = menu.querySelector('.cg-harness-option.active') || menu.querySelector('.cg-harness-option');
    if (current) current.focus();
  }
}

function cgApplyHarnessChoice(nextHarness) {
  if (!nextHarness) return;
  var curHarness = (cgState.detail && cgState.detail.harness) || cgState.harness;
  if (cgState.chatId) {
    if (nextHarness !== curHarness) cgOpenSwitchHarnessModal(nextHarness);
    cgRenderSelectors();
    return;
  }
  cgState.harness = nextHarness;
  cgState.model = '';
  cgState.effort = '';
  cgState.permissionMode = 'default';
  cgLoadModels(cgState.harness);
  cgRenderSelectors();
  cgRenderHeader();
}

function cgHarnessAvatarHtml(harness) {
  var id = canonicalHarnessId(harness) || inferHarnessFromActor(harness) || 'unknown', label = harnessShortLabel(id, harness || 'CLI');
  return '<span class="cg-avatar" style="--hc:' + esc(harnessColor(id)) + '" role="img" aria-label="' + esc(label) + '" title="' + esc(label) + '">' + harnessIconTileHtml(id, 'cg-avatar-ico') + '</span>';
}

function cgPickDefaultHarness() {
  var list = cgChatHarnesses();
  var preferred = ['codex', 'claude-code', 'devin', 'codebuddy', 'agy', 'opencode', 'gemini-cli', 'aider'];
  for (var i = 0; i < preferred.length; i++) {
    var h = list.find(function(x) { return x.id === preferred[i] && x.available; });
    if (h) return h.id;
  }
  return (list[0] && list[0].id) || 'codex';
}

function cgBypassModeFor(harness) {
  var h = String(harness || '').toLowerCase();
  if (h === 'devin') return 'dangerous';
  if (h === 'claude-code' || h === 'codebuddy') return 'bypassPermissions';
  if (h === 'opencode') return 'auto';
  if (h === 'gemini-cli') return 'yolo';
  if (h === 'aider') return 'yes';
  return 'bypass';
}

function cgIsBypass(mode, harness) {
  var m = String(mode || '').trim().toLowerCase();
  var h = String(harness !== undefined ? harness : cgState.harness || '').trim().toLowerCase();
  if (h === 'opencode' && m === 'auto') return true;
  return ['bypass', 'dangerous', 'bypasspermissions', 'danger-full-access', 'yolo', 'full-auto', 'yes'].indexOf(m) >= 0;
}

function cgIconSvg(name) {
  var paths = {
    menu: '<path d="M3 4.5h10M3 8h10M3 11.5h10"/>', panel: '<rect x="2.5" y="3" width="11" height="10" rx="1.8"/><path d="M9.5 3v10"/>',
    close: '<path d="M4 4l8 8M12 4l-8 8"/>', send: '<path d="M8 13V3.2M4.2 7 8 3.2 11.8 7"/>',
    stop: '<rect x="4.3" y="4.3" width="7.4" height="7.4" rx="1.2" fill="currentColor" stroke="none"/>', bolt: '<path d="M8.8 2.2 4.2 8.7h3l-.8 5.1 5.4-7.2h-3z"/>',
    copy: '<rect x="5.5" y="5.5" width="7.5" height="7.5" rx="1.4"/><path d="M10.5 5.5V4a1.4 1.4 0 0 0-1.4-1.4H4A1.4 1.4 0 0 0 2.6 4v5.1A1.4 1.4 0 0 0 4 10.5h1.5"/>',
    check: '<path d="M3.5 8.5 6.5 11.5 12.5 4.8"/>',
    edit: '<path d="M11.3 2.7a1.5 1.5 0 0 1 2.1 2.1L5.8 12.4l-2.9.7.7-2.9z"/>',
    resend: '<path d="M13 8a5 5 0 1 1-1.3-3.4M13 2.8v2.7h-2.7"/>',
    toInput: '<path d="M7.5 4.5 4 8l3.5 3.5M4.5 8H11a2.5 2.5 0 0 1 2.5 2.5v2"/>'
  };
  return '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">' + (paths[name] || '') + '</svg>';
}

function cgMountWorkspace() {
  acpEnsureStyles();
  cgState.mounted = true;
  var root = $('chat-workspace-root');
  if (!root) return;
  if (!cgState.chatId && !cgState.taskId) {
    try {
      var savedChatId = num(localStorage.getItem('flowops.cockpit.chatId'));
      if (savedChatId > 0) {
        cgState.chatId = savedChatId;
        cgState.draftKey = 'chat:' + savedChatId;
      }
    } catch (e) {}
  }
  if (!cgState.harness) cgState.harness = cgPickDefaultHarness();
  if (!cgState.cwd) {
    var wts = (state.harnesses && state.harnesses.worktrees) || [];
    cgState.cwd = (wts[0] && wts[0].path) || '';
  }
  if (!cgState.rightPaneTouched && window.matchMedia && window.matchMedia('(max-width:1180px)').matches) cgState.rightCollapsed = true;
  if (!root.querySelector('.cg-main')) {
    cgBuildShell(root);
  }
  cgLoadModels(cgState.harness);
  cgRenderSelectors();
  cgRenderHeader();
  cgRenderSidebar();
  cgRenderThread();
  cgRefreshList(true);
  cgRefreshSources(false);
  if (cgState.chatId) {
    cgState.autoReconnectChatId = num(cgState.chatId);
    cgRefreshDetail();
  }
  cgSchedulePoll();
}

function cgUnmountWorkspace() {
  cgState.mounted = false; clearTimeout(cgState.pollTimer); cgState.pollTimer = 0;
  clearInterval(acpChatUi.timer); clearTimeout(acpChatUi.previewTimer); acpChatUi.timer = 0;
}

function cgBuildShell(root) {
  root.classList.toggle('sidebar-collapsed', !!cgState.sidebarCollapsed);
  root.classList.toggle('right-collapsed', !!cgState.rightCollapsed);
  root.innerHTML =
    '<aside class="cg-side">' +
      '<div class="cg-side-top">' +
        '<button type="button" class="btn primary" id="cg-new-chat">' + gatewayIcon('plus') + esc(acpText('新建对话', 'New chat')) + '</button>' +
        '<input id="cg-sess-search" value="' + esc(cgState.search) + '" placeholder="' + esc(acpText('搜索历史会话…', 'Search sessions…')) + '">' +
        '<div id="cg-history-clients" class="client-filters" role="group" aria-label="' + esc(acpText('按客户端筛选历史对话', 'Filter chat history by client')) + '"></div>' +
        '<div class="cg-list-label">' + esc(acpText('最近对话', 'Recent conversations')) + '</div>' +
      '</div>' +
      '<div class="cg-side-list" id="cg-sess-list"><div class="empty">' + gatewayEmptyIcon('chat') + esc(acpText('暂无对话，点击上方新建', 'No chats yet')) + '</div></div>' +
      '<div class="cg-pager" id="cg-sess-pager" hidden></div>' +
    '</aside>' +
    '<div class="cg-main">' +
      '<header class="cg-head">' +
        '<div class="cg-head-left">' +
          '<button type="button" class="btn sm" id="cg-toggle-side" title="' + esc(acpText('折叠会话列表', 'Toggle sessions')) + '">' + gatewayIcon('panel-left') + '</button>' +
          '<span class="cg-target-label" id="cg-target-label">' + esc(acpText('目标客户端', 'Destination')) + '</span><div class="cg-harness-picker" id="cg-harness-picker"><button type="button" class="cg-harness-trigger" id="cg-harness-trigger" aria-haspopup="listbox" aria-expanded="false" aria-labelledby="cg-target-label cg-harness-trigger"></button><div class="cg-harness-menu" id="cg-harness-menu" role="listbox" hidden></div></div><select id="cg-harness-sel" class="cg-cli-select" hidden tabindex="-1" aria-hidden="true"></select>' +
          '<span id="cg-task-pill"></span>' +
          '<span id="cg-status-pill"></span>' +
          '<span id="cg-usage-pill" class="chip" style="display:none"></span>' +
        '</div>' +
        '<div class="cg-head-right">' +
          '<button type="button" class="btn sm" id="cg-btn-reconnect" data-cg-reconnect title="' + esc(acpText('重新连接当前 CLI 会话（超时断联时可一键修复）', 'Reconnect current CLI session')) + '">' + esc(acpText('重连', 'Reconnect')) + '</button>' +
          '<button type="button" class="btn sm" id="cg-btn-inject" title="' + esc(acpText('注入任务上下文', 'Inject task context')) + '">' + esc(acpText('注入任务', 'Task')) + '</button>' +
          '<button type="button" class="btn sm" id="cg-btn-fork" title="' + esc(acpText('分叉或切换 CLI', 'Fork or switch CLI')) + '">' + esc(acpText('分叉', 'Fork')) + '</button>' +
          '<button type="button" class="btn sm" id="cg-btn-term" title="' + esc(acpText('在独立终端接续', 'Open in terminal')) + '">' + esc(acpText('终端', 'Term')) + '</button>' +
          '<button type="button" class="btn sm" id="cg-btn-diff" title="' + esc(acpText('查看工作区 Diff', 'Workspace Diff')) + '">' + esc(acpText('Diff', 'Diff')) + '</button>' +
          '<button type="button" class="btn sm" id="cg-btn-copy" title="' + esc(acpText('复制完整对话', 'Copy transcript')) + '">' + esc(acpText('复制', 'Copy')) + '</button>' +
          '<button type="button" class="btn sm" id="cg-toggle-right" title="' + esc(acpText('展开/收起右侧交接池', 'Toggle right panel')) + '">' + cgIconSvg('panel') + '</button>' +
        '</div>' +
      '</header>' +
      '<div id="cg-banner-host"></div>' +
      '<div class="cg-thread-wrap" id="cg-thread-wrap">' +
        '<div class="cg-thread" id="cg-thread"></div>' +
      '</div>' +
      '<button type="button" class="btn sm cg-scroll-btn" id="cg-scroll-bottom" style="display:none">↓ ' + esc(acpText('回到底部', 'Scroll to bottom')) + '</button>' +
      '<div class="cg-connect-overlay" id="cg-connect-overlay" hidden></div>' +
      '<div id="cg-perm-host" style="padding:0 20px"></div>' +
      '<div class="cg-composer-wrap">' +
        '<div class="cg-composer">' +
          '<div id="cg-attach-bar" class="cg-attach-bar" style="display:none"></div>' +
          '<textarea id="cg-input" rows="2" placeholder="' + esc(acpText('输入交接意图或追问给目标 CLI… Enter 发送，Shift+Enter 换行', 'Describe handoff intent or message the CLI… Enter to send')) + '"></textarea>' +
          '<div class="cg-composer-bar">' +
            '<div class="cg-controls">' +
              '<select id="cg-model-sel" title="Model"></select>' +
              '<select id="cg-effort-sel" title="Effort" style="display:none"></select>' +
              '<select id="cg-perm-sel" title="Permission / Sandbox"></select>' +
              '<button type="button" class="btn sm cg-bypass-btn off" id="cg-bypass-toggle" aria-pressed="false" title="' + esc(acpText('Bypass 当前已关闭（需确认权限）。点击一键开启免确认自动放行', 'Bypass is OFF (approval required). Click to enable auto-approve')) + '">' + cgIconSvg('bolt') + '<span class="cg-bypass-dot"></span><span>' + esc(acpText('Bypass 已关闭', 'Bypass OFF')) + '</span></button>' +
              '<select id="cg-cwd-sel" title="Worktree / CWD"></select>' +
            '</div>' +
            '<div class="cg-send-group">' +
              '<span id="cg-send-progress" class="cg-send-progress" style="display:none"></span>' +
              '<button type="button" class="cg-send-btn" id="cg-send-btn" title="Send">' + cgIconSvg('send') + '</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
      '</div>' +
    '</div>' +
    '<aside class="cg-right-pane">' +
      '<div class="cg-rtabs"><div class="cg-rtab-group">' +
        '<button type="button" class="cg-rtab" data-cg-rtab="sources">' + esc(acpText('客户端会话池', 'Sessions')) + '</button>' +
        '<button type="button" class="cg-rtab" data-cg-rtab="context">' + esc(acpText('上下文审计', 'Context')) + '</button>' +
        '<button type="button" class="cg-rtab" data-cg-rtab="compress">' + esc(acpText('上下文压缩', 'Compress')) + '</button>' +
        '<button type="button" class="cg-rtab" data-cg-rtab="diff">' + esc(acpText('变更 Diff', 'Diff')) + '</button>' +
      '</div><button type="button" class="btn sm" id="cg-close-right" title="' + esc(acpText('收起右侧面板', 'Close right panel')) + '">' + cgIconSvg('close') + '</button></div>' +
      '<div class="cg-rpanel" id="cg-rpanel-sources">' +
        '<div id="ci-index-bar"></div>' +
        '<div class="cg-src-toolbar">' +
          '<div class="cg-src-row cg-src-heading"><span class="cg-list-label">' + esc(acpText('最近客户端任务', 'Recent client tasks')) + '</span><button type="button" class="btn sm" id="cg-src-refresh">' + esc(acpText('重新扫描', 'Rescan')) + '</button></div>' +
          '<div class="client-filters" id="cg-source-clients" role="group" aria-label="' + esc(acpText('按客户端筛选来源任务', 'Filter source tasks by client')) + '"></div>' +
          '<div class="cg-src-row"><input id="cg-src-q" value="' + esc(cgState.sourceSearch) + '" placeholder="' + esc(acpText('搜索任务标题、目录或内容', 'Search task title, path, or conversation')) + '"></div>' +
          '<div class="cg-src-row cg-src-toggles"><label class="cg-src-check"><input type="checkbox" id="cg-src-proj"' + (cgState.sourceProjectOnly ? ' checked' : '') + '> ' + esc(acpText('仅当前项目', 'This project')) + '</label>' +
            '<label class="cg-src-check" id="cg-src-match-label" hidden><input type="checkbox" id="cg-src-match"> ' + esc(acpText('仅关联任务', 'Task matches only')) + '</label></div>' +
        '</div>' +
        '<div class="cg-src-list" id="cg-src-list"><div class="empty">' + esc(acpText('正在扫描各客户端任务…', 'Scanning client tasks…')) + '</div></div>' +
        '<div class="cg-pager" id="cg-src-pager" hidden></div>' +
      '</div>' +
      '<div class="cg-rpanel" id="cg-rpanel-context">' +
        '<div class="cg-ctx-panel" id="cg-ctx-audit"></div>' +
      '</div>' +
      '<div class="cg-rpanel" id="cg-rpanel-compress"></div>' +
      '<div class="cg-rpanel" id="cg-rpanel-diff">' +
        '<div class="cg-diff-pane" style="flex:1">' +
          '<div class="cg-diff-head"><span>' + esc(acpText('工作区变更 (Git Diff)', 'Workspace Diff')) + '</span><div style="display:flex;gap:5px"><button type="button" class="btn sm" id="cg-diff-ask">' + esc(acpText('引用追问', 'Ask')) + '</button><button type="button" class="btn sm" id="cg-diff-refresh" title="' + esc(acpText('刷新差异', 'Refresh diff')) + '">' + gatewayIcon('refresh') + '</button></div></div>' +
          '<div class="cg-diff-files" id="cg-diff-files"></div>' +
          '<div class="cg-diff-body" id="cg-diff-body"></div>' +
        '</div>' +
      '</div>' +
    '</aside>';
  cgRenderSelectors();
  cgRenderHeader();
  cgRenderSidebar();
  cgRenderSources();
  cgRenderRightTabs();
  cgRenderAttachBar();
  cgSyncChromeButtons();
  $('cg-input').value = cgState.draftText;
  cgRenderThread();
}

function cgSyncChromeButtons() {
  var sBtn = $('cg-toggle-side'), rBtn = $('cg-toggle-right'), dBtn = $('cg-btn-diff');
  if (sBtn) { var sOn = !cgState.sidebarCollapsed; sBtn.classList.toggle('active', sOn); sBtn.setAttribute('aria-pressed', String(sOn)); }
  if (rBtn) { var rOn = !cgState.rightCollapsed; rBtn.classList.toggle('active', rOn); rBtn.setAttribute('aria-pressed', String(rOn)); }
  if (dBtn) { var dOn = !cgState.rightCollapsed && cgState.rightTab === 'diff'; dBtn.classList.toggle('active', dOn); dBtn.setAttribute('aria-pressed', String(dOn)); }
}

function cgRenderSelectors() {
  var hSel = $('cg-harness-sel');
  if (hSel) {
    var items = cgChatHarnesses();
    var hVal = cgState.harness || cgPickDefaultHarness();
    hSel.innerHTML = items.map(function(h) {
      var tag = cgHarnessTag(h);
      return '<option value="' + esc(h.id) + '"' + (h.id === hVal ? ' selected' : '') + '>' + esc((h.label || h.id) + ' [' + tag + ']') + '</option>';
    }).join('');
    cgState.harness = hSel.value || hVal;
    hSel.disabled = !!cgState.sending;
    hSel.title = cgState.chatId
      ? acpText('切换目标客户端（保留当前会话进度，可选择是否连带上下文切换）', 'Switch destination client (preserves current session; optionally carry context)')
      : acpText('选择目标客户端', 'Select destination client');
    cgRenderHarnessPicker(items, cgState.harness || hVal);
  }
  var spec = cgChatHarnesses().find(function(x) { return x.id === cgState.harness; }) || {};
  var mSel = $('cg-model-sel');
  if (mSel) {
    var models = cgState.modelsByHarness[cgState.harness] || [];
    var curM = cgState.model || spec.effectiveModel || spec.configuredModel || '';
    var opts = '<option value="">' + esc(acpText('默认模型', 'Default model') + (curM ? ' (' + curM + ')' : '')) + '</option>';
    models.forEach(function(m) {
      var id = typeof m === 'string' ? m : (m.id || m.name || '');
      var lbl = typeof m === 'string' ? m : (m.label || m.name || id);
      if (!id) return;
      opts += '<option value="' + esc(id) + '"' + (id === cgState.model ? ' selected' : '') + '>' + esc(lbl) + '</option>';
    });
    if (cgState.model && !models.some(function(m) { return (typeof m === 'string' ? m : m.id) === cgState.model; })) {
      opts += '<option value="' + esc(cgState.model) + '" selected>' + esc(cgState.model) + '</option>';
    }
    mSel.innerHTML = opts;
  }
  var eSel = $('cg-effort-sel');
  if (eSel) {
    var caps = spec.capabilities || {};
    var effs = caps.defaultEfforts || [];
    if (caps.supportsEffort && effs.length) {
      eSel.style.display = '';
      var curE = cgState.effort || spec.configuredEffort || '';
      eSel.innerHTML = '<option value="">' + esc(acpText('默认档位', 'Effort')) + '</option>' +
        effs.map(function(e) { return '<option value="' + esc(e) + '"' + (e === curE ? ' selected' : '') + '>' + esc(e) + '</option>'; }).join('');
    } else {
      eSel.style.display = 'none';
    }
  }
  var pSel = $('cg-perm-sel');
  if (pSel) {
    var perms = ((spec.capabilities || {}).permissions) || [];
    if (!perms.length) perms = [{id:'default', labelZh:'默认权限', labelEn:'Default'}];
    var curP = cgState.permissionMode || spec.configuredPermission || 'default';
    pSel.innerHTML = perms.map(function(p) {
      var lbl = acpText(p.labelZh || p.id, p.labelEn || p.id);
      return '<option value="' + esc(p.id) + '"' + (p.id === curP ? ' selected' : '') + '>' + esc(short(lbl, 26)) + '</option>';
    }).join('');
    var byBtn = $('cg-bypass-toggle');
    if (byBtn) {
      var on = cgIsBypass(curP, cgState.harness);
      byBtn.classList.toggle('on', on);
      byBtn.classList.toggle('off', !on);
      byBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      byBtn.title = on
        ? acpText('Bypass 免确认自动放行已开启：CLI 将自动执行文件修改与命令。点击切回默认权限', 'Bypass auto-approve is ON. Click to switch back to default permissions')
        : acpText('Bypass 当前已关闭（需确认权限）。点击一键开启免确认自动放行', 'Bypass is OFF (approval required). Click to enable auto-approve');
      byBtn.innerHTML = cgIconSvg('bolt') + '<span class="cg-bypass-dot"></span><span>' + esc(on ? acpText('Bypass 已开启', 'Bypass ON') : acpText('Bypass 已关闭', 'Bypass OFF')) + '</span>';
    }
    var compEl = document.querySelector('.cg-composer');
    if (compEl) compEl.classList.toggle('bypass-active', cgIsBypass(curP, cgState.harness));
  }
  var cSel = $('cg-cwd-sel');
  if (cSel) {
    var wts = (state.harnesses && state.harnesses.worktrees) || [];
    var html = wts.map(function(w) {
      return '<option value="' + esc(w.path) + '"' + (w.path === cgState.cwd ? ' selected' : '') + '>' + esc(w.name) + '</option>';
    }).join('');
    if (cgState.cwd && !wts.some(function(w) { return w.path === cgState.cwd; })) {
      html = '<option value="' + esc(cgState.cwd) + '" selected>' + esc(short(cgState.cwd, 26)) + '</option>' + html;
    }
    cSel.innerHTML = html;
  }
}

function cgLoadModels(harness) {
  if (!harness || cgState.modelsByHarness[harness]) return;
  postBoard('harnesses/models', {harness: harness, cwd: cgState.cwd || ''}, 10000).then(function(res) {
    if (res.ok && res.body && Array.isArray(res.body.models)) {
      cgState.modelsByHarness[harness] = res.body.models;
      if (cgState.mounted && cgState.harness === harness) cgRenderSelectors();
    }
  });
}

function cgRenderPager(el, page, pageSize, total, attr) {
  if (!el) return;
  var tot = Math.max(0, num(total)), size = Math.max(1, num(pageSize) || 20);
  var pages = Math.max(1, Math.ceil(tot / size)), cur = Math.min(pages, Math.max(1, num(page) || 1));
  if (tot <= size) { el.hidden = true; el.innerHTML = ''; return; }
  el.hidden = false;
  el.innerHTML =
    '<button type="button" class="btn sm" ' + attr + '="' + (cur - 1) + '"' + (cur <= 1 ? ' disabled' : '') + ' aria-label="' + esc(acpText('上一页', 'Prev')) + '">‹</button>' +
    '<span class="cg-pager-info">' + cur + ' / ' + pages + ' · ' + esc(acpText('共 ' + tot + ' 条', tot + ' total')) + '</span>' +
    '<button type="button" class="btn sm" ' + attr + '="' + (cur + 1) + '"' + (cur >= pages ? ' disabled' : '') + ' aria-label="' + esc(acpText('下一页', 'Next')) + '">›</button>';
}

function cgRefreshList(autoSelect) {
  var q = new URLSearchParams({limit: cgState.chatPageSize, offset: (cgState.chatPage - 1) * cgState.chatPageSize});
  if (cgState.search.trim()) q.set('q', cgState.search.trim());
  if (cgState.historyClient) q.set('client', cgState.historyClient);
  fetchJson('/_board/api/chat/list?' + q.toString(), {headers:headers()}, 7000).then(function(res) {
    if (!res.ok || !res.body || !res.body.ok) return;
    cgState.chats = (res.body.items || []).sort(cgRecentFirst);
    cgState.chatTotal = num(res.body.total != null ? res.body.total : cgState.chats.length);
    var maxPage = Math.max(1, Math.ceil(cgState.chatTotal / cgState.chatPageSize));
    if (cgState.chatPage > maxPage) { cgState.chatPage = maxPage; return cgRefreshList(false); }
    var nb = $('nb-chats');
    if (nb && !cgState.search.trim() && !cgState.historyClient) nb.textContent = cgState.chatTotal;
    if (autoSelect && !cgState.chatId && !cgState.taskId && !cgState.attachments.length && !(($('cg-input') || {}).value || '').trim() && cgState.chats.length) {
      cgSelectSession(cgState.chats[0].id);
    }
    cgRenderSidebar();
  });
}

function cgRenderSidebar() {
  var list = $('cg-sess-list');
  if (!list) return;
  var known = cgChatHarnesses().map(function(h) { return clientFamilyOf(h.id); }).concat((cgState.chats || []).map(function(c) { return clientFamilyOf(c.harness); }));
  renderClientFilters($('cg-history-clients'), known, cgState.historyClient);
  var rows = cgState.chats || [];
  cgRenderPager($('cg-sess-pager'), cgState.chatPage, cgState.chatPageSize, cgState.chatTotal, 'data-cg-chat-page');
  if (!rows.length) {
    list.innerHTML = '<div class="empty">' + gatewayEmptyIcon('chat') + esc(acpText('暂无匹配会话', 'No sessions found')) + '</div>';
    return;
  }
  list.innerHTML = rows.map(function(c) {
    var active = num(c.id) === num(cgState.chatId) ? ' active' : '';
    var client = clientFamilyLabel(clientFamilyOf(c.harness));
    var title = c.title || (c.taskId ? ('#' + c.taskId + ' ' + (c.taskTitle || 'Task')) : acpText('新对话', 'New chat'));
    var preview = String(c.lastMessage || '').replace(/\s+/g, ' ').trim() || acpText('还没有消息，点击继续这次交接', 'No messages yet — open to continue this handoff');
    var pulse = c.running ? '<span class="cg-pulse"></span>' : '';
    var tag = client + (c.taskId ? (' · #' + c.taskId) : '');
    var state = c.running ? acpText('进行中', 'live') : ((c.disconnected || c.status === 'interrupted') ? acpText('待连接', 'offline') : (c.status === 'error' ? acpText('错误', 'error') : ''));
    return '<div class="cg-sess' + active + '" data-cg-sess="' + c.id + '">' +
      harnessIconTileHtml(clientFamilyOf(c.harness) === 'other' ? 'unknown' : clientFamilyOf(c.harness)) +
      '<div class="cg-sess-body"><div class="cg-sess-top"><div class="cg-sess-title" title="' + esc(client + ' · ' + title) + '">' + esc(title) + '</div><span class="cg-sess-time">' + esc(cgCompactTime(c.lastMessageAt || c.updatedAt)) + '</span></div>' +
      '<div class="cg-sess-preview" title="' + esc(preview) + '">' + esc(preview) + '</div>' +
      '<div class="cg-sess-meta">' + pulse + '<span class="cg-sess-tag">' + esc(tag) + '</span><span class="cg-sess-count">' + num(c.messageCount) + acpText(' 条', ' msgs') + '</span>' + (state ? '<span class="cg-sess-state">' + esc(state) + '</span>' : '') + '</div></div>' +
      '<button type="button" class="cg-sess-del" data-cg-del="' + c.id + '" title="' + esc(acpText('关闭会话', 'Close session')) + '">' + gatewayIcon('close') + '</button></div>';
  }).join('');
}

function cgRecentFirst(a, b) { return String(b.updatedAt || '').localeCompare(String(a.updatedAt || '')) || num(b.id) - num(a.id); }

function cgSwitchDraft(key) {
  if (key === cgState.draftKey) return;
  var input = $('cg-input');
  cgState.drafts[cgState.draftKey] = {text: input ? input.value : cgState.draftText, attachments: cgState.attachments};
  cgState.draftKey = key;
  var next = cgState.drafts[key] || {};
  cgState.draftText = next.text || '';
  cgState.attachments = next.attachments || [];
  if (input) { input.value = cgState.draftText; input.style.height = 'auto'; }
  cgRenderAttachBar();
}

function cgSelectSession(chatId, harness, taskId) {
  var selected = cgState.chats.find(function(c) { return num(c.id) === num(chatId); }) || {};
  var nextTask = num(taskId == null ? selected.taskId : taskId);
  var taskChanged = cgState.taskId !== nextTask;
  cgSwitchDraft('chat:' + chatId);
  cgState.chatId = num(chatId);
  cgPersistChatId(cgState.chatId);
  cgState.autoReconnectChatId = cgState.chatId; delete cgState.connectPromptDismissed[cgState.chatId];
  cgState.harness = harness || selected.harness || cgState.harness;
  cgState.taskId = nextTask;
  cgState.detail = num((cgState.detail || {}).id) === cgState.chatId ? cgState.detail : null;
  cgState.msgSigs = Object.create(null);
  cgState.renderedChatId = 0;
  cgRenderSidebar();
  cgRenderSelectors();
  cgRenderHeader();
  cgRenderThread();
  if (taskChanged) cgRefreshSources(false);
  else cgRenderSources();
  cgRefreshDetail();
}

function cgOpenSessionInView(chatId, harness, taskId) {
  cgSelectSession(chatId, harness, taskId);
  if (typeof switchView === 'function') switchView('chat');
  else cgMountWorkspace();
}

function cgTaskSource(taskId, task) {
  return {key: 'board_task:' + taskId, sourceType: 'board_task', sourceId: String(taskId), harness: task.activeHarness || 'board', title: '#' + taskId + ' ' + (task.title || '')};
}

function cgOpenTaskDraft(taskId, source) {
  var detailTask = (state.selectedDetail || {}).task || {};
  var task = num(detailTask.id) === taskId ? detailTask : (findTask(taskId) || {});
  cgSwitchDraft('task:' + taskId);
  cgState.chatId = 0;
  cgPersistChatId(0);
  cgState.taskId = taskId;
  cgState.detail = null;
  cgState.harness = cgPickDefaultHarness();
  cgState.model = '';
  cgState.permissionMode = 'default';
  cgState.effort = '';
  cgState.cwd = task.worktree || '';
  [cgTaskSource(taskId, task), source].forEach(function(item) {
    if (item && !cgState.attachments.some(function(a) { return a.key === item.key; })) cgState.attachments.push(item);
  });
  acpClose();
  switchView('chat');
  cgRenderAttachBar();
  var input = $('cg-input');
  if (input) input.focus();
}

function cgRefreshDetail() {
  if (!cgState.chatId) return;
  var reqChatId = num(cgState.chatId);
  fetchJson('/_board/api/chat/detail?id=' + encodeURIComponent(reqChatId), {headers:headers()}, 6000).then(function(res) {
    if (num(cgState.chatId) !== reqChatId) return;
    if (!res.ok || !res.body || !res.body.ok || !res.body.chat) {
      if (res.status === 404 || (res.body && res.body.ok === false)) {
        cgState.chatId = 0;
        cgState.detail = null;
        cgPersistChatId(0);
        cgRenderHeader();
        cgRenderThread();
        cgRefreshList(true);
      } else {
        // Transient disconnect/network error: keep state and retry polling so UI recovers automatically
        cgSchedulePoll(1500);
      }
      return;
    }
    var chat = res.body.chat;
    cgState.detail = chat;
    cgState.harness = chat.harness || cgState.harness;
    cgState.model = chat.model || '';
    cgState.permissionMode = chat.permissionMode || 'default';
    cgState.effort = chat.effort || '';
    cgState.cwd = chat.cwd || cgState.cwd;
    if (cgState.taskId !== num(chat.taskId)) {
      cgState.taskId = num(chat.taskId);
      cgRefreshSources(false);
    }
    cgLoadModels(cgState.harness);
    cgRenderSelectors();
    cgRenderHeader();
    cgRenderThread();
    cgRenderContextAudit();
    cgSchedulePoll();
    var autoId = cgState.autoReconnectChatId;
    if (autoId && autoId === num(chat.id)) {
      cgState.autoReconnectChatId = 0;
      if (cgShouldAutoReconnect(chat)) cgReconnectSession(chat.id, true);
    }
  });
}

function cgSchedulePoll(overrideMs) {
  clearTimeout(cgState.pollTimer);
  if (!cgState.mounted || document.hidden) return;
  var ps = cgState.detail && cgState.detail.meta && cgState.detail.meta.pendingSeed && cgState.detail.meta.pendingSeed.status;
  var running = !!(cgState.detail && (cgState.detail.running || cgState.detail.booting || cgState.detail.status === 'starting' || ps === 'pending' || ps === 'sending'));
  var delay = typeof overrideMs === 'number' ? overrideMs : (running ? 450 : 4000);
  cgState.pollTimer = setTimeout(function() {
    if (!cgState.mounted || document.hidden) return;
    if (cgState.chatId) cgRefreshDetail();
    if (running) cgRefreshList(false);
  }, delay);
}

function cgReconnectSession(chatId, isAuto) {
  var id = num(chatId);
  if (!id || cgState.reconnectingChatId === id) return;
  cgState.reconnectingChatId = id;
  cgState.reconnectAttemptedChatId = id;
  if (!isAuto) delete cgState.connectPromptDismissed[id];
  cgRenderHeader();
  acpPost('chat/open', {
    chatId: id, taskId: cgState.taskId || 0, harness: cgState.harness, cwd: cgState.cwd || '',
    model: cgState.model || '', permissionMode: cgState.permissionMode || 'default', effort: cgState.effort || ''
  }, 20000).then(function(res) {
    if (cgState.reconnectingChatId === id) cgState.reconnectingChatId = 0;
    if (!res.ok || !res.body || !res.body.ok) { cgRenderHeader(); logOp((res.body && res.body.error) || res.error || acpText('重连失败', 'Reconnect failed'), true); return; }
    cgMarkConnectMs(id); if (num(cgState.chatId) === id) { if (res.body.chat) cgState.detail = res.body.chat; else cgRefreshDetail(); cgRenderHeader(); cgRenderThread(); cgSchedulePoll(); }
    logOp(isAuto ? acpText('已自动恢复会话连接', 'Session connection auto-restored') : acpText('正在重新连接会话…', 'Reconnecting session…'));
  }).catch(function(err) {
    if (cgState.reconnectingChatId === id) cgState.reconnectingChatId = 0;
    cgRenderHeader();
    logOp((err && err.message) || acpText('重连失败', 'Reconnect failed'), true);
  });
}

function cgNeedsReconnect(chat) {
  if (!chat || chat.booting || chat.status === 'starting' || chat.status === 'closed') return false;
  if (chat.status === 'running' && !chat.processAlive) return true;
  if (chat.running) return false;
  if (chat.meta && chat.meta.chatEngine === 'cli-turn' && chat.canSend) return false;
  return !!(chat.disconnected || chat.status === 'interrupted' || chat.canSend === false);
}

function cgConnectPromptHtml(chat) {
  var last = cgActivityLabel(chat) || '--';
  return '<div class="cg-connect-card" role="dialog" aria-modal="false" aria-label="' + esc(acpText('会话连接提示', 'Session connection prompt')) + '">' +
    '<button type="button" class="cg-connect-dismiss" data-cg-connect-dismiss title="' + esc(acpText('先不连接', 'Not now')) + '">' + gatewayIcon('close') + '</button>' +
    '<div class="cg-connect-orb" aria-hidden="true"><i></i><b></b></div>' +
    '<div class="cg-connect-kicker">' + esc(acpText('连接休眠', 'Connection paused')) + '</div>' +
    '<h3>' + esc(acpText('会话还在，连接已休眠', 'The session is intact, but offline')) + '</h3>' +
    '<p>' + esc(acpText('历史对话已保留。超过 30 分钟未活动，为避免误唤醒后台客户端，这次不会自动重连。', 'History is preserved. After 30 minutes of inactivity the client is not auto-restarted.')) + '</p>' +
    '<div class="cg-connect-meta">' + esc(acpText('最近活跃 ', 'Last active ') + last + acpText(' · 30 分钟内再次打开会自动连接', ' · reopening within 30m auto-connects')) + '</div>' +
    '<div class="cg-connect-actions"><button type="button" class="btn primary" data-cg-reconnect>' + esc(acpText('立即快速连接', 'Connect now')) + '</button><button type="button" class="btn" data-cg-connect-dismiss>' + esc(acpText('先看看记录', 'Review history')) + '</button></div></div>';
}

function cgRenderConnectPrompt() {
  var host = $('cg-connect-overlay'); if (!host) return;
  var chat = cgState.detail, id = num(chat && chat.id);
  var busy = !!(chat && (chat.running || chat.booting || chat.status === 'starting')) || (id && cgState.reconnectingChatId === id);
  var show = !!(id && cgReconnectable(chat) && !busy && !cgState.connectPromptDismissed[id] && (!cgShouldAutoReconnect(chat) || cgState.reconnectAttemptedChatId === id));
  if (!show) { host.hidden = true; host.innerHTML = ''; delete host.dataset.chatKey; return; }
  if (host.dataset.chatKey !== String(id)) { host.dataset.chatKey = String(id); host.innerHTML = cgConnectPromptHtml(chat); } host.hidden = false;
}

function cgIsAuthError(msg) {
  var s = String(msg || '').toLowerCase();
  if (!s) return false;
  return /not logged in|auth login|requires login|unauthorized|invalid api key|api_key|api key|401|未登录|请先登录|认证|登录/.test(s);
}

function cgRenderHeader() {
  var chat = cgState.detail;
  var tp = $('cg-task-pill'), sp = $('cg-status-pill'), up = $('cg-usage-pill'), btn = $('cg-send-btn');
  if (tp) {
    if (chat && num(chat.taskId) > 0) {
      tp.innerHTML = '<span class="chip blue" title="' + esc(chat.taskTitle || '') + '">#' + esc(chat.taskId) + ' ' + esc(short(chat.taskTitle || 'Task', 22)) + '</span>';
    } else {
      tp.innerHTML = cgState.taskId
        ? '<span class="chip blue">' + esc(acpText('任务 #' + cgState.taskId, 'Task #' + cgState.taskId)) + '</span>'
        : '<span class="chip">' + esc(acpText('独立会话', 'Standalone')) + '</span>';
    }
  }
  if (sp) {
    if (!chat) {
      sp.innerHTML = '<span class="chip">' + esc(acpText('未创建', 'Ready')) + '</span>';
    } else {
      var cls = (chat.disconnected || chat.status === 'interrupted') ? 'warn' : (chat.status === 'ready' ? 'green' : ((chat.status === 'running' || chat.status === 'starting') ? 'blue' : (chat.status === 'error' ? 'red' : '')));
      var sidShort = chat.acpSessionId ? (' · ' + short(chat.acpSessionId, 10)) : '';
      var stLabel = (chat.disconnected && chat.status === 'ready') ? acpText('已断联（可续接）', 'Disconnected (resumable)') : (chat.status === 'interrupted' ? acpText('已中断（可续接）', 'Interrupted (resumable)') : acpStatusLabel(chat));
      sp.innerHTML = '<span class="chip ' + cls + '" title="' + esc(chat.lastError || '') + '">' + esc(stLabel + sidShort) + '</span>';
    }
  }
  var bannerHost = $('cg-banner-host');
  if (bannerHost) {
    var pendingSeed = (chat && chat.meta && chat.meta.pendingSeed) || null;
    if (chat && chat.status === 'error') {
      var errMsg = chat.lastError || acpText('会话连接异常或进程已退出', 'Session connection failed');
      var seedErr = pendingSeed && pendingSeed.status === 'error' && pendingSeed.error && pendingSeed.error !== errMsg ? (' · ' + pendingSeed.error) : '';
      var retryLastBtn = cgState.lastSentChatId === cgState.chatId && (cgState.lastSentText || cgState.lastSentAttachments.length) ? '<button type="button" class="btn sm" data-cg-retry-last>' + esc(acpText('重试上一条', 'Retry last')) + '</button>' : '';
      var loginBtn = (cgIsAuthError(errMsg + seedErr) && state.role === 'operator' && chat.harness)
        ? '<button type="button" class="btn sm primary" data-cg-cli-login="' + esc(chat.harness) + '">' + esc(acpText('立即登录并接入', 'Login & Connect')) + '</button>'
        : '';
      bannerHost.innerHTML = '<div class="cg-banner err"><div class="cg-banner-text"><b>' + esc(acpText('会话连接失败：', 'Connection error: ')) + '</b>' + esc(errMsg + seedErr) + '</div><div class="cg-banner-actions">' + loginBtn + retryLastBtn + '<button type="button" class="btn sm' + (loginBtn ? '' : ' primary') + '" data-cg-reconnect>' + esc(acpText('重新连接并继续', 'Reconnect & continue')) + '</button></div></div>';
    } else if (chat && cgNeedsReconnect(chat)) {
      var interrupted = chat.status === 'interrupted';
      var title = interrupted ? acpText('CLI 会话已中断：', 'CLI session interrupted: ') : acpText('底层 CLI 已断联：', 'CLI disconnected: ');
      var body = interrupted ? acpText('历史对话已保留；重连后可继续发送，不会新开空白会话。', 'History is preserved; reconnect to continue in this same session.') : acpText('历史对话已保留，可一键重连后继续交接。', 'History is preserved; reconnect to continue.');
      bannerHost.innerHTML = '<div class="cg-banner warn"><div class="cg-banner-text"><b>' + esc(title) + '</b>' + esc(body) + '</div><div class="cg-banner-actions"><button type="button" class="btn sm primary" data-cg-reconnect>' + esc(acpText('重新连接并继续', 'Reconnect & continue')) + '</button></div></div>';
    } else if (chat && (chat.status === 'starting' || chat.booting || (pendingSeed && (pendingSeed.status === 'pending' || pendingSeed.status === 'sending')))) {
      var actLbl = (chat.liveActivity && chat.liveActivity.label) || acpText('正在连接 CLI 会话并注入任务上下文，请稍候…', 'Connecting CLI session and injecting task context…');
      bannerHost.innerHTML = '<div class="cg-banner info"><div class="cg-banner-text">' + esc(actLbl) + '</div></div>';
    } else {
      bannerHost.innerHTML = '';
    }
  }
  if (up) {
    var usage = chat && chat.meta && chat.meta.usage;
    if (usage && (usage.input_tokens || usage.output_tokens || usage.total_cost_usd)) {
      var parts = [];
      if (usage.input_tokens) parts.push('in:' + usage.input_tokens);
      if (usage.output_tokens) parts.push('out:' + usage.output_tokens);
      if (usage.total_cost_usd) parts.push('$' + Number(usage.total_cost_usd).toFixed(4));
      up.textContent = parts.join(' · ');
      up.style.display = '';
    } else {
      up.style.display = 'none';
    }
  }
  if (btn) {
    var isRun = !!(chat && chat.running);
    var ps2 = chat && chat.meta && chat.meta.pendingSeed && chat.meta.pendingSeed.status;
    var isBusy = !!(cgState.sending || isRun || (chat && (chat.booting || chat.status === 'starting' || ps2 === 'pending' || ps2 === 'sending')));
    btn.classList.toggle('stop', isRun);
    btn.innerHTML = cgIconSvg(isRun ? 'stop' : 'send');
    var destination = chat && chat.harness || cgState.harness || cgPickDefaultHarness();
    btn.title = isRun ? acpText('停止生成', 'Stop') : acpText('发送给 ' + harnessShortLabel(destination), 'Send to ' + harnessShortLabel(destination));
    btn.setAttribute('aria-label', btn.title);
    btn.disabled = cgState.sending || (!!cgState.chatId && !chat);
    var prog = $('cg-send-progress');
    if (prog) {
      if (isBusy) {
        var act2 = (chat && chat.liveActivity) || {};
        var sec = act2.elapsedSec != null ? (' ' + act2.elapsedSec + 's') : '';
        var pLabel = cgState.sending
          ? acpText('发送中…', 'Sending…')
          : ((chat && (chat.booting || chat.status === 'starting'))
              ? acpText('连接中…', 'Connecting…')
              : (isRun ? acpText('回复中' + sec, 'Replying' + sec) : acpText('处理中…', 'Working…')));
        prog.innerHTML = '<i class="cg-spin"></i><span>' + esc(pLabel) + '</span>';
        prog.style.display = 'inline-flex';
      } else {
        prog.style.display = 'none';
        prog.innerHTML = '';
      }
    }
  }
  var rBtn = $('cg-btn-reconnect');
  if (rBtn) {
    var reconnecting = cgState.chatId && cgState.reconnectingChatId === num(cgState.chatId);
    var booting = !!(chat && (chat.status === 'starting' || chat.booting));
    var needRecon = !!(chat && (cgNeedsReconnect(chat) || chat.status === 'error'));
    rBtn.disabled = !cgState.chatId || reconnecting || booting || !!(chat && chat.running);
    rBtn.textContent = !cgState.chatId ? acpText('连接', 'Connect') : ((reconnecting || booting) ? acpText('连接中…', 'Connecting…') : (needRecon ? acpText('恢复连接', 'Reconnect') : acpText('重连', 'Reconnect')));
    rBtn.className = needRecon && !reconnecting && !booting ? 'btn sm primary' : 'btn sm';
  }
  var permHost = $('cg-perm-host');
  if (permHost) {
    var perms = (chat && chat.pendingPermissions) || [];
    permHost.innerHTML = perms.map(acpPermissionHtml).join('');
  }
  cgRenderConnectPrompt();
}

function cgIsAgentLaneMsg(m) { return !!(m && (m.role === 'assistant' || m.role === 'tool') && !(m.meta && m.meta.contextTransfer)); }
function cgThoughtFoldHtml(item) { return '<details class="cg-thought-fold"><summary><span class="cg-fold-ico thought" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M8 2.2 9.3 5.7 12.8 7 9.3 8.3 8 11.8 6.7 8.3 3.2 7 6.7 5.7z"/></svg></span><span class="cg-fold-tag thought">' + esc(acpText('思考过程', 'Thinking')) + '</span><span class="cg-fold-title">' + esc(short((item.content || '').replace(/\s+/g, ' ').trim(), 56)) + '</span><span class="cg-fold-chev" aria-hidden="true">›</span></summary><div class="cg-thought-body">' + cgRenderMarkdown(item.content || '', item.status === 'streaming') + '</div></details>'; }
function cgToolFoldHtml(item) { return '<details class="cg-tool-fold"><summary><span class="cg-fold-ico" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M4.5 5.5 7 8l-2.5 2.5M8.5 10.5h3"/></svg></span><span class="cg-fold-tag">' + esc(acpText('工具调用', 'Tool')) + '</span><span class="cg-fold-title">' + esc(short((item.content || '').split('\n')[0], 68)) + '</span><span class="cg-fold-chev" aria-hidden="true">›</span></summary><pre class="cg-tool-pre">' + esc(item.content || '') + '</pre></details>'; }
function cgPlanIcon(status) { var inner = status === 'completed' ? '<path d="M4 8.4 6.8 11 12 5.2"/>' : (status === 'in_progress' ? '<circle cx="8" cy="8" r="5"/><path d="M8 4.8v3.3l2.2 1.4"/>' : (status === 'cancelled' ? '<path d="M5 5l6 6M11 5l-6 6"/>' : '<circle cx="8" cy="8" r="3.7"/>')); return '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false">' + inner + '</svg>'; }
function cgPlanEntries(item) {
  var meta = (item.meta || {}).plan || {}, raw = meta.entries || meta.plan || [];
  if (!Array.isArray(raw) || !raw.length) raw = String(item.content || '').split('\n').map(function(line) {
    var clean = String(line || '').trim(), st = clean.charAt(0) === '☑' ? 'completed' : (clean.charAt(0) === '▶' ? 'in_progress' : (clean.charAt(0) === '×' ? 'cancelled' : 'pending'));
    return {text: clean.replace(/^[☑▶☐×✓◦•-]\s*/, '').trim(), status: st};
  });
  return raw.map(function(it) {
    if (typeof it === 'string') it = {content: it};
    var st = String((it && it.status) || 'pending').toLowerCase().replace(/[\s-]+/g, '_');
    if (st === 'done' || st === 'complete') st = 'completed'; if (st === 'active' || st === 'running' || st === 'inprogress') st = 'in_progress'; if (st === 'canceled') st = 'cancelled';
    return {text: String((it && (it.content || it.title || it.description)) || '').trim(), status: st};
  }).filter(function(x) { return !!x.text; });
}
function cgPlanCardsHtml(rows) {
  var entries = []; (rows || []).forEach(function(row) { entries = entries.concat(cgPlanEntries(row)); });
  if (!entries.length) return '';
  var done = entries.filter(function(x) { return x.status === 'completed'; }).length;
  var items = entries.map(function(x) { return '<div class="cg-plan-item ' + esc(x.status) + '"><span class="cg-plan-check">' + cgPlanIcon(x.status) + '</span><span class="cg-plan-text">' + esc(x.text) + '</span></div>'; }).join('');
  return '<section class="cg-plan-card" aria-label="' + esc(acpText('任务计划', 'Task plan')) + '"><div class="cg-plan-head"><span class="cg-plan-title">' + cgIconSvg('menu') + '<span>' + esc(acpText('任务计划', 'Task plan')) + '</span></span><span class="cg-plan-progress">' + done + '/' + entries.length + '</span></div><div class="cg-plan-list">' + items + '</div></section>';
}
function cgActivityTraceHtml(rows) {
  if (!rows || !rows.length) return '';
  var tools = 0, thoughts = 0, errs = 0, running = 0;
  rows.forEach(function(x) { if (x.role === 'tool') tools++; else thoughts++; var st = (String(x.status || '') + ' ' + String((x.meta || {}).toolStatus || '') + ' ' + String((((x.meta || {}).tool) || {}).status || '')).toLowerCase(); if (st.indexOf('error') >= 0 || st.indexOf('failed') >= 0) errs++; if (st.indexOf('streaming') >= 0 || st.indexOf('in_progress') >= 0 || st.indexOf('running') >= 0 || st.indexOf('pending') >= 0) running++; });
  var bits = []; if (tools) bits.push(tools + acpText(' 工具', ' tools')); if (thoughts) bits.push(thoughts + acpText(' 思考', ' thoughts')); if (errs) bits.push(errs + acpText(' 失败', ' failed'));
  var latest = rows[rows.length - 1] || {}, latestText = short((latest.content || '').split('\n')[0] || (latest.role === 'tool' ? acpText('工具调用', 'Tool') : acpText('思考过程', 'Thinking')), 58);
  var stateText = running ? acpText('进行中', 'running') : (errs ? acpText('有失败', 'failed') : acpText('已完成', 'done'));
  var items = rows.map(function(x) { return x.kind === 'thought' ? cgThoughtFoldHtml(x) : cgToolFoldHtml(x); }).join('');
  return '<details class="cg-activity-fold"><summary><span class="cg-activity-ico">' + cgIconSvg('bolt') + '</span><span class="cg-activity-title">' + esc(acpText('后台活动', 'Activity')) + '</span><span class="cg-activity-count">' + esc(bits.join(' · ') || String(rows.length)) + '</span><span class="cg-activity-latest' + (running ? ' running' : '') + '">' + esc((running ? acpText('正在：', 'Now: ') : acpText('最近：', 'Last: ')) + latestText) + '</span><span class="cg-activity-state' + (errs ? ' err' : '') + '">' + esc(stateText) + '</span><span class="cg-fold-chev" aria-hidden="true">›</span></summary><div class="cg-activity-body">' + items + '</div></details>';
}
function cgMessageNodeHtml(m, harness, opts) {
  opts = opts || {};
  var meta = m.meta || {};
  if (meta.contextTransfer) {
    var evd = meta.transferEvidence || {};
    var summary = acpText('上下文已注入', 'Context injected') + ' · ' + acpEvidenceLabel(evd.level) + (evd.sourceHarness ? ' · ' + evd.sourceHarness : '') + (evd.messageCount ? ' · ' + evd.messageCount + ' messages' : '');
    return '<div class="cg-bubble"><details><summary class="acp-transfer-summary">' + esc(summary) + '</summary><div style="margin:6px 0"><span class="chip green">' + esc(evd.level || 'transfer') + '</span></div><pre style="max-height:220px;overflow:auto;font:11px/1.5 var(--mono);white-space:pre-wrap">' + esc(m.content || '') + '</pre></details></div>';
  }
  var role = m.role === 'user' ? 'user' : (m.role === 'tool' ? 'tool' : (m.role === 'system' ? 'system' : 'assistant'));
  if (role === 'user') {
    var mid = String(m.id);
    if (cgState.editingMsgId && String(cgState.editingMsgId) === mid) {
      return '<div class="cg-msg-col user"><div class="cg-edit-box">' +
        '<textarea class="cg-edit-ta" data-cg-edit-ta="' + esc(mid) + '">' + esc(m.content || '') + '</textarea>' +
        '<div class="cg-edit-bar">' +
          '<span class="cg-edit-hint">' + esc(acpText('将回退此消息之后的对话并重新发送（Ctrl+Enter 发送）', 'Rolls back later turns and resends (Ctrl+Enter)')) + '</span>' +
          '<div class="cg-edit-acts">' +
            '<button type="button" class="cg-act-btn" data-cg-edit-cancel>' + esc(acpText('取消', 'Cancel')) + '</button>' +
            '<button type="button" class="cg-act-btn primary" data-cg-edit-submit="' + esc(mid) + '">' + cgIconSvg('resend') + '<span>' + esc(acpText('回退并重发', 'Rollback & Resend')) + '</span></button>' +
          '</div>' +
        '</div>' +
      '</div></div>';
    }
    var atts = meta.handoffAttachments || [];
    var attHtml = '';
    if (atts.length) {
      var pills = atts.map(function(a) {
        var coverage = cgContextCoverage(a.messageCount, a.totalMessageCount, a.truncated);
        var warnCls = (a.warning || a.truncated) ? ' warn' : '';
        return '<span class="cg-sent-ctx-pill' + warnCls + '" title="' + esc([a.harnessLabel || a.harness, a.title, coverage, a.warning].filter(Boolean).join(' · ')) + '">' +
          harnessBadgeHtml(a.harness, {compact:true}) +
          '<span class="cg-sent-ctx-pill-tit">' + esc(a.title || a.key || '') + '</span>' +
          (coverage ? '<span class="cg-sent-ctx-pill-cov">' + esc(coverage) + '</span>' : '') +
        '</span>';
      }).join('');
      var covSummary = atts.map(function(a) {
        return (a.harnessLabel || a.harness || 'CLI') + ' ' + (cgContextCoverage(a.messageCount, a.totalMessageCount, a.truncated) || '');
      }).filter(Boolean).join(' · ');
      var payloadBody = meta.handoffPayload
        ? '<div class="cg-sent-ctx-body">' +
            '<div class="cg-sent-ctx-toolbar"><span>' + esc(covSummary || acpText('已随本轮消息发送给目标客户端', 'Injected into target client prompt')) + '</span>' +
            '<button type="button" class="cg-ctx-block-btn" data-cg-copy-handoff="' + esc(m.id) + '">' + esc(acpText('复制交接原文', 'Copy context')) + '</button></div>' +
            '<pre class="cg-sent-ctx-pre">' + esc(meta.handoffPayload) + '</pre>' +
          '</div>'
        : '';
      attHtml = '<div class="cg-sent-ctx-card"><details class="cg-sent-ctx-details">' +
        '<summary class="cg-sent-ctx-summary">' +
          '<div class="cg-sent-ctx-summary-left"><span class="cg-sent-ctx-badge">' + esc(acpText('交接上下文 · ' + atts.length, 'Handoff Context · ' + atts.length)) + '</span>' + pills + '</div>' +
          (meta.handoffPayload ? '<span class="cg-sent-ctx-toggle"><span>' + esc(acpText('展开查看', 'Inspect')) + '</span><span class="cg-sent-ctx-chev" aria-hidden="true">›</span></span>' : '') +
        '</summary>' + payloadBody + '</details></div>';
    }
    var statusBadge = '';
    if (opts.isLastUser && (cgState.sending || opts.isActive)) {
      statusBadge = '<span class="cg-msg-status running"><i class="cg-spin"></i>' + esc(acpText('等待回复…', 'Waiting…')) + '</span>';
    } else if (opts.isLastUser && opts.chatError) {
      statusBadge = '<span class="cg-msg-status err">' + esc(acpText('未完成 · 可重发', 'Incomplete')) + '</span>';
    }
    var userFoot = '<div class="cg-msg-foot">' + statusBadge +
      '<button type="button" class="cg-act-btn" data-cg-edit-msg="' + esc(mid) + '" title="' + esc(acpText('编辑并回退重发', 'Edit, rollback & resend')) + '">' + cgIconSvg('edit') + '<span>' + esc(acpText('编辑重发', 'Edit')) + '</span></button>' +
      '<button type="button" class="cg-act-btn" data-cg-resend-msg="' + esc(mid) + '" title="' + esc(acpText('回退到此消息并重新发送', 'Rollback & resend')) + '">' + cgIconSvg('resend') + '<span>' + esc(acpText('再发送', 'Resend')) + '</span></button>' +
      '<button type="button" class="cg-act-btn" data-cg-fill-input="' + esc(mid) + '" title="' + esc(acpText('复制到输入框', 'Put into input')) + '">' + cgIconSvg('toInput') + '<span>' + esc(acpText('填入输入', 'To input')) + '</span></button>' +
      '<button type="button" class="cg-act-btn" data-cg-copy-msg="' + esc(mid) + '" title="' + esc(acpText('复制消息内容', 'Copy message')) + '">' + cgIconSvg('copy') + '<span>' + esc(acpText('复制', 'Copy')) + '</span></button>' +
    '</div>';
    return '<div class="cg-msg-col user"><div class="cg-bubble">' + attHtml + esc(m.content || '') + '</div>' + userFoot + '</div>';
  }
  if (role === 'system') {
    return '<div class="cg-bubble">' + esc(m.content || '') + '</div>';
  }
  if (role === 'tool') return '<div class="cg-bubble">' + cgToolFoldHtml(m) + '</div>';
  if (Array.isArray(m)) {
    var grp = m, firstMsg = grp[0], lastMsg = grp[grp.length - 1];
    var answers = [], activity = [], plans = [];
    grp.forEach(function(item) {
      if (item.kind === 'plan') plans.push(item);
      else if (item.role === 'tool' || item.kind === 'thought') activity.push(item);
      else answers.push(item);
    });
    var primaryMsg = answers.length ? answers[answers.length - 1] : lastMsg;
    var isStreaming = grp.some(function(x) { return x.status === 'streaming'; });
    var partsHtml = cgPlanCardsHtml(plans) + cgActivityTraceHtml(activity) + answers.map(function(item) { return cgRenderMarkdown(item.content || '', item.status === 'streaming'); }).join('');
    var regenBtn = opts.hasPrevUser ? '<button type="button" class="cg-act-btn" data-cg-regen-msg="' + esc(firstMsg.id) + '" title="' + esc(acpText('回退并重新生成此回复', 'Regenerate response')) + '">' + cgIconSvg('resend') + '<span>' + esc(acpText('重新生成', 'Retry')) + '</span></button>' : '';
    var livePill = isStreaming ? '<span class="cg-msg-status running"><i class="cg-spin"></i>' + esc(acpText('生成中…', 'Streaming…')) + '</span>' : '';
    return cgHarnessAvatarHtml(harness) +
      '<div class="cg-msg-col assistant"><div class="cg-bubble"><div class="cg-msg-head"><span>' + esc(harness || 'CLI') + '</span><span>' + esc(lastMsg.createdAt || firstMsg.createdAt || '') + '</span>' + livePill + '</div>' + partsHtml + '</div>' +
      '<div class="cg-msg-foot">' +
        '<button type="button" class="cg-act-btn" data-cg-copy-msg="' + esc(primaryMsg.id) + '" title="' + esc(acpText('复制回复内容', 'Copy response')) + '">' + cgIconSvg('copy') + '<span>' + esc(acpText('复制', 'Copy')) + '</span></button>' +
        '<button type="button" class="cg-act-btn" data-cg-fill-input="' + esc(primaryMsg.id) + '" title="' + esc(acpText('引用到输入框', 'Insert into input')) + '">' + cgIconSvg('toInput') + '<span>' + esc(acpText('填入输入', 'To input')) + '</span></button>' +
        regenBtn +
      '</div></div>';
  }
  var body = m.kind === 'thought' ? cgThoughtFoldHtml(m) : (m.kind === 'plan' ? cgPlanCardsHtml([m]) : cgRenderMarkdown(m.content || '', m.status === 'streaming'));
  var regenBtn = opts.hasPrevUser
    ? '<button type="button" class="cg-act-btn" data-cg-regen-msg="' + esc(m.id) + '" title="' + esc(acpText('回退并重新生成此回复', 'Regenerate response')) + '">' + cgIconSvg('resend') + '<span>' + esc(acpText('重新生成', 'Retry')) + '</span></button>'
    : '';
  return cgHarnessAvatarHtml(harness) +
    '<div class="cg-msg-col assistant"><div class="cg-bubble"><div class="cg-msg-head"><span>' + esc(harness || 'CLI') + '</span><span>' + esc(m.createdAt || '') + '</span></div>' + body + '</div>' +
    '<div class="cg-msg-foot">' +
      '<button type="button" class="cg-act-btn" data-cg-copy-msg="' + esc(m.id) + '" title="' + esc(acpText('复制回复内容', 'Copy response')) + '">' + cgIconSvg('copy') + '<span>' + esc(acpText('复制', 'Copy')) + '</span></button>' +
      '<button type="button" class="cg-act-btn" data-cg-fill-input="' + esc(m.id) + '" title="' + esc(acpText('引用到输入框', 'Insert into input')) + '">' + cgIconSvg('toInput') + '<span>' + esc(acpText('填入输入', 'To input')) + '</span></button>' +
      regenBtn +
    '</div></div>';
}

function cgWelcomeHtml() {
  var spec = cgChatHarnesses().find(function(x) { return x.id === cgState.harness; }) || {label: cgState.harness};
  var starters = [
    {t: acpText('分析当前工作区架构', 'Analyze repository structure'), p: acpText('请先快速浏览当前工作区结构，总结核心模块与近期 Git 改动。', 'Inspect the current workspace structure and summarize core modules and recent git changes.')},
    {t: acpText('排查报错并给出最小修复', 'Diagnose an error'), p: acpText('帮我排查一个问题：请先只读检查相关文件并定位根因，不要直接大改。', 'Help diagnose an issue: inspect relevant files read-only first and identify the root cause.')},
    {t: acpText('编写或补齐单元测试', 'Write unit tests'), p: acpText('请针对当前改动补齐可执行的单元测试，并运行验证结果。', 'Add targeted unit tests for the current changes and run verification.')},
    {t: acpText('代码审查与风险提示', 'Code review & risks'), p: acpText('请审查当前 git diff 中的边界条件、并发安全与性能隐患。', 'Review the current git diff for edge cases, concurrency issues, and performance risks.')}
  ];
  var cards = starters.map(function(s) {
    return '<div class="cg-starter" data-cg-starter="' + esc(s.p) + '"><b>' + esc(s.t) + '</b><span>' + esc(s.p) + '</span></div>';
  }).join('');
  return '<div class="cg-welcome"><h2>' + esc((spec.label || cgState.harness) + ' · ' + acpText('多轮实时对话', 'Multi-Turn CLI Chat')) + '</h2>' +
    '<p>' + esc(acpText('支持原生会话续接（Session Resume）、实时流式输出、Markdown 代码高亮、工作区 Diff 审查与跨 CLI 分叉切换。', 'Native session resume, live streaming, Markdown code blocks, workspace diff review, and cross-CLI fork.')) + '</p>' +
    '<div class="cg-starters">' + cards + '</div></div>';
}

function cgRenderThread() {
  var box = $('cg-thread'), wrap = $('cg-thread-wrap');
  if (!box || !wrap) return;
  var nearBottom = wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 120;
  var chat = cgState.detail;
  var msgs = (chat && chat.messages) || [];
  if (cgState.renderedChatId !== cgState.chatId) {
    box.innerHTML = '';
    cgState.msgSigs = Object.create(null);
    cgState.renderedChatId = cgState.chatId;
  }
  if (!msgs.length) {
    if (!box.querySelector('.cg-welcome')) {
      box.innerHTML = cgWelcomeHtml();
      cgState.msgSigs = Object.create(null);
    }
    return;
  }
  var wel = box.querySelector('.cg-welcome');
  if (wel) wel.remove();
  var ps = chat && chat.meta && chat.meta.pendingSeed && chat.meta.pendingSeed.status;
  var isActive = !!(chat && (chat.running || chat.booting || chat.status === 'starting' || ps === 'pending' || ps === 'sending'));
  var chatErr = !!(chat && (chat.status === 'error' || chat.status === 'interrupted'));
  var lastUserId = '';
  for (var li = msgs.length - 1; li >= 0; li--) {
    var lm = msgs[li];
    if (lm && lm.role === 'user' && !(lm.meta && lm.meta.contextTransfer)) { lastUserId = String(lm.id); break; }
  }
  var lastMsgId = msgs.length ? String(msgs[msgs.length - 1].id) : '';
  var renderItems = [];
  msgs.forEach(function(m) {
    var roleCls = (m.meta && m.meta.contextTransfer) ? 'system' : (m.role === 'user' ? 'user' : (m.role === 'tool' ? 'tool' : (m.role === 'system' ? 'system' : 'assistant')));
    var agentLane = cgIsAgentLaneMsg(m);
    var prevItem = renderItems.length ? renderItems[renderItems.length - 1] : null;
    if (agentLane && prevItem && prevItem.agentLane) prevItem.group.push(m);
    else if (agentLane) renderItems.push({key: String(m.id), roleCls: 'assistant', group: [m], msg: m, agentLane: true});
    else renderItems.push({key: String(m.id), roleCls: roleCls, group: null, msg: m});
  });
  var lastRenderKey = renderItems.length ? renderItems[renderItems.length - 1].key : '';
  var seenUser = false;
  var seen = Object.create(null);
  renderItems.forEach(function(item) {
    var m = item.msg;
    var mid = item.key;
    seen[mid] = true;
    var isUser = m.role === 'user' && !(m.meta && m.meta.contextTransfer);
    var isLastUser = isUser && mid === lastUserId;
    var isLastMsg = mid === lastRenderKey;
    var isEditing = !!(cgState.editingMsgId && String(cgState.editingMsgId) === mid);
    var opts = {isLastUser: isLastUser, isActive: isActive, chatError: chatErr, hasPrevUser: seenUser};
    if (isUser) seenUser = true;
    var sig = item.group
      ? item.group.map(function(x) { return x.id + ':' + (x.kind || '') + ':' + (x.status || '') + ':' + (x.content || '').length + ':' + (x.updatedAt || ''); }).join('|') + ':' + (isLastMsg ? '1' : '0')
      : (m.status || '') + ':' + (m.content || '').length + ':' + (m.updatedAt || '') +
        ':' + (isLastUser ? (isActive ? 'R' : (chatErr ? 'E' : 'L')) : '') +
        ':' + (isLastMsg ? '1' : '0') + ':' + (isEditing ? 'ED' : '');
    var node = box.querySelector('.cg-msg[data-msg-id="' + mid + '"]');
    var roleCls = item.roleCls;
    var payload = item.group || m;
    if (!node) {
      node = document.createElement('div');
      node.className = 'cg-msg ' + roleCls + (isLastMsg ? ' is-last' : '') + (isEditing ? ' is-editing' : '');
      node.setAttribute('data-msg-id', mid);
      node.innerHTML = cgMessageNodeHtml(payload, chat.harness, opts);
      box.appendChild(node);
      cgState.msgSigs[mid] = sig;
    } else {
      node.classList.toggle('is-last', isLastMsg);
      node.classList.toggle('is-editing', isEditing);
      if (cgState.msgSigs[mid] !== sig) {
        var detailsOpen = [];
        node.querySelectorAll('details').forEach(function(d, idx) { if (d.open) detailsOpen.push(idx); });
        node.innerHTML = cgMessageNodeHtml(payload, chat.harness, opts);
        node.querySelectorAll('details').forEach(function(d, idx) { if (detailsOpen.indexOf(idx) >= 0) d.open = true; });
        cgState.msgSigs[mid] = sig;
      }
    }
  });
  Array.prototype.slice.call(box.querySelectorAll('.cg-msg[data-msg-id]')).forEach(function(el) {
    if (!seen[el.getAttribute('data-msg-id')]) el.remove();
  });
  var liveEl = $('cg-live-card');
  if (isActive) {
    var act = chat.liveActivity || {};
    var lbl = act.label || (chat.booting || chat.status === 'starting' ? acpText('正在连接客户端会话…', 'Connecting client session…') : acpText('正在等待客户端响应…', 'Waiting for client response…'));
    var elapsed = act.elapsedSec != null ? (act.elapsedSec + 's') : '';
    var tailLog = act.lastLog || ((chat.stderrTail && chat.stderrTail.length) ? chat.stderrTail[chat.stderrTail.length - 1] : '');
    if (!liveEl) {
      liveEl = document.createElement('div');
      liveEl.id = 'cg-live-card';
      liveEl.className = 'cg-live-card';
      box.appendChild(liveEl);
    } else if (liveEl.parentNode !== box || liveEl.nextSibling) {
      box.appendChild(liveEl);
    }
    liveEl.innerHTML =
      '<div class="cg-live-head">' +
        '<div class="cg-live-title"><span class="cg-live-orb"></span><span>' + esc(lbl) + '</span></div>' +
        '<div style="display:flex;align-items:center;gap:6px"><span class="chip blue">' + esc(elapsed || 'LIVE') + '</span>' +
        (chat.running ? '<button type="button" class="btn sm red" id="cg-live-stop">' + esc(acpText('停止', 'Stop')) + '</button>' : '') + '</div>' +
      '</div>' +
      '<div class="cg-live-bar"><i></i></div>' +
      (tailLog ? '<div class="cg-live-log" title="' + esc(tailLog) + '">' + esc(tailLog) + '</div>' : '');
  } else if (liveEl) {
    liveEl.remove();
  }
  if (nearBottom || isActive) {
    wrap.scrollTop = wrap.scrollHeight;
  }
}

function cgNewChat() {
  cgSwitchDraft('new'); cgState.chatId = 0; cgPersistChatId(0); cgState.detail = null; cgState.taskId = 0; cgState.model = ''; cgState.effort = ''; cgState.permissionMode = 'default';
  cgRenderSelectors(); cgRenderHeader(); cgRenderSidebar(); cgRenderThread(); cgRefreshSources(false);
  var input = $('cg-input'); if (input) input.focus();
}

function cgSendOrStop(overrideText, overrideAttachments) {
  if (cgState.chatId && !cgState.detail) return;
  if (cgState.detail && cgState.detail.running) {
    acpPost('chat/cancel', {chatId: cgState.chatId}, 10000).then(function() { cgRefreshDetail(); });
    return;
  }
  var inp = $('cg-input');
  var text = overrideText != null ? String(overrideText).trim() : (inp ? inp.value.trim() : '');
  var atts = overrideAttachments != null ? overrideAttachments.slice() : cgState.attachments.slice();
  if ((!text && !atts.length) || cgState.sending) return;
  cgState.sending = true;
  var draftKey = cgState.draftKey;
  var model = cgState.model || '', permission = cgState.permissionMode || 'default', effort = cgState.effort || '';
  cgRenderHeader();
  var targetHarness = (cgState.detail && cgState.detail.harness) || cgState.harness || cgPickDefaultHarness();
  var targetCwd = (cgState.detail && cgState.detail.cwd) || cgState.cwd || '';
  cgState.lastSentChatId = num(cgState.chatId);
  cgState.lastSentText = text;
  cgState.lastSentAttachments = atts.slice();
  acpPost('chat/send', {
    chatId: cgState.chatId || 0,
    taskId: cgState.taskId || 0,
    harness: targetHarness,
    cwd: targetCwd,
    text: text,
    model: model,
    permissionMode: permission,
    effort: effort,
    handoffSources: atts.map(function(a) { return {key: a.key, sourceType: a.sourceType, sourceId: a.sourceId, harness: a.harness, title: a.title, useCompressed: !!a.useCompressed, compressedText: a.compressedText || ''}; })
  }, 25000).then(function(res) {
    cgState.sending = false;
    if (!res.ok || !res.body || !res.body.ok) {
      logOp((res.body && res.body.error) || res.error || acpText('发送失败', 'Send failed'), true);
      cgRenderHeader();
      return;
    }
    var chat = res.body.chat || {};
    var cid = num(chat.id);
    if (cid > 0 && cgState.draftKey === draftKey && !cgState.chatId) {
      delete cgState.drafts[draftKey];
      cgState.draftKey = draftKey = 'chat:' + cid;
      cgState.chatId = cid;
      cgPersistChatId(cid);
      cgState.renderedChatId = 0;
    }
    cgState.lastSentChatId = cid;
    cgRefreshList(false);
    if (num(cgState.chatId) !== cid || cgState.draftKey !== draftKey) {
      if (overrideText == null && cgState.drafts[draftKey]) cgState.drafts[draftKey].text = '';
      if (overrideAttachments == null && cgState.drafts[draftKey]) cgState.drafts[draftKey].attachments = [];
      cgRenderHeader();
      return;
    }
    if (inp && overrideText == null && inp.value.trim() === text) { inp.value = ''; inp.style.height = 'auto'; }
    if (overrideAttachments == null) {
      var sent = new Set(atts.map(function(a) { return a.key; }));
      cgState.attachments = cgState.attachments.filter(function(a) { return !sent.has(a.key); });
      cgRenderAttachBar();
      cgRenderSources();
    }
    cgState.detail = chat;
    cgRenderSelectors();
    cgRenderHeader();
    cgRenderThread();
    cgRenderContextAudit();
    cgSchedulePoll();
  }).catch(function(err) {
    cgState.sending = false;
    cgRenderHeader();
    logOp((err && err.message) || acpText('发送失败', 'Send failed'), true);
  });
}

function cgFlashCopied(btn) {
  if (!btn) return;
  btn.classList.add('copied'); var svg = btn.querySelector('svg'), prevSvg = svg ? svg.outerHTML : '';
  if (svg) svg.outerHTML = cgIconSvg('check');
  clearTimeout(btn._copyTimer);
  btn._copyTimer = setTimeout(function() { btn.classList.remove('copied'); var cur = btn.querySelector('svg'); if (cur && prevSvg) cur.outerHTML = prevSvg; }, 1400);
}

function cgFindPrecedingUserMsgId(assistantMsgId) {
  var msgs = (cgState.detail && cgState.detail.messages) || [], lastUid = '';
  for (var i = 0; i < msgs.length; i++) { var m = msgs[i]; if (String(m.id) === String(assistantMsgId)) return lastUid; if (m.role === 'user' && !(m.meta && m.meta.contextTransfer)) lastUid = String(m.id); }
  return '';
}

function cgRollbackAndResend(messageId, newText) {
  if (!cgState.chatId || !messageId || cgState.sending) return;
  var payload = {
    chatId: cgState.chatId,
    messageId: num(messageId),
    model: cgState.model || '',
    permissionMode: cgState.permissionMode || '',
    effort: cgState.effort || ''
  };
  if (newText !== undefined) {
    var trimmed = String(newText).trim();
    if (!trimmed) {
      var orig = ((cgState.detail && cgState.detail.messages) || []).find(function(x) { return String(x.id) === String(messageId); });
      var hasAtts = orig && orig.meta && orig.meta.handoffAttachments && orig.meta.handoffAttachments.length;
      if (!hasAtts) { logOp(acpText('消息内容不能为空', 'Message cannot be empty'), true); return; }
    }
    payload.text = trimmed;
  }
  cgState.sending = true;
  cgState.editingMsgId = '';
  cgRenderHeader();
  cgRenderThread();
  acpPost('chat/resend', payload, 25000).then(function(res) {
    cgState.sending = false;
    if (!res.ok || !res.body || !res.body.ok) {
      logOp((res.body && res.body.error) || res.error || acpText('回退重发失败', 'Rollback & resend failed'), true);
      cgRenderHeader();
      cgRenderThread();
      return;
    }
    cgState.detail = res.body.chat || cgState.detail;
    cgState.msgSigs = Object.create(null);
    cgRenderSelectors();
    cgRenderHeader();
    cgRenderThread();
    cgRenderContextAudit();
    cgRefreshList(false);
    cgSchedulePoll();
  }).catch(function(err) {
    cgState.sending = false;
    cgRenderHeader();
    cgRenderThread();
    logOp((err && err.message) || acpText('回退重发失败', 'Rollback & resend failed'), true);
  });
}

function cgToggleDiff() {
  cgState.rightPaneTouched = true; cgState.rightCollapsed = false; cgState.rightTab = 'diff';
  var root = $('chat-workspace-root'); if (root) root.classList.remove('right-collapsed');
  cgRenderRightTabs(); cgLoadDiff();
}

function cgRenderRightTabs() {
  document.querySelectorAll('[data-cg-rtab]').forEach(function(btn) {
    btn.classList.toggle('active', btn.getAttribute('data-cg-rtab') === cgState.rightTab);
  });
  ['sources', 'context', 'compress', 'diff'].forEach(function(tab) {
    var p = $('cg-rpanel-' + tab);
    if (p) p.classList.toggle('active', tab === cgState.rightTab);
  });
  if (cgState.rightTab === 'context') cgRenderContextAudit();
  if (cgState.rightTab === 'compress' && typeof cmpRenderPanel === 'function') cmpRenderPanel();
  if (cgState.rightTab === 'diff') cgLoadDiff();
  cgSyncChromeButtons();
}

function cgLoadDiff() {
  if (!cgState.chatId) return;
  fetchJson('/_board/api/chat/diff?id=' + encodeURIComponent(cgState.chatId), {headers:headers()}, 8000).then(function(res) {
    var filesEl = $('cg-diff-files'), bodyEl = $('cg-diff-body');
    if (!filesEl || !bodyEl) return;
    if (!res.ok || !res.body || !res.body.ok) {
      filesEl.innerHTML = '<span class="red-text">' + esc((res.body && res.body.error) || 'Diff failed') + '</span>';
      bodyEl.textContent = '';
      return;
    }
    cgState.diffData = res.body;
    var files = res.body.files || [];
    filesEl.innerHTML = files.length ? files.map(function(f) { return '<div>' + esc(f) + '</div>'; }).join('') : '<span class="dim">' + esc(acpText('工作区干净，暂无未提交改动', 'Working tree clean')) + '</span>';
    var diff = res.body.diff || '';
    if (!diff) {
      bodyEl.textContent = acpText('(无 diff 内容)', '(No diff)');
      return;
    }
    bodyEl.innerHTML = diff.split('\n').map(function(line) {
      var cls = line.indexOf('+') === 0 && line.indexOf('+++') !== 0 ? 'cg-diff-add' : (line.indexOf('-') === 0 && line.indexOf('---') !== 0 ? 'cg-diff-del' : (line.indexOf('@@') === 0 ? 'cg-diff-hunk' : ''));
      return '<div class="' + cls + '">' + esc(line) + '</div>';
    }).join('');
  });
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
      acpPost('chat/fork', {chatId: cgState.chatId, harness: target, instruction: inst}, 20000).then(function(res) {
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
    var req = carryCtx
      ? acpPost('chat/fork', {chatId: sourceChatId, harness: targetHarness, cwd: cgState.cwd || '', permissionMode: 'default', instruction: inst}, 20000)
      : acpPost('chat/open', {taskId: tid, harness: targetHarness, cwd: cgState.cwd || '', permissionMode: 'default', newSession: true, title: (!tid && chat.title && chat.title !== '新对话') ? chat.title : ''}, 20000);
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
  var activeH = state.targetHarness || task.activeHarness || (task.client && task.client.harness) || (chats[0] && chats[0].harness) || (firstChat && firstChat.id) || (harnesses[0] && harnesses[0].id) || 'codex';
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
    return '<button type="button" class="cc-hpill' + sel + '" data-pick-harness="' + esc(h.id) + '" title="' + esc(harnessModelTitle(h)) + '"><span>' + esc(h.label || h.id) + '</span><span class="mini">' + esc(cap) + '</span></button>';
  }).join('');
  var activeSpec = harnesses.find(function(h) { return h.id === activeH; }) || {};
  var canChat = !!(activeSpec.supportsAcp || (activeSpec.supportsChat && activeSpec.available));
  var evidence = chat ? (acpEvidenceLabel('acp-transcript') + ' · #' + chat.id + ' · ' + (chat.messageCount || 0) + acpText(' 条消息', ' messages') + ' · ' + (chat.status || '')) : (runs.length ? acpEvidenceLabel('run-log') + ' · #' + runs[0].id + ' · ' + (runs[0].harness || '') : acpEvidenceLabel('board-thread'));
  var wtOpts = worktrees.map(function(w) { return '<option value="' + esc(w.path) + '">' + esc(w.name) + ' (' + esc(short(w.path, 28)) + ')</option>'; }).join('');
  var runPills = runs.slice(0, 6).map(function(r) {
    var act = activeRun && num(activeRun.id) === num(r.id) ? ' primary' : '';
    return '<button type="button" class="btn sm' + act + '" data-pick-run="' + r.id + '">#' + r.id + ' ' + esc(r.harness) + ' (' + esc(r.status) + ')</button>';
  }).join('');
  var logContent = state.logText || (activeRun ? (activeRun.outputTail || activeRun.error || t('workbench.waitingOutput')) : t('workbench.noRun'));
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
        '<div class="wb-meta-row"><span>' + t('workbench.owner') + ': <b>' + esc(task.agent) + '</b></span>' + statusChip(task) + '</div>' +
        leaseBar(task) +
        '<div class="wb-info-grid">' +
          '<div class="wb-info-tile"><span class="wb-tile-lab">' + esc(acpText('执行客户端', 'Client')) + '</span><div class="client-strip wb-client-strip">' + clientLineHtml(task) + '</div></div>' +
          '<div class="wb-info-tile"><span class="wb-tile-lab">' + esc(acpText('任务摘要', 'Summary')) + '</span><div class="detail-summary wb-summary-text">' + esc(detailSummary(task)) + '</div></div>' +
        '</div>' +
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
  if (target.id === 'cg-new-chat') { cgNewChat(); return; }
  if (target.id === 'cg-toggle-side') {
    cgState.sidebarCollapsed = !cgState.sidebarCollapsed;
    var root = $('chat-workspace-root'); if (root) root.classList.toggle('sidebar-collapsed', cgState.sidebarCollapsed);
    cgSyncChromeButtons(); return;
  }
  if (target.id === 'cg-toggle-right') {
    cgState.rightPaneTouched = true; cgState.rightCollapsed = !cgState.rightCollapsed;
    var rootR = $('chat-workspace-root'); if (rootR) rootR.classList.toggle('right-collapsed', cgState.rightCollapsed);
    cgSyncChromeButtons(); return;
  }
  if (target.id === 'cg-close-right') {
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
  if (target.id === 'cg-src-refresh') { cgState.sourcePage = 1; cgRefreshSources(true); return; }
  var chatPageBtn = target.closest('[data-cg-chat-page]');
  if (chatPageBtn) { cgState.chatPage = Math.max(1, num(chatPageBtn.getAttribute('data-cg-chat-page'))); cgRefreshList(false); return; }
  var srcPageBtn = target.closest('[data-cg-src-page]');
  if (srcPageBtn) { cgState.sourcePage = Math.max(1, num(srcPageBtn.getAttribute('data-cg-src-page'))); cgRefreshSources(false); return; }
  var clientBtn = target.closest('#cg-history-clients [data-client-filter], #cg-source-clients [data-client-filter]');
  if (clientBtn) {
    var family = clientBtn.getAttribute('data-client-filter');
    if (clientBtn.closest('#cg-history-clients')) { cgState.historyClient = family; cgState.chatPage = 1; cgRefreshList(false); }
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
  if (target.id === 'cg-live-stop' || target.id === 'cg-send-btn') { cgSendOrStop(); return; }
  if (target.closest('[data-cg-retry-last]')) {
    if (cgState.lastSentChatId === cgState.chatId && (cgState.lastSentText || cgState.lastSentAttachments.length)) {
      cgSendOrStop(cgState.lastSentText, cgState.lastSentAttachments);
    }
    return;
  }
  if (target.id === 'cg-btn-diff') { cgToggleDiff(); return; }
  if (target.id === 'cg-diff-refresh') { cgLoadDiff(); return; }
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
  if (target.id === 'cg-scroll-bottom') {
    var wrap = $('cg-thread-wrap');
    if (wrap) wrap.scrollTop = wrap.scrollHeight;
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
    if (inp2) { inp2.value = starterEl.getAttribute('data-cg-starter') || ''; inp2.focus(); }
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
    if (target.id === 'cg-model-sel') cgState.model = target.value;
    if (target.id === 'cg-effort-sel') cgState.effort = target.value;
    if (target.id === 'cg-cwd-sel') cgState.cwd = target.value;
    if (cgState.chatId) {
      acpPost('chat/update', {
        chatId: cgState.chatId,
        model: cgState.model,
        permissionMode: cgState.permissionMode,
        effort: cgState.effort,
        cwd: cgState.cwd
      }, 10000);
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
    cgState.sourceTimer = setTimeout(function() { cgRefreshSources(false); }, 180);
  }
  if (target.id === 'cg-sess-search') {
    cgState.search = target.value || '';
    cgState.chatPage = 1;
    clearTimeout(cgState.chatTimer);
    cgState.chatTimer = setTimeout(function() { cgRefreshList(false); }, 180);
  }
  if (target.id === 'cg-input') {
    target.style.height = 'auto';
    target.style.height = Math.min(200, Math.max(46, target.scrollHeight)) + 'px';
  }
}, true);

document.addEventListener('scroll', function(ev) {
  if (ev.target && ev.target.id === 'cg-thread-wrap') {
    var w = ev.target, btn = $('cg-scroll-bottom');
    if (btn) btn.style.display = (w.scrollHeight - w.scrollTop - w.clientHeight > 140) ? '' : 'none';
  }
}, true);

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
}, true);
document.addEventListener('visibilitychange', function() {
  if (!document.hidden && cgState.mounted) { if (cgState.chatId) cgRefreshDetail(); else cgSchedulePoll(); }
});
window.addEventListener('online', function() {
  if (cgState.mounted && cgState.chatId) { cgRefreshDetail(); cgRefreshList(false); }
});
