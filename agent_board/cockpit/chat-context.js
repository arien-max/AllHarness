// Chat context/source workflows split from chat-console.js; concatenated after it by page.py.
function cgCopySourceContext(sourceKey, triggerBtn) {
  if (!sourceKey) return;
  var formatAndCopy = function(data) {
    var src = data.source || {};
    var msgs = data.messages || [];
    var head = ['# ' + (src.title || sourceKey), src.harness ? ('Client: ' + src.harness) : '', src.cwd ? ('CWD: ' + src.cwd) : ''].filter(Boolean).join('\n');
    var body = msgs.map(function(m) {
      return '### ' + String(m.role || 'assistant').toUpperCase() + (m.at ? ' (' + m.at + ')' : '') + '\n' + (m.content || '');
    }).join('\n\n');
    var full = [head, body].filter(Boolean).join('\n\n');
    if (!full.trim()) {
      logOp(acpText('该会话上下文为空', 'Session context is empty'), true);
      return;
    }
    copyText(full, acpText('会话上下文', 'Session context'));
    cgFlashCopied(triggerBtn);
  };
  var cached = cgState.sourceDetailCache[sourceKey];
  if (cached && cached.ok) {
    formatAndCopy(cached);
    return;
  }
  fetchJson('/_board/api/chat/source-detail?sourceKey=' + encodeURIComponent(sourceKey) + '&limit=250', {headers: headers()}, 15000).then(function(res) {
    if (!res.ok || !res.body || !res.body.ok) {
      logOp((res.body && res.body.error) || res.error || acpText('读取上下文失败', 'Failed to load context'), true);
      return;
    }
    cgState.sourceDetailCache[sourceKey] = {
      ok: true,
      source: res.body.source || {},
      messages: res.body.messages || [],
      messageCount: res.body.messageCount,
      includedMessageCount: res.body.includedMessageCount,
      truncated: !!res.body.truncated,
      warnings: res.body.warnings || []
    };
    formatAndCopy(cgState.sourceDetailCache[sourceKey]);
  }).catch(function(err) {
    logOp((err && err.message) || acpText('复制上下文失败', 'Failed to copy context'), true);
  });
}

function cgFetchSources(opts) {
  var query = new URLSearchParams();
  query.set('limit', opts.limit || cgState.sourcePageSize || 20);
  if (opts.offset) query.set('offset', opts.offset);
  if (opts.taskId) query.set('taskId', opts.taskId);
  if (opts.matchOnly) query.set('matchOnly', '1');
  if (opts.projectOnly) query.set('projectOnly', '1');
  if (opts.project) query.set('project', opts.project);
  if (opts.client) query.set('client', opts.client);
  if (opts.search) query.set('q', opts.search);
  if (opts.refresh) query.set('refresh', '1');
  return fetchJson('/_board/api/chat/sources?' + query.toString(), {headers:headers()}, 12000);
}

function cgRefreshSources(force, silent) {
  if (!cgState.mounted) return;
  clearTimeout(cgState.sourceTimer);
  var request = ++cgState.sourceRequest;
  if (!silent) {
    cgState.sourcesLoading = true;
    cgState.sourceError = '';
    cgRenderSources();
  }
  var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
  cgFetchSources({taskId: cgState.taskId, project: gp, projectOnly: gp ? true : cgState.sourceProjectOnly, matchOnly: !!cgState.taskId && cgState.sourceMatchesOnly,
    client: cgState.sourceClient, search: cgState.sourceSearch, refresh: force,
    limit: cgState.sourcePageSize, offset: (cgState.sourcePage - 1) * cgState.sourcePageSize}).then(function(res) {
    if (request !== cgState.sourceRequest) return;
    cgState.sourcesLoading = false;
    if (res.ok && res.body && res.body.ok) {
      cgState.sources = res.body.items || [];
      cgState.sourceTotal = num(res.body.total != null ? res.body.total : cgState.sources.length);
      cgState.sourceClients = Object.keys(res.body.clientCounts || {});
      cgState.sourceError = '';
    } else if (!silent) {
      cgState.sources = [];
      cgState.sourceTotal = 0;
      cgState.sourceError = (res.body && res.body.error) || res.error || acpText('暂时无法读取本机会话', 'Local conversations could not be loaded');
    }
    cgRenderSources();
    if (cgState.mounted) {
      cgState.sourceTimer = setTimeout(function() { cgRefreshSources(false, true); }, 25000);
    }
  });
}

function cgMatchBadge(match) {
  if (!match) return '';
  var levels = {
    linked: acpText('已关联', 'Linked'),
    likely: acpText('很可能相关', 'Likely match'),
    possible: acpText('可能相关', 'Possible match')
  };
  var reasons = {
    'linked-task': acpText('已绑定任务', 'Bound to the task'),
    'task-reference': acpText('提及任务编号', 'References the task ID'),
    title: acpText('标题或需求关键词', 'Title or request keywords'),
    scope: acpText('文件范围重合', 'File scope overlap'),
    worktree: acpText('工作区匹配', 'Matching worktree'),
    'same-harness-window': acpText('同客户端活跃窗口', 'Same client active window'),
    project: acpText('同项目', 'Same project')
  };
  var explanation = (match.reasons || []).map(function(r) { return reasons[r] || r; }).join(' · ');
  return '<span class="chip ' + (match.level === 'linked' ? 'green' : 'blue') + '" title="' + esc(explanation) + '">' + esc(levels[match.level] || '') + '</span>';
}

function cgCompressedBlockHtml(s) {
  var c = s && s.compressed;
  if (!c || !c.compressedText) return '';
  var kindLabel = c.mode === 'full' ? acpText('全文压缩', 'Full') : acpText('交接压缩', 'Handoff');
  var ratio = c.rawChars ? Math.max(0, Math.round((1 - (c.compressedChars || 0) / c.rawChars) * 100)) : 0;
  var meta = kindLabel + (c.model ? (' · ' + c.model) : '') + (c.rawChars ? (' · ' + c.rawChars + '→' + c.compressedChars + '字 (-' + ratio + '%)') : '');
  return '<div class="cg-src-comp" style="margin-top:6px;padding:7px 9px;border-radius:8px;border:1px solid var(--accent-line, rgba(99,102,241,.28));background:var(--accent-soft, rgba(99,102,241,.07));font-size:11.5px">' +
    '<div style="display:flex;align-items:center;justify-content:space-between;gap:6px;margin-bottom:4px">' +
      '<span class="chip green" style="font-size:10.5px">' + esc(acpText('已绑定压缩', 'Compressed')) + ' · ' + esc(meta) + '</span>' +
      '<span style="display:flex;gap:4px">' +
        '<button type="button" class="btn sm" data-cg-copy-comp="' + esc(s.key) + '">' + esc(acpText('复制压缩', 'Copy')) + '</button>' +
        '<button type="button" class="btn sm" data-cg-view-comp="' + esc(s.key) + '">' + esc(acpText('展开', 'View')) + '</button>' +
      '</span>' +
    '</div>' +
    '<div class="dim" style="white-space:nowrap;overflow:hidden;text-overflow:ellipsis">' + esc(c.preview || c.compressedText.slice(0, 160)) + '</div>' +
  '</div>';
}

function cgSourceCard(s, actions, attached) {
  var time = String(s.updatedAt || '');
  var family = clientFamilyOf(s.clientFamily || s.harness);
  var location = s.taskId ? '#' + s.taskId : (s.cwd || '');
  return '<article class="cg-src-card' + (attached ? ' attached' : '') + '">' +
    '<div class="cg-src-top"><span class="event-actor">' + clientFamilyBadge(family) + cgMatchBadge(s.taskMatch) + '</span><time class="mono dim" title="' + esc(time) + '">' + esc(time.slice(5, 16)) + '</time></div>' +
    '<div class="cg-src-title">' + esc(s.title || s.sourceId) + '</div>' +
    (s.preview ? '<div class="cg-src-prev">' + esc(s.preview) + '</div>' : '') +
    '<div class="cg-src-meta"><span title="' + esc(location) + '">' + esc(location || (s.origin === 'gateway' ? acpText('网关会话', 'Gateway') : acpText('本机会话', 'Local'))) + '</span>' +
    '<span>' + esc(s.messageCount ? acpText(s.messageCount + ' 条消息', s.messageCount + ' messages') : '') + '</span></div>' +
    cgCompressedBlockHtml(s) +
    '<div class="cg-src-acts">' + actions + '</div></article>';
}

function cgSourcePreviewButton(key, attr, compact) {
  var label = compact ? acpText('预览', 'Preview') : acpText('预览上下文', 'Preview');
  return '<button type="button" class="btn sm" ' + (attr || 'data-cg-preview-src') + '="' + esc(key) + '" title="' + esc(acpText('预览上下文', 'Preview context')) + '">' + esc(label) + '</button>';
}

function cgSourceFiltersCollapsed() {
  if (typeof cgState.sourceFiltersCollapsed !== 'boolean') {
    try {
      var v = localStorage.getItem('allharness.cockpit.srcFilterCollapsed');
      cgState.sourceFiltersCollapsed = (v === null ? true : v === '1');
    } catch (e) {
      cgState.sourceFiltersCollapsed = true;
    }
  }
  return cgState.sourceFiltersCollapsed;
}

function cgSetSourceFiltersCollapsed(val) {
  cgState.sourceFiltersCollapsed = !!val;
  try { localStorage.setItem('allharness.cockpit.srcFilterCollapsed', cgState.sourceFiltersCollapsed ? '1' : '0'); } catch (e) {}
  cgSyncSourceFilterFold();
}

function cgSyncSourceFilterFold() {
  var collapsed = cgSourceFiltersCollapsed();
  var wrap = $('cg-src-filters-wrap');
  var tb = $('cg-src-toolbar');
  var btn = $('cg-src-filter-toggle');
  var badge = $('cg-src-filter-badge');
  var clearBtn = $('cg-src-filter-clear');
  if (wrap) wrap.hidden = collapsed;
  if (tb) tb.classList.toggle('filters-open', !collapsed);
  if (btn) btn.setAttribute('aria-expanded', String(!collapsed));
  var activeCount = (cgState.sourceClient ? 1 : 0) + (cgState.sourceProjectOnly ? 1 : 0) + (cgState.taskId && cgState.sourceMatchesOnly ? 1 : 0);
  if (btn) btn.classList.toggle('has-active', activeCount > 0);
  if (badge) {
    badge.hidden = activeCount === 0;
    badge.textContent = activeCount > 0 ? String(activeCount) : '';
  }
  if (clearBtn) clearBtn.hidden = activeCount === 0;
}

