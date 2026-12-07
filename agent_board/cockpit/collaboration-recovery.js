/* Multi-Agent Collaboration · 使用者级诊断恢复与去重模块 (MasRecovery) */
(function(){
'use strict';

function tr(zh, en){
  return (typeof state !== 'undefined' && state && state.lang === 'en') ? en : zh;
}

function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

function shortText(s, n){
  s = String(s || '').replace(/\s+/g, ' ').trim();
  return s.length > n ? s.slice(0, n - 1) + '…' : s;
}

function cleanRawNoise(raw){
  return String(raw || '').replace(/（[^）]*会话\s*#\d+[^）]*）/g, '').trim();
}

var _pendingResend = { key: '', until: 0 };

function keptStepsCount(run){
  if (!run) return 0;
  if (typeof run.keptStepsCount === 'number') return Math.max(0, run.keptStepsCount);
  if (run.errorMeta && typeof run.errorMeta.keptSteps === 'number') return Math.max(0, run.errorMeta.keptSteps);
  return run.calls ? Object.keys(run.calls).length : 0;
}

function stepLabel(stepKey){
  var s = String(stepKey || '');
  if (!s) return '';
  if (s === 'review' || s.indexOf('review:') === 0 || s === 'direct-review') return tr('独立审计', 'Review');
  if (s === 'clarify' || s.indexOf('clarify:') === 0) return tr('需求澄清', 'Clarify');
  if (s === 'synthesize') return tr('汇总交付', 'Synthesis');
  if (s.indexOf('repair') === 0) return tr('定向返工', 'Repair');
  if (s.indexOf('task:') === 0) return tr('子任务执行', 'Task');
  return s;
}

function formatDiagnostic(run, detail, msg){
  var meta = (msg && msg.errorMeta) || (run && run.errorMeta) || null;
  var kept = keptStepsCount(run);
  var raw = (meta && meta.raw) || (run && (run.errorRaw || run.error)) || (msg && msg.text) || '';
  var kind = (meta && meta.code) || (msg && msg.errorKind) || (run && run.errorKind) || '';
  var who = (meta && (meta.expertName || meta.expertId)) || '';
  var stLbl = stepLabel((meta && meta.stepKey) || (run && run.phase) || '');
  var title = (meta && meta.title) || tr('当前步骤执行中断', 'Step interrupted');
  var summary = (meta && meta.summary) || cleanRawNoise(raw) || tr('执行意外中断，可重跑本步或补充提示继续', 'Execution interrupted; retry this step or resume with a hint');
  var lastTool = (meta && meta.lastFailedTool) || '';
  var lastErr = (meta && meta.lastErrorLine) || '';
  if (!who && msg && msg.agentId && detail && detail.team) {
    var exp = detail.team[msg.agentId];
    if (exp && exp.name) who = exp.name;
  }
  return {
    code: kind,
    title: title,
    summary: summary,
    who: who,
    stepLabel: stLbl,
    keptSteps: kept,
    lastTool: lastTool,
    lastErr: lastErr,
    pivotAttempted: !!(meta && meta.pivotAttempted) || !!(run && run.pivotEvents && run.pivotEvents.length),
    raw: String(raw || '').trim()
  };
}

function resumeBtnLabel(run, diag){
  if (run && window.MasCompaction && MasCompaction.isBudgetExhausted(run)) {
    return tr('⚡ 压缩并继续', '⚡ Compact & resume');
  }
  if (run && window.MasLease && MasLease.isBudgetExhausted(run)) {
    return tr('续租 +15m 并继续', 'Extend +15m & resume');
  }
  if (run && run.status === 'rejected') {
    return diag.keptSteps > 0
      ? tr('定向补齐继续（保留 ' + diag.keptSteps + ' 步）', 'Targeted repair (' + diag.keptSteps + ' kept)')
      : tr('定向补齐继续', 'Targeted repair & resume');
  }
  if (run && run.status === 'interrupted') {
    return diag.keptSteps > 0
      ? tr('从断点继续（保留 ' + diag.keptSteps + ' 步）', 'Resume (' + diag.keptSteps + ' kept)')
      : tr('从断点继续', 'Resume checkpoint');
  }
  return diag.keptSteps > 0
    ? tr('重跑本步（保留 ' + diag.keptSteps + ' 步）', 'Retry step (' + diag.keptSteps + ' kept)')
    : tr('重跑本步', 'Retry step');
}

function confirmDestructiveResend(key, btn, kept, runFn){
  var k = String(key || 'latest');
  var now = Date.now();
  if (_pendingResend.key !== k || now >= _pendingResend.until) {
    _pendingResend = { key: k, until: now + 3500 };
    var prevHtml = btn.innerHTML;
    btn.classList.add('is-confirm-danger');
    var warnTxt = kept > 0
      ? tr('确认回退？（将丢弃已保留 ' + kept + ' 步）', 'Confirm? (drops ' + kept + ' kept steps)')
      : tr('确认回退重发？', 'Confirm rollback?');
    btn.innerHTML = '<span>' + esc(warnTxt) + '</span>';
    setTimeout(function(){
      if (_pendingResend.key === k && Date.now() >= _pendingResend.until) {
        _pendingResend = { key: '', until: 0 };
        if (btn && btn.isConnected) {
          btn.classList.remove('is-confirm-danger');
          btn.innerHTML = prevHtml;
        }
      }
    }, 3550);
    return false;
  }
  _pendingResend = { key: '', until: 0 };
  btn.classList.remove('is-confirm-danger');
  if (typeof runFn === 'function') return runFn();
  return true;
}

function renderErrorCard(m, ctx, c){
  var latestRun = c && c.detail && c.detail.runs && c.detail.runs[0];
  var diag = formatDiagnostic(latestRun, c && c.detail, m);
  var stamp = (window.MasUnread && MasUnread.formatMsgTime) ? MasUnread.formatMsgTime(m.createdAt) : new Date(m.createdAt * 1000).toLocaleTimeString();
  var seqAttr = ' data-seq="' + esc(m.seq) + '"';
  var keptBadge = diag.keptSteps > 0
    ? '<span class="mas-rec-kept">' + esc(tr('已保留前 ' + diag.keptSteps + ' 步产出', diag.keptSteps + ' prior steps kept')) + '</span>'
    : '';
  var stageTag = (diag.stepLabel || diag.who)
    ? '<span class="mas-rec-stage">' + esc([diag.stepLabel, diag.who].filter(Boolean).join(' · ')) + '</span>'
    : '';
  var toolLine = diag.lastTool
    ? '<div class="mas-rec-tool"><strong>' + esc(tr('最近受阻工具：', 'Last blocked tool: ')) + '</strong><code>' + esc(shortText(diag.lastTool, 96)) + '</code>' + (diag.lastErr ? ' <span class="mas-rec-tool-err">→ ' + esc(shortText(diag.lastErr, 96)) + '</span>' : '') + '</div>'
    : '';
  var rawFold = (diag.raw && diag.raw !== diag.summary)
    ? '<details class="mas-rec-raw"><summary>' + esc(tr('查看原始报错详情', 'Raw error details')) + '</summary><pre>' + esc(diag.raw) + '</pre></details>'
    : '';
  var hoCnt = (latestRun && latestRun.handoffEvents && latestRun.handoffEvents.length) || 0;
  var badgeMeta = hoCnt > 0 ? '<span class="mas-rec-stage">' + esc(tr('已交棒 ' + hoCnt + ' 次', hoCnt + ' handoffs')) + '</span>' : '';
  var resumeLbl = resumeBtnLabel(latestRun, diag);
  var foot = '<div class="mas-msg-foot mas-rec-foot">'
    + (ctx.isLatestError ? '<button type="button" class="mas-act-btn primary" data-mas="resume-direct" title="' + esc(tr('保留前序成果并继续执行当前受阻步骤', 'Keep prior steps and continue')) + '">' + c.masIcon('send') + '<span>' + esc(resumeLbl) + '</span></button>' : '')
    + (ctx.isLatestError ? '<button type="button" class="mas-act-btn" data-mas="resume-with-hint" title="' + esc(tr('给专家补一句操作提示后从断点继续', 'Add a hint for the specialist and resume')) + '">' + c.masIcon('edit') + '<span>' + esc(tr('补提示继续', 'Resume with hint')) + '</span></button>' : '')
    + (ctx.isLatestError ? '<button type="button" class="mas-act-btn" data-mas="fork-step-modal" title="' + esc(tr('保留前序成果并切换另一位异构专家重跑本步', 'Keep prior steps and switch specialist')) + '"><span>' + esc(tr('换专家重跑', 'Switch expert')) + '</span></button>' : '')
    + (ctx.hasPrevUser ? '<button type="button" class="mas-act-btn mas-rec-danger-btn" data-mas="regen-msg"' + seqAttr + ' title="' + esc(tr('回退到上一条用户消息并从头重发（会丢弃本轮产出）', 'Rollback to last prompt and resend from scratch')) + '">' + c.masIcon('resend') + '<span>' + esc(tr('回退重发', 'Rollback & resend')) + '</span></button>' : '')
    + '<button type="button" class="mas-act-btn is-icon" data-mas="copy-msg"' + seqAttr + ' title="' + esc(tr('复制错误详情', 'Copy error details')) + '" aria-label="' + esc(tr('复制错误详情', 'Copy error details')) + '">' + c.masIcon('copy') + '</button>'
    + '</div>';
  return '<article class="mas-message mas-system"><div class="mas-system-card is-error mas-rec-card">'
    + '<header><strong>' + esc(tr('调度器', 'Scheduler')) + '</strong><span class="mas-step-pill">' + esc(diag.title) + '</span>' + stageTag + badgeMeta + keptBadge + '<time>' + esc(stamp) + '</time></header>'
    + '<div class="mas-system-text"><p class="mas-rec-summary">' + esc(diag.summary) + '</p>' + toolLine + rawFold + '</div>'
    + foot
    + '</div></article>';
}

function syncFailedBar(failBar, run, detail){
  if (!failBar) return;
  if (!run) {
    failBar.hidden = true;
    return;
  }
  var isInterrupted = run.status === 'interrupted';
  var isRejected = run.status === 'rejected';
  failBar.hidden = false;
  failBar.classList.toggle('is-interrupted', isInterrupted || isRejected);
  var diag = formatDiagnostic(run, detail, null);
  var errSpan = failBar.querySelector('.mas-failed-msg');
  if (errSpan) {
    var shortAnchor = isRejected
      ? tr('独立审计未通过 · 可保留成果定向补齐', 'Review rejected · targeted repair available')
      : (diag.stepLabel
        ? tr('上轮在「' + diag.stepLabel + '」中断', 'Stopped at ' + diag.stepLabel)
        : (isInterrupted ? tr('执行已中断', 'Interrupted') : tr('上轮执行中断', 'Last run stopped')));
    if (diag.keptSteps > 0) shortAnchor += tr(' · 已保留 ' + diag.keptSteps + ' 步', ' · ' + diag.keptSteps + ' kept');
    errSpan.textContent = shortAnchor;
    errSpan.title = diag.summary;
  }
  var actions = failBar.querySelector('.mas-continue-actions');
  if (actions) {
    var resumeLbl = resumeBtnLabel(run, diag);
    var actSig = [run.id || '', run.status || '', diag.keptSteps, shortAnchor, resumeLbl].join('|');
    if (actions.dataset.recSig !== actSig) {
      actions.dataset.recSig = actSig;
      actions.innerHTML = ''
        + '<button type="button" class="btn sm primary" data-mas="resume-direct">' + esc(resumeLbl) + '</button>'
        + '<button type="button" class="btn sm" data-mas="resume-with-hint">' + esc(tr('补提示继续', 'Resume w/ hint')) + '</button>'
        + '<button type="button" class="btn sm" data-mas="fork-step-modal">' + esc(tr('换专家', 'Switch')) + '</button>'
        + '<button type="button" class="btn sm mas-rec-danger-btn" data-mas="resend-latest">' + esc(tr('回退重发', 'Rollback & resend')) + '</button>';
    }
  }
}

function formatBannerBlocker(sum, latestRun){
  var diag = formatDiagnostic(latestRun, null, null);
  var text = diag.summary || (sum && sum.blocker) || '';
  if (diag.keptSteps > 0 && text.indexOf('已保留') < 0 && text.indexOf('kept') < 0) {
    text += tr(' · 已保留 ' + diag.keptSteps + ' 步', ' · ' + diag.keptSteps + ' kept');
  }
  return {
    text: text,
    primaryLabel: resumeBtnLabel(latestRun, diag),
    copyLabel: tr('复制错误详情', 'Copy error details')
  };
}

function withRequestTimeout(promise, ms){
  var timer = null;
  var limit = ms || 20000;
  return Promise.race([
    promise,
    new Promise(function(_resolve, reject){
      timer = setTimeout(function(){
        reject({ isTimeout: true, message: tr('请求已发出但超过 ' + Math.round(limit / 1000) + 's 未收到响应，可能已在后台执行，请刷新状态确认（避免重复提交）', 'Request sent but timed out after ' + Math.round(limit / 1000) + 's; refresh status to verify before retrying') });
      }, limit);
    })
  ]).finally(function(){ if (timer) clearTimeout(timer); });
}

function openHintModal(run, request, reloadFn, failFn){
  if (typeof window.openModal !== 'function') return Promise.resolve();
  var diag = formatDiagnostic(run, null, null);
  var isWin = (run && run.hostOs) ? run.hostOs === 'windows' : ((navigator.platform || '').toLowerCase().indexOf('win') >= 0);
  var osPreset = isWin
    ? tr('当前为 Windows 环境，请改用 PowerShell 或 python -c，不要用 ls/grep/head 等 Linux 命令', 'Windows host: use PowerShell or python -c instead of Unix commands like ls/grep/head')
    : tr('当前为 Linux/macOS 环境，请用 rg/sed/python3，不要用 PowerShell cmdlet', 'POSIX host: use rg/sed/python3 instead of PowerShell cmdlets');
  var presets = [
    tr('请直接运行只读对账脚本 python tools/reconcile_adata_mysql.py --json 输出实测 P50/P95/P99 偏差与归因', 'Run read-only python tools/reconcile_adata_mysql.py --json for empirical P50/P95/P99 deviations'),
    tr('请换用内置检索/文件读取工具，不要重复同一失败命令', 'Switch to built-in file/search tools instead of repeating the failing command'),
    tr('跳过不可访问的目录，直接基于已有文件和上文结果完成分析并收敛结论', 'Skip inaccessible paths and converge directly from existing files and prior evidence'),
    osPreset
  ];
  var presetHtml = presets.map(function(p, idx){
    return '<button type="button" class="mas-rec-preset" data-preset-idx="' + idx + '">' + esc(shortText(p, 46)) + '</button>';
  }).join('');
  var body = '<div class="mas-rec-modal">'
    + '<p class="mas-note">' + esc(tr('将保留已完成的 ' + diag.keptSteps + ' 步产出，并把你的补充提示直传给当前受阻专家继续执行：', 'Keeps ' + diag.keptSteps + ' completed steps and passes your guidance to the blocked specialist:')) + '</p>'
    + '<div class="mas-rec-presets">' + presetHtml + '</div>'
    + '<textarea id="mas-rec-hint-input" class="mas-rec-hint-ta" rows="3" maxlength="1000" placeholder="' + esc(tr('例如：请换用内置检索工具读取目录，不要重复失败命令…', 'e.g. Switch to built-in search/read tools…')) + '"></textarea>'
    + '<p class="mas-note" id="mas-rec-hint-status" hidden></p>'
    + '<div class="mas-rec-modal-acts"><button type="button" class="btn sm" id="mas-rec-cancel">' + esc(tr('取消', 'Cancel')) + '</button><button type="button" class="btn sm primary" id="mas-rec-submit">' + esc(tr('携带提示继续执行', 'Resume with hint')) + '</button></div>'
    + '</div>';
  window.openModal(tr('补充提示并从断点继续', 'Resume with guidance'), body);
  setTimeout(function(){
    var ta = document.getElementById('mas-rec-hint-input');
    var stNote = document.getElementById('mas-rec-hint-status');
    var btns = document.querySelectorAll('.mas-rec-preset');
    Array.prototype.forEach.call(btns, function(b){
      b.onclick = function(){
        var idx = Number(b.getAttribute('data-preset-idx') || 0);
        if (ta && presets[idx]) { ta.value = presets[idx]; ta.focus(); }
      };
    });
    var cancelBtn = document.getElementById('mas-rec-cancel');
    if (cancelBtn) cancelBtn.onclick = function(){ if (typeof window.closeModal === 'function') window.closeModal(); };
    var submitBtn = document.getElementById('mas-rec-submit');
    if (submitBtn) submitBtn.onclick = function(){
      var hint = ta ? String(ta.value || '').trim() : '';
      if (!hint) { if (ta) ta.focus(); return; }
      submitBtn.disabled = true;
      withRequestTimeout(request('/control', { runId: run.id, action: 'resume', resumeHint: hint }), 20000).then(function(){
        if (typeof window.closeModal === 'function') window.closeModal();
        if (typeof window.toast === 'function') window.toast(tr('已注入提示并从断点继续', 'Hint injected; resuming'));
        if (typeof reloadFn === 'function') return reloadFn();
      }).catch(function(err){
        submitBtn.disabled = false;
        if (err && err.isTimeout) {
          if (stNote) { stNote.textContent = err.message; stNote.hidden = false; }
          submitBtn.textContent = tr('刷新状态', 'Refresh status');
          submitBtn.onclick = function(){ if (typeof window.closeModal === 'function') window.closeModal(); if (typeof reloadFn === 'function') reloadFn(); };
          return;
        }
        if (typeof failFn === 'function') failFn(err);
      });
    };
    if (ta) ta.focus();
  }, 20);
  return Promise.resolve();
}

function dedupErrorMessages(list){
  if (!Array.isArray(list) || list.length < 2) return list || [];
  var out = [];
  var seenErrRun = Object.create(null);
  for (var i = list.length - 1; i >= 0; i--) {
    var m = list[i];
    if (m && m.sender === 'system' && m.step === 'error' && m.runId) {
      var k = String(m.runId) + ':' + String(m.text || '').slice(0, 80);
      if (seenErrRun[k]) continue;
      seenErrRun[k] = true;
    }
    out.push(m);
  }
  out.reverse();
  return out;
}

function isLongHorizon(roomId, detail){
  if (detail && detail.room && detail.room.id === roomId && typeof detail.room.longHorizon === 'boolean') {
    return detail.room.longHorizon;
  }
  if (!roomId) return false;
  try { return localStorage.getItem('allharness.mas.longHorizon.' + roomId) === '1'; } catch (e) { return false; }
}

function syncComposer(roomId, detail, request, failFn){
  var bar = document.querySelector('#mas-send-form .mas-mention-bar');
  if (!bar || !roomId) return;
  var btn = document.getElementById('mas-lh-toggle');
  if (!btn) {
    btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'mas-lh-toggle';
    btn.className = 'btn sm mas-mention-trigger mas-lh-btn';
    var selHost = document.getElementById('mas-mention-selection');
    if (selHost && selHost.parentNode === bar) bar.insertBefore(btn, selHost);
    else bar.appendChild(btn);
  }
  var manualOn = isLongHorizon(roomId, detail);
  var latestRun = detail && Array.isArray(detail.runs) ? detail.runs[0] : null;
  var hs = latestRun && latestRun.horizonStatus;
  var autoOn = !!(hs && hs.enabled);
  var active = manualOn || autoOn;

  btn.onclick = function(){
    var nextVal = !manualOn;
    try { localStorage.setItem('allharness.mas.longHorizon.' + roomId, nextVal ? '1' : '0'); } catch (e) {}
    if (typeof request === 'function') {
      btn.disabled = true;
      request('/room/long-horizon', { roomId: roomId, longHorizon: nextVal }).then(function(res){
        if (detail && detail.room && res && res.room) detail.room.longHorizon = !!res.room.longHorizon;
        else if (detail && detail.room) detail.room.longHorizon = nextVal;
        syncComposer(roomId, detail, request, failFn);
      }).catch(function(err){
        if (typeof failFn === 'function') failFn(err);
      }).finally(function(){ btn.disabled = false; });
    } else {
      if (detail && detail.room) detail.room.longHorizon = nextVal;
      syncComposer(roomId, detail, request, failFn);
    }
  };

  var parts = [];
  if (hs && active) {
    if (!manualOn && hs.reason) parts.push(tr('自动', 'Auto'));
    parts.push(tr('棒', 'HO ') + (hs.handoffCount || 0) + '/' + (hs.maxHandoffs || 3));
    if ((hs.autoExtendCount || 0) > 0) parts.push(tr('续', 'Ext ') + hs.autoExtendCount + '/' + (hs.maxAutoExtends || 10));
    if ((hs.microcompactSavedChars || 0) >= 1000) parts.push(tr('省', 'Saved ') + Math.round(hs.microcompactSavedChars / 1000) + 'k');
  }
  var badgeText = active ? (parts.length ? parts.join('·') : tr('已开', 'ON')) : '';
  var tipLines = [tr('长任务护航：自动心跳续租(最高4h/10次) + 阶段交棒(3棒) + ATC压缩(8次) + 防过度思考', 'Long-Horizon: auto lease (up to 4h/10x), step handoffs, 8x ATC compaction, overthinking guard')];
  if (hs) {
    if (hs.reason) tipLines.push(tr('判定依据：', 'Trigger: ') + hs.reason);
    var thLabel = (hs.maxThoughtChars === 0) ? tr('不限', 'Unlimited') : (Math.round((Number(hs.maxThoughtChars) || 80000) / 1000) + 'k');
    tipLines.push(tr('配额与遥测：交棒 ', 'Telemetry: Handoff ') + (hs.handoffCount || 0) + '/' + (hs.maxHandoffs || 1)
      + tr(' · 续租 ', ' · Extends ') + (hs.autoExtendCount || 0) + '/' + (hs.maxAutoExtends || 1)
      + tr(' · ATC ', ' · ATC ') + (hs.autoCompactCount || 0) + '/' + (hs.maxAutoCompactions || 3)
      + tr(' · 思考 ', ' · Think ') + thLabel
      + tr(' · 省 ', ' · Saved ') + (hs.microcompactSavedChars || 0) + tr('字 · Ralph ', 'ch · Ralph ') + (hs.ralphLoops || 0));
  }
  btn.title = tipLines.join('\n');
  btn.classList.toggle('is-active', active);
  btn.setAttribute('aria-pressed', active ? 'true' : 'false');
  btn.innerHTML = '<span class="mas-lh-dot" aria-hidden="true"></span><span>' + esc(tr('长任务护航', 'Long-Run')) + '</span>'
    + (badgeText ? '<span class="mas-web-badge">' + esc(badgeText) + '</span>' : '');
}

function openForkModal(run, detail, expertsList, request, reloadFn, failFn){
  if (typeof window.openModal !== 'function' || !run) return Promise.resolve();
  var diag = formatDiagnostic(run, detail, null);
  var cands = (Array.isArray(expertsList) ? expertsList : []).filter(function(e){
    return e && e.enabled !== false && e.role !== 'lead';
  });
  var opts = cands.map(function(e){
    var tag = e.backend === 'api' ? 'API' : (e.harness || 'CLI');
    return '<option value="' + esc(e.id) + '">' + esc(e.name + ' (' + tag + ')') + '</option>';
  }).join('');
  var emptyWarn = !cands.length
    ? '<p class="mas-note" style="color:#f59e0b">' + esc(tr('当前无可用异构专家（均为主理人或已禁用），请先在「专家与机器人」中启用其他专家。', 'No available specialist experts (all are lead or disabled). Enable another expert first.')) + '</p>'
    : '';
  var selHtml = cands.length ? ('<select id="mas-fork-expert" class="mas-rec-hint-ta">' + opts + '</select>') : '';
  var body = '<div class="mas-rec-modal">'
    + '<p class="mas-note">' + esc(tr('保留已完成的 ' + diag.keptSteps + ' 步产出，将当前受阻步骤切换给另一位异构专家继续执行（注意：将在全新上下文中重跑本步，可能产生额外调用费用）：', 'Keeps ' + diag.keptSteps + ' completed steps and switches the blocked step to another expert (note: reruns this step in a fresh context and may incur extra API cost):')) + '</p>'
    + emptyWarn
    + '<label class="mas-sr" for="mas-fork-expert">' + esc(tr('选择接手专家', 'Select expert')) + '</label>'
    + selHtml
    + '<textarea id="mas-fork-hint" class="mas-rec-hint-ta" rows="2" maxlength="1000" placeholder="' + esc(tr('可选：给接手专家补充一句避坑提示…', 'Optional guidance for the new expert…')) + '"></textarea>'
    + '<p class="mas-note" id="mas-fork-status" hidden></p>'
    + '<div class="mas-rec-modal-acts"><button type="button" class="btn sm" id="mas-fork-cancel">' + esc(tr('取消', 'Cancel')) + '</button><button type="button" class="btn sm primary" id="mas-fork-submit"' + (!cands.length ? ' disabled' : '') + '>' + esc(tr('切换并从断点继续', 'Switch & resume')) + '</button></div>'
    + '</div>';
  window.openModal(tr('异构专家分叉重跑（Step Fork）', 'Switch Specialist (Step Fork)'), body);
  setTimeout(function(){
    var sel = document.getElementById('mas-fork-expert');
    var ta = document.getElementById('mas-fork-hint');
    var stNote = document.getElementById('mas-fork-status');
    var cBtn = document.getElementById('mas-fork-cancel');
    if (cBtn) cBtn.onclick = function(){ if (typeof window.closeModal === 'function') window.closeModal(); };
    var sBtn = document.getElementById('mas-fork-submit');
    if (sBtn) sBtn.onclick = function(){
      var eid = sel ? String(sel.value || '') : '';
      if (!eid) return;
      sBtn.disabled = true;
      withRequestTimeout(request('/fork-step', { runId: run.id, targetExpertId: eid, resumeHint: ta ? String(ta.value || '').trim() : '' }), 20000).then(function(){
        if (typeof window.closeModal === 'function') window.closeModal();
        if (typeof window.toast === 'function') window.toast(tr('已切换专家并从断点继续', 'Switched expert & resumed'));
        if (typeof reloadFn === 'function') return reloadFn();
      }).catch(function(err){
        sBtn.disabled = false;
        if (err && err.isTimeout) {
          if (stNote) { stNote.textContent = err.message; stNote.hidden = false; }
          sBtn.textContent = tr('刷新状态', 'Refresh status');
          sBtn.onclick = function(){ if (typeof window.closeModal === 'function') window.closeModal(); if (typeof reloadFn === 'function') reloadFn(); };
          return;
        }
        if (typeof failFn === 'function') failFn(err);
      });
    };
  }, 20);
  return Promise.resolve();
}

window.MasRecovery = {
  formatDiagnostic: formatDiagnostic,
  renderErrorCard: renderErrorCard,
  syncFailedBar: syncFailedBar,
  formatBannerBlocker: formatBannerBlocker,
  confirmDestructiveResend: confirmDestructiveResend,
  openHintModal: openHintModal,
  openForkModal: openForkModal,
  dedupErrorMessages: dedupErrorMessages,
  keptStepsCount: keptStepsCount,
  isLongHorizon: isLongHorizon,
  syncComposer: syncComposer
};
})();
