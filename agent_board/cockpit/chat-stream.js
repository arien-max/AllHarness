/* 60fps Leaf-Patching Streaming, Live Turn Steering Queue & Cross-Session Search */
(function(){
'use strict';

var pendingDeltas = Object.create(null);
var pendingOrder = [];
var rafId = 0;

function csEsc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

function csText(zh, en){
  return (typeof acpText === 'function') ? acpText(zh, en) : zh;
}

function flushStreamDeltas(){
  rafId = 0;
  if (typeof cgState === 'undefined' || !cgState || !cgState.chatId) {
    pendingDeltas = Object.create(null);
    pendingOrder = [];
    return;
  }
  if (window.cgQNav && window.cgQNav.isViewingHistory && window.cgQNav.isViewingHistory()) {
    pendingDeltas = Object.create(null);
    pendingOrder = [];
    return;
  }
  var box = document.getElementById('cg-thread');
  var wrap = document.getElementById('cg-thread-wrap');
  if (!box || !wrap) return;
  var holdScroll = !!(cgState.userScrolledUp || (cgState.qnavHoldUntil && Date.now() < cgState.qnavHoldUntil) || (window.cgQNav && window.cgQNav.isJumping && window.cgQNav.isJumping()));
  var nearBottom = !holdScroll && (wrap.scrollHeight - wrap.scrollTop - wrap.clientHeight < 140);
  var wel = box.querySelector('.cg-welcome');
  if (wel) wel.remove();

  for (var i = 0; i < pendingOrder.length; i++) {
    var key = pendingOrder[i];
    var item = pendingDeltas[key];
    if (!item || !item.delta) continue;
    var msgNode = box.querySelector('.cg-msg[data-stream-key="' + CSS.escape(key) + '"]');
    if (!msgNode) {
      msgNode = document.createElement('div');
      msgNode.className = 'cg-msg assistant is-live-stream';
      msgNode.setAttribute('data-stream-key', key);
      msgNode.innerHTML =
        '<div class="cg-bubble">' +
          '<div class="cg-role-row"><span class="chip blue">' + csEsc(item.kind === 'thought' ? csText('思考中', 'Thinking') : csText('实时输出', 'Streaming')) + '</span></div>' +
          '<div class="cg-stream-leaf ' + (item.kind === 'thought' ? 'cg-stream-thought' : 'cg-stream-text') + '" style="white-space:pre-wrap;word-break:break-word"></div>' +
        '</div>';
      var liveCard = document.getElementById('cg-live-card');
      if (liveCard && liveCard.parentNode === box) box.insertBefore(msgNode, liveCard);
      else box.appendChild(msgNode);
    }
    var leaf = msgNode.querySelector('.cg-stream-leaf');
    if (leaf) leaf.textContent += item.delta;
  }
  pendingDeltas = Object.create(null);
  pendingOrder = [];
  if (nearBottom) wrap.scrollTop = wrap.scrollHeight;
}

window.__abOnChatDelta = function(ev){
  if (!ev || typeof cgState === 'undefined' || !cgState) return;
  var cid = Number(ev.chatId || 0);
  if (!cid) return;
  if (Number(cgState.chatId || 0) !== cid) {
    if (ev.kind === 'state' && !ev.running && typeof cgRefreshList === 'function') cgRefreshList(false);
    return;
  }
  if (ev.kind === 'queue') {
    if (cgState.detail) cgState.detail.queuedMessages = ev.queuedMessages || [];
    cgRenderQueuedBar();
    return;
  }
  if (ev.kind === 'chain') {
    if (window.cgChainMgr && typeof window.cgChainMgr.onDelta === 'function') window.cgChainMgr.onDelta(ev);
    return;
  }
  if (ev.kind === 'state') {
    if (cgState.detail) cgState.detail.running = !!ev.running;
    if (typeof cgRefreshDetail === 'function') cgRefreshDetail();
    if (!ev.running && typeof cgRefreshList === 'function') cgRefreshList(false);
    return;
  }
  if (ev.kind === 'tool' || ev.kind === 'plan') {
    if (typeof cgRefreshDetail === 'function') cgRefreshDetail();
    return;
  }
  if ((ev.kind === 'text' || ev.kind === 'thought') && ev.delta) {
    var sk = String(ev.messageKey || (ev.turnId + ':' + ev.kind));
    if (!pendingDeltas[sk]) {
      pendingDeltas[sk] = {kind: ev.kind, delta: String(ev.delta)};
      pendingOrder.push(sk);
    } else {
      pendingDeltas[sk].delta += String(ev.delta);
    }
    if (!rafId && typeof requestAnimationFrame === 'function') {
      rafId = requestAnimationFrame(flushStreamDeltas);
    } else if (!rafId) {
      setTimeout(flushStreamDeltas, 16);
    }
  }
};

window.cgRenderQueuedBar = function(){
  var comp = document.querySelector('#cg-workspace .cg-composer');
  if (!comp) return;
  var bar = document.getElementById('cg-queue-bar');
  var queued = (typeof cgState !== 'undefined' && cgState.detail && Array.isArray(cgState.detail.queuedMessages))
    ? cgState.detail.queuedMessages : [];
  if (!queued.length) {
    if (bar) bar.remove();
    return;
  }
  if (!bar) {
    bar = document.createElement('div');
    bar.id = 'cg-queue-bar';
    bar.className = 'cg-attach-bar';
    bar.style.cssText = 'display:flex;flex-wrap:wrap;gap:6px;padding:6px 10px;border-bottom:1px solid var(--line,rgba(148,163,184,.2))';
    comp.insertBefore(bar, comp.firstChild);
  }
  var html = ['<span class="chip blue" style="font-size:11px">' + csEsc(csText('排队追问', 'Queued')) + ' (' + queued.length + ')</span>'];
  queued.forEach(function(item){
    var txt = String(item.text || '');
    var shortTxt = txt.length > 48 ? (txt.slice(0, 47) + '…') : txt;
    html.push(
      '<span class="chip" style="display:inline-flex;align-items:center;gap:6px;max-width:340px" title="' + csEsc(txt) + '">' +
        '<span>' + csEsc(shortTxt) + '</span>' +
        '<button type="button" class="btn sm" style="padding:1px 6px;font-size:10.5px" data-cg-steer-now="' + csEsc(item.id) + '" title="' + csEsc(csText('立即打断当前回复并执行此追问', 'Interrupt and send now')) + '">' + csEsc(csText('插队纠偏', 'Interrupt')) + '</button>' +
        '<button type="button" class="btn sm" style="padding:1px 5px;font-size:10.5px" data-cg-steer-del="' + csEsc(item.id) + '" title="' + csEsc(csText('移出队列', 'Remove')) + '">×</button>' +
      '</span>'
    );
  });
  bar.innerHTML = html.join('');
};

window.cgSteerAction = function(mode, text, queueId){
  if (typeof cgState === 'undefined' || !cgState.chatId || typeof acpPost !== 'function') return Promise.resolve();
  return acpPost('chat/steer', {
    chatId: cgState.chatId,
    mode: mode || 'queue',
    text: text || '',
    queueId: queueId || '',
    model: cgState.model || '',
    permissionMode: cgState.permissionMode || 'default',
    effort: cgState.effort || ''
  }, 15000).then(function(res){
    if (res && res.ok && res.body && res.body.ok && res.body.chat) {
      cgState.detail = res.body.chat;
      if (typeof cgRenderHeader === 'function') cgRenderHeader();
      if (typeof cgRenderThread === 'function') cgRenderThread();
      cgRenderQueuedBar();
      if (typeof cgSchedulePoll === 'function') cgSchedulePoll(400);
    } else if (typeof logOp === 'function') {
      logOp((res && res.body && res.body.error) || csText('追问调度失败', 'Steer failed'), true);
    }
  });
};

window.cgOpenGlobalSearchModal = function(){
  var root = document.getElementById('modal-root');
  if (!root) return;
  root.innerHTML =
    '<div class="modal-card" style="width:min(760px,94vw);max-height:82vh;display:flex;flex-direction:column;gap:10px;padding:18px">' +
      '<div style="display:flex;align-items:center;justify-content:space-between;gap:10px">' +
        '<strong>' + csEsc(csText('跨会话 / 群聊全文秒搜 (Ctrl+K)', 'Global Conversation Search (Ctrl+K)')) + '</strong>' +
        '<button type="button" class="btn sm" data-zoom-close="1">' + csEsc(csText('关闭', 'Close')) + '</button>' +
      '</div>' +
      '<input id="cg-gsearch-input" class="input" placeholder="' + csEsc(csText('输入关键词搜索历史 AI 对话与多 Agent 群聊…', 'Search AI chats and multi-agent rooms…')) + '" autofocus>' +
      '<div id="cg-gsearch-results" style="overflow:auto;max-height:58vh;display:flex;flex-direction:column;gap:8px">' +
        '<div class="empty">' + csEsc(csText('输入关键词开始检索', 'Type keywords to search')) + '</div>' +
      '</div>' +
    '</div>';
  root.classList.add('open');
  var inp = document.getElementById('cg-gsearch-input');
  var resBox = document.getElementById('cg-gsearch-results');
  var timer = null;
  if (inp) {
    inp.focus();
    inp.addEventListener('input', function(){
      clearTimeout(timer);
      var q = inp.value.trim();
      if (!q) {
        resBox.innerHTML = '<div class="empty">' + csEsc(csText('输入关键词开始检索', 'Type keywords to search')) + '</div>';
        return;
      }
      timer = setTimeout(function(){
        fetch('/_board/api/chat/search?q=' + encodeURIComponent(q) + '&limit=30', {
          headers: (typeof headers === 'function') ? headers() : {}
        }).then(function(r){ return r.json(); }).then(function(d){
          var items = (d && d.items) || [];
          if (!items.length) {
            resBox.innerHTML = '<div class="empty">' + csEsc(csText('未找到匹配内容', 'No matches found')) + '</div>';
            return;
          }
          resBox.innerHTML = items.map(function(it){
            var badge = it.source === 'collaboration' ? csText('群聊', 'Room') : (it.harness || 'Chat');
            var jumpAttr = it.source === 'collaboration'
              ? ('data-gsearch-room="' + csEsc(it.roomId) + '"')
              : ('data-gsearch-chat="' + csEsc(it.chatId) + '"');
            return '<button type="button" class="btn" style="text-align:left;display:flex;flex-direction:column;gap:4px;padding:10px" ' + jumpAttr + '>' +
              '<div style="display:flex;align-items:center;gap:8px"><span class="chip blue">' + csEsc(badge) + '</span><strong>' + csEsc(it.title || '') + '</strong></div>' +
              '<div style="font-size:12px;opacity:.85;white-space:normal">' + csEsc(it.snippet || '') + '</div>' +
            '</button>';
          }).join('');
        }).catch(function(){});
      }, 180);
    });
  }
};

document.addEventListener('click', function(ev){
  var el = ev.target && ev.target.closest ? ev.target : null;
  if (!el) return;
  if (el.closest('#cg-global-search-btn')) {
    cgOpenGlobalSearchModal();
    return;
  }
  if (el.closest('#cg-interrupt-btn')) {
    var inp = document.getElementById('cg-input');
    var txt = inp ? inp.value.trim() : '';
    if (txt) {
      inp.value = '';
      inp.style.height = 'auto';
      if (typeof cgSyncSendBtnState === 'function') cgSyncSendBtnState();
      cgSteerAction('interrupt', txt, '');
    }
    return;
  }
  var del = el.closest('[data-cg-steer-del]');
  if (del) {
    cgSteerAction('remove', '', del.getAttribute('data-cg-steer-del'));
    return;
  }
  var nowBtn = el.closest('[data-cg-steer-now]');
  if (nowBtn) {
    var qid = nowBtn.getAttribute('data-cg-steer-now');
    var queued = (typeof cgState !== 'undefined' && cgState.detail && cgState.detail.queuedMessages) || [];
    var found = queued.filter(function(x){ return String(x.id) === String(qid); })[0];
    if (found) {
      cgSteerAction('remove', '', qid).then(function(){
        cgSteerAction('interrupt', found.text || '', '');
      });
    }
    return;
  }
  var jc = el.closest('[data-gsearch-chat]');
  if (jc) {
    var cid = Number(jc.getAttribute('data-gsearch-chat') || 0);
    var mr = document.getElementById('modal-root'); if (mr) { mr.classList.remove('open'); mr.innerHTML = ''; }
    if (cid && typeof cgSelectSession === 'function') cgSelectSession(cid);
    return;
  }
  var jr = el.closest('[data-gsearch-room]');
  if (jr) {
    var rid = jr.getAttribute('data-gsearch-room') || '';
    var mr2 = document.getElementById('modal-root'); if (mr2) { mr2.classList.remove('open'); mr2.innerHTML = ''; }
    if (typeof switchView === 'function') switchView('collaboration');
    if (rid) { try { localStorage.setItem('allharness.mas.roomId', rid); } catch(e){} }
  }
});

document.addEventListener('keydown', function(ev){
  if ((ev.ctrlKey || ev.metaKey) && String(ev.key || '').toLowerCase() === 'k') {
    ev.preventDefault();
    cgOpenGlobalSearchModal();
  }
});
})();