function cgRenderSources() {
  if (typeof ciRenderIndexBar === 'function') ciRenderIndexBar();
  cgSyncSourceFilterFold();
  var list = $('cg-src-list');
  if (!list) return;
  renderClientFilters($('cg-source-clients'), cgState.sourceClients, cgState.sourceClient);
  $('cg-src-match-label').hidden = !cgState.taskId;
  $('cg-src-match').checked = !!cgState.taskId && cgState.sourceMatchesOnly;
  list.setAttribute('aria-busy', String(cgState.sourcesLoading));
  cgRenderPager($('cg-src-pager'), cgState.sourcePage, cgState.sourcePageSize, cgState.sourceTotal, 'data-cg-src-page');
  if (cgState.sourcesLoading || cgState.sourceError || !cgState.sources.length) {
    var message = cgState.sourcesLoading ? acpText('正在扫描各客户端任务…', 'Scanning client tasks…') :
      cgState.sourceError || acpText('没有符合条件的任务，可清除筛选或重新扫描。', 'No matching client tasks. Clear filters or rescan.');
    list.innerHTML = '<div class="empty" role="status">' + esc(message) + '</div>';
    return;
  }
  var attachedKeys = new Set(cgState.attachments.map(function(a) { return a.key; }));
  list.innerHTML = cgState.sources.map(function(s) {
    var attached = attachedKeys.has(s.key);
    var hasCompressed = !!(s.compressed && s.compressed.compressedText);
    var label = attached ? acpText('已加入', 'Attached') : acpText('加入交接', 'Attach');
    var attachTitle = attached ? acpText('已添加到交接，点击移除', 'Attached, click to remove') : acpText('添加到交接上下文', 'Attach to handoff');
    return cgSourceCard(s,
      '<button type="button" class="btn sm" data-ci-full-src="' + esc(s.key) + '" title="' + esc(acpText('直读全量上下文并支持极速/AI压缩交接', 'Read full context & compress/handoff')) + '">' + esc(acpText('全量', 'Full')) + '</button>' +
      '<button type="button" class="btn sm" data-cg-copy-src="' + esc(s.key) + '" title="' + esc(acpText('复制该会话原始上下文', 'Copy raw session context')) + '">' + cgIconSvg('copy') + '<span>' + esc(acpText('复制', 'Copy')) + '</span></button>' +
      cgSourcePreviewButton(s.key, '', true) +
      '<button type="button" class="btn sm" data-cg-compress-src="' + esc(s.key) + '" data-cg-compress-kind="full" title="' + esc(acpText('高保真全文压缩并绑定到原始上下文', 'Full context compress & bind')) + '">' + esc(acpText('压缩', 'Compress')) + '</button>' +
      (hasCompressed ? '<button type="button" class="btn sm" data-cg-compress-src="' + esc(s.key) + '" data-cg-compress-kind="handoff" title="' + esc(acpText('基于已绑定压缩内容提炼交接精华', 'Compress for handoff & bind')) + '">' + esc(acpText('精压', 'Handoff')) + '</button>' : '') +
      '<button type="button" class="btn sm ' + (attached ? 'ok' : 'primary') + '" data-cg-attach-src="' + esc(s.key) + '" aria-pressed="' + attached + '" title="' + esc(attachTitle) + '">' + esc(label) + '</button>', attached);
  }).join('');
}

function cgAttachSource(key, source) {
  var existingIdx = cgState.attachments.findIndex(function(a) { return a.key === key; });
  if (existingIdx >= 0) {
    cgState.attachments.splice(existingIdx, 1);
  } else {
    var item = source || (cgState.sources || []).find(function(s) { return s.key === key; });
    if (!item) {
      var parts = String(key || '').split(':');
      item = {key: key, sourceType: parts[0] || '', sourceId: parts.slice(1).join(':'), harness: 'cli', title: key};
    }
    cgState.attachments.push(item);
  }
  cgRenderAttachBar();
  cgRenderSources();
  var inp = $('cg-input');
  if (inp) inp.focus();
}

function cgEnsureSourceDetail(key) {
  if (!key) return;
  var cached = cgState.sourceDetailCache[key];
  if (cached && (cached.loading || cached.ok || cached.error)) return;
  cgState.sourceDetailCache[key] = {loading: true};
  fetchJson('/_board/api/chat/source-detail?sourceKey=' + encodeURIComponent(key) + '&limit=80', {headers:headers()}, 12000).then(function(res) {
    if (!res.ok || !res.body || !res.body.ok) {
      cgState.sourceDetailCache[key] = {error: (res.body && res.body.error) || res.error || acpText('读取上下文失败', 'Failed to load context')};
    } else {
      cgState.sourceDetailCache[key] = {
        ok: true,
        source: res.body.source || {},
        messages: res.body.messages || [],
        messageCount: res.body.messageCount,
        includedMessageCount: res.body.includedMessageCount,
        truncated: !!res.body.truncated,
        warnings: res.body.warnings || []
      };
    }
    cgRenderAttachBar();
  }).catch(function(err) {
    cgState.sourceDetailCache[key] = {error: (err && err.message) || acpText('读取上下文失败', 'Failed to load context')};
    cgRenderAttachBar();
  });
}

function cgToggleComposerContextBlock(key) {
  if (!key) return;
  var next = !cgState.expandedContextKeys[key];
  cgState.expandedContextKeys[key] = next;
  if (next) cgEnsureSourceDetail(key);
  cgRenderAttachBar();
}

function cgRenderComposerContextBody(key) {
  var att = (cgState.attachments || []).find(function(a) { return a.key === key; });
  if (att && att.useCompressed && att.compressedText) {
    return '<div class="cg-ctx-turn">' +
      '<div class="cg-ctx-turn-head"><span>' + esc(acpText('✦ 压缩精华上下文（将随本轮输入一起发送）', '✦ Compressed Essence (sent with your prompt)')) + '</span></div>' +
      '<div class="cg-ctx-turn-body">' + esc(att.compressedText) + '</div>' +
    '</div>';
  }
  var cached = cgState.sourceDetailCache[key];
  if (!cached || cached.loading) {
    return '<div class="dim" style="font-size:11.5px">' + esc(acpText('正在加载上下文内容…', 'Loading context…')) + '</div>';
  }
  if (cached.error) {
    return '<div class="red-text" style="font-size:11.5px">' + esc(cached.error) + '</div>';
  }
  var msgs = cached.messages || [];
  var notice = cgContextNotice(cached);
  if (!msgs.length) {
    return notice + '<div class="dim" style="font-size:11.5px">' + esc(acpText('该来源暂无可展示的文本消息。', 'No text messages available.')) + '</div>';
  }
  return notice + msgs.map(function(m) {
    var role = String(m.role || 'assistant');
    return '<div class="cg-ctx-turn' + (role === 'user' ? ' user' : '') + '">' +
      '<div class="cg-ctx-turn-head"><span>' + esc(role) + '</span><span>' + esc(m.at || '') + '</span></div>' +
      '<div class="cg-ctx-turn-body">' + esc(m.content || '') + '</div>' +
    '</div>';
  }).join('');
}

function cgRenderAttachBar() {
  var bar = $('cg-attach-bar');
  if (!bar) return;
  if (!cgState.attachments.length) {
    bar.style.display = 'none';
    bar.innerHTML = '';
    return;
  }
  bar.style.display = 'flex';
  bar.innerHTML =
    '<div class="cg-attach-bar-head">' +
      '<span class="cg-list-label">' + esc(acpText('已添加交接上下文 (' + cgState.attachments.length + ') · 点击展开核对', 'Attached Handoff Context (' + cgState.attachments.length + ') · Click to inspect')) + '</span>' +
      (cgState.attachments.length > 1 ? '<button type="button" class="cg-ctx-block-btn" id="cg-clear-ctx">' + esc(acpText('清空全部', 'Clear all')) + '</button>' : '') +
    '</div>' +
    '<div class="cg-ctx-blocks">' + cgState.attachments.map(function(a) {
      var open = !!cgState.expandedContextKeys[a.key];
      var cached = cgState.sourceDetailCache[a.key];
      var msgCount = (cached && cached.ok && cached.messageCount != null) ? cached.messageCount : a.messageCount;
      var metaLabel = a.useCompressed ? acpText('✦ 已压缩', '✦ Compressed') : (msgCount ? acpText(msgCount + ' 条', msgCount + ' msgs') : (a.cwd ? short(a.cwd, 20) : ''));
      return '<div class="cg-ctx-block' + (open ? ' open' : '') + '">' +
        '<div class="cg-ctx-block-head" data-cg-toggle-ctx-block="' + esc(a.key) + '" role="button" tabindex="0" aria-expanded="' + open + '">' +
          '<div class="cg-ctx-block-main">' +
            harnessBadgeHtml(a.harness, {compact:true}) +
            '<span class="cg-ctx-block-title" title="' + esc(a.title || a.key) + '">' + esc(a.title || a.key) + '</span>' +
            (metaLabel ? '<span class="cg-ctx-block-meta">' + esc(metaLabel) + '</span>' : '') +
          '</div>' +
          '<div class="cg-ctx-block-acts">' +
            '<button type="button" class="cg-ctx-block-btn" data-cg-copy-src="' + esc(a.key) + '">' + esc(acpText('复制', 'Copy')) + '</button>' +
            '<button type="button" class="cg-ctx-block-btn" data-cg-preview-src="' + esc(a.key) + '">' + esc(acpText('弹窗', 'Modal')) + '</button>' +
            '<button type="button" class="cg-ctx-block-btn rm" data-cg-detach-src="' + esc(a.key) + '" title="' + esc(acpText('移除', 'Remove')) + '">×</button>' +
            '<span class="cg-ctx-block-chev" aria-hidden="true">›</span>' +
          '</div>' +
        '</div>' +
        (open ? '<div class="cg-ctx-block-body">' + cgRenderComposerContextBody(a.key) + '</div>' : '') +
      '</div>';
    }).join('') + '</div>';
}

