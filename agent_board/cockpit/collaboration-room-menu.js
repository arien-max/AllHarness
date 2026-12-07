(function(){
  'use strict';

  var MENU_ID = 'mas-room-ctx-menu';
  var menuNode = null;
  var activeCard = null;

  function tr(zh, en){
    return (typeof state !== 'undefined' && state.lang === 'en') ? en : zh;
  }

  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
    });
  }

  function actions(){
    return window.__masRoomActions || null;
  }

  function menuIcon(kind){
    var paths = {
      copy: '<rect x="5" y="5" width="8.5" height="8.5" rx="1.7"/><path d="M3.5 10.5H3a1.5 1.5 0 0 1-1.5-1.5V3A1.5 1.5 0 0 1 3 1.5h6A1.5 1.5 0 0 1 10.5 3v.5"/>',
      trash: '<path d="M2.8 4.4h10.4M6 4.4V3.1a1 1 0 0 1 1-1h2a1 1 0 0 1 1 1v1.3M4.4 4.4l.6 8.2a1.2 1.2 0 0 0 1.2 1.1h3.6a1.2 1.2 0 0 0 1.2-1.1l.6-8.2M6.7 7.1v4M9.3 7.1v4"/>',
      restore: '<path d="M3.2 7.5a5 5 0 1 1 1.4 3.5"/><path d="M2.6 4.1v3.4H6"/><path d="M8.1 5.6v2.7l1.8 1.1"/>',
      archive: '<rect x="2.2" y="3" width="11.6" height="3" rx="1"/><path d="M3.4 6v6.2a1.2 1.2 0 0 0 1.2 1.2h6.8a1.2 1.2 0 0 0 1.2-1.2V6M6.5 9.2h3"/>'
    }[kind] || '';
    return '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false" fill="none" stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round">' + paths + '</svg>';
  }

  function suggestDuplicateName(baseName){
    var raw = String(baseName || '').trim() || tr('新讨论群', 'New discussion');
    var act = actions();
    var rooms = (act && typeof act.getRooms === 'function') ? (act.getRooms() || []) : [];
    var used = Object.create(null);
    rooms.forEach(function(r){ if(r && r.name) used[String(r.name)] = true; });
    var suffixBase = tr(' (新讨论)', ' (Copy)');
    var candidate = (raw.slice(0, Math.max(1, 80 - suffixBase.length)) + suffixBase).trim();
    if(!used[candidate]) return candidate;
    for(var i = 2; i < 50; i++){
      var suffixN = tr(' (新讨论 ' + i + ')', ' (Copy ' + i + ')');
      var next = (raw.slice(0, Math.max(1, 80 - suffixN.length)) + suffixN).trim();
      if(!used[next]) return next;
    }
    return candidate.slice(0, 80);
  }

  function closeMenu(){
    if(activeCard){
      activeCard.classList.remove('is-ctx-open');
      activeCard = null;
    }
    if(menuNode && menuNode.parentNode){
      menuNode.parentNode.removeChild(menuNode);
    }
    menuNode = null;
  }

  function formatDeletedTime(ts){
    var n = Number(ts) || 0;
    if(!n) return '--';
    if(window.MasUnread && typeof MasUnread.formatExactTime === 'function'){
      return MasUnread.formatExactTime(n, false);
    }
    try{
      return new Date(n * 1000).toLocaleString();
    }catch(e){
      return '--';
    }
  }

  function copyWebToggleState(oldId, newId){
    if(!oldId || !newId) return;
    try{
      var val = localStorage.getItem('allharness.mas.web.' + oldId);
      if(val === '1' || val === '0'){
        localStorage.setItem('allharness.mas.web.' + newId, val);
      }
    }catch(e){}
  }

  function openDuplicateModal(room){
    if(!room || !room.id || typeof window.openModal !== 'function') return;
    closeMenu();
    var act = actions();
    if(!act) return;
    var defaultName = suggestDuplicateName(room.name);
    var membersCount = Array.isArray(room.members) ? room.members.length : 0;
    var proj = room.projectId && typeof act.projectById === 'function' ? act.projectById(room.projectId) : null;
    var projLabel = room.projectId ? ((proj && (proj.label || proj.key)) || room.projectId) : tr('默认分区讨论', 'Default workspace');
    var bodyHtml =
      '<div class="mas-dup-form">' +
        '<p class="mas-dup-desc">' + esc(tr(
          '基于「' + (room.name || '') + '」的群成员、调度约束、MCP/Skills 与预算配置新建空白群聊（不携带历史消息和任务记录）。',
          'Create a blank room from "' + (room.name || '') + '" with its members, instructions, MCP/Skills and budgets (no chat or run history).'
        )) + '</p>' +
        '<div class="mas-dup-meta">' +
          '<span>' + esc(membersCount + tr(' 位成员', ' members')) + '</span>' +
          '<span>' + esc(projLabel) + '</span>' +
        '</div>' +
        '<label class="mas-dup-field">' +
          '<span>' + esc(tr('新讨论群名称', 'New room name')) + '</span>' +
          '<input id="mas-dup-name" type="text" maxlength="80" value="' + esc(defaultName) + '" placeholder="' + esc(tr('输入新的群聊名称', 'Enter new room name')) + '">' +
        '</label>' +
        '<p id="mas-dup-err" class="mas-ctx-err" hidden></p>' +
      '</div>';

    var submitting = false;
    window.openModal(
      tr('复制空白群聊', 'Duplicate as blank room'),
      bodyHtml,
      function(close){
        if(submitting) return false;
        var input = document.getElementById('mas-dup-name');
        var errEl = document.getElementById('mas-dup-err');
        var okBtn = document.getElementById('m-ok');
        var nextName = (input ? input.value : '').trim();
        if(!nextName){
          if(errEl){ errEl.textContent = tr('请输入新的群聊名称', 'Please enter a room name'); errEl.hidden = false; }
          if(input) input.focus();
          return false;
        }
        if(nextName.length > 80){
          if(errEl){ errEl.textContent = tr('群名称不能超过 80 个字符', 'Room name cannot exceed 80 characters'); errEl.hidden = false; }
          if(input) input.focus();
          return false;
        }
        submitting = true;
        if(errEl) errEl.hidden = true;
        if(okBtn) okBtn.disabled = true;
        act.request('/room/duplicate', { roomId: room.id, name: nextName })
          .then(function(res){
            var created = res && res.room;
            if(created && created.id){
              copyWebToggleState(room.id, created.id);
              close();
              return Promise.resolve(act.selectAndReload(created.id)).then(function(){
                act.toast(tr('已新开空白群聊「' + (created.name || nextName) + '」', 'Created blank room "' + (created.name || nextName) + '"'));
              });
            }
            close();
            return act.reloadCatalog();
          })
          .catch(function(err){
            submitting = false;
            if(okBtn && okBtn.isConnected) okBtn.disabled = false;
            var msg = (err && err.message) ? err.message : String(err || tr('复制失败', 'Duplicate failed'));
            if(errEl && errEl.isConnected){
              errEl.textContent = msg;
              errEl.hidden = false;
            }else{
              act.fail(err);
            }
          });
        return false;
      },
      tr('创建并打开', 'Create & open')
    );

    setTimeout(function(){
      var input = document.getElementById('mas-dup-name');
      if(!input) return;
      input.focus();
      input.select();
      input.addEventListener('keydown', function(ev){
        if(ev.key === 'Enter'){
          ev.preventDefault();
          var okBtn = document.getElementById('m-ok');
          if(okBtn && !okBtn.disabled) okBtn.click();
        }else if(ev.key === 'Escape'){
          ev.preventDefault();
          var cancelBtn = document.getElementById('m-cancel');
          if(cancelBtn) cancelBtn.click();
        }
      });
    }, 20);
  }

  function openDeleteModal(room){
    if(!room || !room.id || typeof window.openModal !== 'function') return;
    closeMenu();
    var act = actions();
    if(!act) return;
    var bodyHtml =
      '<div class="mas-del-wrap">' +
        '<p class="mas-del-title">' + esc(tr('确定删除群聊「' + (room.name || '') + '」？', 'Delete room "' + (room.name || '') + '"?')) + '</p>' +
        '<p class="mas-del-note">' + esc(tr(
          '删除为可恢复操作：群聊将移入回收站，历史消息、任务记录与群配置完整保留，随时可在回收站一键找回。',
          'This delete is recoverable: the room moves to trash with all messages, runs and settings intact, and can be restored anytime.'
        )) + '</p>' +
        '<p id="mas-del-err" class="mas-ctx-err" hidden></p>' +
      '</div>';

    var submitting = false;
    window.openModal(
      tr('删除群聊（可找回）', 'Delete room (recoverable)'),
      bodyHtml,
      function(close){
        if(submitting) return false;
        var errEl = document.getElementById('mas-del-err');
        var okBtn = document.getElementById('m-ok');
        submitting = true;
        if(errEl) errEl.hidden = true;
        if(okBtn) okBtn.disabled = true;
        act.archiveRoom(room.id, true, { silentToast: true })
          .then(function(){
            close();
            act.toast(tr('已删除群聊「' + (room.name || '') + '」，可在回收站找回', 'Moved "' + (room.name || '') + '" to trash — recoverable'));
          })
          .catch(function(err){
            submitting = false;
            if(okBtn && okBtn.isConnected) okBtn.disabled = false;
            var msg = (err && err.message) ? err.message : String(err || tr('删除失败', 'Delete failed'));
            if(errEl && errEl.isConnected){
              errEl.textContent = msg;
              errEl.hidden = false;
            }else{
              act.fail(err);
            }
          });
        return false;
      },
      tr('移入回收站', 'Move to trash')
    );

    var okBtn = document.getElementById('m-ok');
    if(okBtn){
      okBtn.classList.remove('primary');
      okBtn.classList.add('mas-btn-danger');
    }
  }

  function renderTrashRowsHtml(items){
    var act = actions();
    if(!items.length){
      return '<div class="mas-trash-empty">' + esc(tr('回收站为空，暂无已删除的群聊。', 'Trash is empty. No deleted rooms.')) + '</div>';
    }
    return items.map(function(r){
      var membersCount = Array.isArray(r.members) ? r.members.length : 0;
      var proj = r.projectId && act && typeof act.projectById === 'function' ? act.projectById(r.projectId) : null;
      var projText = r.projectId ? ((proj && (proj.label || proj.key)) || r.projectId) : tr('默认分区', 'Default');
      var deletedAt = formatDeletedTime(r.archivedAt || r.updatedAt);
      return '<div class="mas-trash-row" data-room-id="' + esc(r.id) + '">' +
        '<div class="mas-trash-info">' +
          '<strong>' + esc(r.name || r.id) + '</strong>' +
          '<small>' + esc(membersCount + tr(' 位成员', ' members') + ' · ' + projText + ' · ' + tr('删除于 ', 'Deleted ') + deletedAt) + '</small>' +
        '</div>' +
        '<div class="mas-trash-acts">' +
          '<button type="button" class="btn sm primary" data-trash-act="restore" data-id="' + esc(r.id) + '">' + esc(tr('找回', 'Restore')) + '</button>' +
          '<button type="button" class="btn sm" data-trash-act="duplicate" data-id="' + esc(r.id) + '">' + esc(tr('复制新开', 'Duplicate')) + '</button>' +
        '</div>' +
      '</div>';
    }).join('');
  }

  function openTrashModal(){
    if(typeof window.openModal !== 'function') return;
    closeMenu();
    var act = actions();
    if(!act) return;
    var bodyHtml =
      '<div class="mas-trash-modal">' +
        '<p class="mas-trash-hint">' + esc(tr('已删除的群聊保留全部消息与配置，可随时一键找回或基于配置复制新群。', 'Deleted rooms keep all messages and settings. Restore anytime or duplicate as a blank room.')) + '</p>' +
        '<div id="mas-trash-list" class="mas-trash-list"><div class="mas-trash-empty">' + esc(tr('正在加载回收站…', 'Loading trash…')) + '</div></div>' +
        '<p id="mas-trash-err" class="mas-ctx-err" hidden></p>' +
      '</div>';

    var currentClose = null;
    window.openModal(
      tr('群聊回收站（可找回）', 'Room trash (recoverable)'),
      bodyHtml,
      function(){ return true; },
      tr('关闭', 'Close'),
      'lg'
    );
    var cancelBtn = document.getElementById('m-cancel');
    if(cancelBtn) cancelBtn.style.display = 'none';
    var closeBtn = document.getElementById('m-close');
    currentClose = function(){ if(closeBtn) closeBtn.click(); };

    var archivedRooms = [];
    act.request('?lite=1&includeArchived=1')
      .then(function(res){
        var list = (res && res.rooms) || [];
        archivedRooms = list.filter(function(r){ return !!(r && r.archived); });
        archivedRooms.sort(function(a, b){
          return (Number(b.archivedAt || b.updatedAt || 0) - Number(a.archivedAt || a.updatedAt || 0));
        });
        var box = document.getElementById('mas-trash-list');
        if(box) box.innerHTML = renderTrashRowsHtml(archivedRooms);
      })
      .catch(function(err){
        var box = document.getElementById('mas-trash-list');
        if(box) box.innerHTML = '';
        var errEl = document.getElementById('mas-trash-err');
        if(errEl){
          errEl.textContent = (err && err.message) ? err.message : String(err || tr('加载回收站失败', 'Failed to load trash'));
          errEl.hidden = false;
        }
      });

    setTimeout(function(){
      var box = document.getElementById('mas-trash-list');
      if(!box) return;
      box.addEventListener('click', function(ev){
        var btn = ev.target.closest('[data-trash-act]');
        if(!btn || btn.disabled) return;
        var rid = btn.dataset.id;
        var target = archivedRooms.find(function(r){ return r.id === rid; });
        if(!target) return;
        if(btn.dataset.trashAct === 'duplicate'){
          if(currentClose) currentClose();
          openDuplicateModal(target);
          return;
        }
        if(btn.dataset.trashAct === 'restore'){
          btn.disabled = true;
          var errEl = document.getElementById('mas-trash-err');
          if(errEl) errEl.hidden = true;
          act.archiveRoom(target.id, false, { openAfter: true, silentToast: true })
            .then(function(){
              if(currentClose) currentClose();
              act.toast(tr('已找回群聊「' + (target.name || '') + '」', 'Restored room "' + (target.name || '') + '"'));
            })
            .catch(function(err){
              if(btn.isConnected) btn.disabled = false;
              if(errEl && errEl.isConnected){
                errEl.textContent = (err && err.message) ? err.message : String(err || tr('找回失败', 'Restore failed'));
                errEl.hidden = false;
              }else{
                act.fail(err);
              }
            });
        }
      });
    }, 10);
  }

  function buildMenuItem(opts){
    var cls = 'mas-ctx-item' + (opts.danger ? ' is-danger' : '') + (opts.primary ? ' is-primary' : '');
    return '<button type="button" class="' + cls + '" role="menuitem" data-ctx-act="' + esc(opts.act) + '">' +
      '<span class="mas-ctx-ico">' + menuIcon(opts.icon) + '</span>' +
      '<span class="mas-ctx-copy"><strong>' + esc(opts.label) + '</strong>' +
      (opts.sub ? '<small>' + esc(opts.sub) + '</small>' : '') +
      '</span></button>';
  }

  function showContextMenu(x, y, room, cardNode){
    closeMenu();
    var node = document.createElement('div');
    node.id = MENU_ID;
    node.className = 'mas-ctx-menu';
    node.setAttribute('role', 'menu');
    node.setAttribute('aria-label', tr('群聊操作菜单', 'Room actions'));

    var itemsHtml = '';
    if(room && room.archived){
      itemsHtml =
        '<div class="mas-ctx-head">' + esc(room.name || '') + ' <em>' + esc(tr('已删除', 'Deleted')) + '</em></div>' +
        buildMenuItem({ act: 'restore', icon: 'restore', primary: true, label: tr('找回群聊', 'Restore room'), sub: tr('恢复到任务群聊列表并打开', 'Restore to active list and open') }) +
        buildMenuItem({ act: 'duplicate', icon: 'copy', label: tr('复制为空白群聊', 'Duplicate as blank room'), sub: tr('沿用成员与配置，改名新开空白讨论', 'Reuse members & settings with a new name') }) +
        '<div class="mas-ctx-sep" role="separator"></div>' +
        buildMenuItem({ act: 'trash', icon: 'archive', label: tr('群聊回收站管理', 'Manage room trash'), sub: tr('查看全部可找回的已删除群聊', 'Browse all recoverable deleted rooms') });
    }else if(room){
      itemsHtml =
        '<div class="mas-ctx-head">' + esc(room.name || '') + '</div>' +
        buildMenuItem({ act: 'duplicate', icon: 'copy', label: tr('复制群聊', 'Duplicate room'), sub: tr('空白新开，仅需改名即可讨论', 'Start a blank room with a new name') }) +
        buildMenuItem({ act: 'delete', icon: 'trash', danger: true, label: tr('删除群聊', 'Delete room'), sub: tr('移入回收站，保留记录随时可找回', 'Move to trash — recoverable anytime') }) +
        '<div class="mas-ctx-sep" role="separator"></div>' +
        buildMenuItem({ act: 'trash', icon: 'archive', label: tr('群聊回收站（找回已删）', 'Room trash (restore deleted)') });
    }else{
      itemsHtml =
        buildMenuItem({ act: 'trash', icon: 'archive', label: tr('群聊回收站（找回已删）', 'Room trash (restore deleted)'), sub: tr('查看并找回之前删除的群聊', 'View and restore deleted rooms') });
    }

    node.innerHTML = itemsHtml;
    document.body.appendChild(node);
    menuNode = node;
    if(cardNode){
      activeCard = cardNode;
      activeCard.classList.add('is-ctx-open');
    }

    var vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    var vh = window.innerHeight || document.documentElement.clientHeight || 800;
    var rect = node.getBoundingClientRect();
    var left = Math.max(8, Math.min(x, vw - rect.width - 8));
    var top = Math.max(8, Math.min(y, vh - rect.height - 8));
    node.style.left = left + 'px';
    node.style.top = top + 'px';

    node.addEventListener('click', function(ev){
      var item = ev.target.closest('[data-ctx-act]');
      if(!item) return;
      var actName = item.dataset.ctxAct;
      closeMenu();
      var act = actions();
      if(actName === 'duplicate' && room){
        openDuplicateModal(room);
      }else if(actName === 'delete' && room){
        openDeleteModal(room);
      }else if(actName === 'restore' && room && act){
        act.archiveRoom(room.id, false, { openAfter: true, silentToast: true })
          .then(function(){
            act.toast(tr('已找回群聊「' + (room.name || '') + '」', 'Restored room "' + (room.name || '') + '"'));
          })
          .catch(act.fail);
      }else if(actName === 'trash'){
        openTrashModal();
      }
    });

    var firstItem = node.querySelector('[data-ctx-act]');
    if(firstItem && typeof firstItem.focus === 'function'){
      try{ firstItem.focus({ preventScroll: true }); }catch(e){}
    }
  }

  function afterRoomListSync(listNode, includeArchived){
    if(!listNode || !listNode.parentNode) return;
    var sidebar = listNode.parentNode;
    var bar = sidebar.querySelector('.mas-trash-bar');
    if(!includeArchived){
      if(bar && bar.parentNode) bar.parentNode.removeChild(bar);
      return;
    }
    if(!bar){
      bar = document.createElement('div');
      bar.className = 'mas-trash-bar';
      sidebar.insertBefore(bar, listNode);
    }
    bar.innerHTML =
      '<span>' + esc(tr('已展开回收站 · 右键可一键找回', 'Trash visible · Right-click to restore')) + '</span>' +
      '<button type="button" class="btn sm" data-mas="open-room-trash">' + esc(tr('回收站管理', 'Trash')) + '</button>';
  }

  function openContextClearModal(){
    var act = actions();
    if(!act || typeof window.openModal !== 'function'){
      if(act && typeof act.toast === 'function') act.toast(tr('当前页面未就绪，请刷新后重试', 'UI not ready, please refresh'));
      return;
    }
    var roomId = (typeof act.getRoomId === 'function') ? act.getRoomId() : '';
    if(!roomId){
      if(typeof act.toast === 'function') act.toast(tr('请先选择一个群聊', 'Select a room first'));
      return;
    }
    var detail = (typeof act.getDetail === 'function') ? act.getDetail() : null;
    var room = (detail && detail.room) || (act.getRooms() || []).find(function(r){ return r && r.id === roomId; }) || {id: roomId, name: ''};
    var ctxSt = (typeof act.getContextStats === 'function') ? act.getContextStats() : {activeTokens: 0, tokenBudget: 524288, usagePct: 0};
    var latestRun = (detail && detail.runs && detail.runs[0]) || null;
    var hasActive = Boolean(
      (window.MasConcurrent && typeof MasConcurrent.hasActiveRuns === 'function' && MasConcurrent.hasActiveRuns(detail))
      || (latestRun && ['queued', 'running', 'awaiting_approval'].indexOf(latestRun.status) >= 0)
    );
    var fmtTok = function(n){ n = Number(n) || 0; return n >= 1000 ? (n / 1000).toFixed(1) + 'K' : String(n); };
    var bodyHtml =
      '<div class="mas-ctx-clear-modal">' +
        '<div class="mas-ctx-clear-meta">' +
          '<span>' + esc(tr('当前群聊：', 'Room: ')) + '<strong>' + esc(room.name || roomId.slice(0, 8)) + '</strong></span>' +
          '<span>' + esc(tr('活跃上下文：', 'Active context: ')) + '<strong>' + esc(fmtTok(ctxSt.activeTokens) + ' / ' + fmtTok(ctxSt.tokenBudget) + ' · ' + (Number(ctxSt.usagePct) || 0).toFixed(1) + '%') + '</strong></span>' +
        '</div>' +
        (hasActive
          ? '<div class="mas-ctx-clear-warn">' + esc(tr('当前群聊仍有任务正在执行，请先停止任务后再清空上下文。', 'A task is currently running in this room. Stop it before clearing context.')) + '</div>'
          : '') +
        '<div class="mas-ctx-clear-cards">' +
          '<div class="mas-ctx-clear-card is-rec">' +
            '<div>' +
              '<h4>' + esc(tr('归档并清空上下文', 'Archive & Clear')) + ' <span class="badge">' + esc(tr('推荐', 'Recommended')) + '</span></h4>' +
              '<p>' + esc(tr('先将当前对话与研究产出 100% 无损归档为 Markdown 原文档案并写入知识库，再把活跃上下文窗口、长期记忆摘要与历史尾窗归零，界面报错与旧记录同步清空收起。', 'Writes a 100% lossless Markdown archive and KB entry first, resets active context, working memory, and chat tail to 0%, and collapses prior errors & messages.')) + '</p>' +
            '</div>' +
            '<button type="button" class="btn sm primary" id="mas-ctx-act-archive-clear" data-clear-mode="archive_and_clear"' + (hasActive ? ' disabled' : '') + '>' + esc(tr('归档并清空', 'Archive & Clear')) + '</button>' +
          '</div>' +
          '<div class="mas-ctx-clear-card">' +
            '<div>' +
              '<h4>' + esc(tr('直接清空上下文', 'Direct Clear')) + '</h4>' +
              '<p>' + esc(tr('不生成归档、不调用压缩模型，立即把当前活跃上下文窗口、长期记忆摘要与历史尾窗归零，后续任务从空白上下文重新开始（清空前历史记录与报错自动收起至上方「加载更早历史消息」，随时可展开回看）。', 'Skips archival & compaction and immediately resets active context, memory summary, and chat tail to 0% (prior logs & errors collapse into Load older messages).')) + '</p>' +
              '<label class="mas-ctx-clear-confirm"><input type="checkbox" id="mas-ctx-clear-confirm-direct"' + (hasActive ? ' disabled' : '') + '> <span>' + esc(tr('我已知晓不写归档且不可撤销', 'I understand this skips archival and cannot be undone')) + '</span></label>' +
            '</div>' +
            '<button type="button" class="btn sm mas-btn-danger" id="mas-ctx-act-direct-clear" data-clear-mode="clear_only" disabled>' + esc(tr('直接清空', 'Direct Clear')) + '</button>' +
          '</div>' +
        '</div>' +
        '<label class="mas-ctx-clear-opt">' +
          '<input type="checkbox" id="mas-ctx-clear-keep-pinned" checked> ' +
          '<span>' + esc(tr('保留群置顶约束与硬规则', 'Keep pinned notes & room constraints')) + '</span>' +
        '</label>' +
        '<p id="mas-ctx-clear-err" class="mas-ctx-err" hidden></p>' +
      '</div>';

    var submitting = false;
    window.openModal(
      tr('清空当前上下文', 'Clear Current Context'),
      bodyHtml,
      function(){ return false; },
      tr('关闭', 'Close')
    );

    var okBtn = document.getElementById('m-ok');
    if(okBtn) okBtn.style.display = 'none';

    function runClear(mode){
      if(submitting || hasActive) return;
      submitting = true;
      var btnA = document.getElementById('mas-ctx-act-archive-clear');
      var btnB = document.getElementById('mas-ctx-act-direct-clear');
      var keepEl = document.getElementById('mas-ctx-clear-keep-pinned');
      var errEl = document.getElementById('mas-ctx-clear-err');
      if(errEl) errEl.hidden = true;
      if(btnA) btnA.disabled = true;
      if(btnB) btnB.disabled = true;
      var activeBtn = (mode === 'archive_and_clear') ? btnA : btnB;
      if(activeBtn) activeBtn.textContent = tr('处理中…', 'Working…');

      act.request('/context/clear', {
        roomId: roomId,
        mode: mode,
        keepPinned: keepEl ? !!keepEl.checked : true
      }, 60000).then(function(res){
        var cancelBtn = document.getElementById('m-cancel');
        if(cancelBtn) cancelBtn.click();
        if(typeof act.clearError === 'function') act.clearError();
        var ctxGroup = document.getElementById('mas-ctx-group');
        if(ctxGroup){
          ctxGroup.removeAttribute('data-compact-done');
          ctxGroup.removeAttribute('data-compacting');
        }
        if(window.__masFastHelpers && typeof window.__masFastHelpers.evictFullRoomCache === 'function'){
          window.__masFastHelpers.evictFullRoomCache(roomId);
        }
        if(window.MasHistory && typeof window.MasHistory.clearOlderBuffer === 'function'){
          window.MasHistory.clearOlderBuffer(roomId);
        }
        var r = (res && res.result) || {};
        var archId = (r.archiveDoc && r.archiveDoc.archiveId) ? (' · ' + r.archiveDoc.archiveId) : '';
        act.toast(
          mode === 'archive_and_clear'
            ? (tr('已归档并清空上下文', 'Archived & cleared context') + archId)
            : tr('已直接清空当前上下文', 'Context cleared directly')
        );
        if(typeof act.loadRoom === 'function') return act.loadRoom(true);
      }).catch(function(err){
        submitting = false;
        var confirmEl = document.getElementById('mas-ctx-clear-confirm-direct');
        if(btnA && btnA.isConnected){ btnA.disabled = hasActive; btnA.textContent = tr('归档并清空', 'Archive & Clear'); }
        if(btnB && btnB.isConnected){ btnB.disabled = hasActive || !(confirmEl && confirmEl.checked); btnB.textContent = tr('直接清空', 'Direct Clear'); }
        var msg = (err && err.message) ? err.message : String(err || tr('操作失败', 'Operation failed'));
        if(errEl && errEl.isConnected){
          errEl.textContent = msg;
          errEl.hidden = false;
        }else{
          act.fail(err);
        }
      });
    }

    var modalBox = document.querySelector('#m-body .mas-ctx-clear-modal') || document.querySelector('.mas-ctx-clear-modal');
    if(modalBox){
      modalBox.addEventListener('change', function(ev){
        if(ev.target && ev.target.id === 'mas-ctx-clear-confirm-direct'){
          var btnB = document.getElementById('mas-ctx-act-direct-clear');
          if(btnB) btnB.disabled = hasActive || submitting || !ev.target.checked;
        }
      });
      modalBox.addEventListener('click', function(ev){
        var btn = ev.target && ev.target.closest ? ev.target.closest('[data-clear-mode]') : null;
        if(!btn || btn.disabled) return;
        runClear(btn.getAttribute('data-clear-mode'));
      });
    }
  }

  function handleAction(action){
    if(action === 'open-room-trash'){
      openTrashModal();
      return true;
    }
    if(action === 'context-clear-modal'){
      openContextClearModal();
      return true;
    }
    return false;
  }

  document.addEventListener('contextmenu', function(ev){
    if(typeof state === 'undefined' || state.view !== 'collaboration') return;
    var listNode = ev.target && ev.target.closest ? ev.target.closest('#mas-workspace .mas-room-list') : null;
    if(!listNode) return;
    ev.preventDefault();
    var card = ev.target.closest('.mas-room[data-mas="open-room"][data-id]');
    var act = actions();
    var room = null;
    if(card && act && typeof act.getRooms === 'function'){
      var rid = card.dataset.id;
      room = (act.getRooms() || []).find(function(r){ return r && r.id === rid; }) || null;
      if(!room) return;
    }
    showContextMenu(ev.clientX, ev.clientY, room, card);
  });

  document.addEventListener('mousedown', function(ev){
    if(!menuNode) return;
    if(ev.button === 2 && ev.target && ev.target.closest && ev.target.closest('#mas-workspace .mas-room-list')) return;
    if(!menuNode.contains(ev.target)) closeMenu();
  });

  document.addEventListener('keydown', function(ev){
    if(!menuNode) return;
    var items = Array.prototype.slice.call(menuNode.querySelectorAll('[data-ctx-act]'));
    if(ev.key === 'Escape'){
      ev.preventDefault();
      closeMenu();
      return;
    }
    if(!items.length) return;
    var idx = items.indexOf(document.activeElement);
    if(ev.key === 'ArrowDown'){
      ev.preventDefault();
      items[(idx + 1) % items.length].focus();
    }else if(ev.key === 'ArrowUp'){
      ev.preventDefault();
      items[(idx - 1 + items.length) % items.length].focus();
    }else if(ev.key === 'Enter' && idx >= 0){
      ev.preventDefault();
      items[idx].click();
    }
  });

  window.addEventListener('scroll', closeMenu, true);
  window.addEventListener('resize', closeMenu);
  window.addEventListener('blur', closeMenu);
  window.addEventListener('cockpit:viewchange', closeMenu);

  window.MasRoomMenu = {
    openDuplicateModal: openDuplicateModal,
    openDeleteModal: openDeleteModal,
    openTrashModal: openTrashModal,
    openContextClearModal: openContextClearModal,
    closeMenu: closeMenu,
    afterRoomListSync: afterRoomListSync,
    handleAction: handleAction
  };
})();
