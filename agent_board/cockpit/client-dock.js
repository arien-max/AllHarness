/* Universal One-Page Client Switcher Dock + GUI Bridge Bar for #view-chat. */
(function () {
  var cgDockState = {
    filter: 'all',
    lastChatByClient: Object.create(null),
    configuring: false,
    syncing: false
  };

  function dockT(zh, en) {
    return (typeof acpText === 'function') ? acpText(zh, en) : zh;
  }

  function dockIsGui(h) {
    return !!(h && (h.guiBridge || h.chatEngine === 'gui-bridge' || h.kind === 'ide'));
  }

  function dockIndexChats() {
    var map = Object.create(null);
    var rows = (typeof cgState !== 'undefined' && Array.isArray(cgState.chats)) ? cgState.chats : [];
    var pinnedProj = (typeof cgState !== 'undefined' && cgState.projectKey) ? cgState.projectKey : '';
    for (var i = 0; i < rows.length; i++) {
      var c = rows[i];
      if (!c || c.status === 'closed' || !c.harness) continue;
      if (pinnedProj && c.projectKey && c.projectKey !== pinnedProj) continue;
      if (!map[c.harness]) map[c.harness] = num(c.id);
    }
    cgDockState.lastChatByClient = map;
  }

  function dockEngineTag(h) {
    if (!h) return 'CLI';
    if (dockIsGui(h)) {
      var chat = (typeof cgState !== 'undefined') ? cgState.detail : null;
      var curH = (chat && chat.harness) || '';
      var bMode = (chat && chat.bridgeInfo && chat.bridgeInfo.mode) || (chat && chat.meta && chat.meta.bridgeMode) || '';
      if (curH === h.id && bMode === 'companion-cli' && h.companionCli) return 'GUI→CLI';
      return 'GUI';
    }
    return (typeof cgHarnessTag === 'function') ? cgHarnessTag(h) : (h.supportsAcp ? 'ACP' : 'CLI');
  }

  function dockStatusDotClass(h) {
    if (!h) return 'offline';
    if (dockIsGui(h)) {
      var st = (h.guiActivity && h.guiActivity.state) || (h.ideRunning ? 'active' : 'offline');
      return st;
    }
    var rows = (typeof cgState !== 'undefined' && Array.isArray(cgState.chats)) ? cgState.chats : [];
    var hasRunning = rows.some(function (c) { return c && c.harness === h.id && c.running; });
    if (hasRunning) return 'working';
    return h.available ? 'active' : 'offline';
  }

  function dockSwitchClient(harnessId, opts) {
    if (!harnessId || typeof cgState === 'undefined') return;
    opts = opts || {};
    var curHarness = (cgState.detail && cgState.detail.harness) || cgState.harness || '';
    if (opts.carryContext && cgState.chatId && harnessId !== curHarness && typeof cgOpenSwitchHarnessModal === 'function') {
      cgOpenSwitchHarnessModal(harnessId);
      return;
    }
    if (harnessId === curHarness && cgState.chatId) return;

    dockIndexChats();
    if (typeof cgSwitchDraft === 'function') cgSwitchDraft('new');

    var targetChatId = cgDockState.lastChatByClient[harnessId] || 0;
    if (targetChatId > 0 && typeof cgSelectSession === 'function') {
      cgSelectSession(targetChatId, harnessId);
      return;
    }

    cgState.chatId = 0;
    cgState.detail = null;
    cgState.harness = harnessId;
    cgState.model = '';
    cgState.effort = '';
    cgState.permissionMode = 'default';
    if (typeof cgPersistChatId === 'function') cgPersistChatId(0);
    if (typeof cgLoadModels === 'function') cgLoadModels(harnessId);
    if (typeof cgRenderSelectors === 'function') cgRenderSelectors();
    if (typeof cgRenderHeader === 'function') cgRenderHeader();
    if (typeof cgRenderSidebar === 'function') cgRenderSidebar();
    if (typeof cgRenderThread === 'function') cgRenderThread();
  }

  function renderBridgeBar(activeSpec) {
    var bar = $('cg-gui-bridge-bar');
    if (!bar) return;
    if (!activeSpec) {
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    if (!dockIsGui(activeSpec)) {
      if (activeSpec.ideExecutable || activeSpec.ideRunning) {
        var deskRun = !!activeSpec.ideRunning;
        var canLog = !!(activeSpec.login && activeSpec.login.supported && typeof state !== 'undefined' && state.role === 'operator');
        bar.hidden = false;
        bar.innerHTML =
          '<div class="cg-bridge-meta">' +
            '<span class="chip ' + (deskRun ? 'green' : '') + '">' + esc((activeSpec.label || activeSpec.id) + ' Desktop · ' + (deskRun ? dockT('运行中', 'Running') : dockT('已安装', 'Installed'))) + '</span>' +
            '<span class="chip blue">' + esc(dockT('官方账户共享', 'Official Account Shared')) + '</span>' +
          '</div>' +
          '<div class="cg-bridge-acts">' +
            '<button type="button" class="btn sm" data-cg-open-desktop="' + esc(activeSpec.id) + '">' + esc(dockT('打开桌面端', 'Open Desktop')) + '</button>' +
            (canLog ? '<button type="button" class="btn sm" data-cg-dock-login="' + esc(activeSpec.id) + '">' + esc(dockT('官方登录', 'Official Login')) + '</button>' : '') +
          '</div>';
        return;
      }
      bar.hidden = true;
      bar.innerHTML = '';
      return;
    }
    var chat = (typeof cgState !== 'undefined') ? cgState.detail : null;
    var bi = (chat && chat.bridgeInfo) || {};
    var act = activeSpec.guiActivity || {};
    var guiState = bi.guiState || act.state || (activeSpec.ideRunning ? 'active' : 'offline');
    var mode = bi.mode || (chat && chat.meta && chat.meta.bridgeMode) || 'mcp-bridge';
    var compCli = bi.companionCli || activeSpec.companionCli || '';
    var compAvail = bi.companionAvailable !== undefined ? !!bi.companionAvailable : false;
    var mcpOk = bi.mcpConfigured !== undefined ? !!bi.mcpConfigured : false;
    var sessTitle = (bi.activeSession && bi.activeSession.title) || (act.activeSession && act.activeSession.title) || '';
    var stCls = (guiState === 'working' || guiState === 'active') ? 'green' : (guiState === 'idle' ? 'warn' : '');

    var modeHtml = '';
    if (compCli) {
      modeHtml = '<div class="cg-dock-seg" role="group" aria-label="' + esc(dockT('桥接通道', 'Bridge mode')) + '">' +
        '<button type="button" class="cg-dock-fbtn' + (mode !== 'companion-cli' ? ' active' : '') + '" data-cg-bridge-mode="mcp-bridge">' + esc(dockT('桌面 MCP', 'Desktop MCP')) + '</button>' +
        '<button type="button" class="cg-dock-fbtn' + (mode === 'companion-cli' ? ' active' : '') + '"' + ((!compAvail && mode !== 'companion-cli') ? ' title="' + esc(dockT('需先安装伴生 CLI: ' + compCli, 'Install companion CLI: ' + compCli)) + '"' : '') + ' data-cg-bridge-mode="companion-cli">' + esc(dockT('伴生 CLI (' + compCli + ')', 'CLI (' + compCli + ')')) + '</button>' +
      '</div>';
    }

    var metaHtml = '<div class="cg-bridge-meta">' +
      '<span class="chip ' + stCls + '">' + esc((activeSpec.label || activeSpec.id) + ' · ' + guiState) + '</span>' +
      (mcpOk ? '<span class="chip green">MCP OK</span>' : '<span class="chip warn">' + esc(dockT('MCP 未配置', 'MCP Unconfigured')) + '</span>') +
      (sessTitle ? '<span class="dim" title="' + esc(sessTitle) + '">' + esc(short(sessTitle, 32)) + '</span>' : '') +
      (bi.bridgeTaskId ? '<span class="chip blue">#' + esc(String(bi.bridgeTaskId)) + '</span>' : '') +
    '</div>';

    var actsHtml = '<div class="cg-bridge-acts">' +
      modeHtml +
      (compCli && compAvail && typeof state !== 'undefined' && state.role === 'operator'
        ? '<button type="button" class="btn sm" data-cg-dock-login="' + esc(compCli) + '">' + esc(dockT('伴生 CLI 登录', 'CLI Login')) + '</button>'
        : '') +
      (cgState.chatId ? '<button type="button" class="btn sm" data-cg-bridge-sync' + (cgDockState.syncing ? ' disabled' : '') + '>' + esc(cgDockState.syncing ? dockT('同步中…', 'Syncing…') : dockT('同步回复', 'Sync Replies')) + '</button>' : '') +
      (cgState.chatId ? '<button type="button" class="btn sm" data-cg-bridge-open>' + esc(dockT('打开桌面端', 'Open App')) + '</button>' : '') +
      (!mcpOk && typeof state !== 'undefined' && state.role === 'operator'
        ? '<button type="button" class="btn sm primary" data-cg-bridge-install-mcp="' + esc(activeSpec.id) + '"' + (cgDockState.configuring ? ' disabled' : '') + '>' + esc(cgDockState.configuring ? dockT('写入中…', 'Writing…') : dockT('一键配置官方 MCP', 'Install MCP')) + '</button>'
        : '') +
    '</div>';

    bar.hidden = false;
    bar.innerHTML = metaHtml + actsHtml;
  }

  function renderClientDock() {
    if (typeof cgChatHarnesses !== 'function') return;
    var all = cgChatHarnesses();
    var cur = (typeof cgState !== 'undefined' && ((cgState.detail && cgState.detail.harness) || cgState.harness)) || '';
    var activeSpec = all.find(function (h) { return h.id === cur; }) || null;
    renderBridgeBar(activeSpec);
  }

  function bindDockEvents() {
    if (window.__cgDockBound) return;
    window.__cgDockBound = true;
    document.addEventListener('click', function (ev) {
      var ws = $('chat-workspace-root');
      if (!ws || !ws.contains(ev.target)) return;

      var mbtn = ev.target.closest('[data-cg-bridge-mode]');
      if (mbtn && typeof cgState !== 'undefined' && cgState.chatId) {
        var nextMode = mbtn.getAttribute('data-cg-bridge-mode') || 'mcp-bridge';
        acpPost('chat/update', { chatId: cgState.chatId, bridgeMode: nextMode }, 10000).then(function (res) {
          if (!res.ok || !res.body || !res.body.ok) {
            logOp((res.body && res.body.error) || res.error || dockT('切换桥接模式失败', 'Could not switch bridge mode'), true);
            return;
          }
          cgState.detail = res.body.chat;
          if (typeof cgRenderSelectors === 'function') cgRenderSelectors();
          renderClientDock();
          logOp(nextMode === 'companion-cli'
            ? dockT('已切换为伴生 CLI 直连模式', 'Switched to companion CLI mode')
            : dockT('已切换为桌面 MCP 收件箱桥接模式', 'Switched to Desktop MCP bridge mode'));
        });
        return;
      }
      if (ev.target.closest('[data-cg-bridge-sync]') && typeof cgState !== 'undefined' && cgState.chatId) {
        cgDockState.syncing = true;
        renderClientDock();
        Promise.resolve(typeof cgRefreshDetail === 'function' ? cgRefreshDetail() : null).finally(function () {
          cgDockState.syncing = false;
          renderClientDock();
        });
        return;
      }
      if (ev.target.closest('[data-cg-bridge-open]') && typeof cgState !== 'undefined' && cgState.chatId) {
        acpPost('chat/open-terminal', { chatId: cgState.chatId }, 10000).then(function (res) {
          if (!res.ok || !res.body || !res.body.ok) {
            logOp((res.body && res.body.error) || res.error || dockT('打开桌面端失败', 'Could not open desktop app'), true);
            return;
          }
          logOp(res.body.message || dockT('已触发桌面端窗口并同步剪贴板', 'Launched/focused desktop app & copied prompt'));
        });
        return;
      }
      var openDeskBtn = ev.target.closest('[data-cg-open-desktop]');
      if (openDeskBtn) {
        var dCid = openDeskBtn.getAttribute('data-cg-open-desktop') || '';
        acpPost('harnesses/open-ide', { harness: dCid, cwd: (typeof cgState !== 'undefined' && cgState.cwd) || '' }, 12000).then(function (res) {
          if (!res.ok || !res.body || !res.body.ok) {
            logOp((res.body && res.body.error) || res.error || dockT('打开桌面端失败', 'Could not open desktop app'), true);
            return;
          }
          logOp(res.body.message || dockT('已触发桌面端窗口', 'Launched desktop app'));
        });
        return;
      }
      var loginDockBtn = ev.target.closest('[data-cg-dock-login]');
      if (loginDockBtn) {
        var lCid = loginDockBtn.getAttribute('data-cg-dock-login') || '';
        acpPost('harnesses/login', { harness: lCid, cwd: (typeof cgState !== 'undefined' && cgState.cwd) || '' }, 15000).then(function (res) {
          if (!res.ok || !res.body || !res.body.ok) {
            logOp((res.body && res.body.error) || res.error || dockT('发起官方登录失败', 'Could not launch official login'), true);
            return;
          }
          logOp(res.body.message || dockT('已拉起官方登录终端', 'Launched official login terminal'));
        });
        return;
      }
      var instBtn = ev.target.closest('[data-cg-bridge-install-mcp]');
      if (instBtn) {
        var cid = instBtn.getAttribute('data-cg-bridge-install-mcp') || '';
        cgDockState.configuring = true;
        renderClientDock();
        fetch('/_board/mcp/admin/clients/configure', {
          method: 'POST',
          headers: headers({ 'Content-Type': 'application/json' }),
          body: JSON.stringify({ client: cid, action: 'install' })
        }).then(function (r) { return r.json(); }).then(function (body) {
          cgDockState.configuring = false;
          if (!body || !body.ok) {
            logOp((body && body.error) || dockT('写入官方 MCP 配置失败', 'MCP install failed'), true);
          } else {
            logOp(dockT('已写入官方 MCP 配置（原文件已自动备份）', 'Official MCP configured (backup created)'));
            if (typeof cgRefreshDetail === 'function' && typeof cgState !== 'undefined' && cgState.chatId) cgRefreshDetail();
          }
          renderClientDock();
        }).catch(function (err) {
          cgDockState.configuring = false;
          renderClientDock();
          logOp(String(err), true);
        });
      }
    });
  }

  bindDockEvents();
  window.cgRenderClientDock = renderClientDock;
  window.cgDockSwitchClient = dockSwitchClient;
  window.cgIsGuiHarness = dockIsGui;
  window.cgHarnessStatusDot = dockStatusDotClass;
})();
