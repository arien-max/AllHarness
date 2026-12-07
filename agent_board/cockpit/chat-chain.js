/* Durable Conversational Chain & Wait-State Orchestrator UI (window.cgChainMgr) */
(function () {
  'use strict';

  var st = {
    chatId: 0,
    activeChain: null,
    history: [],
    templates: [],
    projects: [],
    targets: { chats: [], dispatches: [], collabRooms: [], boardTasks: [] },
    templatesLoaded: false,
    targetsLoadedAt: 0,
    quickOpen: false,
    quickKind: 'shell_exec',
    tailExpanded: true,
    tickTimer: 0,
    lastFocusedInput: null
  };

  function t(zh, en) {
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

  function kindLabel(kind) {
    var map = {
      ai_turn: t('AI 指示回合', 'AI Turn'),
      shell_exec: t('执行命令/脚本', 'Shell Command'),
      wait_project: t('等待项目启动健康', 'Wait Project'),
      wait_http: t('HTTP 健康探活', 'HTTP Probe'),
      wait_port: t('TCP 端口监听', 'Port Probe'),
      wait_file: t('文件/日志信号', 'File/Log Signal'),
      wait_agent: t('等待其他 Agent', 'Wait Agent'),
      dispatch_agent: t('并行子 Agent 扇出', 'Dispatch Agents'),
      wait_timer: t('定时延迟等待', 'Timer Delay'),
      human_gate: t('人工审批门禁', 'Human Gate')
    };
    return map[kind] || kind;
  }

  function runStatusLabel(status) {
    var map = {
      draft: t('草稿', 'Draft'),
      running: t('调度运行中', 'Running'),
      waiting_turn: t('等待 AI 回合', 'Waiting AI Turn'),
      waiting_command: t('等待命令返回', 'Waiting Command'),
      waiting_project: t('等待项目启动', 'Waiting Project'),
      waiting_probe: t('等待探活信号', 'Waiting Probe'),
      waiting_agent: t('等待其他 Agent', 'Waiting Agent'),
      waiting_gate: t('等待人工审批', 'Awaiting Gate'),
      waiting_timer: t('定时等待中', 'Waiting Timer'),
      paused: t('已暂停', 'Paused'),
      completed: t('已完成', 'Completed'),
      failed: t('失败待处理', 'Failed'),
      cancelled: t('已终止', 'Cancelled')
    };
    return map[status] || status;
  }

  function stepStatusLabel(status) {
    var map = {
      pending: t('待执行', 'Pending'),
      running: t('执行中', 'Running'),
      waiting: t('监控等待中', 'Waiting'),
      awaiting_gate: t('待审批', 'Awaiting Gate'),
      succeeded: t('已完成', 'Succeeded'),
      failed: t('失败', 'Failed'),
      skipped: t('已跳过', 'Skipped'),
      cancelled: t('已取消', 'Cancelled')
    };
    return map[status] || status;
  }

  function postChain(path, body) {
    return fetchJson('/_board/api/chat/chains/' + path, {
      method: 'POST',
      headers: Object.assign({ 'Content-Type': 'application/json' }, hdrs()),
      body: JSON.stringify(body || {})
    }, 15000).then(function (res) {
      if (!res || !res.ok || !res.body || !res.body.ok) {
        var err = (res && res.body && res.body.error) || (res && res.error) || t('链路操作失败', 'Chain action failed');
        notify(err, true);
        return null;
      }
      if (res.body.chain) {
        applyChainUpdate(res.body.chain);
      }
      return res.body.chain || res.body;
    });
  }

  function ensureTargets(force) {
    if (!force && st.targetsLoadedAt && (Date.now() - st.targetsLoadedAt) < 8000) return Promise.resolve();
    return fetchJson('/_board/api/chat/chains/targets', { headers: hdrs() }, 8000).then(function (res) {
      if (res && res.ok && res.body && res.body.ok) {
        st.targets = res.body;
        st.targetsLoadedAt = Date.now();
      }
    }).catch(function () {});
  }

  function ensureTemplates(force) {
    if (st.templatesLoaded && !force) return Promise.resolve();
    return fetchJson('/_board/api/chat/chains/templates', { headers: hdrs() }, 8000).then(function (res) {
      if (res && res.ok && res.body && res.body.ok) {
        st.templates = res.body.templates || [];
        st.projects = res.body.projects || [];
        st.templatesLoaded = true;
      }
    }).catch(function () {});
  }

  function refreshChatChains(chatId) {
    var cid = Number(chatId || st.chatId || 0);
    if (!cid) {
      st.activeChain = null;
      st.history = [];
      renderLiveBar();
      renderPanel();
      return Promise.resolve();
    }
    return fetchJson('/_board/api/chat/chains?chatId=' + encodeURIComponent(cid) + '&limit=20', { headers: hdrs() }, 8000)
      .then(function (res) {
        if (Number(st.chatId || 0) !== cid) return;
        if (res && res.ok && res.body && res.body.ok) {
          st.history = res.body.items || [];
          st.activeChain = res.body.activeChain || null;
          renderLiveBar();
          renderPanel();
        }
      }).catch(function () {});
  }

  function applyChainUpdate(chain) {
    if (!chain) return;
    if (Number(chain.chatId || 0) !== Number(st.chatId || 0)) return;
    if (chain.active || chain.status === 'failed') {
      st.activeChain = chain;
    } else if (st.activeChain && Number(st.activeChain.id) === Number(chain.id)) {
      st.activeChain = null;
    }
    var found = false;
    st.history = (st.history || []).map(function (item) {
      if (Number(item.id) === Number(chain.id)) { found = true; return chain; }
      return item;
    });
    if (!found) st.history.unshift(chain);
    renderLiveBar();
    if (typeof cgState !== 'undefined' && cgState && cgState.rightTab === 'chain') {
      renderPanel();
    }
    syncTickTimer();
  }

  function syncTickTimer() {
    var active = st.activeChain && st.activeChain.active;
    if (active && !st.tickTimer) {
      st.tickTimer = setInterval(function () {
        var el = document.getElementById('cg-chain-elapsed');
        if (!el || !st.activeChain || !st.activeChain.currentStep) return;
        var ws = st.activeChain.currentStep.waitState || {};
        var base = Number(ws.elapsedSec || 0);
        if (ws.startedAt) {
          base = Math.max(0, Math.floor(Date.now() / 1000 - Number(ws.startedAt)));
        }
        el.textContent = base + 's' + (ws.timeoutSec ? (' / ' + ws.timeoutSec + 's') : '');
      }, 1000);
    } else if (!active && st.tickTimer) {
      clearInterval(st.tickTimer);
      st.tickTimer = 0;
    }
  }

  function stepSummaryText(step) {
    var cfg = step.config || {};
    if (step.kind === 'shell_exec') return cfg.command || '';
    if (step.kind === 'wait_project') return (cfg.projectKey || t('当前项目', 'Current project')) + ' (' + (cfg.action || 'monitor') + ')';
    if (step.kind === 'wait_http') return cfg.url || '';
    if (step.kind === 'wait_port') return (cfg.host || '127.0.0.1') + ':' + (cfg.port || '');
    if (step.kind === 'wait_file') return (cfg.path || '') + (cfg.pattern ? (' ~ /' + cfg.pattern + '/') : '');
    if (step.kind === 'wait_agent') return (cfg.targetType || 'chat') + ':' + (cfg.targetId || cfg.chatId || cfg.roomId || cfg.runId || cfg.taskId || (Array.isArray(cfg.targets) ? cfg.targets.length + ' targets' : ''));
    if (step.kind === 'dispatch_agent') return (Array.isArray(cfg.workers) ? (cfg.workers.length + ' workers') : (cfg.harness || 'codex')) + ' (' + (cfg.waitMode || 'all') + ')';
    if (step.kind === 'wait_timer') return (cfg.delaySec || 10) + 's';
    if (step.kind === 'human_gate') return cfg.prompt || t('等待人工确认', 'Human approval');
    if (step.kind === 'ai_turn') return cfg.prompt || '';
    return '';
  }

  function renderWaitDetail(run, curStep) {
    var ws = (curStep && curStep.waitState) || {};
    var parts = [];
    if (ws.phase === 'waiting_command') {
      parts.push(t('PID ', 'PID ') + (ws.pid || '-') + ' · ' + (ws.lineCount || 0) + t(' 行输出', ' lines'));
    } else if (ws.phase === 'waiting_project') {
      parts.push((ws.projectKey || '') + (ws.deployStage ? (' · ' + ws.deployStage) : '') + (ws.httpStatus ? (' · HTTP ' + ws.httpStatus) : '') + ' · ' + t('第 ', '#') + (ws.attempts || 0) + t(' 次', ''));
    } else if (ws.phase === 'waiting_probe') {
      if (ws.probeType === 'http') parts.push((ws.url || '') + ' · HTTP ' + (ws.httpStatus || '-') + ' · ' + (ws.healthyStreak || 0) + '/' + (ws.requiredStreak || 1));
      else if (ws.probeType === 'port') parts.push((ws.host || '127.0.0.1') + ':' + (ws.port || '') + ' · ' + (ws.isOpen ? 'OPEN' : 'CLOSED') + ' · #' + (ws.attempts || 0));
      else if (ws.probeType === 'file') parts.push((ws.path || '') + ' · ' + (ws.mode || 'exists') + ' · #' + (ws.attempts || 0));
    } else if (ws.phase === 'waiting_timer') {
      parts.push(t('剩余 ', 'Remaining ') + (ws.remainingSec != null ? ws.remainingSec : '-') + 's' + (ws.reason ? (' · ' + ws.reason) : ''));
    } else if (ws.phase === 'waiting_agent') {
      var tgts = Array.isArray(ws.targets) ? ws.targets : [];
      var chips = tgts.map(function (x) { return (x.label || x.id) + ':' + (x.status || 'running'); }).join(', ');
      parts.push((ws.settledCount || 0) + '/' + (ws.totalCount || tgts.length) + ' (' + (ws.joinMode || 'all') + ')' + (chips ? (' · ' + chips) : ''));
    } else if (ws.phase === 'waiting_turn') {
      parts.push(ws.reason || t('等待 AI 响应完成…', 'Waiting for AI turn…'));
    } else if (run.error) {
      parts.push(run.error);
    }
    var elapsed = ws.elapsedSec != null ? (ws.elapsedSec + 's' + (ws.timeoutSec ? (' / ' + ws.timeoutSec + 's') : '')) : '';
    var tail = ws.tail || (curStep && curStep.output && (curStep.output.tail || curStep.output.error)) || '';
    var html = '<div class="cg-chain-wait-detail"><span>' + h(parts.join(' · ')) + '</span>' +
      (elapsed ? '<span id="cg-chain-elapsed" class="chip">' + h(elapsed) + '</span>' : '') +
      '</div>';
    if (tail && st.tailExpanded) {
      html += '<pre class="cg-chain-tail">' + h(tail) + '</pre>';
    }
    return html;
  }

  function renderLiveBar() {
    var bar = document.getElementById('cg-chain-live-bar');
    var badge = document.getElementById('cg-chain-tab-badge');
    var run = st.activeChain;
    if (badge) badge.hidden = !(run && run.active);
    if (!bar) return;
    if (!run) {
      bar.hidden = true;
      bar.innerHTML = '';
      syncTickTimer();
      return;
    }
    bar.hidden = false;
    bar.className = 'cg-chain-live-bar' +
      (run.status === 'waiting_gate' ? ' is-gate' : '') +
      (run.status === 'failed' ? ' is-failed' : '') +
      (run.status === 'paused' ? ' is-paused' : '');

    var steps = run.steps || [];
    var curIdx = Number(run.currentStepIndex || 0);
    var curStep = steps[curIdx] || null;
    var pills = steps.map(function (s, idx) {
      var cls = 'cg-chain-pill';
      if (s.status === 'succeeded' || s.status === 'skipped') cls += ' is-done';
      else if (idx === curIdx && run.active) cls += ' is-active';
      else if (s.status === 'failed') cls += ' is-failed';
      return '<span class="' + cls + '" title="' + h(stepSummaryText(s)) + '">' + (idx + 1) + '. ' + h(s.title || kindLabel(s.kind)) + '</span>';
    }).join('');

    var actions = [];
    if (run.active && run.status !== 'paused') {
      actions.push('<button type="button" class="btn sm" data-chain-act="skip">' + h(t('跳过等待', 'Skip')) + '</button>');
      actions.push('<button type="button" class="btn sm" data-chain-act="pause">' + h(t('暂停', 'Pause')) + '</button>');
    }
    if (run.status === 'paused') {
      actions.push('<button type="button" class="btn sm primary" data-chain-act="resume">' + h(t('恢复继续', 'Resume')) + '</button>');
    }
    if (run.status === 'failed' || run.status === 'paused') {
      actions.push('<button type="button" class="btn sm" data-chain-act="retry">' + h(t('重试当前步', 'Retry')) + '</button>');
    }
    actions.push('<button type="button" class="btn sm" data-chain-act="toggle-tail">' + h(st.tailExpanded ? t('收起日志', 'Hide tail') : t('看日志', 'Tail')) + '</button>');
    actions.push('<button type="button" class="btn sm" data-chain-act="open-tab">' + h(t('编排面板', 'Chain')) + '</button>');
    if (run.active || run.status === 'failed') {
      actions.push('<button type="button" class="btn sm" data-chain-act="cancel">' + h(t('终止', 'Cancel')) + '</button>');
    }

    var gateHtml = '';
    if (run.status === 'waiting_gate' && curStep) {
      var ws = curStep.waitState || {};
      gateHtml = '<div class="cg-chain-gate-box">' +
        '<div style="font-size:12px;font-weight:600">' + h(ws.prompt || t('请确认是否放行继续', 'Approve to continue')) + '</div>' +
        '<textarea id="cg-chain-gate-override" placeholder="' + h(t('可选：微调下一步 AI 指示内容（留空则按原指令执行）', 'Optional: override next AI prompt')) + '">' + h(ws.defaultNextPrompt || '') + '</textarea>' +
        '<div style="display:flex;gap:6px;justify-content:flex-end">' +
          '<button type="button" class="btn sm" data-chain-act="gate-reject">' + h(t('拒绝并终止', 'Reject')) + '</button>' +
          '<button type="button" class="btn sm primary" data-chain-act="gate-approve">' + h(t('放行并继续下一步', 'Approve & Continue')) + '</button>' +
        '</div>' +
      '</div>';
    }

    bar.innerHTML =
      '<div class="cg-chain-live-head">' +
        '<div class="cg-chain-live-title"><span class="cg-chain-pulse"></span><span>' + h(run.title || t('任务链路', 'Task Chain')) + '</span><span class="chip blue">' + h(runStatusLabel(run.status)) + '</span></div>' +
        '<div class="cg-chain-live-actions">' + actions.join('') + '</div>' +
      '</div>' +
      '<div class="cg-chain-track">' + pills + '</div>' +
      renderWaitDetail(run, curStep) +
      gateHtml;

    syncTickTimer();
  }

  function renderQuickPopover() {
    var pop = document.getElementById('cg-chain-quick-pop');
    var btn = document.getElementById('cg-chain-quick-btn');
    if (btn) btn.classList.toggle('is-active', !!st.quickOpen);
    if (!pop) return;
    if (!st.quickOpen) {
      pop.hidden = true;
      return;
    }
    pop.hidden = false;
    var k = st.quickKind || 'shell_exec';
    var projOpts = (st.projects || []).map(function (p) {
      var cur = (typeof cgState !== 'undefined' && cgState && cgState.projectKey === p.key) ? ' selected' : '';
      return '<option value="' + h(p.key) + '"' + cur + '>' + h(p.label || p.key) + '</option>';
    }).join('');
    var condHtml = '';
    if (k === 'shell_exec') {
      condHtml = '<label class="cg-chain-field"><span>' + h(t('等待执行完成的命令/脚本', 'Command to wait for')) + '</span><input id="cg-cq-cmd" placeholder="pytest -q / npm run build"></label>';
    } else if (k === 'wait_project') {
      condHtml = '<div class="cg-chain-field-row">' +
        '<label class="cg-chain-field"><span>' + h(t('目标项目', 'Project')) + '</span><select id="cg-cq-proj">' + (projOpts || '<option value="">' + h(t('当前项目', 'Current')) + '</option>') + '</select></label>' +
        '<label class="cg-chain-field"><span>' + h(t('触发动作', 'Action')) + '</span><select id="cg-cq-pact"><option value="monitor">' + h(t('仅监听就绪', 'Monitor only')) + '</option><option value="start">' + h(t('启动并等待健康', 'Start & wait')) + '</option><option value="restart">' + h(t('重启并等待健康', 'Restart & wait')) + '</option><option value="deploy">' + h(t('托管发布并等待', 'Deploy & wait')) + '</option></select></label>' +
      '</div>';
    } else if (k === 'wait_http') {
      condHtml = '<label class="cg-chain-field"><span>' + h(t('探活 URL', 'Health URL')) + '</span><input id="cg-cq-url" value="http://127.0.0.1:8080/api/health"></label>';
    } else if (k === 'wait_port') {
      condHtml = '<div class="cg-chain-field-row">' +
        '<label class="cg-chain-field"><span>Host</span><input id="cg-cq-host" value="127.0.0.1"></label>' +
        '<label class="cg-chain-field"><span>Port</span><input id="cg-cq-port" type="number" value="8080"></label>' +
      '</div>';
    } else if (k === 'wait_file') {
      condHtml = '<div class="cg-chain-field-row">' +
        '<label class="cg-chain-field"><span>' + h(t('文件路径', 'File path')) + '</span><input id="cg-cq-fpath" placeholder="logs/app.log"></label>' +
        '<label class="cg-chain-field"><span>' + h(t('匹配正则（可选）', 'Regex (optional)')) + '</span><input id="cg-cq-fpat" placeholder="Started .*"></label>' +
      '</div>';
    } else if (k === 'wait_agent') {
      var tt = st.quickTargetType || 'chat';
      var listItems = [];
      if (tt === 'chat') {
        listItems = (st.targets.chats || []).filter(function (c) { return Number(c.id) !== Number(st.chatId || 0); }).map(function (c) {
          return '<option value="' + h(c.id) + '">#' + h(c.id) + ' ' + h(c.title) + ' [' + h(c.harness || c.status) + ']</option>';
        });
      } else if (tt === 'collab') {
        listItems = (st.targets.collabRooms || []).map(function (r) {
          return '<option value="' + h(r.roomId) + '">' + h(r.name) + (r.latestRunStatus ? (' [' + h(r.latestRunStatus) + ']') : '') + '</option>';
        });
      } else if (tt === 'mesh') {
        listItems = (st.targets.dispatches || []).map(function (d) {
          return '<option value="' + h(d.id) + '">' + h(d.agentName || d.id) + ' [' + h(d.status) + ']</option>';
        });
      } else if (tt === 'board_task') {
        listItems = (st.targets.boardTasks || []).map(function (bt) {
          return '<option value="' + h(bt.id) + '">#' + h(bt.id) + ' ' + h(bt.title) + ' [' + h(bt.status) + ']</option>';
        });
      }
      condHtml = '<div class="cg-chain-field-row">' +
        '<label class="cg-chain-field"><span>' + h(t('目标类型', 'Target type')) + '</span><select id="cg-cq-ttype">' +
          '<option value="chat"' + (tt === 'chat' ? ' selected' : '') + '>' + h(t('AI 对话会话', 'AI Chat')) + '</option>' +
          '<option value="collab"' + (tt === 'collab' ? ' selected' : '') + '>' + h(t('多Agent协作群聊', 'Collab Room')) + '</option>' +
          '<option value="mesh"' + (tt === 'mesh' ? ' selected' : '') + '>' + h(t('Agent Mesh 子任务', 'Mesh Dispatch')) + '</option>' +
          '<option value="board_task"' + (tt === 'board_task' ? ' selected' : '') + '>' + h(t('任务板任务', 'Board Task')) + '</option>' +
        '</select></label>' +
        '<label class="cg-chain-field"><span>' + h(t('汇合模式', 'Join mode')) + '</span><select id="cg-cq-jmode"><option value="all">all</option><option value="any">any</option></select></label>' +
      '</div>' +
      '<div class="cg-chain-field-row">' +
        '<label class="cg-chain-field"><span>' + h(t('选择在线目标', 'Pick live target')) + '</span><select id="cg-cq-tpick"><option value="">' + h(t('手动输入或选择…', 'Select or type below…')) + '</option>' + listItems.join('') + '</select></label>' +
        '<label class="cg-chain-field"><span>' + h(t('目标 ID（支持逗号分隔多个）', 'Target ID(s)')) + '</span><input id="cg-cq-tid" placeholder="chatId / roomId / disp_xxx"></label>' +
      '</div>';
    } else if (k === 'dispatch_agent') {
      condHtml = '<div class="cg-chain-field-row">' +
        '<label class="cg-chain-field"><span>Harness</span><select id="cg-cq-dharness"><option value="codex">codex</option><option value="claude-code">claude-code</option><option value="opencode">opencode</option><option value="devin">devin</option><option value="gemini-cli">gemini-cli</option><option value="deepseek-harness">deepseek-harness</option></select></label>' +
        '<label class="cg-chain-field"><span>' + h(t('等待模式', 'Wait mode')) + '</span><select id="cg-cq-dmode"><option value="all">' + h(t('等待完成 (all)', 'Wait all')) + '</option><option value="any">' + h(t('任一完成 (any)', 'Wait any')) + '</option><option value="none">' + h(t('仅异步派发 (none)', 'Async fork')) + '</option></select></label>' +
      '</div>' +
      '<label class="cg-chain-field"><span>' + h(t('子 Agent 执行任务指令', 'Subagent task spec')) + '</span><textarea id="cg-cq-dspec" rows="2" placeholder="' + h(t('输入派发给子 Agent 的独立任务…', 'Task specification for the subagent…')) + '"></textarea></label>';
    } else if (k === 'wait_timer') {
      condHtml = '<label class="cg-chain-field"><span>' + h(t('延迟秒数', 'Delay seconds')) + '</span><input id="cg-cq-delay" type="number" value="15"></label>';
    }

    var inp = document.getElementById('cg-input');
    var curTxt = inp ? inp.value.trim() : '';
    pop.innerHTML =
      '<div class="cg-chain-sec-head"><span>' + h(t('前置等待条件 → 自动发给 AI', 'Wait Condition -> Auto Send to AI')) + '</span><button type="button" class="btn sm" id="cg-cq-close">×</button></div>' +
      '<label class="cg-chain-field"><span>' + h(t('等待类型', 'Wait type')) + '</span><select id="cg-cq-kind">' +
        '<option value="shell_exec"' + (k === 'shell_exec' ? ' selected' : '') + '>' + h(t('命令/脚本执行完成', 'Shell command completes')) + '</option>' +
        '<option value="wait_project"' + (k === 'wait_project' ? ' selected' : '') + '>' + h(t('项目启动 / 发布健康就绪', 'Project startup / deploy healthy')) + '</option>' +
        '<option value="wait_http"' + (k === 'wait_http' ? ' selected' : '') + '>' + h(t('HTTP 接口探活返回 200', 'HTTP endpoint returns 200')) + '</option>' +
        '<option value="wait_port"' + (k === 'wait_port' ? ' selected' : '') + '>' + h(t('TCP 端口开始监听', 'TCP port listening')) + '</option>' +
        '<option value="wait_file"' + (k === 'wait_file' ? ' selected' : '') + '>' + h(t('日志/文件信号命中', 'Log / file signal matches')) + '</option>' +
        '<option value="wait_agent"' + (k === 'wait_agent' ? ' selected' : '') + '>' + h(t('等待其他 Agent 完成', 'Wait for other Agent(s)')) + '</option>' +
        '<option value="dispatch_agent"' + (k === 'dispatch_agent' ? ' selected' : '') + '>' + h(t('派发子 Agent 并等待汇合', 'Dispatch subagent & join')) + '</option>' +
        '<option value="wait_timer"' + (k === 'wait_timer' ? ' selected' : '') + '>' + h(t('定时延迟等待', 'Timer delay')) + '</option>' +
      '</select></label>' +
      condHtml +
      '<label class="cg-chain-field"><span>' + h(t('条件满足后发送给 AI 的下一步指示', 'Next AI instruction after ready')) + '</span><textarea id="cg-cq-prompt" rows="2" placeholder="' + h(t('例如：请根据命令输出或探活结果进行验收…', 'e.g. Verify the service after startup…')) + '">' + h(curTxt) + '</textarea></label>' +
      '<label style="display:flex;align-items:center;gap:6px;font-size:11.5px;color:var(--ink-2)"><input type="checkbox" id="cg-cq-repair"> ' + h(t('若失败，自动将错误退回 AI 修复并重测（最多 2 轮）', 'Auto route failures to AI for repair (max 2 rounds)')) + '</label>' +
      '<div style="display:flex;justify-content:space-between;align-items:center;gap:6px">' +
        '<button type="button" class="btn sm" id="cg-cq-open-builder">' + h(t('多步编排器…', 'Multi-step…')) + '</button>' +
        '<button type="button" class="btn sm primary" id="cg-cq-go">' + h(t('立即启动等待链路', 'Start Wait Chain')) + '</button>' +
      '</div>';
  }

  function renderPanel() {
    var host = document.getElementById('cg-rpanel-chain');
    if (!host) return;
    var run = st.activeChain;
    var activeHtml = '';
    if (run) {
      var nodes = (run.steps || []).map(function (s, idx) {
        var canEdit = s.status === 'pending' || s.status === 'failed' || s.status === 'awaiting_gate';
        var outText = (s.output && (s.output.summary || s.output.error)) || '';
        return '<div class="cg-chain-node is-' + h(s.status) + '">' +
          '<div class="cg-chain-node-head">' +
            '<strong style="font-size:12px">' + (idx + 1) + '. ' + h(s.title || kindLabel(s.kind)) + '</strong>' +
            '<span class="chip">' + h(stepStatusLabel(s.status)) + (s.repairRound ? (' · ' + t('自愈#', 'Repair#') + s.repairRound) : '') + '</span>' +
          '</div>' +
          '<div class="cg-chain-node-meta">' + h(kindLabel(s.kind)) + (stepSummaryText(s) ? (' · ' + h(stepSummaryText(s).slice(0, 120))) : '') + '</div>' +
          (outText ? '<div class="cg-chain-node-meta" style="color:var(--ink)">' + h(outText.slice(0, 180)) + '</div>' : '') +
          '<div class="cg-chain-node-actions">' +
            (canEdit ? '<button type="button" class="btn sm" data-chain-edit-step="' + s.id + '">' + h(t('编辑', 'Edit')) + '</button>' : '') +
            (s.status === 'pending' ? '<button type="button" class="btn sm" data-chain-move-step="' + s.id + ':up" title="' + h(t('上移', 'Move up')) + '">↑</button><button type="button" class="btn sm" data-chain-move-step="' + s.id + ':down" title="' + h(t('下移', 'Move down')) + '">↓</button><button type="button" class="btn sm" data-chain-del-step="' + s.id + '">' + h(t('删除', 'Del')) + '</button>' : '') +
          '</div>' +
        '</div>';
      }).join('');
      activeHtml =
        '<div class="cg-chain-sec-head"><span>' + h(t('当前链路', 'Active Chain')) + ' #' + run.id + '</span><button type="button" class="btn sm" data-chain-act="append-step">' + h(t('+ 追加步骤', '+ Add Step')) + '</button></div>' +
        '<div class="cg-chain-dag">' + nodes + '</div>';
    } else {
      activeHtml = '<div class="empty" style="padding:14px 8px">' + h(t('当前会话暂无运行中的任务链路，可从下方模板或「+ 新建链路」启动。', 'No active chain for this chat. Pick a template or create one below.')) + '</div>';
    }

    var tplsHtml = (st.templates || []).map(function (tpl) {
      return '<button type="button" class="cg-chain-tpl-card" data-chain-tpl="' + h(tpl.id) + '">' +
        '<strong>' + h(t(tpl.title, tpl.titleEn || tpl.title)) + '</strong>' +
        '<span>' + h(t(tpl.description, tpl.descriptionEn || tpl.description)) + '</span>' +
      '</button>';
    }).join('');

    var histItems = (st.history || []).filter(function (x) { return !run || Number(x.id) !== Number(run.id); }).slice(0, 8);
    var histHtml = histItems.length ? histItems.map(function (it) {
      return '<div class="cg-chain-node">' +
        '<div class="cg-chain-node-head"><strong style="font-size:11.5px">#' + it.id + ' ' + h(it.title) + '</strong><span class="chip">' + h(runStatusLabel(it.status)) + '</span></div>' +
        '<div class="cg-chain-node-meta">' + h((it.progress ? (it.progress.done + '/' + it.progress.total + ' 步') : '')) + ' · ' + h(it.updatedAtIso || '') + '</div>' +
        '<div class="cg-chain-node-actions"><button type="button" class="btn sm" data-chain-clone-run="' + it.id + '">' + h(t('复用', 'Reuse')) + '</button></div>' +
      '</div>';
    }).join('') : '<div class="dim" style="font-size:11.5px">' + h(t('暂无历史记录', 'No history yet')) + '</div>';

    host.innerHTML = '<div class="cg-chain-panel">' +
      '<div class="cg-chain-sec-head"><span>' + h(t('链路对话任务执行器', 'Conversational Chain Orchestrator')) + '</span><button type="button" class="btn sm primary" id="cg-chain-new-btn">' + h(t('+ 新建链路', '+ New Chain')) + '</button></div>' +
      activeHtml +
      '<div class="cg-chain-sec-head"><span>' + h(t('快捷场景模板', 'Quick Templates')) + '</span></div>' +
      '<div class="cg-chain-tpl-grid">' + tplsHtml + '</div>' +
      '<div class="cg-chain-sec-head"><span>' + h(t('历史执行记录', 'Recent Runs')) + '</span></div>' +
      histHtml +
    '</div>';
  }

  function openBuilderModal(presetTitle, presetSteps) {
    var root = document.getElementById('modal-root');
    if (!root) return;
    var steps = (presetSteps && presetSteps.length) ? JSON.parse(JSON.stringify(presetSteps)) : [
      { kind: 'shell_exec', title: t('执行命令', 'Run command'), config: { command: 'pytest -q', timeoutSec: 300, expectExitCode: 0, onFailure: 'ai_repair', maxRepairRounds: 2 } },
      { kind: 'ai_turn', title: t('AI 下一步', 'AI Next'), config: { prompt: t('请根据命令输出继续处理。', 'Continue based on command result.'), injectPrevContext: true } }
    ];
    var titleVal = presetTitle || t('自定义链路任务', 'Custom Chain');

    function draw() {
      var rows = steps.map(function (s, idx) {
        var cfg = s.config || {};
        var cfgBody = '';
        if (s.kind === 'ai_turn') {
          cfgBody = '<label class="cg-chain-field"><span>' + h(t('AI 指示 Prompt（支持 {{prev.summary}} / {{prev.tail}}）', 'AI Prompt')) + '</span><textarea data-b-idx="' + idx + '" data-b-k="prompt" rows="2">' + h(cfg.prompt || '') + '</textarea></label>';
        } else if (s.kind === 'shell_exec') {
          cfgBody = '<div class="cg-chain-field-row">' +
            '<label class="cg-chain-field"><span>' + h(t('命令', 'Command')) + '</span><input data-b-idx="' + idx + '" data-b-k="command" value="' + h(cfg.command || '') + '"></label>' +
            '<label class="cg-chain-field"><span>' + h(t('失败策略', 'On failure')) + '</span><select data-b-idx="' + idx + '" data-b-k="onFailure"><option value="stop"' + (cfg.onFailure === 'stop' ? ' selected' : '') + '>' + h(t('停止等待人工', 'Stop')) + '</option><option value="ai_repair"' + (cfg.onFailure === 'ai_repair' ? ' selected' : '') + '>' + h(t('自动 AI 修复重测', 'Auto AI repair')) + '</option><option value="continue"' + (cfg.onFailure === 'continue' ? ' selected' : '') + '>' + h(t('忽略继续', 'Continue')) + '</option></select></label>' +
          '</div>';
        } else if (s.kind === 'wait_project') {
          var projOpts = (st.projects || []).map(function (p) {
            return '<option value="' + h(p.key) + '"' + (cfg.projectKey === p.key ? ' selected' : '') + '>' + h(p.label || p.key) + '</option>';
          }).join('');
          cfgBody = '<div class="cg-chain-field-row">' +
            '<label class="cg-chain-field"><span>' + h(t('项目', 'Project')) + '</span><select data-b-idx="' + idx + '" data-b-k="projectKey"><option value="">' + h(t('当前绑定项目', 'Bound project')) + '</option>' + projOpts + '</select></label>' +
            '<label class="cg-chain-field"><span>' + h(t('动作', 'Action')) + '</span><select data-b-idx="' + idx + '" data-b-k="action"><option value="monitor"' + (cfg.action === 'monitor' ? ' selected' : '') + '>monitor</option><option value="start"' + (cfg.action === 'start' ? ' selected' : '') + '>start</option><option value="restart"' + (cfg.action === 'restart' ? ' selected' : '') + '>restart</option><option value="deploy"' + (cfg.action === 'deploy' ? ' selected' : '') + '>deploy</option></select></label>' +
          '</div>';
        } else if (s.kind === 'wait_http') {
          cfgBody = '<label class="cg-chain-field"><span>URL</span><input data-b-idx="' + idx + '" data-b-k="url" value="' + h(cfg.url || 'http://127.0.0.1:8080/api/health') + '"></label>';
        } else if (s.kind === 'wait_port') {
          cfgBody = '<div class="cg-chain-field-row"><label class="cg-chain-field"><span>Host</span><input data-b-idx="' + idx + '" data-b-k="host" value="' + h(cfg.host || '127.0.0.1') + '"></label><label class="cg-chain-field"><span>Port</span><input type="number" data-b-idx="' + idx + '" data-b-k="port" value="' + h(cfg.port || 8080) + '"></label></div>';
        } else if (s.kind === 'wait_file') {
          cfgBody = '<div class="cg-chain-field-row"><label class="cg-chain-field"><span>' + h(t('路径', 'Path')) + '</span><input data-b-idx="' + idx + '" data-b-k="path" value="' + h(cfg.path || '') + '"></label><label class="cg-chain-field"><span>' + h(t('正则', 'Regex')) + '</span><input data-b-idx="' + idx + '" data-b-k="pattern" value="' + h(cfg.pattern || '') + '"></label></div>';
        } else if (s.kind === 'wait_agent') {
          cfgBody = '<div class="cg-chain-field-row"><label class="cg-chain-field"><span>' + h(t('目标类型 (chat/collab/mesh/board_task)', 'Target type')) + '</span><input data-b-idx="' + idx + '" data-b-k="targetType" value="' + h(cfg.targetType || 'chat') + '"></label><label class="cg-chain-field"><span>' + h(t('目标 ID', 'Target ID')) + '</span><input data-b-idx="' + idx + '" data-b-k="targetId" value="' + h(cfg.targetId || cfg.chatId || cfg.roomId || '') + '"></label><label class="cg-chain-field"><span>joinMode</span><input data-b-idx="' + idx + '" data-b-k="joinMode" value="' + h(cfg.joinMode || 'all') + '"></label></div>';
        } else if (s.kind === 'dispatch_agent') {
          cfgBody = '<div class="cg-chain-field-row"><label class="cg-chain-field"><span>Harness</span><input data-b-idx="' + idx + '" data-b-k="harness" value="' + h(cfg.harness || 'codex') + '"></label><label class="cg-chain-field"><span>waitMode (all/any/none)</span><input data-b-idx="' + idx + '" data-b-k="waitMode" value="' + h(cfg.waitMode || 'all') + '"></label></div><label class="cg-chain-field"><span>' + h(t('子 Agent 任务指令', 'Worker spec')) + '</span><textarea data-b-idx="' + idx + '" data-b-k="spec" rows="2">' + h(cfg.spec || '') + '</textarea></label>';
        } else if (s.kind === 'wait_timer') {
          cfgBody = '<label class="cg-chain-field"><span>' + h(t('延迟秒数', 'Delay (sec)')) + '</span><input type="number" data-b-idx="' + idx + '" data-b-k="delaySec" value="' + h(cfg.delaySec || 10) + '"></label>';
        } else if (s.kind === 'human_gate') {
          cfgBody = '<label class="cg-chain-field"><span>' + h(t('审批提示词', 'Gate prompt')) + '</span><input data-b-idx="' + idx + '" data-b-k="prompt" value="' + h(cfg.prompt || '') + '"></label>';
        }
        return '<div class="cg-chain-builder-row">' +
          '<div style="display:flex;align-items:center;justify-content:space-between;gap:6px">' +
            '<strong style="font-size:12px">#' + (idx + 1) + '</strong>' +
            '<select data-b-kind="' + idx + '" style="flex:1">' +
              ['shell_exec', 'wait_project', 'wait_http', 'wait_port', 'wait_file', 'wait_agent', 'dispatch_agent', 'wait_timer', 'human_gate', 'ai_turn'].map(function (k) {
                return '<option value="' + k + '"' + (s.kind === k ? ' selected' : '') + '>' + h(kindLabel(k)) + '</option>';
              }).join('') +
            '</select>' +
            '<button type="button" class="btn sm" data-b-del="' + idx + '">×</button>' +
          '</div>' +
          cfgBody +
        '</div>';
      }).join('');

      root.innerHTML =
        '<div class="modal-card" id="cg-chain-builder-modal" style="width:min(740px,95vw);padding:18px;display:flex;flex-direction:column;gap:10px">' +
          '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px">' +
            '<strong>' + h(t('链路对话任务编排器', 'Conversational Chain Builder')) + '</strong>' +
            '<button type="button" class="btn sm" data-zoom-close="1">' + h(t('关闭', 'Close')) + '</button>' +
          '</div>' +
          '<label class="cg-chain-field"><span>' + h(t('链路名称', 'Chain title')) + '</span><input id="cg-b-title" value="' + h(titleVal) + '"></label>' +
          '<div class="cg-chain-var-chips">' +
            ['{{prev.summary}}', '{{prev.tail}}', '{{prev.exitCode}}', '{{prev.url}}', '{{prev.extra.dispatchIds}}'].map(function (v) {
              return '<button type="button" class="cg-chain-var-chip" data-b-var="' + h(v) + '">' + h(v) + '</button>';
            }).join('') +
          '</div>' +
          '<div class="cg-chain-builder-list">' + rows + '</div>' +
          '<div style="display:flex;justify-content:space-between;align-items:center;gap:8px">' +
            '<button type="button" class="btn sm" id="cg-b-add">' + h(t('+ 添加步骤', '+ Add Step')) + '</button>' +
            '<button type="button" class="btn sm primary" id="cg-b-launch">' + h(t('创建并启动链路', 'Create & Run Chain')) + '</button>' +
          '</div>' +
        '</div>';
      root.classList.add('open');

      root.querySelectorAll('[data-b-idx]').forEach(function (el) {
        el.addEventListener('input', function () {
          var i = Number(el.getAttribute('data-b-idx'));
          var k = el.getAttribute('data-b-k');
          steps[i].config = steps[i].config || {};
          steps[i].config[k] = (el.type === 'number') ? Number(el.value || 0) : el.value;
          st.lastFocusedInput = el;
        });
        el.addEventListener('focus', function () { st.lastFocusedInput = el; });
      });
      root.querySelectorAll('[data-b-kind]').forEach(function (el) {
        el.addEventListener('change', function () {
          var i = Number(el.getAttribute('data-b-kind'));
          steps[i].kind = el.value;
          steps[i].title = kindLabel(el.value);
          draw();
        });
      });
      root.querySelectorAll('[data-b-del]').forEach(function (el) {
        el.addEventListener('click', function () {
          if (steps.length <= 1) return;
          steps.splice(Number(el.getAttribute('data-b-del')), 1);
          draw();
        });
      });
      root.querySelectorAll('[data-b-var]').forEach(function (el) {
        el.addEventListener('click', function () {
          var tok = el.getAttribute('data-b-var');
          var target = st.lastFocusedInput;
          if (target && root.contains(target)) {
            target.value = (target.value || '') + tok;
            target.dispatchEvent(new Event('input'));
          }
        });
      });
      var titleEl = document.getElementById('cg-b-title');
      if (titleEl) titleEl.addEventListener('input', function () { titleVal = titleEl.value; });
      var addBtn = document.getElementById('cg-b-add');
      if (addBtn) addBtn.addEventListener('click', function () {
        steps.push({ kind: 'ai_turn', title: kindLabel('ai_turn'), config: { prompt: '', injectPrevContext: true } });
        draw();
      });
      var launchBtn = document.getElementById('cg-b-launch');
      if (launchBtn) launchBtn.addEventListener('click', function () {
        var cid = Number((typeof cgState !== 'undefined' && cgState && cgState.chatId) || st.chatId || 0);
        postChain('create', {
          chatId: cid,
          harness: (typeof cgState !== 'undefined' && cgState && cgState.harness) || '',
          cwd: (typeof cgState !== 'undefined' && cgState && cgState.cwd) || '',
          projectKey: (typeof cgState !== 'undefined' && cgState && cgState.projectKey) || '',
          model: (typeof cgState !== 'undefined' && cgState && cgState.model) || '',
          title: titleVal,
          steps: steps,
          autoStart: true
        }).then(function (created) {
          if (created) {
            root.classList.remove('open');
            root.innerHTML = '';
            if (created.chatId && Number(created.chatId) !== Number(st.chatId || 0) && typeof cgSelectSession === 'function') {
              cgSelectSession(created.chatId);
            }
          }
        });
      });
    }
    draw();
  }

  function openEditStepModal(step) {
    var root = document.getElementById('modal-root');
    if (!root || !st.activeChain) return;
    var cfg = Object.assign({}, step.config || {});
    var key = step.kind === 'ai_turn' ? 'prompt' : (step.kind === 'shell_exec' ? 'command' : (step.kind === 'wait_http' ? 'url' : 'prompt'));
    root.innerHTML =
      '<div class="modal-card" style="width:min(520px,94vw);padding:16px;display:flex;flex-direction:column;gap:10px">' +
        '<strong>' + h(t('编辑步骤', 'Edit Step')) + ': ' + h(step.title || kindLabel(step.kind)) + '</strong>' +
        '<label class="cg-chain-field"><span>' + h(t('步骤名称', 'Title')) + '</span><input id="cg-es-title" value="' + h(step.title || '') + '"></label>' +
        '<label class="cg-chain-field"><span>' + h(key) + '</span><textarea id="cg-es-val" rows="3">' + h(cfg[key] || '') + '</textarea></label>' +
        '<div style="display:flex;justify-content:flex-end;gap:6px">' +
          '<button type="button" class="btn sm" data-zoom-close="1">' + h(t('取消', 'Cancel')) + '</button>' +
          '<button type="button" class="btn sm primary" id="cg-es-save">' + h(t('保存', 'Save')) + '</button>' +
        '</div>' +
      '</div>';
    root.classList.add('open');
    document.getElementById('cg-es-save').onclick = function () {
      cfg[key] = document.getElementById('cg-es-val').value;
      postChain('step/update', {
        runId: st.activeChain.id,
        stepId: step.id,
        patch: { title: document.getElementById('cg-es-title').value, config: cfg }
      }).then(function (ok) {
        if (ok) { root.classList.remove('open'); root.innerHTML = ''; }
      });
    };
  }

  document.addEventListener('click', function (ev) {
    var el = ev.target && ev.target.closest ? ev.target : null;
    if (!el) return;

    if (el.closest('#cg-chain-quick-btn')) {
      st.quickOpen = !st.quickOpen;
      Promise.all([ensureTemplates(false), ensureTargets(false)]).then(renderQuickPopover);
      return;
    }
    if (el.closest('#cg-cq-close')) {
      st.quickOpen = false;
      renderQuickPopover();
      return;
    }
    if (el.closest('#cg-cq-open-builder')) {
      st.quickOpen = false;
      renderQuickPopover();
      openBuilderModal();
      return;
    }
    if (el.closest('#cg-cq-go')) {
      var k = st.quickKind || 'shell_exec';
      var promptVal = (document.getElementById('cg-cq-prompt') || {}).value || '';
      var repairOn = !!((document.getElementById('cg-cq-repair') || {}).checked);
      var cfg = { onFailure: repairOn ? 'ai_repair' : 'stop', maxRepairRounds: 2 };
      if (k === 'shell_exec') cfg.command = (document.getElementById('cg-cq-cmd') || {}).value || '';
      else if (k === 'wait_project') {
        cfg.projectKey = (document.getElementById('cg-cq-proj') || {}).value || '';
        cfg.action = (document.getElementById('cg-cq-pact') || {}).value || 'monitor';
      } else if (k === 'wait_http') cfg.url = (document.getElementById('cg-cq-url') || {}).value || '';
      else if (k === 'wait_port') {
        cfg.host = (document.getElementById('cg-cq-host') || {}).value || '127.0.0.1';
        cfg.port = Number((document.getElementById('cg-cq-port') || {}).value || 8080);
      } else if (k === 'wait_file') {
        cfg.path = (document.getElementById('cg-cq-fpath') || {}).value || '';
        var pat = (document.getElementById('cg-cq-fpat') || {}).value || '';
        cfg.mode = pat ? 'regex' : 'exists';
        cfg.pattern = pat;
      } else if (k === 'wait_agent') {
        var ttype = (document.getElementById('cg-cq-ttype') || {}).value || 'chat';
        var tidRaw = ((document.getElementById('cg-cq-tid') || {}).value || '').trim() || ((document.getElementById('cg-cq-tpick') || {}).value || '').trim();
        cfg.targetType = ttype;
        cfg.joinMode = (document.getElementById('cg-cq-jmode') || {}).value || 'all';
        if (tidRaw.indexOf(',') >= 0) {
          cfg.targets = tidRaw.split(',').map(function (s) { return { type: ttype, id: s.trim() }; }).filter(function (x) { return x.id; });
        } else {
          cfg.targetId = tidRaw;
        }
      } else if (k === 'dispatch_agent') {
        cfg.harness = (document.getElementById('cg-cq-dharness') || {}).value || 'codex';
        cfg.waitMode = (document.getElementById('cg-cq-dmode') || {}).value || 'all';
        cfg.spec = (document.getElementById('cg-cq-dspec') || {}).value || '';
      } else if (k === 'wait_timer') cfg.delaySec = Number((document.getElementById('cg-cq-delay') || {}).value || 10);

      var cid = Number((typeof cgState !== 'undefined' && cgState && cgState.chatId) || st.chatId || 0);
      postChain('quick', {
        chatId: cid,
        harness: (typeof cgState !== 'undefined' && cgState && cgState.harness) || '',
        cwd: (typeof cgState !== 'undefined' && cgState && cgState.cwd) || '',
        projectKey: (typeof cgState !== 'undefined' && cgState && cgState.projectKey) || '',
        model: (typeof cgState !== 'undefined' && cgState && cgState.model) || '',
        waitStep: { kind: k, title: kindLabel(k), config: cfg },
        nextPrompt: promptVal
      }).then(function (created) {
        if (created) {
          st.quickOpen = false;
          renderQuickPopover();
          var inp = document.getElementById('cg-input');
          if (inp && inp.value.trim() === promptVal.trim()) inp.value = '';
          if (created.chatId && Number(created.chatId) !== Number(st.chatId || 0) && typeof cgSelectSession === 'function') {
            cgSelectSession(created.chatId);
          }
        }
      });
      return;
    }

    var actBtn = el.closest('[data-chain-act]');
    if (actBtn && st.activeChain) {
      var act = actBtn.getAttribute('data-chain-act');
      var rid = st.activeChain.id;
      if (act === 'toggle-tail') { st.tailExpanded = !st.tailExpanded; renderLiveBar(); }
      else if (act === 'open-tab') {
        if (typeof cgState !== 'undefined') {
          cgState.rightTab = 'chain';
          cgState.rightCollapsed = false;
          var rootEl = document.getElementById('chat-workspace-root');
          if (rootEl) rootEl.classList.remove('right-collapsed');
          if (typeof cgRenderRightTabs === 'function') cgRenderRightTabs();
        }
      } else if (act === 'skip') postChain('skip', { runId: rid });
      else if (act === 'pause') postChain('pause', { runId: rid });
      else if (act === 'resume') postChain('resume', { runId: rid });
      else if (act === 'retry') postChain('retry', { runId: rid });
      else if (act === 'cancel') postChain('cancel', { runId: rid });
      else if (act === 'gate-approve') {
        var ov = (document.getElementById('cg-chain-gate-override') || {}).value || '';
        postChain('approve', { runId: rid, decision: 'approve', overrideNextPrompt: ov });
      } else if (act === 'gate-reject') {
        postChain('approve', { runId: rid, decision: 'reject' });
      } else if (act === 'append-step') {
        postChain('step/add', { runId: rid, step: { kind: 'ai_turn', title: t('追加 AI 指示', 'Follow-up AI'), config: { prompt: t('请继续处理。', 'Please continue.'), injectPrevContext: true } } });
      }
      return;
    }

    if (el.closest('#cg-chain-new-btn')) { ensureTemplates(false).then(function () { openBuilderModal(); }); return; }
    var tplBtn = el.closest('[data-chain-tpl]');
    if (tplBtn) {
      var tid = tplBtn.getAttribute('data-chain-tpl');
      var tpl = (st.templates || []).find(function (x) { return x.id === tid; });
      if (tpl) openBuilderModal(t(tpl.title, tpl.titleEn || tpl.title), tpl.steps);
      return;
    }
    var editStepBtn = el.closest('[data-chain-edit-step]');
    if (editStepBtn && st.activeChain) {
      var esid = Number(editStepBtn.getAttribute('data-chain-edit-step'));
      var foundStep = (st.activeChain.steps || []).find(function (s) { return Number(s.id) === esid; });
      if (foundStep) openEditStepModal(foundStep);
      return;
    }
    var delStepBtn = el.closest('[data-chain-del-step]');
    if (delStepBtn && st.activeChain) {
      postChain('step/delete', { runId: st.activeChain.id, stepId: Number(delStepBtn.getAttribute('data-chain-del-step')) });
      return;
    }
    var moveStepBtn = el.closest('[data-chain-move-step]');
    if (moveStepBtn && st.activeChain) {
      var parts = String(moveStepBtn.getAttribute('data-chain-move-step') || '').split(':');
      var mSid = Number(parts[0] || 0);
      var mDir = parts[1] || 'up';
      var pendingIds = (st.activeChain.steps || []).filter(function (s) { return s.status === 'pending'; }).map(function (s) { return Number(s.id); });
      var pos = pendingIds.indexOf(mSid);
      var swapPos = mDir === 'up' ? (pos - 1) : (pos + 1);
      if (pos >= 0 && swapPos >= 0 && swapPos < pendingIds.length) {
        var tmp = pendingIds[pos];
        pendingIds[pos] = pendingIds[swapPos];
        pendingIds[swapPos] = tmp;
        postChain('step/reorder', { runId: st.activeChain.id, orderedStepIds: pendingIds });
      }
      return;
    }
    var cloneBtn = el.closest('[data-chain-clone-run]');
    if (cloneBtn) {
      var crid = Number(cloneBtn.getAttribute('data-chain-clone-run') || 0);
      var hRun = (st.history || []).find(function (x) { return Number(x.id) === crid; });
      if (hRun) {
        var clonedSteps = (hRun.steps || []).map(function (s) {
          return { kind: s.kind, title: s.title, stepKey: s.stepKey, config: Object.assign({}, s.config || {}) };
        });
        openBuilderModal(hRun.title || '', clonedSteps);
      }
    }
  });

  document.addEventListener('change', function (ev) {
    if (ev.target && ev.target.id === 'cg-cq-kind') {
      st.quickKind = ev.target.value;
      renderQuickPopover();
    } else if (ev.target && ev.target.id === 'cg-cq-ttype') {
      st.quickTargetType = ev.target.value;
      renderQuickPopover();
    } else if (ev.target && ev.target.id === 'cg-cq-tpick') {
      var tidEl = document.getElementById('cg-cq-tid');
      if (tidEl && ev.target.value) tidEl.value = ev.target.value;
    }
  });

  window.cgChainMgr = {
    mount: function () {
      var tabGroup = document.querySelector('#cg-workspace .cg-rtab-group');
      if (tabGroup && !tabGroup.querySelector('[data-cg-rtab="chain"]')) {
        var tabBtn = document.createElement('button');
        tabBtn.type = 'button';
        tabBtn.className = 'cg-rtab';
        tabBtn.setAttribute('data-cg-rtab', 'chain');
        tabBtn.innerHTML = h(t('任务链路', 'Chain')) + '<span class="cg-chain-tab-badge" id="cg-chain-tab-badge" hidden></span>';
        tabGroup.appendChild(tabBtn);
      }
      var rightPane = document.querySelector('#cg-workspace .cg-right-pane');
      if (rightPane && !document.getElementById('cg-rpanel-chain')) {
        var rpanel = document.createElement('div');
        rpanel.className = 'cg-rpanel';
        rpanel.id = 'cg-rpanel-chain';
        rightPane.appendChild(rpanel);
      }
      var mainPane = document.querySelector('#cg-workspace .cg-main');
      var compWrap = document.querySelector('#cg-workspace .cg-composer-wrap');
      if (mainPane && compWrap && !document.getElementById('cg-chain-live-bar')) {
        var bar = document.createElement('div');
        bar.id = 'cg-chain-live-bar';
        bar.className = 'cg-chain-live-bar';
        bar.hidden = true;
        mainPane.insertBefore(bar, compWrap);
      }
      var controls = document.querySelector('#cg-workspace .cg-controls');
      if (controls && !document.getElementById('cg-chain-quick-btn')) {
        var wrap = document.createElement('div');
        wrap.className = 'cg-chain-quick-wrap';
        wrap.innerHTML =
          '<button type="button" class="btn sm cg-chain-quick-btn" id="cg-chain-quick-btn" title="' + h(t('等待命令/项目启动/探活完成后自动发送下一步 AI 指示', 'Wait for command/project/probe then auto-send to AI')) + '">' +
            '<svg viewBox="0 0 16 16" width="13" height="13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="6"/><path d="M8 4.8V8l2.2 1.4"/></svg>' +
            '<span>' + h(t('等完再发', 'Wait & Send')) + '</span>' +
          '</button>' +
          '<div class="cg-chain-quick-pop" id="cg-chain-quick-pop" hidden></div>';
        controls.appendChild(wrap);
      }
      ensureTemplates(false).then(renderPanel);
    },
    syncFromChat: function (chat) {
      var cid = Number((chat && chat.id) || 0);
      var changed = cid !== Number(st.chatId || 0);
      st.chatId = cid;
      if (chat && 'activeChain' in chat) {
        st.activeChain = chat.activeChain || null;
        renderLiveBar();
        syncTickTimer();
      }
      if (changed) {
        refreshChatChains(cid);
      }
    },
    renderPanel: function () {
      ensureTemplates(false).then(function () {
        if (!st.history.length && st.chatId) return refreshChatChains(st.chatId);
        renderPanel();
      });
    },
    onDelta: function (ev) {
      if (ev && ev.chain) {
        applyChainUpdate(ev.chain);
      }
    }
  };
})();
