(function() {
  var STORAGE_KEY = 'flowops.cockpit.onboarded.v1';
  var obState = { active: false, step: 0, timer: 0 };

  function obIsZh() {
    return (document.documentElement.lang || '').toLowerCase().startsWith('zh');
  }

  function obSteps() {
    var zh = obIsZh();
    return [
      {
        id: 'nav-projects',
        selector: '.nav-item[data-view="projects"]',
        title: zh ? '第 1 步 · 点击进入「项目」中心' : 'Step 1 · Open Projects Hub',
        body: zh
          ? '首次登录请先点击左侧「项目」导航。这里是多项目注册与网关规范植入的唯一入口，确保所有 Agent 按统一规范注册进来。'
          : 'On first login, click "Projects" in the left rail to open the multi-project registry and gateway rule injection center.',
        hint: zh ? '提示：可直接点击高亮的「项目」按钮，或点「下一步」' : 'Tip: Click the highlighted "Projects" button or click Next.',
        onEnter: function() {
          var v = document.getElementById('view-tasks');
          if (v && !v.classList.contains('active')) return;
        },
        advanceOnClick: '.nav-item[data-view="projects"]'
      },
      {
        id: 'select-project',
        selector: '#hub-projects',
        fallbackSelector: '#view-projects .card',
        title: zh ? '第 2 步 · 选择或导入目标项目' : 'Step 2 · Select or Import Project',
        body: zh
          ? '在项目注册表中点击要接入的项目（如 default），或输入/浏览目录导入新项目。所有项目、任务、对话与知识库均已分页存储至 SQLite 数据库并建立高速索引。'
          : 'Click a project in the registry (e.g. default) or import a new project folder. All records are persisted in SQLite with paginated indexed queries.',
        hint: zh ? '提示：点击任意项目行或点「下一步」继续' : 'Tip: Click any project row or click Next to continue.',
        onEnter: function() {
          var nav = document.querySelector('.nav-item[data-view="projects"]');
          if (nav && !nav.classList.contains('active')) nav.click();
        },
        advanceOnClick: '[data-hub-project]'
      },
      {
        id: 'inject-rules',
        selector: '#hub-inject',
        fallbackSelector: '#hub-clients',
        title: zh ? '第 3 步 · 植入网关规范内容' : 'Step 3 · Inject Gateway Rules',
        body: zh
          ? '勾选需要接入的客户端（Codex / Claude Code / Gemini CLI / Antigravity 等），点击「植入 / 更新规则」。系统会写入 .flowops/gateway-rules.md、本地协作令牌及 AGENTS.md / GEMINI.md / CLAUDE.md 受管规范块，保证所有 Agent 执行时自动按规范向网关注册并认领作用域。'
          : 'Select target clients and click "Inject / update rules". This writes .flowops/gateway-rules.md, a local token, and managed blocks in AGENTS.md / GEMINI.md / CLAUDE.md so every agent registers properly.',
        hint: zh ? '提示：点击「植入 / 更新规则」立即生效，或点「下一步」' : 'Tip: Click "Inject / update rules" or click Next.',
        onEnter: function() {
          var nav = document.querySelector('.nav-item[data-view="projects"]');
          if (nav && !nav.classList.contains('active')) nav.click();
        },
        advanceOnClick: '#hub-inject'
      },
      {
        id: 'ready',
        selector: '#open-claim',
        title: zh ? '引导完成 · 所有 Agent 已可按规范注册' : 'Ready · Agents Will Register by Spec',
        body: zh
          ? '规范植入后，各客户端在执行任务前会自动读取网关规范、通过 boardq 注册身份并认领文件范围。如需再次查看指引，可随时点击右上角「新手引导」。'
          : 'Once injected, clients automatically read gateway rules and register via boardq before editing. You can reopen this guide anytime from the top bar.',
        hint: '',
        onEnter: function() {}
      }
    ];
  }

  function ensureOverlay() {
    var el = document.getElementById('ob-overlay');
    if (el) return el;
    el = document.createElement('div');
    el.id = 'ob-overlay';
    el.className = 'ob-overlay';
    el.innerHTML =
      '<div class="ob-spotlight" id="ob-spotlight"></div>' +
      '<div class="ob-card" id="ob-card" role="dialog" aria-modal="true" aria-labelledby="ob-title">' +
        '<div class="ob-head">' +
          '<span class="ob-step" id="ob-step">1 / 4</span>' +
          '<button type="button" class="btn sm" id="ob-skip"></button>' +
        '</div>' +
        '<div class="ob-title" id="ob-title"></div>' +
        '<div class="ob-body" id="ob-body"></div>' +
        '<div class="ob-hint dim" id="ob-hint"></div>' +
        '<div class="ob-foot">' +
          '<button type="button" class="btn sm" id="ob-prev"></button>' +
          '<button type="button" class="btn sm primary" id="ob-next"></button>' +
        '</div>' +
      '</div>';
    document.body.appendChild(el);

    document.getElementById('ob-skip').addEventListener('click', function() { finishOnboarding(true); });
    document.getElementById('ob-prev').addEventListener('click', function() {
      if (obState.step > 0) showStep(obState.step - 1);
    });
    document.getElementById('ob-next').addEventListener('click', function() {
      var steps = obSteps();
      if (obState.step + 1 >= steps.length) finishOnboarding(true);
      else showStep(obState.step + 1);
    });
    return el;
  }

  function findTarget(step) {
    var el = step.selector ? document.querySelector(step.selector) : null;
    if (el && el.offsetParent !== null) return el;
    if (step.fallbackSelector) {
      var fb = document.querySelector(step.fallbackSelector);
      if (fb && fb.offsetParent !== null) return fb;
    }
    return el;
  }

  function positionStep() {
    if (!obState.active) return;
    var steps = obSteps();
    var step = steps[obState.step];
    if (!step) return;
    var spot = document.getElementById('ob-spotlight');
    var card = document.getElementById('ob-card');
    if (!spot || !card) return;

    var target = findTarget(step);
    var vw = window.innerWidth || 1280;
    var vh = window.innerHeight || 800;

    if (target && target.getBoundingClientRect) {
      var r = target.getBoundingClientRect();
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

        var cw = Math.min(390, vw - 24);
        card.style.width = cw + 'px';
        var ch = card.offsetHeight || 220;
        var left = sx;
        var top = sy + sh + 14;
        if (sx + sw + cw + 20 < vw) {
          left = sx + sw + 16;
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
    var cw2 = Math.min(400, vw - 24);
    card.style.width = cw2 + 'px';
    card.style.left = Math.max(12, Math.round((vw - cw2) / 2)) + 'px';
    card.style.top = Math.max(24, Math.round((vh - (card.offsetHeight || 220)) / 2)) + 'px';
  }

  function showStep(idx) {
    var steps = obSteps();
    obState.step = Math.max(0, Math.min(steps.length - 1, idx));
    var step = steps[obState.step];
    var zh = obIsZh();
    ensureOverlay();
    if (typeof step.onEnter === 'function') step.onEnter();

    document.getElementById('ob-step').textContent = (obState.step + 1) + ' / ' + steps.length;
    document.getElementById('ob-title').textContent = step.title;
    document.getElementById('ob-body').textContent = step.body;
    var hintEl = document.getElementById('ob-hint');
    hintEl.textContent = step.hint || '';
    hintEl.style.display = step.hint ? 'block' : 'none';

    document.getElementById('ob-skip').textContent = zh ? '跳过引导' : 'Skip';
    var prevBtn = document.getElementById('ob-prev');
    prevBtn.textContent = zh ? '上一步' : 'Back';
    prevBtn.style.display = obState.step > 0 ? '' : 'none';
    var nextBtn = document.getElementById('ob-next');
    nextBtn.textContent = (obState.step + 1 >= steps.length)
      ? (zh ? '完成引导' : 'Done')
      : (zh ? '下一步' : 'Next');

    var overlay = document.getElementById('ob-overlay');
    overlay.classList.add('open');
    setTimeout(positionStep, 60);
    setTimeout(positionStep, 220);
  }

  function finishOnboarding(persist) {
    obState.active = false;
    var el = document.getElementById('ob-overlay');
    if (el) el.classList.remove('open');
    if (persist) {
      try { localStorage.setItem(STORAGE_KEY, '1'); } catch (e) {}
    }
  }

  window.startOnboardingGuide = function(force) {
    if (!force) {
      try {
        if (localStorage.getItem(STORAGE_KEY) === '1') return;
      } catch (e) {}
    }
    obState.active = true;
    showStep(0);
  };

  document.addEventListener('click', function(ev) {
    if (!obState.active) return;
    var steps = obSteps();
    var step = steps[obState.step];
    if (!step || !step.advanceOnClick) return;
    if (ev.target && ev.target.closest && ev.target.closest(step.advanceOnClick)) {
      var cur = obState.step;
      setTimeout(function() {
        if (obState.active && obState.step === cur) showStep(cur + 1);
      }, 240);
    }
  }, true);

  document.addEventListener('keydown', function(ev) {
    if (obState.active && ev.key === 'Escape') {
      finishOnboarding(true);
    }
  });

  window.addEventListener('resize', function() {
    if (!obState.active) return;
    clearTimeout(obState.timer);
    obState.timer = setTimeout(positionStep, 60);
  });

  function initOnboarding() {
    var btn = document.getElementById('btn-guide');
    if (btn) {
      btn.addEventListener('click', function() {
        window.startOnboardingGuide(true);
      });
    }
    var forceParam = false;
    try {
      forceParam = new URLSearchParams(window.location.search).get('guide') === '1';
    } catch (e) {}
    var seen = false;
    try { seen = localStorage.getItem(STORAGE_KEY) === '1'; } catch (e) {}
    if (forceParam || !seen) {
      setTimeout(function() { window.startOnboardingGuide(forceParam); }, 500);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initOnboarding);
  } else {
    setTimeout(initOnboarding, 80);
  }
})();
