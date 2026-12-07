/* Multi-Agent Collaboration · Deferred Wait & Cross-Agent Trigger UI (window.MasWaitMgr) */
(function () {
  'use strict';

  var st = {
    roomId: '',
    triggers: [],
    targets: { chats: [], dispatches: [], collabRooms: [], boardTasks: [] },
    targetsAt: 0,
    popOpen: false,
    waitKind: 'current_room',
    observer: null
  };

  function tr(zh, en) {
    return (typeof acpText === 'function') ? acpText(zh, en) : zh;
  }

  function h(v) {
    return String(v == null ? '' : v).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function hdrs() {
    return (typeof headers === 'function') ? headers() : {};
  }

  function notify(msg, isErr) {
    if (typeof logOp === 'function') logOp(msg, !!isErr);
  }

  function activeRoomIdFromDom() {
    var active = document.querySelector('#mas-rooms .mas-room.is-active, #mas-rooms [data-id].is-active');
    if (active && active.getAttribute('data-id')) return String(active.getAttribute('data-id'));
    if (st.roomId) return st.roomId;
    return '';
  }

  function loadTargets(force) {
    var now = Date.now();
    if (!force && st.targetsAt && (now - st.targetsAt) < 20000) {
      return Promise.resolve(st.targets);
    }
    return fetchJson('/_board/api/chat/chains/targets', { headers: hdrs() }, 8000).then(function (res) {
      if (res && res.ok && res.body && res.body.ok) {
        st.targets = res.body;
        st.targetsAt = Date.now();
      }
    }).catch(function () {});
  }

  function refresh(roomId) {
    var rid = String(roomId || activeRoomIdFromDom() || '');
    st.roomId = rid;
    if (!rid) {
      st.triggers = [];
      renderQueueBar();
      return Promise.resolve();
    }
    return fetchJson('/_board/api/collaboration/waits?roomId=' + encodeURIComponent(rid), { headers: hdrs() }, 8000).then(function (res) {
      if (res && res.ok && res.body && res.body.ok) {
        st.triggers = res.body.items || [];
        renderQueueBar();
      }
    }).catch(function () {});
  }

  function kindLabel(k) {
    var m = {
      current_room: tr('本群本轮完成', 'Current room idle'),
      chat: tr('AI 对话会话', 'AI Chat'),
      collab: tr('其他协作群聊', 'Other Collab Room'),
      mesh: tr('Mesh 子任务', 'Mesh Dispatch'),
      board_task: tr('任务板任务', 'Board Task'),
      shell_exec: tr('命令/脚本完成', 'Shell Command'),
      wait_http: tr('HTTP 探活 200', 'HTTP 200'),
      wait_timer: tr('定时延迟', 'Timer')
    };
    return m[k] || k;
  }

  function renderQueueBar() {
    var bar = document.getElementById('mas-wait-queue-bar');
    if (!bar) return;
    var items = (st.triggers || []).filter(function (x) { return x.status === 'waiting'; });
    if (!items.length) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    bar.hidden = false;
    var rows = items.map(function (it) {
      var ws = it.waitState || {};
      var spec = it.waitSpec || {};
      var txt = (it.submitPayload && it.submitPayload.text) || '';
      var elapsed = ws.elapsedSec != null ? (ws.elapsedSec + 's') : '';
      return '<div class="mas-wait-queue-item">' +
        '<div class="mas-wait-queue-meta">' +
          '<span class="chip blue">' + h(kindLabel(spec.kind || 'current_room')) + '</span>' +
          (elapsed ? '<span class="chip">' + h(elapsed) + '</span>' : '') +
          '<span title="' + h(txt) + '">' + h(txt.slice(0, 90)) + '</span>' +
        '</div>' +
        '<div class="mas-wait-queue-actions">' +
          '<button type="button" class="btn sm" data-mas-wait-fire="' + h(it.id) + '">' + h(tr('立即发送', 'Fire now')) + '</button>' +
          '<button type="button" class="btn sm" data-mas-wait-cancel="' + h(it.id) + '">' + h(tr('取消', 'Cancel')) + '</button>' +
        '</div>' +
      '</div>';
    }).join('');
    bar.innerHTML =
      '<div class="mas-wait-queue-head"><span>' + h(tr('等待触发队列', 'Deferred Wait Queue')) + ' (' + items.length + ')</span></div>' +
      rows;
  }

  function renderPopover() {
    var pop = document.getElementById('mas-wait-popover');
    var btn = document.getElementById('mas-wait-open-btn');
    if (btn) btn.classList.toggle('is-active', !!st.popOpen);
    if (!pop) return;
    if (!st.popOpen) {
      pop.hidden = true;
      pop.innerHTML = '';
      return;
    }
    pop.hidden = false;
    var k = st.waitKind || 'current_room';
    var extraHtml = '';
    if (k === 'chat' || k === 'collab' || k === 'mesh' || k === 'board_task') {
      var opts = [];
      if (k === 'chat') {
        opts = (st.targets.chats || []).map(function (c) {
          return '<option value="' + h(c.id) + '">#' + h(c.id) + ' ' + h(c.title) + ' [' + h(c.harness || c.status) + ']</option>';
        });
      } else if (k === 'collab') {
        opts = (st.targets.collabRooms || []).filter(function (r) { return r.roomId !== st.roomId; }).map(function (r) {
          return '<option value="' + h(r.roomId) + '">' + h(r.name) + (r.latestRunStatus ? (' [' + h(r.latestRunStatus) + ']') : '') + '</option>';
        });
      } else if (k === 'mesh') {
        opts = (st.targets.dispatches || []).map(function (d) {
          return '<option value="' + h(d.id) + '">' + h(d.agentName || d.id) + ' [' + h(d.status) + ']</option>';
        });
      } else if (k === 'board_task') {
        opts = (st.targets.boardTasks || []).map(function (t) {
          return '<option value="' + h(t.id) + '">#' + h(t.id) + ' ' + h(t.title) + ' [' + h(t.status) + ']</option>';
        });
      }
      extraHtml = '<div class="mas-wait-pop-row">' +
        '<label class="mas-wait-field"><span>' + h(tr('选择在线目标', 'Pick target')) + '</span><select id="mas-wq-pick"><option value="">' + h(tr('选择或下方手填…', 'Pick or type…')) + '</option>' + opts.join('') + '</select></label>' +
        '<label class="mas-wait-field"><span>' + h(tr('目标 ID', 'Target ID')) + '</span><input id="mas-wq-tid" placeholder="id"></label>' +
      '</div>';
    } else if (k === 'shell_exec') {
      extraHtml = '<label class="mas-wait-field"><span>' + h(tr('等待命令完成', 'Shell command')) + '</span><input id="mas-wq-cmd" placeholder="pytest -q"></label>';
    } else if (k === 'wait_http') {
      extraHtml = '<label class="mas-wait-field"><span>URL</span><input id="mas-wq-url" value="http://127.0.0.1:8080/api/health"></label>';
    } else if (k === 'wait_timer') {
      extraHtml = '<label class="mas-wait-field"><span>' + h(tr('延迟秒数', 'Delay (sec)')) + '</span><input id="mas-wq-delay" type="number" value="15"></label>';
    }

    var comp = document.getElementById('mas-composer');
    var curTxt = comp ? comp.value.trim() : '';
    pop.innerHTML =
      '<div class="mas-wait-pop-head"><span>' + h(tr('等待条件满足后自动发送到本群', 'Wait & Auto-Submit to Room')) + '</span><button type="button" class="btn sm" id="mas-wq-close">×</button></div>' +
      '<label class="mas-wait-field"><span>' + h(tr('等待条件类型', 'Wait condition')) + '</span><select id="mas-wq-kind">' +
        '<option value="current_room"' + (k === 'current_room' ? ' selected' : '') + '>' + h(kindLabel('current_room')) + '</option>' +
        '<option value="chat"' + (k === 'chat' ? ' selected' : '') + '>' + h(kindLabel('chat')) + '</option>' +
        '<option value="collab"' + (k === 'collab' ? ' selected' : '') + '>' + h(kindLabel('collab')) + '</option>' +
        '<option value="mesh"' + (k === 'mesh' ? ' selected' : '') + '>' + h(kindLabel('mesh')) + '</option>' +
        '<option value="board_task"' + (k === 'board_task' ? ' selected' : '') + '>' + h(kindLabel('board_task')) + '</option>' +
        '<option value="shell_exec"' + (k === 'shell_exec' ? ' selected' : '') + '>' + h(kindLabel('shell_exec')) + '</option>' +
        '<option value="wait_http"' + (k === 'wait_http' ? ' selected' : '') + '>' + h(kindLabel('wait_http')) + '</option>' +
        '<option value="wait_timer"' + (k === 'wait_timer' ? ' selected' : '') + '>' + h(kindLabel('wait_timer')) + '</option>' +
      '</select></label>' +
      extraHtml +
      '<label class="mas-wait-field"><span>' + h(tr('条件满足后发送的任务指令', 'Task prompt to submit')) + '</span><textarea id="mas-wq-text" rows="2" placeholder="' + h(tr('输入下一步任务目标…', 'Next task prompt…')) + '">' + h(curTxt) + '</textarea></label>' +
      '<div class="mas-wait-pop-checks">' +
        '<label><input type="checkbox" id="mas-wq-autoacc" checked> ' + h(tr('自动结清上一轮交付', 'Auto-accept previous turn')) + '</label>' +
        '<label><input type="checkbox" id="mas-wq-inject" checked> ' + h(tr('注入前置等待结果摘要', 'Inject wait output summary')) + '</label>' +
        '<label><input type="checkbox" id="mas-wq-concurrent"' + (k !== 'current_room' ? ' checked' : '') + '> ' + h(tr('允许并发调度（主任务运行中不阻塞）', 'Allow concurrent dispatch')) + '</label>' +
      '</div>' +
      '<div class="mas-wait-pop-foot"><button type="button" class="btn sm primary" id="mas-wq-submit">' + h(tr('加入等待队列', 'Enqueue Wait Trigger')) + '</button></div>';
  }

  function injectDom() {
    var form = document.getElementById('mas-send-form');
    if (!form) return;
    var mbar = form.querySelector('.mas-mention-bar');
    if (mbar && !document.getElementById('mas-wait-open-btn')) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'mas-wait-open-btn';
      btn.className = 'btn sm mas-mention-trigger';
      btn.title = tr('等待本轮或其它 Agent 完成后自动发送下一步', 'Wait for this room or another Agent before submitting');
      btn.innerHTML = '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="6"/><path d="M8 4.8V8l2.2 1.4"/></svg><span>' + h(tr('等完再发', 'Wait & Send')) + '</span>';
      var selSlot = mbar.querySelector('#mas-mention-selection');
      if (selSlot) mbar.insertBefore(btn, selSlot);
      else mbar.appendChild(btn);
    }
    var parent = form.parentNode;
    if (parent && !document.getElementById('mas-wait-queue-bar')) {
      var qbar = document.createElement('div');
      qbar.id = 'mas-wait-queue-bar';
      qbar.className = 'mas-wait-queue-bar';
      qbar.hidden = true;
      parent.insertBefore(qbar, form);
    }
    if (parent && !document.getElementById('mas-wait-popover')) {
      var pop = document.createElement('div');
      pop.id = 'mas-wait-popover';
      pop.className = 'mas-wait-pop';
      pop.hidden = true;
      parent.insertBefore(pop, form);
    }
    var rid = activeRoomIdFromDom();
    if (rid && rid !== st.roomId) {
      refresh(rid);
    } else {
      renderQueueBar();
    }
  }

  document.addEventListener('click', function (ev) {
    var el = ev.target && ev.target.closest ? ev.target : null;
    if (!el) return;
    if (el.closest('#mas-wait-open-btn')) {
      st.popOpen = !st.popOpen;
      loadTargets().then(renderPopover);
      return;
    }
    if (el.closest('#mas-wq-close')) {
      st.popOpen = false;
      renderPopover();
      return;
    }
    var cancelBtn = el.closest('[data-mas-wait-cancel]');
    if (cancelBtn) {
      postBoard('collaboration/wait/cancel', { id: cancelBtn.getAttribute('data-mas-wait-cancel') }).then(function () { refresh(); });
      return;
    }
    var fireBtn = el.closest('[data-mas-wait-fire]');
    if (fireBtn) {
      postBoard('collaboration/wait/fire-now', { id: fireBtn.getAttribute('data-mas-wait-fire') }).then(function () { refresh(); });
      return;
    }
    if (el.closest('#mas-wq-submit')) {
      var rid = activeRoomIdFromDom();
      if (!rid) { notify(tr('请先选择群聊', 'Select a room first'), true); return; }
      var text = ((document.getElementById('mas-wq-text') || {}).value || '').trim();
      if (!text) { notify(tr('请输入下一步任务指令', 'Enter task prompt'), true); return; }
      var k = st.waitKind || 'current_room';
      var spec = { kind: k };
      if (k === 'chat' || k === 'collab' || k === 'mesh' || k === 'board_task') {
        spec.targetType = k;
        spec.targetId = ((document.getElementById('mas-wq-tid') || {}).value || '').trim() || ((document.getElementById('mas-wq-pick') || {}).value || '').trim();
      } else if (k === 'shell_exec') {
        spec.command = (document.getElementById('mas-wq-cmd') || {}).value || '';
      } else if (k === 'wait_http') {
        spec.url = (document.getElementById('mas-wq-url') || {}).value || '';
      } else if (k === 'wait_timer') {
        spec.delaySec = Number((document.getElementById('mas-wq-delay') || {}).value || 15);
      }
      postBoard('collaboration/wait/create', {
        roomId: rid,
        text: text,
        waitSpec: spec,
        autoAcceptPrevious: !!((document.getElementById('mas-wq-autoacc') || {}).checked),
        injectWaitOutput: !!((document.getElementById('mas-wq-inject') || {}).checked),
        concurrent: !!((document.getElementById('mas-wq-concurrent') || {}).checked)
      }).then(function (res) {
        if (res && res.ok) {
          st.popOpen = false;
          renderPopover();
          var comp = document.getElementById('mas-composer');
          if (comp && comp.value.trim() === text) comp.value = '';
          refresh(rid);
        } else {
          notify((res && res.body && res.body.error) || (res && res.error) || tr('创建等待触发器失败', 'Failed to enqueue wait trigger'), true);
        }
      });
    }
  });

  document.addEventListener('change', function (ev) {
    if (ev.target && ev.target.id === 'mas-wq-kind') {
      st.waitKind = ev.target.value;
      loadTargets().then(renderPopover);
    } else if (ev.target && ev.target.id === 'mas-wq-pick') {
      var tidEl = document.getElementById('mas-wq-tid');
      if (tidEl && ev.target.value) tidEl.value = ev.target.value;
    }
  });

  function mount() {
    var conv = document.getElementById('mas-conversation');
    if (!conv) return;
    if (!st.observer && typeof MutationObserver === 'function') {
      st.observer = new MutationObserver(function () { injectDom(); });
      st.observer.observe(conv, { childList: true, subtree: false });
    }
    injectDom();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', mount);
  } else {
    mount();
  }

  window.MasWaitMgr = {
    mount: mount,
    refresh: refresh,
    onDelta: function (ev) {
      if (!ev || !ev.roomId) return;
      if (String(ev.roomId) === String(activeRoomIdFromDom() || st.roomId)) {
        st.triggers = Array.isArray(ev.triggers) ? ev.triggers : [];
        renderQueueBar();
      }
    }
  };
})();
