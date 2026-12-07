/* AI对话交接 · 上下文压缩与 OpenAI 兼容 API 模型配置 */
var cmpState = {
  providers: [],
  loaded: false,
  selectedProviderId: (function() { try { return localStorage.getItem('allharness.cockpit.cmpProvider') || localStorage.getItem('flow' + 'ops.cockpit.cmpProvider') || ''; } catch (e) { return ''; } })(),
  mode: 'balanced',
  includeCurrentChat: true,
  includeAttachments: true,
  includeIntent: true,
  compressing: false,
  abortCtrl: null,
  progress: 0,
  stageMessage: '',
  compressedText: '',
  thoughtText: '',
  stats: null,
  error: '',
  cardJobs: {}
};

function cmpText(zh, en) { return state.lang === 'en' ? en : zh; }

var CMP_TOKEN_DEFAULTS = { output: 25000, outputMax: 1048576, context: 1048576, contextMax: 4194304 };

function cmpCompactTokens(value) {
  var n = Math.max(0, Number(value) || 0);
  if (n && n % 1048576 === 0) return String(n / 1048576) + 'M';
  if (n && n % 1024 === 0) return String(n / 1024) + 'K';
  if (n >= 1000000) return String(parseFloat((n / 1000000).toFixed(2))) + 'M';
  if (n >= 1000) return String(parseFloat((n / 1000).toFixed(1))) + 'K';
  return String(n);
}

function cmpTokenMeta(p) {
  return cmpText('输出 ', 'out ') + cmpCompactTokens(p && p.maxTokens) + ' · ' + cmpText('上下文 ', 'ctx ') + cmpCompactTokens(p && p.contextTokens);
}

function cmpKeyMeta(p) {
  if (p && p.hasApiKey) {
    return (p.apiKeyMasked || 'Key') + ' · ' + cmpText('永久保存', 'stored permanently');
  }
  if (p && p.apiKeyExpired) return cmpText('密钥需重新输入', 'key must be re-entered');
  return 'No Key';
}

function cmpLoadProviders(force) {
  if (cmpState.loaded && !force) return Promise.resolve(cmpState.providers);
  return fetchJson('/_board/api/openai-providers', {headers: headers()}, 8000).then(function(res) {
    if (res.ok && res.body && res.body.ok) {
      cmpState.providers = res.body.items || [];
      cmpState.loaded = true;
      var compList = cmpState.providers.filter(function(p) { return p.useForCompression !== false; });
      if (!cmpState.selectedProviderId || !compList.some(function(p) { return p.id === cmpState.selectedProviderId; })) {
        var def = compList.find(function(p) { return p.isDefaultCompressor; }) || compList[0];
        cmpState.selectedProviderId = def ? def.id : '';
      }
      cmpRenderPanel();
    }
    return cmpState.providers;
  });
}