function cgRenderContextAudit() {
  var box = $('cg-ctx-audit');
  if (!box) return;
  var chat = cgState.detail;
  if (!chat) {
    box.innerHTML = '<div class="empty">' + esc(acpText('请先选择或新建一个交接会话，此处将展示当前会话的上下文来源与诊断日志。', 'Select or start a chat to inspect its context and diagnostics.')) + '</div>';
    return;
  }
  var handoffs = [];
  (chat.messages || []).forEach(function(m) {
    var mMeta = m.meta || {};
    if (mMeta.contextTransfer) {
      handoffs.push({title: acpText('任务上下文注入', 'Task Context Seed'), detail: m.content || '', key: ''});
    }
    (mMeta.handoffAttachments || []).forEach(function(a) {
      handoffs.push({title: (a.harnessLabel || a.harness || 'CLI') + ' · ' + (a.title || a.key), detail: mMeta.handoffPayload || '', key: a.key || ''});
    });
  });
  var tail = (chat.stderrTail || []).slice(-6).join('\n');
  box.innerHTML =
    '<div class="cg-ctx-box"><div class="cg-ctx-lab">' + esc(acpText('当前会话连接态', 'Session Link')) + '</div>' +
      '<div><b>' + esc(chat.harness || '') + '</b> · ' + esc(acpStatusLabel(chat)) + (chat.disconnected ? (' <span class="chip warn">' + esc(acpText('已断联', 'Disconnected')) + '</span>') : '') + '</div>' +
      '<div class="mono dim" style="font-size:11px">SID: ' + esc(chat.acpSessionId || '—') + '</div>' +
      '<div class="mono dim" style="font-size:11px">CWD: ' + esc(chat.cwd || '—') + '</div>' +
      (chat.lastError ? '<div class="red-text" style="font-size:11.5px">' + esc(chat.lastError) + '</div>' : '') +
      '<div style="display:flex;gap:6px;margin-top:4px;flex-wrap:wrap"><button type="button" class="btn sm" data-cg-preview-src="board_chat:' + chat.id + '">' + esc(acpText('查看当前对话', 'View transcript')) + '</button>' +
      '<button type="button" class="btn sm" data-cg-copy-chat>' + cgIconSvg('copy') + '<span>' + esc(acpText('复制当前对话', 'Copy chat')) + '</span></button>' +
      ((chat.status === 'error' || chat.disconnected) ? '<button type="button" class="btn sm primary" data-cg-reconnect>' + esc(acpText('重连', 'Reconnect')) + '</button>' : '') + '</div>' +
    '</div>' +
    '<div class="cg-ctx-box"><div class="cg-ctx-lab">' + esc(acpText('已引入的交接上下文 (' + handoffs.length + ')', 'Injected Handoff Contexts (' + handoffs.length + ')')) + '</div>' +
      (handoffs.length ? handoffs.map(function(h, hIdx) {
        var copyAct = h.key
          ? '<button type="button" class="btn sm" data-cg-copy-src="' + esc(h.key) + '">' + cgIconSvg('copy') + '<span>' + esc(acpText('复制', 'Copy')) + '</span></button>'
          : (h.detail ? '<button type="button" class="btn sm" data-cg-copy-handoff-text="' + hIdx + '">' + cgIconSvg('copy') + '<span>' + esc(acpText('复制', 'Copy')) + '</span></button>' : '');
        return '<div style="padding:6px 8px;border-radius:7px;border:1px solid var(--line);background:var(--surface-2);display:flex;justify-content:space-between;align-items:center;gap:6px">' +
          '<span style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' + esc(h.title) + '</span>' +
          '<div style="display:flex;gap:4px;flex:none">' + copyAct + (h.key ? '<button type="button" class="btn sm" data-cg-preview-src="' + esc(h.key) + '">' + esc(acpText('查看', 'View')) + '</button>' : '') + '</div>' +
        '</div>';
      }).join('') : '<div class="dim" style="font-size:11.5px">' + esc(acpText('尚未引入外部会话。可在「客户端会话池」点 + 引入交接。', 'No handoff contexts attached yet.')) + '</div>') +
    '</div>' +
    (tail ? '<div class="cg-ctx-box"><div class="cg-ctx-lab">' + esc(acpText('客户端最近日志', 'Client Stderr Tail')) + '</div><pre class="term" style="max-height:140px;margin:0">' + esc(tail) + '</pre></div>' : '');
}

function cgContextCoverage(included, total, truncated) {
  if (included == null && total == null) return '';
  var shown = num(included);
  var count = total == null ? shown : num(total);
  return acpText(shown + ' / ' + count + ' 条消息', shown + ' / ' + count + ' messages') +
    (truncated ? ' · ' + acpText('有截断', 'Truncated') : '');
}

function cgContextNotice(body) {
  var coverage = cgContextCoverage(body.includedMessageCount, body.messageCount, body.truncated);
  var warnings = Array.isArray(body.warnings) ? body.warnings : [];
  return (coverage || warnings.length)
    ? '<p class="cg-context-coverage' + (body.truncated || warnings.length ? ' warn' : '') + '">' + esc([coverage].concat(warnings).filter(Boolean).join(' · ')) + '</p>'
    : '';
}

function cgOpenSourcePreviewModal(sourceKey, returnToParent, taskId) {
  if (!sourceKey) return;
  acpEnsureStyles();
  var root = acpModalRoot();
  if (!root) return;
  if (!returnToParent && typeof uiModalClear === 'function') uiModalClear();
  var previous = returnToParent ? Array.from(root.children) : null;
  var focus = document.activeElement;
  cgState.previewReturn = previous ? function() {
    root.replaceChildren.apply(root, previous);
    cgState.previewReturn = null;
    cgState.previewSource = null;
    if (focus && root.contains(focus)) focus.focus();
  } : null;
  var closeAttr = previous ? 'data-cg-back-preview' : 'data-acp-close';
  var closeButton = '<button type="button" class="btn sm" ' + closeAttr + '>' + esc(previous ? acpText('返回交接', 'Back to handoff') : acpText('关闭', 'Close')) + '</button>';
  root.classList.add('open');
  root.innerHTML = '<div class="acp-clickshield" ' + closeAttr + '></div><div class="acp-shell" role="dialog" aria-modal="true"><div class="acp-head">' + esc(acpText('正在读取会话上下文…', 'Loading conversation context…')) + closeButton + '</div></div>';
  var loading = root.lastElementChild;
  fetchJson('/_board/api/chat/source-detail?sourceKey=' + encodeURIComponent(sourceKey) + '&limit=250', {headers:headers()}, 15000).then(function(res) {
    if (!root.contains(loading)) return;
    if (!res.ok || !res.body || !res.body.ok) {
      loading.innerHTML = '<div class="acp-head"><span role="alert">' + esc((res.body && res.body.error) || res.error || acpText('读取会话上下文失败', 'Failed to load context')) + '</span>' + closeButton + '</div>';
      return;
    }
    var src = res.body.source || {};
    var msgs = res.body.messages || [];
    cgState.previewSource = src;
    var rowsHtml = msgs.length ? msgs.map(function(m) {
      return '<article class="cg-preview-message' + (m.role === 'user' ? ' user' : '') + '"><div class="mono dim">' +
        esc(String(m.role || 'assistant').toUpperCase() + (m.at ? ' · ' + m.at : '')) + '</div><div class="cg-preview-text">' + esc(m.content || '') + '</div></article>';
    }).join('') : '<div class="empty">' + esc(acpText('该会话暂无可展示的文本轮次。', 'No text turns in this session yet.')) + '</div>';
    var copyCtxBtn = '<button type="button" class="btn sm" data-cg-copy-src="' + esc(sourceKey) + '">' + cgIconSvg('copy') + '<span>' + esc(acpText('复制上下文', 'Copy context')) + '</span></button>';
    var attach = previous ? '' : '<button type="button" class="btn sm primary" data-cg-attach-modal="' + esc(sourceKey) + '" data-cg-attach-task="' + num(taskId) + '">' + esc(acpText('添加到交接', 'Attach to handoff')) + '</button>';
    loading.innerHTML = '<div class="acp-head"><div><div class="acp-title">' + esc(src.title || sourceKey) +
      '</div><div class="acp-sub">' + clientFamilyBadge(clientFamilyOf(src.clientFamily || src.harness)) + '<span>' + esc(src.cwd || '') + '</span></div></div>' +
      '<div class="acp-actions">' + copyCtxBtn + attach + closeButton + '</div></div>' +
      '<div class="acp-body"><div class="acp-thread">' + cgContextNotice(res.body) + rowsHtml + '</div></div>';
  });
}

function cgRelatedSources(chats, pool) {
  var recent = new Map();
  chats.forEach(function(c) {
    var key = 'board_chat:' + c.id;
    recent.set(key, Object.assign({}, c, {key: key, sourceType: 'board_chat', sourceId: String(c.id), origin: 'gateway',
      taskMatch: {level: 'linked', reasons: ['linked-task']}}));
  });
  pool.forEach(function(item) {
    if (item.taskMatch) recent.set(item.key, Object.assign({}, recent.get(item.key), item));
  });
  var list = Array.from(recent.values()).sort(cgRecentFirst);
  list.sort(function(a, b) {
    var ha = num(a.messageCount) > 0 ? 1 : 0;
    var hb = num(b.messageCount) > 0 ? 1 : 0;
    if (ha !== hb) return hb - ha;
    return 0;
  });
  return list;
}

