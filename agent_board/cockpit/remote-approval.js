// @ts-check
/* Light Remote Approval Channel Drawer for AllHarness Cockpit */
(function () {
  'use strict';

  /**
   * @param {string} zh
   * @param {string} en
   * @returns {string}
   */
  function raText(zh, en) {
    return (typeof currentLang === 'function' ? currentLang() : 'zh') === 'en' ? en : zh;
  }

  /**
   * @param {number} [taskId]
   */
  window.ahOpenRemoteApprovalModal = function (taskId) {
    var root = $('modal-root');
    if (!root) return;
    var tid = Number(taskId || (typeof state !== 'undefined' && state.selectedTaskId) || 0);

    function load() {
      fetch('/_board/api/remote-approval', { headers: typeof authHeaders === 'function' ? authHeaders() : {} })
        .then(function (r) { return r.json().then(function (b) { return { ok: r.ok, body: b }; }); })
        .then(function (res) {
          var b = res.body || {};
          var channels = Array.isArray(b.channels) ? b.channels : [];
          var reqs = Array.isArray(b.requests) ? b.requests : [];
          var chRows = channels.length ? channels.map(function (c) {
            return '<div style="display:flex;justify-content:space-between;gap:8px;padding:6px 8px;border:1px solid var(--line,rgba(148,163,184,.2));border-radius:8px;font-size:12px">' +
              '<span><b>' + esc(c.name) + '</b> <span class="chip">' + esc(c.kind) + '</span> <span class="mono dim">' + esc(c.endpointMasked || '') + '</span></span>' +
              '<span class="chip ' + (c.enabled ? 'green' : '') + '">' + (c.enabled ? 'ON' : 'OFF') + '</span>' +
            '</div>';
          }).join('') : '<div class="dim" style="font-size:12px">' + esc(raText('暂未配置推送信道，仍可直接签发一次性审批链接。', 'No push channels configured; you can still issue single-use approval links.')) + '</div>';

          var reqRows = reqs.slice(0, 8).map(function (rq) {
            return '<div style="display:flex;justify-content:space-between;gap:8px;padding:6px 8px;border:1px solid var(--line,rgba(148,163,184,.2));border-radius:8px;font-size:11.5px;align-items:center">' +
              '<span><b>' + esc(rq.id) + '</b> · ' + esc(rq.targetType + ' #' + rq.targetId) + ' <span class="chip">' + esc(rq.status) + '</span>' + (rq.decidedAction ? ' → <b>' + esc(rq.decidedAction) + '</b>' : '') + '</span>' +
              (rq.status === 'pending' ? '<button type="button" class="btn sm red" data-ra-revoke="' + esc(rq.id) + '">' + esc(raText('吊销', 'Revoke')) + '</button>' : '') +
            '</div>';
          }).join('');

          root.innerHTML =
            '<div class="modal" style="width:min(760px,95vw);max-height:86vh;display:flex;flex-direction:column" role="dialog" aria-modal="true">' +
              '<div class="tc-head"><div class="tc-title-wrap"><span class="tc-title">' + esc(raText('轻远程审批信道 (单次签名卡片)', 'Light Remote Approval (Single-Use Signed Card)')) + '</span></div><button type="button" class="btn sm" data-zoom-close>' + t('common.close') + '</button></div>' +
              '<div style="padding:14px 16px;overflow:auto;display:flex;flex-direction:column;gap:12px">' +
                '<div class="dim" style="font-size:12px">' + esc(raText('不开放远程 operator 权限，仅允许通过单次 HMAC 令牌执行白名单审批动作。', 'Never exposes remote operator authority; only allowlisted actions via single-use HMAC tokens.')) + '</div>' +
                '<div style="display:flex;gap:8px;flex-wrap:wrap">' +
                  '<button type="button" class="btn sm primary" data-ra-issue="' + tid + '">' + esc(raText('签发一次性审批卡片' + (tid > 0 ? ' (#' + tid + ')' : ''), 'Issue Single-Use Approval Card')) + '</button>' +
                '</div>' +
                '<div id="ra-issued-url" class="mono" style="display:none;padding:8px;border-radius:8px;border:1px solid var(--line);font-size:11.5px;word-break:break-all"></div>' +
                '<div><b>' + esc(raText('已配置推送信道', 'Configured Channels')) + '</b></div>' + chRows +
                '<details><summary style="cursor:pointer;font-size:12px;font-weight:600">' + esc(raText('新增飞书 / 企微 / Telegram / Webhook 信道', 'Add Feishu / WeCom / Telegram / Webhook Channel')) + '</summary>' +
                  '<div style="display:grid;grid-template-columns:120px 1fr;gap:8px;margin-top:8px">' +
                    '<select id="ra-kind" class="input"><option value="feishu">Feishu</option><option value="wecom">WeCom</option><option value="telegram">Telegram</option><option value="webhook">Webhook</option></select>' +
                    '<input id="ra-name" class="input" placeholder="Channel name" />' +
                    '<input id="ra-endpoint" class="input" placeholder="Webhook URL" style="grid-column:1/-1" />' +
                    '<button type="button" class="btn sm primary" data-ra-save="1" style="grid-column:1/-1">' + esc(raText('保存信道', 'Save Channel')) + '</button>' +
                  '</div>' +
                '</details>' +
                '<div><b>' + esc(raText('近期审批记录', 'Recent Approval Requests')) + '</b></div>' + (reqRows || '<div class="dim" style="font-size:12px">--</div>') +
              '</div>' +
            '</div>';
          root.classList.add('open');

          var m = root.querySelector('.modal');
          if (m) {
            m.addEventListener('click', function (ev) {
              var el = /** @type {HTMLElement|null} */ (ev.target);
              if (!el || !el.closest) return;
              var issueBtn = el.closest('[data-ra-issue]');
              if (issueBtn) {
                var targetTid = Number(issueBtn.getAttribute('data-ra-issue') || 0);
                postBoard('remote-approval/create', {
                  targetType: 'task',
                  targetId: String(targetTid),
                  summary: 'Approve or reject pending action for task #' + targetTid,
                  allowedActions: ['approve_permission', 'deny_permission', 'accept_review', 'reject_review'],
                }, 10000).then(function (r) {
                  var box = document.getElementById('ra-issued-url');
                  if (r.ok && r.body && r.body.approvalUrl && box) {
                    box.style.display = 'block';
                    box.textContent = r.body.approvalUrl;
                    if (navigator.clipboard) navigator.clipboard.writeText(r.body.approvalUrl);
                    logOp(raText('已签发单次审批链接并复制', 'Issued & copied single-use approval link'));
                  }
                });
                return;
              }
              if (el.closest('[data-ra-save]')) {
                var kindEl = /** @type {HTMLSelectElement|null} */ (document.getElementById('ra-kind'));
                var nameEl = /** @type {HTMLInputElement|null} */ (document.getElementById('ra-name'));
                var urlEl = /** @type {HTMLInputElement|null} */ (document.getElementById('ra-endpoint'));
                postBoard('remote-approval/channels', {
                  kind: kindEl ? kindEl.value : 'webhook',
                  name: nameEl ? nameEl.value : 'default',
                  endpointUrl: urlEl ? urlEl.value : '',
                }, 10000).then(function (r) {
                  if (r.ok) load();
                  else logOp((r.body && r.body.error) || 'Save failed', true);
                });
                return;
              }
              var revBtn = el.closest('[data-ra-revoke]');
              if (revBtn) {
                postBoard('remote-approval/revoke', { id: revBtn.getAttribute('data-ra-revoke') }, 8000).then(function () { load(); });
              }
            });
          }
        });
    }

    load();
  };
})();