function cmpRenderPanel() {
  var host = $('cg-rpanel-compress');
  if (!host) return;
  if (!cmpState.loaded) {
    cmpLoadProviders(false);
  }
  var compProviders = (cmpState.providers || []).filter(function(p) { return p.useForCompression !== false; });
  var opts = compProviders.length
    ? compProviders.map(function(p) {
        var tag = p.isDefaultCompressor ? cmpText(' [默认]', ' [Default]') : '';
        return '<option value="' + esc(p.id) + '"' + (p.id === cmpState.selectedProviderId ? ' selected' : '') + '>' +
          esc(p.name + ' · ' + p.model + tag) + '</option>';
      }).join('')
    : '<option value="">' + esc(cmpText('未配置压缩模型（点击右侧配置按钮添加）', 'No compression model configured')) + '</option>';

  var chatCount = (cgState.detail && Array.isArray(cgState.detail.messages)) ? cgState.detail.messages.length : 0;
  var attCount = Array.isArray(cgState.attachments) ? cgState.attachments.length : 0;
  var st = cmpState.stats;
  var pct = Math.max(0, Math.min(100, num(cmpState.progress)));
  var hasOutput = !!String(cmpState.compressedText || '').trim();

  var modes = [
    {id: 'compact', zh: '精简速览', en: 'Compact'},
    {id: 'balanced', zh: '均衡精准', en: 'Balanced'},
    {id: 'detailed', zh: '细节保留', en: 'Detailed'}
  ];

  host.innerHTML =
    '<div class="cg-cmp-wrap">' +
      '<div class="cg-cmp-card">' +
        '<div class="cg-cmp-head">' +
          '<span class="cg-cmp-title">' + esc(cmpText('上下文精华压缩', 'Context Essence Compressor')) + '<span class="cg-cmp-badge">ATC v3+ · SSE</span></span>' +
          '<button type="button" class="btn sm" id="cg-cmp-cfg-btn" title="' + esc(cmpText('配置 OpenAI 兼容 API 模型', 'Configure OpenAI-compatible API models')) + '">' + gatewayIcon('model') + esc(cmpText('配置模型', 'Models')) + '</button>' +
        '</div>' +
        '<div class="cg-cmp-row">' +
          '<select id="cg-cmp-provider"' + (cmpState.compressing ? ' disabled' : '') + '>' + opts + '</select>' +
        '</div>' +
        '<div class="cg-cmp-modes" role="group" aria-label="' + esc(cmpText('压缩档位', 'Compression level')) + '">' +
          modes.map(function(m) {
            return '<button type="button" class="cg-cmp-mode' + (cmpState.mode === m.id ? ' active' : '') + '" data-cmp-mode="' + m.id + '"' + (cmpState.compressing ? ' disabled' : '') + '>' +
              esc(cmpText(m.zh, m.en)) + '</button>';
          }).join('') +
        '</div>' +
        '<div class="cg-cmp-checks">' +
          '<label><input type="checkbox" id="cg-cmp-inc-chat"' + (cmpState.includeCurrentChat ? ' checked' : '') + (cmpState.compressing ? ' disabled' : '') + '> ' +
            esc(cmpText('当前对话 (' + chatCount + ')', 'Current chat (' + chatCount + ')')) + '</label>' +
          '<label><input type="checkbox" id="cg-cmp-inc-att"' + (cmpState.includeAttachments ? ' checked' : '') + (cmpState.compressing ? ' disabled' : '') + '> ' +
            esc(cmpText('会话池附件 (' + attCount + ')', 'Attached (' + attCount + ')')) + '</label>' +
          '<label><input type="checkbox" id="cg-cmp-inc-int"' + (cmpState.includeIntent ? ' checked' : '') + (cmpState.compressing ? ' disabled' : '') + '> ' +
            esc(cmpText('输入框意图', 'Input intent')) + '</label>' +
        '</div>' +
        '<div class="cg-cmp-row" style="gap:6px">' +
          (cmpState.compressing
            ? '<button type="button" class="btn sm red" id="cg-cmp-stop" style="flex:1;justify-content:center">■ ' + esc(cmpText('停止压缩', 'Stop')) + '</button>'
            : '<button type="button" class="btn sm ok" id="cg-cmp-instant" title="' + esc(cmpText('免 API Key，毫秒级提取结构化交接精华', 'Sub-100ms local structural compression')) + '">' + cgIconSvg('bolt') + esc(cmpText('极速快压', 'Instant')) + '</button>' +
              '<button type="button" class="btn sm primary" id="cg-cmp-start" style="flex:1;justify-content:center">' + gatewayIcon('model') + esc(cmpText('AI 流式提取精华', 'AI Stream Compress')) + '</button>') +
        '</div>' +
      '</div>' +

      ((cmpState.compressing || pct > 0 || cmpState.error || st)
        ? '<div class="cg-cmp-prog-box">' +
            '<div class="cg-cmp-prog-top">' +
              '<span class="cg-cmp-prog-msg">' + esc(cmpState.error || cmpState.stageMessage || (cmpState.compressing ? cmpText('正在压缩…', 'Compressing…') : cmpText('压缩完成', 'Done'))) + '</span>' +
              '<span class="cg-cmp-prog-pct">' + pct + '%</span>' +
            '</div>' +
            '<div class="cg-cmp-bar"><div class="cg-cmp-bar-fill' + (cmpState.compressing ? ' streaming' : '') + '" style="width:' + pct + '%"></div></div>' +
            (st ? '<div class="cg-cmp-stats">' +
              '<span class="cg-cmp-stat">' + num(st.rawChars).toLocaleString() + ' → ' + num(st.compressedChars).toLocaleString() + ' ' + esc(cmpText('字', 'chars')) + '</span>' +
              '<span class="cg-cmp-stat ok">-' + esc(String(st.reductionPct != null ? st.reductionPct : 0)) + '%</span>' +
              (st.elapsedMs ? '<span class="cg-cmp-stat">' + (st.elapsedMs / 1000).toFixed(1) + 's</span>' : '') +
              (st.validation && st.validation.factCount > 0
                ? '<span class="cg-cmp-stat ' + (st.validation.status === 'pass' ? 'ok' : (st.validation.status === 'warn' ? 'warn' : 'bad')) + '">' +
                  esc(cmpText('保真 ' + st.validation.score + '%', 'Fidelity ' + st.validation.score + '%')) + '</span>'
                : '') +
              (st.autoBackfilledCount > 0
                ? '<span class="cg-cmp-stat ok">' + esc(cmpText('自动回补 ' + st.autoBackfilledCount + ' 锚点', 'Backfilled ' + st.autoBackfilledCount)) + '</span>'
                : '') +
            '</div>' +
            ((st.validation && Array.isArray(st.validation.missingFacts) && st.validation.missingFacts.length)
              ? '<div class="cg-cmp-missing" style="margin-top:6px;font-size:12px;color:var(--warn,#d97706);display:flex;flex-direction:column;gap:4px">' +
                  '<div>' + esc(cmpText('疑似遗漏关键事实 (' + st.validation.missingCount + ')：', 'Missing critical facts (' + st.validation.missingCount + '): ')) +
                  st.validation.missingFacts.slice(0, 5).map(function(f) { return '<code>' + esc(f.text || '') + '</code>'; }).join(' · ') + '</div>' +
                  '<div><button type="button" class="btn sm" id="cg-cmp-append-missing">' + esc(cmpText('+ 补全缺失事实到交接末尾', '+ Append Missing Facts')) + '</button></div>' +
                '</div>'
              : '') : '') +
          '</div>'
        : '') +

      '<div class="cg-cmp-out-card">' +
        '<div class="cg-cmp-out-head">' +
          '<span class="cg-ctx-lab">' + esc(cmpText('精华交接预览（可微调）', 'Compressed Essence (Editable)')) + '</span>' +
          '<div style="display:flex;gap:4px">' +
            '<button type="button" class="btn sm" id="cg-cmp-copy"' + (hasOutput ? '' : ' disabled') + '>' + esc(cmpText('复制', 'Copy')) + '</button>' +
            '<button type="button" class="btn sm" id="cg-cmp-clear"' + (hasOutput && !cmpState.compressing ? '' : ' disabled') + '>' + esc(cmpText('清空', 'Clear')) + '</button>' +
          '</div>' +
        '</div>' +
        '<textarea class="cg-cmp-editor" id="cg-cmp-editor" placeholder="' + esc(cmpText('点击上方「流式提取交接精华」，将自动提炼任务目标、精确文件/符号落点、未完成项与下一步指令…', 'Click Stream Compress Context to extract task goals, exact files/symbols, remaining items, and next steps…')) + '"' + (cmpState.compressing ? ' readonly' : '') + '>' + esc(cmpState.compressedText || '') + '</textarea>' +
        '<div class="cg-cmp-handoff-bar">' +
          '<button type="button" class="btn sm primary full" id="cg-cmp-attach-chat"' + (hasOutput && !cmpState.compressing ? '' : ' disabled') + ' title="' + esc(cmpText('先添加到当前会话附件栏，再在输入框补充指令一起发送', 'Add compressed context to current chat composer so you can type and send together')) + '">+ ' + esc(cmpText('添加到当前会话（输入后一起发送）', 'Add to Chat Composer')) + '</button>' +
          '<button type="button" class="btn sm" id="cg-cmp-handoff-go"' + (hasOutput && !cmpState.compressing ? '' : ' disabled') + ' title="' + esc(cmpText('使用提炼后的精华上下文交接给下一个模型', 'Handoff compressed essence to next model')) + '">' + gatewayIcon('model') + esc(cmpText('压缩精华交接', 'Handoff Compressed')) + '</button>' +
          '<button type="button" class="btn sm" id="cg-cmp-handoff-raw"' + (cmpState.compressing ? ' disabled' : '') + ' title="' + esc(cmpText('不压缩，保留完整原始上下文直接交接', 'Handoff full uncompressed context')) + '">' + esc(cmpText('不压缩直接交接', 'Handoff Raw')) + '</button>' +
        '</div>' +
      '</div>' +
    '</div>';
}