function cgOpenTaskContextModal(taskId, opts) {
  opts = opts || {};
  taskId = num(taskId || state.selectedTaskId);
  if (!taskId) return;
  acpEnsureStyles();
  var root = acpModalRoot();
  if (!root) return;
  if (!opts.preserveNav && typeof uiModalClear === 'function') uiModalClear();
  root.classList.add('open');
  root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell cg-context-shell" role="dialog" aria-modal="true"><div class="acp-loading">' + esc(acpText('正在读取任务上下文与关联对话…', 'Loading task context & conversations…')) + '</div></div>';
  var loading = root.lastElementChild;
  Promise.all([
    fetchJson('/_board/api/chat/source-detail?sourceKey=' + encodeURIComponent('board_task:' + taskId) + '&limit=250', {headers:headers()}, 10000),
    riFetchTaskDetail(taskId),
    cgFetchSources({taskId: taskId, matchOnly: true, limit: 24})
  ]).then(function(rs) {
    if (!root.contains(loading)) return;
    var srcRes = rs[0] || {}, detail = rs[1] || {}, poolRes = rs[2] || {};
    var task = detail.task || {};
    var chats = detail.chats || [];
    var src = (srcRes.body && srcRes.body.source) || {};
    var msgs = (srcRes.body && srcRes.body.messages) || [];
    var contextError = srcRes.ok ? '' : ((srcRes.body || {}).error || srcRes.error || acpText('无法读取任务上下文', 'Task context could not be loaded'));
    var candidates = cgRelatedSources(chats, (poolRes.body && poolRes.body.items) || []);
    var linkedChatCount = candidates.filter(function(c) { return c.origin === 'gateway' && c.taskId === taskId; }).length;
    var localCandidateCount = candidates.length - linkedChatCount;
    var taskHarness = task.activeHarness || (task.client && task.client.harness) || '';
    function renderMsgs(q) {
      var ql = (q || '').trim().toLowerCase();
      var list = ql ? msgs.filter(function(m) { return (m.content || '').toLowerCase().indexOf(ql) >= 0; }) : msgs;
      if (!list.length) return '<div class="empty">' + esc(contextError || acpText('没有匹配的上下文内容。', 'No matching context entries.')) + '</div>';
      return list.map(function(m) {
        var isU = m.role === 'user';
        var bg = isU ? 'var(--accent-soft)' : 'var(--glass-card-bg, var(--surface-2))';
        return '<div class="cg-context-message' + (isU ? ' user' : '') + '">' +
          '<div class="cg-context-meta">' + esc(String(m.role || 'system').toUpperCase() + (m.kind ? (' · ' + m.kind) : '') + (m.at ? (' · ' + m.at) : '')) + '</div>' +
          '<div class="cg-context-text">' + esc(m.content || '') + '</div>' +
        '</div>';
      }).join('');
    }
    var relChatsHtml = candidates.map(function(c) {
      var gateway = c.origin === 'gateway' && c.taskId === taskId && c.status !== 'closed';
      var action = gateway
        ? '<button type="button" class="btn sm primary" data-cg-open-chat="' + esc(c.sourceId) + '" data-cg-open-harness="' + esc(c.harness) + '" data-cg-open-task="' + taskId + '">' + esc(acpText('继续此对话', 'Continue this chat')) + '</button>'
        : '<button type="button" class="btn sm primary" data-cg-attach-modal="' + esc(c.key) + '" data-cg-attach-task="' + taskId + '" data-cg-attach-title="' + esc(c.title || c.key) + '" data-cg-attach-harness="' + esc(c.harness) + '">' + esc(acpText('添加到交接', 'Attach to handoff')) + '</button>';
      return cgSourceCard(c, cgSourcePreviewButton(c.key, 'data-cg-task-preview') + action, false);
    }).join('');
    root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell cg-context-shell" role="dialog" aria-modal="true">' +
      '<div class="acp-head"><div><div class="acp-title">#' + taskId + ' ' + esc(task.title || src.title || '') + '</div><div class="acp-sub">' + harnessBadgeHtml(taskHarness || 'board', {compact:true}) + '<span class="chip">' + esc(task.status || '') + '</span><span>' + esc(acpText('负责人：', 'Owner: ') + (task.agent || '?')) + '</span></div></div>' +
      '<div class="acp-actions">' + (typeof uiModalBackHtml === 'function' ? uiModalBackHtml() : '') + '<button type="button" class="btn sm" id="cg-ctx-copy-all">' + esc(acpText('复制交接包', 'Copy handoff')) + '</button><button type="button" class="btn sm" data-cg-assign-task="' + taskId + '">' + esc(acpText('指派并交接', 'Assign & Handoff')) + '</button><button type="button" class="btn sm primary" data-cg-handoff-task="' + taskId + '">' + esc(acpText('转入 AI 对话交接 →', 'Open AI Handoff →')) + '</button><button type="button" class="btn sm" data-acp-close>' + esc(acpText('关闭', 'Close')) + '</button></div></div>' +
      '<div class="cg-context-toolbar">' +
        '<div class="cg-context-tabs"><button type="button" class="btn sm primary" data-cg-ctx-tab="full">' + esc(acpText('任务上下文 (' + msgs.length + ')', 'Task context (' + msgs.length + ')')) + '</button><button type="button" class="btn sm" data-cg-ctx-tab="chats">' + esc(acpText('会话 (' + linkedChatCount + ' 关联 / ' + localCandidateCount + ' 候选)', 'Conversations (' + linkedChatCount + ' linked / ' + localCandidateCount + ' candidates)')) + '</button></div>' +
        '<input id="cg-ctx-search" class="cg-context-search" placeholder="' + esc(acpText('检索上下文关键词…', 'Search context…')) + '">' +
      '</div>' +
      '<div class="acp-body"><div class="acp-thread" id="cg-ctx-tab-full">' + cgContextNotice(srcRes.body || {}) + renderMsgs('') + '</div><div class="acp-thread" id="cg-ctx-tab-chats" style="display:none;gap:9px">' + (relChatsHtml || '<div class="empty">' + esc(acpText('暂无关联客户端会话。', 'No related client sessions.')) + '</div>') + '</div></div>' +
    '</div>';
    var copyBtn = $('cg-ctx-copy-all');
    if (copyBtn) copyBtn.onclick = function() {
      copyBtn.disabled = true;
      acpPost('chat/context', {
        taskId: taskId,
        harness: state.targetHarness || taskHarness || '',
        context: {source: 'auto', instruction: '', budget: 64000}
      }, 15000).then(function(res) {
        copyBtn.disabled = false;
        if (res.ok && res.body && res.body.ok && res.body.seed) {
          copyText(res.body.seed, acpText('任务 #' + taskId + ' 交接包', 'Task #' + taskId + ' handoff package'));
        } else {
          throw new Error((res.body && res.body.error) || res.error || acpText('交接包生成失败', 'Failed to build handoff package'));
        }
      }).catch(function(err) {
        copyBtn.disabled = false;
        logOp(acpText('复制交接包失败：', 'Failed to copy handoff package: ') + ((err && err.message) || err), true);
      });
    };
    var searchInp = $('cg-ctx-search');
    if (searchInp) searchInp.oninput = function() { var el = $('cg-ctx-tab-full'); if (el) el.innerHTML = cgContextNotice(srcRes.body || {}) + renderMsgs(searchInp.value); };
    root.querySelectorAll('[data-cg-ctx-tab]').forEach(function(btn) {
      btn.onclick = function() {
        var tab = btn.getAttribute('data-cg-ctx-tab');
        root.querySelectorAll('[data-cg-ctx-tab]').forEach(function(b) { b.classList.toggle('primary', b === btn); });
        if ($('cg-ctx-tab-full')) $('cg-ctx-tab-full').style.display = tab === 'full' ? '' : 'none';
        if ($('cg-ctx-tab-chats')) $('cg-ctx-tab-chats').style.display = tab === 'chats' ? 'flex' : 'none';
      };
    });
  }).catch(function(err) {
    if (root.contains(loading)) acpRenderFatal((err && err.message) || acpText('读取任务上下文失败', 'Failed to load task context'));
  });
}

function cgOpenAssignHandoffModal(taskId, opts) {
  opts = opts || {};
  taskId = num(taskId || state.selectedTaskId);
  if (!taskId) return;
  acpEnsureStyles();
  var root = acpModalRoot();
  if (!root) return;
  if (!opts.preserveNav && typeof uiModalClear === 'function') uiModalClear();
  root.classList.add('open');
  root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell cg-assign-shell" role="dialog" aria-modal="true"><div class="acp-loading">' + esc(acpText('正在准备统一指派与 AI 对话交接…', 'Preparing unified assign & AI handoff…')) + '</div></div>';
  var loading = root.lastElementChild;
  Promise.all([
    riFetchTaskDetail(taskId),
    cgFetchSources({taskId: taskId, matchOnly: true, limit: 16})
  ]).then(function(rs) {
    if (!root.contains(loading)) return;
    var detail = rs[0] || {}, poolRes = rs[1] || {};
    var task = detail.task || {};
    var chats = detail.chats || [];
    var extraSources = cgRelatedSources(chats, (poolRes.body && poolRes.body.items) || []);
    var availClis = cgChatHarnesses().filter(function(h) { return h.available; });
    if (!availClis.length) availClis = cgChatHarnesses();
    var defaultCli = (state.targetHarness && availClis.some(function(h) { return h.id === state.targetHarness; })) ? state.targetHarness : (availClis[0] || {}).id || '';
    var taskSource = cgTaskSource(taskId, task);
    function assigneeFor(harness) {
      var board = state.board || {};
      var ownerHarness = task.activeHarness || (task.client || {}).harness || actorHarness(task.agent);
      if (task.agent && canonicalHarnessId(ownerHarness) === harness) return task.agent;
      var directory = (board.agents || []).concat(board.directory || []);
      var registered = directory.find(function(a) { return a.name && canonicalHarnessId(a.harness) === harness; });
      return registered ? registered.name : harness;
    }
    var cliOpts = availClis.map(function(h) {
      var tag = h.supportsAcp ? 'ACP' : 'CLI';
      return '<option value="' + esc(h.id) + '"' + (h.id === defaultCli ? ' selected' : '') + '>' + esc((h.label || h.id) + ' [' + tag + ']') + '</option>';
    }).join('');
    var autoPicked = 0;
    var extraHtml = extraSources.map(function(source, idx) {
      var msgCnt = num(source.messageCount);
      var mLevel = (source.taskMatch && source.taskMatch.level) || '';
      var shouldAuto = msgCnt > 0 && autoPicked < 2 && (mLevel === 'linked' || mLevel === 'likely');
      if (shouldAuto) autoPicked++;
      var metaNote = (source.model ? esc(source.model) + ' · ' : '') + (msgCnt > 0 ? (msgCnt + ' msg') : esc(acpText('空会话 0 msg', 'empty 0 msg')));
      return '<div class="cg-assign-source"><label class="cg-assign-choice">' +
        '<input type="checkbox" data-assign-src-idx="' + idx + '"' + (shouldAuto ? ' checked' : '') + '>' + clientFamilyBadge(clientFamilyOf(source.clientFamily || source.harness)) +
        '<span title="' + esc(source.title || source.key) + '">' + esc(source.title || source.key) + '</span>' + cgMatchBadge(source.taskMatch) +
        '<span class="chip" style="margin-left:auto">' + metaNote + '</span></label>' +
        cgSourcePreviewButton(source.key, 'data-cg-assign-preview') + '</div>';
    }).join('');
    var defaultIntent = acpText('请接手任务 #' + taskId + '《' + (task.title || '') + '》：先核对已附带的上下文与工作区改动，保留已完成部分，继续完成剩余需求并运行验证。', 'Take over task #' + taskId + ' "' + (task.title || '') + '": review the attached context and workspace diff, keep completed work, finish the remaining items and verify.');
    root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell cg-assign-shell" role="dialog" aria-modal="true" aria-labelledby="cg-assign-heading">' +
      '<div class="acp-head"><div><div class="acp-title" id="cg-assign-heading">' + esc(acpText('交接任务 #' + taskId, 'Hand off task #' + taskId)) +
      '</div><div class="acp-sub"><span>' + esc(task.title || '') + '</span></div></div><div class="acp-actions">' + (typeof uiModalBackHtml === 'function' ? uiModalBackHtml() : '') + '<button type="button" class="btn sm" data-acp-close>' + esc(acpText('关闭', 'Close')) + '</button></div></div>' +
      '<div class="acp-body"><div class="cg-assign-content">' +
        '<section class="cg-assign-card"><h3>' + esc(acpText('目标与执行方式', 'Destination & execution')) + '</h3><div class="cg-assign-grid">' +
          '<div class="field"><label for="cg-assign-cli">' + esc(acpText('目标客户端', 'Destination client')) + '</label><select id="cg-assign-cli">' + cliOpts + '</select></div>' +
          '<div class="field"><label for="cg-assign-target">' + esc(acpText('任务板负责人', 'Board assignee')) + '</label><input id="cg-assign-target" value="' + esc(assigneeFor(defaultCli)) + '"></div>' +
        '</div>' +
        (task.worktree ? '<div class="cg-assign-worktree mono dim" title="' + esc(task.worktree) + '">' + esc(acpText('工作区 ' + task.worktree, 'Workspace ' + task.worktree)) + '</div>' : '') +
        '</section>' +
        '<section class="cg-assign-card" aria-labelledby="cg-assign-sources"><h3 id="cg-assign-sources">' + esc(acpText('随附上下文', 'Context to include')) + '</h3>' +
          '<div class="cg-assign-sources"><div class="cg-assign-source cg-assign-task-source"><label class="cg-assign-choice"><input type="checkbox" id="cg-assign-inc-task" checked><span>' + esc(acpText('任务记录、协作留言和运行证据', 'Task record, collaboration notes, and run evidence')) + '</span></label>' +
          cgSourcePreviewButton(taskSource.key, 'data-cg-assign-preview') + '</div>' + extraHtml + '</div>' +
          (!extraHtml ? '<p class="cg-assign-help">' + esc(acpText('暂无关联会话。打开交接后，仍可从会话池添加。', 'Related conversations can be added from the session pool after opening the handoff.')) + '</p>' : '') +
        '</section>' +
        '<section class="cg-assign-card"><h3>' + esc(acpText('接手后要做什么', 'What should happen next')) + '</h3><div class="field"><label class="cg-assign-note" for="cg-assign-intent">' + esc(acpText('交给下一个客户端的第一句指令', 'First instruction for the next client')) + '</label><textarea id="cg-assign-intent" rows="3">' + esc(defaultIntent) + '</textarea></div>' +
        '<div class="cg-assign-options"><label class="cg-assign-choice"><input type="checkbox" id="cg-assign-bypass"' + (cgIsBypass(cgState.permissionMode, defaultCli) ? ' checked' : '') + '> ' + esc(acpText('以 Bypass 免确认模式运行（推荐无人值守交接，不反复弹窗）', 'Run in Bypass auto-approve mode (recommended for unattended handoff)')) + '</label>' +
        '<label class="cg-assign-choice"><input type="checkbox" id="cg-assign-confirm-first"> ' + esc(acpText('要求接收方先简短复述目标/范围/阻塞再动手（防误解）', 'Require receiver to briefly confirm goal/scope/blockers before editing')) + '</label>' +
        '<label class="cg-assign-choice"><input type="checkbox" id="cg-assign-autosend"> ' + esc(acpText('打开会话后立即发送', 'Send immediately after opening the chat')) + '</label></div></section>' +
      '</div></div>' +
      '<div class="cg-assign-footer"><span id="cg-assign-status" role="status"></span><div class="acp-actions">' +
        '<button type="button" class="btn" id="cg-assign-only">' + esc(acpText('仅登记指派', 'Assign only')) + '</button>' +
        '<button type="button" class="btn primary" id="cg-assign-go"' + (defaultCli ? '' : ' disabled') + '>' + esc(acpText('指派并打开交接', 'Assign and open handoff')) + '</button>' +
      '</div></div></div>';
    var cliSel = $('cg-assign-cli'), targetInp = $('cg-assign-target');
    var previousAssignee = assigneeFor(defaultCli);
    if (cliSel && targetInp) cliSel.onchange = function() {
      var nextAssignee = assigneeFor(cliSel.value);
      if (!targetInp.value.trim() || targetInp.value === previousAssignee) targetInp.value = nextAssignee;
      previousAssignee = nextAssignee;
    };
    function gatherHandoff() {
      var list = [];
      if ($('cg-assign-inc-task') && $('cg-assign-inc-task').checked) {
        list.push(taskSource);
      }
      root.querySelectorAll('[data-assign-src-idx]').forEach(function(cb) {
        if (cb.checked) {
          var item = extraSources[num(cb.getAttribute('data-assign-src-idx'))];
          if (item) list.push(item);
        }
      });
      return list;
    }
    var onlyBtn = $('cg-assign-only'), goBtn = $('cg-assign-go'), status = $('cg-assign-status');
    function showError(error) {
      status.textContent = error;
      status.classList.add('red-text');
      onlyBtn.disabled = false;
      goBtn.disabled = !defaultCli;
    }
    function assign(openChat) {
      var targetCli = (cliSel && cliSel.value) || defaultCli;
      var assignee = (targetInp && targetInp.value || '').trim();
      var intent = ($('cg-assign-intent') && $('cg-assign-intent').value || '').trim();
      var confirmFirst = !!($('cg-assign-confirm-first') && $('cg-assign-confirm-first').checked);
      if (confirmFirst) {
        var confirmNote = acpText('【交接确认要求】动手改代码前，请先用 3 条简短要点复述你理解的：1) 核心目标与 Scope；2) 已完成项；3) 当前阻塞与下一步。', '[Handoff Confirmation] Before editing code, briefly restate in 3 bullets: 1) Goal & Scope; 2) Completed work; 3) Blockers & next step.');
        if (intent.indexOf(confirmNote) < 0) intent = intent ? (intent + '\n\n' + confirmNote) : confirmNote;
      }
      var autoSend = !!($('cg-assign-autosend') && $('cg-assign-autosend').checked);
      var useBypass = !!($('cg-assign-bypass') && $('cg-assign-bypass').checked);
      var permMode = useBypass ? cgBypassModeFor(targetCli) : (cgState.permissionMode || 'default');
      var sources = gatherHandoff();
      if (!assignee) { showError(t('assign.required')); return; }
      onlyBtn.disabled = true;
      goBtn.disabled = true;
      status.classList.remove('red-text');
      status.textContent = acpText('正在登记指派…', 'Saving assignment…');
      postBoard('assign', {id: taskId, agent: operator(), assignee: assignee, note: intent}).then(function(res) {
        if (!res.ok || !res.body || !res.body.ok) throw new Error((res.body && res.body.error) || res.error || t('assign.failed'));
        logOp(t('assign.done', {id: taskId, target: assignee}));
        refreshCore(true);
        if (!openChat) { acpClose(); return null; }
        status.textContent = acpText('正在打开目标客户端…', 'Opening the destination…');
        return acpPost('chat/open', {taskId: taskId, harness: targetCli, cwd: task.worktree || cgState.cwd || '', projectKey: task.project || '', permissionMode: permMode, newSession: true}, 20000);
      }).then(function(res) {
        if (!res) return;
        if (!res.ok || !res.body || !res.body.ok) {
          throw new Error(acpText('已登记指派，打开会话失败', 'Assigned. The chat could not be opened.') + ((res.body && res.body.error) ? ' · ' + res.body.error : ''));
        }
        var chat = res.body.chat;
        acpClose();
        cgState.permissionMode = permMode;
        cgOpenSessionInView(chat.id, chat.harness || targetCli, taskId);
        cgState.detail = chat;
        cgState.model = chat.model || '';
        cgState.effort = chat.effort || '';
        cgState.permissionMode = chat.permissionMode || 'default';
        cgState.cwd = chat.cwd || task.worktree || '';
        cgState.projectKey = chat.projectKey || '';
        cgState.attachments = sources;
        cgRenderAttachBar();
        cgRenderSources();
        cgRenderSelectors();
        cgRenderHeader();
        var input = $('cg-input');
        if (input) { input.value = intent; input.focus(); }
        if (autoSend) cgSendOrStop();
      }).catch(function(err) { showError(err.message || t('assign.failed')); });
    }
    onlyBtn.onclick = function() { assign(false); };
    goBtn.onclick = function() { assign(true); };
  }).catch(function(err) {
    if (root.contains(loading)) acpRenderFatal((err && err.message) || acpText('加载指派面板失败', 'Failed to load assign panel'));
  });
}

