(function() {
  var STORAGE_KEY = 'allharness.cockpit.guide.v2';
  var obState = { active: false, view: 'tasks', step: 0, timer: 0, autoTimer: 0 };

  function obIsZh() {
    return (document.documentElement.lang || '').toLowerCase().startsWith('zh');
  }

  function loadGuidePrefs() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      if (raw) {
        var parsed = JSON.parse(raw);
        if (parsed && typeof parsed === 'object') {
          return {
            dismissedAll: !!parsed.dismissedAll,
            seen: (parsed.seen && typeof parsed.seen === 'object') ? parsed.seen : {}
          };
        }
      }
    } catch (e) {}
    return { dismissedAll: false, seen: {} };
  }

  function saveGuidePrefs(prefs) {
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(prefs)); } catch (e) {}
  }

  function markViewSeen(view) {
    if (!view) return;
    var prefs = loadGuidePrefs();
    prefs.seen[view] = true;
    saveGuidePrefs(prefs);
  }

  function markAllDismissed() {
    var prefs = loadGuidePrefs();
    prefs.dismissedAll = true;
    saveGuidePrefs(prefs);
  }

  function getActiveView() {
    var activeSection = document.querySelector('.view.active');
    if (activeSection && activeSection.id && activeSection.id.indexOf('view-') === 0) {
      return activeSection.id.slice(5);
    }
    var activeNav = document.querySelector('.nav-item.active[data-view]');
    if (activeNav) return activeNav.getAttribute('data-view') || 'tasks';
    return 'tasks';
  }

  function hasOpenModal() {
    return !!document.querySelector('.drawer-backdrop.open, .ui-modal-backdrop.open');
  }

  function getTours() {
    var zh = obIsZh();
    return {
      tasks: {
        label: zh ? '任务控制台' : 'Task Control',
        steps: [
          {
            id: 'tasks-queue',
            selector: '#view-tasks .filterbar',
            fallbackSelector: '#task-list',
            title: zh ? '浏览与筛选实时任务' : 'Browse & Filter Live Tasks',
            body: zh
              ? '这里汇总所有 AI 客户端正在执行的任务与文件作用域。可按 Harness、项目、状态或关键词快速检索，避免多 Agent 重复改同一文件。'
              : 'View all active tasks and file scopes across AI clients. Filter by harness, project, status, or keyword to prevent parallel edits from colliding.',
            hint: zh ? '提示：点击任意任务行即可在右侧工作台查看详情。' : 'Tip: Click any task row to inspect it in the right-hand Workbench.'
          },
          {
            id: 'tasks-claim',
            selector: '#open-claim',
            title: zh ? '新建任务与声明作用域' : 'Claim a Task & File Scope',
            body: zh
              ? '动手改代码前点击「新建任务」，填写任务标题与负责的文件/目录范围。网关会将其写入 SQLite 索引并向其他客户端广播占用状态。'
              : 'Before editing code, click "New task" to declare your title and file/directory scope. AllHarness indexes it in SQLite and broadcasts ownership.',
            hint: zh ? '提示：也可由 Agent 通过 allharness CLI / MCP 自动认领。' : 'Tip: Agents can also claim tasks automatically via allharness CLI or MCP.'
          },
          {
            id: 'tasks-workbench',
            selector: '#workbench-card',
            fallbackSelector: '#pin-bar',
            title: zh ? '右侧工作台与一键置顶' : 'Workbench & Quick Pinning',
            body: zh
              ? '选中任务后，可在此直接切换执行 Harness、派发异步运行、查看实时日志，或将常用任务置顶到顶部栏实现一键切换。'
              : 'Once a task is selected, switch its target Harness, dispatch async runs, watch live logs, or pin it to the top bar for one-click switching.',
            hint: ''
          }
        ]
      },
      chat: {
        label: zh ? 'AI 对话交接' : 'AI Chat Handoff',
        steps: [
          {
            id: 'chat-target',
            selector: '#cg-harness-picker',
            fallbackSelector: '.cg-head-left',
            title: zh ? '选择目标 CLI 与模型参数' : 'Pick Destination CLI & Model',
            body: zh
              ? '先在左上角选择要接手工作的本地 CLI（如 Codex、Claude Code、Gemini 等），并在下方输入栏调整模型、权限模式或工作目录。'
              : 'Choose which local AI CLI (Codex, Claude Code, Gemini, etc.) takes over, then tune its model, sandbox permission, or worktree below.',
            hint: zh ? '提示：点击「重连」可一键恢复超时断联的 CLI 会话。' : 'Tip: Use "Reconnect" anytime to recover a timed-out CLI session.'
          },
          {
            id: 'chat-compose',
            selector: '#cg-input',
            fallbackSelector: '.cg-composer',
            title: zh ? '输入交接意图并实时对话' : 'Send Handoff Prompt & Run Live',
            body: zh
              ? '输入交接说明或追问，按 Enter 直接发送给真实 CLI 执行。支持消息编辑回退重发、中途停止，以及自动上下文交接。'
              : 'Describe your handoff intent and press Enter to execute directly in the live CLI. Supports message rollback/resend and mid-run cancellation.',
            hint: zh ? '提示：Shift+Enter 换行；需要免确认放行可点击下方 Bypass 开关。' : 'Tip: Shift+Enter adds a newline; toggle Bypass below for auto-approval.'
          },
          {
            id: 'chat-pool',
            selector: '.cg-rtabs',
            fallbackSelector: '#cg-toggle-right',
            title: zh ? '右侧交接池与上下文压缩' : 'Right Handoff Pool & Compression',
            body: zh
              ? '右侧面板汇聚了「客户端会话池」「上下文审计」「上下文压缩」与「变更 Diff」，可把别的 CLI 历史会话直接拖/引过来接力。'
              : 'Use the right panel for "Sessions", "Context", "Compress", and "Diff" to pull in prior CLI sessions or compress long context before handoff.',
            hint: zh ? '提示：如果右侧面板已收起，点击右上角面板按钮即可展开。' : 'Tip: If collapsed, click the right-panel toggle button in the chat header.'
          }
        ]
      },
      projects: {
        label: zh ? '项目与规则' : 'Projects & Rules',
        steps: [
          {
            id: 'projects-registry',
            selector: '#hub-projects',
            fallbackSelector: '#hub-import',
            title: zh ? '选择或导入本地项目' : 'Select or Import a Project',
            body: zh
              ? '在项目注册表中选中目标项目，或输入/浏览目录导入新仓库。所有任务、对话与知识库均按项目隔离并持久化至 SQLite。'
              : 'Select a registered project or browse/import a local repository folder. Tasks, chats, and knowledge are indexed per project in SQLite.',
            hint: zh ? '提示：点击任意项目行即可切换当前规则注入目标。' : 'Tip: Click any project row to target it for rule injection.'
          },
          {
            id: 'projects-inject',
            selector: '#hub-inject',
            fallbackSelector: '#hub-clients',
            title: zh ? '一键植入网关协作规范' : 'Inject Managed Gateway Rules',
            body: zh
              ? '勾选需要接入的客户端（Codex / Claude Code / Gemini / Cursor 等）并点击「植入 / 更新规则」，让所有 Agent 自动遵守文件认领规范。'
              : 'Check the AI clients you use and click "Inject / update rules" so every agent automatically reads gateway rules and registers scopes.',
            hint: zh ? '提示：规则以受管区块写入 AGENTS.md / CLAUDE.md 等文件，安全可重入。' : 'Tip: Rules are written as idempotent managed blocks in AGENTS.md / CLAUDE.md.'
          },
          {
            id: 'projects-tabs',
            selector: '.subnav[data-subnav="projects"]',
            title: zh ? '跨客户端 Skills 与 MCP 知识库' : 'Shared Skills & MCP Knowledge',
            body: zh
              ? '切换上方标签页，可把本机发现的 SKILL.md 共享给所有客户端调用，或记录并共享 MCP 报错的排查方案。'
              : 'Switch tabs above to share local SKILL.md files across all clients or log and share MCP server error workarounds.',
            hint: ''
          }
        ]
      },
      harnesses: {
        label: zh ? '客户端矩阵' : 'Harnesses',
        steps: [
          {
            id: 'harnesses-probe',
            selector: '#btn-probe-harnesses',
            fallbackSelector: '#harness-catalog',
            title: zh ? '探测、安装与接入本地 CLI' : 'Probe, Install & Configure CLIs',
            body: zh
              ? '点击「探测本地 CLI」自动扫描本机已安装的 AI 客户端与登录状态，也可在卡片中一键安装、登录或通过「手动导入 CLI」接入自定义工具。'
              : 'Click "Probe local CLIs" to scan installed AI clients and auth status, install missing tools, or add a custom CLI manually.',
            hint: zh ? '提示：点击任意客户端卡片可配置默认模型与启动参数。' : 'Tip: Select any client card to set its default model and launch options.'
          },
          {
            id: 'harnesses-runs',
            selector: '.subnav[data-subnav="harnesses"]',
            title: zh ? '查看执行记录与客户端目录' : 'Execution Runs & Client Directory',
            body: zh
              ? '切换到「执行记录与客户端目录」，可回溯历史异步执行结果、查看日志，或直接拉起本机终端与 IDE。'
              : 'Switch to "Execution Runs & Client Directory" to inspect past async runs, view logs, or open a host terminal/IDE.',
            hint: ''
          }
        ]
      },
      topology: {
        label: zh ? '协作拓扑' : 'Topology',
        steps: [
          {
            id: 'topology-mesh',
            selector: '#topology',
            fallbackSelector: '#view-topology .card',
            title: zh ? '实时协作拓扑图' : 'Live Collaboration Mesh',
            body: zh
              ? '直观查看当前在线的 Agent、各自占用的模块/文件范围，以及潜在的文件路径重叠冲突。'
              : 'Visualize active agents, their claimed file/module scopes, and any overlapping path conflicts in real time.',
            hint: ''
          },
          {
            id: 'topology-tabs',
            selector: '.subnav[data-subnav="topology"]',
            title: zh ? '锁队列、写热度与命名空间' : 'Lock Queue, Write Heat & Namespaces',
            body: zh
              ? '通过顶部子标签查看独占锁排队情况、高频修改模块热度，以及跨项目命名空间分布。'
              : 'Use the sub-tabs above to inspect exclusive lock queues, module write heatmaps, and project namespaces.',
            hint: ''
          }
        ]
      },
      overview: {
        label: zh ? '运行总览' : 'Overview',
        steps: [
          {
            id: 'overview-kpi',
            selector: '#view-overview .kpi-grid',
            title: zh ? '全局运行指标一览' : 'Live Control-Plane KPIs',
            body: zh
              ? '快速掌握当前活跃任务数、在线客户端、独占锁数量以及文件重叠告警，第一时间发现并发冲突。'
              : 'Monitor active tasks, online clients, exclusive locks, and overlap alerts at a glance to spot concurrency conflicts early.',
            hint: ''
          },
          {
            id: 'overview-tabs',
            selector: '.subnav[data-subnav="overview"]',
            title: zh ? '接管过期任务与实时事件流' : 'Takeover Ready & Event Stream',
            body: zh
              ? '切换至「待接管与最近完成」可一键接手离线/过期的任务；「实时事件流」记录网关内所有认领、加锁与交接动作。'
              : 'Switch to "Takeover Ready" to pick up expired/abandoned tasks, or watch "Event Stream" for every claim, lock, and handoff event.',
            hint: ''
          }
        ]
      },
      ops: {
        label: zh ? '运维与发布' : 'Ops',
        steps: [
          {
            id: 'ops-pipeline',
            selector: '#deploy-panel',
            fallbackSelector: '#storage-panel',
            title: zh ? '发布队列与存储权限状态' : 'Deploy Pipeline & Storage State',
            body: zh
              ? '查看串行发布队列（guide → request → verify）的当前状态、SQLite WAL 存储健康度，以及操作员权限矩阵。'
              : 'Check the serialized deploy queue (guide → request → verify), SQLite WAL storage health, and operator permission matrix.',
            hint: ''
          },
          {
            id: 'ops-tabs',
            selector: '.subnav[data-subnav="ops"]',
            title: zh ? '主站适配器与实时操作日志' : 'Adapters & Live Operation Log',
            body: zh
              ? '可在上方标签页查看可选主站适配器状态，或追踪当前浏览器会话的实时操作日志。'
              : 'Switch tabs above to inspect optional main-site adapters or tail the live browser session operation log.',
            hint: ''
          }
        ]
      },
      settings: {
        label: zh ? '网关设置' : 'Gateway Settings',
        steps: [
          {
            id: 'settings-deck',
            selector: '.gws-deck',
            fallbackSelector: '#gw-settings-root',
            title: zh ? '网关控制面态势与即时秒搜' : 'Control Plane Posture & Instant Search',
            body: zh
              ? '顶部态势舱汇集 API 模型池、压缩路由、CLI 就绪度、渲染性能与安全状态；右上角搜索框可跨全部分栏秒搜任意设置项与模型。'
              : 'Monitor API models, compression routing, local CLIs, runtime performance, and security posture at a glance, or filter across all sections instantly.',
            hint: ''
          },
          {
            id: 'settings-nav',
            selector: '.gws-nav-bar',
            fallbackSelector: '#gw-settings-root .subnav',
            title: zh ? '四大设置工作区与 JSON 备份' : 'Four Workspaces & JSON Backup',
            body: zh
              ? '按职责划分为「大模型 API」「压缩与交接引擎」「工作台与性能」「访问安全与系统」，顶栏支持一键导出/导入设置备份文件。'
              : 'Switch across Model APIs, Compression Engine, Workbench & Runtime, and Security & System, with one-click JSON backup export and validated import.',
            hint: ''
          },
          {
            id: 'settings-pane',
            selector: '.gws-pane',
            fallbackSelector: '#gw-settings-root .card',
            title: zh ? '主从模型工作台与即时偏好生效' : 'Master-Detail Studio & Instant Preferences',
            body: zh
              ? '模型列表支持单卡内联流式测速与防误删确认；主题、双语模式、Full/Balanced/Eco 性能档位与轮询频率修改后即刻全局生效。'
              : 'Run per-card streaming latency probes with safe delete guards; theme, bilingual mode, Full/Balanced/Eco performance tiers, and poll cadence apply live.',
            hint: ''
          }
        ]
      }
    };
  }

  function getTour(view) {
    var tours = getTours();
    return tours[view] || null;
  }

  function ensureOverlay() {
    var el = document.getElementById('ob-overlay');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'ob-overlay';
    el.className = 'ob-overlay';
    el.innerHTML =
      '<div class="ob-spotlight" id="ob-spotlight"></div>' +
      '<div class="ob-card" id="ob-card" role="dialog" aria-modal="true" aria-labelledby="ob-title" aria-describedby="ob-body">' +
        '<div class="ob-head">' +
          '<div class="ob-head-left">' +
            '<span class="ob-page-tag" id="ob-page-tag"></span>' +
            '<span class="ob-step" id="ob-step">1 / 1</span>' +
          '</div>' +
          '<button type="button" class="btn sm" id="ob-skip"></button>' +
        '</div>' +
        '<div class="ob-title" id="ob-title"></div>' +
        '<div class="ob-body" id="ob-body"></div>' +
        '<div class="ob-hint dim" id="ob-hint"></div>' +
        '<div class="ob-foot">' +
          '<div class="ob-foot-left">' +
            '<div class="ob-dots" id="ob-dots" role="tablist"></div>' +
            '<button type="button" class="ob-dismiss-all" id="ob-dismiss-all"></button>' +
          '</div>' +
          '<div class="ob-foot-right">' +
            '<button type="button" class="btn sm" id="ob-prev"></button>' +
            '<button type="button" class="btn sm primary" id="ob-next"></button>' +
          '</div>' +
        '</div>' +
      '</div>';
    document.body.appendChild(el);

    document.getElementById('ob-skip').addEventListener('click', function() { finishOnboarding(true); });
    document.getElementById('ob-dismiss-all').addEventListener('click', function() {
      markAllDismissed();
      finishOnboarding(true);
    });
    document.getElementById('ob-prev').addEventListener('click', function() {
      if (obState.step > 0) showStep(obState.step - 1);
    });
    document.getElementById('ob-next').addEventListener('click', function() {
      var tour = getTour(obState.view);
      var steps = tour ? tour.steps : [];
      if (obState.step + 1 >= steps.length) finishOnboarding(true);
      else showStep(obState.step + 1);
    });
    document.getElementById('ob-dots').addEventListener('click', function(ev) {
      var dot = ev.target && ev.target.closest ? ev.target.closest('[data-ob-dot]') : null;
      if (!dot) return;
      var idx = parseInt(dot.getAttribute('data-ob-dot'), 10);
      if (!isNaN(idx)) showStep(idx);
    });
    return el;
  }

  function isElementVisible(el) {
    if (!el || !el.getBoundingClientRect) return false;
    var r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }

  function findTarget(step) {
    if (!step) return null;
    var el = step.selector ? document.querySelector(step.selector) : null;
    if (isElementVisible(el)) return el;
    if (step.fallbackSelector) {
      var fb = document.querySelector(step.fallbackSelector);
      if (isElementVisible(fb)) return fb;
    }
    return null;
  }

  function positionStep() {
    if (!obState.active) return;
    var tour = getTour(obState.view);
    var step = tour && tour.steps[obState.step];
    if (!step) return;
    var spot = document.getElementById('ob-spotlight');
    var card = document.getElementById('ob-card');
    if (!spot || !card) return;

    var target = findTarget(step);
    var vw = window.innerWidth || 1280;
    var vh = window.innerHeight || 800;

    if (target) {
      var r = target.getBoundingClientRect();
      if (r.top < 12 || r.bottom > vh - 12) {
        try { target.scrollIntoView({ behavior: 'smooth', block: 'nearest', inline: 'nearest' }); } catch (e) {}
        r = target.getBoundingClientRect();
      }
      if (r.width > 0 && r.height > 0) {
        var pad = 8;
        var sx = Math.max(4, r.left - pad);
        var sy = Math.max(4, r.top - pad);
        var sw = Math.min(vw - sx - 4, r.width + pad * 2);
        var sh = Math.min(vh - sy - 4, r.height + pad * 2);
        spot.style.display = 'block';
        spot.style.left = sx + 'px';
        spot.style.top = sy + 'px';
        spot.style.width = sw + 'px';
        spot.style.height = sh + 'px';

        var cw = Math.min(400, vw - 24);
        card.style.width = cw + 'px';
        var ch = card.offsetHeight || 230;
        var left = sx;
        var top = sy + sh + 14;
        if (sx + sw + cw + 20 < vw) {
          left = sx + sw + 16;
          top = Math.max(16, Math.min(vh - ch - 16, sy));
        } else if (sx - cw - 20 > 12) {
          left = sx - cw - 16;
          top = Math.max(16, Math.min(vh - ch - 16, sy));
        } else if (top + ch + 16 > vh) {
          top = Math.max(16, sy - ch - 14);
        }
        left = Math.max(12, Math.min(vw - cw - 12, left));
        top = Math.max(12, Math.min(vh - ch - 12, top));
        card.style.left = left + 'px';
        card.style.top = top + 'px';
        return;
      }
    }

    spot.style.display = 'none';
    var cw2 = Math.min(410, vw - 24);
    card.style.width = cw2 + 'px';
    card.style.left = Math.max(12, Math.round((vw - cw2) / 2)) + 'px';
    card.style.top = Math.max(24, Math.round((vh - (card.offsetHeight || 230)) / 2)) + 'px';
  }

  function showStep(idx) {
    var tour = getTour(obState.view);
    if (!tour || !tour.steps.length) {
      finishOnboarding(false);
      return;
    }
    var steps = tour.steps;
    obState.step = Math.max(0, Math.min(steps.length - 1, idx));
    var step = steps[obState.step];
    var zh = obIsZh();
    ensureOverlay();
    if (typeof step.onEnter === 'function') step.onEnter();

    document.getElementById('ob-page-tag').textContent = tour.label;
    document.getElementById('ob-step').textContent = (obState.step + 1) + ' / ' + steps.length;
    document.getElementById('ob-title').textContent = step.title;
    document.getElementById('ob-body').textContent = step.body;
    var hintEl = document.getElementById('ob-hint');
    hintEl.textContent = step.hint || '';
    hintEl.style.display = step.hint ? 'block' : 'none';

    var dotsHtml = '';
    for (var i = 0; i < steps.length; i++) {
      dotsHtml += '<button type="button" class="ob-dot' + (i === obState.step ? ' active' : '') + '" data-ob-dot="' + i + '" aria-label="Step ' + (i + 1) + '"></button>';
    }
    document.getElementById('ob-dots').innerHTML = dotsHtml;

    document.getElementById('ob-skip').textContent = zh ? '跳过' : 'Skip';
    var dismissAllBtn = document.getElementById('ob-dismiss-all');
    var prefs = loadGuidePrefs();
    dismissAllBtn.style.display = prefs.dismissedAll ? 'none' : '';
    dismissAllBtn.textContent = zh ? '不再自动提示' : "Don't auto-show";

    var prevBtn = document.getElementById('ob-prev');
    prevBtn.textContent = zh ? '上一步' : 'Back';
    prevBtn.style.display = obState.step > 0 ? '' : 'none';
    var nextBtn = document.getElementById('ob-next');
    nextBtn.textContent = (obState.step + 1 >= steps.length)
      ? (zh ? '完成' : 'Done')
      : (zh ? '下一步' : 'Next');

    var overlay = document.getElementById('ob-overlay');
    overlay.classList.add('open');
    setTimeout(positionStep, 50);
    setTimeout(positionStep, 220);
  }

  function finishOnboarding(persist) {
    obState.active = false;
    var el = document.getElementById('ob-overlay');
    if (el) el.classList.remove('open');
    if (persist) markViewSeen(obState.view);
  }

  function updateGuideButtonState(view) {
    var btn = document.getElementById('btn-guide');
    if (!btn) return;
    var v = view || getActiveView();
    var tour = getTour(v);
    var zh = obIsZh();
    if (tour) {
      btn.classList.remove('guide-muted');
      btn.title = zh ? ('当前页新手引导：' + tour.label) : ('Page guide: ' + tour.label);
    } else {
      btn.classList.add('guide-muted');
      btn.title = zh
        ? '当前设置页直观易用，无需引导；点击可从「任务控制台」查看引导'
        : 'Settings is self-explanatory. Click to open the Task Control guide.';
    }
  }

  function maybeAutoStartForView(view) {
    clearTimeout(obState.autoTimer);
    var v = view || getActiveView();
    var tour = getTour(v);
    if (!tour) return;
    var prefs = loadGuidePrefs();
    if (prefs.dismissedAll || prefs.seen[v]) return;
    obState.autoTimer = setTimeout(function() {
      if (getActiveView() !== v || obState.active || hasOpenModal()) return;
      var latest = loadGuidePrefs();
      if (latest.dismissedAll || latest.seen[v]) return;
      window.startOnboardingGuide(false, v);
    }, 340);
  }

  window.startOnboardingGuide = function(force, viewOverride) {
    var targetView = viewOverride || getActiveView();
    var tour = getTour(targetView);

    if (!tour) {
      if (!force) return;
      var tasksNav = document.querySelector('.nav-item[data-view="tasks"]');
      if (tasksNav) tasksNav.click();
      targetView = 'tasks';
      setTimeout(function() {
        obState.view = 'tasks';
        obState.active = true;
        showStep(0);
      }, 240);
      return;
    }

    if (!force) {
      var prefs = loadGuidePrefs();
      if (prefs.dismissedAll || prefs.seen[targetView]) return;
      if (hasOpenModal()) return;
    }

    obState.view = targetView;
    obState.active = true;
    showStep(0);
  };

  window.resetOnboardingGuide = function() {
    saveGuidePrefs({ dismissedAll: false, seen: {} });
  };

  document.addEventListener('click', function(ev) {
    if (!obState.active) return;
    var tour = getTour(obState.view);
    var step = tour && tour.steps[obState.step];
    if (!step || !step.advanceOnClick) return;
    if (ev.target && ev.target.closest && ev.target.closest(step.advanceOnClick)) {
      var cur = obState.step;
      setTimeout(function() {
        if (obState.active && obState.step === cur) showStep(cur + 1);
      }, 240);
    }
  }, true);

  document.addEventListener('keydown', function(ev) {
    if (!obState.active) return;
    if (ev.key === 'Escape') {
      finishOnboarding(true);
      return;
    }
    var tag = ev.target && ev.target.tagName ? ev.target.tagName.toUpperCase() : '';
    if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
    if (ev.key === 'ArrowRight') {
      var tour = getTour(obState.view);
      var steps = tour ? tour.steps : [];
      if (obState.step + 1 >= steps.length) finishOnboarding(true);
      else showStep(obState.step + 1);
    } else if (ev.key === 'ArrowLeft') {
      if (obState.step > 0) showStep(obState.step - 1);
    }
  });

  window.addEventListener('resize', function() {
    if (!obState.active) return;
    clearTimeout(obState.timer);
    obState.timer = setTimeout(positionStep, 60);
  });

  window.addEventListener('cockpit:viewchange', function(ev) {
    var v = (ev && ev.detail && ev.detail.view) || getActiveView();
    if (obState.active && obState.view !== v) {
      finishOnboarding(false);
    }
    updateGuideButtonState(v);
    maybeAutoStartForView(v);
  });

  window.addEventListener('cockpit:langchange', function() {
    updateGuideButtonState(getActiveView());
    if (obState.active) showStep(obState.step);
  });

  function initOnboarding() {
    var btn = document.getElementById('btn-guide');
    if (btn) {
      btn.addEventListener('click', function() {
        window.startOnboardingGuide(true);
      });
    }
    var activeView = getActiveView();
    updateGuideButtonState(activeView);

    var forceParam = false;
    try {
      forceParam = new URLSearchParams(window.location.search).get('guide') === '1';
    } catch (e) {}

    if (forceParam) {
      setTimeout(function() { window.startOnboardingGuide(true, getActiveView()); }, 450);
    } else {
      setTimeout(function() { maybeAutoStartForView(getActiveView()); }, 550);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initOnboarding);
  } else {
    setTimeout(initOnboarding, 80);
  }
})();