function cmpStartStream(backend) {
  if (cmpState.compressing) return;
  var useBackend = backend || 'api';
  if (useBackend === 'api' && !cmpState.providers.length) {
    logOp(cmpText('未配置 API 模型，可先点「极速快压」或配置 OpenAI 兼容 API', 'No API model configured; use Instant or configure API'), true);
    openOpenAiProviderModal();
    return;
  }
  var pid = ($('cg-cmp-provider') && $('cg-cmp-provider').value) || cmpState.selectedProviderId;
  cmpState.selectedProviderId = pid;
  try { localStorage.setItem('allharness.cockpit.cmpProvider', pid); } catch (e) {}

  var inp = $('cg-input');
  var userIntent = (cmpState.includeIntent && inp) ? inp.value.trim() : '';
  var atts = cmpState.includeAttachments ? (cgState.attachments || []).map(function(a) {
    return {key: a.key, sourceType: a.sourceType, sourceId: a.sourceId, harness: a.harness, title: a.title};
  }) : [];

  cmpState.compressing = true;
  cmpState.progress = 5;
  cmpState.stageMessage = cmpText('正在连接网关压缩流…', 'Connecting compression stream…');
  cmpState.compressedText = '';
  cmpState.thoughtText = '';
  cmpState.stats = null;
  cmpState.error = '';
  cmpState.abortCtrl = typeof AbortController !== 'undefined' ? new AbortController() : null;
  cmpRenderPanel();

  var payload = {
    chatId: cmpState.includeCurrentChat ? (cgState.chatId || 0) : 0,
    includeCurrentChat: !!cmpState.includeCurrentChat,
    handoffSources: atts,
    userIntent: userIntent,
    targetHarness: cgState.harness || '',
    providerId: pid,
    backend: useBackend,
    mode: cmpState.mode || 'balanced'
  };

  fetch('/_board/api/chat/compress/stream', {
    method: 'POST',
    headers: Object.assign({'Content-Type': 'application/json'}, headers()),
    body: JSON.stringify(payload),
    signal: cmpState.abortCtrl ? cmpState.abortCtrl.signal : undefined
  }).then(function(resp) {
    if (!resp.ok) {
      return resp.text().then(function(txt) {
        var msg = txt;
        try { msg = JSON.parse(txt).error || txt; } catch (e) {}
        throw new Error(msg || ('HTTP ' + resp.status));
      });
    }
    if (!resp.body || !resp.body.getReader) {
      throw new Error(cmpText('浏览器不支持流式读取', 'Streaming reader unavailable'));
    }
    var reader = resp.body.getReader();
    var decoder = new TextDecoder('utf-8');
    var buf = '';

    function handleFrame(frame) {
      var lines = frame.split(/\r?\n/);
      var evName = 'message';
      var dataLines = [];
      lines.forEach(function(ln) {
        if (ln.indexOf('event:') === 0) evName = ln.slice(6).trim();
        else if (ln.indexOf('data:') === 0) dataLines.push(ln.slice(5).trim());
      });
      if (!dataLines.length) return;
      var data = {};
      try { data = JSON.parse(dataLines.join('\n')); } catch (e) { return; }
      if (evName === 'stage') {
        cmpState.progress = num(data.progress || cmpState.progress);
        cmpState.stageMessage = data.message || cmpState.stageMessage;
        cmpUpdateProgressDom();
      } else if (evName === 'thought') {
        cmpState.thoughtText += (data.delta || '');
      } else if (evName === 'delta') {
        cmpState.compressedText += (data.delta || '');
        if (data.progress != null) cmpState.progress = num(data.progress);
        cmpState.stageMessage = cmpText('正在流式提炼交接精华… (' + cmpState.compressedText.length + ' 字)', 'Streaming essence… (' + cmpState.compressedText.length + ' chars)');
        cmpUpdateProgressDom(true);
      } else if (evName === 'done') {
        cmpState.compressing = false;
        cmpState.progress = 100;
        cmpState.compressedText = data.compressedText || cmpState.compressedText;
        cmpState.stats = data;
        cmpState.stageMessage = cmpText('精华提炼完成 · 可直接编辑或一键交接', 'Compression complete · Ready to handoff');
        cmpRenderPanel();
      } else if (evName === 'error') {
        cmpState.compressing = false;
        cmpState.error = data.error || cmpText('压缩失败', 'Compression failed');
        cmpRenderPanel();
      }
    }

    function pump() {
      return reader.read().then(function(chunk) {
        if (chunk.done) {
          if (buf.trim()) handleFrame(buf);
          if (cmpState.compressing) {
            cmpState.compressing = false;
            cmpRenderPanel();
          }
          return;
        }
        buf += decoder.decode(chunk.value, {stream: true});
        var parts = buf.split(/\r?\n\r?\n/);
        buf = parts.pop() || '';
        parts.forEach(handleFrame);
        return pump();
      });
    }
    return pump();
  }).catch(function(err) {
    cmpState.compressing = false;
    if (err && err.name === 'AbortError') {
      cmpState.stageMessage = cmpText('已手动停止压缩', 'Compression stopped');
    } else {
      cmpState.error = (err && err.message) || cmpText('压缩请求失败', 'Compression request failed');
    }
    cmpRenderPanel();
  });
}

function cmpUpdateProgressDom(updateEditor) {
  var msgEl = document.querySelector('.cg-cmp-prog-msg');
  var pctEl = document.querySelector('.cg-cmp-prog-pct');
  var fillEl = document.querySelector('.cg-cmp-bar-fill');
  if (msgEl) msgEl.textContent = cmpState.stageMessage || '';
  if (pctEl) pctEl.textContent = Math.max(0, Math.min(100, num(cmpState.progress))) + '%';
  if (fillEl) fillEl.style.width = Math.max(0, Math.min(100, num(cmpState.progress))) + '%';
  if (updateEditor) {
    var ed = $('cg-cmp-editor');
    if (ed) {
      ed.value = cmpState.compressedText;
      ed.scrollTop = ed.scrollHeight;
    }
  }
}

function cmpStopStream() {
  if (cmpState.abortCtrl) {
    try { cmpState.abortCtrl.abort(); } catch (e) {}
  }
  cmpState.compressing = false;
  cmpRenderPanel();
}

function cmpBuildCompressedAttachment(essence, sourceObj) {
  var text = String(essence || '').trim();
  var src = sourceObj || {};
  var baseKey = src.key || (cgState.chatId ? ('board_chat:' + cgState.chatId) : ('compressed:' + Date.now()));
  var attKey = baseKey.indexOf('compressed:') === 0 ? baseKey : ('compressed:' + baseKey);
  var validation = cmpState.stats && cmpState.stats.validation ? cmpState.stats.validation : null;
  var item = {
    key: attKey,
    sourceType: src.sourceType || 'compressed',
    sourceId: src.sourceId || baseKey,
    harness: src.harness || cgState.harness || 'cli',
    title: cmpText('压缩精华 · ', 'Compressed · ') + (src.title || baseKey),
    cwd: src.cwd || cgState.cwd || '',
    messageCount: 1,
    useCompressed: true,
    compressedText: text
  };
  if (validation) item.compressed = {validation: validation};
  return item;
}

function cmpAttachToChat(essence, sourceObj) {
  var text = String(essence || '').trim();
  if (!text) {
    logOp(cmpText('请先执行压缩生成精华内容', 'Compress context first'), true);
    return false;
  }
  var item = cmpBuildCompressedAttachment(text, sourceObj);
  cgState.attachments = (cgState.attachments || []).filter(function(a) { return a.key !== item.key; });
  cgState.attachments.push(item);
  if (typeof switchView === 'function' && (!window.state || state.view !== 'chat')) switchView('chat');
  if (typeof cgRenderAttachBar === 'function') cgRenderAttachBar();
  var inp = $('cg-input');
  if (inp) inp.focus();
  logOp(cmpText('已将压缩精华添加到会话，可继续输入指令一起发送', 'Added compressed context to chat composer'));
  return true;
}