function cgOpenTakeoverModal(taskId, opts) {
  opts = opts || {};
  taskId = num(taskId || state.selectedTaskId);
  if (!taskId) return;
  acpEnsureStyles();
  var root = acpModalRoot();
  if (!root) return;
  if (!opts.preserveNav && typeof uiModalClear === 'function') uiModalClear();
  root.classList.add('open');
  root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell cg-assign-shell" role="dialog" aria-modal="true"><div class="acp-loading">' + esc(acpText('正在准备接管与客户端调度面板…', 'Preparing takeover & client harness panel…')) + '</div></div>';
  var loading = root.lastElementChild;
  Promise.all([
    riFetchTaskDetail(taskId),
    cgFetchSources({taskId: taskId, matchOnly: true, limit: 16})
  ]).then(function(rs) {
    if (!root.contains(loading)) return;
    var detail = rs[0] || {}, poolRes = rs[1] || {};
    var task = detail.task || findTask(taskId) || {};
    var chats = detail.chats || [];
    var extraSources = cgRelatedSources(chats, (poolRes.body && poolRes.body.items) || []);
    var allItems = ((state.harnesses && state.harnesses.items) || []).slice();
    allItems.sort(function(a, b) {
      var sa = (a.available ? 4 : 0) + (a.supportsChat || a.supportsAcp ? 2 : 0) + (a.supportsExec ? 1 : 0);
      var sb = (b.available ? 4 : 0) + (b.supportsChat || b.supportsAcp ? 2 : 0) + (b.supportsExec ? 1 : 0);
      return sb - sa;
    });
    var preferred = allItems.filter(function(h) { return h.available && (h.supportsChat || h.supportsAcp || h.supportsExec); });
    var defaultCli = (state.targetHarness && preferred.some(function(h) { return h.id === state.targetHarness; }))
      ? state.targetHarness
      : ((preferred[0] || allItems[0] || {}).id || '');
    var forceFlag = !!opts.force || !!task.stale;
    var scopes = task.fullScope || task.scope || [];
    var taskSource = cgTaskSource(taskId, task);

    function specOf(hid) {
      return allItems.find(function(h) { return h.id === hid; }) || null;
    }
    function agentFor(hid) {
      if (!hid) return operator();
      var board = state.board || {};
      var directory = (board.agents || []).concat(board.directory || []);
      var registered = directory.find(function(a) {
        return a.name && a.name !== task.agent && canonicalHarnessId(a.harness) === canonicalHarnessId(hid);
      });
      if (registered) return registered.name;
      return hid === task.agent ? (hid + '-takeover') : hid;
    }
    function capBadge(h) {
      if (!h.available) return acpText('未安装', 'N/A');
      if (h.supportsAcp && h.supportsExec) return 'ACP/CLI';
      if (h.supportsAcp) return 'ACP';
      if (h.supportsChat || h.supportsExec) return h.supportsApiStream ? 'API' : 'CLI';
      return (h.kind || 'IDE').toUpperCase();
    }
    var cliOpts = allItems.map(function(h) {
      var modelHint = h.effectiveModel || h.defaultModel || '';
      var label = (h.label || h.id) + ' [' + capBadge(h) + ']' + (modelHint ? (' · ' + modelHint) : '');
      return '<option value="' + esc(h.id) + '"' + (h.id === defaultCli ? ' selected' : '') + '>' + esc(label) + '</option>';
    }).join('');
    if (!cliOpts) {
      cliOpts = '<option value="">' + esc(acpText('控制台身份（未探测到客户端）', 'Console identity (no harness detected)')) + '</option>';
    }

    var autoPicked = 0;
    var extraHtml = extraSources.map(function(source, idx) {
      var msgCnt = num(source.messageCount);
      var mLevel = (source.taskMatch && source.taskMatch.level) || '';
      var shouldAuto = msgCnt > 0 && autoPicked < 2 && (mLevel === 'linked' || mLevel === 'likely');
      if (shouldAuto) autoPicked++;
      var metaNote = (source.model ? esc(source.model) + ' · ' : '') + (msgCnt > 0 ? (msgCnt + ' msg') : esc(acpText('空会话 0 msg', 'empty 0 msg')));
      return '<div class="cg-assign-source"><label class="cg-assign-choice">' +
        '<input type="checkbox" data-take-src-idx="' + idx + '"' + (shouldAuto ? ' checked' : '') + '>' + clientFamilyBadge(clientFamilyOf(source.clientFamily || source.harness)) +
        '<span title="' + esc(source.title || source.key) + '">' + esc(source.title || source.key) + '</span>' + cgMatchBadge(source.taskMatch) +
        '<span class="chip" style="margin-left:auto">' + metaNote + '</span></label>' +
        cgSourcePreviewButton(source.key, 'data-cg-assign-preview') + '</div>';
    }).join('');

    var defaultIntent = acpText(
      '请接管任务 #' + taskId + '《' + (task.title || '') + '》：先核对已附带的上下文、原任务留言与工作区改动，保留已完成部分，继续完成剩余需求并运行验证。',
      'Take over task #' + taskId + ' "' + (task.title || '') + '": review the attached context, prior notes, and workspace diff, keep completed work, finish remaining items and verify.'
    );
    var defaultSpec = specOf(defaultCli);
    var defaultModelPh = (defaultSpec && (defaultSpec.effectiveModel || defaultSpec.defaultModel)) || acpText('留空使用客户端默认模型', 'Leave blank for client default');

    root.innerHTML = '<div class="acp-clickshield" data-acp-close></div><div class="acp-shell cg-assign-shell" role="dialog" aria-modal="true" aria-labelledby="cg-take-heading">' +
      '<div class="acp-head"><div><div class="acp-title" id="cg-take-heading">' + esc(t('take.title', {id: taskId})) +
      '</div><div class="acp-sub"><span>' + esc(task.title || '') + '</span></div></div><div class="acp-actions">' + (typeof uiModalBackHtml === 'function' ? uiModalBackHtml() : '') + '<button type="button" class="btn sm" data-acp-close>' + esc(acpText('关闭', 'Close')) + '</button></div></div>' +
      '<div class="acp-body"><div class="cg-assign-content">' +
        '<div class="' + (forceFlag ? 'notice' : 'dim') + '" style="margin-bottom:8px;font-size:12px">' + esc(t(forceFlag ? 'take.confirm' : 'take.normal')) + '</div>' +
        '<div class="dim mono" style="font-size:11px;margin-bottom:6px">' + esc(t('take.ownerStatus', {agent: task.agent || '?', status: task.status || '?'})) + '</div>' +
        '<div class="task-scope" style="white-space:normal;max-height:72px;overflow:auto;margin:0 0 10px">' + esc(scopes.join('\n') || t('workbench.scopeUndeclared')) + '</div>' +
        '<section class="cg-assign-card"><h3>' + esc(acpText('指定接管客户端 Harness / CLI', 'Target Client Harness / CLI')) + '</h3><div class="cg-assign-grid">' +
          '<div class="field"><label for="cg-take-cli">' + esc(acpText('执行客户端 / CLI', 'Client Harness / CLI')) + '</label><select id="cg-take-cli">' + cliOpts + '</select></div>' +
          '<div class="field"><label for="cg-take-agent">' + esc(acpText('接管负责人标识', 'Takeover Agent Identity')) + '</label><input id="cg-take-agent" value="' + esc(agentFor(defaultCli)) + '"></div>' +
          '<div class="field"><label for="cg-take-model">' + esc(acpText('模型覆盖（可选）', 'Model Override (optional)')) + '</label><input id="cg-take-model" placeholder="' + esc(defaultModelPh) + '"></div>' +
          '<div class="field"><label>' + esc(acpText('客户端能力状态', 'Client Capability')) + '</label><div id="cg-take-cap" class="dim" style="font-size:12px;padding:7px 2px"></div></div>' +
        '</div>' +
        (task.worktree ? '<div class="cg-assign-worktree mono dim" title="' + esc(task.worktree) + '">' + esc(acpText('工作区 ' + task.worktree, 'Workspace ' + task.worktree)) + '</div>' : '') +
        '</section>' +
        '<section class="cg-assign-card"><h3>' + esc(acpText('随附上下文（打开对话交接时自动带入）', 'Context to include (attached in chat handoff)')) + '</h3>' +
          '<div class="cg-assign-sources"><div class="cg-assign-source cg-assign-task-source"><label class="cg-assign-choice"><input type="checkbox" id="cg-take-inc-task" checked><span>' + esc(acpText('任务记录、原主留言和运行证据', 'Task record, prior notes, and run evidence')) + '</span></label>' +
          cgSourcePreviewButton(taskSource.key, 'data-cg-assign-preview') + '</div>' + extraHtml + '</div>' +
        '</section>' +
        '<section class="cg-assign-card"><h3>' + esc(acpText('接管说明与首轮指令', 'Takeover Note & First Instruction')) + '</h3><div class="field"><textarea id="cg-take-note" rows="3" placeholder="' + esc(t('take.notePlaceholder')) + '">' + esc(defaultIntent) + '</textarea></div>' +
        '<div class="cg-assign-options">' +
          '<label class="cg-assign-choice"><input type="checkbox" id="cg-take-bypass"' + (cgIsBypass(cgState.permissionMode, defaultCli) ? ' checked' : '') + '> ' + esc(acpText('以 Bypass 免确认模式运行（推荐无人值守接管）', 'Run in Bypass auto-approve mode')) + '</label>' +
          '<label class="cg-assign-choice"><input type="checkbox" id="cg-take-confirm-first"> ' + esc(acpText('要求接收方先复述目标/范围/阻塞再改代码', 'Require receiver to confirm goal/scope/blockers first')) + '</label>' +
          '<label class="cg-assign-choice"><input type="checkbox" id="cg-take-autosend" checked> ' + esc(acpText('打开对话后立即发送指令', 'Send instruction immediately after opening chat')) + '</label>' +
        '</div>' +
        '<details style="margin-top:8px"><summary class="dim" style="cursor:pointer;font-size:12px">' + esc(acpText('高级租约与队列参数（可选）', 'Advanced lease & queue options')) + '</summary>' +
          '<div class="form-grid" style="margin-top:8px"><div class="field"><label>' + esc(t('take.ttl')) + '</label><input id="cg-take-ttl" type="number" min="5" max="480" placeholder="' + esc(t('take.inherit')) + '"></div>' +
          '<div class="field"><label>' + esc(t('take.priority')) + '</label><input id="cg-take-priority" type="number" min="1" max="9" placeholder="' + esc(t('take.inherit')) + '"></div>' +
          '<div class="field full"><label style="display:flex;gap:7px;align-items:center"><input type="checkbox" id="cg-take-wait"> ' + esc(t('take.wait')) + '</label></div></div>' +
        '</details></section>' +
      '</div></div>' +
      '<div class="cg-assign-footer"><span id="cg-take-status" role="status"></span><div class="acp-actions">' +
        '<button type="button" class="btn" id="cg-take-only">' + esc(acpText('仅登记接管', 'Take over only')) + '</button>' +
        '<button type="button" class="btn" id="cg-take-exec">' + esc(acpText('接管并异步执行 CLI', 'Take over & Run CLI')) + '</button>' +
        '<button type="button" class="btn primary" id="cg-take-chat">' + esc(acpText('接管并打开对话交接', 'Take over & Open Chat')) + '</button>' +
      '</div></div></div>';

    var cliSel = $('cg-take-cli'), agentInp = $('cg-take-agent'), modelInp = $('cg-take-model'), capEl = $('cg-take-cap');
    var onlyBtn = $('cg-take-only'), execBtn = $('cg-take-exec'), chatBtn = $('cg-take-chat'), statusEl = $('cg-take-status');
    var previousAgent = agentFor(defaultCli);

    function syncSelectedHarness() {
      var hid = (cliSel && cliSel.value) || '';
      var spec = specOf(hid);
      var canChat = !!(spec && spec.available && (spec.supportsChat || spec.supportsAcp));
      var canExec = !!(spec && spec.available && spec.supportsExec);
      if (chatBtn) {
        chatBtn.disabled = !canChat;
        chatBtn.title = canChat ? '' : acpText('当前客户端未安装或不支持多轮对话交接', 'Selected client is unavailable or does not support interactive chat');
      }
      if (execBtn) {
        execBtn.disabled = !canExec;
        execBtn.title = canExec ? '' : acpText('当前客户端未安装或不支持异步 CLI 执行', 'Selected client is unavailable or does not support headless CLI exec');
      }
      if (modelInp) {
        modelInp.placeholder = (spec && (spec.effectiveModel || spec.defaultModel)) || acpText('留空使用客户端默认模型', 'Leave blank for client default');
      }
      if (capEl) {
        if (!spec) {
          capEl.textContent = acpText('仅登记任务板接管记录', 'Board takeover record only');
        } else if (!spec.available) {
          capEl.innerHTML = '<span class="red-text">' + esc(acpText('未检测到本机 CLI（仅可登记接管，请先在 Harness 中心安装）', 'CLI not detected locally (record-only; install in Harness Center)')) + '</span>';
        } else {
          var caps = [];
          if (spec.supportsChat || spec.supportsAcp) caps.push(spec.supportsAcp ? acpText('ACP 多轮对话', 'ACP Chat') : acpText('CLI 多轮对话', 'CLI Chat'));
          if (spec.supportsExec) caps.push(acpText('异步 CLI 执行', 'Headless CLI'));
          if (!caps.length) caps.push(acpText('IDE 交接模式（仅登记/手动接手）', 'IDE handoff (record only)'));
          capEl.textContent = caps.join(' · ');
        }
      }
    }

    if (cliSel) cliSel.onchange = function() {
      var nextAgent = agentFor(cliSel.value);
      if (agentInp && (!agentInp.value.trim() || agentInp.value === previousAgent)) agentInp.value = nextAgent;
      previousAgent = nextAgent;
      syncSelectedHarness();
    };
    syncSelectedHarness();

    function gatherSources() {
      var list = [];
      if ($('cg-take-inc-task') && $('cg-take-inc-task').checked) list.push(taskSource);
      root.querySelectorAll('[data-take-src-idx]').forEach(function(cb) {
        if (cb.checked) {
          var item = extraSources[num(cb.getAttribute('data-take-src-idx'))];
          if (item) list.push(item);
        }
      });
      return list;
    }

    function setBusy(busy) {
      if (onlyBtn) onlyBtn.disabled = busy;
      if (execBtn) execBtn.disabled = busy;
      if (chatBtn) chatBtn.disabled = busy;
      if (!busy) syncSelectedHarness();
    }

    function showErr(msg) {
      statusEl.textContent = msg;
      statusEl.classList.add('red-text');
      setBusy(false);
    }

    function executeTakeover(mode) {
      var targetCli = (cliSel && cliSel.value) || '';
      var targetAgent = (agentInp && agentInp.value || '').trim();
      var modelVal = (modelInp && modelInp.value || '').trim();
      var intent = ($('cg-take-note') && $('cg-take-note').value || '').trim();
      var confirmFirst = !!($('cg-take-confirm-first') && $('cg-take-confirm-first').checked);
      if (confirmFirst) {
        var confirmNote = acpText('【交接确认要求】动手改代码前，请先用 3 条简短要点复述你理解的：1) 核心目标与 Scope；2) 已完成项；3) 当前阻塞与下一步。', '[Handoff Confirmation] Before editing code, briefly restate in 3 bullets: 1) Goal & Scope; 2) Completed work; 3) Blockers & next step.');
        if (intent.indexOf(confirmNote) < 0) intent = intent ? (intent + '\n\n' + confirmNote) : confirmNote;
      }
      var useBypass = !!($('cg-take-bypass') && $('cg-take-bypass').checked);
      var permMode = useBypass ? cgBypassModeFor(targetCli) : (cgState.permissionMode || 'default');
      var autoSend = !!($('cg-take-autosend') && $('cg-take-autosend').checked);
      var ttl = num($('cg-take-ttl') && $('cg-take-ttl').value);
      var prio = num($('cg-take-priority') && $('cg-take-priority').value);
      var waitFlag = !!($('cg-take-wait') && $('cg-take-wait').checked);
      var sources = gatherSources();

      var takePayload = {
        id: taskId,
        agent: targetAgent || operator(),
        harness: targetCli,
        model: modelVal,
        note: intent,
        force: forceFlag,
        wait: waitFlag,
        permissionMode: permMode
      };
      if (ttl) takePayload.ttlMin = ttl;
      if (prio) takePayload.priority = prio;
      if (mode === 'exec') {
        takePayload.execMode = 'exec';
        takePayload.instruction = intent;
        if (task.worktree) takePayload.cwd = task.worktree;
      }

      setBusy(true);
      statusEl.classList.remove('red-text');
      statusEl.textContent = mode === 'exec'
        ? acpText('正在接管并拉起 CLI 执行…', 'Taking over and launching CLI…')
        : acpText('正在登记接管…', 'Registering takeover…');

      postBoard('take', takePayload).then(function(res) {
        if (!res.ok || !res.body || !res.body.ok) {
          throw new Error((res.body && res.body.error) || res.error || t('take.failed'));
        }
        var newTask = res.body.task || {};
        var newTaskId = num(newTask.id) || taskId;
        if (targetCli) state.targetHarness = targetCli;
        logOp(res.body.message || t('take.done', {id: taskId}));
        if (res.body.dispatchError) logOp(res.body.dispatchError, true);
        state.selectedTaskId = newTaskId;
        refreshCore(true);

        if (mode !== 'chat') {
          acpClose();
          return null;
        }
        statusEl.textContent = acpText('接管成功（#' + newTaskId + '），正在打开客户端对话…', 'Taken over (#' + newTaskId + '). Opening client chat…');
        return acpPost('chat/open', {
          taskId: newTaskId,
          harness: targetCli,
          model: modelVal || '',
          cwd: newTask.worktree || task.worktree || cgState.cwd || '',
          projectKey: newTask.project || task.project || '',
          permissionMode: permMode,
          newSession: true
        }, 20000).then(function(chatRes) {
          if (!chatRes.ok || !chatRes.body || !chatRes.body.ok) {
            throw new Error(acpText('已接管为任务 #' + newTaskId + '，但打开对话失败', 'Taken over as #' + newTaskId + ', but chat could not open') + ((chatRes.body && chatRes.body.error) ? ' · ' + chatRes.body.error : ''));
          }
          var chat = chatRes.body.chat;
          acpClose();
          cgState.permissionMode = permMode;
          cgOpenSessionInView(chat.id, chat.harness || targetCli, newTaskId);
          cgState.detail = chat;
          cgState.model = chat.model || modelVal || '';
          cgState.effort = chat.effort || '';
          cgState.permissionMode = chat.permissionMode || permMode || 'default';
          cgState.cwd = chat.cwd || newTask.worktree || task.worktree || '';
          cgState.projectKey = chat.projectKey || '';
          cgState.attachments = sources;
          cgRenderAttachBar();
          cgRenderSources();
          cgRenderSelectors();
          cgRenderHeader();
          var input = $('cg-input');
          if (input) { input.value = intent; input.focus(); }
          if (autoSend) cgSendOrStop();
        });
      }).catch(function(err) { showErr((err && err.message) || t('take.failed')); });
    }

    onlyBtn.onclick = function() { executeTakeover('only'); };
    execBtn.onclick = function() { executeTakeover('exec'); };
    chatBtn.onclick = function() { executeTakeover('chat'); };
  }).catch(function(err) {
    if (root.contains(loading)) acpRenderFatal((err && err.message) || acpText('加载接管面板失败', 'Failed to load takeover panel'));
  });
}

