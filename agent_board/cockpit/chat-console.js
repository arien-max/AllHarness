/* ChatGPT-style multi-turn CLI chat workspace + Orca-inspired Diff/Fork/Terminal + Task Workbench. */
var acpChatUi = {
  chatId: 0, taskId: 0, harness: '', timer: 0, previewTimer: 0,
  detail: null, taskDetail: null, contextPreview: null, contextError: '',
  selectedSource: 'auto', instruction: '', draft: '', phase: 'loading',
  sending: false, starting: false, previewSeq: 0, lastRenderAt: 0
};

var cgState = {
  mounted: false, chats: [], chatId: 0, detail: null, harness: '', model: '', permissionMode: 'default', effort: '', cwd: '', taskId: 0,
  projectKey: '', projects: [], projectIndex: Object.create(null), projectOptionsHtml: '', projectRevision: 0,
  projectsLoading: false, projectUpdating: false, projectRequest: 0, chatListRequest: 0, detailRequest: 0,
  search: '', historyClient: '', chatPage: 1, chatPageSize: 20, chatTotal: 0, chatTimer: 0, modelsByHarness: Object.create(null),
  diffOpen: false, diffData: null, diffLoading: false, pollTimer: 0, sseTimer: 0, lastDetailAt: 0, msgSigs: Object.create(null), renderedChatId: 0, sending: false, sendPhase: '', optimisticUserMsg: null,
  sidebarCollapsed: false, rightCollapsed: false, rightPaneTouched: false, rightTab: 'sources', sources: [], sourcesLoading: false,
  sourceClient: '', sourceProjectOnly: false, sourceMatchesOnly: false, sourceSearch: '', sourcePage: 1, sourcePageSize: 20, sourceTotal: 0,
  sourceClients: [], sourceRequest: 0, sourceTimer: 0, sourceError: '', previewReturn: null, previewSource: null,
  draftKey: 'new', draftText: '', drafts: Object.create(null), attachments: [], lastSentText: '', lastSentChatId: 0, lastSentAttachments: [],
  autoReconnectChatId: 0, reconnectingChatId: 0, reconnectAttemptedChatId: 0, connectPromptDismissed: Object.create(null),
  cliInstalling: Object.create(null),
  sourceDetailCache: Object.create(null), expandedContextKeys: Object.create(null),
  editingMsgId: ''
};

var CG_AUTO_RECONNECT_MS = 30 * 60 * 1000;
function cgTimeMs(v) { if (!v) return 0; if (typeof v === 'number') return v > 1e12 ? v : v * 1000; var s = String(v).trim(); if (!s) return 0; if (/^\d+(\.\d+)?$/.test(s)) { var n = Number(s); return n > 1e12 ? n : n * 1000; } var t = Date.parse(s.indexOf('T') >= 0 ? s : s.replace(' ', 'T')); return isNaN(t) ? 0 : t; }
function cgStoredConnectMs(id) { try { return cgTimeMs(localStorage.getItem('allharness.cockpit.chatConn.' + num(id)) || localStorage.getItem('flow' + 'ops.cockpit.chatConn.' + num(id)) || 0); } catch (e) { return 0; } }
function cgMarkConnectMs(id) { try { if (num(id) > 0) localStorage.setItem('allharness.cockpit.chatConn.' + num(id), String(Date.now())); } catch (e) {} }
function cgActivityMs(chat) { var msgs = (chat && chat.messages) || [], ts = 0; for (var i = msgs.length - 1; i >= 0; i--) { ts = cgTimeMs(msgs[i] && (msgs[i].updatedAt || msgs[i].createdAt)); if (ts) break; } return Math.max(ts || cgTimeMs(chat && chat.lastMessageAt) || cgTimeMs(chat && chat.createdAt) || cgTimeMs(chat && chat.updatedAt), cgStoredConnectMs(chat && chat.id)); }
function cgReconnectable(chat) { return !!(chat && (cgNeedsReconnect(chat) || chat.status === 'error') && !chat.running && !chat.booting && chat.status !== 'starting' && chat.status !== 'closed'); }
function cgShouldAutoReconnect(chat) {
  if (!cgReconnectable(chat)) return false;
  if (chat && chat.status === 'error') {
    var err = String(chat.lastError || '');
    if (cgIsAuthError(err) || cgIsRateLimitError(err) || cgIsBrokenClientError(err)) return false;
  }
  var ts = cgActivityMs(chat);
  return !!ts && (Date.now() - ts) <= CG_AUTO_RECONNECT_MS;
}
function cgCompactTime(v) { var s = String(v || ''); return s.length >= 16 ? s.slice(5, 16) : short(s, 16); }
function cgClockTime(v) { var t = cgTimeMs(v); if (!t) return ''; var d = new Date(t), p = function(n) { return String(n).padStart(2, '0'); }; return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()); }
function cgFoldTimeHtml(m) {
  var start = cgClockTime(m && (m.createdAt || m.updatedAt)); if (!start) return '';
  var end = cgClockTime(m && m.updatedAt), title = end && end !== start ? (start + ' → ' + end) : start;
  return '<span title="' + esc(title) + '" style="flex:none;font:600 10px/1 var(--mono);color:var(--dim);opacity:.75;font-variant-numeric:tabular-nums">' + esc(start) + '</span>';
}
function cgActivityLabel(chat) { var msgs = (chat && chat.messages) || [], m = msgs.length ? msgs[msgs.length - 1] : null; return cgCompactTime((m && (m.updatedAt || m.createdAt)) || (chat && (chat.lastMessageAt || chat.createdAt || chat.updatedAt)) || ''); }