function cmpHandoffCompressed() {
  var ed = $('cg-cmp-editor');
  var essence = ((ed ? ed.value : cmpState.compressedText) || '').trim();
  if (!essence) {
    logOp(cmpText('请先执行压缩生成精华内容', 'Compress context first'), true);
    return;
  }
  var harnesses = typeof cgChatHarnesses === 'function' ? cgChatHarnesses().filter(function(h) { return h.available; }) : [];
  var curH = cgState.harness || (typeof cgPickDefaultHarness === 'function' ? cgPickDefaultHarness() : 'codex');
  var hOpts = harnesses.map(function(h) {
    return '<option value="' + esc(h.id) + '"' + (h.id === curH ? ' selected' : '') + '>' + esc(h.label || h.id) + '</option>';
  }).join('');
  var inp = $('cg-input');
  var extraIntent = inp ? inp.value.trim() : '';

  var body =
    '<div class="field"><label>' + esc(cmpText('交接给目标模型 / 客户端', 'Target model / client')) + '</label>' +
      '<select id="cg-cmp-target-h">' + (hOpts || '<option value="' + esc(curH) + '">' + esc(curH) + '</option>') + '</select>' +
    '</div>' +
    '<div class="field" style="margin-top:8px"><label>' + esc(cmpText('附加本轮指令（可选）', 'Additional instruction (optional)')) + '</label>' +
      '<textarea id="cg-cmp-target-inst" rows="2" placeholder="' + esc(cmpText('例如：请基于以上压缩精华继续完成测试与发布', 'e.g. Continue from this compressed handoff and run tests')) + '">' + esc(extraIntent) + '</textarea>' +
    '</div>' +
    '<div class="field" style="margin-top:8px"><label style="display:flex;align-items:center;gap:6px"><input type="checkbox" id="cg-cmp-new-sess" checked> ' +
      esc(cmpText('新建干净会话接收压缩精华（推荐，避免旧会话冗余上下文）', 'Start a fresh session with compressed essence (recommended)')) + '</label></div>';

  openModal(cmpText('压缩精华交接确认', 'Confirm Compressed Handoff'), body, function() {
    var targetH = ($('cg-cmp-target-h') && $('cg-cmp-target-h').value) || curH;
    var inst = ($('cg-cmp-target-inst') && $('cg-cmp-target-inst').value || '').trim();
    var startNew = $('cg-cmp-new-sess') ? $('cg-cmp-new-sess').checked : true;
    var srcTitle = (cgState.detail && cgState.detail.title) || cmpText('当前会话', 'Current Session');
    var attItem = cmpBuildCompressedAttachment(essence, {
      key: cgState.chatId ? ('board_chat:' + cgState.chatId) : '',
      title: srcTitle,
      harness: curH,
      cwd: cgState.cwd || ''
    });
    var finalInst = inst || cmpText('请接手以上压缩精华上下文，先核对工作区现状后继续完成剩余工作并运行验证。', 'Take over from the compressed handoff context, verify the workspace state, and continue the remaining work.');
    if (startNew) {
      cgState.chatId = 0;
      cgPersistChatId(0);
      cgState.detail = null;
      cgState.harness = targetH;
      if (targetH !== curH) cgState.model = '';
    }
    cgSendOrStop(finalInst, [attItem]);
    logOp(cmpText('已将压缩精华交接发送给 ' + targetH, 'Sent compressed handoff to ' + targetH));
  }, cmpText('确认交接并发送', 'Send Handoff'));
}

function cmpHandoffUncompressed() {
  var inp = $('cg-input');
  var text = inp ? inp.value.trim() : '';
  var hasAtt = Array.isArray(cgState.attachments) && cgState.attachments.length > 0;
  if (hasAtt || text) {
    cgSendOrStop();
    logOp(cmpText('已按原始未压缩上下文发起交接', 'Sent uncompressed handoff'));
    return;
  }
  if (cgState.chatId && typeof cgOpenSwitchHarnessModal === 'function') {
    var harnesses = typeof cgChatHarnesses === 'function' ? cgChatHarnesses().filter(function(h) { return h.available && h.id !== cgState.harness; }) : [];
    var target = (harnesses[0] && harnesses[0].id) || cgState.harness;
    cgOpenSwitchHarnessModal(target);
    return;
  }
  logOp(cmpText('请先在左侧/会话池选择会话，或输入交接内容', 'Select a session or enter handoff text first'), true);
}