function cgOpenTaskInjectModal() {
  var rows = (state.tasksPage && state.tasksPage.items) || (state.board && state.board.tasks) || [];
  if (!rows.length) { logOp(acpText('当前没有可关联的任务', 'No tasks available'), true); return; }
  var opts = rows.slice(0, 30).map(function(t) {
    return '<option value="' + t.id + '">#' + t.id + ' ' + esc(short(t.title || '', 50)) + '</option>';
  }).join('');
  openModal(acpText('注入任务上下文到对话', 'Inject task context'),
    '<div class="field"><label>' + esc(acpText('选择任务', 'Select task')) + '</label><select id="cg-inject-task">' + opts + '</select></div>',
    function() {
      var tid = num($('cg-inject-task') && $('cg-inject-task').value);
      if (tid) acpOpenChat(tid, cgState.harness || 'codex', {forceTransfer: true});
    }, acpText('下一步确认上下文', 'Next'));
}

function cgCompactCharsLabel(n) {
  var count = num(n);
  if (count >= 10000) return (count / 10000).toFixed(1) + acpText(' 万字', '0k chars');
  if (count >= 1000) return (count / 1000).toFixed(1) + acpText('k 字', 'k chars');
  return count + acpText(' 字', ' chars');
}

function cgParseContextSegments(text) {
  var raw = String(text || '').replace(/\r\n/g, '\n').trim();
  if (!raw) return [];
  var msgRe = /^===\s*MESSAGE\s+(\d+)\s*-\s*([^\n=]+?)\s*===\s*$/gm;
  var matches = [];
  var match;
  while ((match = msgRe.exec(raw)) !== null) {
    matches.push({ index: match.index, end: msgRe.lastIndex, num: match[1], roleRaw: match[2].trim() });
  }
  if (matches.length) {
    var segs = [];
    var lead = raw.slice(0, matches[0].index).trim();
    if (lead) segs.push({ role: 'system', label: acpText('摘要说明', 'Header'), body: lead });
    for (var i = 0; i < matches.length; i++) {
      var cur = matches[i];
      var nextIdx = i + 1 < matches.length ? matches[i + 1].index : raw.length;
      var body = raw.slice(cur.end, nextIdx).trim();
      var rl = cur.roleRaw.toLowerCase();
      var role = rl.indexOf('user') >= 0 ? 'user' : (rl.indexOf('assistant') >= 0 ? 'assistant' : 'system');
      segs.push({ role: role, label: 'MESSAGE ' + cur.num + ' · ' + cur.roleRaw, body: body });
    }
    return segs;
  }
  var mdRe = /^###\s+([^\n]+?)\s*$/gm;
  var mdMatches = [];
  while ((match = mdRe.exec(raw)) !== null) {
    mdMatches.push({ index: match.index, end: mdRe.lastIndex, heading: match[1].trim() });
  }
  if (mdMatches.length) {
    var mdSegs = [];
    var mdLead = raw.slice(0, mdMatches[0].index).trim();
    if (mdLead) mdSegs.push({ role: 'system', label: acpText('续接说明', 'Recovery Header'), body: mdLead });
    for (var j = 0; j < mdMatches.length; j++) {
      var mc = mdMatches[j];
      var mNext = j + 1 < mdMatches.length ? mdMatches[j + 1].index : raw.length;
      var mBody = raw.slice(mc.end, mNext).trim();
      var hl = mc.heading.toLowerCase();
      var mRole = (hl.indexOf('用户') >= 0 || hl.indexOf('user') >= 0) ? 'user' : ((hl.indexOf('助手') >= 0 || hl.indexOf('assistant') >= 0) ? 'assistant' : 'system');
      mdSegs.push({ role: mRole, label: mc.heading, body: mBody });
    }
    return mdSegs;
  }
  return raw.split(/\n{2,}/).map(function(p, idx) {
    return { role: 'system', label: acpText('片段 #', 'Block #') + (idx + 1), body: p.trim() };
  }).filter(function(s) { return !!s.body; });
}

