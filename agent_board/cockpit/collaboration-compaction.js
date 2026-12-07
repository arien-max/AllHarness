/* 多Agent协作 · 智能压缩控制（自动压缩3次 + 手动压缩续跑 + 纪元历史与预算进度） */
(function() {
  'use strict';

  function tr(zh, en) {
    return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh;
  }

  function h(v) {
    return typeof esc === 'function' ? esc(String(v == null ? '' : v)) : String(v == null ? '' : v)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function hasOpenModal() {
    return typeof openModal === 'function' || typeof window.openModal === 'function';
  }

  function callOpenModal() {
    var fn = (typeof openModal === 'function') ? openModal : (typeof window.openModal === 'function' ? window.openModal : null);
    return fn ? fn.apply(window, arguments) : undefined;
  }

  function callToast(msg, isErr) {
    var fn = (typeof toast === 'function') ? toast : (typeof window.toast === 'function' ? window.toast : null);
    if (fn) fn(msg, isErr);
  }

  function compactTokens(n) {
    var num = Math.max(0, Number(n) || 0);
    if (num >= 1048576) return (num / 1048576).toFixed(1).replace(/\.0$/, '') + 'M';
    if (num >= 1000) return (num / 1000).toFixed(1).replace(/\.0$/, '') + 'K';
    return String(num);
  }

  function isBudgetExhausted(run) {
    if (!run) return false;
    if (run.needsManualCompact === true) return true;
    var ek = String(run.errorKind || '');
    if (ek === 'token_budget_compact_required' || ek === 'token_budget') return true;
    var err = String(run.error || '');
    if (/token\/调用次数预算耗尽|超过专家总\s*token\s*限制|累计\s*token\s*超过其总限制|自动智能压缩上限/.test(err)) return true;
    var budget = Number((run.room && run.room.tokenBudget) || 0);
    var reserved = Number(run.reservedTokens || 0);
    return budget > 0 && reserved >= budget * 0.98 && (run.status === 'failed' || run.status === 'interrupted');
  }

  function numVal(v, def, min, max) {
    if (v === '' || v === null || v === undefined || typeof v === 'boolean') return def;
    var n = Number(v);
    if (!isFinite(n)) return def;
    if (min != null && n < min) return min;
    if (max != null && n > max) return max;
    return n;
  }

  function quotaInfo(run) {
    var room = (run && run.room) || {};
    var autoCnt = numVal(run && run.autoCompactCount, 0, 0, 999);
    var maxAuto = numVal(room.maxAutoCompactions, 3, 0, 10);
    var manualCnt = numVal(run && run.manualCompactCount, 0, 0, 999);
    var epoch = numVal(run && run.compactionEpoch, 0, 0, 999);
    var pct = numVal(room.autoCompactThresholdPct, 90, 50, 98);
    return { autoCnt: autoCnt, maxAuto: maxAuto, manualCnt: manualCnt, epoch: epoch, pct: pct };
  }

  function tokenSummaryHtml(run) {
    if (!run) return '0 / 0';
    var reserved = numVal(run.reservedTokens, 0, 0, null);
    var budget = numVal(run.room && run.room.tokenBudget, 524288, 1, null);
    var pct = budget > 0 ? Math.min(100, Math.round((reserved / budget) * 100)) : 0;
    var q = quotaInfo(run);
    var life = numVal(run.lifetimeReservedTokens, 0, 0, null);
    var warnClass = (run.needsManualCompact || (q.maxAuto > 0 && q.autoCnt >= q.maxAuto && pct >= q.pct)) ? ' is-warn' : '';
    var badge = '<span class="mas-compact-pill' + warnClass + '" title="'
      + h(tr('自动智能压缩已用 ' + q.autoCnt + '/' + q.maxAuto + ' 次；超出后需手动压缩继续', 'Auto-compaction used ' + q.autoCnt + '/' + q.maxAuto + '; manual required afterwards'))
      + '">' + h(tr('自动压缩 ', 'Auto ') + q.autoCnt + '/' + q.maxAuto)
      + (q.manualCnt > 0 ? h(' · +' + q.manualCnt) : '')
      + '</span>';
    var bar = '<div class="mas-compact-bar" title="' + h(pct + '% · ' + tr('触发阈值 ', 'Threshold ') + q.pct + '%') + '"><span style="width:' + pct + '%' + (pct >= q.pct ? ';background:var(--warn,#f59e0b)' : '') + '"></span></div>';
    var lifeNote = life > reserved ? '<small class="mas-compact-life">' + h(tr('累计消耗 ', 'Lifetime ') + compactTokens(life) + ' tok') + '</small>' : '';
    return '<div class="mas-compact-dd"><span>' + h(reserved.toLocaleString() + ' / ' + budget.toLocaleString()) + ' ' + badge + '</span>' + bar + lifeNote + '</div>';
  }

  function roomFieldsHtml(room) {
    var maxAuto = numVal(room && room.maxAutoCompactions, 3, 0, 10);
    var pct = numVal(room && room.autoCompactThresholdPct, 90, 50, 98);
    var mcp = (room && room.mcpConfig) || {};
    var sk = (room && room.skillsConfig) || {};
    var tp = (room && room.toolPolicy) || {};
    var mcpOn = mcp.enabled !== false;
    var gwMcpOn = mcp.useGatewayMcp !== false;
    var extWriteOn = mcp.externalWriteAllowed !== false;
    var skOn = sk.enabled !== false;
    var skScope = sk.scope || 'all';
    var skScriptsOn = sk.allowScripts !== false;
    var autoApproveOn = tp.autoApprove !== false;
    var shellOn = tp.allowShell !== false;
    var pyOn = tp.allowPython !== false;
    var writeOn = tp.allowProjectWrite !== false;
    var webOn = tp.allowWeb !== false;
    var kbWriteOn = tp.allowKbWrite !== false;
    var profile = mcp.toolsetProfile || 'all';
    var maxRounds = numVal(tp.maxToolRounds, 16, 1, 32);
    var srvIds = Array.isArray(mcp.serverIds) ? mcp.serverIds : ['*'];
    var allExt = srvIds.indexOf('*') >= 0;
    var extServers = (capState.servers || []).filter(function(s) { return !s.builtin; });
    var extChecks = extServers.length
      ? extServers.map(function(s) {
          var checked = allExt || srvIds.indexOf(s.id) >= 0;
          return '<label class="mas-cap-srv-chip"><input type="checkbox" name="mas-room-mcp-srv" value="' + h(s.id) + '"' + (checked ? ' checked' : '') + (allExt ? ' disabled' : '') + '>' + h(s.name || s.id) + ' (' + h(s.transport || 'http') + ')</label>';
        }).join('')
      : '<small class="mas-field-note">' + h(tr('暂无外部 MCP，可点右上角「管理 MCP / Skills」随时添加或发现本机客户端配置', 'No external MCP servers yet — click Manage MCP / Skills to add or discover local configs')) + '</small>';

    return '<label class="mas-field"><span>' + h(tr('自动智能压缩上限（次，0=关闭）', 'Auto-compact limit (0=off)')) + '</span><input id="mas-auto-compact-max" type="number" value="' + h(maxAuto) + '" min="0" max="10" step="1" required></label>'
      + '<label class="mas-field"><span>' + h(tr('自动压缩触发阈值（%）', 'Auto-compact threshold (%)')) + '</span><input id="mas-auto-compact-pct" type="number" value="' + h(pct) + '" min="50" max="98" step="1" required></label>'
      + '<div class="mas-wide mas-cap-card" id="mas-room-cap-card">'
      + '<div class="mas-cap-head"><strong>' + (window.uiIcon ? window.uiIcon('plug') : '') + ' ' + h(tr('MCP · 网关全部 Skills · 群聊最大权限策略', 'MCP · All Gateway Skills · Max Room Permissions')) + '</strong>'
      + '<div class="mas-cap-head-acts">'
      + '<button type="button" class="btn sm primary" data-mas-cap="room-preset-max">' + (window.uiIcon ? window.uiIcon('bolt') : '') + h(tr('一键拉满权限', 'Max permissions')) + '</button>'
      + '<button type="button" class="btn sm" data-mas-cap="open-hub" data-tab="mcp">' + h(tr('管理 MCP / Skills', 'Manage MCP / Skills')) + '</button>'
      + '</div></div>'
      + '<div class="mas-cap-toggles">'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-mcp-en"' + (mcpOn ? ' checked' : '') + '><span>' + h(tr('启用 MCP 工具能力', 'Enable MCP tools')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-mcp-gw"' + (gwMcpOn ? ' checked' : '') + '><span>' + h(tr('挂载网关内置 MCP (119)', 'Attach Gateway MCP (119)')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-sk-en"' + (skOn ? ' checked' : '') + '><span>' + h(tr('调用网关全部 Skills', 'All Gateway Skills')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-sk-scripts"' + (skScriptsOn ? ' checked' : '') + '><span>' + h(tr('允许运行 Skill 脚本', 'Run Skill scripts')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-tp-auto"' + (autoApproveOn ? ' checked' : '') + '><span>' + h(tr('免弹窗自动放行审批', 'Auto-approve (no prompts)')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-tp-write"' + (writeOn ? ' checked' : '') + '><span>' + h(tr('工作区项目全读写', 'Workspace full R/W')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-tp-shell"' + (shellOn ? ' checked' : '') + '><span>' + h(tr('允许执行 Shell 命令', 'Allow Shell execution')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-tp-py"' + (pyOn ? ' checked' : '') + '><span>' + h(tr('允许运行 Python 脚本', 'Allow Python execution')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-tp-web"' + (webOn ? ' checked' : '') + '><span>' + h(tr('允许联网检索/抓页', 'Allow Web search/fetch')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-tp-kb"' + (kbWriteOn ? ' checked' : '') + '><span>' + h(tr('允许沉淀写入知识库', 'Allow KB write')) + '</span></label>'
      + '<label class="mas-cap-toggle"><input type="checkbox" id="mas-room-mcp-extw"' + (extWriteOn ? ' checked' : '') + '><span>' + h(tr('允许外部 MCP 写操作', 'External MCP writes')) + '</span></label>'
      + '</div>'
      + '<div class="mas-cap-grid">'
      + '<label class="mas-field"><span>' + h(tr('网关 MCP 工具集档位', 'Gateway MCP toolset profile')) + '</span><select id="mas-room-mcp-prof">'
      + '<option value="all"' + (profile === 'all' ? ' selected' : '') + '>' + h(tr('全量工具 (all · 全部 119 工具)', 'All tools (all · 119 tools)')) + '</option>'
      + '<option value="dev"' + (profile === 'dev' ? ' selected' : '') + '>' + h(tr('开发全能 (dev)', 'Developer (dev)')) + '</option>'
      + '<option value="readonly"' + (profile === 'readonly' ? ' selected' : '') + '>' + h(tr('仅只读核查 (readonly)', 'Read-only (readonly)')) + '</option>'
      + '</select></label>'
      + '<label class="mas-field"><span>' + h(tr('网关 Skills 访问范围', 'Gateway Skills scope')) + '</span><select id="mas-room-sk-scope">'
      + '<option value="all"' + (skScope === 'all' ? ' selected' : '') + '>' + h(tr('网关注册的全部 Skills（推荐）', 'All registered Gateway Skills (recommended)')) + '</option>'
      + '<option value="shared"' + (skScope === 'shared' ? ' selected' : '') + '>' + h(tr('仅已标记共享的 Skills', 'Shared Skills only')) + '</option>'
      + '<option value="selected"' + (skScope === 'selected' ? ' selected' : '') + '>' + h(tr('仅置顶指定的 Skills', 'Pinned Skills only')) + '</option>'
      + '</select></label>'
      + '<label class="mas-field"><span>' + h(tr('单次发言最大工具调用轮次', 'Max tool rounds per turn')) + '</span><input id="mas-room-tp-rounds" type="number" min="1" max="32" value="' + h(maxRounds) + '"></label>'
      + '<label class="mas-field"><span>' + h(tr('置顶常用 Skills（逗号分隔名称或 ID，可选）', 'Pinned Skills (comma-separated, optional)')) + '</span><input id="mas-room-sk-pinned" type="text" value="' + h((sk.pinnedSkills || []).join(', ')) + '" placeholder="' + h(tr('留空按任务自动检索全部 Skills', 'Leave empty to auto-match all Skills')) + '"></label>'
      + '</div>'
      + '<div class="mas-cap-srv-pills">'
      + '<label class="mas-cap-srv-chip is-builtin"><input type="checkbox" id="mas-room-mcp-all-ext"' + (allExt ? ' checked' : '') + '><span>' + h(tr('自动挂载全部已启用外部 MCP (*)', 'Auto-attach all enabled external MCPs (*)')) + '</span></label>'
      + extChecks
      + '</div></div>';
  }

  function readRoomFields() {
    var maxEl = document.getElementById('mas-auto-compact-max');
    var pctEl = document.getElementById('mas-auto-compact-pct');
    var out = {};
    if (maxEl && maxEl.value !== '' && isFinite(Number(maxEl.value))) out.maxAutoCompactions = numVal(maxEl.value, 3, 0, 10);
    if (pctEl && pctEl.value !== '' && isFinite(Number(pctEl.value))) out.autoCompactThresholdPct = numVal(pctEl.value, 90, 50, 98);
    var enEl = document.getElementById('mas-room-mcp-en');
    if (enEl) {
      var chk = function(id, def) { var n = document.getElementById(id); return n ? !!n.checked : def; };
      var val = function(id, def) { var n = document.getElementById(id); return n ? n.value : def; };
      var allExt = chk('mas-room-mcp-all-ext', true);
      var srvIds = allExt ? ['*'] : Array.from(document.querySelectorAll('input[name="mas-room-mcp-srv"]:checked')).map(function(n) { return n.value; });
      var pinnedRaw = String(val('mas-room-sk-pinned', '') || '').split(/[,，\n]+/).map(function(s) { return s.trim(); }).filter(Boolean);
      out.mcpConfig = {
        enabled: chk('mas-room-mcp-en', true),
        useGatewayMcp: chk('mas-room-mcp-gw', true),
        serverIds: srvIds,
        toolsetProfile: val('mas-room-mcp-prof', 'all'),
        externalWriteAllowed: chk('mas-room-mcp-extw', true)
      };
      out.skillsConfig = {
        enabled: chk('mas-room-sk-en', true),
        scope: val('mas-room-sk-scope', 'all'),
        pinnedSkills: pinnedRaw,
        allowScripts: chk('mas-room-sk-scripts', true)
      };
      out.toolPolicy = {
        autoApprove: chk('mas-room-tp-auto', true),
        allowProjectWrite: chk('mas-room-tp-write', true),
        allowShell: chk('mas-room-tp-shell', true),
        allowPython: chk('mas-room-tp-py', true),
        allowWeb: chk('mas-room-tp-web', true),
        allowKbWrite: chk('mas-room-tp-kb', true),
        maxToolRounds: Math.max(1, Math.min(32, Number(val('mas-room-tp-rounds', 16)) || 16))
      };
    }
    return out;
  }

  function syncFailedBar(failBar, run) {
    if (!failBar) return;
    var btn = failBar.querySelector('[data-mas="resume-direct"]');
    if (!btn) return;
    if (isBudgetExhausted(run)) {
      btn.dataset.compactResume = '1';
      var labelNode = btn.querySelector('span:last-child') || btn;
      labelNode.textContent = tr('智能压缩并继续', 'Smart compact & resume');
      btn.title = tr('保留核心事实、决策与近期对话尾窗，释放预算并从检查点继续', 'Compress context preserving facts & decisions, free budget, and resume');
    } else {
      delete btn.dataset.compactResume;
    }
  }

  function inspectorBtnHtml(run, isHistorical) {
    if (!run || isHistorical) return '';
    if (isBudgetExhausted(run) && (run.status === 'failed' || run.status === 'interrupted')) {
      return '<button type="button" class="btn sm primary" data-mas="compact-modal">' + (window.uiIcon ? window.uiIcon('bolt') : '') + h(tr('智能压缩并继续', 'Compact & resume')) + '</button>';
    }
    if (['queued', 'running', 'awaiting_user', 'awaiting_acceptance'].indexOf(run.status) >= 0) {
      return '<button type="button" class="btn sm" data-mas="compact-modal">' + h(tr('手动智能压缩', 'Smart compact')) + '</button>';
    }
    return '';
  }

  function memoryCardBadgeHtml(mem, run) {
    var q = quotaInfo(run);
    var warn = q.maxAuto > 0 && q.autoCnt >= q.maxAuto;
    return '<span class="mas-compact-pill' + (warn ? ' is-warn' : '') + '">'
      + h(tr('自动压缩 ', 'Auto ') + q.autoCnt + '/' + q.maxAuto)
      + (q.epoch > 0 ? h(' · E' + q.epoch) : '')
      + '</span>';
  }

  var STAGES = [
    { key: 'collect', zh: '扫描增量对话、表格与专家调用上下文', en: 'Scan incremental dialogue, tables & call outputs' },
    { key: 'archive', zh: '写入 100% 无损研究原文档案 (.md) 并归档知识库', en: 'Write 100% lossless research archive (.md) & index KB' },
    { key: 'anchors', zh: '提取十维科研/量化富锚点与 A/B/C 分级证据', en: 'Extract 10-class research/quant anchors & A/B/C evidence' },
    { key: 'distill', zh: 'ATC v3 九维无损提炼（结论·研究过程·公式·指针）', en: 'ATC v3 9-dim lossless distillation (conclusions, process, formulas & pointers)' },
    { key: 'verify', zh: '跨源真保真度审计与高优公式/指标确定性回补', en: 'Cross-source fidelity audit & deterministic backfill' },
    { key: 'done', zh: '滚动工作纪元、同步长效记忆并释放窗口', en: 'Roll epoch, sync long-term memory & free context window' }
  ];

  var progByRoom = Object.create(null);
  var doneFlashTimers = Object.create(null);
  var activePopRoom = '';
  var pollTimer = 0;
  var pollRoomId = '';
  var elapsedTimer = 0;
  var lastCompParams = Object.create(null);

  var inlineHideTimers = Object.create(null);

  function activeRoomId() {
    try {
      var stored = localStorage.getItem('allharness.mas.roomId') || '';
      if (stored) return stored;
    } catch (e) {}
    var sel = document.querySelector('.mas-room.selected[data-id]');
    return sel ? (sel.getAttribute('data-id') || '') : '';
  }

  function isCompacting(rid) {
    var id = String(rid || activeRoomId() || '').trim();
    var s = id ? progByRoom[id] : null;
    return !!(s && s.status === 'running');
  }

  function shortStageLabel(stage) {
    var map = {
      collect: tr('扫描', 'Scan'),
      archive: tr('归档', 'Archive'),
      anchors: tr('锚点', 'Anchors'),
      distill: tr('提炼', 'Distill'),
      verify: tr('校验', 'Verify'),
      done: tr('完成', 'Done')
    };
    return map[String(stage || 'collect')] || tr('压缩', 'Compact');
  }

  function syncRoomListBadge(rid, snap) {
    if (!rid) return;
    var row = document.querySelector('.mas-room[data-id="' + rid.replace(/"/g, '\\"') + '"]');
    if (!row) return;
    var existing = row.querySelector('.mas-room-cmp-pill');
    if (snap && snap.status === 'running') {
      var pct = Math.max(5, Math.min(99, Math.round(Number(snap.pct || 8))));
      if (!existing) {
        existing = document.createElement('span');
        existing.className = 'mas-room-cmp-pill';
        var topRow = row.querySelector('.mas-room-top') || row.querySelector('.mas-room-title') || row;
        topRow.appendChild(existing);
      }
      existing.textContent = tr('压缩 ', 'Cmp ') + pct + '%';
      existing.title = snap.detail || tr('后台压缩进行中', 'Background compaction running');
    } else if (existing) {
      existing.remove();
    }
  }

  function syncInspectorDistillBtn(rid, snap) {
    if (!rid || String(rid) !== String(activeRoomId())) return;
    var btn = document.querySelector('#mas-inspector [data-mas="compress-memory"]');
    if (!btn) return;
    if (snap && snap.status === 'running') {
      var pct = Math.max(5, Math.min(99, Math.round(Number(snap.pct || 8))));
      btn.textContent = tr('压缩中 ' + pct + '%', 'Compacting ' + pct + '%');
      btn.classList.add('is-compacting');
    } else {
      btn.textContent = tr('立即提炼', 'Distill');
      btn.classList.remove('is-compacting');
    }
  }

  function stageIndex(key) {
    for (var i = 0; i < STAGES.length; i++) {
      if (STAGES[i].key === key) return i;
    }
    return 0;
  }

  function parseArchivePointer(text) {
    var s = String(text || '');
    var m = s.match(/archive:([A-Za-z0-9_.-]+)(?:#L(\d+)(?:-L?(\d+))?)?/i);
    if (!m) return null;
    return {
      archiveId: m[1],
      startLine: m[2] ? Math.max(1, Number(m[2])) : 1,
      endLine: m[3] ? Math.max(1, Number(m[3])) : (m[2] ? Math.max(1, Number(m[2])) + 80 : 400)
    };
  }

  function formatPointerItemHtml(item, roomId) {
    var s = String(item || '').trim();
    var ptr = parseArchivePointer(s);
    if (!ptr) return '<code>' + h(s) + '</code>';
    var rangeLbl = '#L' + ptr.startLine + '-L' + ptr.endLine;
    return '<span class="mas-doc-ptr-row"><span>' + h(s) + '</span>'
      + '<button type="button" class="mas-doc-ptr-chip" data-mas="open-archive-doc" data-room-id="' + h(roomId || activeRoomId()) + '" data-archive-id="' + h(ptr.archiveId) + '" data-start-line="' + ptr.startLine + '" data-end-line="' + ptr.endLine + '">'
      + h(tr('定位原文档案 ' + rangeLbl, 'Open archive ' + rangeLbl))
      + '</button></span>';
  }

  function buildProgressPanelHtml(snap) {
    var st = snap || {};
    var pct = Math.max(4, Math.min(100, Number(st.pct || 8)));
    var curIdx = stageIndex(st.stage || 'collect');
    var isDone = st.status === 'done';
    var isErr = st.status === 'error';
    var elapsedSec = ((Number(st.elapsedMs || 0)) / 1000).toFixed(1) + 's';
    var pillCls = isErr ? ' is-err' : (isDone ? ' is-done' : ' is-running');
    var pillTxt = isErr ? tr('压缩异常', 'Error') : (isDone ? tr('✓ 无损压缩已完成', '✓ Compaction complete') : tr('⚡ ATC v3 实时压缩中', '⚡ ATC v3 compacting'));

    var tele = [];
    if (st.beforeTokens > 0) tele.push('<span class="mas-cmp-tele-chip">' + h(tr('原窗口 ', 'Before ') + compactTokens(st.beforeTokens)) + '</span>');
    if (st.streamedChars > 0) tele.push('<span class="mas-cmp-tele-chip is-accent">' + h(tr('流式提炼 ', 'Streamed ') + Number(st.streamedChars).toLocaleString() + tr(' 字', ' chars')) + '</span>');
    if (st.anchorCount > 0) tele.push('<span class="mas-cmp-tele-chip">' + h(tr('科研锚点 ', 'Anchors ') + st.anchorCount) + '</span>');
    if (st.archiveId) tele.push('<span class="mas-cmp-tele-chip is-ok">' + h(tr('无损档案 ', 'Archive ') + st.archiveId.slice(0, 18)) + '</span>');
    if (st.kbChunks > 0) tele.push('<span class="mas-cmp-tele-chip">' + h(tr('知识库 ', 'KB ') + st.kbChunks + tr(' 片', ' chunks')) + '</span>');

    var stageRows = STAGES.map(function(item, idx) {
      var rowState = 'pending';
      if (isDone || idx < curIdx) rowState = 'done';
      else if (idx === curIdx) rowState = isErr ? 'error' : 'active';
      var icon = rowState === 'done' ? '✓' : (rowState === 'error' ? '!' : (rowState === 'active' ? '●' : String(idx + 1)));
      var subDetail = (idx === curIdx && st.detail) ? '<small class="mas-cmp-stage-detail">' + h(st.detail) + '</small>' : '';
      return '<li class="mas-cmp-stage is-' + rowState + '">'
        + '<span class="mas-cmp-stage-ico" aria-hidden="true">' + h(icon) + '</span>'
        + '<div class="mas-cmp-stage-body"><strong>' + h(tr(item.zh, item.en)) + '</strong>' + subDetail + '</div>'
        + '</li>';
    }).join('');

    return '<div class="mas-cmp-progress" data-status="' + h(st.status || 'running') + '">'
      + '<div class="mas-cmp-prog-head">'
      + '<span class="mas-cmp-prog-badge' + pillCls + '">' + h(pillTxt) + '</span>'
      + '<div class="mas-cmp-prog-nums"><strong id="mas-cmp-prog-pct">' + h(Math.round(pct) + '%') + '</strong><span id="mas-cmp-prog-elapsed" class="mas-cmp-prog-time">' + h(elapsedSec) + '</span></div>'
      + '</div>'
      + '<div class="mas-cmp-prog-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + Math.round(pct) + '">'
      + '<span class="mas-cmp-prog-fill' + (isDone ? ' is-done' : (isErr ? ' is-err' : ' is-live')) + '" style="width:' + pct + '%"></span>'
      + '</div>'
      + (tele.length ? '<div class="mas-cmp-telemetry">' + tele.join('') + '</div>' : '')
      + '<ol class="mas-cmp-stage-list">' + stageRows + '</ol>'
      + '</div>';
  }

  function syncModalProgressDom(snap) {
    var host = document.getElementById('mas-cmp-live-host');
    if (!host || !snap) return;
    if (host.dataset.lockedDone === '1') return;
    host.hidden = false;
    host.innerHTML = buildProgressPanelHtml(snap);
  }

  function hideInlineProgressBar() {
    var bar = document.getElementById('mas-cmp-inline-bar');
    if (bar) {
      bar.hidden = true;
      bar.innerHTML = '';
    }
  }

  function ensureInlineProgressBar() {
    var conv = document.getElementById('mas-conversation');
    if (!conv) return null;
    var bar = document.getElementById('mas-cmp-inline-bar');
    if (!bar || bar.parentNode !== conv) {
      bar = document.createElement('div');
      bar.id = 'mas-cmp-inline-bar';
      bar.className = 'mas-cmp-inline-bar';
      bar.hidden = true;
      var head = conv.querySelector('.mas-chat-head');
      if (head && head.parentNode === conv) head.insertAdjacentElement('afterend', bar);
      else conv.insertBefore(bar, conv.firstChild);
    }
    return bar;
  }

  function syncInlineProgressBar(snap) {
    var curRoom = activeRoomId();
    if (!snap || (snap.roomId && curRoom && String(snap.roomId) !== String(curRoom))) return;
    var rid = String(snap.roomId || curRoom || '').trim();
    if (snap.status !== 'running' && snap.status !== 'done' && snap.status !== 'error' && snap.status !== 'cancelled') {
      hideInlineProgressBar();
      return;
    }
    var bar = ensureInlineProgressBar();
    if (!bar) return;
    if (inlineHideTimers[rid]) { clearTimeout(inlineHideTimers[rid]); delete inlineHideTimers[rid]; }
    var pct = Math.max(4, Math.min(100, Math.round(Number(snap.pct || (snap.status === 'done' ? 100 : 8)))));
    var elapsedSec = ((Number(snap.elapsedMs || 0)) / 1000).toFixed(1) + 's';
    var idx = stageIndex(snap.stage || 'collect') + 1;
    var stgLabel = snap.status === 'done'
      ? tr('✓ 压缩完成', '✓ Compacted')
      : (snap.status === 'error' ? tr('压缩异常', 'Error')
        : (snap.status === 'cancelled' ? tr('已取消', 'Cancelled')
          : tr('⚡ 压缩中 ' + idx + '/' + STAGES.length + ' · ' + shortStageLabel(snap.stage), '⚡ Compacting ' + idx + '/' + STAGES.length + ' · ' + shortStageLabel(snap.stage))));
    var detailTxt = snap.status === 'done'
      ? ((snap.beforeTokens && snap.afterTokens)
          ? (compactTokens(snap.beforeTokens) + ' → ' + compactTokens(snap.afterTokens) + ' tok (-' + (snap.reductionPct || 0) + '%)')
          : (snap.detail || tr('已完成无损压缩', 'Lossless compaction complete')))
      : (snap.detail || snap.error || tr('正在后台执行无损压缩…', 'Running lossless compaction…'));
    var archId = String(snap.archiveId || '');
    var actsHtml = '';
    if (snap.status === 'running') {
      actsHtml = '<button type="button" class="btn sm" data-mas-inline="details">' + h(tr('详情', 'Details')) + '</button>' +
        '<button type="button" class="btn sm red" data-mas-inline="cancel" data-room-id="' + h(rid) + '"' + (snap.cancelling ? ' disabled' : '') + '>' + h(snap.cancelling ? tr('取消中…', 'Cancelling…') : tr('取消', 'Cancel')) + '</button>';
    } else if (snap.status === 'done') {
      actsHtml = (archId ? '<button type="button" class="btn sm" data-mas="open-archive-doc" data-room-id="' + h(rid) + '" data-archive-id="' + h(archId) + '">' + h(tr('原文档案', 'Archive')) + '</button>' : '') +
        '<button type="button" class="btn sm" data-mas-inline="details">' + h(tr('详情', 'Details')) + '</button>' +
        '<button type="button" class="btn sm" data-mas-inline="dismiss" aria-label="' + h(tr('收起', 'Dismiss')) + '">×</button>';
    } else {
      actsHtml = (snap.status === 'error' ? '<button type="button" class="btn sm primary" data-mas-pop="retry" data-room-id="' + h(rid) + '">' + h(tr('重试', 'Retry')) + '</button>' : '') +
        '<button type="button" class="btn sm" data-mas-inline="dismiss" aria-label="' + h(tr('收起', 'Dismiss')) + '">×</button>';
    }
    bar.className = 'mas-cmp-inline-bar' + (snap.status === 'done' ? ' is-done' : (snap.status === 'error' || snap.status === 'cancelled' ? ' is-error' : ''));
    bar.hidden = false;
    bar.innerHTML =
      '<div class="mas-cmp-inline-left">' +
        '<span class="mas-cmp-inline-dot" aria-hidden="true"></span>' +
        '<span class="mas-cmp-inline-stage">' + h(stgLabel) + '</span>' +
        '<span class="mas-cmp-inline-detail" title="' + h(detailTxt) + '">' + h(detailTxt) + '</span>' +
      '</div>' +
      '<div class="mas-cmp-inline-mid">' +
        '<span class="mas-cmp-inline-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct + '"><span class="mas-cmp-inline-fill" style="width:' + pct + '%"></span></span>' +
        '<strong class="mas-cmp-inline-pct">' + pct + '%</strong>' +
        '<span class="mas-cmp-inline-elapsed" id="mas-cmp-inline-elapsed">' + h(elapsedSec) + '</span>' +
      '</div>' +
      '<div class="mas-cmp-inline-acts">' + actsHtml + '</div>';

    if (snap.status === 'done') {
      inlineHideTimers[rid] = setTimeout(function() {
        delete inlineHideTimers[rid];
        var cur = progByRoom[rid];
        if (cur && cur.status === 'done' && String(activeRoomId()) === rid && !activePopRoom) {
          hideInlineProgressBar();
        }
      }, 12000);
    }
  }

  function syncTopMeterProgress(snap) {
    var group = document.getElementById('mas-ctx-group');
    var meter = document.getElementById('mas-ctx-meter');
    var btn = document.getElementById('mas-ctx-compact-btn');
    var rid = String((snap && snap.roomId) || activeRoomId() || '').trim();
    if (rid) syncRoomListBadge(rid, snap);
    if (rid) syncInspectorDistillBtn(rid, snap);
    syncInlineProgressBar(snap);
    if (!group || !meter) return;
    var curRoom = activeRoomId();
    if (!snap || (snap.roomId && curRoom && String(snap.roomId) !== String(curRoom))) return;

    if (snap.status === 'running') {
      if (doneFlashTimers[rid]) { clearTimeout(doneFlashTimers[rid]); delete doneFlashTimers[rid]; }
      var pct = Math.max(5, Math.min(99, Math.round(Number(snap.pct || 8))));
      var stg = shortStageLabel(snap.stage);
      var elSec = ((Number(snap.elapsedMs || 0)) / 1000).toFixed(1) + 's';
      group.setAttribute('data-compacting', '1');
      group.removeAttribute('data-compact-done');
      if (btn) {
        btn.classList.add('is-spinning');
        btn.title = tr('后台压缩进行中（点击展开实时进度）', 'Compaction running (click for details)');
      }
      meter.title = tr('后台 ATC v3+ 压缩中（' + pct + '% · 点击展开实时进度）：', 'Background compacting (' + pct + '% · click for details): ') + (snap.detail || '');
      meter.innerHTML = '<span class="mas-ctx-stat is-compacting"><span class="mas-ctx-num">' + h(tr('压缩中 ', 'Cmp ') + pct + '%') + '</span><span class="mas-ctx-pct">' + h(stg + ' ') + '<span id="mas-ctx-elapsed">' + h(elSec) + '</span></span></span>'
        + '<span class="mas-ctx-bar is-compacting"><i style="width:' + pct + '%"></i></span>';
      return;
    }

    if (snap.status === 'done') {
      group.removeAttribute('data-compacting');
      group.setAttribute('data-compact-done', '1');
      if (btn) {
        btn.classList.remove('is-spinning');
        btn.title = tr('一键后台无损压缩当前群聊（不打断前端操作；原文自动归档至知识库）', 'Quick background lossless compact (non-blocking; raw archived to KB)');
      }
      var redTxt = (snap.reductionPct != null && Number(snap.reductionPct) > 0)
        ? tr('✓ 已释放 ' + snap.reductionPct + '%', '✓ Freed ' + snap.reductionPct + '%')
        : tr('✓ 压缩完成', '✓ Compacted');
      meter.title = (snap.detail || redTxt) + ' · ' + tr('点击查看详情或档案', 'Click for details');
      meter.innerHTML = '<span class="mas-ctx-stat is-compact-done"><span class="mas-ctx-num">' + h(redTxt) + '</span><span class="mas-ctx-pct">100%</span></span>'
        + '<span class="mas-ctx-bar is-compact-done"><i style="width:100%"></i></span>';
      if (typeof window.__masTriggerIncrementalLoad === 'function') {
        window.__masTriggerIncrementalLoad();
      }
      if (doneFlashTimers[rid]) clearTimeout(doneFlashTimers[rid]);
      doneFlashTimers[rid] = setTimeout(function() {
        delete doneFlashTimers[rid];
        var g2 = document.getElementById('mas-ctx-group');
        if (g2 && g2.getAttribute('data-compact-done') === '1') {
          g2.removeAttribute('data-compact-done');
          if (typeof window.__masSyncContextMeter === 'function') {
            window.__masSyncContextMeter();
          }
          if (typeof window.__masTriggerIncrementalLoad === 'function') {
            window.__masTriggerIncrementalLoad();
          }
        }
      }, 4500);
      return;
    }

    if (group.getAttribute('data-compacting') === '1' || group.getAttribute('data-compact-done') === '1') {
      group.removeAttribute('data-compacting');
      group.removeAttribute('data-compact-done');
      if (btn) btn.classList.remove('is-spinning');
      if (typeof window.__masSyncContextMeter === 'function') {
        window.__masSyncContextMeter();
      }
      if (typeof window.__masTriggerIncrementalLoad === 'function') {
        window.__masTriggerIncrementalLoad();
      }
    }
  }

  function syncTopMeterForRoom(rid) {
    var id = String(rid || activeRoomId() || '').trim();
    if (!id) return;
    var snap = progByRoom[id];
    if (snap && (snap.status === 'running' || snap.status === 'done')) {
      syncTopMeterProgress(snap);
    } else {
      hideInlineProgressBar();
    }
  }

  function closeProgressPopover() {
    activePopRoom = '';
    var pop = document.getElementById('mas-cmp-popover');
    if (pop) pop.remove();
  }

  function positionProgressPopover(pop) {
    var group = document.getElementById('mas-ctx-group');
    if (!pop || !group) return;
    var rect = group.getBoundingClientRect();
    var vw = window.innerWidth || 1280;
    var vh = window.innerHeight || 720;
    var w = Math.min(440, vw - 24);
    pop.style.width = w + 'px';
    var right = Math.max(12, vw - rect.right);
    if (vw - right - w < 12) right = Math.max(12, vw - w - 12);
    var top = Math.min(vh - 120, rect.bottom + 8);
    pop.style.top = top + 'px';
    pop.style.right = right + 'px';
  }

  function renderProgressPopover(snap) {
    if (!activePopRoom || !snap || String(snap.roomId) !== String(activePopRoom)) return;
    var pop = document.getElementById('mas-cmp-popover');
    if (!pop) {
      pop = document.createElement('div');
      pop.id = 'mas-cmp-popover';
      pop.className = 'mas-cmp-popover';
      pop.setAttribute('role', 'dialog');
      pop.setAttribute('aria-label', tr('后台压缩实时进度', 'Background Compaction Progress'));
      document.body.appendChild(pop);
    }
    var rid = String(snap.roomId || activePopRoom);
    var isRunning = snap.status === 'running';
    var isDone = snap.status === 'done';
    var archId = String(snap.archiveId || '');
    var footHtml = '';
    if (isRunning) {
      footHtml = '<button type="button" class="btn sm red" data-mas-pop="cancel" data-room-id="' + h(rid) + '"' + (snap.cancelling ? ' disabled' : '') + '>' + h(snap.cancelling ? tr('正在取消…', 'Cancelling…') : tr('取消压缩', 'Cancel')) + '</button>'
        + '<button type="button" class="btn sm" data-mas-pop="close">' + h(tr('收起（继续后台）', 'Minimize')) + '</button>';
    } else if (isDone) {
      footHtml = (archId ? '<button type="button" class="btn sm" data-mas="open-archive-doc" data-room-id="' + h(rid) + '" data-archive-id="' + h(archId) + '">' + h(tr('查看无损原文档案 (.md)', 'Open archive (.md)')) + '</button>' : '')
        + '<button type="button" class="btn sm primary" data-mas-pop="close">' + h(tr('完成', 'Done')) + '</button>';
    } else {
      footHtml = '<button type="button" class="btn sm primary" data-mas-pop="retry" data-room-id="' + h(rid) + '">' + h(tr('重试后台压缩', 'Retry')) + '</button>'
        + '<button type="button" class="btn sm" data-mas-pop="close">' + h(tr('关闭', 'Close')) + '</button>';
    }
    pop.innerHTML = '<div class="mas-cmp-pop-head">'
      + '<strong>' + h(tr('ATC v3+ 后台无损压缩', 'ATC v3+ Background Compaction')) + '</strong>'
      + '<button type="button" class="btn sm" data-mas-pop="close" aria-label="' + h(tr('收起', 'Close')) + '">×</button>'
      + '</div>'
      + '<div class="mas-cmp-pop-body">' + buildProgressPanelHtml(snap) + '</div>'
      + '<div class="mas-cmp-pop-foot">' + footHtml + '</div>';
    positionProgressPopover(pop);
  }

  function openProgressPopover(rid) {
    var id = String(rid || activeRoomId() || '').trim();
    if (!id) return;
    activePopRoom = id;
    var snap = progByRoom[id] || {
      roomId: id,
      stage: 'collect',
      pct: 6,
      status: 'running',
      elapsedMs: 0,
      detail: tr('正在读取后台压缩状态…', 'Loading background compaction status…')
    };
    renderProgressPopover(snap);
  }

  function toggleProgressPopover(rid) {
    var id = String(rid || activeRoomId() || '').trim();
    if (activePopRoom && activePopRoom === id && document.getElementById('mas-cmp-popover')) {
      closeProgressPopover();
      return;
    }
    openProgressPopover(id);
  }

  function stopProgressPolling() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = 0; }
    if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = 0; }
    pollRoomId = '';
  }

  function startProgressPolling(roomId) {
    var rid = String(roomId || activeRoomId() || '').trim();
    if (!rid) return;
    if (pollRoomId === rid && pollTimer) return;
    stopProgressPolling();
    pollRoomId = rid;
    var startedLocal = Date.now();
    var initSnap = progByRoom[rid] || {
      roomId: rid,
      stage: 'collect',
      pct: 6,
      status: 'running',
      startedAt: startedLocal / 1000,
      elapsedMs: 0,
      detail: tr('正在初始化 ATC v3+ 无损压缩管线…', 'Initializing ATC v3+ lossless compaction pipeline…')
    };
    progByRoom[rid] = initSnap;
    syncModalProgressDom(initSnap);
    syncTopMeterProgress(initSnap);
    renderProgressPopover(initSnap);

    elapsedTimer = setInterval(function() {
      var cur = progByRoom[rid];
      if (!cur || cur.status !== 'running') return;
      var baseMs = cur.startedAt ? Math.max(0, Date.now() - cur.startedAt * 1000) : (Date.now() - startedLocal);
      cur.elapsedMs = Math.round(baseMs);
      var txt = (cur.elapsedMs / 1000).toFixed(1) + 's';
      var elNode = document.getElementById('mas-cmp-prog-elapsed');
      if (elNode) elNode.textContent = txt;
      var popEl = document.querySelector('#mas-cmp-popover #mas-cmp-prog-elapsed');
      if (popEl) popEl.textContent = txt;
      var topEl = document.getElementById('mas-ctx-elapsed');
      if (topEl) topEl.textContent = txt;
      var inlEl = document.getElementById('mas-cmp-inline-elapsed');
      if (inlEl) inlEl.textContent = txt;
    }, 200);

    pollTimer = setInterval(function() {
      if (!pollRoomId) return;
      fetch('/_board/api/collaboration/compact/status?roomId=' + encodeURIComponent(pollRoomId), {
        method: 'GET',
        headers: capHeaders()
      }).then(function(r) { return r.ok ? r.json() : null; }).then(function(d) {
        if (!d || !d.progress || d.progress.status === 'idle') return;
        onProgressEvent(d.progress);
      }).catch(function() {});
    }, 650);
  }

  function onProgressEvent(ev) {
    if (!ev || !ev.roomId) return;
    var rid = String(ev.roomId);
    var prev = progByRoom[rid];
    if (prev && prev.status === 'running' && ev.status === 'running' && Number(ev.pct || 0) < Number(prev.pct || 0) && ev.stage === prev.stage) {
      ev = Object.assign({}, prev, ev, { pct: prev.pct });
    }
    var prevStatus = prev ? prev.status : '';
    progByRoom[rid] = ev;
    syncModalProgressDom(ev);
    syncTopMeterProgress(ev);
    renderProgressPopover(ev);
    if (ev.status === 'done' || ev.status === 'error' || ev.status === 'expired' || ev.status === 'cancelled') {
      if (pollRoomId === rid) stopProgressPolling();
      if (prevStatus === 'running') {
        if (ev.status === 'done') {
          var savedTxt = (ev.beforeTokens && ev.afterTokens)
            ? (compactTokens(ev.beforeTokens) + ' → ' + compactTokens(ev.afterTokens) + ' tok (-' + (ev.reductionPct || 0) + '%)')
            : (ev.detail || tr('压缩完成', 'Compaction complete'));
          callToast(tr('✓ 后台压缩完成：', '✓ Background compaction done: ') + savedTxt);
        } else if (ev.status === 'cancelled') {
          callToast(tr('已取消本次后台压缩', 'Background compaction cancelled'));
        } else if (ev.status === 'error') {
          callToast(tr('后台压缩失败：', 'Background compaction failed: ') + (ev.error || ev.detail || ''));
        }
      }
    }
  }

  function hydrateProgress(snap) {
    if (!snap || !snap.roomId) return;
    if (snap.status === 'running') {
      onProgressEvent(snap);
      startProgressPolling(snap.roomId);
    } else if ((snap.status === 'done' || snap.status === 'error') && snap.updatedAt && ((Date.now() / 1000) - Number(snap.updatedAt)) <= 15) {
      onProgressEvent(snap);
    } else if (snap.roomId && progByRoom[snap.roomId] && progByRoom[snap.roomId].status === 'running') {
      onProgressEvent(snap);
    }
  }

  function hydrateActiveJobs(list) {
    if (!Array.isArray(list)) return;
    list.forEach(function(job) {
      if (job && job.roomId) hydrateProgress(job);
    });
  }

  function syncAllActiveJobs() {
    return fetch('/_board/api/collaboration/compact/status?all=1', {
      method: 'GET',
      headers: capHeaders()
    }).then(function(r) { return r.ok ? r.json() : null; }).then(function(d) {
      if (!d || !Array.isArray(d.activeJobs)) return;
      d.activeJobs.forEach(function(job) {
        if (job && job.roomId && job.status === 'running') {
          hydrateProgress(job);
        }
      });
    }).catch(function() {});
  }

  var archiveSliceCache = Object.create(null);
  var archiveCacheOrder = [];
  var archiveInFlight = Object.create(null);
  var archiveReqSeq = 0;

  function archCacheKey(rid, aid, sLn, eLn, q) {
    return rid + '|' + (aid || '') + '|' + sLn + '|' + eLn + '|' + (q || '');
  }

  function putArchiveCache(key, arch) {
    if (!archiveSliceCache[key]) archiveCacheOrder.push(key);
    archiveSliceCache[key] = arch;
    while (archiveCacheOrder.length > 64) {
      delete archiveSliceCache[archiveCacheOrder.shift()];
    }
  }

  function fetchArchiveSlice(rid, aid, sLn, eLn, q) {
    var key = archCacheKey(rid, aid, sLn, eLn, q);
    if (archiveSliceCache[key]) return Promise.resolve(Object.assign({}, archiveSliceCache[key], { _clientCache: true }));
    if (archiveInFlight[key]) return archiveInFlight[key];
    var url = '/_board/api/collaboration/compact/archive?roomId=' + encodeURIComponent(rid)
      + (aid ? '&archiveId=' + encodeURIComponent(aid) : '')
      + '&startLine=' + sLn + '&endLine=' + eLn
      + (q ? '&q=' + encodeURIComponent(q) : '');
    var p = fetch(url, { method: 'GET', headers: capHeaders() })
      .then(function(r) { return r.json(); })
      .then(function(res) {
        if (!res || res.ok === false) throw new Error((res && res.error) || tr('读取无损原文档案失败', 'Failed to read lossless archive'));
        var arch = res.archive || {};
        if (arch.exists && !q) {
          putArchiveCache(archCacheKey(rid, arch.archiveId, arch.startLine, arch.endLine, ''), arch);
          if (!aid) putArchiveCache(key, arch);
        }
        return arch;
      })
      .finally(function() { delete archiveInFlight[key]; });
    archiveInFlight[key] = p;
    return p;
  }

  function prefetchAdjacentSlices(rid, arch) {
    if (!arch || !arch.exists || !arch.archiveId) return;
    if (arch.hasMore) {
      var ns = arch.endLine + 1;
      fetchArchiveSlice(rid, arch.archiveId, ns, ns + 399, '').catch(function() {});
    }
    if (arch.startLine > 1) {
      var ps = Math.max(1, arch.startLine - 400);
      fetchArchiveSlice(rid, arch.archiveId, ps, ps + 399, '').catch(function() {});
    }
  }

  function renderArchiveBodyHtml(rid, arch, q) {
    var archives = Array.isArray(arch.archives) ? arch.archives : [];
    var sections = Array.isArray(arch.sections) ? arch.sections : [];
    var matches = Array.isArray(arch.matches) ? arch.matches : [];
    var selOpts = archives.map(function(a) {
      var sel = a.archiveId === arch.archiveId ? ' selected' : '';
      var dt = a.createdAt ? new Date(a.createdAt * 1000).toLocaleString() : '';
      return '<option value="' + h(a.archiveId) + '"' + sel + '>' + h(a.archiveId + ' · E' + (a.epoch || 1) + ' · ' + (a.lineCount || 0) + tr('行 · ', ' lines · ') + dt) + '</option>';
    }).join('');
    var secChips = sections.map(function(sc) {
      var active = (arch.startLine <= sc.startLine && arch.endLine >= sc.startLine) ? ' is-active' : '';
      return '<button type="button" class="mas-arch-sec-chip' + active + '" data-arch-jump="' + sc.startLine + ':' + sc.endLine + '">'
        + h(sc.title || sc.id) + ' <code>#L' + sc.startLine + '-L' + sc.endLine + '</code></button>';
    }).join('');
    var speedTxt = arch._clientCache ? tr('缓存秒开', 'Cached 0ms')
      : (arch.readMs != null ? (arch.readMs + 'ms' + (arch.workers > 1 ? ' · ' + arch.workers + tr('线程', 'T') : '')) : '');
    var pathNote = arch.mirrorRelPath || arch.relPath || '';
    var matchBar = q ? ('<div class="mas-arch-matches"><span>' + h(tr('命中 ', 'Hits ') + matches.length + tr(' 处', '')) + '</span>'
      + (matches.length ? matches.slice(0, 24).map(function(m) {
          return '<button type="button" class="mas-arch-match-btn" data-arch-line="' + m.line + '"><code>L' + m.line + '</code> ' + h(String(m.preview || '').slice(0, 48)) + '</button>';
        }).join('') : '<em>' + h(tr('无匹配行', 'No matches')) + '</em>') + '</div>') : '';
    return '<div class="mas-arch-toolbar">'
      + '<label class="mas-arch-sel-wrap"><span>' + h(tr('档案版本', 'Archive')) + '</span><select id="mas-arch-select">' + selOpts + '</select></label>'
      + '<div class="mas-arch-meta">'
      + '<span class="mas-cmp-tele-chip is-ok">' + h(tr('总计 ', 'Total ') + arch.totalLines + tr(' 行（无损）', ' lines (lossless)')) + '</span>'
      + (speedTxt ? '<span class="mas-cmp-tele-chip is-accent">' + h(speedTxt) + '</span>' : '')
      + (pathNote ? '<code class="mas-arch-path" title="' + h(pathNote) + '">' + h(pathNote) + '</code>' : '')
      + '</div>'
      + '<div class="mas-arch-acts">'
      + '<button type="button" class="btn sm" id="mas-arch-copy-ptr">' + h(tr('复制行号指针', 'Copy pointer')) + '</button>'
      + '<button type="button" class="btn sm" id="mas-arch-copy-raw">' + h(tr('复制本段原文', 'Copy raw slice')) + '</button>'
      + '</div></div>'
      + '<div class="mas-arch-search-row">'
      + '<input id="mas-arch-q" type="search" value="' + h(q || '') + '" placeholder="' + h(tr('多线程全文检索关键词…', 'Parallel full-text search…')) + '">'
      + '<button type="button" class="btn sm primary" id="mas-arch-q-btn">' + h(tr('检索', 'Search')) + '</button>'
      + '<input id="mas-arch-jump-ln" type="number" min="1" max="' + Math.max(1, arch.totalLines) + '" value="' + arch.startLine + '" title="' + h(tr('跳至行号', 'Jump to line')) + '">'
      + '<button type="button" class="btn sm" id="mas-arch-jump-btn">' + h(tr('跳转行', 'Go')) + '</button>'
      + '</div>'
      + matchBar
      + (secChips ? '<div class="mas-arch-toc"><span>' + h(tr('章节定位：', 'Sections: ')) + '</span>' + secChips + '</div>' : '')
      + '<pre class="mas-arch-pre" id="mas-arch-pre">' + h(arch.content || '') + '</pre>'
      + '<div class="mas-arch-pager">'
      + '<span>' + h(tr('当前显示第 ', 'Showing lines ') + arch.startLine + ' – ' + arch.endLine + ' / ' + arch.totalLines + tr(' 行', '')) + '</span>'
      + '<div class="mas-arch-pager-btns">'
      + '<button type="button" class="btn sm" id="mas-arch-prev"' + (arch.startLine <= 1 ? ' disabled' : '') + '>' + h(tr('上一页 (400行)', 'Prev 400 lines')) + '</button>'
      + '<button type="button" class="btn sm" id="mas-arch-next"' + (!arch.hasMore ? ' disabled' : '') + '>' + h(tr('下一页 (400行)', 'Next 400 lines')) + '</button>'
      + '</div></div>';
  }

  function bindArchiveViewerEvents(viewerEl, rid, arch) {
    var ptrStr = 'archive:' + arch.archiveId + '#L' + arch.startLine + '-L' + arch.endLine;
    var selEl = viewerEl.querySelector('#mas-arch-select');
    if (selEl) selEl.onchange = function() { openArchiveDocModal(rid, selEl.value, 1, 400); };
    var prevBtn = viewerEl.querySelector('#mas-arch-prev');
    if (prevBtn) prevBtn.onclick = function() {
      var ns = Math.max(1, arch.startLine - 400);
      openArchiveDocModal(rid, arch.archiveId, ns, ns + 399);
    };
    var nextBtn = viewerEl.querySelector('#mas-arch-next');
    if (nextBtn) nextBtn.onclick = function() {
      var ns = arch.endLine + 1;
      openArchiveDocModal(rid, arch.archiveId, ns, ns + 399);
    };
    var copyPtr = viewerEl.querySelector('#mas-arch-copy-ptr');
    if (copyPtr && navigator.clipboard) copyPtr.onclick = function() {
      navigator.clipboard.writeText(ptrStr).then(function() { callToast(tr('已复制文档指针：' + ptrStr, 'Copied pointer: ' + ptrStr)); });
    };
    var copyRaw = viewerEl.querySelector('#mas-arch-copy-raw');
    if (copyRaw && navigator.clipboard) copyRaw.onclick = function() {
      navigator.clipboard.writeText(arch.rawSlice || arch.content || '').then(function() { callToast(tr('已复制原文内容', 'Copied raw text')); });
    };
    var qInp = viewerEl.querySelector('#mas-arch-q');
    var qBtn = viewerEl.querySelector('#mas-arch-q-btn');
    var runSearch = function() { openArchiveDocModal(rid, arch.archiveId, arch.startLine, arch.endLine, qInp ? qInp.value.trim() : ''); };
    if (qBtn) qBtn.onclick = runSearch;
    if (qInp) qInp.onkeydown = function(ev) { if (ev.key === 'Enter') { ev.preventDefault(); runSearch(); } };
    var lnInp = viewerEl.querySelector('#mas-arch-jump-ln');
    var lnBtn = viewerEl.querySelector('#mas-arch-jump-btn');
    var runJump = function() {
      var ln = Math.max(1, Number(lnInp ? lnInp.value : 1) || 1);
      openArchiveDocModal(rid, arch.archiveId, ln, ln + 399);
    };
    if (lnBtn) lnBtn.onclick = runJump;
    if (lnInp) lnInp.onkeydown = function(ev) { if (ev.key === 'Enter') { ev.preventDefault(); runJump(); } };
    viewerEl.querySelectorAll('[data-arch-jump]').forEach(function(chip) {
      chip.onclick = function() {
        var parts = String(chip.getAttribute('data-arch-jump') || '1:400').split(':');
        openArchiveDocModal(rid, arch.archiveId, Number(parts[0]) || 1, Number(parts[1]) || 400);
      };
    });
    viewerEl.querySelectorAll('[data-arch-line]').forEach(function(btn) {
      btn.onclick = function() {
        var ln = Math.max(1, Number(btn.getAttribute('data-arch-line') || 1) - 20);
        openArchiveDocModal(rid, arch.archiveId, ln, ln + 399);
      };
    });
  }

  function openArchiveDocModal(roomId, archiveId, startLine, endLine, searchQuery) {
    var rid = String(roomId || activeRoomId() || '').trim();
    if (!rid || !hasOpenModal()) return Promise.resolve();
    var sLn = Math.max(1, Number(startLine || 1));
    var eLn = Math.max(sLn, Number(endLine || (sLn + 399)));
    var q = String(searchQuery || '').trim();
    var seq = ++archiveReqSeq;
    var cached = archiveSliceCache[archCacheKey(rid, archiveId, sLn, eLn, q)];
    var viewer = document.getElementById('mas-arch-viewer');
    if (!viewer && !cached) {
      callOpenModal(tr('无损科研与协作原文档案查阅器', 'Lossless Research & Collaboration Archive Viewer'),
        '<div class="mas-archive-viewer" id="mas-arch-viewer"><div class="mas-arch-loading">' + h(tr('正在多线程极速读取无损原文档案…', 'Reading lossless archive via multi-threaded I/O…')) + '</div></div>',
        function(close) { close(); }, tr('关闭', 'Close'), 'xl');
    }
    return fetchArchiveSlice(rid, archiveId, sLn, eLn, q).then(function(arch) {
      if (seq !== archiveReqSeq) return;
      if (!arch || !arch.exists) {
        var emptyEl = document.getElementById('mas-arch-viewer');
        if (emptyEl) emptyEl.innerHTML = '<div class="mas-arch-loading">' + h(tr('当前群聊尚无已生成的无损原文档案，点击压缩后自动生成', 'No lossless archive yet; compact room first')) + '</div>';
        callToast(tr('当前群聊尚无已生成的无损原文档案，点击压缩后自动生成', 'No lossless archive yet; compact room first'));
        return;
      }
      var bodyHtml = renderArchiveBodyHtml(rid, arch, q);
      var host = document.getElementById('mas-arch-viewer');
      if (host) {
        host.innerHTML = bodyHtml;
        bindArchiveViewerEvents(host, rid, arch);
      } else {
        callOpenModal(tr('无损科研与协作原文档案查阅器', 'Lossless Research & Collaboration Archive Viewer'),
          '<div class="mas-archive-viewer" id="mas-arch-viewer">' + bodyHtml + '</div>',
          function(close) { close(); }, tr('关闭', 'Close'), 'xl');
        setTimeout(function() {
          var elNow = document.getElementById('mas-arch-viewer');
          if (elNow) bindArchiveViewerEvents(elNow, rid, arch);
        }, 16);
      }
      prefetchAdjacentSlices(rid, arch);
    }).catch(function(err) {
      var errMsg = String((err && err.message) || err);
      var host = document.getElementById('mas-arch-viewer');
      if (host) host.innerHTML = '<div class="mas-arch-loading is-err">' + h(errMsg) + '</div>';
      callToast(errMsg, true);
    });
  }

  function memoryModalExtraHtml(res, run) {
    var mem = (res && res.memory) || {};
    var rid = String(mem.roomId || (run && run.roomId) || activeRoomId() || '');
    var proc = Array.isArray(mem.researchProcess) ? mem.researchProcess : [];
    var forms = Array.isArray(mem.formulasAndSpecs) ? mem.formulasAndSpecs : [];
    var ptrs = Array.isArray(mem.documentPointers) ? mem.documentPointers : [];
    var archDocs = Array.isArray(mem.archiveDocs) ? mem.archiveDocs : [];
    var hist = (run && Array.isArray(run.compactionHistory)) ? run.compactionHistory : [];

    var out = '';
    if (proc.length || forms.length || ptrs.length) {
      var pBlock = function(title, arr, renderFn) {
        if (!arr.length) return '';
        return '<section class="mas-mem-panel"><header class="mas-mem-panel-head"><h4>' + h(title) + '</h4><span class="mas-mem-badge">' + arr.length + '</span></header>'
          + '<div class="mas-mem-panel-body"><ul class="mas-mem-list">'
          + arr.map(function(x) { return '<li>' + (renderFn ? renderFn(x) : h(x)) + '</li>'; }).join('')
          + '</ul></div></section>';
      };
      out += '<div class="mas-mem-v3-grid">'
        + pBlock(tr('研究推演与实验过程（假设→验证→证伪）', 'Research & Validation Process'), proc)
        + pBlock(tr('核心公式 / SQL / 技术口径', 'Core Formulas, SQL & Specs'), forms, function(x) { return '<code>' + h(x) + '</code>'; })
        + pBlock(tr('无损原文档案与具体文档指针', 'Lossless Archive & Document Pointers'), ptrs, function(x) { return formatPointerItemHtml(x, rid); })
        + '</div>';
    }
    if (archDocs.length) {
      var archCards = archDocs.slice(-6).reverse().map(function(a) {
        return '<div class="mas-arch-mini-row">'
          + '<div><strong>' + h(a.archiveId) + '</strong><small>' + h('E' + (a.epoch || 1) + ' · ' + (a.lineCount || 0) + tr(' 行 · ', ' lines · ') + ((a.rawChars || 0).toLocaleString()) + tr(' 字', ' chars')) + '</small></div>'
          + '<button type="button" class="btn sm" data-mas="open-archive-doc" data-room-id="' + h(rid) + '" data-archive-id="' + h(a.archiveId) + '">' + h(tr('查看无损原文档案', 'Open raw archive')) + '</button>'
          + '</div>';
      }).join('');
      out += '<section class="mas-mem-arch-sec"><h4>' + h(tr('无损研究原文档案库（100% 不截断）', 'Lossless Research Archives')) + '</h4><div class="mas-arch-mini-list">' + archCards + '</div></section>';
    }
    if (hist.length) {
      var rows = hist.slice(-8).reverse().map(function(item) {
        var fid = (item.fidelity && item.fidelity.score != null) ? (item.fidelity.score + '%') : '—';
        var kindLabel = item.kind === 'auto' ? tr('自动', 'Auto') : tr('手动', 'Manual');
        var aid = item.archiveDoc && item.archiveDoc.archiveId;
        var archBtn = aid ? '<button type="button" class="mas-doc-ptr-chip" data-mas="open-archive-doc" data-room-id="' + h(rid) + '" data-archive-id="' + h(aid) + '">' + h(tr('查看原文', 'Archive')) + '</button>' : '—';
        return '<tr><td>E' + h(item.epoch) + '</td><td>' + h(kindLabel) + '</td><td>'
          + h(compactTokens(item.beforeTokens) + ' → ' + compactTokens(item.afterTokens))
          + '</td><td>-' + h(item.reductionPct || 0) + '%</td><td>' + h(fid) + '</td><td>'
          + h(item.durationMs || 0) + 'ms</td><td>' + archBtn + '</td></tr>';
      }).join('');
      out += '<h4>' + h(tr('智能压缩纪元历史', 'Compaction epoch history')) + '</h4>'
        + '<table class="mas-compact-hist"><thead><tr><th>' + h(tr('纪元', 'Epoch')) + '</th><th>' + h(tr('方式', 'Kind'))
        + '</th><th>Token</th><th>' + h(tr('释放', 'Freed')) + '</th><th>' + h(tr('保真', 'Fidelity'))
        + '</th><th>' + h(tr('耗时', 'Time')) + '</th><th>' + h(tr('原文档案', 'Archive')) + '</th></tr></thead><tbody>' + rows + '</tbody></table>';
    }
    return out;
  }

  function cancelCompaction(rid) {
    var id = String(rid || activeRoomId() || '').trim();
    if (!id) return Promise.resolve();
    return fetch('/_board/api/collaboration/compact/cancel', {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, capHeaders()),
      body: JSON.stringify({ roomId: id })
    }).then(function(r) { return r.json(); }).then(function(d) {
      if (progByRoom[id] && progByRoom[id].status === 'running') {
        progByRoom[id].cancelling = true;
        renderProgressPopover(progByRoom[id]);
      }
      return d;
    }).catch(function() {});
  }

  function startQuickCompaction(run, roomId, requestFn, compCfgFn, onDone, onFail, ctxStats) {
    var rid = String(roomId || activeRoomId() || '').trim();
    if (!rid) return Promise.resolve();
    lastCompParams[rid] = { run: run, roomId: rid, requestFn: requestFn, compCfgFn: compCfgFn, onDone: onDone, onFail: onFail, ctxStats: ctxStats };
    if (isCompacting(rid)) {
      toggleProgressPopover(rid);
      return Promise.resolve();
    }
    var canResume = !!(run && (run.status === 'failed' || run.status === 'interrupted'));
    var activeTok = Number((ctxStats && ctxStats.activeTokens != null) ? ctxStats.activeTokens : ((run && run.reservedTokens) || 0));
    var snap0 = {
      roomId: rid,
      runId: run ? run.id : '',
      stage: 'collect',
      pct: 6,
      status: 'running',
      startedAt: Date.now() / 1000,
      elapsedMs: 0,
      beforeTokens: activeTok,
      detail: tr('已提交后台 ATC v3+ 无损压缩，前端可继续操作…', 'Submitting background ATC v3+ compaction…')
    };
    progByRoom[rid] = snap0;
    syncTopMeterProgress(snap0);
    startProgressPolling(rid);

    var payload = {
      roomId: rid,
      runId: run ? run.id : '',
      mode: 'balanced',
      autoResume: canResume,
      background: true,
      compressionConfig: compCfgFn ? compCfgFn() : {}
    };
    return requestFn('/compact', payload, 20000).then(function(res) {
      var r = (res && res.result) || res || {};
      if (r.progress) onProgressEvent(r.progress);
      callToast(r.alreadyRunning
        ? tr('后台压缩正在进行中，点击顶栏进度条可展开详情', 'Background compaction already running; click top meter for details')
        : tr('已进入后台无损压缩，可继续浏览、切换群聊或发送消息', 'Running lossless compaction in background; UI stays responsive'));
      return r;
    }).catch(function(err) {
      stopProgressPolling();
      onProgressEvent({ roomId: rid, status: 'error', stage: 'done', pct: 100, detail: String((err && err.message) || err || tr('提交失败', 'Failed')), error: String((err && err.message) || err || '') });
      if (onFail) onFail(err);
    });
  }

  function handleMeterClick(run, roomId, requestFn, compCfgFn, onDone, onFail, ctxStats) {
    var rid = String(roomId || activeRoomId() || '').trim();
    if (!rid) return Promise.resolve();
    var group = document.getElementById('mas-ctx-group');
    var hasDoneFlash = !!(group && group.getAttribute('data-compact-done') === '1');
    if (isCompacting(rid) || hasDoneFlash) {
      toggleProgressPopover(rid);
      return Promise.resolve();
    }
    return openCompactModal(run, rid, requestFn, compCfgFn, onDone, onFail, ctxStats);
  }

  function startBackgroundMemoryDistill(roomId, requestFn, compCfgFn, onDone, onFail) {
    var rid = String(roomId || activeRoomId() || '').trim();
    if (!rid) return Promise.resolve();
    if (isCompacting(rid)) {
      toggleProgressPopover(rid);
      return Promise.resolve();
    }
    var snap0 = {
      roomId: rid,
      stage: 'collect',
      pct: 8,
      status: 'running',
      startedAt: Date.now() / 1000,
      elapsedMs: 0,
      detail: tr('正在后台提炼长效科研记忆…', 'Distilling long-term memory in background…')
    };
    progByRoom[rid] = snap0;
    syncTopMeterProgress(snap0);
    startProgressPolling(rid);

    return requestFn('/memory/compress', {
      roomId: rid,
      background: true,
      compressionConfig: compCfgFn ? compCfgFn() : {}
    }, 20000).then(function(res) {
      var r = (res && res.result) || res || {};
      if (r.progress) onProgressEvent(r.progress);
      if (typeof window.toast === 'function') {
        toast(tr('长效记忆已进入后台提炼，前端可继续操作', 'Memory distillation running in background'));
      }
      return r;
    }).catch(function(err) {
      stopProgressPolling();
      onProgressEvent({ roomId: rid, status: 'error', stage: 'done', pct: 100, detail: String((err && err.message) || err || tr('提炼失败', 'Failed')) });
      if (onFail) onFail(err);
    });
  }

  function openCompactModal(run, roomId, requestFn, compCfgFn, onDone, onFail, ctxStats) {
    if (!hasOpenModal()) return Promise.resolve();
    var rid = String(roomId || activeRoomId() || '').trim();
    lastCompParams[rid] = { run: run, roomId: rid, requestFn: requestFn, compCfgFn: compCfgFn, onDone: onDone, onFail: onFail, ctxStats: ctxStats };
    if (isCompacting(rid)) {
      openProgressPopover(rid);
      return Promise.resolve();
    }
    var canResume = !!(run && (run.status === 'failed' || run.status === 'interrupted'));
    var q = quotaInfo(run);
    var stats = ctxStats || {};
    var budget = Number(stats.tokenBudget || (run && run.room && run.room.tokenBudget) || 524288);
    var activeTok = Number(stats.activeTokens != null ? stats.activeTokens : ((run && run.reservedTokens) || 0));
    var rawHistTok = Number(stats.rawEstTokens || 0);
    var msgCount = Number(stats.messageCount || 0);
    var dialogChars = Number(stats.dialogChars || stats.totalChars || 0);
    var usagePct = stats.usagePct != null ? Number(stats.usagePct) : (budget > 0 ? Math.min(100, Math.round((activeTok / budget) * 1000) / 10) : 0);
    var kbKey = String(stats.kbProjectKey || (run && run.room && run.room.projectId) || '_global');
    var latestArchiveId = String(stats.latestArchiveId || '');
    var barTone = usagePct >= 85 ? 'var(--danger,#ef4444)' : (usagePct >= 70 ? 'var(--warn,#f59e0b)' : 'var(--accent)');
    var rawNote = (rawHistTok > activeTok + 256) ? (' · ' + tr('历史原始归档 ', 'Raw archived ') + compactTokens(rawHistTok)) : '';

    var body = '<div class="mas-compact-confirm" id="mas-compact-confirm-root">'
      + '<div id="mas-cmp-setup-view">'
      + '<div class="mas-compact-kpis">'
      + '<div class="mas-compact-kpi"><span>' + h(tr('当前活跃上下文窗口', 'Active context window')) + '</span><strong>' + h(compactTokens(activeTok) + ' / ' + compactTokens(budget) + ' tok') + '</strong><small>' + h(usagePct + '% · ' + msgCount + tr(' 条对话 · ', ' msgs · ') + dialogChars.toLocaleString() + tr(' 字', ' chars') + rawNote) + '</small></div>'
      + '<div class="mas-compact-kpi"><span>' + h(tr('无损原文档案 + 知识库', 'Lossless archive + KB')) + '</span><strong>' + h(kbKey === '_global' ? tr('全局知识库 + .md 原文档案', 'Global KB + .md Archive') : (kbKey + ' + .md')) + '</strong><small>' + h(tr('生成 #L 行号指针与 FTS5 切片双保险', '#L line pointers + FTS5 KB chunks')) + '</small></div>'
      + (run ? '<div class="mas-compact-kpi"><span>' + h(tr('压缩纪元 / 配额', 'Epoch / quota')) + '</span><strong>' + h('E' + q.epoch + ' · ' + tr('自动 ', 'Auto ') + q.autoCnt + '/' + q.maxAuto) + '</strong><small>' + h(q.manualCnt ? tr('已手动压缩 ' + q.manualCnt + ' 次', 'Manual ' + q.manualCnt) : tr('手动压缩不限次数', 'Unlimited manual compactions')) + '</small></div>' : '')
      + '</div>'
      + '<div class="mas-compact-bar mas-compact-bar-lg"><span style="width:' + Math.min(100, Math.max(2, usagePct)) + '%;background:' + barTone + '"></span></div>'
      + '<div class="mas-compact-kb-note"><strong>' + h(tr('ATC v3+ 科研级零失真与后台无打断保障：', 'ATC v3+ Lossless & Non-Blocking Guarantee: ')) + '</strong>'
      + h(tr('点击确认后将立即进入后台压缩（不打断您继续对话、切群或浏览），顶栏实时显示百分比与流光进度。压缩前 100% 原始对话与长表落盘为无损 .md 档案与知识库切片，工作窗口保留结论、研究过程、公式与 A/B/C 证据。', 'Runs in the background without blocking chat, room switching, or scrolling; top meter shows live progress while archiving 100% lossless .md + KB chunks.'))
      + (latestArchiveId ? '<div class="mas-cmp-prev-arch"><button type="button" class="btn sm" data-mas="open-archive-doc" data-room-id="' + h(rid) + '" data-archive-id="' + h(latestArchiveId) + '">' + h(tr('查阅上次无损原文档案 (' + latestArchiveId.slice(0, 16) + ')', 'Open previous lossless archive')) + '</button></div>' : '')
      + '</div>'
      + '<div class="mas-compact-form-grid">'
      + '<label class="mas-field"><span>' + h(tr('压缩档位', 'Compaction mode')) + '</span>'
      + '<select id="mas-compact-mode">'
      + '<option value="compact">' + h(tr('极速精简（释放最多预算，保留核心结论与文档指针）', 'Compact (max budget freed + pointers)')) + '</option>'
      + '<option value="balanced" selected>' + h(tr('均衡科研（推荐 · 完整保留结论/研究过程/公式/表格/指针）', 'Balanced Research (recommended)')) + '</option>'
      + '<option value="detailed">' + h(tr('深度全细节（最高保留配额，适合长周期量化回测审计）', 'Detailed Research (max retention)')) + '</option>'
      + '</select></label>'
      + '<label class="mas-field"><span>' + h(tr('重点保留说明（可选）', 'Focus note (optional)')) + '</span>'
      + '<input id="mas-compact-focus" type="text" maxlength="300" placeholder="' + h(tr('例如：重点保留 OOS 净期望公式、Purged K-Fold 切分与 D1-D5 验收表', 'e.g., Keep OOS expectancy formula, Purged K-Fold split & DoD table')) + '"></label>'
      + '</div></div>'
      + '<div id="mas-cmp-live-host" hidden></div>'
      + '</div>';

    callOpenModal(canResume ? tr('智能压缩并继续（后台执行）', 'Smart Compact & Resume (Background)') : tr('自定义无损压缩（后台执行）', 'Custom Lossless Compaction (Background)'), body, function(close) {
      var modeEl = document.getElementById('mas-compact-mode');
      var focusEl = document.getElementById('mas-compact-focus');
      var chosenMode = modeEl ? modeEl.value : 'balanced';
      var chosenFocus = focusEl ? focusEl.value.trim() : '';

      var snap0 = {
        roomId: rid,
        runId: run ? run.id : '',
        stage: 'collect',
        pct: 6,
        status: 'running',
        startedAt: Date.now() / 1000,
        elapsedMs: 0,
        beforeTokens: activeTok,
        detail: tr('已进入后台无损压缩队列，前端可继续操作…', 'Queued for background lossless compaction…')
      };
      progByRoom[rid] = snap0;
      syncTopMeterProgress(snap0);
      startProgressPolling(rid);
      close();
      openProgressPopover(rid);

      var payload = {
        roomId: rid,
        runId: run ? run.id : '',
        mode: chosenMode,
        focusNote: chosenFocus,
        autoResume: canResume,
        background: true,
        compressionConfig: compCfgFn ? compCfgFn() : {}
      };
      requestFn('/compact', payload, 20000).then(function(res) {
        var r = (res && res.result) || res || {};
        if (r.progress) onProgressEvent(r.progress);
        if (typeof window.toast === 'function') {
          toast(tr('已进入后台执行无损压缩，前端操作不受打断', 'Compacting in background; UI stays interactive'));
        }
      }).catch(function(err) {
        stopProgressPolling();
        onProgressEvent({ roomId: rid, status: 'error', stage: 'done', pct: 100, detail: String((err && err.message) || err || tr('提交失败', 'Failed')) });
        if (onFail) onFail(err);
      });
      return false;
    }, canResume ? tr('后台压缩并继续', 'Background compact & resume') : tr('后台开始压缩', 'Start background compaction'), 'lg');
    return Promise.resolve();
  }

  function compactAndResumeDirect(run, requestFn, compCfgFn, onDone) {
    if (!run) return Promise.resolve();
    startProgressPolling(run.roomId || activeRoomId());
    return requestFn('/control', {
      runId: run.id,
      action: 'compact',
      autoResume: true,
      mode: 'balanced',
      compressionConfig: compCfgFn ? compCfgFn() : {}
    }, 150000).then(function() {
      stopProgressPolling();
      syncTopMeterProgress({ roomId: run.roomId || activeRoomId(), status: 'done', pct: 100 });
      callToast(tr('已完成智能压缩并恢复执行', 'Compacted and resumed'));
      if (onDone) return onDone();
    }).catch(function(err) {
      stopProgressPolling();
      syncTopMeterProgress({ roomId: run.roomId || activeRoomId(), status: 'error', pct: 100 });
      throw err;
    });
  }

  /* ── MCP · 网关全部 Skills · 成员最大权限能力中心 (window.MasCapabilities) ── */
  var capState = {
    servers: [],
    discovered: [],
    skills: [],
    skillsTotal: 0,
    skillsByClient: {},
    selectedSkill: null,
    experts: [],
    rooms: [],
    loaded: false,
    modalTab: 'mcp',
    modalRoomId: '',
    addMode: '',
    editingServer: null,
    confirmDeleteId: '',
    skillQ: '',
    skillClient: '',
    statusMsg: '',
    errorMsg: ''
  };

  function capHeaders() {
    if (typeof headers === 'function') return headers();
    if (typeof window.headers === 'function') return window.headers();
    var hd = { 'Content-Type': 'application/json' };
    try { if (typeof KEY !== 'undefined' && KEY) hd['X-Maintenance-Key'] = KEY; } catch (e) {}
    try { if (!hd['X-Maintenance-Key'] && typeof state !== 'undefined' && state && state.token) hd['X-Maintenance-Key'] = state.token; } catch (e) {}
    return hd;
  }

  function capApi(path, payload, timeoutMs) {
    var url = '/_board/api/collaboration' + path;
    var opts = payload === undefined
      ? { method: 'GET', headers: capHeaders() }
      : { method: 'POST', headers: capHeaders(), body: JSON.stringify(payload) };
    var fj = (typeof fetchJson === 'function') ? fetchJson : window.fetchJson;
    var p = (typeof fj === 'function')
      ? fj(url, opts, timeoutMs || 30000)
      : fetch(url, opts).then(function(r) {
          return r.json().catch(function() { return {}; }).then(function(b) { return { ok: r.ok, status: r.status, body: b }; });
        });
    return p.then(function(res) {
      if (!res || !res.ok || !res.body || res.body.ok === false) {
        throw new Error((res && res.body && res.body.error) || tr('请求失败', 'Request failed'));
      }
      return res.body;
    });
  }

  function seedFromCatalog(res) {
    if (!res || typeof res !== 'object') return;
    if (Array.isArray(res.mcpServers)) capState.servers = res.mcpServers;
    if (res.gatewaySkillsSummary && typeof res.gatewaySkillsSummary === 'object') {
      capState.skillsTotal = Number(res.gatewaySkillsSummary.totalRegistered || 0);
      capState.skillsByClient = res.gatewaySkillsSummary.byClient || {};
    }
    if (Array.isArray(res.rooms)) capState.rooms = res.rooms;
    if (Array.isArray(res.experts)) capState.experts = res.experts;
    capState.seeded = true;
    updateToolbarBadge();
    syncRoomMcpPickerBadge();
  }

  function loadCapMeta(force) {
    if (capState.loaded && !force) return Promise.resolve(capState);
    return Promise.all([
      capApi('/mcp/servers').catch(function() { return { servers: [] }; }),
      capApi('/skills?limit=300').catch(function() { return { items: [], totalRegistered: 0, byClient: {} }; })
    ]).then(function(arr) {
      capState.servers = arr[0].servers || [];
      capState.skills = arr[1].items || [];
      capState.skillsTotal = Number(arr[1].totalRegistered || capState.skills.length || 0);
      capState.skillsByClient = arr[1].byClient || {};
      capState.loaded = true;
      capState.seeded = true;
      updateToolbarBadge();
      if (typeof syncRoomMcpPickerBadge === 'function') syncRoomMcpPickerBadge();
      if (typeof window.__masRefreshInspector === 'function') {
        try { window.__masRefreshInspector(); } catch (e) {}
      }
      return capState;
    });
  }

  function emitMcpServersChanged(servers) {
    if (Array.isArray(servers)) capState.servers = servers;
    updateToolbarBadge();
    if (typeof syncRoomMcpPickerBadge === 'function') syncRoomMcpPickerBadge();
    try {
      window.dispatchEvent(new CustomEvent('cockpit:mcpserverschange', { detail: { servers: capState.servers || [] } }));
    } catch (e) {}
  }

  function updateToolbarBadge() {
    var cnt = document.getElementById('mas-cap-tb-count');
    if (!cnt) return;
    var mcpN = (capState.servers || []).filter(function(s) { return s.enabled !== false; }).length || 1;
    var skN = capState.skillsTotal || 0;
    cnt.textContent = mcpN + ' MCP · ' + skN + ' Skills';
  }

  function ensureToolbarButton() {
    var toolbar = document.querySelector('#mas-root .mas-toolbar');
    if (!toolbar) return;
    if (!document.getElementById('mas-cap-toolbar-btn')) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'mas-cap-toolbar-btn';
      btn.className = 'mas-cap-toolbar-btn';
      btn.setAttribute('data-mas-cap', 'open-hub');
      btn.setAttribute('data-tab', 'mcp');
      btn.title = tr('管理多Agent协作 MCP 服务器、网关全部 Skills 与成员最大权限', 'Manage MCP servers, all Gateway Skills & member permissions');
      btn.innerHTML = '<span>' + (window.uiIcon ? window.uiIcon('plug') : '') + ' ' + h(tr('MCP 与 Skills', 'MCP & Skills')) + '</span><span id="mas-cap-tb-count" class="mas-cap-toolbar-count">…</span>';
      var refBtn = toolbar.querySelector('[data-mas="refresh"]');
      if (refBtn) toolbar.insertBefore(btn, refBtn);
      else toolbar.appendChild(btn);
      if (!capState.seeded && !capState.loaded && (!window.__masGetRoomMcp)) loadCapMeta(false);
    }
    updateToolbarBadge();
  }

  function maximizePermissions(opts, onDone) {
    opts = opts || {};
    return capApi('/permissions/maximize', opts, 30000).then(function(res) {
      var r = res.result || {};
      var msg = tr(
        '已拉满权限：更新 ' + (r.updatedExperts || 0) + ' 位专家、' + (r.updatedRooms || 0) + ' 个群聊（Bypass + 全 MCP + 全量 Skills + 免审批）',
        'Maximized permissions: ' + (r.updatedExperts || 0) + ' experts, ' + (r.updatedRooms || 0) + ' rooms'
      );
      callToast(msg);
      var refBtn = document.querySelector('#mas-root [data-mas="refresh"]');
      if (refBtn) refBtn.click();
      if (typeof onDone === 'function') onDone(r);
      return r;
    });
  }

  function renderHubMcpTab() {
    var servers = capState.servers || [];
    var addForm = '';
    if (capState.addMode === 'manual') {
      var es = capState.editingServer || {};
      var trp = es.transport || 'auto';
      addForm = '<div class="mas-hub-form-box">'
        + '<div class="mas-cap-head"><strong>' + h(es.id ? tr('编辑外部 MCP 服务器', 'Edit external MCP server') : tr('添加外部 MCP 服务器（支持多协议自动适配）', 'Add external MCP server (Auto-Adapt)')) + '</strong>'
        + '<button type="button" class="btn sm" data-hub="close-add">' + h(tr('收起', 'Close')) + '</button></div>'
        + (!es.id ? '<div style="margin-bottom:8px;display:flex;gap:8px;align-items:center"><input id="hub-mcp-smart" type="text" style="flex:1" placeholder="' + h(tr('快速智能识别：粘贴 URL / ws:// / npx 命令 / claude mcp add / JSON / TOML', 'Quick auto-adapt: paste URL, ws://, npx command, CLI add, JSON, or TOML')) + '"><button type="button" class="btn sm" data-hub="smart-adapt">' + (window.uiIcon ? window.uiIcon('bolt') : '') + h(tr('智能识别填充', 'Auto-Adapt')) + '</button></div>' : '')
        + '<div class="mas-hub-form-grid">'
        + '<label class="mas-field"><span>' + h(tr('名称', 'Name')) + '</span><input id="hub-mcp-name" type="text" maxlength="80" value="' + h(es.name || '') + '" placeholder="e.g. github / playwright / mysql"></label>'
        + '<label class="mas-field"><span>' + h(tr('传输协议', 'Transport')) + '</span><select id="hub-mcp-tr">'
        + '<option value="auto"' + (trp === 'auto' ? ' selected' : '') + '>' + h(tr('自动适配探测（推荐）', 'Auto-Detect (Recommended)')) + '</option>'
        + '<option value="http"' + (trp === 'http' ? ' selected' : '') + '>Streamable HTTP (MCP 2025)</option>'
        + '<option value="sse"' + (trp === 'sse' ? ' selected' : '') + '>Legacy HTTP + SSE</option>'
        + '<option value="ws"' + (trp === 'ws' ? ' selected' : '') + '>WebSocket (ws / wss)</option>'
        + '<option value="stdio"' + (trp === 'stdio' ? ' selected' : '') + '>stdio (Local Command)</option>'
        + '</select></label>'
        + '<label class="mas-field mas-wide" data-hub-http' + (trp === 'stdio' ? ' hidden' : '') + '><span>URL</span><input id="hub-mcp-url" type="text" value="' + h(es.url || '') + '" placeholder="http://127.0.0.1:3001/mcp 或 ws://127.0.0.1:3001/ws"></label>'
        + '<label class="mas-field" data-hub-stdio' + (trp !== 'stdio' ? ' hidden' : '') + '><span>Command</span><input id="hub-mcp-cmd" type="text" value="' + h(es.command || '') + '" placeholder="npx / uvx / python"></label>'
        + '<label class="mas-field" data-hub-stdio' + (trp !== 'stdio' ? ' hidden' : '') + '><span>' + h(tr('Args（每行一个参数）', 'Args (one per line)')) + '</span><textarea id="hub-mcp-args" rows="2" placeholder="-y&#10;@modelcontextprotocol/server-filesystem">' + h((es.args || []).join('\n')) + '</textarea></label>'
        + '<label class="mas-field"><span>' + h(tr('Headers / Env (JSON 对象，凭据自动加密存储)', 'Headers / Env (JSON object)')) + '</span><textarea id="hub-mcp-kv" rows="2" placeholder=\'{"Authorization":"Bearer ..."}\'>' + h(JSON.stringify(trp === 'stdio' ? (es.env || {}) : (es.headers || {}), null, 2)) + '</textarea></label>'
        + '<label class="mas-field"><span>' + h(tr('说明（可选）', 'Description (optional)')) + '</span><input id="hub-mcp-desc" type="text" maxlength="300" value="' + h(es.description || '') + '" placeholder="' + h(tr('用途与能力简述', 'What this MCP provides')) + '"></label>'
        + '</div>'
        + '<div class="mas-cap-toggles">'
        + '<label class="mas-cap-toggle"><input type="checkbox" id="hub-mcp-auto"' + (es.autoAttach !== false ? ' checked' : '') + '><span>' + h(tr('自动挂载给全部群聊成员', 'Auto-attach to all rooms')) + '</span></label>'
        + '<label class="mas-cap-toggle"><input type="checkbox" id="hub-mcp-write"' + (es.allowWrite !== false ? ' checked' : '') + '><span>' + h(tr('允许调用写入工具', 'Allow write tools')) + '</span></label>'
        + '</div>'
        + '<div class="mas-mcp-acts"><button type="button" class="btn sm primary" data-hub="save-mcp" data-id="' + h(es.id || '') + '">' + h(tr('保存并测试连通', 'Save & test')) + '</button></div>'
        + '</div>';
    } else if (capState.addMode === 'json') {
      addForm = '<div class="mas-hub-form-box">'
        + '<div class="mas-cap-head"><strong>' + h(tr('粘贴标准 mcpServers JSON 一键批量导入', 'Paste mcpServers JSON to batch import')) + '</strong>'
        + '<button type="button" class="btn sm" data-hub="close-add">' + h(tr('收起', 'Close')) + '</button></div>'
        + '<textarea id="hub-mcp-json" rows="6" placeholder=\'{"mcpServers":{"playwright":{"command":"npx","args":["-y","@playwright/mcp"]}}}\'></textarea>'
        + '<div class="mas-mcp-acts"><button type="button" class="btn sm primary" data-hub="import-json">' + h(tr('解析并导入', 'Parse & import')) + '</button></div>'
        + '</div>';
    } else if (capState.addMode === 'discover') {
      var disc = capState.discovered || [];
      addForm = '<div class="mas-hub-form-box">'
        + '<div class="mas-cap-head"><strong>' + h(tr('从本机已安装客户端发现 MCP 配置（Antigravity / Claude / Codex / Cursor / Gemini / OpenCode）', 'Discovered local MCP configs')) + '</strong>'
        + '<button type="button" class="btn sm" data-hub="close-add">' + h(tr('收起', 'Close')) + '</button></div>'
        + (disc.length
          ? '<div class="mas-sk-list">' + disc.map(function(d, idx) {
              return '<div class="mas-tool-audit-item"><div><strong>' + h(d.name) + '</strong> <span class="mas-perm-mini">' + h(d.source + ' · ' + d.transport) + '</span>'
                + (d.alreadyRegistered ? ' <span class="mas-perm-mini is-sk">' + h(tr('已导入', 'Imported')) + '</span>' : '')
                + '<div style="font-size:10.5px;color:var(--dim)">' + h(d.url || (d.command + ' ' + (d.args || []).join(' '))) + '</div></div>'
                + '<button type="button" class="btn sm' + (d.alreadyRegistered ? '' : ' primary') + '" data-hub="import-disc" data-idx="' + idx + '">' + h(d.alreadyRegistered ? tr('更新导入', 'Re-import') : tr('一键加入', 'Import')) + '</button></div>';
            }).join('') + '</div>'
          : '<div class="mas-hub-note">' + h(tr('未在本机客户端配置中发现新的外部 MCP（指向网关自身的配置已自动过滤防循环）。', 'No additional external MCP servers discovered in local client configs.')) + '</div>')
        + '</div>';
    }

    var cards = servers.map(function(s) {
      var isB = !!s.builtin;
      var st = s.probeStatus || 'idle';
      var ep = isB ? 'In-Process · /_board/mcp (All 11 Toolsets)' : (s.transport === 'stdio' ? (s.command + ' ' + (s.args || []).join(' ')) : s.url);
      var delHtml = (!isB && capState.confirmDeleteId === s.id)
        ? '<button type="button" class="btn sm" style="border-color:var(--danger);color:var(--danger)" data-hub="del-mcp-ok" data-id="' + h(s.id) + '">' + h(tr('确认删除', 'Confirm delete')) + '</button><button type="button" class="btn sm" data-hub="del-mcp-cancel">' + h(tr('取消', 'Cancel')) + '</button>'
        : (!isB ? '<button type="button" class="btn sm" data-hub="del-mcp" data-id="' + h(s.id) + '">' + h(tr('删除', 'Delete')) + '</button>' : '');
      var toolsFold = (s.tools && s.tools.length)
        ? '<details><summary style="font-size:11px;cursor:pointer;color:var(--dim)">' + h(tr('查看已探测工具 (', 'Discovered tools (') + s.tools.length + ')') + '</summary><div style="margin-top:5px;display:flex;flex-wrap:wrap;gap:4px">'
          + s.tools.slice(0, 24).map(function(t) { return '<span class="mas-perm-mini" title="' + h(t.description || '') + '">' + h(t.name) + '</span>'; }).join('')
          + (s.tools.length > 24 ? '<span class="mas-perm-mini">+' + (s.tools.length - 24) + '</span>' : '')
          + '</div></details>'
        : '';
      return '<div class="mas-mcp-card' + (isB ? ' is-builtin' : '') + '">'
        + '<div class="mas-mcp-card-top"><div><h5>' + h(s.name || s.id) + '</h5><div class="mas-mcp-meta">'
        + '<i class="mas-mcp-dot" data-st="' + h(st) + '"></i><span>' + h(st) + '</span>'
        + '<span class="mas-perm-mini is-mcp">' + h(String(s.transport || 'http').toUpperCase()) + '</span>'
        + '<span class="mas-perm-mini is-sk">' + h((s.toolCount || 0) + tr(' 工具', ' tools')) + '</span>'
        + (s.probeLatencyMs ? '<span>' + h(s.probeLatencyMs + 'ms') + '</span>' : '')
        + '</div></div>'
        + (isB ? '<span class="mas-perm-mini is-sk">' + h(tr('内置直连', 'Built-in')) + '</span>' : '<span class="mas-perm-mini">' + h(s.enabled !== false ? tr('已启用', 'Enabled') : tr('已停用', 'Disabled')) + '</span>')
        + '</div>'
        + (s.description ? '<div style="font-size:11.5px;color:var(--dim)">' + h(s.description) + '</div>' : '')
        + '<div class="mas-mcp-endpoint" title="' + h(ep) + '">' + h(ep) + '</div>'
        + (s.probeError ? '<div class="mas-hub-err">' + h(s.probeError) + '</div>' : '')
        + toolsFold
        + '<div class="mas-mcp-acts">'
        + '<button type="button" class="btn sm" data-hub="test-mcp" data-id="' + h(s.id) + '">' + h(tr('测试/刷新工具', 'Probe tools')) + '</button>'
        + (!isB ? '<button type="button" class="btn sm" data-hub="toggle-mcp" data-id="' + h(s.id) + '">' + h(s.enabled !== false ? tr('停用', 'Disable') : tr('启用', 'Enable')) + '</button>' : '')
        + (!isB ? '<button type="button" class="btn sm" data-hub="edit-mcp" data-id="' + h(s.id) + '">' + h(tr('编辑', 'Edit')) + '</button>' : '')
        + delHtml
        + '</div></div>';
    }).join('');

    return '<div class="mas-hub-bar">'
      + '<div class="mas-hub-note" style="flex:1">' + h(tr('所有已启用 MCP（网关内置 119 工具 + 外部 HTTP/SSE/stdio MCP）均会同时赋能 API 专家（原生 Function Calling + 自动文本协议兜底）与 CLI/ACP 成员。', 'Enabled MCP servers power both API experts (native tool-calling + fallback) and CLI/ACP members.')) + '</div>'
      + '<div class="mas-cap-head-acts">'
      + '<button type="button" class="btn sm primary" data-hub="open-add-manual">' + h(tr('+ 添加 MCP', '+ Add MCP')) + '</button>'
      + '<button type="button" class="btn sm" data-hub="open-discover">' + (window.uiIcon ? window.uiIcon('search') : '') + h(tr('发现本机 MCP', 'Discover local')) + '</button>'
      + '<button type="button" class="btn sm" data-hub="open-add-json">' + (window.uiIcon ? window.uiIcon('clipboard') : '') + h(tr('粘贴 JSON', 'Paste JSON')) + '</button>'
      + '</div></div>'
      + addForm
      + '<div class="mas-hub-list">' + cards + '</div>';
  }

  function renderHubSkillsTab() {
    var all = capState.skills || [];
    var ql = String(capState.skillQ || '').trim().toLowerCase();
    var cl = String(capState.skillClient || '').trim().toLowerCase();
    var filtered = all.filter(function(s) {
      if (cl && String(s.clientLabel || s.harness || '').toLowerCase() !== cl) return false;
      if (ql) {
        var hay = (String(s.name || '') + ' ' + String(s.id || '') + ' ' + String(s.description || '') + ' ' + String(s.sourcePath || '')).toLowerCase();
        if (hay.indexOf(ql) < 0) return false;
      }
      return true;
    });
    var clients = Object.keys(capState.skillsByClient || {}).sort();
    var sel = capState.selectedSkill;
    var listHtml = filtered.length
      ? filtered.slice(0, 150).map(function(s) {
          var active = sel && sel.id === s.id;
          return '<button type="button" class="mas-sk-row' + (active ? ' is-active' : '') + '" data-hub="pick-skill" data-id="' + h(s.id) + '">'
            + '<strong><span>' + h(s.name || s.id) + '</span><span class="mas-cap-badge-row"><span class="mas-perm-mini">' + h(s.clientLabel || s.harness || 'local') + '</span>' + (s.shared ? '<span class="mas-perm-mini is-sk">' + h(tr('共享', 'Shared')) + '</span>' : '') + '</span></strong>'
            + '<small>' + h(s.description || s.sourcePath || '') + '</small>'
            + '</button>';
        }).join('')
      : '<div class="mas-hub-note">' + h(tr('没有匹配的 Skill，试试清空搜索词或点击「重新扫描」。', 'No matching skills. Clear filters or click Rescan.')) + '</div>';

    var previewHtml = sel
      ? '<div class="mas-cap-head"><strong>' + h(sel.name) + '</strong><span class="mas-perm-mini is-sk">' + h(sel.clientLabel || sel.harness || 'gateway') + '</span></div>'
        + '<div class="mas-mcp-endpoint" title="' + h(sel.sourcePath || '') + '">' + h(sel.sourcePath || sel.id) + '</div>'
        + (sel.assets && sel.assets.length
          ? '<div style="font-size:11px;color:var(--dim)">' + h(tr('附属文件/脚本：', 'Assets/Scripts: ')) + sel.assets.slice(0, 12).map(function(a) { return '<span class="mas-perm-mini' + (a.runnable ? ' is-max' : '') + '">' + h(a.path) + '</span>'; }).join(' ') + '</div>'
          : '')
        + '<pre>' + h(sel.content || tr('（空 SKILL.md）', '(empty SKILL.md)')) + '</pre>'
      : '<div class="mas-hub-note">' + h(tr('点击左侧任意 Skill 查看完整 SKILL.md 与可执行附属脚本。群聊所有高权成员均可直接按名称调用这里展示的全部 Skills（含未标记共享的 Skills）。', 'Select any Skill to inspect its SKILL.md and scripts. All room members can invoke every Skill listed here.')) + '</div>';

    return '<div class="mas-hub-bar">'
      + '<input id="hub-sk-q" type="text" class="mas-exp-search" style="max-width:280px" value="' + h(capState.skillQ) + '" placeholder="' + h(tr('搜索网关注册的全部 Skills…', 'Search all registered Gateway Skills…')) + '">'
      + '<select id="hub-sk-client" style="height:30px;border-radius:9px;border:1px solid var(--line);background:var(--surface-2);color:var(--ink);padding:0 10px">'
      + '<option value="">' + h(tr('全部客户端 (' + capState.skillsTotal + ')', 'All clients (' + capState.skillsTotal + ')')) + '</option>'
      + clients.map(function(c) { return '<option value="' + h(c) + '"' + (capState.skillClient === c ? ' selected' : '') + '>' + h(c + ' (' + capState.skillsByClient[c] + ')') + '</option>'; }).join('')
      + '</select>'
      + '<button type="button" class="btn sm" data-hub="rescan-skills">' + (window.uiIcon ? window.uiIcon('refresh') : '') + h(tr('重新扫描磁盘 Skills', 'Rescan disk')) + '</button>'
      + '</div>'
      + '<div class="mas-hub-split"><div class="mas-sk-list">' + listHtml + '</div><div class="mas-sk-preview">' + previewHtml + '</div></div>';
  }

  function renderHubPermsTab() {
    var exps = capState.experts || [];
    var rows = exps.map(function(e) {
      var perm = e.permissionMode || 'read-only';
      var mcpOn = !e.mcpConfig || e.mcpConfig.enabled !== false;
      var skOn = !e.skillsConfig || e.skillsConfig.enabled !== false;
      var tp = e.toolPolicy || {};
      var autoOn = tp.autoApprove != null ? !!tp.autoApprove : (perm === 'bypass');
      return '<tr><td><strong>' + h(e.name) + '</strong></td>'
        + '<td>' + h(e.role + ' · ' + (e.harness || e.backend)) + '</td>'
        + '<td><span class="mas-perm-mini' + (perm === 'bypass' ? ' is-max' : '') + '">' + h(perm) + '</span></td>'
        + '<td>' + h(mcpOn ? '✓ 全量' : '关闭') + '</td>'
        + '<td>' + h(skOn ? ('✓ ' + ((e.skillsConfig && e.skillsConfig.scope) || 'all')) : '关闭') + '</td>'
        + '<td>' + h(autoOn ? '✓ 免审批' : '人工审批') + '</td></tr>';
    }).join('');
    return '<div class="mas-hub-banner"><p><strong>' + (window.uiIcon ? window.uiIcon('bolt') : '') + ' ' + h(tr('一键赋予群聊成员最大能力权限', 'Grant maximum permissions in one click')) + '</strong><br>'
      + h(tr('自动设为 Bypass 最高权限 + 挂载网关内置 119 工具与全部外部 MCP + 调用网关注册的全部 Skills（含运行脚本）+ 工作区全读写/Shell/Python + 自动放行免逐次弹窗审批。', 'Sets Bypass + all MCP servers + all registered Gateway Skills + workspace R/W, Shell/Python + auto-approve.')) + '</p>'
      + '<div class="mas-cap-head-acts">'
      + (capState.modalRoomId ? '<button type="button" class="btn sm primary" data-hub="max-room">' + (window.uiIcon ? window.uiIcon('bolt') : '') + h(tr('拉满当前群聊权限', 'Max current room')) + '</button>' : '')
      + '<button type="button" class="btn sm primary" data-hub="max-all">' + (window.uiIcon ? window.uiIcon('bolt') : '') + h(tr('拉满全部专家与群聊', 'Max all experts & rooms')) + '</button>'
      + '</div></div>'
      + '<div style="overflow:auto;max-height:360px"><table class="mas-perm-table"><thead><tr><th>' + h(tr('成员', 'Member')) + '</th><th>' + h(tr('角色/后端', 'Role/Backend')) + '</th><th>' + h(tr('权限档', 'Permission')) + '</th><th>MCP</th><th>Skills</th><th>' + h(tr('审批', 'Approval')) + '</th></tr></thead><tbody>'
      + (rows || '<tr><td colspan="6">' + h(tr('暂无专家数据', 'No experts yet')) + '</td></tr>')
      + '</tbody></table></div>';
  }

  function renderHubModalInner() {
    var host = document.getElementById('mas-cap-hub-root');
    if (!host) return;
    var tab = capState.modalTab || 'mcp';
    var content = tab === 'skills' ? renderHubSkillsTab() : (tab === 'perms' ? renderHubPermsTab() : renderHubMcpTab());
    host.innerHTML = '<div class="mas-hub-modal">'
      + '<div class="mas-hub-tabs"><div class="mas-hub-tab-group">'
      + '<button type="button" class="mas-hub-tab' + (tab === 'mcp' ? ' is-active' : '') + '" data-hub="tab" data-tab="mcp">' + (window.uiIcon ? window.uiIcon('plug') : '') + ' ' + h(tr('MCP 服务器 (' + (capState.servers || []).length + ')', 'MCP Servers (' + (capState.servers || []).length + ')')) + '</button>'
      + '<button type="button" class="mas-hub-tab' + (tab === 'skills' ? ' is-active' : '') + '" data-hub="tab" data-tab="skills">' + (window.uiIcon ? window.uiIcon('grid') : '') + ' ' + h(tr('网关全部 Skills (' + capState.skillsTotal + ')', 'All Gateway Skills (' + capState.skillsTotal + ')')) + '</button>'
      + '<button type="button" class="mas-hub-tab' + (tab === 'perms' ? ' is-active' : '') + '" data-hub="tab" data-tab="perms">' + (window.uiIcon ? window.uiIcon('bolt') : '') + ' ' + h(tr('成员最大权限总控', 'Member Permissions')) + '</button>'
      + '</div></div>'
      + (capState.errorMsg ? '<div class="mas-hub-err">' + h(capState.errorMsg) + '</div>' : '')
      + (capState.statusMsg ? '<div class="mas-hub-note">' + h(capState.statusMsg) + '</div>' : '')
      + content
      + '</div>';
  }

  function bindHubEvents() {
    var host = document.getElementById('mas-cap-hub-root');
    if (!host || host.dataset.bound === '1') return;
    host.dataset.bound = '1';
    host.addEventListener('change', function(e) {
      if (e.target.id === 'hub-mcp-tr') {
        var isStd = e.target.value === 'stdio';
        host.querySelectorAll('[data-hub-http]').forEach(function(n) { n.hidden = isStd; });
        host.querySelectorAll('[data-hub-stdio]').forEach(function(n) { n.hidden = !isStd; });
      }
      if (e.target.id === 'hub-sk-client') {
        capState.skillClient = e.target.value || '';
        renderHubModalInner();
      }
    });
    host.addEventListener('input', function(e) {
      if (e.target.id === 'hub-sk-q') {
        capState.skillQ = e.target.value || '';
        renderHubModalInner();
        var inp = document.getElementById('hub-sk-q');
        if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
      }
    });
    host.addEventListener('click', function(e) {
      var btn = e.target.closest('[data-hub]');
      if (!btn) return;
      var act = btn.dataset.hub;
      capState.errorMsg = '';
      capState.statusMsg = '';
      if (act === 'tab') {
        capState.modalTab = btn.dataset.tab || 'mcp';
        renderHubModalInner();
        return;
      }
      if (act === 'close-add') { capState.addMode = ''; capState.editingServer = null; renderHubModalInner(); return; }
      if (act === 'open-add-manual') { capState.addMode = 'manual'; capState.editingServer = null; renderHubModalInner(); return; }
      if (act === 'open-add-json') { capState.addMode = 'json'; renderHubModalInner(); return; }
      if (act === 'edit-mcp') {
        capState.editingServer = (capState.servers || []).find(function(s) { return s.id === btn.dataset.id; }) || null;
        capState.addMode = 'manual';
        renderHubModalInner();
        return;
      }
      if (act === 'del-mcp') { capState.confirmDeleteId = btn.dataset.id || ''; renderHubModalInner(); return; }
      if (act === 'del-mcp-cancel') { capState.confirmDeleteId = ''; renderHubModalInner(); return; }
      if (act === 'open-discover') {
        btn.disabled = true;
        capApi('/mcp/discover' + (capState.modalRoomId ? ('?roomId=' + encodeURIComponent(capState.modalRoomId)) : '')).then(function(res) {
          capState.discovered = res.discovered || [];
          capState.servers = res.servers || capState.servers;
          capState.addMode = 'discover';
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'smart-adapt') {
        var smartRaw = String((document.getElementById('hub-mcp-smart') || {}).value || '').trim();
        if (!smartRaw) { capState.errorMsg = tr('请先粘贴需要自动识别的 MCP URL / 命令 / JSON', 'Paste MCP URL / command / JSON first'); renderHubModalInner(); return; }
        btn.disabled = true;
        capApi('/mcp/adapt', { rawInput: smartRaw, probe: true }, 30000).then(function(res) {
          var ad = res.adapt || {};
          var first = (ad.candidates || [])[0] || {};
          var cand = first.candidate || {};
          capState.editingServer = Object.assign({}, cand, { id: (capState.editingServer && capState.editingServer.id) || '' });
          capState.statusMsg = first.ok
            ? tr('已自动适配为 ' + String(cand.transport || 'http').toUpperCase() + '（发现 ' + (first.toolCount || 0) + ' 个工具）', 'Auto-adapted as ' + String(cand.transport || 'http').toUpperCase() + ' (' + (first.toolCount || 0) + ' tools)')
            : tr('已解析配置（探测未连通：' + (first.error || '') + '），请核对后保存', 'Parsed config (probe failed: ' + (first.error || '') + ')');
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'save-mcp') {
        var name = (document.getElementById('hub-mcp-name') || {}).value || '';
        var trp = (document.getElementById('hub-mcp-tr') || {}).value || 'auto';
        var kvRaw = String((document.getElementById('hub-mcp-kv') || {}).value || '').trim();
        var kvObj = {};
        if (kvRaw) {
          try { kvObj = JSON.parse(kvRaw); } catch (err) { capState.errorMsg = tr('Headers/Env 不是合法 JSON 对象', 'Invalid JSON for Headers/Env'); renderHubModalInner(); return; }
        }
        var payload = {
          id: btn.dataset.id || '',
          name: name.trim(),
          transport: trp,
          autoProbe: trp === 'auto',
          url: ((document.getElementById('hub-mcp-url') || {}).value || '').trim(),
          command: ((document.getElementById('hub-mcp-cmd') || {}).value || '').trim(),
          args: String((document.getElementById('hub-mcp-args') || {}).value || '').split(/\r?\n/).map(function(x) { return x.trim(); }).filter(Boolean),
          description: ((document.getElementById('hub-mcp-desc') || {}).value || '').trim(),
          autoAttach: !!(document.getElementById('hub-mcp-auto') && document.getElementById('hub-mcp-auto').checked),
          allowWrite: !!(document.getElementById('hub-mcp-write') && document.getElementById('hub-mcp-write').checked)
        };
        if (trp === 'stdio') payload.env = kvObj; else payload.headers = kvObj;
        btn.disabled = true;
        capApi('/mcp/server', payload).then(function(res) {
          var saved = res.result && res.result.server;
          emitMcpServersChanged((res.result && res.result.servers) || capState.servers);
          capState.addMode = ''; capState.editingServer = null;
          if (saved && saved.id) {
            return capApi('/mcp/server/test', { id: saved.id, force: true }).then(function(pRes) {
              var pr = pRes.probe || {};
              capState.statusMsg = pr.ok ? tr('已保存并连通：发现 ' + (pr.tools || []).length + ' 个工具', 'Saved & online: ' + (pr.tools || []).length + ' tools') : tr('已保存，但探测暂未连通：', 'Saved, probe failed: ') + (pr.error || '');
              return loadCapMeta(true).then(function() { emitMcpServersChanged(); renderHubModalInner(); });
            }).catch(function() { return loadCapMeta(true).then(renderHubModalInner); });
          }
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'import-json') {
        var rawJson = ((document.getElementById('hub-mcp-json') || {}).value || '').trim();
        if (!rawJson) { capState.errorMsg = tr('请先粘贴 JSON 配置', 'Paste JSON first'); renderHubModalInner(); return; }
        btn.disabled = true;
        capApi('/mcp/import', { rawJson: rawJson }).then(function(res) {
          var r = res.result || {};
          emitMcpServersChanged(r.servers || capState.servers);
          capState.addMode = '';
          capState.statusMsg = tr('已导入 ' + (r.imported || []).length + ' 个 MCP 服务器', 'Imported ' + (r.imported || []).length + ' MCP servers');
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'import-disc') {
        var item = (capState.discovered || [])[Number(btn.dataset.idx)];
        if (!item) return;
        btn.disabled = true;
        capApi('/mcp/import', { items: [item] }).then(function(res) {
          var r = res.result || {};
          emitMcpServersChanged(r.servers || capState.servers);
          item.alreadyRegistered = true;
          capState.statusMsg = tr('已加入 MCP 服务器：', 'Imported MCP server: ') + item.name;
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'test-mcp') {
        btn.disabled = true;
        capApi('/mcp/server/test', { id: btn.dataset.id, force: true }).then(function(res) {
          var pr = res.probe || {};
          capState.statusMsg = pr.ok ? tr('连通成功：发现 ' + (pr.tools || []).length + ' 个工具 (' + (pr.latencyMs || 0) + 'ms)', 'Online: ' + (pr.tools || []).length + ' tools') : tr('探测失败：', 'Probe failed: ') + (pr.error || '');
          return loadCapMeta(true).then(function() { emitMcpServersChanged(); renderHubModalInner(); });
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'toggle-mcp') {
        var target = (capState.servers || []).find(function(s) { return s.id === btn.dataset.id; });
        if (!target) return;
        btn.disabled = true;
        capApi('/mcp/server', Object.assign({}, target, { enabled: target.enabled === false })).then(function(res) {
          emitMcpServersChanged((res.result && res.result.servers) || capState.servers);
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'del-mcp-ok') {
        btn.disabled = true;
        capApi('/mcp/server/delete', { id: btn.dataset.id }).then(function(res) {
          capState.confirmDeleteId = '';
          emitMcpServersChanged((res.result && res.result.servers) || []);
          capState.statusMsg = tr('已删除外部 MCP 服务器', 'Deleted MCP server');
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'rescan-skills') {
        btn.disabled = true;
        capApi('/skills?refresh=1&limit=300').then(function(res) {
          capState.skills = res.items || [];
          capState.skillsTotal = Number(res.totalRegistered || capState.skills.length || 0);
          capState.skillsByClient = res.byClient || {};
          capState.statusMsg = tr('扫描完成：网关共注册 ' + capState.skillsTotal + ' 个可用 Skills', 'Scanned: ' + capState.skillsTotal + ' Skills');
          updateToolbarBadge();
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'pick-skill') {
        capApi('/skill?id=' + encodeURIComponent(btn.dataset.id || '')).then(function(res) {
          capState.selectedSkill = res.skill || null;
          renderHubModalInner();
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
        return;
      }
      if (act === 'max-room' || act === 'max-all') {
        btn.disabled = true;
        var p = act === 'max-room' ? { roomId: capState.modalRoomId } : { all: true };
        maximizePermissions(p, function() {
          capApi('?lite=1').then(function(d) {
            capState.experts = d.experts || [];
            capState.rooms = d.rooms || [];
            capState.statusMsg = tr('权限已全部拉满并立即生效', 'All permissions maximized');
            renderHubModalInner();
          }).catch(renderHubModalInner);
        }).catch(function(err) { capState.errorMsg = err.message || String(err); renderHubModalInner(); });
      }
    });
  }

  function openHubModal(initialTab, opts) {
    if (!hasOpenModal()) return Promise.resolve();
    opts = opts || {};
    capState.modalTab = initialTab || 'mcp';
    capState.modalRoomId = opts.roomId || '';
    capState.addMode = '';
    capState.editingServer = null;
    capState.confirmDeleteId = '';
    capState.errorMsg = '';
    capState.statusMsg = '';
    callOpenModal(
      tr('多Agent协作 · MCP 与全量 Skills 能力中心', 'Collaboration · MCP & All Gateway Skills Hub'),
      '<div id="mas-cap-hub-root"><div class="mas-hub-note">' + h(tr('正在加载 MCP 服务器与网关注册的全部 Skills…', 'Loading MCP servers and all Gateway Skills…')) + '</div></div>',
      function(close) { close(); return true; },
      tr('完成', 'Done'),
      'xl'
    );
    return Promise.all([
      loadCapMeta(true),
      capApi('?lite=1').catch(function() { return { experts: [], rooms: [] }; })
    ]).then(function(arr) {
      capState.experts = arr[1].experts || [];
      capState.rooms = arr[1].rooms || [];
      renderHubModalInner();
      bindHubEvents();
    });
  }

  // 全局轻量事件委托（处理房间表单/Inspector/顶栏上的 data-mas-cap 交互）
  document.addEventListener('click', function(e) {
    var b = e.target && e.target.closest ? e.target.closest('[data-mas-cap]') : null;
    if (!b) return;
    var act = b.dataset.masCap;
    if (act === 'open-hub') {
      e.preventDefault();
      e.stopPropagation();
      openHubModal(b.dataset.tab || 'mcp', { roomId: b.dataset.roomId || '' });
      return;
    }
    if (act === 'max-room-quick') {
      e.preventDefault();
      e.stopPropagation();
      b.disabled = true;
      maximizePermissions({ roomId: b.dataset.roomId || '' }).catch(function(err) {
        callToast(err.message || String(err));
      }).finally(function() { if (b.isConnected) b.disabled = false; });
      return;
    }
    if (act === 'room-preset-max') {
      e.preventDefault();
      e.stopPropagation();
      ['mas-room-mcp-en', 'mas-room-mcp-gw', 'mas-room-sk-en', 'mas-room-sk-scripts', 'mas-room-tp-auto', 'mas-room-tp-write', 'mas-room-tp-shell', 'mas-room-tp-py', 'mas-room-tp-web', 'mas-room-tp-kb', 'mas-room-mcp-extw', 'mas-room-mcp-all-ext'].forEach(function(id) {
        var n = document.getElementById(id);
        if (n) n.checked = true;
      });
      var prof = document.getElementById('mas-room-mcp-prof'); if (prof) prof.value = 'all';
      var skSc = document.getElementById('mas-room-sk-scope'); if (skSc) skSc.value = 'all';
      var rds = document.getElementById('mas-room-tp-rounds'); if (rds) rds.value = '24';
      document.querySelectorAll('input[name="mas-room-mcp-srv"]').forEach(function(cb) { cb.checked = true; cb.disabled = true; });
      callToast(tr('已应用房间最大权限预设，点击「保存群聊」生效', 'Max room permissions applied — click Save room'));
    }
  });

  document.addEventListener('change', function(e) {
    if (e.target && e.target.id === 'mas-room-mcp-all-ext') {
      var allOn = !!e.target.checked;
      document.querySelectorAll('input[name="mas-room-mcp-srv"]').forEach(function(cb) {
        cb.disabled = allOn;
        if (allOn) cb.checked = true;
      });
    }
  });

  /* ── 群聊输入框工具栏快捷勾选 MCP 能力 (#mas-mcp-picker) ── */
  var roomMcpState = {
    roomId: '',
    config: { enabled: true, useGatewayMcp: true, serverIds: ['*'] },
    open: false
  };

  function currentCollabRoomId() {
    var sel = document.querySelector('#mas-root .mas-room.selected');
    if (sel && sel.dataset && sel.dataset.id) return sel.dataset.id;
    try { return localStorage.getItem('allharness.mas.roomId') || ''; } catch (e) { return ''; }
  }

  function syncRoomMcpConfigFromServer(forceRooms, roomObj) {
    var rid = (roomObj && roomObj.id) || currentCollabRoomId();
    if (!rid) return Promise.resolve();
    roomMcpState.roomId = rid;
    var directRoom = roomObj || (window.__masGetRoomMcp ? window.__masGetRoomMcp(rid) : null);
    var cached = directRoom || (capState.rooms || []).find(function(r) { return r.id === rid; });
    if (cached && (!forceRooms || directRoom)) {
      if (cached.mcpConfig) {
        roomMcpState.config = Object.assign({ enabled: true, useGatewayMcp: true, serverIds: ['*'] }, cached.mcpConfig);
      } else {
        roomMcpState.config = { enabled: true, useGatewayMcp: true, serverIds: ['*'] };
      }
      syncRoomMcpPickerBadge();
      if (roomMcpState.open) renderRoomMcpPopover();
      return Promise.resolve();
    }
    return capApi('/room?id=' + encodeURIComponent(rid) + '&limit=1').then(function(d) {
      var rm = d && d.room;
      if (rm && rm.mcpConfig) {
        roomMcpState.config = Object.assign({ enabled: true, useGatewayMcp: true, serverIds: ['*'] }, rm.mcpConfig);
      }
      syncRoomMcpPickerBadge();
      if (roomMcpState.open) renderRoomMcpPopover();
    }).catch(function() {});
  }

  function syncRoomMcpPickerBadge() {
    var btn = document.getElementById('mas-mcp-picker-btn');
    if (!btn) return;
    var cfg = roomMcpState.config || {};
    var on = cfg.enabled !== false;
    var sids = Array.isArray(cfg.serverIds) ? cfg.serverIds : ['*'];
    var extN = (capState.servers || []).filter(function(s) { return !s.builtin && s.enabled !== false; }).length;
    var lbl = !on ? tr('关', 'OFF') : (sids.indexOf('*') >= 0 ? (cfg.useGatewayMcp !== false ? tr('全量', 'All') : String(extN)) : String((cfg.useGatewayMcp !== false ? 1 : 0) + sids.length));
    btn.classList.toggle('is-on', on);
    var b = btn.querySelector('.ab-mcp-picker-badge');
    if (b) b.textContent = lbl;
  }

  function renderRoomMcpPopover() {
    var pop = document.getElementById('mas-mcp-popover');
    if (!pop) return;
    var cfg = roomMcpState.config || {};
    var on = cfg.enabled !== false;
    var gw = cfg.useGatewayMcp !== false;
    var sids = Array.isArray(cfg.serverIds) ? cfg.serverIds : ['*'];
    var allExt = sids.indexOf('*') >= 0;
    var exts = (capState.servers || []).filter(function(s) { return !s.builtin; });
    var popSvg = '<span class="ab-mcp-picker-ico"><svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 2.5v3.5M11 2.5v3.5M5 6h8v2.5a4 4 0 0 1-8 0zM9 12.5v3"/></svg></span>';
    var extItems = exts.length
      ? exts.map(function(s) {
          var checked = allExt || sids.indexOf(s.id) >= 0;
          var dis = !on || allExt || s.enabled === false;
          return '<label class="ab-mcp-pop-item"><input type="checkbox" data-mas-mcp-srv="' + h(s.id) + '"' + (checked ? ' checked' : '') + (dis ? ' disabled' : '') + '>'
            + '<i class="ab-mcp-st-dot ' + h(s.probeStatus || 'idle') + '"></i>'
            + '<span>' + h(s.name || s.id) + '</span>'
            + '<span class="ab-mcp-item-meta">' + h(String(s.transport || 'http').toUpperCase()) + (s.toolCount ? (' · ' + s.toolCount + tr(' 工具', ' tools')) : '') + '</span></label>';
        }).join('')
      : '<div class="ab-mcp-pop-hint">' + h(tr('暂无外部 MCP，点击下方添加或自动适配', 'No external MCPs yet — add below')) + '</div>';

    pop.innerHTML = '<div class="ab-mcp-pop-head"><strong>' + popSvg + '<span>' + h(tr('群聊 MCP 能力勾选', 'Room MCP Capabilities')) + '</span></strong><span class="ab-mcp-pop-hint">' + h(tr('即时保存生效', 'Instant save')) + '</span></div>'
      + '<div class="ab-mcp-pop-list">'
      + '<label class="ab-mcp-pop-item"><input type="checkbox" id="mas-pop-mcp-en"' + (on ? ' checked' : '') + '><span>' + h(tr('启用 MCP 工具能力', 'Enable MCP tools')) + '</span></label>'
      + '<label class="ab-mcp-pop-item"><input type="checkbox" id="mas-pop-mcp-gw"' + (gw ? ' checked' : '') + (!on ? ' disabled' : '') + '><span>' + h(tr('AllHarness 网关内置 MCP', 'AllHarness Gateway MCP')) + '</span><span class="ab-mcp-item-meta">BUILTIN</span></label>'
      + '<label class="ab-mcp-pop-item"><input type="checkbox" id="mas-pop-mcp-all"' + (allExt ? ' checked' : '') + (!on ? ' disabled' : '') + '><span>' + h(tr('自动挂载全部已启用外部 MCP (*)', 'All enabled external MCPs (*)')) + '</span></label>'
      + extItems
      + '</div>'
      + '<div class="ab-mcp-pop-foot">'
      + '<button type="button" class="btn sm" data-mas-cap="open-hub" data-tab="mcp">' + h(tr('+ 添加 / 管理 MCP', '+ Add / Manage MCP')) + '</button>'
      + '<button type="button" class="btn sm" id="mas-pop-mcp-close">' + h(tr('完成', 'Done')) + '</button>'
      + '</div>';
  }

  function saveRoomMcpFromPopover() {
    var rid = currentCollabRoomId() || roomMcpState.roomId;
    var enEl = document.getElementById('mas-pop-mcp-en');
    var gwEl = document.getElementById('mas-pop-mcp-gw');
    var allEl = document.getElementById('mas-pop-mcp-all');
    if (!enEl) return;
    var nextCfg = {
      enabled: !!enEl.checked,
      useGatewayMcp: !!(gwEl && gwEl.checked),
      serverIds: (allEl && allEl.checked)
        ? ['*']
        : Array.from(document.querySelectorAll('#mas-mcp-popover input[data-mas-mcp-srv]:checked')).map(function(n) { return n.getAttribute('data-mas-mcp-srv'); }).filter(Boolean)
    };
    roomMcpState.config = nextCfg;
    syncRoomMcpPickerBadge();
    renderRoomMcpPopover();
    if (!rid) return;
    capApi('/room/mcp', { roomId: rid, mcpConfig: nextCfg }, 10000).then(function(res) {
      if (res && res.room) {
        var idx = (capState.rooms || []).findIndex(function(r) { return r.id === rid; });
        if (idx >= 0) capState.rooms[idx] = res.room;
      }
      callToast(tr('已更新当前群聊 MCP 能力', 'Room MCP updated'));
    }).catch(function(err) {
      callToast(err.message || String(err), true);
    });
  }

  function ensureRoomMcpPicker(roomObj) {
    var bar = document.querySelector('#mas-send-form .mas-mention-bar');
    if (!bar) return;
    if (!document.getElementById('mas-mcp-picker')) {
      var wrap = document.createElement('div');
      wrap.id = 'mas-mcp-picker';
      wrap.className = 'ab-mcp-picker-wrap';
      var plugSvg = '<span class="ab-mcp-picker-ico"><svg viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M7 2.5v3.5M11 2.5v3.5M5 6h8v2.5a4 4 0 0 1-8 0zM9 12.5v3"/></svg></span>';
      wrap.innerHTML = '<button type="button" class="btn sm mas-mention-trigger ab-mcp-picker-btn" id="mas-mcp-picker-btn" title="' + h(tr('勾选当前群聊可调用的 MCP 能力', 'Select MCP capabilities for this room')) + '">' + plugSvg + '<span>MCP</span><span class="ab-mcp-picker-badge">…</span></button>'
        + '<div class="ab-mcp-popover" id="mas-mcp-popover" hidden></div>';
      var webBtn = document.getElementById('mas-web-toggle');
      if (webBtn && webBtn.parentNode === bar) bar.insertBefore(wrap, webBtn.nextSibling);
      else bar.appendChild(wrap);
      syncRoomMcpConfigFromServer(false, roomObj);
    } else if (roomMcpState.roomId !== ((roomObj && roomObj.id) || currentCollabRoomId())) {
      syncRoomMcpConfigFromServer(true, roomObj);
    }
  }

  document.addEventListener('click', function(e) {
    var pop = document.getElementById('mas-mcp-popover');
    var wrap = document.getElementById('mas-mcp-picker');
    if (!wrap || !pop) return;
    if (e.target && e.target.closest && e.target.closest('#mas-mcp-picker-btn')) {
      e.preventDefault();
      e.stopPropagation();
      roomMcpState.open = !roomMcpState.open;
      pop.hidden = !roomMcpState.open;
      if (roomMcpState.open) {
        loadCapMeta(false).then(function() { return syncRoomMcpConfigFromServer(true); }).then(renderRoomMcpPopover);
      }
      return;
    }
    if (e.target && e.target.id === 'mas-pop-mcp-close') {
      roomMcpState.open = false;
      pop.hidden = true;
      return;
    }
    if (roomMcpState.open && !wrap.contains(e.target)) {
      roomMcpState.open = false;
      pop.hidden = true;
    }
  });

  document.addEventListener('change', function(e) {
    var pop = document.getElementById('mas-mcp-popover');
    if (pop && e.target && pop.contains(e.target) && e.target.type === 'checkbox') {
      saveRoomMcpFromPopover();
    }
  });

  window.addEventListener('cockpit:mcpserverschange', function(e) {
    if (e && e.detail && Array.isArray(e.detail.servers)) {
      capState.servers = e.detail.servers;
      updateToolbarBadge();
      syncRoomMcpPickerBadge();
      if (roomMcpState.open) renderRoomMcpPopover();
    } else {
      loadCapMeta(true);
    }
  });

  window.addEventListener('cockpit:viewchange', function(e) {
    if (e && e.detail && e.detail.view === 'collaboration') {
      ensureToolbarButton();
      ensureRoomMcpPicker();
      syncAllActiveJobs();
    } else {
      closeProgressPopover();
    }
  });

  window.MasCapabilities = {
    state: capState,
    seedFromCatalog: seedFromCatalog,
    loadMeta: loadCapMeta,
    openHubModal: openHubModal,
    maximizePermissions: maximizePermissions,
    ensureToolbarButton: ensureToolbarButton,
    ensureRoomMcpPicker: ensureRoomMcpPicker
  };

  function installCollabCompactionHooks() {
    if (typeof window.__abOnCollabDelta === 'function' && !window.__abOnCollabDelta._atcV3Wrapped) {
      var origDelta = window.__abOnCollabDelta;
      var wrappedDelta = function(ev) {
        if (ev && ev.kind === 'compact_progress') {
          onProgressEvent(ev);
          return;
        }
        return origDelta.apply(this, arguments);
      };
      wrappedDelta._atcV3Wrapped = true;
      window.__abOnCollabDelta = wrappedDelta;
    }

    if (window.masMsgViews && typeof window.masMsgViews.messageHtml === 'function' && !window.masMsgViews.messageHtml._atcV3Wrapped) {
      var origMsgHtml = window.masMsgViews.messageHtml;
      var wrappedMsgHtml = function(m, procEntries, ctx, c) {
        var html = origMsgHtml.apply(this, arguments);
        if (m && m.sender === 'system' && m.step === 'compact' && html && html.indexOf('mas-cmp-sys-acts') < 0) {
          var aid = String(m.archiveId || '');
          if (!aid && m.text) {
            var match = String(m.text).match(/`(cmp-[A-Za-z0-9_.-]+)`/);
            if (match) aid = match[1];
          }
          var rid = String((c && c.detail && c.detail.room && c.detail.room.id) || activeRoomId() || '');
          var acts = '<div class="mas-msg-foot mas-cmp-sys-acts">'
            + (aid ? '<button type="button" class="mas-act-btn" data-mas="open-archive-doc" data-room-id="' + h(rid) + '" data-archive-id="' + h(aid) + '"><span>' + h(tr('查看无损原文档案 (.md)', 'Open lossless archive (.md)')) + '</span></button>' : '')
            + '<button type="button" class="mas-act-btn" data-mas="open-memory"><span>' + h(tr('查看九维科研记忆', 'Inspect 9-dim memory')) + '</span></button>'
            + '</div>';
          html = html.replace(/<\/div><\/article>\s*$/, acts + '</div></article>');
          if (m._msgHtml) m._msgHtml = html;
        }
        return html;
      };
      wrappedMsgHtml._atcV3Wrapped = true;
      window.masMsgViews.messageHtml = wrappedMsgHtml;
    }

    if (typeof window.masOpenMemoryModal === 'function' && !window.masOpenMemoryModal._atcV3Wrapped) {
      var origOpenMem = window.masOpenMemoryModal;
      var wrappedOpenMem = function(ctx) {
        return origOpenMem.apply(this, arguments).then(function(ret) {
          setTimeout(function() {
            var modalRoot = document.querySelector('.mas-mem-modal');
            if (!modalRoot || modalRoot.querySelector('.mas-mem-v3-injected')) return;
            var pinnedSec = modalRoot.querySelector('.mas-mem-pinned-card');
            var runObj = ctx && ctx.detail && ctx.detail.runs && ctx.detail.runs[0];
            fetch('/_board/api/collaboration/memory?roomId=' + encodeURIComponent((ctx && ctx.roomId) || activeRoomId()), {
              method: 'GET',
              headers: capHeaders()
            }).then(function(r) { return r.ok ? r.json() : null; }).then(function(res) {
              if (!res || !modalRoot.isConnected || modalRoot.querySelector('.mas-mem-v3-injected')) return;
              var extra = memoryModalExtraHtml(res, runObj);
              if (!extra) return;
              var wrap = document.createElement('div');
              wrap.className = 'mas-mem-v3-injected';
              wrap.innerHTML = extra;
              if (pinnedSec && pinnedSec.parentNode === modalRoot) modalRoot.insertBefore(wrap, pinnedSec);
              else modalRoot.appendChild(wrap);
            }).catch(function() {});
          }, 30);
          return ret;
        });
      };
      wrappedOpenMem._atcV3Wrapped = true;
      window.masOpenMemoryModal = wrappedOpenMem;
    }
  }

  document.addEventListener('click', function(e) {
    var archBtn = e.target && e.target.closest && e.target.closest('[data-mas="open-archive-doc"]');
    if (archBtn) {
      e.preventDefault();
      e.stopPropagation();
      openArchiveDocModal(
        archBtn.getAttribute('data-room-id') || activeRoomId(),
        archBtn.getAttribute('data-archive-id') || '',
        archBtn.getAttribute('data-start-line') || 1,
        archBtn.getAttribute('data-end-line') || 400
      );
      return;
    }
    var inlAct = e.target && e.target.closest && e.target.closest('[data-mas-inline]');
    if (inlAct) {
      var iAct = inlAct.getAttribute('data-mas-inline');
      var iRid = inlAct.getAttribute('data-room-id') || activeRoomId();
      if (iAct === 'details') { toggleProgressPopover(iRid); return; }
      if (iAct === 'cancel') { cancelCompaction(iRid); return; }
      if (iAct === 'dismiss') { hideInlineProgressBar(); return; }
    }
    var popAct = e.target && e.target.closest && e.target.closest('[data-mas-pop]');
    if (popAct) {
      var act = popAct.getAttribute('data-mas-pop');
      var pRid = popAct.getAttribute('data-room-id') || activePopRoom || activeRoomId();
      if (act === 'close') { closeProgressPopover(); return; }
      if (act === 'cancel') { cancelCompaction(pRid); return; }
      if (act === 'retry') {
        closeProgressPopover();
        var prm = lastCompParams[pRid];
        if (prm) startQuickCompaction(prm.run, prm.roomId, prm.requestFn, prm.compCfgFn, prm.onDone, prm.onFail, prm.ctxStats);
        return;
      }
    }
    if (activePopRoom) {
      var popEl = document.getElementById('mas-cmp-popover');
      var ctxGrp = document.getElementById('mas-ctx-group');
      if (popEl && !popEl.contains(e.target) && (!ctxGrp || !ctxGrp.contains(e.target))) {
        closeProgressPopover();
      }
    }
    var memCmpBtn = e.target && e.target.closest && (e.target.closest('[data-mas="compress-memory"]') || e.target.closest('#mas-mem-compress-btn'));
    if (memCmpBtn) {
      startProgressPolling(activeRoomId());
    }
  }, true);

  document.addEventListener('keydown', function(e) {
    if (e.key === 'Escape' && activePopRoom) {
      closeProgressPopover();
      return;
    }
    if ((e.key === 'Enter' || e.key === ' ') && e.target && e.target.id === 'mas-ctx-meter') {
      e.preventDefault();
      e.target.click();
    }
  });

  Promise.resolve().then(installCollabCompactionHooks);
  setTimeout(installCollabCompactionHooks, 0);
  if (document.readyState !== 'loading') {
    setTimeout(function() {
      installCollabCompactionHooks();
      syncAllActiveJobs();
    }, 0);
  } else {
    window.addEventListener('DOMContentLoaded', function() {
      installCollabCompactionHooks();
      syncAllActiveJobs();
    });
  }

  window.MasCompaction = {
    isBudgetExhausted: isBudgetExhausted,
    isCompacting: isCompacting,
    tokenSummaryHtml: tokenSummaryHtml,
    roomFieldsHtml: roomFieldsHtml,
    readRoomFields: readRoomFields,
    syncFailedBar: syncFailedBar,
    inspectorBtnHtml: inspectorBtnHtml,
    memoryCardBadgeHtml: memoryCardBadgeHtml,
    memoryModalExtraHtml: memoryModalExtraHtml,
    openCompactModal: openCompactModal,
    compactAndResumeDirect: compactAndResumeDirect,
    startQuickCompaction: startQuickCompaction,
    handleMeterClick: handleMeterClick,
    startBackgroundMemoryDistill: startBackgroundMemoryDistill,
    cancelCompaction: cancelCompaction,
    syncTopMeterForRoom: syncTopMeterForRoom,
    syncRoomListBadge: syncRoomListBadge,
    hydrateProgress: hydrateProgress,
    hydrateActiveJobs: hydrateActiveJobs,
    syncAllActiveJobs: syncAllActiveJobs,
    onProgressEvent: onProgressEvent,
    openArchiveDocModal: openArchiveDocModal,
    startProgressPolling: startProgressPolling
  };
})();