function cgPersistChatId(id) { try { if (num(id) > 0) localStorage.setItem('allharness.cockpit.chatId', String(num(id))); else { localStorage.removeItem('allharness.cockpit.chatId'); localStorage.removeItem('flow' + 'ops.cockpit.chatId'); } } catch (e) {} }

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
    '.cg-send-group{display:flex;align-items:center;gap:8px;margin-left:auto}.cg-send-progress{display:inline-flex;align-items:center;gap:6px;height:28px;padding:0 10px;border-radius:999px;border:1px solid rgba(59,130,246,.32);background:rgba(59,130,246,.08);color:var(--accent);font:500 11.5px/1 var(--sans);white-space:nowrap}#cg-interrupt-btn[hidden]{display:none!important}' +
    '.cg-src-acts .btn.sm,.cg-ctx-box .btn.sm{display:inline-flex;align-items:center;gap:4px;white-space:nowrap}.cg-src-acts .btn.sm svg,.cg-ctx-box .btn.sm svg,.acp-actions .btn.sm svg{width:12.5px;height:12.5px;stroke:currentColor;fill:none;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex:none}' +
    '.cg-harness-picker{position:relative;display:inline-flex;min-width:184px;flex:none}.cg-harness-trigger{width:100%;min-height:30px;padding:3px 8px;border:1px solid var(--line);border-radius:9px;background:var(--surface);color:var(--ink);font:600 12px/1.2 var(--sans);display:flex;align-items:center;gap:7px;cursor:pointer;text-align:left;transition:border-color .12s,box-shadow .12s,background .12s}.cg-harness-trigger:hover{border-color:var(--line-strong);background:var(--surface-2)}.cg-harness-trigger:focus-visible{outline:none;border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}.cg-harness-trigger:disabled{opacity:.55;cursor:not-allowed}.cg-harness-current{display:flex;align-items:center;gap:7px;min-width:0;flex:1}.cg-harness-current .harness-ico,.cg-harness-option .harness-ico{width:20px;height:20px;flex:none}.cg-harness-current .harness-ico svg,.cg-harness-option .harness-ico svg{width:16px;height:16px}.cg-harness-name{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.cg-harness-tag{margin-left:auto;padding:1px 5px;border-radius:999px;background:var(--accent-soft);color:var(--accent);font:700 9.5px/1.4 var(--mono);letter-spacing:.03em;flex:none}.cg-harness-chevron{width:12px;height:12px;color:var(--dim);transition:transform .14s ease;flex:none}.cg-harness-picker.open .cg-harness-chevron{transform:rotate(90deg)}.cg-harness-menu{position:absolute;top:calc(100% + 6px);left:0;z-index:80;width:max(100%,248px);max-height:326px;overflow:auto;padding:5px;border:1px solid var(--glass-rim,var(--line));border-radius:12px;background:var(--glass-bg,var(--surface));box-shadow:0 14px 36px rgba(2,8,23,.24);backdrop-filter:blur(18px) saturate(160%);-webkit-backdrop-filter:blur(18px) saturate(160%)}.cg-harness-option{width:100%;padding:7px 8px;border:0;border-radius:8px;background:transparent;color:var(--ink);font:600 12px/1.25 var(--sans);display:flex;align-items:center;gap:8px;cursor:pointer;text-align:left}.cg-harness-option:hover,.cg-harness-option:focus-visible{background:var(--surface-2);outline:none}.cg-harness-option.active{background:var(--accent-soft);color:var(--accent)}.cg-harness-option.active .cg-harness-tag{background:var(--accent);color:var(--accent-contrast,#fff)}' +
    '.cg-file-upload-btn{display:inline-flex;align-items:center;gap:5px;padding:4px 10px;border:1px dashed color-mix(in srgb,var(--violet,#8B5CF6) 38%,var(--line-strong));border-radius:9px;background:color-mix(in srgb,var(--violet-soft,rgba(139,92,246,.12)) 55%,var(--surface));color:var(--ink);font:600 11.5px/1.2 var(--sans);cursor:pointer;transition:border-color .14s,background .14s,color .14s,transform .12s}.cg-file-upload-btn:hover{border-style:solid;border-color:var(--violet,#8B5CF6);background:var(--violet-soft,rgba(139,92,246,.16));color:var(--ink);transform:translateY(-1px)}.cg-file-upload-btn.has-files{border-style:solid;border-color:var(--violet,#8B5CF6);color:var(--violet,#8B5CF6)}' +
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
    projectKey: ((acpChatUi.taskDetail || {}).task || {}).project || '',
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
  var s = esc(raw), inlineCodes = [];
  s = s.replace(/`([^`\n]+)`/g, function(_, code) {
    var tok = '@@CGIC_' + inlineCodes.length + '@@';
    inlineCodes.push('<code>' + code + '</code>');
    return tok;
  });
  s = s.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  s = s.replace(/==(?:\[(violet|purple|sky|blue|emerald|green|amber|gold|yellow|rose|red|teal|cyan)\])?([^\s=](?:[^=\n]*?[^\s=])?)==/g, function(_, c, txt) {
    var map = {purple:'violet', blue:'sky', green:'emerald', gold:'amber', yellow:'amber', red:'rose', cyan:'teal'};
    var tone = (c && (map[c] || c)) || 'amber';
    return '<mark class="mas-hl mas-hl-' + tone + '">' + txt + '</mark>';
  });
  s = s.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  s = s.replace(/~~([^~]+)~~/g, '<del>$1</del>');
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, '$1<em>$2</em>');
  for (var i = 0; i < inlineCodes.length; i++) s = s.replace('@@CGIC_' + i + '@@', inlineCodes[i]);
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
  return items.filter(function(h) { return h.supportsChat || h.supportsAcp || h.guiBridge || h.chatEngine === 'gui-bridge' || (h.supportsExec && h.kind === 'cli'); });
}

// 目标客户端下拉只列「已安装/可用」的客户端；当前会话绑定的客户端即使后来
// 被卸载也保留一项（tag 显示未安装），否则打开旧会话时下拉为空、看不出目标。
function cgAvailableChatHarnesses() {
  var all = cgChatHarnesses();
  var list = all.filter(function(h) {
    return h.available || (typeof cgIsGuiHarness === 'function' ? cgIsGuiHarness(h) : !!(h.guiBridge || h.chatEngine === 'gui-bridge'));
  });
  var cur = (cgState.detail && cgState.detail.harness) || cgState.harness || '';
  if (cur && !list.some(function(h) { return h.id === cur; })) {
    var missing = all.find(function(h) { return h.id === cur; });
    list.push(missing || {id: cur, label: cur, available: false});
  }
  return list;
}

function cgHarnessTag(h) {
  if (h && (h.guiBridge || h.chatEngine === 'gui-bridge')) return 'GUI';
  return h.supportsApiStream ? 'API' : (h.available ? (h.supportsAcp ? 'ACP' : 'CLI') : acpText('未安装', 'N/A'));
}

function cgHarnessIconHtml(id, label) {
  return typeof harnessIconTileHtml === 'function' ? harnessIconTileHtml(id, 'cg-harness-ico', label) : '';
}

function cgRenderHarnessPicker(items, selected) {
  var trigger = $('cg-harness-trigger'), menu = $('cg-harness-menu');
  if (!trigger || !menu) return;
  if (!items.length) {
    trigger.innerHTML = '<span class="cg-harness-current"><span class="cg-harness-name">' + esc(acpText('无可用客户端', 'No client')) + '</span></span>';
    trigger.disabled = true;
    trigger.title = acpText('没有已安装且可对话的客户端——请到 Harness 中心安装或配置', 'No installed chat-capable client — install or configure one in Harness Center');
    menu.innerHTML = '<div class="cg-harness-empty" style="padding:10px 12px;font-size:12px;color:var(--dim)">' +
      esc(acpText('尚未安装任何可对话客户端。请到「Harness 中心」安装后回到这里。', 'No chat-capable client installed yet. Install one from Harness Center, then come back.')) + '</div>';
    return;
  }
  trigger.disabled = false;
  var active = items.find(function(h) { return h.id === selected; }) || items[0] || {id: selected || 'unknown', label: selected || 'CLI'};
  var tag = cgHarnessTag(active);
  var activeDot = typeof cgHarnessStatusDot === 'function' ? cgHarnessStatusDot(active) : (active.available ? 'active' : 'offline');
  trigger.innerHTML = '<span class="cg-harness-current"><span class="cg-dock-dot ' + esc(activeDot) + '"></span>' + cgHarnessIconHtml(active.id, active.label) +
    '<span class="cg-harness-name">' + esc(active.label || active.id) + '</span><span class="cg-harness-tag">' + esc(tag) + '</span></span>' +
    '<svg class="cg-harness-chevron" viewBox="0 0 16 16" aria-hidden="true"><path d="M6 3.5 10.5 8 6 12.5" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>';
  trigger.disabled = !!cgState.sending;
  trigger.title = cgState.chatId
    ? acpText('切换目标客户端（保留当前会话进度，可选择是否连带上下文切换）', 'Switch destination client (preserves current session; optionally carry context)')
    : acpText('选择目标客户端', 'Select destination client');
  function renderOption(h) {
    var on = h.id === selected;
    var dot = typeof cgHarnessStatusDot === 'function' ? cgHarnessStatusDot(h) : (h.available ? 'active' : 'offline');
    return '<button type="button" class="cg-harness-option' + (on ? ' active' : '') + '" role="option" aria-selected="' + on + '" data-cg-harness-choice="' + esc(h.id) + '">' +
      '<span class="cg-dock-dot ' + esc(dot) + '"></span>' +
      cgHarnessIconHtml(h.id, h.label) + '<span class="cg-harness-name">' + esc(h.label || h.id) + '</span><span class="cg-harness-tag">' + esc(cgHarnessTag(h)) + '</span></button>';
  }
  var isGui = function(h) { return typeof cgIsGuiHarness === 'function' ? cgIsGuiHarness(h) : !!(h && (h.guiBridge || h.chatEngine === 'gui-bridge' || h.kind === 'ide')); };
  var cliItems = items.filter(function(h) { return !isGui(h); });
  var guiItems = items.filter(isGui);
  if (cliItems.length && guiItems.length) {
    menu.innerHTML = '<div class="cg-harness-group-label">CLI / ACP</div>' + cliItems.map(renderOption).join('') +
      '<div class="cg-harness-group-label">' + esc(acpText('桌面端 GUI', 'Desktop GUI')) + '</div>' + guiItems.map(renderOption).join('');
  } else {
    menu.innerHTML = items.map(renderOption).join('');
  }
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

function cgHarnessForFamily(family) {
  if (!family) return '';
  var items = cgAvailableChatHarnesses();
  var isGui = function(h) { return typeof cgIsGuiHarness === 'function' ? cgIsGuiHarness(h) : !!(h && (h.guiBridge || h.chatEngine === 'gui-bridge' || h.kind === 'ide')); };
  var famOf = function(id) { return typeof clientFamilyOf === 'function' ? clientFamilyOf(id) : id; };
  var hit = items.find(function(h) { return h.id === family && !isGui(h) && h.available; }) ||
    items.find(function(h) { return famOf(h.id) === family && !isGui(h) && h.available; }) ||
    items.find(function(h) { return h.id === family; }) ||
    items.find(function(h) { return famOf(h.id) === family; });
  return (hit && hit.id) || '';
}

function cgPickDefaultHarness() {
  var list = cgChatHarnesses().filter(function(h) { return h.available; });
  var preferred = ['codex', 'claude-code', 'devin', 'codebuddy', 'agy', 'opencode', 'gemini-cli', 'aider'];
  for (var i = 0; i < preferred.length; i++) {
    var h = list.find(function(x) { return x.id === preferred[i]; });
    if (h) return h.id;
  }
  return (list[0] && list[0].id) || '';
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
    toInput: '<path d="M7.5 4.5 4 8l3.5 3.5M4.5 8H11a2.5 2.5 0 0 1 2.5 2.5v2"/>',
    file: '<path d="M9.2 2.6H5.4a1.2 1.2 0 0 0-1.2 1.2v8.4a1.2 1.2 0 0 0 1.2 1.2h5.2a1.2 1.2 0 0 0 1.2-1.2V5.4z"/><path d="M9.2 2.6v2.8h2.8"/>'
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
      var savedChatId = num(localStorage.getItem('allharness.cockpit.chatId') || localStorage.getItem('flow' + 'ops.cockpit.chatId'));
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
  if (!root.querySelector('.cg-main')) { cgBuildShell(root); }
  if (window.CgPerf && CgPerf.hydrateColdStart) CgPerf.hydrateColdStart();
  cgLoadProjects(false); cgLoadModels(cgState.harness);
  cgRenderSelectors(); cgRenderHeader(); cgRenderSidebar(); cgRenderThread();
  cgRefreshList(true); if (!cgState.rightCollapsed) cgRefreshSources(false);
  if (cgState.chatId) { cgState.autoReconnectChatId = num(cgState.chatId); cgRefreshDetail(); }
  cgSchedulePoll();
}

function cgUnmountWorkspace() {
  if (typeof window.abDialogFsExit === 'function') window.abDialogFsExit('chat');
  cgState.mounted = false; clearTimeout(cgState.pollTimer); cgState.pollTimer = 0;
  clearInterval(acpChatUi.timer); clearTimeout(acpChatUi.previewTimer); acpChatUi.timer = 0;
}

function cgLoadProjects(force) {
  if (cgState.projectsLoading || (cgState.projects.length && !force)) return;
  var request = ++cgState.projectRequest, items = [];
  cgState.projectsLoading = true;
  function loadPage(n) {
    return fetchJson('/_board/api/projects?page=' + n + '&pageSize=100', {headers:headers()}, 7000).then(function(res) {
      if (request !== cgState.projectRequest) return;
      if (!res.ok || !res.body || !res.body.ok) throw new Error((res.body && res.body.error) || res.error || acpText('项目列表加载失败', 'Could not load projects'));
      var batch = Array.isArray(res.body.items) ? res.body.items : (Array.isArray(res.body.projects) ? res.body.projects : []);
      batch.forEach(function(p) { if (p && p.key && p.status !== 'archived') items.push(p); });
      var pages = Math.max(1, num(res.body.pages || 1));
      if (n < pages && n < 8) return loadPage(n + 1);
      cgState.projects = items;
      cgState.projectIndex = Object.create(null);
      items.forEach(function(project) { if (project.key) cgState.projectIndex[project.key] = project; });
      cgState.projectOptionsHtml = items.map(function(project) {
        return '<option value="' + esc(project.key) + '" title="' + esc(project.rootPath || '') + '">' + esc(project.label || project.key) + '</option>';
      }).join('');
      cgState.projectRevision++;
      cgState.projectsLoading = false;
      cgRenderProjectSelect();
      cgRenderSelectors();
    });
  }
  loadPage(1).catch(function(err) {
    if (request !== cgState.projectRequest) return;
    cgState.projectsLoading = false;
    logOp((err && err.message) || acpText('项目列表加载失败', 'Could not load projects'), true);
    cgRenderProjectSelect();
  });
}

function cgRenderProjectSelect() {
  var sel = $('cg-project-sel'); if (!sel) return;
  var locked = typeof gpIsLocked === 'function' && gpIsLocked();
  if (locked) cgState.projectKey = gpGetProject();
  var selected = cgState.projectKey || '';
  var unknownKey = selected && !cgState.projectIndex[selected] ? selected : '';
  var lang = document.documentElement.lang || '';
  if (sel.dataset.projectRevision !== String(cgState.projectRevision) || sel.dataset.unknownKey !== unknownKey || sel.dataset.lang !== lang) {
    var opts = '<option value="">' + esc(acpText('自动判断项目', 'Detect from request')) + '</option>' + cgState.projectOptionsHtml;
    if (unknownKey) opts += '<option value="' + esc(unknownKey) + '">' + esc(unknownKey) + '</option>';
    sel.innerHTML = opts;
    sel.dataset.projectRevision = String(cgState.projectRevision);
    sel.dataset.unknownKey = unknownKey;
    sel.dataset.lang = lang;
  }
  sel.value = selected;
  sel.classList.toggle('pinned', !!selected);
  var baseDisabled = !!(cgState.sending || cgState.projectUpdating || (cgState.chatId && !cgState.detail) || (cgState.detail && (cgState.detail.running || cgState.detail.booting || cgState.detail.status === 'starting')));
  var proj = selected && cgState.projectIndex[selected];
  var unlockedTitle = selected
    ? acpText('已绑定项目：' + ((proj && proj.label) || selected) + (proj && proj.rootPath ? (' (' + proj.rootPath + ')') : '') + ' — 本会话仅修改该项目，节约 Token', 'Pinned project: ' + selected)
    : acpText('不绑定项目；按对话内容自动匹配网关注册项目', 'No pinned project; auto-detect from request');
  if (typeof gpApplyLockState === 'function') {
    gpApplyLockState(sel, { value: selected, baseDisabled: baseDisabled, unlockedTitle: unlockedTitle });
  } else {
    sel.disabled = baseDisabled;
    sel.title = unlockedTitle;
  }
}

function cgSyncSendBtnState() {
  var btn = $('cg-send-btn'); if (!btn) return;
  var chat = cgState.detail;
  var isRun = !!(chat && chat.running);
  var isBooting = !!(chat && (chat.booting || chat.status === 'starting'));
  var isStoppable = isRun || isBooting;
  var inp = $('cg-input');
  var hasContent = !!(
    (inp && inp.value && inp.value.trim()) ||
    (cgState.attachments && cgState.attachments.length) ||
    cgStateInitFiles().some(function(a) { return a.id && !a.uploading; })
  );
  btn.classList.toggle('has-draft', !isStoppable && !cgState.sending && hasContent);
  btn.classList.toggle('is-sending', !!cgState.sending && !isStoppable);
  var intBtn = $('cg-interrupt-btn');
  if (intBtn) intBtn.hidden = !(isStoppable && hasContent);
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
        '<div class="cg-list-label" style="display:flex;align-items:center;justify-content:space-between"><span>' + esc(acpText('最近对话', 'Recent conversations')) + '</span><button type="button" class="btn sm" id="cg-global-search-btn" title="Ctrl+K" style="padding:2px 6px;font-size:11px">' + esc(acpText('全局搜', 'Search')) + '</button></div>' +
      '</div>' +
      '<div class="cg-side-list" id="cg-sess-list"><div class="empty">' + gatewayEmptyIcon('chat') + esc(acpText('暂无对话，点击上方新建', 'No chats yet')) + '</div></div>' +
      '<div class="cg-pager" id="cg-sess-pager" hidden></div>' +
    '</aside>' +
    '<div class="cg-main">' +
      '<header class="cg-head">' +
        '<div class="cg-head-left">' +
          '<button type="button" class="btn sm" id="cg-toggle-side" title="' + esc(acpText('折叠会话列表', 'Toggle sessions')) + '">' + gatewayIcon('panel-left') + '</button>' +
          '<span class="cg-target-label" id="cg-target-label">' + esc(acpText('目标客户端', 'Destination')) + '</span><div class="cg-harness-picker" id="cg-harness-picker"><button type="button" class="cg-harness-trigger" id="cg-harness-trigger" aria-haspopup="listbox" aria-expanded="false" aria-labelledby="cg-target-label cg-harness-trigger"></button><div class="cg-harness-menu" id="cg-harness-menu" role="listbox" hidden></div></div><select id="cg-harness-sel" class="cg-cli-select" hidden tabindex="-1" aria-hidden="true"></select>' +
          '<label for="cg-project-sel" class="cg-target-label">' + esc(acpText('项目', 'Project')) + '</label><select id="cg-project-sel" class="cg-project-picker" aria-label="' + esc(acpText('绑定网关项目', 'Bind gateway project')) + '"></select>' +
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
          '<button type="button" class="btn sm" id="cg-toggle-fullscreen" data-dialog-fs-toggle="chat" aria-pressed="false" title="' + esc(acpText('浏览器区域全屏', 'Viewport fullscreen')) + '" aria-label="' + esc(acpText('浏览器区域全屏', 'Viewport fullscreen')) + '"></button>' +
        '</div>' +
      '</header>' +
      '<div id="cg-banner-host"></div>' +
      '<div id="cg-gui-bridge-bar" class="cg-gui-bridge-bar" hidden></div>' +
      '<div class="cg-thread-wrap" id="cg-thread-wrap">' +
        '<div class="cg-thread" id="cg-thread"></div>' +
        '<div class="cg-scroll-anchor"><button type="button" class="btn sm cg-scroll-btn" id="cg-scroll-bottom" hidden>↓ ' + esc(acpText('回到底部', 'Scroll to bottom')) + '</button></div>' +
      '</div>' +
      '<div class="cg-connect-overlay" id="cg-connect-overlay" hidden></div>' +
      '<div id="cg-perm-host" style="padding:0 20px"></div>' +
      '<div class="cg-composer-wrap">' +
        '<div class="cg-composer">' +
          '<div id="cg-attach-bar" class="cg-attach-bar" style="display:none"></div>' +
          '<div id="cg-file-bar" class="cg-attach-bar" style="display:none"></div>' +
          '<textarea id="cg-input" rows="2" placeholder="' + esc(acpText('输入交接意图或追问给目标 CLI… Enter 发送，Shift+Enter 换行（支持粘贴截图、拖拽或点击上传附件）', 'Describe handoff intent or message the CLI… Enter to send (paste, drag & drop, or click Attach)')) + '"></textarea>' +
          '<input type="file" id="cg-file-input" hidden multiple accept="image/*,.pdf,.txt,.md,.markdown,.json,.csv,.tsv,.yaml,.yml,.xml,.html,.htm,.css,.js,.ts,.tsx,.jsx,.vue,.py,.java,.go,.rs,.c,.cpp,.h,.hpp,.sh,.bat,.ps1,.sql,.log,.conf,.ini,.env,.toml,.docx,.xlsx,.pptx,.zip">' +
          '<div class="cg-composer-bar">' +
            '<div class="cg-controls">' +
              '<select id="cg-model-sel" title="Model"></select>' +
              '<select id="cg-effort-sel" title="Effort" style="display:none"></select>' +
              '<select id="cg-perm-sel" title="Permission / Sandbox"></select>' +
              '<button type="button" class="btn sm cg-bypass-btn off" id="cg-bypass-toggle" aria-pressed="false" title="' + esc(acpText('Bypass 当前已关闭（需确认权限）。点击一键开启免确认自动放行', 'Bypass is OFF (approval required). Click to enable auto-approve')) + '">' + cgIconSvg('bolt') + '<span class="cg-bypass-dot"></span><span>' + esc(acpText('Bypass 已关闭', 'Bypass OFF')) + '</span></button>' +
              '<select id="cg-cwd-sel" title="Worktree / CWD"></select>' +
              '<button type="button" class="cg-file-upload-btn" id="cg-file-btn" title="' + esc(acpText('选择上传多种格式附件（图片自动无损压缩，PDF/文档/代码/日志/压缩包等直接随消息解析）', 'Attach files (images, PDF, docs, code, logs, archives)')) + '"><svg viewBox="0 0 16 16" width="13.5" height="13.5" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round"><path d="M11.5 7.5 7.9 11.1a2.6 2.6 0 0 1-3.7-3.7l4.5-4.5a1.75 1.75 0 0 1 2.5 2.5l-4.4 4.4a.9.9 0 0 1-1.3-1.3l4-4"/></svg><span id="cg-file-btn-label">' + esc(acpText('上传附件', 'Attach')) + '</span></button>' +
            '</div>' +
            '<div class="cg-send-group">' +
              '<span id="cg-send-progress" class="cg-send-progress" style="display:none"></span>' +
              '<button type="button" class="btn sm" id="cg-interrupt-btn" hidden title="' + esc(acpText('立即打断当前回复并按新指令纠偏', 'Interrupt current turn and steer')) + '">' + esc(acpText('打断纠偏', 'Steer')) + '</button>' +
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
        '<div class="cg-src-toolbar" id="cg-src-toolbar">' +
          '<div class="cg-src-row cg-src-search-row">' +
            '<input id="cg-src-q" value="' + esc(cgState.sourceSearch) + '" placeholder="' + esc(acpText('搜索会话标题、目录或内容…', 'Search title, path, or content…')) + '">' +
            '<button type="button" class="btn sm cg-src-fold-btn" id="cg-src-filter-toggle" aria-expanded="false" title="' + esc(acpText('展开/收起客户端与范围筛选，增大列表可视面积', 'Expand/collapse client & scope filters')) + '"><svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M2 3.5h12l-4.5 5v4l-3 1.5v-5.5L2 3.5z"/></svg><span>' + esc(acpText('筛选', 'Filter')) + '</span><span class="cg-src-filter-badge" id="cg-src-filter-badge" hidden></span><svg class="cg-fold-chev" viewBox="0 0 16 16" width="11" height="11" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6l4 4 4-4"/></svg></button>' +
            '<button type="button" class="btn sm cg-src-icon-btn" id="cg-src-refresh" title="' + esc(acpText('重新扫描最近客户端任务', 'Rescan client tasks')) + '" aria-label="' + esc(acpText('重新扫描', 'Rescan')) + '">' + gatewayIcon('refresh') + '</button>' +
          '</div>' +
          '<div class="cg-src-filters-wrap" id="cg-src-filters-wrap" hidden>' +
            '<div class="client-filters" id="cg-source-clients" role="group" aria-label="' + esc(acpText('按客户端筛选来源任务', 'Filter source tasks by client')) + '"></div>' +
            '<div class="cg-src-row cg-src-toggles"><label class="cg-src-check"><input type="checkbox" id="cg-src-proj"' + (cgState.sourceProjectOnly ? ' checked' : '') + '> ' + esc(acpText('仅当前项目', 'This project')) + '</label>' +
              '<label class="cg-src-check" id="cg-src-match-label" hidden><input type="checkbox" id="cg-src-match"> ' + esc(acpText('仅关联任务', 'Task matches only')) + '</label>' +
              '<button type="button" class="cg-src-clear-btn" id="cg-src-filter-clear" hidden>' + esc(acpText('重置筛选', 'Reset')) + '</button></div>' +
          '</div>' +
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
  if (window.cgMcpPicker) window.cgMcpPicker.mount();
  if (window.cgChainMgr) window.cgChainMgr.mount(); if (window.cgQNav) window.cgQNav.mount();
}

function cgSyncChromeButtons() {
  var sBtn = $('cg-toggle-side'), rBtn = $('cg-toggle-right'), dBtn = $('cg-btn-diff');
  if (sBtn) { var sOn = !cgState.sidebarCollapsed; sBtn.classList.toggle('active', sOn); sBtn.setAttribute('aria-pressed', String(sOn)); }
  if (rBtn) { var rOn = !cgState.rightCollapsed; rBtn.classList.toggle('active', rOn); rBtn.setAttribute('aria-pressed', String(rOn)); }
  if (dBtn) { var dOn = !cgState.rightCollapsed && cgState.rightTab === 'diff'; dBtn.classList.toggle('active', dOn); dBtn.setAttribute('aria-pressed', String(dOn)); }
  if (typeof window.abDialogFsSync === 'function') window.abDialogFsSync();
}

function cgModelEffortPolicy(harness, model, models) {
  var hid = String(harness || '').trim().toLowerCase();
  var mod = String(model || '').trim();
  var meta = Array.isArray(models) ? models.find(function(m) { return (typeof m === 'string' ? m : m.id) === mod; }) : null;
  if (meta && typeof meta === 'object' && meta.supportsEffort === false) {
    return {supported: false, reason: meta.effortReason || 'unsupported', efforts: []};
  }
  if (hid === 'agy' && mod) {
    if (/orchestrator/i.test(mod)) return {supported: false, reason: 'unsupported', efforts: []};
    if (/-(low|medium|high|xhigh|max)$/i.test(mod)) return {supported: false, reason: 'embedded', efforts: []};
  }
  if (hid === 'opencode' && mod && mod.indexOf('#') >= 0) return {supported: false, reason: 'embedded', efforts: []};
  var fallbackEfforts = null;
  if (hid === 'claude-code' && mod) {
    if (/haiku/i.test(mod)) return {supported: false, reason: 'unsupported', efforts: []};
    if (/sonnet/i.test(mod)) fallbackEfforts = ['low', 'medium', 'high', 'max'];
  } else if (hid === 'codex' && /luna/i.test(mod)) {
    fallbackEfforts = ['low', 'medium', 'high', 'xhigh', 'max'];
  }
  return {supported: true, reason: '', efforts: (meta && typeof meta === 'object' && Array.isArray(meta.efforts) && meta.efforts.length) ? meta.efforts : fallbackEfforts};
}

function cgRenderSelectors() {
  var hSel = $('cg-harness-sel');
  if (hSel) {
    var items = cgAvailableChatHarnesses();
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
    var curModel = cgState.model || spec.effectiveModel || spec.configuredModel || '';
    var ePol = cgModelEffortPolicy(cgState.harness, curModel, cgState.modelsByHarness[cgState.harness] || []);
    if (caps.supportsEffort && effs.length) {
      eSel.style.display = '';
      if (!ePol.supported) {
        cgState.effort = '';
        eSel.disabled = true;
        var naLbl = ePol.reason === 'embedded' ? acpText('模型已含档位', 'Tier in model') : acpText('该模型不支持档位', 'Effort N/A');
        eSel.title = ePol.reason === 'embedded'
          ? acpText('所选模型名称已内置推理档位，无需单独传 --effort', 'Tier is embedded in the selected model ID')
          : acpText('所选模型不支持 --effort 参数，调用时自动省略', 'Selected model does not support --effort');
        eSel.innerHTML = '<option value="" selected>' + esc(naLbl) + '</option>';
      } else {
        eSel.disabled = false;
        eSel.title = acpText('推理档位 / Effort', 'Effort');
        var optEffs = ePol.efforts ? ePol.efforts.map(function(x) { return typeof x === 'string' ? x : x.id; }).filter(Boolean) : effs;
        if (cgState.effort && optEffs.indexOf(cgState.effort) < 0) cgState.effort = '';
        var curE = cgState.chatId ? (cgState.effort || '') : (cgState.effort || spec.configuredEffort || '');
        if (curE && optEffs.indexOf(curE) < 0) curE = '';
        eSel.innerHTML = '<option value="">' + esc(acpText('默认档位', 'Effort')) + '</option>' +
          optEffs.map(function(e) { return '<option value="' + esc(e) + '"' + (e === curE ? ' selected' : '') + '>' + esc(e) + '</option>'; }).join('');
      }
    } else {
      eSel.style.display = 'none';
      eSel.disabled = false;
    }
    if (window.uiSelectSync) window.uiSelectSync(eSel);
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
      var appliedP = (cgState.detail && cgState.detail.meta && cgState.detail.meta.appliedPermissionMode) || '';
      var appliedHint = appliedP ? acpText(' · CLI 实测生效: ' + appliedP, ' · CLI applied: ' + appliedP) : '';
      byBtn.classList.toggle('on', on);
      byBtn.classList.toggle('off', !on);
      byBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      byBtn.title = (on
        ? acpText('Bypass 免确认自动放行已开启：CLI 将自动执行文件修改与命令。点击切回默认权限', 'Bypass auto-approve is ON. Click to switch back to default permissions')
        : acpText('Bypass 当前已关闭（需确认权限）。点击一键开启免确认自动放行', 'Bypass is OFF (approval required). Click to enable auto-approve')) + appliedHint;
      byBtn.innerHTML = cgIconSvg('bolt') + '<span class="cg-bypass-dot"></span><span>' + esc(on ? acpText('Bypass 已开启', 'Bypass ON') : acpText('Bypass 已关闭', 'Bypass OFF')) + '</span>';
    }
    var compEl = document.querySelector('.cg-composer');
    if (compEl) compEl.classList.toggle('bypass-active', cgIsBypass(curP, cgState.harness));
  }
  var cSel = $('cg-cwd-sel');
  if (cSel) {
    var locked = typeof gpIsLocked === 'function' && gpIsLocked();
    if (locked) {
      cgState.projectKey = gpGetProject();
      var gpInfo = cgState.projectIndex[cgState.projectKey];
      if (gpInfo && gpInfo.rootPath) cgState.cwd = gpInfo.rootPath;
    }
    var wts = (state.harnesses && state.harnesses.worktrees) || [];
    var projs = cgState.projects || [];
    var pinnedProj = cgState.projectKey || '';
    var html = '';
    if (projs.length) {
      html += '<optgroup label="' + esc(acpText('网关注册项目（绑定省 Token）', 'Registered Projects')) + '">';
      projs.forEach(function(p) {
        var val = 'project:' + p.key;
        html += '<option value="' + esc(val) + '"' + (pinnedProj === p.key ? ' selected' : '') + ' title="' + esc(p.rootPath || '') + '">' + esc('[' + acpText('项目', 'Proj') + '] ' + (p.label || p.key)) + '</option>';
      });
      html += '</optgroup>';
    }
    var wtOpts = wts.map(function(w) {
      var selAttr = (!pinnedProj && w.path === cgState.cwd) ? ' selected' : '';
      return '<option value="' + esc(w.path) + '"' + selAttr + '>' + esc(w.name) + '</option>';
    }).join('');
    if (!pinnedProj && cgState.cwd && !wts.some(function(w) { return w.path === cgState.cwd; })) {
      wtOpts = '<option value="' + esc(cgState.cwd) + '" selected>' + esc(short(cgState.cwd, 26)) + '</option>' + wtOpts;
    }
    if (wtOpts) {
      html += projs.length ? ('<optgroup label="' + esc(acpText('工作区目录', 'Worktrees')) + '">' + wtOpts + '</optgroup>') : wtOpts;
    }
    cSel.innerHTML = html;
    var cwdDisabled = !!(cgState.sending || cgState.projectUpdating || (cgState.detail && (cgState.detail.running || cgState.detail.booting)));
    if (typeof gpApplyLockState === 'function') {
      gpApplyLockState(cSel, locked ? { value: 'project:' + pinnedProj, label: '[' + acpText('项目', 'Proj') + '] ' + pinnedProj } : { baseDisabled: cwdDisabled, unlockedTitle: 'Worktree / CWD' });
    } else {
      cSel.disabled = cwdDisabled;
    }
  }
  var srcProjEl = $('cg-src-proj');
  if (srcProjEl) {
    var srcLocked = typeof gpIsLocked === 'function' && gpIsLocked();
    srcProjEl.checked = srcLocked ? true : !!cgState.sourceProjectOnly;
    if (typeof gpApplyLockState === 'function') {
      gpApplyLockState(srcProjEl, { baseDisabled: false, unlockedTitle: '' });
    } else {
      srcProjEl.disabled = srcLocked;
    }
  }
  cgRenderProjectSelect();
  if (typeof cgRenderClientDock === 'function') cgRenderClientDock();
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
  var reqId = ++cgState.chatListRequest;
  var q = new URLSearchParams({limit: cgState.chatPageSize, offset: (cgState.chatPage - 1) * cgState.chatPageSize});
  if (cgState.search.trim()) q.set('q', cgState.search.trim());
  if (cgState.historyClient) q.set('client', cgState.historyClient);
  var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
  if (gp) q.set('project', gp);
  fetchJson('/_board/api/chat/list?' + q.toString(), {headers:headers()}, 7000).then(function(res) {
    if (reqId !== cgState.chatListRequest) return;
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
  var rows = cgState.chats || [], sbSig = num(cgState.chatId) + '|' + cgState.chatPage + '|' + cgState.chatTotal + '|' + cgState.historyClient + '|' + (typeof state !== 'undefined' && state ? state.lang : '') + '|' + rows.map(function(c) { return c.id + ':' + (c.updatedAt || '') + ':' + num(c.messageCount) + ':' + (c.running ? 1 : 0) + ':' + (c.status || '') + ':' + (c.projectKey || ''); }).join(';');
  if (sbSig === cgState._sidebarSig && list.firstElementChild) { if (typeof cgRenderClientDock === 'function') cgRenderClientDock(); return; }
  cgState._sidebarSig = sbSig;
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
    var projBadge = c.projectKey ? ('<span class="cg-sess-proj" title="' + esc(c.projectKey) + '">' + esc((cgState.projectIndex[c.projectKey] && cgState.projectIndex[c.projectKey].label) || c.projectKey) + '</span>') : '';
    var state = c.running ? acpText('进行中', 'live') : ((c.disconnected || c.status === 'interrupted') ? acpText('待连接', 'offline') : (c.status === 'error' ? acpText('错误', 'error') : ''));
    return '<div class="cg-sess' + active + '" data-cg-sess="' + c.id + '">' +
      harnessIconTileHtml(clientFamilyOf(c.harness) === 'other' ? 'unknown' : clientFamilyOf(c.harness)) +
      '<div class="cg-sess-body"><div class="cg-sess-top"><div class="cg-sess-title" title="' + esc(client + ' · ' + title) + '">' + esc(title) + '</div><span class="cg-sess-time">' + esc(cgCompactTime(c.lastMessageAt || c.updatedAt)) + '</span></div>' +
      '<div class="cg-sess-preview" title="' + esc(preview) + '">' + esc(preview) + '</div>' +
      '<div class="cg-sess-meta">' + pulse + '<span class="cg-sess-tag">' + esc(tag) + '</span>' + projBadge + '<span class="cg-sess-count">' + num(c.messageCount) + acpText(' 条', ' msgs') + '</span>' + (state ? '<span class="cg-sess-state">' + esc(state) + '</span>' : '') + '</div></div>' +
      '<button type="button" class="cg-sess-del" data-cg-del="' + c.id + '" title="' + esc(acpText('关闭会话', 'Close session')) + '">' + gatewayIcon('close') + '</button></div>';
  }).join('');
  if (typeof cgRenderClientDock === 'function') cgRenderClientDock();
}

function cgRecentFirst(a, b) { return String(b.updatedAt || '').localeCompare(String(a.updatedAt || '')) || num(b.id) - num(a.id); }

function cgSwitchDraft(key) {
  if (key === cgState.draftKey) return;
  var input = $('cg-input');
  cgState.drafts[cgState.draftKey] = {text: input ? input.value : cgState.draftText, attachments: cgState.attachments, fileAttachments: cgStateInitFiles(), projectKey: cgState.projectKey || ''};
  cgState.draftKey = key;
  var next = cgState.drafts[key] || {};
  cgState.draftText = next.text || '';
  cgState.attachments = next.attachments || [];
  cgState.fileAttachments = next.fileAttachments || [];
  var defProj = (typeof gpIsLocked === 'function' && gpIsLocked()) ? gpGetProject() : '';
  cgState.projectKey = next.projectKey || defProj;
  cgState.optimisticUserMsg = null;
  if (input) { input.value = cgState.draftText; input.style.height = 'auto'; }
  cgRenderAttachBar();
  cgRenderFileBar();
  cgSyncSendBtnState();
  if (window.cgMcpPicker) window.cgMcpPicker.syncFromChat(null);
}

function cgSelectSession(chatId, harness, taskId) {
  var selected = cgState.chats.find(function(c) { return num(c.id) === num(chatId); }) || {};
  var nextChatId = num(chatId);
  var nextTask = num(taskId == null ? selected.taskId : taskId);
  var taskChanged = cgState.taskId !== nextTask;
  var promptHost = $('cg-connect-overlay');
  var promptChatId = promptHost && !promptHost.hidden ? num(promptHost.dataset.chatKey) : 0;
  if (promptChatId && promptChatId !== nextChatId) cgState.connectPromptDismissed[promptChatId] = true;
  cgSwitchDraft('chat:' + chatId);
  cgState.chatId = nextChatId;
  cgPersistChatId(cgState.chatId);
  cgState.autoReconnectChatId = cgState.chatId;
  cgState.harness = harness || selected.harness || cgState.harness;
  cgState.projectKey = selected.projectKey || '';
  cgState.taskId = nextTask;
  cgState.detail = num((cgState.detail || {}).id) === cgState.chatId ? cgState.detail : null;
  cgState.msgSigs = Object.create(null);
  cgState.userScrolledUp = false; cgState.qnavHoldUntil = 0;
  cgState.renderedChatId = 0; if (window.cgQNav) window.cgQNav.resetWindow();
  cgRenderSidebar();
  cgRenderSelectors();
  cgRenderHeader();
  cgRenderThread();
  if (window.cgMcpPicker) window.cgMcpPicker.syncFromChat(cgState.detail || null);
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
  cgState.projectKey = task.project || '';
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
  if (!cgState.chatId) return; if (window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory()) return;
  var reqChatId = num(cgState.chatId);
  var reqSeq = ++cgState.detailRequest;
  cgState.lastDetailAt = Date.now();
  var incQs = (cgState.detail && num(cgState.detail.id) === reqChatId && cgState.lastServerTs > 0)
    ? ('&updatedAfter=' + encodeURIComponent(String(Math.max(0, cgState.lastServerTs - 0.5))))
    : '&limit=60';
  fetchJson('/_board/api/chat/detail?id=' + encodeURIComponent(reqChatId) + incQs, {headers:headers()}, 6000).then(function(res) {
    if (reqSeq !== cgState.detailRequest || num(cgState.chatId) !== reqChatId) return;
    if (window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory()) return;
    if (!res.ok || !res.body || !res.body.ok || !res.body.chat) {
      if (res.status === 404 || (res.body && res.body.ok === false)) {
        cgState.chatId = 0; cgState.detail = null; cgState.lastServerTs = 0; cgPersistChatId(0);
        cgRenderHeader(); cgRenderThread(); cgRefreshList(true);
      } else { cgSchedulePoll(1500); }
      return;
    }
    var chat = res.body.chat;
    var prevD = cgState.detail;
    var deltaMsgs = chat.messagesDelta || [];
    if (chat.incremental && prevD && num(prevD.id) === reqChatId) {
      var existingMsgs = (prevD.messages || []).slice();
      var idxById = Object.create(null);
      existingMsgs.forEach(function(m, idx) { idxById[String(m.id)] = idx; });
      deltaMsgs.forEach(function(dm) {
        var k = String(dm.id);
        if (idxById[k] != null) existingMsgs[idxById[k]] = dm;
        else { idxById[k] = existingMsgs.length; existingMsgs.push(dm); }
      });
      chat.messages = existingMsgs;
    }
    if (chat.serverTs) cgState.lastServerTs = Number(chat.serverTs) || 0;
    var selectorsChanged = cgState.harness !== (chat.harness || cgState.harness) || cgState.model !== (chat.model || '') || cgState.permissionMode !== (chat.permissionMode || 'default') || cgState.effort !== (chat.effort || '') || cgState.cwd !== (chat.cwd || cgState.cwd) || cgState.projectKey !== (chat.projectKey || '');
    var noOpInc = !!(chat.incremental && !deltaMsgs.length && !selectorsChanged && prevD && prevD.status === chat.status && !!prevD.running === !!chat.running && !!prevD.booting === !!chat.booting && !!prevD.canSend === !!chat.canSend && ((prevD.pendingPermissions || []).length === (chat.pendingPermissions || []).length) && ((prevD.liveActivity && prevD.liveActivity.label) === (chat.liveActivity && chat.liveActivity.label)) && (!(prevD.liveActivity && prevD.liveActivity.stalled) === !(chat.liveActivity && chat.liveActivity.stalled)));
    cgState.detail = chat;
    if (noOpInc) { cgSchedulePoll(); return; }
    cgState.harness = chat.harness || cgState.harness; cgState.model = chat.model || '';
    cgState.permissionMode = chat.permissionMode || 'default'; cgState.effort = chat.effort || '';
    cgState.cwd = chat.cwd || cgState.cwd; cgState.projectKey = chat.projectKey || '';
    if (cgState.taskId !== num(chat.taskId)) { cgState.taskId = num(chat.taskId); cgRefreshSources(false); }
    cgLoadModels(cgState.harness);
    if (selectorsChanged) cgRenderSelectors(); else cgRenderProjectSelect();
    cgRenderHeader();
    if (!chat.incremental && window.cgQNav) window.cgQNav.syncWindowMeta(chat);
    if (!chat.incremental && window.CgPerf && CgPerf.writeSessionCache) CgPerf.writeSessionCache(chat);
    cgRenderThread();
    if (window.cgMcpPicker) window.cgMcpPicker.syncFromChat(chat);
    if (window.cgChainMgr) window.cgChainMgr.syncFromChat(chat);
    if (typeof cgRenderQueuedBar === 'function') cgRenderQueuedBar();
    cgRenderContextAudit(); cgSchedulePoll();
    var autoId = cgState.autoReconnectChatId;
    if (autoId && autoId === num(chat.id)) { cgState.autoReconnectChatId = 0; if (cgShouldAutoReconnect(chat)) cgReconnectSession(chat.id, true); }
  });
}

function cgSchedulePoll(overrideMs) {
  clearTimeout(cgState.pollTimer);
  if (!cgState.mounted || document.hidden) return;
  var ps = cgState.detail && cgState.detail.meta && cgState.detail.meta.pendingSeed && cgState.detail.meta.pendingSeed.status;
  var running = !!(cgState.detail && (cgState.detail.running || cgState.detail.booting || cgState.detail.status === 'starting' || ps === 'pending' || ps === 'sending'));
  var sseLive = typeof state !== 'undefined' && state && state.sseState === 'sse';
  var delay = typeof overrideMs === 'number' ? overrideMs : (running ? (sseLive ? 3500 : 450) : (sseLive ? 8000 : 5000));
  cgState.pollTimer = setTimeout(function() {
    if (!cgState.mounted || document.hidden) return;
    if (cgState.chatId) cgRefreshDetail();
    if (running && !sseLive) cgRefreshList(false);
  }, delay);
}

function cgOnSseChange() {
  if (!cgState.mounted || document.hidden || !cgState.chatId) return;
  clearTimeout(cgState.sseTimer);
  cgState.sseTimer = setTimeout(function() {
    if (!cgState.mounted || document.hidden || !cgState.chatId) return;
    var active = !!(cgState.detail && (cgState.detail.running || cgState.detail.booting || cgState.detail.status === 'starting'));
    if (active || (Date.now() - (cgState.lastDetailAt || 0)) >= 180) {
      cgRefreshDetail();
    }
  }, 70);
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
    projectKey: cgState.projectKey || '',
    model: cgState.model || '', permissionMode: cgState.permissionMode || 'default', effort: cgState.effort || ''
  }, 20000).then(function(res) {
    if (cgState.reconnectingChatId === id) cgState.reconnectingChatId = 0;
    if (!res.ok || !res.body || !res.body.ok) { cgRenderHeader(); logOp((res.body && res.body.error) || res.error || acpText('重连失败', 'Reconnect failed'), true); return; }
    cgMarkConnectMs(id); if (num(cgState.chatId) === id) {
      var viewingHist = !!(window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory());
      if (res.body.chat) {
        if (viewingHist && cgState.detail) { cgState.detail.running = !!res.body.chat.running; cgState.detail.booting = !!res.body.chat.booting; cgState.detail.status = res.body.chat.status; cgState.detail.canSend = res.body.chat.canSend; }
        else cgState.detail = res.body.chat;
      } else if (!viewingHist) cgRefreshDetail();
      cgRenderHeader(); if (!viewingHist) cgRenderThread(); cgSchedulePoll();
    }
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
  if (chat.meta && (chat.meta.chatEngine === 'cli-turn' || chat.meta.chatEngine === 'openai-api') && chat.canSend) return false;
  return !!(chat.disconnected || chat.status === 'interrupted' || chat.canSend === false);
}

function cgConnectPromptHtml(chat) {
  var last = cgActivityLabel(chat) || '--';
  return '<div class="cg-connect-card" role="dialog" aria-modal="false" aria-label="' + esc(acpText('会话连接提示', 'Session connection prompt')) + '">' +
    '<button type="button" class="cg-connect-dismiss" data-cg-connect-dismiss title="' + esc(acpText('先不连接', 'Not now')) + '">' + gatewayIcon('close') + '</button>' +
    '<div class="cg-connect-orb" aria-hidden="true"><i></i><b></b></div>' +
    '<div class="cg-connect-kicker">' + esc(acpText('连接休眠', 'Connection paused')) + '</div>' +
    '<h3>' + esc(acpText('会话还在，连接已休眠', 'The session is intact, but offline')) + '</h3>' +
    '<p>' + esc(acpText('历史对话已保留。超过 30 分钟未活动，为避免误唤醒后台客户端，这次不会自动重连；点击其它会话也会关闭此提示。', 'History is preserved. After 30 minutes of inactivity the client is not auto-restarted; selecting another chat closes this notice.')) + '</p>' +
    '<div class="cg-connect-meta">' + esc(acpText('最近活跃 ', 'Last active ') + last + acpText(' · 30 分钟内再次打开会自动连接', ' · reopening within 30m auto-connects')) + '</div>' +
    '<div class="cg-connect-actions"><button type="button" class="btn primary" data-cg-reconnect>' + esc(acpText('立即快速连接', 'Connect now')) + '</button><button type="button" class="btn" data-cg-connect-dismiss>' + esc(acpText('先看看记录', 'Review history')) + '</button></div></div>';
}

function cgRenderConnectPrompt() {
  // 断联时不再弹出居中遮罩阻断阅读或输入；直接输入发送即可自动重连并发送。
  var host = $('cg-connect-overlay'); if (!host) return;
  host.hidden = true;
  host.innerHTML = '';
  delete host.dataset.chatKey;
}

function cgIsAuthError(msg) {
  var s = String(msg || '').toLowerCase();
  if (!s) return false;
  return /not logged in|auth login|requires login|unauthorized|invalid api key|api_key|api key|401|未登录|请先登录|认证|登录/.test(s);
}

function cgIsRateLimitError(msg) {
  var s = String(msg || '').toLowerCase();
  if (!s) return false;
  return /\b429\b|rate[\s_-]*limit|too many requests|quota exceeded|overloaded|resource_exhausted|请求过于频繁|限流|配额/.test(s);
}

// CLI shim 能解析到，但进程一启动就崩：典型的「入口模块缺失 / 安装已损坏」，
// 不是登录态问题——应引导一键重装（官方包会覆盖损坏的 shim），而不是让用户去登一个起不来的 CLI。
function cgIsBrokenClientError(msg) {
  var s = String(msg || '').toLowerCase();
  if (!s) return false;
  return /module_not_found|cannot find module|enoent|no such file or directory|spawn\s+\S+\s+enoent|not recognized as an internal|is not recognized/.test(s);
}

function cgCliInstall(harness) {
  if (!harness || cgState.cliInstalling[harness]) return;
  cgState.cliInstalling[harness] = true;
  cgRenderHeader();
  var finish = function(err) {
    delete cgState.cliInstalling[harness];
    if (err) logOp(err, true);
    cgRenderHeader();
  };
  var poll = function(attempt) {
    acpPost('harnesses/install', {harness: harness, statusOnly: true}, 15000).then(function(res) {
      var st = res.body && res.body.status;
      if (st === 'succeeded') {
        finish('');
        logOp(acpText('客户端已修复安装，正在重连会话…', 'Client reinstalled; reconnecting…'));
        cgReconnectSession(cgState.chatId, false);
        if (cgState.lastSentChatId === num(cgState.chatId) && (cgState.lastSentText || cgState.lastSentAttachments.length)) {
          var t = cgState.lastSentText, a = cgState.lastSentAttachments.slice();
          setTimeout(function() { cgSendOrStop(t, a); }, 1200);
        }
        return;
      }
      if (st === 'failed') { finish((res.body && res.body.error) || acpText('自动修复安装失败', 'Repair install failed')); return; }
      if (attempt < 120) setTimeout(function() { poll(attempt + 1); }, 2000);
      else finish(acpText('修复安装超时，请在终端检查安装状态', 'Repair timed out; check install in a terminal'));
    }).catch(function(err) {
      finish((err && err.message) || acpText('修复安装状态查询失败', 'Failed to poll install status'));
    });
  };
  acpPost('harnesses/install', {harness: harness}, 15000).then(function(res) {
    if (!res.ok || !res.body || !res.body.ok) { finish((res.body && res.body.error) || acpText('自动发起修复安装失败', 'Failed to start repair install')); return; }
    poll(0);
  }).catch(function(err) {
    finish((err && err.message) || acpText('自动发起修复安装失败', 'Failed to start repair install'));
  });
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
      var appliedPerm = (chat.meta && chat.meta.appliedPermissionMode) || '';
      var permChip = '';
      if (appliedPerm) {
        var permWarn = cgIsBypass(appliedPerm, chat.harness);
        permChip = ' <span class="chip' + (permWarn ? ' warn' : '') + '" title="' + esc(permWarn ? acpText('CLI 启动回报 (system/init) 实测已生效，覆盖默认配置文件', 'Verified via CLI startup (system/init), overriding default config') : acpText('CLI 启动回报 (system/init) 实测生效权限', 'Verified via CLI startup (system/init)')) + '">' + esc(acpText(permWarn ? 'CLI实测: ' : '权限实测: ', 'CLI: ') + appliedPerm) + '</span>';
      }
      sp.innerHTML = '<span class="chip ' + cls + '" title="' + esc(chat.lastError || '') + '">' + esc(stLabel + sidShort) + '</span>' + permChip;
    }
  }
  var bannerHost = $('cg-banner-host');
  if (bannerHost) {
    var pendingSeed = (chat && chat.meta && chat.meta.pendingSeed) || null;
    if (chat && chat.status === 'error') {
      var errMsg = chat.lastError || acpText('会话连接异常或进程已退出', 'Session connection failed');
      var seedErr = pendingSeed && pendingSeed.status === 'error' && pendingSeed.error && pendingSeed.error !== errMsg ? (' · ' + pendingSeed.error) : '';
      var retryLastBtn = cgState.lastSentChatId === cgState.chatId && (cgState.lastSentText || cgState.lastSentAttachments.length) ? '<button type="button" class="btn sm" data-cg-retry-last>' + esc(acpText('重试上一条', 'Retry last')) + '</button>' : '';
      var errFull = errMsg + seedErr;
      var brokenClient = cgIsBrokenClientError(errFull);
      var hInfo = (((state.harnesses && state.harnesses.items) || []).find(function(h) { return h.id === chat.harness; })) || null;
      var canInstall = brokenClient && hInfo && hInfo.install && hInfo.install.canInstall;
      var installUrl = brokenClient && hInfo && hInfo.install ? (hInfo.install.download || hInfo.install.docs || '') : '';
      var canLogin = state.role === 'operator' && chat.harness && (!hInfo || !hInfo.login || hInfo.login.supported !== false);
      var installBtn = '';
      if (brokenClient && state.role === 'operator' && chat.harness) {
        if (canInstall || !hInfo) {
          var installing = !!cgState.cliInstalling[chat.harness];
          installBtn = '<button type="button" class="btn sm primary" data-cg-cli-install="' + esc(chat.harness) + '"' + (installing ? ' disabled' : '') + '>' +
            esc(installing ? acpText('正在修复安装…', 'Repairing install…') : acpText('一键修复安装', 'Repair install')) + '</button>';
        } else if (installUrl) {
          installBtn = '<a class="btn sm primary" target="_blank" rel="noopener noreferrer" href="' + esc(installUrl) + '">' +
            esc(acpText('官方安装入口', 'Official installer')) + '</a>';
        }
      }
      var loginTarget = (hInfo && hInfo.kind === 'ide' && hInfo.companionCli) ? hInfo.companionCli : chat.harness;
      var loginBtn = ((cgIsAuthError(errFull) || brokenClient) && canLogin)
        ? '<button type="button" class="btn sm' + (installBtn ? '' : ' primary') + '" data-cg-cli-login="' + esc(loginTarget) + '">' +
          esc(brokenClient ? acpText('仍要发起登录', 'Login anyway') : acpText('立即登录并接入', 'Login & Connect')) + '</button>'
        : '';
      var rateLimited = !brokenClient && cgIsRateLimitError(errFull);
      var errTitle = brokenClient
        ? acpText('客户端不可用：', 'Client unavailable: ')
        : (rateLimited ? acpText('上游限流/配额受限：', 'Upstream rate limited: ') : acpText('会话连接失败：', 'Connection error: '));
      var errHint = brokenClient
        ? ' ' + (canInstall || !hInfo
            ? acpText('（CLI 入口文件缺失或已损坏——一键修复会重装官方包；若它提示未登录再点登录）', '(CLI entry module missing or broken — repair reinstalls the official package; login after if prompted)')
            : acpText('（CLI 入口文件缺失或已损坏，网关无法自动修复——请走官方安装入口重装后再试）', '(CLI entry module missing or broken; gateway cannot auto-repair — reinstall via the official installer)'))
        : '';
      var errLogCount = (Array.isArray(chat.errorLog) ? chat.errorLog.length : 0) || (Array.isArray(chat.stderrTail) ? chat.stderrTail.length : 0);
      var errLogBtn = errLogCount ? '<button type="button" class="btn sm" data-cg-show-errlog>' + esc(acpText('异常日志 (' + errLogCount + ')', 'Error log (' + errLogCount + ')')) + '</button>' : '';
      bannerHost.innerHTML = '<div class="cg-banner err"><div class="cg-banner-text"><b>' + esc(errTitle) + '</b>' + esc(errMsg + seedErr + errHint) + '</div><div class="cg-banner-actions">' + errLogBtn + installBtn + loginBtn + retryLastBtn + '<button type="button" class="btn sm' + ((installBtn || loginBtn) ? '' : ' primary') + '" data-cg-reconnect>' + esc(acpText('重新连接并继续', 'Reconnect & continue')) + '</button></div></div>';
    } else if (chat && (cgNeedsReconnect(chat) || chat.status === 'interrupted')) {
      var interrupted = chat.status === 'interrupted';
      var isCliTurn = !!(chat.meta && chat.meta.chatEngine === 'cli-turn');
      var title = interrupted ? acpText('CLI 会话已中断：', 'CLI session interrupted: ') : acpText('底层 CLI 已断联：', 'CLI disconnected: ');
      var body = (interrupted && isCliTurn)
        ? acpText('本轮执行已中断（进程已退出或网关重启），历史对话已保留；直接发送「继续」或点击「重新生成」即可续接。', 'This turn was interrupted (process exited or gateway restarted). History is preserved; send "continue" or click Retry to resume.')
        : acpText('历史对话已保留，直接输入内容发送即可自动重连并继续。', 'History is preserved; send any message to auto-reconnect and continue.');
      bannerHost.innerHTML = '<div class="cg-banner warn"><div class="cg-banner-text"><b>' + esc(title) + '</b>' + esc(body) + '</div><div class="cg-banner-actions"><button type="button" class="btn sm" data-cg-reconnect>' + esc(acpText('立即重连', 'Reconnect')) + '</button></div></div>';
    } else if (chat && (chat.status === 'starting' || chat.booting || (pendingSeed && (pendingSeed.status === 'pending' || pendingSeed.status === 'sending')))) {
      var actLbl = (chat.liveActivity && chat.liveActivity.label) || acpText('正在连接 CLI 会话并准备发送，请稍候…', 'Connecting CLI session…');
      bannerHost.innerHTML = '<div class="cg-banner info"><div class="cg-banner-text">' + esc(actLbl) + '</div><div class="cg-banner-actions"><button type="button" class="btn sm" data-cg-cancel-boot>' + esc(acpText('取消连接', 'Cancel')) + '</button></div></div>';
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
    var isBooting = !!(chat && (chat.booting || chat.status === 'starting'));
    var isStoppable = isRun || isBooting;
    var ps2 = chat && chat.meta && chat.meta.pendingSeed && chat.meta.pendingSeed.status;
    var isBusy = !!(cgState.sending || isStoppable || (ps2 === 'pending' || ps2 === 'sending'));
    btn.classList.toggle('stop', isStoppable);
    btn.innerHTML = cgIconSvg(isStoppable ? 'stop' : 'send');
    var destination = chat && chat.harness || cgState.harness || cgPickDefaultHarness();
    btn.title = isRun
      ? acpText('停止生成', 'Stop')
      : (isBooting ? acpText('取消连接', 'Cancel connection') : acpText('发送给 ' + harnessShortLabel(destination) + '（断联时自动重连）', 'Send to ' + harnessShortLabel(destination)));
    btn.setAttribute('aria-label', btn.title);
    btn.disabled = (cgState.sending && !isStoppable) || (!!cgState.chatId && !chat);
    cgSyncSendBtnState();
    var prog = $('cg-send-progress');
    if (prog) {
      if (isBusy) {
        var act2 = (chat && chat.liveActivity) || {};
        var sec = act2.elapsedSec != null ? (' ' + act2.elapsedSec + 's') : '';
        var pLabel = cgState.sending
          ? (cgState.sendPhase === 'connecting' ? acpText('连接并发送中…', 'Connecting & sending…') : acpText('发送中…', 'Sending…'))
          : (isBooting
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
  cgRenderProjectSelect();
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
  if (typeof cgRenderClientDock === 'function') cgRenderClientDock();
}

function cgIsAgentLaneMsg(m) { return !!(m && (m.role === 'assistant' || m.role === 'tool') && !(m.meta && m.meta.contextTransfer)); }
function cgThoughtFoldHtml(item) { return '<details class="cg-thought-fold"><summary><span class="cg-fold-ico thought" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M8 2.2 9.3 5.7 12.8 7 9.3 8.3 8 11.8 6.7 8.3 3.2 7 6.7 5.7z"/></svg></span><span class="cg-fold-tag thought">' + esc(acpText('思考过程', 'Thinking')) + '</span><span class="cg-fold-title">' + esc(short((item.content || '').replace(/\s+/g, ' ').trim(), 56)) + '</span>' + cgFoldTimeHtml(item) + '<span class="cg-fold-chev" aria-hidden="true">›</span></summary><div class="cg-thought-body">' + cgRenderMarkdown(item.content || '', item.status === 'streaming') + '</div></details>'; }
function cgToolFoldHtml(item) { return '<details class="cg-tool-fold"><summary><span class="cg-fold-ico" aria-hidden="true"><svg viewBox="0 0 16 16"><path d="M4.5 5.5 7 8l-2.5 2.5M8.5 10.5h3"/></svg></span><span class="cg-fold-tag">' + esc(acpText('工具调用', 'Tool')) + '</span><span class="cg-fold-title">' + esc(short((item.content || '').split('\n')[0], 68)) + '</span>' + cgFoldTimeHtml(item) + '<span class="cg-fold-chev" aria-hidden="true">›</span></summary><pre class="cg-tool-pre">' + esc(item.content || '') + '</pre></details>'; }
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
function cgActivityTraceHtml(rows, chatRunning) {
  if (!rows || !rows.length) return '';
  var tools = 0, thoughts = 0, errs = 0, running = 0, interrupted = 0;
  rows.forEach(function(x) {
    if (x.role === 'tool') tools++; else thoughts++;
    var rowSt = String(x.status || '').toLowerCase();
    var st = (rowSt + ' ' + String((x.meta || {}).toolStatus || '') + ' ' + String((((x.meta || {}).tool) || {}).status || '')).toLowerCase();
    var isTerm = (rowSt === 'complete' || rowSt === 'completed' || rowSt === 'interrupted' || rowSt === 'cancelled' || rowSt === 'error' || rowSt === 'failed');
    var hasActive = st.indexOf('streaming') >= 0 || st.indexOf('in_progress') >= 0 || st.indexOf('running') >= 0 || st.indexOf('pending') >= 0;
    if (st.indexOf('error') >= 0 || st.indexOf('failed') >= 0) errs++;
    if (chatRunning !== false && !isTerm && hasActive) running++;
    else if (rowSt === 'interrupted' || rowSt === 'cancelled' || (chatRunning === false && !isTerm && hasActive)) interrupted++;
  });
  var bits = []; if (tools) bits.push(tools + acpText(' 工具', ' tools')); if (thoughts) bits.push(thoughts + acpText(' 思考', ' thoughts')); if (errs) bits.push(errs + acpText(' 失败', ' failed'));
  var latest = rows[rows.length - 1] || {}, latestText = short((latest.content || '').split('\n')[0] || (latest.role === 'tool' ? acpText('工具调用', 'Tool') : acpText('思考过程', 'Thinking')), 58);
  var stateText = running ? acpText('进行中', 'running') : (errs ? acpText('有失败', 'failed') : (interrupted ? acpText('已中断', 'interrupted') : acpText('已完成', 'done')));
  var items = rows.map(function(x) { return x.kind === 'thought' ? cgThoughtFoldHtml(x) : cgToolFoldHtml(x); }).join('');
  return '<details class="cg-activity-fold"><summary><span class="cg-activity-ico">' + cgIconSvg('bolt') + '</span><span class="cg-activity-title">' + esc(acpText('后台活动', 'Activity')) + '</span><span class="cg-activity-count">' + esc(bits.join(' · ') || String(rows.length)) + '</span><span class="cg-activity-latest' + (running ? ' running' : '') + '">' + esc((running ? acpText('正在：', 'Now: ') : acpText('最近：', 'Last: ')) + latestText) + '</span><span class="cg-activity-state' + (errs ? ' err' : '') + '">' + esc(stateText) + '</span><span class="cg-fold-chev" aria-hidden="true">›</span></summary><div class="cg-activity-body">' + items + '</div></details>';
}
function cgMessageNodeHtml(m, harness, opts) {
  opts = opts || {};
  var meta = m.meta || {};
  if (meta.contextTransfer) {
    var tInfo = typeof cgExtractMessageContextInfo === 'function' ? cgExtractMessageContextInfo(m) : null;
    if (tInfo && typeof cgSentContextCardHtml === 'function') {
      return '<div class="cg-bubble">' + cgSentContextCardHtml(m, tInfo) + '</div>';
    }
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
    var ctxInfo = typeof cgExtractMessageContextInfo === 'function' ? cgExtractMessageContextInfo(m) : null;
    var attHtml = ctxInfo && typeof cgSentContextCardHtml === 'function' ? cgSentContextCardHtml(m, ctxInfo) : '';
    var displayContent = ctxInfo ? ctxInfo.userText : (m.content || '');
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
    return '<div class="cg-msg-col user"><div class="cg-bubble' + (attHtml && !displayContent ? ' has-only-ctx' : '') + '">' + attHtml + cgFileAttachmentHtml(meta.fileAttachments) + (displayContent ? esc(displayContent) : '') + '</div>' + userFoot + '</div>';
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
    var partsHtml = cgPlanCardsHtml(plans) + cgActivityTraceHtml(activity, !!(cgState.detail && cgState.detail.running)) + answers.map(function(item) { return cgRenderMarkdown(item.content || '', item.status === 'streaming'); }).join('');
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
  var qnavHold = !!(cgState.qnavHoldUntil && Date.now() < cgState.qnavHoldUntil) || !!(window.cgQNav && window.cgQNav.isJumping && window.cgQNav.isJumping());
  var nearBottom = !qnavHold && !cgState.userScrolledUp && (wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 120);
  var switchedChat = cgState.renderedChatId !== cgState.chatId;
  var chat = cgState.detail;
  var msgs = ((chat && chat.messages) || []).slice();
  if (cgState.optimisticUserMsg && (!msgs.length || msgs[msgs.length - 1].role !== 'user' || msgs[msgs.length - 1].content !== cgState.optimisticUserMsg.content)) {
    msgs.push(cgState.optimisticUserMsg);
  }
  if (switchedChat) {
    box.innerHTML = '';
    cgState.msgSigs = Object.create(null);
    cgState.renderedChatId = cgState.chatId;
  }
  if (!msgs.length) {
    if (!box.querySelector('.cg-welcome')) { box.innerHTML = cgWelcomeHtml(); cgState.msgSigs = Object.create(null); } if (window.cgQNav) window.cgQNav.render(); return;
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
  var seen = Object.create(null), prevDom = null, domById = Object.create(null);
  Array.prototype.forEach.call(box.children, function(el) { var id = el.getAttribute && el.getAttribute('data-msg-id'); if (id) domById[id] = el; });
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
    var node = domById[mid] || null;
    var roleCls = item.roleCls;
    var payload = item.group || m;
    var chatHarness = (chat && chat.harness) || cgState.harness || '';
    if (!node) {
      node = document.createElement('div');
      node.className = 'cg-msg ' + roleCls + (isLastMsg ? ' is-last' : '') + (isEditing ? ' is-editing' : '');
      node.setAttribute('data-msg-id', mid);
      node.innerHTML = cgMessageNodeHtml(payload, chatHarness, opts);
      box.insertBefore(node, prevDom ? prevDom.nextSibling : box.firstChild); cgState.msgSigs[mid] = sig;
    } else {
      var expNext = prevDom ? prevDom.nextSibling : box.firstChild; if (node !== expNext) box.insertBefore(node, expNext);
      node.classList.toggle('is-last', isLastMsg);
      node.classList.toggle('is-editing', isEditing);
      if (cgState.msgSigs[mid] !== sig) {
        var detailsOpen = [];
        node.querySelectorAll('details').forEach(function(d, idx) { if (d.open) detailsOpen.push(idx); });
        node.innerHTML = cgMessageNodeHtml(payload, chatHarness, opts);
        node.querySelectorAll('details').forEach(function(d, idx) {
          if (detailsOpen.indexOf(idx) >= 0) {
            d.open = true;
            // 活动折叠展开时保持钉在最新条目；用户在折叠体内上翻时(pin=false)不抢滚动
            if (d.classList.contains('cg-activity-fold')) {
              var pinKey = mid + ':' + idx;
              if ((cgState.activityPin || {})[pinKey] !== false) {
                var body = d.querySelector('.cg-activity-body');
                if (body) body.scrollTop = body.scrollHeight;
              }
            }
          }
        });
        cgState.msgSigs[mid] = sig;
      }
    }
    prevDom = node;
  });
  Array.prototype.slice.call(box.querySelectorAll('.cg-msg[data-msg-id]')).forEach(function(el) {
    if (!seen[el.getAttribute('data-msg-id')]) el.remove();
  });
  Array.prototype.slice.call(box.querySelectorAll('.cg-msg.is-live-stream')).forEach(function(el) {
    var sk = el.getAttribute('data-stream-key') || '';
    if (!isActive || msgs.some(function(m) { return String(m.messageKey || '') === sk; })) el.remove();
  });
  var liveEl = $('cg-live-card');
  if (isActive || (cgState.sending && lastUserId)) {
    var act = (chat && chat.liveActivity) || {};
    var lbl = act.label || (cgState.sendPhase === 'connecting' || (chat && (chat.booting || chat.status === 'starting')) ? acpText('正在自动连接客户端并发送…', 'Auto-connecting client and sending…') : acpText('正在等待客户端响应…', 'Waiting for client response…'));
    var elapsed = act.elapsedSec != null ? (act.elapsedSec + 's') : '';
    var tailLog = act.lastLog || ((chat && chat.stderrTail && chat.stderrTail.length) ? chat.stderrTail[chat.stderrTail.length - 1] : '');
    if (!liveEl) {
      liveEl = document.createElement('div');
      liveEl.id = 'cg-live-card';
      liveEl.className = 'cg-live-card';
      box.appendChild(liveEl);
    } else if (liveEl.parentNode !== box || liveEl.nextSibling) {
      box.appendChild(liveEl);
    }
    var pendPerms = (chat && chat.pendingPermissions) || [];
    var idleSec = num(act.idleSec || 0);
    var stallTxt = '';
    if (pendPerms.length) {
      stallTxt = acpText('等待权限确认 — 请在上方权限卡片中放行或拒绝，超时将自动取消', 'Waiting for permission approval — approve or deny above; auto-cancels on timeout');
    } else if (act.stalled || idleSec >= 120) {
      var idleTxt = idleSec >= 3600 ? (idleSec / 3600).toFixed(1) + 'h' : (idleSec >= 60 ? Math.floor(idleSec / 60) + 'm' + (idleSec % 60) + 's' : idleSec + 's');
      stallTxt = acpText('已 ' + idleTxt + ' 无新事件，疑似卡死；可点停止后重试或重连', 'No events for ' + idleTxt + ' — possibly stalled; stop and retry or reconnect');
    }
    liveEl.innerHTML =
      '<div class="cg-live-head">' +
        '<div class="cg-live-title"><span class="cg-live-orb"></span><span>' + esc(lbl) + '</span></div>' +
        '<div style="display:flex;align-items:center;gap:6px"><span class="chip blue">' + esc(elapsed || 'LIVE') + '</span>' +
        ((chat && (chat.running || chat.booting || chat.status === 'starting')) ? '<button type="button" class="btn sm red" id="cg-live-stop">' + esc(acpText('停止', 'Stop')) + '</button>' : '') + '</div>' +
      '</div>' +
      '<div class="cg-live-bar"><i></i></div>' +
      (tailLog ? '<div class="cg-live-log" title="' + esc(tailLog) + '">' + esc(tailLog) + '</div>' : '') +
      (stallTxt ? '<div class="cg-live-log" style="color:var(--warn,#c8871e)">' + esc(stallTxt) + '</div>' : '');
  } else if (liveEl) {
    liveEl.remove();
  }
  // 执行中不再强制钉底：用户向上翻历史时不抢滚动；切会话/刚发消息时才回到底部。
  var suppressBottom = !!cgState._suppressAutoBottom || qnavHold; cgState._suppressAutoBottom = false;
  if (suppressBottom) { cgState.forceScrollBottom = false; }
  else if (nearBottom || switchedChat || cgState.forceScrollBottom) { wrap.scrollTop = wrap.scrollHeight; cgState.forceScrollBottom = false; cgState.userScrolledUp = false; }
  if (window.cgQNav) window.cgQNav.render();
}

function cgNewChat() {
  cgSwitchDraft('new'); cgClearFileAttachments(); cgState.chatId = 0; cgPersistChatId(0); cgState.detail = null; cgState.taskId = 0; cgState.model = ''; cgState.effort = ''; cgState.permissionMode = 'default'; cgState.projectKey = ''; cgState.optimisticUserMsg = null; cgState.userScrolledUp = false; cgState.qnavHoldUntil = 0; if (window.cgQNav) window.cgQNav.resetWindow();
  var mapped = cgState.historyClient ? cgHarnessForFamily(cgState.historyClient) : '';
  if (mapped) { cgState.harness = mapped; cgLoadModels(mapped); }
  cgRenderSelectors(); cgRenderHeader(); cgRenderSidebar(); cgRenderThread(); cgRefreshSources(false);
  var input = $('cg-input'); if (input) input.focus();
}

function cgSendOrStop(overrideText, overrideAttachments) {
  if (cgState.chatId && !cgState.detail) return;
  var inp = $('cg-input');
  var draftText = overrideText != null ? String(overrideText).trim() : (inp ? inp.value.trim() : '');
  if (cgState.detail && (cgState.detail.running || cgState.detail.booting || cgState.detail.status === 'starting')) {
    if (draftText && overrideText == null && typeof cgSteerAction === 'function') {
      if (inp) { inp.value = ''; inp.style.height = 'auto'; }
      cgSyncSendBtnState();
      cgSteerAction('queue', draftText, '');
      return;
    }
    acpPost('chat/cancel', {chatId: cgState.chatId}, 10000).then(function() { cgRefreshDetail(); });
    return;
  }
  var prevInput = inp ? inp.value : '';
  var text = draftText;
  var atts = overrideAttachments != null ? overrideAttachments.slice() : cgState.attachments.slice();
  var fileAtts = cgStateInitFiles().filter(function(a) { return a.id && !a.uploading; });
  if (cgStateInitFiles().some(function(a) { return a.uploading; })) { logOp(acpText('附件仍在上传，请稍候', 'Attachments still uploading'), true); return; }
  if ((!text && !atts.length && !fileAtts.length) || cgState.sending) return;
  var curDetail = cgState.detail;
  var needsConnect = !cgState.chatId || !curDetail || cgNeedsReconnect(curDetail) || curDetail.status === 'error' || curDetail.status === 'closed';
  if (cgState.chatId) cgState.connectPromptDismissed[num(cgState.chatId)] = true;
  cgState.sending = true;
  cgState.sendPhase = needsConnect ? 'connecting' : 'sending';
  var draftKey = cgState.draftKey;
  var model = cgState.model || '', permission = cgState.permissionMode || 'default', effort = cgState.effort || '';
  var targetHarness = (curDetail && curDetail.harness) || cgState.harness || cgPickDefaultHarness();
  var targetCwd = (curDetail && curDetail.cwd) || cgState.cwd || '';
  var targetProject = cgState.projectKey || '';
  cgState.lastSentChatId = num(cgState.chatId);
  cgState.lastSentText = text;
  cgState.lastSentAttachments = atts.slice();
  // 乐观即时响应：点击发送后零延迟清输入框、展示用户消息气泡与连接/发送进度，失败时自动回滚输入。
  if (inp && overrideText == null) { inp.value = ''; inp.style.height = 'auto'; }
  cgState.optimisticUserMsg = {
    id: 'opt-' + Date.now(),
    role: 'user',
    kind: 'text',
    content: text || acpText('（随消息附带上下文/附件）', '(Attached context / files)'),
    status: 'complete',
    createdAt: '',
    meta: {}
  };
  cgState.userScrolledUp = false; cgState.qnavHoldUntil = 0;
  if (window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory()) { window.cgQNav.resetWindow(); cgState.lastServerTs = 0; } cgState.forceScrollBottom = true;
  cgRenderHeader();
  cgRenderThread();
  acpPost('chat/send', {
    chatId: cgState.chatId || 0,
    taskId: cgState.taskId || 0,
    harness: targetHarness,
    cwd: targetCwd,
    projectKey: targetProject,
    text: text,
    model: model,
    permissionMode: permission,
    effort: effort,
    handoffSources: atts.map(function(a) { return {key: a.key, sourceType: a.sourceType, sourceId: a.sourceId, harness: a.harness, title: a.title, useCompressed: !!a.useCompressed, compressedText: a.compressedText || ''}; }),
    fileAttachments: fileAtts.map(function(a) { return {id: a.id}; }),
    mcpConfig: window.cgMcpPicker ? window.cgMcpPicker.getConfig() : undefined
  }, 25000).then(function(res) {
    cgState.sending = false;
    cgState.sendPhase = '';
    cgState.optimisticUserMsg = null;
    if (!res.ok || !res.body || !res.body.ok) {
      if (inp && overrideText == null && !inp.value.trim()) { inp.value = prevInput; inp.style.height = 'auto'; }
      logOp((res.body && res.body.error) || res.error || acpText('发送失败', 'Send failed'), true);
      cgRenderHeader();
      cgRenderThread();
      if (cgState.chatId) { cgRefreshDetail(); cgSchedulePoll(400); }
      return;
    }
    var chat = res.body.chat || {};
    var cid = num(chat.id);
    if (cid > 0 && cgState.draftKey === draftKey && !cgState.chatId) {
      delete cgState.drafts[draftKey];
      cgState.draftKey = draftKey = 'chat:' + cid;
      cgState.chatId = cid;
      cgPersistChatId(cid);
      cgState.renderedChatId = 0; if (window.cgQNav) window.cgQNav.resetWindow();
    }
    cgState.lastSentChatId = cid;
    cgMarkConnectMs(cid);
    cgRefreshList(false);
    if (num(cgState.chatId) !== cid || cgState.draftKey !== draftKey) {
      if (overrideText == null && cgState.drafts[draftKey]) cgState.drafts[draftKey].text = '';
      if (overrideAttachments == null && cgState.drafts[draftKey]) cgState.drafts[draftKey].attachments = [];
      cgRenderHeader();
      return;
    }
    if (overrideAttachments == null) {
      var sent = new Set(atts.map(function(a) { return a.key; }));
      cgState.attachments = cgState.attachments.filter(function(a) { return !sent.has(a.key); });
      cgRenderAttachBar();
      cgRenderSources();
    }
    if (fileAtts.length) cgClearFileAttachments();
    cgState.detail = chat;
    cgState.projectKey = chat.projectKey || '';
    cgState.cwd = chat.cwd || cgState.cwd;
    cgState.userScrolledUp = false; cgState.qnavHoldUntil = 0;
    if (window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory()) { window.cgQNav.resetWindow(); cgState.lastServerTs = 0; } cgState.forceScrollBottom = true;
    cgRenderSelectors();
    cgRenderHeader();
    if (!chat.incremental && window.cgQNav) window.cgQNav.syncWindowMeta(chat);
    if (!chat.incremental && window.CgPerf && CgPerf.writeSessionCache) CgPerf.writeSessionCache(chat);
    cgRenderThread();
    if (window.cgMcpPicker) window.cgMcpPicker.syncFromChat(chat);
    if (window.cgChainMgr) window.cgChainMgr.syncFromChat(chat);
    cgRenderContextAudit();
    cgSchedulePoll(300);
  }).catch(function(err) {
    cgState.sending = false;
    cgState.sendPhase = '';
    cgState.optimisticUserMsg = null;
    if (inp && overrideText == null && !inp.value.trim()) { inp.value = prevInput; inp.style.height = 'auto'; }
    cgRenderHeader();
    cgRenderThread();
    if (window.cgMcpPicker) window.cgMcpPicker.syncFromChat(cgState.detail);
    logOp((err && err.message) || acpText('发送失败', 'Send failed'), true);
    if (cgState.chatId) { cgRefreshDetail(); cgSchedulePoll(400); }
  });
}

// ---- 对话附件：图片无损重编码/降采样 + base64 上传 + ACP 内容块 ----
var CG_IMG_MAX_DIM = 2048;          // 超过即降采样，控制模型推理压力
var CG_IMG_RAW_MAX = 1536 * 1024;   // 小而清晰的原图直接透传，不折腾重编码
var CG_FILE_MAX = 12 * 1024 * 1024;

function cgStateInitFiles() { if (!Array.isArray(cgState.fileAttachments)) cgState.fileAttachments = []; return cgState.fileAttachments; }

function cgFileSizeLabel(n) { n = num(n); return n >= 1048576 ? (n / 1048576).toFixed(1) + 'MB' : Math.max(1, Math.round(n / 1024)) + 'KB'; }

function cgReadBlobAsDataURL(blob) {
  return new Promise(function(res, rej) {
    var r = new FileReader();
    r.onload = function() { res(String(r.result || '')); };
    r.onerror = function() { rej(new Error('读取文件失败')); };
    r.readAsDataURL(blob);
  });
}

// 无损压缩：>2048px 的图先等比降采样，再统一以 PNG 重编码（无质量损失）；
// 小图直接透传原始字节，避免无谓体积膨胀。
function cgCompressImage(file) {
  return new Promise(function(res) {
    if (!/^image\//.test(file.type) || file.size <= CG_IMG_RAW_MAX) { res(file); return; }
    var url = URL.createObjectURL(file), img = new Image();
    var done = function(blob) { URL.revokeObjectURL(url); res(blob || file); };
    img.onload = function() {
      var w = img.naturalWidth || img.width, h = img.naturalHeight || img.height;
      var scale = Math.min(1, CG_IMG_MAX_DIM / Math.max(w, h, 1));
      if (scale >= 1 && file.type === 'image/png') { done(file); return; }
      var cw = Math.max(1, Math.round(w * scale)), ch = Math.max(1, Math.round(h * scale));
      var cv = document.createElement('canvas'); cv.width = cw; cv.height = ch;
      var ctx = cv.getContext('2d');
      if (!ctx) { done(file); return; }
      ctx.drawImage(img, 0, 0, cw, ch);
      cv.toBlob(function(b) {
        if (b && b.size < file.size) {
          done(new File([b], file.name.replace(/\.[a-z0-9]+$/i, '') + '.png', {type: 'image/png'}));
        } else {
          done(file);
        }
      }, 'image/png');
    };
    img.onerror = function() { done(file); };
    img.src = url;
  });
}

function cgUploadFileBlob(file) {
  return cgReadBlobAsDataURL(file).then(function(dataUrl) {
    var b64 = dataUrl.slice(dataUrl.indexOf(',') + 1);
    return acpPost('chat/upload', {chatId: cgState.chatId || 0, name: file.name, mime: file.type || '', data: b64}, 60000);
  }).then(function(res) {
    if (!res.ok || !res.body || !res.body.ok) throw new Error((res.body && res.body.error) || res.error || '上传失败');
    return res.body.attachment;
  });
}

function cgAddFiles(list) {
  var files = Array.prototype.slice.call(list || []); if (!files.length) return;
  var pending = cgStateInitFiles();
  if (pending.length + files.length > 8) { logOp(acpText('一次最多附带 8 个文件', 'Up to 8 files per message'), true); files = files.slice(0, Math.max(0, 8 - pending.length)); }
  files.forEach(function(f) {
    if (f.size > CG_FILE_MAX && !/^image\//.test(f.type)) { logOp(esc(f.name) + ' ' + acpText('超过 12MB 上限', 'exceeds 12MB'), true); return; }
    var stub = {id: '', name: f.name, mime: f.type || '', kind: /^image\//.test(f.type) ? 'image' : 'file', size: f.size, uploading: true, previewUrl: ''};
    if (/^image\//.test(f.type)) stub.previewUrl = URL.createObjectURL(f);
    pending.push(stub);
    cgRenderFileBar();
    cgCompressImage(f).then(function(blob) {
      if (blob.size > CG_FILE_MAX) throw new Error(acpText('压缩后仍超过 12MB 上限', 'still over 12MB after compression'));
      stub.size = blob.size;
      return cgUploadFileBlob(blob);
    }).then(function(att) {
      stub.id = att.id; stub.mime = att.mime || stub.mime; stub.kind = att.kind || stub.kind;
      stub.size = att.size; stub.sha256 = att.sha256; stub.uploading = false;
      cgRenderFileBar();
    }).catch(function(err) {
      var i = pending.indexOf(stub); if (i >= 0) pending.splice(i, 1);
      if (stub.previewUrl) URL.revokeObjectURL(stub.previewUrl);
      logOp(esc(f.name) + '：' + ((err && err.message) || acpText('上传失败', 'upload failed')), true);
      cgRenderFileBar();
    });
  });
}

function cgRenderFileBar() {
  var btn = $('cg-file-btn'), lbl = $('cg-file-btn-label');
  var items = cgStateInitFiles();
  if (btn) btn.classList.toggle('has-files', items.length > 0);
  if (lbl) lbl.textContent = items.length ? acpText('上传附件 (' + items.length + ')', 'Attach (' + items.length + ')') : acpText('上传附件', 'Attach');
  var bar = $('cg-file-bar'); if (!bar) return;
  if (!items.length) { bar.style.display = 'none'; bar.innerHTML = ''; return; }
  bar.style.display = 'flex';
  bar.innerHTML = '<div class="cg-attach-bar-head"><span class="cg-list-label">' + esc(acpText('附件 (' + items.length + ') · 随消息发送给客户端解析', 'Attachments (' + items.length + ') · sent to the CLI')) + '</span></div>' +
    '<div style="display:flex;flex-wrap:wrap;gap:7px">' + items.map(function(a, i) {
      var thumb = a.previewUrl
        ? '<img src="' + esc(a.previewUrl) + '" alt="" style="width:34px;height:34px;object-fit:cover;border-radius:7px;flex:none">'
        : '<span style="width:34px;height:34px;display:grid;place-items:center;border-radius:7px;background:var(--surface-3);flex:none">' + cgIconSvg('file') + '</span>';
      return '<span style="display:inline-flex;align-items:center;gap:7px;padding:4px 8px 4px 4px;border:1px solid var(--line);border-radius:10px;background:var(--surface);max-width:260px">' + thumb +
        '<span style="min-width:0"><span style="display:block;font-size:11.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:160px" title="' + esc(a.name) + '">' + esc(a.name) + '</span>' +
        '<span style="display:block;font:600 10px/1.3 var(--mono);color:var(--dim)">' + (a.uploading ? esc(acpText('上传中…', 'uploading…')) : esc(cgFileSizeLabel(a.size))) + '</span></span>' +
        '<button type="button" class="cg-ctx-block-btn rm" data-cg-rmfile="' + i + '" title="' + esc(acpText('移除', 'Remove')) + '" ' + (a.uploading ? 'disabled' : '') + '>×</button></span>';
    }).join('') + '</div>';
}

function cgFileAttachmentHtml(atts) {
  if (!atts || !atts.length) return '';
  return '<div style="display:flex;flex-wrap:wrap;gap:7px;margin-bottom:7px">' + atts.map(function(a) {
    var url = '/_board/api/chat/file?id=' + encodeURIComponent(a.id || '');
    if (a.kind === 'image') {
      return '<a href="' + esc(url) + '" target="_blank" rel="noopener" title="' + esc(a.name) + '"><img src="' + esc(url) + '" alt="' + esc(a.name) + '" loading="lazy" style="max-width:220px;max-height:160px;border-radius:10px;border:1px solid var(--line);display:block;object-fit:cover"></a>';
    }
    return '<a href="' + esc(url) + '" target="_blank" rel="noopener" style="display:inline-flex;align-items:center;gap:6px;padding:5px 9px;border:1px solid var(--line);border-radius:9px;background:var(--surface);font-size:11.5px;color:var(--ink-2);text-decoration:none" title="' + esc(a.name) + '">' + cgIconSvg('file') + '<span>' + esc(short(a.name, 30)) + '</span><span style="color:var(--dim);font:600 10px/1 var(--mono)">' + esc(cgFileSizeLabel(a.size)) + '</span></a>';
  }).join('') + '</div>';
}

function cgClearFileAttachments(sentOnly) {
  var items = cgStateInitFiles();
  items.forEach(function(a) { if (a.previewUrl) URL.revokeObjectURL(a.previewUrl); });
  cgState.fileAttachments = [];
  cgRenderFileBar();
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
      if (cgState.chatId) { cgRefreshDetail(); cgSchedulePoll(400); }
      return;
    }
    var chat = res.body.chat || cgState.detail;
    cgState.detail = chat;
    cgState.msgSigs = Object.create(null);
    cgState.userScrolledUp = false; cgState.qnavHoldUntil = 0;
    if (window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory()) { window.cgQNav.resetWindow(); cgState.lastServerTs = 0; } cgState.forceScrollBottom = true;
    cgRenderSelectors();
    cgRenderHeader();
    if (chat && !chat.incremental && window.cgQNav) window.cgQNav.syncWindowMeta(chat);
    if (chat && !chat.incremental && window.CgPerf && CgPerf.writeSessionCache) CgPerf.writeSessionCache(chat);
    cgRenderThread();
    if (window.cgMcpPicker) window.cgMcpPicker.syncFromChat(cgState.detail);
    cgRenderContextAudit();
    cgRefreshList(false);
    cgSchedulePoll();
  }).catch(function(err) {
    cgState.sending = false;
    cgRenderHeader();
    cgRenderThread();
    if (window.cgMcpPicker) window.cgMcpPicker.syncFromChat(cgState.detail);
    logOp((err && err.message) || acpText('回退重发失败', 'Rollback & resend failed'), true);
    if (cgState.chatId) { cgRefreshDetail(); cgSchedulePoll(400); }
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
  ['sources', 'context', 'compress', 'diff', 'chain'].forEach(function(tab) {
    var p = $('cg-rpanel-' + tab);
    if (p) p.classList.toggle('active', tab === cgState.rightTab);
  });
  if (cgState.rightTab === 'context') cgRenderContextAudit();
  if (cgState.rightTab === 'compress' && typeof cmpRenderPanel === 'function') cmpRenderPanel();
  if (cgState.rightTab === 'diff') cgLoadDiff();
  if (cgState.rightTab === 'chain' && window.cgChainMgr) window.cgChainMgr.renderPanel();
  cgSyncChromeButtons();
}

function cgLoadDiff() {
  if (!cgState.chatId) return; if (window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory()) return;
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

window.addEventListener('cockpit:projectchange', function(ev) {
  var gp = (ev && ev.detail && ev.detail.project) || '';
  cgState.chatPage = 1;
  cgState.sourcePage = 1;
  if (gp) {
    if (cgState.chatId && (cgState.projectKey || '') !== gp) {
      cgSwitchDraft('new');
      cgState.chatId = 0;
      cgState.detail = null;
      cgState.taskId = 0;
      cgState.renderedChatId = 0; if (window.cgQNav) window.cgQNav.resetWindow();
    }
    cgState.projectKey = gp;
    var gpInfo = cgState.projectIndex && cgState.projectIndex[gp];
    if (gpInfo && gpInfo.rootPath) cgState.cwd = gpInfo.rootPath;
  } else {
    cgState.sourceProjectOnly = false;
    if (!cgState.chatId) cgState.projectKey = '';
  }
  cgRenderSelectors();
  cgRenderHeader();
  cgRenderThread();
  if (window.cgMcpPicker) window.cgMcpPicker.syncFromChat(cgState.detail || null);
  cgRefreshList(!!gp);
  if (cgState.mounted) cgRefreshSources(false);
});

window.addEventListener('cockpit:projects-updated', function() {
  cgLoadProjects(true);
});