function cgExtractMessageContextInfo(m) {
  if (!m) return null;
  var meta = m.meta || {};
  var rawContent = String(m.content || '');
  var carryover = meta.carryoverContext && typeof meta.carryoverContext === 'object' ? meta.carryoverContext : null;
  var atts = Array.isArray(meta.handoffAttachments) ? meta.handoffAttachments : [];
  if (carryover && carryover.content) {
    var cPayload = String(carryover.content || '');
    var cKind = carryover.kind || 'recovery';
    var cSegs = cgParseContextSegments(cPayload);
    return {
      kind: cKind,
      badge: cKind === 'summary' ? acpText('会话压缩摘要', 'Context Summary') : acpText('续接上下文', 'Carryover Context'),
      title: carryover.title || (cKind === 'summary' ? acpText('会话压缩摘要详情', 'Context Summary Details') : acpText('会话续接上下文详情', 'Session Carryover Details')),
      reason: carryover.reason || acpText('会话过期或中断自动补全', 'Auto-completed on session recovery'),
      payload: cPayload,
      userText: rawContent,
      atts: atts,
      charCount: cPayload.length,
      segmentCount: cSegs.length,
      hasPayload: true
    };
  }
  if (atts.length) {
    var hPayload = String(meta.handoffPayload || '');
    var hSegs = cgParseContextSegments(hPayload);
    return {
      kind: 'handoff',
      badge: acpText('交接上下文 · ' + atts.length, 'Handoff Context · ' + atts.length),
      title: acpText('交接上下文详情', 'Handoff Context Details'),
      reason: acpText('随本轮消息注入目标客户端', 'Injected into target client prompt'),
      payload: hPayload,
      userText: rawContent,
      atts: atts,
      charCount: hPayload.length,
      segmentCount: hSegs.length,
      hasPayload: !!hPayload
    };
  }
  if (meta.contextTransfer) {
    var tSegs = cgParseContextSegments(rawContent);
    return {
      kind: 'transfer',
      badge: acpText('自动上下文注入', 'Context Transfer'),
      title: acpText('自动上下文注入详情', 'Context Transfer Details'),
      reason: acpText('跨客户端任务上下文同步', 'Cross-client task context sync'),
      payload: rawContent,
      userText: '',
      atts: [],
      charCount: rawContent.length,
      segmentCount: tSegs.length,
      hasPayload: !!rawContent
    };
  }
  var trimmed = rawContent.trim();
  if (trimmed.indexOf('Conversation to summarize:') === 0 && (trimmed.indexOf('=== MESSAGE ') >= 0 || trimmed.indexOf('<system_info>') >= 0 || trimmed.length > 400)) {
    var sSegs = cgParseContextSegments(trimmed);
    return {
      kind: 'summary',
      badge: acpText('会话压缩摘要', 'Context Summary'),
      title: acpText('会话压缩摘要详情', 'Context Summary Details'),
      reason: acpText('客户端自动上下文压缩', 'Auto context compaction'),
      payload: trimmed,
      userText: '',
      atts: [],
      charCount: trimmed.length,
      segmentCount: sSegs.length,
      hasPayload: true
    };
  }
  var recPrefix = '## 会话状态恢复（原底层会话已重置';
  if (trimmed.indexOf(recPrefix) === 0) {
    var recMarker = '---\n请基于以上已发生的对话继续处理用户下面的新消息，不要丢失状态或从零开始：';
    var mIdx = trimmed.indexOf(recMarker);
    var ctxPart = mIdx >= 0 ? trimmed.slice(0, mIdx + recMarker.length).trim() : trimmed;
    var tailPart = mIdx >= 0 ? trimmed.slice(mIdx + recMarker.length).trim() : '';
    var rSegs = cgParseContextSegments(ctxPart);
    return {
      kind: 'recovery',
      badge: acpText('续接上下文', 'Carryover Context'),
      title: acpText('会话续接上下文详情', 'Session Carryover Details'),
      reason: acpText('会话过期或中断自动补全', 'Auto-completed on session recovery'),
      payload: ctxPart,
      userText: tailPart,
      atts: [],
      charCount: ctxPart.length,
      segmentCount: rSegs.length,
      hasPayload: true
    };
  }
  return null;
}

