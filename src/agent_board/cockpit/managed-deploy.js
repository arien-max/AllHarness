/* AllHarness Universal Managed Deploy Pipeline UI
 * Unified under Ops & Adapters (#view-ops -> Deploy Pipeline), with contextual
 * actions in Project Registry (#hub-projects) and Task Workbench (#wb-body).
 */
(function(){
  if (typeof window === 'undefined' || window.__managedDeployLoaded) return;
  window.__managedDeployLoaded = true;

  var AUTO_CFG_KEY = 'allharness.md.autoConfigAfterImport';
  var mdState = {
    profiles: [],
    byKey: {},
    activeTab: 'flowops', // 'flowops' or '<projectKey>'
    detailByKey: {},
    loading: false,
    pollTimer: null
  };

  function mdEsc(s){
    return typeof esc === 'function' ? esc(s) : String(s == null ? '' : s)
      .replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;')
      .replace(/"/g,'&quot;').replace(/'/g,'&#39;');
  }

  function mdText(zh, en){
    if (typeof state !== 'undefined' && state.lang === 'en') return en;
    if (typeof state !== 'undefined' && state.lang === 'both') return zh + ' / ' + en;
    return zh;
  }

  function mdHeaders(json){
    var h = (typeof headers === 'function') ? Object.assign({}, headers()) : {};
    if (json) h['Content-Type'] = 'application/json';
    return h;
  }

  function mdApi(path, method, payload, timeoutMs){
    var opts = { method: method || 'GET', headers: mdHeaders(method === 'POST') };
    if (method === 'POST') opts.body = JSON.stringify(payload || {});
    return fetchJson('/_deploy/api/managed' + path, opts, timeoutMs || 10000);
  }

  function mdStageStateLabel(st){
    var s = String(st || 'pending').toLowerCase();
    if (s === 'done') return mdText('已完成', 'Done');
    if (s === 'running') return mdText('运行中', 'Running');
    if (s === 'failed') return mdText('失败', 'Failed');
    if (s === 'skipped') return mdText('已跳过', 'Skipped');
    return mdText('待执行', 'Pending');
  }

  function mdStageClass(st){
    var s = String(st || 'pending').toLowerCase();
    if (s === 'done' || s === 'running' || s === 'failed' || s === 'skipped') return 'is-' + s;
    return 'is-pending';
  }

  function mdRefreshProfiles(silent){
    if (mdState.loading) return Promise.resolve();
    mdState.loading = true;
    return mdApi('/projects', 'GET', null, 7000).then(function(res){
      mdState.loading = false;
      if (res && res.ok && res.body && Array.isArray(res.body.items)) {
        mdState.profiles = res.body.items;
        var map = {};
        mdState.profiles.forEach(function(p){ if (p && p.projectKey) map[p.projectKey] = p; });
        mdState.byKey = map;
        if (!silent) {
          mdPatchDeployPanel();
          mdPatchHubProjects();
          mdPatchWorkbench();
        }
      }
      if (mdState.activeTab !== 'flowops' && mdState.byKey[mdState.activeTab]) {
        return mdRefreshDetail(mdState.activeTab);
      }
    }).catch(function(){ mdState.loading = false; });
  }

  function mdRefreshDetail(key){
    if (!key || key === 'flowops') return Promise.resolve();
    return mdApi('/' + encodeURIComponent(key) + '/status?lines=80', 'GET', null, 7000).then(function(res){
      if (res && res.ok && res.body && res.body.ok) {
        mdState.detailByKey[key] = res.body;
        if (res.body.profile) mdState.byKey[key] = res.body.profile;
        if (res.body.run && mdState.byKey[key]) {
          mdState.byKey[key].activeRun = res.body.run;
        }
        mdState.profiles.forEach(function(p){
          if (p && p.projectKey === key && res.body.run) p.activeRun = res.body.run;
        });
        mdPatchDeployPanel();
      }
    }).catch(function(){});
  }

  function mdFmtDur(ms){
    var n = Number(ms || 0);
    if (!n || n < 0) return '';
    return n < 1000 ? (n + 'ms') : ((n / 1000).toFixed(1) + 's');
  }

  function mdStatusChip(prof){
    if (!prof) return '<span class="chip">' + mdEsc(mdText('未配置托管', 'Unmanaged')) + '</span>';
    var run = prof.activeRun || null;
    var st = (run && run.status) || 'idle';
    if (st === 'running') {
      var pct = Number((run.stage && run.stage.pct) || 0);
      return '<span class="chip blue">' + mdEsc(mdText('发布中 ' + pct + '%', 'Deploying ' + pct + '%')) + '</span>';
    }
    if (st === 'failed') return '<span class="chip red">' + mdEsc(mdText('上次失败', 'Last failed')) + '</span>';
    if (st === 'done') return '<span class="chip green">' + mdEsc(mdText('托管就绪', 'Managed Ready')) + '</span>';
    return '<span class="chip green">' + mdEsc(mdText('已托管', 'Managed')) + '</span>';
  }

  function mdRenderManagedView(key){
    var prof = mdState.byKey[key];
    var detail = mdState.detailByKey[key] || {};
    var run = detail.run || (prof && prof.activeRun) || null;
    var logs = detail.logs || [];
    var queued = detail.queued || [];
    if (!prof) {
      return '<div class="empty">' + mdEsc(mdText('未找到该项目的托管配置，点击上方按钮新建配置。', 'Managed profile not found.')) + '</div>';
    }
    var stage = (run && run.stage) || {};
    var st = (run && run.status) || 'idle';
    var pct = Math.max(0, Math.min(100, Number(stage.pct || (st === 'done' ? 100 : 0))));
    var stages = (run && run.stages) || [];
    var stepHtml = stages.length ? (
      '<div class="md-stages">' +
      stages.map(function(s){
        var stCode = String(s.status || 'pending').toLowerCase();
        var durText = mdFmtDur(s.durationMs) || (stCode === 'running' ? '...' : '--');
        return '<div class="md-stage ' + mdStageClass(stCode) + '">' +
          '<div class="md-stage-head">' +
            '<span class="md-stage-badge"><i class="md-stage-dot"></i>' + mdEsc(mdStageStateLabel(stCode)) + '</span>' +
            '<span class="md-stage-dur">' + mdEsc(durText) + '</span>' +
          '</div>' +
          '<div class="md-stage-name" title="' + mdEsc(s.label || s.code) + '">' + mdEsc(s.label || s.code) + '</div>' +
        '</div>';
      }).join('') +
      '</div>'
    ) : '';

    var proxyInfo = prof.proxyPort ? (
      prof.proxyActive
        ? '<a class="chip green" href="' + mdEsc(prof.proxyUrl || ('http://127.0.0.1:' + prof.proxyPort + '/')) + '" target="_blank" rel="noopener">Proxy :' + mdEsc(prof.proxyPort) + '</a>'
        : '<span class="chip red" title="' + mdEsc(prof.proxyError || '') + '">Proxy :' + mdEsc(prof.proxyPort) + ' ERR</span>'
    ) : '<span class="chip">' + mdEsc(mdText('主网关路由模式', 'Gateway Route')) + '</span>';

    var stateChipCls = st === 'running' ? 'blue' : (st === 'done' ? 'green' : (st === 'failed' ? 'red' : ''));
    var logHtml = logs.length
      ? '<pre class="md-log">' + mdEsc(logs.slice(-40).join('\n')) + '</pre>'
      : '<div class="dim mono" style="font-size:11px;margin-top:8px">' + mdEsc(mdText('暂无实时发布日志', 'No deploy logs yet')) + '</div>';

    return (
      '<div class="md-hero">' +
        '<div class="md-hero-top">' +
          '<div class="md-hero-title">' +
            '<b>' + mdEsc(prof.displayName || key) + '</b>' +
            '<span class="dim mono" style="font-size:11px">' + mdEsc(key) + ' · ' + mdEsc(prof.stack || 'custom') + '</span>' +
          '</div>' +
          '<div class="md-hero-meta">' +
            '<span class="dim mono" style="font-size:11px">' + mdEsc((prof.upstreamHost || '127.0.0.1') + ':' + (prof.upstreamPort || 0) + (prof.healthPath || '/health')) + '</span>' +
            proxyInfo +
          '</div>' +
        '</div>' +
        '<div class="md-run-line">' +
          '<div class="md-run-state">' +
            '<span>' + mdEsc(run ? ('RUN #' + run.id) : mdText('就绪', 'READY')) + '</span>' +
            '<span class="chip ' + stateChipCls + '">' + mdEsc(st.toUpperCase()) + '</span>' +
          '</div>' +
          '<span class="md-run-pct">' + pct + '%</span>' +
        '</div>' +
        '<div class="pct"><i style="width:' + pct + '%"></i></div>' +
        '<div class="md-run-msg">' + mdEsc(stage.label ? (stage.label + (stage.message ? ' · ' + stage.message : '')) : (run && run.error ? run.error : mdText('等待触发一键托管发布', 'Ready for one-click managed deploy'))) + (queued.length ? (' · QUEUED ' + queued.length) : '') + '</div>' +
      '</div>' +
      stepHtml +
      '<div class="md-actions">' +
        '<button class="btn sm primary" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-mode="deploy">' + mdEsc(mdText('一键托管发布', 'Managed Deploy')) + '</button>' +
        '<button class="btn sm" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-mode="restart">' + mdEsc(mdText('仅重启', 'Restart')) + '</button>' +
        '<button class="btn sm" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-dry="1">' + mdEsc(mdText('演练', 'Dry Run')) + '</button>' +
        '<button class="btn sm" type="button" data-md-inject="' + mdEsc(key) + '">' + mdEsc(mdText('注入脚本', 'Inject Scripts')) + '</button>' +
        '<button class="btn sm" type="button" data-md-config="' + mdEsc(key) + '">' + mdEsc(mdText('配置', 'Configure')) + '</button>' +
        (st === 'running' ? '<button class="btn sm" type="button" data-md-cancel="' + mdEsc(key) + '">' + mdEsc(mdText('取消', 'Cancel')) + '</button>' : '') +
        '<a class="btn sm" href="/_deploy/page/' + encodeURIComponent(key) + '" target="_blank" rel="noopener">' + mdEsc(mdText('打开进度页', 'Progress Page')) + '</a>' +
      '</div>' +
      logHtml
    );
  }

  function mdPatchDeployPanel(){
    var panel = $('deploy-panel');
    if (!panel) return;
    var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
    var defProj = typeof boardProject === 'function' ? boardProject() : 'default';
    if (gp) {
      var hasProf = !!mdState.byKey[gp];
      mdState.activeTab = hasProf ? gp : (gp === defProj ? 'flowops' : gp);
    }
    var flowopsBody = panel.innerHTML;
    var existingWrap = panel.querySelector('.md-ops-bar');
    if (existingWrap) {
      var foBox = panel.querySelector('.md-flowops-slot');
      flowopsBody = foBox ? foBox.innerHTML : flowopsBody;
    }

    var lockAttr = gp ? (' disabled data-global-locked="1" title="' + mdEsc(gpLockTitle(gp)) + '"') : '';
    var tabs = '<div class="md-ops-bar">' +
      '<div class="md-ops-tabs">' +
        '<button class="btn sm' + (mdState.activeTab === 'flowops' ? ' primary' : '') + '" type="button" data-md-tab="flowops"' + ((gp && mdState.activeTab !== 'flowops') ? lockAttr : '') + '>' + mdEsc(mdText('FlowOps 主队列', 'FlowOps Queue')) + '</button>' +
        mdState.profiles.map(function(p){
          var active = mdState.activeTab === p.projectKey;
          var d = mdState.detailByKey[p.projectKey];
          var curRun = (d && d.run) || p.activeRun;
          var running = curRun && curRun.status === 'running';
          return '<button class="btn sm' + (active ? ' primary' : '') + '" type="button" data-md-tab="' + mdEsc(p.projectKey) + '"' + ((gp && !active) ? lockAttr : '') + '>' +
            mdEsc(p.displayName || p.projectKey) + (running ? ' · ' + Number((curRun.stage && curRun.stage.pct) || 0) + '%' : '') +
          '</button>';
        }).join('') +
      '</div>' +
      '<button class="btn sm" type="button" data-md-config="' + mdEsc(gp || '') + '">' + mdEsc(mdText('+ 托管项目', '+ Managed Project')) + '</button>' +
    '</div>';

    if (mdState.activeTab === 'flowops') {
      panel.innerHTML = tabs + '<div class="md-flowops-slot">' + flowopsBody + '</div>';
    } else if (gp && !mdState.byKey[gp] && mdState.activeTab === gp) {
      panel.innerHTML = tabs + '<div class="md-flowops-slot" style="display:none">' + flowopsBody + '</div><div class="md-managed-slot"><div class="empty">' + mdEsc(mdText('当前项目暂无托管发布配置，可点击右上角「+ 托管项目」配置。', 'No managed deploy profile for this project yet.')) + '</div></div>';
    } else {
      panel.innerHTML = tabs + '<div class="md-flowops-slot" style="display:none">' + flowopsBody + '</div><div class="md-managed-slot">' + mdRenderManagedView(mdState.activeTab) + '</div>';
    }
  }

  function mdInjectImportOption(){
    var importBtn = $('hub-import');
    if (!importBtn) return;
    var form = importBtn.closest('.form-grid');
    if (!form || form.querySelector('#md-auto-cfg-after-import')) return;
    var checked = true;
    try { checked = localStorage.getItem(AUTO_CFG_KEY) !== '0'; } catch (e) {}
    var label = document.createElement('label');
    label.className = 'md-import-opt';
    label.innerHTML = '<input type="checkbox" id="md-auto-cfg-after-import"' + (checked ? ' checked' : '') + '><span>' +
      mdEsc(mdText('导入后自动智能识别端口并打开托管发布配置', 'Auto-detect port & open deploy config after import')) +
      '</span>';
    form.appendChild(label);
    var cb = label.querySelector('input');
    if (cb) {
      cb.addEventListener('change', function(){
        try { localStorage.setItem(AUTO_CFG_KEY, cb.checked ? '1' : '0'); } catch (e) {}
      });
    }
  }

  function mdPatchHubProjects(){
    mdInjectImportOption();
    var box = $('hub-projects');
    if (!box) return;
    var rows = box.querySelectorAll('[data-hub-project]');
    Array.prototype.forEach.call(rows, function(row){
      var key = row.getAttribute('data-hub-project');
      if (!key) return;
      var old = row.querySelector('.md-proj-bar');
      if (old) old.remove();
      var vCol = row.querySelector('.v');
      if (!vCol) return;
      var prof = mdState.byKey[key] || null;
      var bar = document.createElement('div');
      bar.className = 'md-proj-bar';
      bar.style.cssText = 'display:flex;align-items:center;gap:5px;flex-wrap:wrap;margin-top:6px';
      var cfgLabel = prof ? mdText('配置托管', 'Config') : mdText('智能配置发布', 'Smart Deploy Config');
      bar.innerHTML = mdStatusChip(prof) +
        (prof && prof.upstreamPort ? '<span class="chip">:' + mdEsc(prof.upstreamPort) + '</span>' : '') +
        (prof && prof.proxyPort ? '<span class="chip">Proxy :' + mdEsc(prof.proxyPort) + '</span>' : '') +
        '<button class="btn sm' + (prof ? '' : ' primary') + '" type="button" data-md-config="' + mdEsc(key) + '">' + mdEsc(cfgLabel) + '</button>' +
        '<button class="btn sm" type="button" data-md-inject="' + mdEsc(key) + '">' + mdEsc(mdText('注入脚本', 'Inject')) + '</button>' +
        '<button class="btn sm' + (prof ? ' primary' : '') + '" type="button" data-md-trigger="' + mdEsc(key) + '">' + mdEsc(mdText('一键发布', 'Deploy')) + '</button>' +
        '<a class="btn sm" href="/_deploy/page/' + encodeURIComponent(key) + '" target="_blank" rel="noopener">' + mdEsc(mdText('进度页', 'Progress')) + '</a>';
      vCol.appendChild(bar);
    });
  }

  function mdPatchWorkbench(){
    var wb = $('wb-body');
    if (!wb || !state || !state.selectedDetail || !state.selectedDetail.task) return;
    var old = wb.querySelector('.md-task-bar');
    if (old) old.remove();
    var task = state.selectedDetail.task;
    var key = task.project || (typeof boardProject === 'function' ? boardProject() : '');
    if (!key) return;
    var prof = mdState.byKey[key] || null;
    var bar = document.createElement('div');
    bar.className = 'md-task-bar';
    bar.style.cssText = 'margin-top:10px;padding:8px 10px;border-radius:10px;border:1px solid var(--line);display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap';
    bar.innerHTML =
      '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap"><b style="font-size:12px">' + mdEsc(mdText('托管发布联动', 'Managed Deploy')) + '</b><span class="dim mono" style="font-size:11px">' + mdEsc(key) + '</span>' + mdStatusChip(prof) + '</div>' +
      '<div style="display:flex;gap:5px;flex-wrap:wrap">' +
        '<button class="btn sm primary" type="button" data-md-trigger="' + mdEsc(key) + '" data-md-task="' + mdEsc(task.id) + '">' + mdEsc(mdText('一键发布 (绑定 #' + task.id + ')', 'Deploy (Task #' + task.id + ')')) + '</button>' +
        '<button class="btn sm" type="button" data-md-config="' + mdEsc(key) + '">' + mdEsc(mdText('配置', 'Config')) + '</button>' +
        '<a class="btn sm" href="/_deploy/page/' + encodeURIComponent(key) + '" target="_blank" rel="noopener">' + mdEsc(mdText('进度页', 'Progress')) + '</a>' +
      '</div>';
    wb.appendChild(bar);
  }

  function mdOpenConfigModal(projectKey, preDetected){
    var regProjects = (state && state.hubProjects && state.hubProjects.items) || [];
    var gp = typeof gpGetProject === 'function' ? gpGetProject() : '';
    var initialKey = String(projectKey || gp || '').trim();
    if (!initialKey && regProjects.length) {
      var firstUnmanaged = regProjects.find(function(p){ return p && p.key && !mdState.byKey[p.key]; });
      initialKey = (firstUnmanaged && firstUnmanaged.key) || (regProjects[0] && regProjects[0].key) || '';
    }
    var prof = (initialKey && mdState.byKey[initialKey]) || {};
    var regMatch = regProjects.find(function(p){ return p && p.key === initialKey; }) || {};
    var projOpts = regProjects.map(function(p){
      return '<option value="' + mdEsc(p.key) + '"' + (p.key === initialKey ? ' selected' : '') + '>' + mdEsc((p.label || p.key) + ' (' + p.key + ')') + '</option>';
    }).join('');
    var root = $('modal-root');
    if (!root) return;
    root.innerHTML =
      '<div class="modal" style="max-width:640px;width:94vw">' +
        '<div class="folder-head">' +
          '<div class="folder-title">' + mdEsc(mdText('配置通用网关托管发布流水线', 'Configure Managed Deploy Pipeline')) + '</div>' +
          '<button class="btn sm" type="button" data-zoom-close>' + mdEsc(mdText('关闭', 'Close')) + '</button>' +
        '</div>' +
        '<form id="md-cfg-form" class="form-grid" style="margin-top:10px">' +
          '<div class="md-detect-banner" id="md-detect-banner">' +
            '<div class="md-detect-head">' +
              '<div class="md-detect-title" id="md-detect-title">' + mdEsc(mdText('正在分析项目目录与端口配置…', 'Inspecting project stack & port…')) + '</div>' +
              '<button class="btn sm" type="button" id="md-cfg-redetect">' + mdEsc(mdText('重新智能识别', 'Re-detect')) + '</button>' +
            '</div>' +
            '<div class="md-port-chips" id="md-port-chips" style="display:none"></div>' +
          '</div>' +
          '<div class="field"><label>Project Key</label>' +
            (regProjects.length && !projectKey && !gp
              ? '<select id="md-f-key">' + projOpts + '</select>'
              : '<input id="md-f-key" value="' + mdEsc(initialKey) + '" placeholder="my-service" required' + (gp ? (' disabled data-global-locked="1" title="' + mdEsc(gpLockTitle(gp)) + '"') : '') + '>') +
          '</div>' +
          '<div class="field"><label>' + mdEsc(mdText('进度页显示名称', 'Display Name')) + '</label><input id="md-f-name" value="' + mdEsc(prof.displayName || regMatch.label || initialKey) + '" placeholder="My Service"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('上游主机', 'Upstream Host')) + '</label><input id="md-f-host" value="' + mdEsc(prof.upstreamHost || '127.0.0.1') + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('上游端口', 'Upstream Port')) + '</label><input id="md-f-port" type="number" value="' + mdEsc(prof.upstreamPort || 8080) + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('健康检查路径', 'Health Path')) + '</label><input id="md-f-health" value="' + mdEsc(prof.healthPath || '/health') + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('独立托管反代端口 (0=关闭)', 'Proxy Port (0=off)')) + '</label><input id="md-f-proxy" type="number" value="' + mdEsc(prof.proxyPort || 0) + '"></div>' +
          '<div class="field full"><label>' + mdEsc(mdText('发布脚本路径 (优先执行，留空则按分步命令执行)', 'Deploy Script (optional)')) + '</label><input id="md-f-script" value="' + mdEsc(prof.deployScript || '') + '" placeholder=".allharness/gateway_deploy.py"></div>' +
          '<div class="field full"><label>' + mdEsc(mdText('构建命令 (buildCmd)', 'Build Command')) + '</label><input id="md-f-build" value="' + mdEsc(prof.buildCmd || '') + '" placeholder="npm run build / mvn -DskipTests package"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('停服命令 (stopCmd)', 'Stop Command')) + '</label><input id="md-f-stop" value="' + mdEsc(prof.stopCmd || '') + '"></div>' +
          '<div class="field"><label>' + mdEsc(mdText('启服/重启命令 (restartCmd)', 'Restart / Start Command')) + '</label><input id="md-f-restart" value="' + mdEsc(prof.restartCmd || prof.startCmd || '') + '"></div>' +
          '<div class="field full" style="display:flex;gap:8px;justify-content:flex-end;margin-top:6px">' +
            '<button class="btn sm" type="button" id="md-cfg-save-inject">' + mdEsc(mdText('保存并注入启动脚本', 'Save & Inject Scripts')) + '</button>' +
            '<button class="btn primary" type="submit">' + mdEsc(mdText('保存配置', 'Save Profile')) + '</button>' +
          '</div>' +
        '</form>' +
      '</div>';
    root.classList.add('open');

    function renderDetectBanner(detected, hasSaved){
      var titleEl = $('md-detect-title');
      var chipsEl = $('md-port-chips');
      if (!titleEl || !chipsEl) return;
      if (!detected || !detected.stack) {
        titleEl.innerHTML = mdEsc(hasSaved ? mdText('已加载已保存托管配置，可点击右侧重新识别端口', 'Loaded saved profile') : mdText('未获取到识别信息，请手动填写或点击重新识别', 'No auto-detection info'));
        chipsEl.style.display = 'none';
        return;
      }
      var curPort = Number(($('md-f-port') && $('md-f-port').value) || 0);
      var portMsg = detected.portDetected
        ? mdText('识别端口 :', 'Detected port :') + detected.upstreamPort + ' (' + (detected.portSource || '') + ')'
        : mdText('未从文件匹配到明确端口，使用栈默认 :', 'Using stack default :') + (detected.upstreamPort || 8080);
      titleEl.innerHTML = '<span class="chip blue">' + mdEsc(detected.stack) + '</span>' +
        '<span>' + mdEsc(portMsg) + '</span>' +
        (hasSaved ? '<span class="chip">' + mdEsc(mdText('已有配置', 'Saved')) + '</span>' : '');
      var cands = Array.isArray(detected.portCandidates) ? detected.portCandidates : [];
      if (cands.length) {
        chipsEl.style.display = 'flex';
        chipsEl.innerHTML = '<span class="dim" style="font-size:11px">' + mdEsc(mdText('候选端口:', 'Candidates:')) + '</span>' +
          cands.map(function(c){
            var pNum = Number(c.port || 0);
            return '<button type="button" class="md-port-chip' + (pNum === curPort ? ' active' : '') + '" data-md-pick-port="' + pNum + '">' +
              ':' + pNum + ' <small>' + mdEsc(c.source || '') + '</small>' +
            '</button>';
          }).join('');
      } else {
        chipsEl.style.display = 'none';
        chipsEl.innerHTML = '';
      }
    }

    function applyDetected(detected, forceOverwrite){
      if (!detected) return;
      if (forceOverwrite) {
        if (detected.upstreamHost) $('md-f-host').value = detected.upstreamHost;
        if (detected.upstreamPort) $('md-f-port').value = detected.upstreamPort;
        if (detected.healthPath) $('md-f-health').value = detected.healthPath;
        $('md-f-script').value = detected.deployScript || '';
        $('md-f-build').value = detected.buildCmd || '';
        $('md-f-stop').value = detected.stopCmd || '';
        $('md-f-restart').value = detected.restartCmd || detected.startCmd || '';
      }
      renderDetectBanner(detected, !forceOverwrite && !!mdState.byKey[($('md-f-key').value || '').trim()]);
    }

    function applySaved(saved, displayNameFallback){
      if (!saved) return;
      $('md-f-name').value = saved.displayName || displayNameFallback || '';
      $('md-f-host').value = saved.upstreamHost || '127.0.0.1';
      $('md-f-port').value = saved.upstreamPort || 8080;
      $('md-f-health').value = saved.healthPath || '/health';
      $('md-f-proxy').value = saved.proxyPort || 0;
      $('md-f-script').value = saved.deployScript || '';
      $('md-f-build').value = saved.buildCmd || '';
      $('md-f-stop').value = saved.stopCmd || '';
      $('md-f-restart').value = saved.restartCmd || saved.startCmd || '';
    }

    function runDetect(targetKey, forceOverwrite){
      if (!targetKey) {
        renderDetectBanner(null, false);
        return;
      }
      var titleEl = $('md-detect-title');
      if (titleEl) titleEl.textContent = mdText('正在扫描项目目录识别端口…', 'Scanning project directory…');
      mdApi('/' + encodeURIComponent(targetKey) + '/detect', 'GET', null, 8000).then(function(res){
        if (res && res.ok && res.body && res.body.ok) {
          var b = res.body;
          var saved = mdState.byKey[targetKey] || b.profile || null;
          if (!saved || forceOverwrite) {
            if (b.displayName && !$('md-f-name').value.trim()) $('md-f-name').value = b.displayName;
            applyDetected(b.detected, true);
          } else {
            renderDetectBanner(b.detected, true);
          }
        } else {
          renderDetectBanner(null, !!mdState.byKey[targetKey]);
        }
      }).catch(function(){
        renderDetectBanner(null, !!mdState.byKey[targetKey]);
      });
    }

    var keyEl = $('md-f-key');
    if (keyEl && keyEl.tagName === 'SELECT') {
      keyEl.addEventListener('change', function(){
        var k = (keyEl.value || '').trim();
        var reg = regProjects.find(function(p){ return p && p.key === k; }) || {};
        var saved = mdState.byKey[k] || null;
        if (saved) {
          applySaved(saved, reg.label || k);
          runDetect(k, false);
        } else {
          $('md-f-name').value = reg.label || k;
          $('md-f-proxy').value = 0;
          runDetect(k, true);
        }
      });
    }

    var redetectBtn = $('md-cfg-redetect');
    if (redetectBtn) {
      redetectBtn.addEventListener('click', function(){
        var k = ($('md-f-key').value || '').trim();
        runDetect(k, true);
      });
    }

    var chipsWrap = $('md-port-chips');
    if (chipsWrap) {
      chipsWrap.addEventListener('click', function(ev){
        var btn = ev.target && ev.target.closest ? ev.target.closest('[data-md-pick-port]') : null;
        if (!btn) return;
        var p = Number(btn.getAttribute('data-md-pick-port') || 0);
        if (p > 0 && $('md-f-port')) {
          $('md-f-port').value = p;
          Array.prototype.forEach.call(chipsWrap.querySelectorAll('.md-port-chip'), function(el){
            el.classList.toggle('active', Number(el.getAttribute('data-md-pick-port')) === p);
          });
        }
      });
    }

    if (preDetected && !prof.projectKey) {
      applyDetected(preDetected, true);
    } else if (initialKey) {
      runDetect(initialKey, !prof.projectKey);
    } else {
      renderDetectBanner(null, false);
    }

    function collect(){
      return {
        projectKey: ($('md-f-key').value || '').trim(),
        displayName: ($('md-f-name').value || '').trim(),
        upstreamHost: ($('md-f-host').value || '127.0.0.1').trim(),
        upstreamPort: Number($('md-f-port').value || 0),
        healthPath: ($('md-f-health').value || '/health').trim(),
        proxyPort: Number($('md-f-proxy').value || 0),
        deployScript: ($('md-f-script').value || '').trim(),
        buildCmd: ($('md-f-build').value || '').trim(),
        stopCmd: ($('md-f-stop').value || '').trim(),
        restartCmd: ($('md-f-restart').value || '').trim(),
        enabled: true
      };
    }

    function save(alsoInject){
      var data = collect();
      if (!data.projectKey) { logOp(mdText('请填写 Project Key', 'Project Key is required'), true); return; }
      mdApi('/' + encodeURIComponent(data.projectKey) + '/configure', 'POST', data).then(function(res){
        if (!res.ok || !(res.body && res.body.ok)) {
          logOp((res.body && res.body.error) || 'configure failed', true);
          return false;
        }
        logOp(mdText('已保存托管发布配置: ', 'Saved managed deploy profile: ') + data.projectKey);
        if (alsoInject) {
          return mdApi('/' + encodeURIComponent(data.projectKey) + '/inject', 'POST', Object.assign({actor: operator()}, data)).then(function(ir){
            if (ir.ok && ir.body && ir.body.ok) logOp(mdText('已注入网关启动脚本: ', 'Injected deploy scripts: ') + (ir.body.files || []).join(', '));
            else logOp((ir.body && ir.body.error) || 'inject failed', true);
            return true;
          });
        }
        return true;
      }).then(function(ok){
        if (!ok) return;
        root.classList.remove('open');
        root.innerHTML = '';
        mdState.activeTab = data.projectKey;
        mdRefreshProfiles(false);
      });
    }

    $('md-cfg-form').addEventListener('submit', function(ev){ ev.preventDefault(); save(false); });
    $('md-cfg-save-inject').addEventListener('click', function(){ save(true); });
  }

  function mdTrigger(key, opts){
    opts = opts || {};
    var body = {
      agent: typeof operator === 'function' ? operator() : 'operator',
      mode: opts.mode || 'deploy',
      dryRun: !!opts.dryRun,
      note: opts.taskId ? ('Task #' + opts.taskId + ' 联动发布') : 'Cockpit 一键托管发布'
    };
    if (opts.taskId) body.taskId = Number(opts.taskId);
    mdApi('/' + encodeURIComponent(key) + '/trigger', 'POST', body).then(function(res){
      var b = (res && res.body) || {};
      if (res && res.ok && b.ok) {
        logOp(mdText('已触发托管发布 #' + b.runId + ' (' + key + ')', 'Triggered managed deploy #' + b.runId + ' (' + key + ')'));
        mdState.activeTab = key;
        if (typeof switchView === 'function' && state && state.view !== 'ops') {
          switchView('ops');
        }
        mdRefreshProfiles(false);
        setTimeout(function(){ mdRefreshDetail(key); }, 800);
      } else {
        logOp(b.error || ('HTTP ' + (res && res.status)), true);
      }
    });
  }

  function mdInject(key){
    mdApi('/' + encodeURIComponent(key) + '/inject', 'POST', {actor: typeof operator === 'function' ? operator() : 'operator'}).then(function(res){
      var b = (res && res.body) || {};
      if (res && res.ok && b.ok) {
        logOp(mdText('已向 ' + key + ' 注入启动脚本: ', 'Injected scripts into ' + key + ': ') + (b.files || []).join(', '));
        mdRefreshProfiles(false);
      } else {
        logOp(b.error || ('HTTP ' + (res && res.status)), true);
      }
    });
  }

  function mdCancel(key){
    mdApi('/' + encodeURIComponent(key) + '/cancel', 'POST', {}).then(function(res){
      var b = (res && res.body) || {};
      if (res && res.ok && b.ok) logOp(mdText('已发送取消指令: ', 'Cancelled managed deploy: ') + key);
      else logOp(b.error || 'cancel failed', true);
      mdRefreshDetail(key);
    });
  }

  // Wrap existing Cockpit render & import hooks cleanly without modifying cockpit.html
  if (typeof renderDeploy === 'function') {
    var _origRenderDeploy = renderDeploy;
    renderDeploy = function(){
      _origRenderDeploy.apply(this, arguments);
      mdPatchDeployPanel();
    };
  }
  if (typeof renderHubProjects === 'function') {
    var _origRenderHubProjects = renderHubProjects;
    renderHubProjects = function(){
      _origRenderHubProjects.apply(this, arguments);
      mdPatchHubProjects();
    };
  }
  if (typeof renderWorkbench === 'function') {
    var _origRenderWorkbench = renderWorkbench;
    renderWorkbench = function(){
      _origRenderWorkbench.apply(this, arguments);
      mdPatchWorkbench();
    };
  }
  if (typeof hubImport === 'function') {
    hubImport = function(){
      var pathEl = $('hub-project-path');
      var labelEl = $('hub-project-label');
      var path = (pathEl && pathEl.value || '').trim();
      if (!path) { logOp(t('hub.pathRequired'), true); return; }
      var autoEl = $('md-auto-cfg-after-import');
      var wantAuto = autoEl ? !!autoEl.checked : true;
      postBoard('projects/import', {path: path, label: (labelEl && labelEl.value || '').trim(), actor: operator()}).then(function(res){
        var b = (res && res.body) || {};
        if (res && res.ok && b.ok) {
          var projKey = (b.project && b.project.key) || '';
          var det = b.detectedDeploy || null;
          var detMsg = det && det.stack
            ? (' [' + det.stack + (det.portDetected ? (', :' + det.upstreamPort + ' ← ' + det.portSource) : '') + ']')
            : '';
          logOp(t('hub.imported', {project: projKey || path}) + detMsg);
          if (pathEl) pathEl.value = '';
          if (labelEl) labelEl.value = '';
          if (b.project) state.hubSelectedProject = b.project.key;
          refreshHub(false);
          refreshCore(true);
          mdRefreshProfiles(true).then(function(){
            if (wantAuto && projKey) {
              mdOpenConfigModal(projKey, det);
            }
          });
        } else {
          logOp((b.error || ('HTTP ' + (res && res.status))), true);
          refreshHub(false);
          refreshCore(true);
        }
      });
    };
  }

  document.addEventListener('click', function(ev){
    var t = ev.target;
    if (!t || !t.closest) return;
    var tab = t.closest('[data-md-tab]');
    if (tab) {
      ev.preventDefault(); ev.stopPropagation();
      if (typeof gpIsLocked === 'function' && gpIsLocked()) return;
      mdState.activeTab = tab.getAttribute('data-md-tab') || 'flowops';
      mdPatchDeployPanel();
      if (mdState.activeTab !== 'flowops') mdRefreshDetail(mdState.activeTab);
      return;
    }
    var cfg = t.closest('[data-md-config]');
    if (cfg) {
      ev.preventDefault(); ev.stopPropagation();
      mdOpenConfigModal(cfg.getAttribute('data-md-config') || '');
      return;
    }
    var inj = t.closest('[data-md-inject]');
    if (inj) {
      ev.preventDefault(); ev.stopPropagation();
      mdInject(inj.getAttribute('data-md-inject'));
      return;
    }
    var trg = t.closest('[data-md-trigger]');
    if (trg) {
      ev.preventDefault(); ev.stopPropagation();
      mdTrigger(trg.getAttribute('data-md-trigger'), {
        mode: trg.getAttribute('data-md-mode') || 'deploy',
        dryRun: trg.getAttribute('data-md-dry') === '1',
        taskId: trg.getAttribute('data-md-task') || ''
      });
      return;
    }
    var cnl = t.closest('[data-md-cancel]');
    if (cnl) {
      ev.preventDefault(); ev.stopPropagation();
      mdCancel(cnl.getAttribute('data-md-cancel'));
      return;
    }
  });

  window.addEventListener('cockpit:viewchange', function(ev){
    var v = ev && ev.detail && ev.detail.view;
    if (v === 'ops' || v === 'projects' || v === 'tasks') mdRefreshProfiles(false);
  });
  window.addEventListener('cockpit:projectchange', function(ev){
    var gp = (ev && ev.detail && ev.detail.project) || '';
    if (!gp) mdState.activeTab = 'flowops';
    mdPatchDeployPanel();
    if (gp && mdState.byKey[gp]) mdRefreshDetail(gp);
  });

  setTimeout(function(){
    mdInjectImportOption();
    mdRefreshProfiles(false);
  }, 900);
  mdState.pollTimer = setInterval(function(){
    if (document.hidden) return;
    if (typeof state !== 'undefined' && state.view === 'ops' && mdState.activeTab !== 'flowops') {
      mdRefreshDetail(mdState.activeTab);
    }
  }, 3000);
})();