function openOpenAiProviderModal(editId) {
  cmpLoadProviders(true).then(function() {
    var items = cmpState.providers || [];
    var cur = editId ? items.find(function(x) { return x.id === editId; }) : null;
    if (!cur && items.length && editId !== '__new__') cur = null;

    var listHtml = items.length
      ? items.map(function(p) {
          var badges = (p.isDefaultCompressor ? '<span class="chip green">' + esc(cmpText('默认压缩', 'Default Compressor')) + '</span>' : '') +
            (p.useForChat !== false ? '<span class="chip blue">' + esc(cmpText('对话流式', 'Chat Stream')) + '</span>' : '');
          return '<div class="oai-item' + (cur && cur.id === p.id ? ' active' : '') + '">' +
            '<div class="oai-item-main">' +
              '<div class="oai-item-title">' + esc(p.name) + ' ' + badges + '</div>' +
              '<div class="oai-item-sub">' + esc(p.model + ' · ' + p.baseUrl + ' · ' + cmpTokenMeta(p) + ' · ' + cmpKeyMeta(p)) + '</div>' +
            '</div>' +
            '<div class="oai-item-acts">' +
              (!p.isDefaultCompressor ? '<button type="button" class="btn sm" data-oai-def="' + esc(p.id) + '">' + esc(cmpText('设为默认压缩', 'Set Default')) + '</button>' : '') +
              '<button type="button" class="btn sm" data-oai-edit="' + esc(p.id) + '">' + esc(cmpText('编辑', 'Edit')) + '</button>' +
              '<button type="button" class="btn sm red" data-oai-del="' + esc(p.id) + '">' + esc(cmpText('删', 'Del')) + '</button>' +
            '</div>' +
          '</div>';
        }).join('')
      : '<div class="empty" style="margin-bottom:8px">' + esc(cmpText('暂无已配置的 OpenAI 兼容模型，请在下方新增', 'No OpenAI-compatible models yet. Add one below.')) + '</div>';

    var body =
      '<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">' +
        '<span class="dim" style="font-size:12px">' + esc(cmpText('已配置 ' + items.length + ' 个模型（支持添加多个用于不同压缩/对话场景）', items.length + ' models configured')) + '</span>' +
        '<button type="button" class="btn sm primary" id="oai-new-btn">+ ' + esc(cmpText('新增模型', 'Add Model')) + '</button>' +
      '</div>' +
      '<div class="oai-list">' + listHtml + '</div>' +
      '<div class="oai-form">' +
        '<input type="hidden" id="oai-id" value="' + esc(cur ? cur.id : '') + '">' +
        '<div><label>' + esc(cmpText('配置名称', 'Display Name')) + '</label><input id="oai-name" value="' + esc(cur ? cur.name : '') + '" placeholder="DeepSeek V4.1 / GPT-4o"></div>' +
        '<div><label>' + esc(cmpText('模型 ID', 'Model ID')) + '</label><input id="oai-model" value="' + esc(cur ? cur.model : '') + '" placeholder="deepseek-chat / gpt-4o-mini"></div>' +
        '<div class="full"><label>' + esc(cmpText('API Base URL（兼容 OpenAI /v1/chat/completions）', 'API Base URL')) + '</label><input id="oai-url" value="' + esc(cur ? cur.baseUrl : '') + '" placeholder="https://api.deepseek.com/v1 或 http://127.0.0.1:8000/v1"></div>' +
        '<div class="full"><label>' + esc(cmpText('API Key（保存后永久保留在网关本机；留空则继续沿用原密钥）', 'API Key (stored permanently on this gateway; leave blank to keep the existing key)')) + '</label><input id="oai-key" type="password" value="" placeholder="' + esc(cur && cur.hasApiKey ? cur.apiKeyMasked : 'sk-...') + '"></div>' +
        '<div><label>' + esc(cmpText('温度 (Temperature)', 'Temperature')) + '</label><input id="oai-temp" type="number" step="0.1" min="0" max="2" value="' + esc(cur ? cur.temperature : 0.2) + '"></div>' +
        '<div><label>' + esc(cmpText('单次输出 Token 预算（默认 25K）', 'Output Token Budget (default 25K)')) + '</label><input id="oai-maxtok" type="number" min="128" max="' + CMP_TOKEN_DEFAULTS.outputMax + '" step="1" value="' + esc(cur ? cur.maxTokens : CMP_TOKEN_DEFAULTS.output) + '"></div>' +
        '<div><label>' + esc(cmpText('模型上下文窗口 Token（支持 1M+）', 'Context Window Tokens (1M+ ready)')) + '</label><input id="oai-context" type="number" min="4096" max="' + CMP_TOKEN_DEFAULTS.contextMax + '" step="1" value="' + esc(cur ? cur.contextTokens : CMP_TOKEN_DEFAULTS.context) + '"></div>' +
        '<div class="full oai-checks">' +
          '<label><input type="checkbox" id="oai-stream"' + (!cur || cur.stream !== false ? ' checked' : '') + '> ' + esc(cmpText('启用流式输入/输出 (SSE)', 'Enable Streaming (SSE)')) + '</label>' +
          '<label><input type="checkbox" id="oai-chat"' + (!cur || cur.useForChat !== false ? ' checked' : '') + '> ' + esc(cmpText('用于 AI 对话交接', 'Use in AI Chat')) + '</label>' +
          '<label><input type="checkbox" id="oai-comp"' + (!cur || cur.useForCompression !== false ? ' checked' : '') + '> ' + esc(cmpText('用于上下文压缩', 'Use for Compression')) + '</label>' +
          '<label><input type="checkbox" id="oai-def"' + (cur && cur.isDefaultCompressor ? ' checked' : '') + '> ' + esc(cmpText('设为默认压缩模型', 'Default Compressor')) + '</label>' +
        '</div>' +
        '<div class="full" style="display:flex;gap:8px;align-items:center">' +
          '<button type="button" class="btn sm" id="oai-test-btn">' + esc(cmpText('测试流式连通性', 'Test Stream Connection')) + '</button>' +
          '<span id="oai-test-res" class="dim" style="font-size:11.5px"></span>' +
        '</div>' +
      '</div>';

    openModal(cmpText('OpenAI 兼容 API 大模型配置', 'OpenAI-Compatible API Models'), body, function() {
      var payload = {
        id: ($('oai-id') && $('oai-id').value) || '',
        name: ($('oai-name') && $('oai-name').value || '').trim(),
        model: ($('oai-model') && $('oai-model').value || '').trim(),
        baseUrl: ($('oai-url') && $('oai-url').value || '').trim(),
        apiKey: ($('oai-key') && $('oai-key').value || '').trim(),
        temperature: parseFloat(($('oai-temp') && $('oai-temp').value) || '0.2'),
        maxTokens: parseInt(($('oai-maxtok') && $('oai-maxtok').value) || String(CMP_TOKEN_DEFAULTS.output), 10),
        contextTokens: parseInt(($('oai-context') && $('oai-context').value) || String(CMP_TOKEN_DEFAULTS.context), 10),
        stream: $('oai-stream') ? $('oai-stream').checked : true,
        useForChat: $('oai-chat') ? $('oai-chat').checked : true,
        useForCompression: $('oai-comp') ? $('oai-comp').checked : true,
        isDefaultCompressor: $('oai-def') ? $('oai-def').checked : false
      };
      if (!payload.baseUrl || !payload.model) {
        logOp(cmpText('请填写 Base URL 和模型 ID', 'Base URL and Model ID are required'), true);
        return false;
      }
      postBoard('openai-providers/save', payload).then(function(res) {
        var b = res.body || {};
        if (res.ok && b.ok) {
          cmpState.providers = b.items || [];
          cmpState.loaded = true;
          if (b.provider && b.provider.id) cmpState.selectedProviderId = b.provider.id;
          cmpRenderPanel();
          if (typeof gwUpdateSettingsBadge === 'function') gwUpdateSettingsBadge();
          if (typeof gwSettingsRender === 'function' && typeof state !== 'undefined' && state.view === 'settings') gwSettingsRender();
          if (typeof refreshAll === 'function') refreshAll();
          logOp(b.message || cmpText('API 模型配置已保存', 'API model saved'));
        } else {
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      });
    }, cmpText('保存配置', 'Save Model'));
  });
}

(function cmpBindEvents() {
  document.addEventListener('click', function(ev) {
    var t = ev.target;
    if (!t || !t.closest) return;
    if (t.closest('#btn-config-openai-api')) {
      if (typeof switchView === 'function' && document.getElementById('view-settings')) { switchView('settings'); return; }
      openOpenAiProviderModal(); return;
    }
    if (t.closest('#cg-cmp-cfg-btn')) { openOpenAiProviderModal(); return; }
    if (t.closest('#cg-cmp-instant')) { cmpStartStream('instant'); return; }
    if (t.closest('#cg-cmp-start')) { cmpStartStream('api'); return; }
    if (t.closest('#cg-cmp-stop')) { cmpStopStream(); return; }
    if (t.closest('#cg-cmp-append-missing')) {
      var missing = (cmpState.stats && cmpState.stats.validation && cmpState.stats.validation.missingFacts) || [];
      if (missing.length) {
        var edM = $('cg-cmp-editor');
        var curTxt = ((edM ? edM.value : cmpState.compressedText) || '').trim();
        var appendBlock = '\n\n## 补充关键事实（防遗漏）\n' + missing.map(function(f) {
          return '- [' + (f.kind || 'fact') + '] `' + String(f.text || '') + '`';
        }).join('\n');
        cmpState.compressedText = curTxt + appendBlock;
        if (edM) edM.value = cmpState.compressedText;
        logOp(cmpText('已将缺失关键事实追加到交接末尾', 'Appended missing critical facts'));
      }
      return;
    }
    if (t.closest('#cg-cmp-attach-chat')) {
      var edEl = $('cg-cmp-editor');
      cmpAttachToChat(edEl ? edEl.value : cmpState.compressedText, {
        key: cgState.chatId ? ('board_chat:' + cgState.chatId) : '',
        title: (cgState.detail && cgState.detail.title) || cmpText('当前会话', 'Current Session'),
        harness: cgState.harness || ''
      });
      return;
    }
    if (t.closest('#cg-cmp-handoff-go')) { cmpHandoffCompressed(); return; }
    if (t.closest('#cg-cmp-handoff-raw')) { cmpHandoffUncompressed(); return; }
    if (t.closest('#cg-cmp-copy')) {
      var ed = $('cg-cmp-editor');
      var txt = (ed ? ed.value : cmpState.compressedText) || '';
      if (txt && navigator.clipboard) navigator.clipboard.writeText(txt);
      logOp(cmpText('已复制压缩精华到剪贴板', 'Copied compressed essence'));
      return;
    }
    if (t.closest('#cg-cmp-clear')) {
      cmpState.compressedText = '';
      cmpState.stats = null;
      cmpState.progress = 0;
      cmpState.error = '';
      cmpRenderPanel();
      return;
    }
    var mBtn = t.closest('[data-cmp-mode]');
    if (mBtn && !cmpState.compressing) {
      cmpState.mode = mBtn.getAttribute('data-cmp-mode') || 'balanced';
      cmpRenderPanel();
      return;
    }
    var editBtn = t.closest('[data-oai-edit]');
    if (editBtn) { openOpenAiProviderModal(editBtn.getAttribute('data-oai-edit')); return; }
    if (t.closest('#oai-new-btn')) { openOpenAiProviderModal('__new__'); return; }
    var defBtn = t.closest('[data-oai-def]');
    if (defBtn) {
      postBoard('openai-providers/default-compressor', {id: defBtn.getAttribute('data-oai-def')}).then(function(res) {
        if (res.ok && res.body && res.body.ok) {
          cmpState.providers = res.body.items || [];
          cmpRenderPanel();
          openOpenAiProviderModal();
        }
      });
      return;
    }
    var delBtn = t.closest('[data-oai-del]');
    if (delBtn) {
      postBoard('openai-providers/delete', {id: delBtn.getAttribute('data-oai-del')}).then(function(res) {
        if (res.ok && res.body && res.body.ok) {
          cmpState.providers = res.body.items || [];
          cmpRenderPanel();
          if (typeof gwUpdateSettingsBadge === 'function') gwUpdateSettingsBadge();
          if (typeof gwSettingsRender === 'function' && typeof state !== 'undefined' && state.view === 'settings') gwSettingsRender();
          if (typeof refreshAll === 'function') refreshAll();
          openOpenAiProviderModal();
        }
      });
      return;
    }
    if (t.closest('#oai-test-btn')) {
      var stEl = $('oai-test-res');
      if (stEl) stEl.textContent = cmpText('正在测试流式连通性…', 'Testing streaming connection…');
      postBoard('openai-providers/test', {
        id: ($('oai-id') && $('oai-id').value) || '',
        baseUrl: ($('oai-url') && $('oai-url').value || '').trim(),
        model: ($('oai-model') && $('oai-model').value || '').trim(),
        apiKey: ($('oai-key') && $('oai-key').value || '').trim(),
        stream: $('oai-stream') ? $('oai-stream').checked : true
      }).then(function(res) {
        var b = res.body || {};
        if (stEl) {
          stEl.style.color = (res.ok && b.ok) ? '#10b981' : '#ef4444';
          stEl.textContent = (res.ok && b.ok)
            ? cmpText('连通成功 · ' + b.latencyMs + 'ms · ' + b.streamChunks + ' chunks · 回复: ' + b.reply, 'OK · ' + b.latencyMs + 'ms · ' + b.streamChunks + ' chunks')
            : (b.error || ('HTTP ' + res.status));
        }
      });
    }
  });
  document.addEventListener('change', function(ev) {
    var t = ev.target;
    if (!t) return;
    if (t.id === 'cg-cmp-provider') {
      cmpState.selectedProviderId = t.value;
      try { localStorage.setItem('allharness.cockpit.cmpProvider', t.value); } catch (e) {}
    } else if (t.id === 'cg-cmp-inc-chat') { cmpState.includeCurrentChat = !!t.checked; }
    else if (t.id === 'cg-cmp-inc-att') { cmpState.includeAttachments = !!t.checked; }
    else if (t.id === 'cg-cmp-inc-int') { cmpState.includeIntent = !!t.checked; }
  });
})();

function openCardCompressModal(sourceObj, compressKind) {
  sourceObj = sourceObj || {};
  var skey = String(sourceObj.key || '').trim();
  if (!skey) return;
  var gs = (typeof gwGetSettings === 'function') ? gwGetSettings() : {};
  var initKind = compressKind === 'full' ? 'full' : (compressKind === 'handoff' ? 'handoff' : (gs.compressKind === 'full' ? 'full' : 'handoff'));
  var initMode = gs.compressMode || 'balanced';
  cmpLoadProviders(false).then(function() {
    var compProviders = (cmpState.providers || []).filter(function(p) { return p.useForCompression !== false; });
    var harnesses = ((state.harnesses && state.harnesses.items) || []).filter(function(h) { return h.available && h.kind === 'cli'; });
    var prefBackend = gs.pinnedBackend || 'auto';
    var defaultBackend = prefBackend === 'cli'
      ? (harnesses.length ? 'cli' : 'api')
      : (prefBackend === 'api' ? 'api' : (compProviders.length ? 'api' : (harnesses.length ? 'cli' : 'api')));
    var prefCli = gs.pinnedCliHarness || '';
    var provOpts = compProviders.length
      ? compProviders.map(function(p) {
          return '<option value="' + esc(p.id) + '"' + (p.id === cmpState.selectedProviderId ? ' selected' : '') + '>' + esc(p.name + ' · ' + p.model) + '</option>';
        }).join('')
      : '<option value="">' + esc(cmpText('暂无已配置 API 模型（可点击下方配置或改用 CLI）', 'No API models configured')) + '</option>';
    var cliOpts = harnesses.length
      ? harnesses.map(function(h) {
          return '<option value="' + esc(h.id) + '"' + (prefCli && h.id === prefCli ? ' selected' : '') + '>' + esc((h.label || h.id) + (h.effectiveModel ? ' · ' + h.effectiveModel : '')) + '</option>';
        }).join('')
      : '<option value="">' + esc(cmpText('未检测到可用 CLI 客户端', 'No local CLI detected')) + '</option>';

    var body =
      '<div class="oai-form">' +
        '<div class="full" style="font-size:12px;padding:8px 10px;border-radius:8px;background:var(--surface-2,rgba(0,0,0,.04))">' +
          '<b>' + esc(sourceObj.title || skey) + '</b>' +
          '<div class="dim mono" style="margin-top:3px">' + esc(skey + (sourceObj.messageCount ? (' · ' + sourceObj.messageCount + ' 条原始消息（压缩后将保留原始上下文并绑定摘要）') : '')) + '</div>' +
        '</div>' +
        '<div><label>' + esc(cmpText('压缩模式', 'Compression Type')) + '</label><select id="ccmp-kind">' +
          '<option value="handoff"' + (initKind === 'handoff' ? ' selected' : '') + '>' + esc(cmpText('交接压缩（提炼目标/落点/下一步）', 'Handoff Compress')) + '</option>' +
          '<option value="full"' + (initKind === 'full' ? ' selected' : '') + '>' + esc(cmpText('全文压缩（高保真完整对话摘要）', 'Full Context Compress')) + '</option>' +
        '</select></div>' +
        '<div><label>' + esc(cmpText('压缩精度', 'Detail Level')) + '</label><select id="ccmp-mode">' +
          '<option value="compact"' + (initMode === 'compact' ? ' selected' : '') + '>' + esc(cmpText('精简速览', 'Compact')) + '</option>' +
          '<option value="balanced"' + (initMode === 'balanced' ? ' selected' : '') + '>' + esc(cmpText('均衡精准', 'Balanced')) + '</option>' +
          '<option value="detailed"' + (initMode === 'detailed' ? ' selected' : '') + '>' + esc(cmpText('细节保留', 'Detailed')) + '</option>' +
        '</select></div>' +
        '<div class="full"><label>' + esc(cmpText('压缩引擎', 'Compressor Engine')) + '</label>' +
          '<div style="display:flex;gap:14px;align-items:center;flex-wrap:wrap">' +
            '<label class="ccmp-radio-opt"><input type="radio" name="ccmp-backend" value="api"' + (defaultBackend === 'api' ? ' checked' : '') + '> <span>' + esc(cmpText('大模型 API（OpenAI 兼容）', 'Model API')) + '</span></label>' +
            '<label class="ccmp-radio-opt"><input type="radio" name="ccmp-backend" value="cli"' + (defaultBackend === 'cli' ? ' checked' : '') + '> <span>' + esc(cmpText('客户端 CLI（本地免 API Key）', 'Local CLI')) + '</span></label>' +
            '<button type="button" class="btn sm" id="ccmp-open-api-cfg">' + gatewayIcon('model') + esc(cmpText('配置模型 API', 'Configure API')) + '</button>' +
          '</div>' +
        '</div>' +
        '<div class="full" id="ccmp-api-row"' + (defaultBackend === 'cli' ? ' style="display:none"' : '') + '><label>' + esc(cmpText('选择 API 模型', 'API Model')) + '</label><select id="ccmp-provider">' + provOpts + '</select></div>' +
        '<div class="full" id="ccmp-cli-row"' + (defaultBackend === 'api' ? ' style="display:none"' : '') + '><label>' + esc(cmpText('选择客户端 CLI', 'Client CLI')) + '</label><select id="ccmp-cli">' + cliOpts + '</select></div>' +
        '<div class="full"><label>' + esc(cmpText('补充关注重点（可选）', 'Focus instruction (optional)')) + '</label><input id="ccmp-intent" placeholder="' + esc(cmpText('例如：重点保留接口变更与未解决报错', 'e.g. keep API changes and open errors')) + '"></div>' +
        '<div class="full" id="ccmp-stream-box" style="display:none;margin-top:4px">' +
          '<div style="display:flex;justify-content:space-between;font-size:11.5px;margin-bottom:4px"><span id="ccmp-stream-msg"></span><span id="ccmp-stream-pct">0%</span></div>' +
          '<div class="cg-cmp-bar"><div class="cg-cmp-bar-fill streaming" id="ccmp-stream-fill" style="width:0%"></div></div>' +
          '<pre id="ccmp-stream-out" style="margin-top:8px;max-height:220px;overflow:auto;padding:8px 10px;border-radius:8px;background:var(--surface-2,rgba(0,0,0,.04));font-size:12px;white-space:pre-wrap;word-break:break-word"></pre>' +
          '<div style="display:flex;justify-content:flex-end;gap:6px;margin-top:8px">' +
            '<button type="button" class="btn sm" id="ccmp-bg-hide" style="display:none">' + esc(cmpText('后台继续（不打断操作）', 'Continue in background')) + '</button>' +
            '<button type="button" class="btn sm primary" id="ccmp-attach-chat" style="display:none">+ ' + esc(cmpText('添加到当前会话（输入后一起发送）', 'Add to Chat Composer')) + '</button>' +
          '</div>' +
        '</div>' +
      '</div>';

    openModal(cmpText('压缩并绑定上下文', 'Compress & Bind Context'), body, function() {
      var checked = document.querySelector('input[name="ccmp-backend"]:checked');
      var backend = checked ? checked.value : defaultBackend;
      var payload = {
        sourceKey: skey,
        taskId: num(sourceObj.taskId || cgState.taskId || 0),
        compressKind: ($('ccmp-kind') && $('ccmp-kind').value) || initKind,
        mode: ($('ccmp-mode') && $('ccmp-mode').value) || 'balanced',
        backend: backend,
        providerId: ($('ccmp-provider') && $('ccmp-provider').value) || '',
        cliHarness: ($('ccmp-cli') && $('ccmp-cli').value) || '',
        userIntent: ($('ccmp-intent') && $('ccmp-intent').value || '').trim(),
        cwd: sourceObj.cwd || ''
      };
      var box = $('ccmp-stream-box');
      var msgEl = $('ccmp-stream-msg');
      var pctEl = $('ccmp-stream-pct');
      var fillEl = $('ccmp-stream-fill');
      var outEl = $('ccmp-stream-out');
      var bgBtn = $('ccmp-bg-hide');
      if (box) box.style.display = '';
      if (outEl) outEl.textContent = '';
      if (bgBtn) {
        bgBtn.style.display = '';
        bgBtn.onclick = function() {
          var mr = $('modal-root');
          if (mr) { mr.classList.remove('open'); mr.innerHTML = ''; }
          if (typeof toast === 'function') toast(cmpText('压缩已在后台继续，完成后将自动绑定并提示', 'Compaction continuing in background'));
        };
      }
      cmpState.cardJobs[skey] = { status: 'running', pct: 5 };

      if (backend === 'api') {
        if (msgEl) msgEl.textContent = cmpText('正在连接大模型流式压缩并绑定…', 'Streaming compression…');
        var acc = '';
        fetch('/_board/api/context/compress/stream', {
          method: 'POST',
          headers: Object.assign({'Content-Type': 'application/json'}, headers()),
          body: JSON.stringify(payload)
        }).then(function(resp) {
          if (!resp.ok || !resp.body) throw new Error('HTTP ' + resp.status);
          var reader = resp.body.getReader();
          var dec = new TextDecoder('utf-8');
          var buf = '';
          var curEv = '';
          function pump() {
            return reader.read().then(function(chunk) {
              if (chunk.done) return;
              buf += dec.decode(chunk.value, {stream: true});
              var lines = buf.split(/\r?\n/);
              buf = lines.pop() || '';
              lines.forEach(function(line) {
                if (line.indexOf('event:') === 0) {
                  curEv = line.slice(6).trim();
                } else if (line.indexOf('data:') === 0) {
                  try {
                    var data = JSON.parse(line.slice(5).trim() || '{}');
                    if (curEv === 'stage') {
                      if (msgEl && data.message) msgEl.textContent = data.message;
                      if (pctEl && data.progress != null) pctEl.textContent = data.progress + '%';
                      if (fillEl && data.progress != null) fillEl.style.width = data.progress + '%';
                    } else if (curEv === 'delta') {
                      acc += (data.delta || '');
                      if (outEl) { outEl.textContent = acc; outEl.scrollTop = outEl.scrollHeight; }
                      if (pctEl && data.progress != null) pctEl.textContent = data.progress + '%';
                      if (fillEl && data.progress != null) fillEl.style.width = data.progress + '%';
                    } else if (curEv === 'done') {
                      cmpState.cardJobs[skey] = { status: 'done', pct: 100 };
                      if (bgBtn && bgBtn.isConnected) bgBtn.style.display = 'none';
                      if (pctEl && pctEl.isConnected) pctEl.textContent = '100%';
                      if (fillEl && fillEl.isConnected) { fillEl.style.width = '100%'; fillEl.classList.remove('streaming'); }
                      if (msgEl && msgEl.isConnected) msgEl.textContent = cmpText('压缩完成并已绑定（-' + data.reductionPct + '%，' + data.rawChars + '→' + data.compressedChars + '字）', 'Compressed & bound (-' + data.reductionPct + '%)');
                      var hit = (cgState.sources || []).find(function(x) { return x.key === skey; });
                      if (hit) hit.compressed = data.compressed;
                      if (typeof cgRenderSources === 'function') cgRenderSources();
                      if (typeof toast === 'function' && (!box || !box.isConnected)) {
                        toast(cmpText('后台压缩完成并已绑定（-' + data.reductionPct + '%）', 'Background compression bound (-' + data.reductionPct + '%)'));
                      }
                      var attBtn = $('ccmp-attach-chat');
                      if (attBtn) {
                        attBtn.style.display = '';
                        attBtn.onclick = function() {
                          var txt = (outEl && outEl.textContent) || (data.compressed && data.compressed.compressedText) || acc;
                          if (cmpAttachToChat(txt, sourceObj)) {
                            var mr = $('modal-root');
                            if (mr) { mr.classList.remove('open'); mr.innerHTML = ''; }
                          }
                        };
                      }
                      logOp(cmpText('流式压缩完成并已绑定到原始上下文（-' + data.reductionPct + '%）', 'Stream compressed & bound (-' + data.reductionPct + '%)'));
                    } else if (curEv === 'error') {
                      if (msgEl) msgEl.textContent = data.error || 'Error';
                      logOp(data.error || 'Compression failed', true);
                    }
                  } catch (e) {}
                }
              });
              return pump();
            });
          }
          return pump();
        }).catch(function(err) {
          if (msgEl) msgEl.textContent = (err && err.message) || 'Stream error';
          logOp((err && err.message) || 'Stream error', true);
        });
        return false;
      }

      if (msgEl) msgEl.textContent = cmpText('正在通过客户端 CLI 压缩并绑定…', 'Compressing via CLI…');
      postBoard('context/compress', payload, 120000).then(function(res) {
        var b = res.body || {};
        if (res.ok && b.ok) {
          if (pctEl) pctEl.textContent = '100%';
          if (fillEl) { fillEl.style.width = '100%'; fillEl.classList.remove('streaming'); }
          if (outEl) outEl.textContent = b.compressedText || '';
          if (msgEl) msgEl.textContent = cmpText('压缩完成并已绑定（-' + b.reductionPct + '%）', 'Compressed & bound (-' + b.reductionPct + '%)');
          var hit = (cgState.sources || []).find(function(x) { return x.key === skey; });
          if (hit) hit.compressed = b.compressed;
          if (typeof cgRenderSources === 'function') cgRenderSources();
          var attBtn = $('ccmp-attach-chat');
          if (attBtn) {
            attBtn.style.display = '';
            attBtn.onclick = function() {
              var txt = (outEl && outEl.textContent) || b.compressedText || '';
              if (cmpAttachToChat(txt, sourceObj)) {
                var mr = $('modal-root');
                if (mr) { mr.classList.remove('open'); mr.innerHTML = ''; }
              }
            };
          }
          logOp(cmpText('压缩完成并已绑定到原始上下文（-' + b.reductionPct + '%，' + b.rawChars + '→' + b.compressedChars + '字）', 'Compressed & bound (-' + b.reductionPct + '%)'));
        } else {
          if (msgEl) msgEl.textContent = b.error || ('HTTP ' + res.status);
          logOp(b.error || ('HTTP ' + res.status), true);
        }
      });
      return false;
    }, cmpText('开始压缩并绑定', 'Compress & Bind'), true);

    setTimeout(function() {
      var radios = document.querySelectorAll('input[name="ccmp-backend"]');
      radios.forEach(function(r) {
        r.onchange = function() {
          var isCli = r.value === 'cli' && r.checked;
          if ($('ccmp-api-row')) $('ccmp-api-row').style.display = isCli ? 'none' : '';
          if ($('ccmp-cli-row')) $('ccmp-cli-row').style.display = isCli ? '' : 'none';
        };
      });
      var cfgBtn = $('ccmp-open-api-cfg');
      if (cfgBtn) cfgBtn.onclick = function() { openOpenAiProviderModal(); };
    }, 0);
  });
}