function cgSentContextCardHtml(m, ctxInfo) {
  if (!ctxInfo) return '';
  var mid = String(m.id);
  var pills = (ctxInfo.atts || []).map(function(a) {
    var coverage = cgContextCoverage(a.messageCount, a.totalMessageCount, a.truncated);
    var warnCls = (a.warning || a.truncated) ? ' warn' : '';
    return '<span class="cg-sent-ctx-pill' + warnCls + '" title="' + esc([a.harnessLabel || a.harness, a.title, coverage, a.warning].filter(Boolean).join(' · ')) + '">' +
      harnessBadgeHtml(a.harness, {compact:true}) +
      '<span class="cg-sent-ctx-pill-tit">' + esc(a.title || a.key || '') + '</span>' +
      (coverage ? '<span class="cg-sent-ctx-pill-cov">' + esc(coverage) + '</span>' : '') +
    '</span>';
  }).join('');
  if (!pills && ctxInfo.reason) {
    pills = '<span class="cg-sent-ctx-pill"><span class="cg-sent-ctx-pill-tit">' + esc(ctxInfo.reason) + '</span></span>';
  }
  var statsText = ctxInfo.charCount
    ? cgCompactCharsLabel(ctxInfo.charCount) + (ctxInfo.segmentCount ? ' · ' + ctxInfo.segmentCount + acpText(' 段', ' segs') : '')
    : '';
  var badgeCls = ctxInfo.kind === 'recovery' ? ' is-recovery' : (ctxInfo.kind === 'summary' ? ' is-summary' : '');
  return '<div class="cg-sent-ctx-card is-modal-trigger" data-cg-open-ctx-modal="' + esc(mid) + '" role="button" tabindex="0" title="' + esc(acpText('点击展开上下文详情并支持检索', 'Click to inspect & search context')) + '">' +
    '<div class="cg-sent-ctx-summary">' +
      '<div class="cg-sent-ctx-summary-left">' +
        '<span class="cg-sent-ctx-badge' + badgeCls + '">' + esc(ctxInfo.badge) + '</span>' +
        pills +
        (statsText ? '<span class="cg-sent-ctx-meta-chip">' + esc(statsText) + '</span>' : '') +
      '</div>' +
      (ctxInfo.hasPayload ? '<span class="cg-sent-ctx-toggle"><span>' + esc(acpText('展开详情 · 检索', 'Inspect & Search')) + '</span><span class="cg-sent-ctx-chev" aria-hidden="true">›</span></span>' : '') +
    '</div>' +
  '</div>';
}

function cgHighlightSearchHtml(text, query) {
  var raw = String(text || '');
  var q = String(query || '').trim();
  if (!q) return esc(raw);
  var escapedRe = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  var re = new RegExp('(' + escapedRe + ')', 'gi');
  var parts = raw.split(re);
  var out = '';
  for (var i = 0; i < parts.length; i++) {
    if (!parts[i]) continue;
    if (i % 2 === 1) out += '<mark class="cg-ctx-mark">' + esc(parts[i]) + '</mark>';
    else out += esc(parts[i]);
  }
  return out;
}

function cgOpenMessageContextModal(msgId) {
  var msgs = (cgState.detail && cgState.detail.messages) || [];
  var m = msgs.find(function(x) { return String(x.id) === String(msgId); });
  if (!m) return;
  var info = cgExtractMessageContextInfo(m);
  if (!info || !info.payload) return;
  acpEnsureStyles();
  var root = acpModalRoot();
  if (!root) return;
  if (typeof uiModalClear === 'function') uiModalClear();
  var segs = cgParseContextSegments(info.payload);
  var hasStructured = segs.length > 1 || (segs.length === 1 && segs[0].label !== acpText('片段 #1', 'Block #1'));
  var viewMode = hasStructured ? 'segments' : 'raw';
  var activeHitIdx = 0;
  var lineCount = info.payload.split(/\r?\n/).length;
  var attPills = (info.atts || []).map(function(a) {
    return '<span class="cg-sent-ctx-pill">' + harnessBadgeHtml(a.harness, {compact:true}) + '<span class="cg-sent-ctx-pill-tit">' + esc(a.title || a.key || '') + '</span></span>';
  }).join('');

  root.classList.add('open');
  root.innerHTML =
    '<div class="acp-clickshield" data-acp-close></div>' +
    '<div class="acp-shell cg-context-shell" role="dialog" aria-modal="true">' +
      '<div class="acp-head">' +
        '<div>' +
          '<div class="acp-title">' + esc(info.title) + '</div>' +
          '<div class="acp-sub">' +
            '<span class="cg-sent-ctx-badge">' + esc(info.badge) + '</span>' +
            '<span>' + esc(info.reason || '') + '</span>' +
            '<span class="mono">' + esc(cgCompactCharsLabel(info.charCount) + ' · ' + lineCount + acpText(' 行', ' lines') + (segs.length ? ' · ' + segs.length + acpText(' 段', ' segs') : '')) + '</span>' +
            attPills +
          '</div>' +
        '</div>' +
        '<div class="acp-actions">' +
          '<button type="button" class="btn sm" id="cg-mctx-copy">' + cgIconSvg('copy') + '<span>' + esc(acpText('复制全文', 'Copy all')) + '</span></button>' +
          '<button type="button" class="btn sm" data-acp-close>' + esc(acpText('关闭', 'Close')) + '</button>' +
        '</div>' +
      '</div>' +
      '<div class="cg-context-toolbar">' +
        '<div class="cg-context-tabs">' +
          '<button type="button" class="btn sm' + (viewMode === 'segments' ? ' primary' : '') + '" data-cg-mctx-mode="segments">' + esc(acpText('分段视图 (' + segs.length + ')', 'Segments (' + segs.length + ')')) + '</button>' +
          '<button type="button" class="btn sm' + (viewMode === 'raw' ? ' primary' : '') + '" data-cg-mctx-mode="raw">' + esc(acpText('原文视图', 'Raw Text')) + '</button>' +
        '</div>' +
        '<div class="cg-mctx-search-wrap">' +
          '<input id="cg-mctx-search" class="cg-context-search" type="search" placeholder="' + esc(acpText('检索上下文内容关键词…', 'Search context content…')) + '">' +
          '<span class="cg-mctx-hits" id="cg-mctx-hits"></span>' +
          '<button type="button" class="btn sm" id="cg-mctx-prev" title="' + esc(acpText('上一个匹配 (Shift+Enter)', 'Previous match')) + '" disabled>↑</button>' +
          '<button type="button" class="btn sm" id="cg-mctx-next" title="' + esc(acpText('下一个匹配 (Enter)', 'Next match')) + '" disabled>↓</button>' +
        '</div>' +
      '</div>' +
      '<div class="acp-body"><div class="acp-thread" id="cg-mctx-body"></div></div>' +
    '</div>';

  var bodyEl = $('cg-mctx-body');
  var searchInp = $('cg-mctx-search');
  var hitsEl = $('cg-mctx-hits');
  var prevBtn = $('cg-mctx-prev');
  var nextBtn = $('cg-mctx-next');
  var copyBtn = $('cg-mctx-copy');

  function syncActiveHit(delta) {
    if (!bodyEl) return;
    var marks = bodyEl.querySelectorAll('mark.cg-ctx-mark');
    if (!marks.length) {
      if (prevBtn) prevBtn.disabled = true;
      if (nextBtn) nextBtn.disabled = true;
      return;
    }
    if (typeof delta === 'number') {
      activeHitIdx = (activeHitIdx + delta + marks.length) % marks.length;
    } else if (activeHitIdx >= marks.length) {
      activeHitIdx = 0;
    }
    marks.forEach(function(mk, idx) { mk.classList.toggle('is-current', idx === activeHitIdx); });
    var cur = marks[activeHitIdx];
    if (cur && typeof cur.scrollIntoView === 'function') {
      cur.scrollIntoView({ block: 'center', behavior: 'smooth' });
    }
    if (hitsEl) hitsEl.textContent = (activeHitIdx + 1) + ' / ' + marks.length + acpText(' 处', ' hits');
    if (prevBtn) prevBtn.disabled = marks.length <= 1;
    if (nextBtn) nextBtn.disabled = marks.length <= 1;
  }

  function renderBody() {
    if (!bodyEl) return;
    var q = searchInp ? searchInp.value.trim() : '';
    var ql = q.toLowerCase();
    activeHitIdx = 0;
    if (viewMode === 'raw') {
      bodyEl.innerHTML = '<pre class="cg-mctx-raw-pre">' + cgHighlightSearchHtml(info.payload, q) + '</pre>';
    } else {
      var list = ql ? segs.filter(function(s) {
        return (s.label + '\n' + s.body).toLowerCase().indexOf(ql) >= 0;
      }) : segs;
      if (!list.length) {
        bodyEl.innerHTML = '<div class="empty">' + esc(acpText('未找到包含“' + q + '”的上下文片段。', 'No context segments matching "' + q + '".')) + '</div>';
      } else {
        bodyEl.innerHTML = list.map(function(s) {
          var isU = s.role === 'user';
          return '<div class="cg-context-message' + (isU ? ' user' : '') + '">' +
            '<div class="cg-context-meta">' + cgHighlightSearchHtml(s.label, q) + '</div>' +
            '<div class="cg-context-text">' + cgHighlightSearchHtml(s.body, q) + '</div>' +
          '</div>';
        }).join('');
      }
    }
    var marks = bodyEl.querySelectorAll('mark.cg-ctx-mark');
    if (hitsEl) {
      hitsEl.textContent = q
        ? (marks.length ? (marks.length + acpText(' 处匹配', ' matches')) : acpText('0 处匹配', '0 matches'))
        : (segs.length + acpText(' 段', ' segs'));
    }
    if (marks.length) syncActiveHit(0);
    else {
      if (prevBtn) prevBtn.disabled = true;
      if (nextBtn) nextBtn.disabled = true;
    }
  }

  if (copyBtn) copyBtn.onclick = function() {
    copyText(info.payload, info.title || acpText('上下文全文', 'Full context'));
  };
  if (searchInp) {
    searchInp.oninput = function() { renderBody(); };
    searchInp.onkeydown = function(ev) {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        syncActiveHit(ev.shiftKey ? -1 : 1);
      }
    };
  }
  if (prevBtn) prevBtn.onclick = function() { syncActiveHit(-1); };
  if (nextBtn) nextBtn.onclick = function() { syncActiveHit(1); };
  root.querySelectorAll('[data-cg-mctx-mode]').forEach(function(btn) {
    btn.onclick = function() {
      viewMode = btn.getAttribute('data-cg-mctx-mode') || 'segments';
      root.querySelectorAll('[data-cg-mctx-mode]').forEach(function(b) { b.classList.toggle('primary', b === btn); });
      renderBody();
    };
  });
  renderBody();
  if (searchInp) setTimeout(function() { searchInp.focus(); }, 30);
}
