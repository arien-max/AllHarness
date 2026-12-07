var cliModels = Object.create(null);
var cliPaths = Object.create(null);
var cliDrafts = Object.create(null);
var cliInstalls = Object.create(null);
var cliLogins = Object.create(null);
var cliUpdateJobs = Object.create(null);
var cliUpdates = Object.create(null);
var cliCheckingUpdates = Object.create(null);
var cliCheckAllBusy = false;
var cliWorktrees = Object.create(null);
var cliPerms = Object.create(null);
var cliEfforts = Object.create(null);
var customModelOption = ':allharness-custom:';
var cliModelSelectOpen = false;
var cliPendingModelsRender = false;
var cliFlushTimer = 0;

function cliWorkbenchInteracting() {
  if (cliModelSelectOpen) return true;
  var modal = $('modal-root');
  if (modal && modal.classList.contains('open')) return true;
  var active = document.activeElement;
  var body = $('wb-body');
  if (!active || !body || !body.contains(active)) return false;
  var tag = active.tagName;
  if (tag === 'SELECT' || tag === 'TEXTAREA') return true;
  if (tag === 'INPUT') {
    var tp = (active.type || '').toLowerCase();
    return tp !== 'checkbox' && tp !== 'radio' && tp !== 'button' && tp !== 'submit';
  }
  return false;
}

function cliFlushPending(delayMs) {
  if (cliPendingModelsRender && !cliModelSelectOpen) {
    cliPendingModelsRender = false;
    cliRenderModels();
  }
  if (!state.workbenchDirty) return;
  clearTimeout(cliFlushTimer);
  cliFlushTimer = setTimeout(function() {
    cliFlushTimer = 0;
    if (state.workbenchDirty && !cliWorkbenchInteracting()) {
      state.workbenchDirty = false;
      renderWorkbench();
    }
  }, delayMs || 0);
}

function restoreCliWorktree() {
  var select = $('wb-cwd');
  var saved = cliWorktrees[state.selectedTaskId];
  if (select && Array.from(select.options).some(option => option.value === saved)) select.value = saved;
}

function cliText(zh, en) {
  return document.documentElement.lang.toLowerCase().startsWith('zh') ? zh : en;
}

function cliUpdateBadge(h) {
  if (h.kind !== 'cli') return '';
  var up = cliUpdates[h.id] || h.update;
  if (!up) {
    return '<div class="dim mono" style="font-size:11px;margin-top:6px">' +
      esc(h.available ? cliText('版本未检查', 'Version not checked') : cliText('本机未安装', 'Not installed locally')) + '</div>';
  }
  var chip = '';
  if (up.status === 'update_available') {
    chip = '<span class="chip" style="background:rgba(245,158,11,.18);color:#f59e0b;border-color:rgba(245,158,11,.4)">' +
      esc(cliText('可更新 ', 'Update ') + (up.installedVersion || '?') + ' → ' + (up.latestVersion || '?')) + '</span>';
  } else if (up.status === 'up_to_date') {
    chip = '<span class="chip green">' + esc(cliText('已是最新 ', 'Up to date ') + (up.installedVersion || '')) + '</span>';
  } else if (up.status === 'self_managed') {
    chip = '<span class="chip blue">' + esc((up.installedVersion || '?') + ' · ' + cliText('内置更新器', 'Self-updater')) + '</span>';
  } else if (up.status === 'not_installed') {
    var latestNote = up.latestVersion ? (' · ' + cliText('最新 ', 'Latest ') + up.latestVersion) : '';
    chip = '<span class="chip">' + esc(cliText('未安装', 'Not installed') + latestNote) + '</span>';
  } else {
    chip = '<span class="chip">' + esc(up.message || cliText('检查失败', 'Check failed')) + '</span>';
  }
  return '<div style="margin-top:6px;display:flex;flex-wrap:wrap;gap:6px;align-items:center">' + chip + '</div>';
}

function cliDefaultsBadge(h) {
  var parts = [];
  if (h.configuredEffort) parts.push(cliText('档位: ', 'Tier: ') + h.configuredEffort);
  if (h.configuredPermission && h.configuredPermission !== 'default') {
    parts.push(cliText('权限: ', 'Perm: ') + h.configuredPermission);
  }
  if (!parts.length) return '';
  return '<div class="dim mono" style="font-size:11px;margin-top:4px">' + esc(parts.join(' · ')) + '</div>';
}

function cliNeedsLoginHint(h) {
  if (!h || !h.available || h.kind !== 'cli' || !h.login?.supported) return false;
  return !h.detectedModel && !h.configuredModel && (!h.modelSource || h.modelSource === 'fallback' || h.modelSource === 'none');
}

function cliCatalogActions(h) {
  var install = h.install || {};
  var up = cliUpdates[h.id] || h.update;
  var badges = cliDefaultsBadge(h) + cliUpdateBadge(h);
  if (!install.docs && h.kind !== 'cli') return badges;
  var official = install.docs ? ('<a class="btn sm" target="_blank" rel="noopener noreferrer" href="' +
    esc(install.docs) + '">' + cliText('官方说明', 'Official guide') + '</a>') : '';
  var btns = [];
  if (state.role === 'operator' && h.kind === 'cli') {
    if (!h.available) {
      if (install.canInstall) {
        btns.push('<button type="button" class="btn sm primary" data-cli-install="' + esc(h.id) + '"' +
          (cliInstalls[h.id] ? ' disabled' : '') + '>' +
          (cliInstalls[h.id] ? cliText('安装中…', 'Installing…') : cliText('一键安装', 'Install')) + '</button>');
      } else if (install.download) {
        btns.push('<a class="btn sm primary" target="_blank" rel="noopener noreferrer" href="' +
          esc(install.download) + '">' + cliText('官方安装包', 'Official download') + '</a>');
      }
      btns.push('<button type="button" class="btn sm" data-cli-check-update="' + esc(h.id) + '"' +
        (cliCheckingUpdates[h.id] ? ' disabled' : '') + '>' +
        (cliCheckingUpdates[h.id] ? cliText('检查中…', 'Checking…') : cliText('检查最新版本', 'Check latest')) + '</button>');
    } else {
      if (h.login && h.login.supported) {
        var needLogin = cliNeedsLoginHint(h);
        var loginTitle = h.login.command ? cliText('启动终端执行: ', 'Launch terminal: ') + h.login.command : '';
        var loginLabel = cliLogins[h.id]
          ? cliText('正在发起登录…', 'Launching login…')
          : (needLogin ? cliText('接入 / 登录', 'Connect / Login') : cliText('重新登录', 'Re-login'));
        btns.push('<button type="button" class="btn sm' + (needLogin ? ' primary' : '') + '" data-cli-login="' + esc(h.id) + '"' +
          (loginTitle ? ' title="' + esc(loginTitle) + '"' : '') +
          (cliLogins[h.id] ? ' disabled' : '') + '>' + esc(loginLabel) + '</button>');
      }
      btns.push('<button type="button" class="btn sm" data-cli-check-update="' + esc(h.id) + '"' +
        (cliCheckingUpdates[h.id] ? ' disabled' : '') + '>' +
        (cliCheckingUpdates[h.id] ? cliText('检查中…', 'Checking…') : cliText('检查更新', 'Check update')) + '</button>');
      var canUp = !up || up.canUpdate !== false;
      if (canUp) {
        var isAvail = up && up.status === 'update_available';
        var upLabel = cliUpdateJobs[h.id]
          ? cliText('更新中…', 'Updating…')
          : (isAvail && up.latestVersion ? cliText('一键更新到 ' + up.latestVersion, 'Update to ' + up.latestVersion)
            : cliText('一键更新', 'Update'));
        btns.push('<button type="button" class="btn sm' + (isAvail ? ' primary' : '') + '" data-cli-update="' + esc(h.id) + '"' +
          (cliUpdateJobs[h.id] ? ' disabled' : '') + '>' + esc(upLabel) + '</button>');
      }
    }
  }
  if (official) btns.push(official);
  if (h.kind === 'ide' && h.ideRunning) {
    badges += '<div style="margin-top:6px"><span class="chip green">' + cliText('IDE 已运行', 'IDE Running') + '</span></div>';
  }
  var path = (state.role === 'operator' && (h.kind === 'cli' || h.kind === 'ide')) ?
    '<details class="hc-path-box" open data-cli-directory="' + esc(h.id) + '"><summary>' +
    (h.kind === 'ide' ? cliText('人工指定 / 导入 IDE 路径', 'Set / import IDE path') : cliText('人工指定 / 导入 CLI 路径', 'Set / import CLI path')) + '</summary><div class="input-action" style="margin-top:8px">' +
    '<input data-cli-path="' + esc(h.id) + '" aria-label="' + cliText('可执行文件绝对路径', 'Absolute executable path') +
    '" placeholder="' + cliText('输入本机可执行文件绝对路径，如 C:\\...\\codex.exe', 'Absolute path to the executable') + '" value="' +
    esc(cliPaths[h.id] ?? h.configuredPath ?? '') + '">' +
    '<button type="button" class="btn sm primary" data-cli-save="' + esc(h.id) + '">' +
    cliText('验证并保存', 'Verify and save') + '</button></div></details>' : '';
  return badges + (btns.length ? '<div class="actions" style="margin-top:8px;flex-wrap:wrap">' + btns.join('') + '</div>' : '') + path;
}

function cliModelKey() {
  return JSON.stringify([state.targetHarness, $('wb-cwd')?.value || '']);
}

function cliDraftKey() {
  return JSON.stringify([state.selectedTaskId, state.targetHarness]);
}

function currentHarness() {
  return (state.harnesses.items || []).find(h => h.id === state.targetHarness);
}

function cliSelectedModel() {
  var el = $('wb-model-list');
  if (!el) return '';
  var selected = el.value;
  return selected === customModelOption ? ($('wb-model')?.value || '').trim() : selected;
}

function cliSelectedEffort() {
  var el = $('wb-effort');
  return (el && !el.disabled) ? (el.value || '') : '';
}

function cliSelectedPermission() {
  return $('wb-perm')?.value || 'default';
}

function cliPermissionControls() {
  var item = currentHarness();
  var caps = item?.capabilities || {};
  var perms = (caps.permissions && caps.permissions.length) ? caps.permissions : [
    {id: 'default', labelZh: 'CLI/IDE 默认权限', labelEn: 'Client default', flag: '', risk: 'safe'},
    {id: 'read-only', labelZh: '只读审计 (read-only)', labelEn: 'Read-only audit', flag: '', risk: 'safe'},
    {id: 'workspace-write', labelZh: '工作区写入 (workspace-write)', labelEn: 'Workspace write', flag: '', risk: 'normal'},
    {id: 'full-auto', labelZh: '自动审批 (full-auto)', labelEn: 'Full auto', flag: '', risk: 'elevated'}
  ];
  var saved = cliPerms[cliDraftKey()];
  if (saved === undefined) saved = item?.configuredPermission || 'default';
  if (!perms.some(p => p.id === saved)) saved = 'default';
  var disabledAttr = (!item || state.role !== 'operator') ? ' disabled' : '';
  return '<div class="field"><label for="wb-perm">' + cliText('CLI 执行权限', 'Permission mode') + '</label>' +
    '<select id="wb-perm"' + disabledAttr + '>' +
    perms.map(p => '<option value="' + esc(p.id) + '"' + (p.id === saved ? ' selected' : '') + '>' +
      esc(cliText(p.labelZh || p.id, p.labelEn || p.id)) + '</option>').join('') +
    '</select><div class="dim" id="wb-perm-hint" style="font-size:11px;margin-top:3px"></div></div>';
}

function cliRenderPermHint() {
  var hintEl = $('wb-perm-hint');
  var sel = $('wb-perm');
  if (!hintEl || !sel) return;
  var item = currentHarness();
  var perms = item?.capabilities?.permissions || [];
  var chosen = perms.find(p => p.id === sel.value);
  var text = '';
  if (item && !item.supportsExec) {
    text = cliText('IDE/API 仅支持 Handoff / Dry Run 交接', 'IDE/API uses Handoff / Dry Run');
  } else if (chosen && chosen.flag) {
    text = cliText('实际参数: ', 'CLI flag: ') + chosen.flag;
  } else {
    text = cliText('使用该客户端配置文件的默认权限策略', 'Uses the client config default permission policy');
  }
  if (chosen && chosen.risk === 'danger') {
    text += cliText(' · 高风险：跳过确认或沙箱限制', ' · High risk: skips confirmation or sandbox');
    hintEl.style.color = '#fb7185';
  } else if (chosen && chosen.risk === 'elevated') {
    hintEl.style.color = '#f59e0b';
  } else {
    hintEl.style.color = '';
  }
  hintEl.textContent = text;
}

function cliModelControls() {
  return '<label for="wb-model-list">' + cliText('执行模型', 'Execution model') + '</label>' +
    '<select id="wb-model-list"></select>' +
    '<input id="wb-model" aria-label="' + cliText('自定义模型 ID', 'Custom model ID') +
    '" placeholder="' + cliText('输入模型 ID', 'Enter model ID') + '" hidden>' +
    '<div class="actions" style="margin-top:5px"><button id="wb-load-models" class="btn sm" type="button">' +
    cliText('刷新可选模型', 'Refresh models') + '</button><span id="wb-inline-install"></span></div>' +
    '<div class="dim" id="wb-model-source" aria-live="polite"></div>' +
    '<div class="field" style="margin-top:8px"><label for="wb-effort">' +
    cliText('模型档位 / 推理深度', 'Model tier / effort') + '</label>' +
    '<select id="wb-effort"></select>' +
    '<div class="dim" id="wb-effort-hint" style="font-size:11px;margin-top:3px"></div></div>';
}

function cliRenderEffort() {
  var sel = $('wb-effort');
  var hintEl = $('wb-effort-hint');
  if (!sel || !hintEl) return;
  var item = currentHarness();
  var caps = item?.capabilities || {};
  var record = cliModels[cliModelKey()];
  var selectedModel = cliSelectedModel() || item?.effectiveModel || '';
  var modelMeta = (record?.models || []).find(m => m.id === selectedModel);
  if (!caps.supportsEffort) {
    sel.innerHTML = '<option value="">' + esc(cliText('由模型变体 / 客户端决定', 'Managed by model / client')) + '</option>';
    sel.value = '';
    sel.disabled = true;
    hintEl.textContent = cliText(caps.effortHintZh || '当前客户端不单独设置档位', caps.effortHintEn || 'Tier is controlled by model/client');
    if (window.uiSelectSync) window.uiSelectSync(sel);
    return;
  }
  var hid = String(item?.id || '').toLowerCase();
  var modelUnsupported = Boolean(selectedModel && (
    modelMeta?.supportsEffort === false ||
    (hid === 'agy' && (/orchestrator/i.test(selectedModel) || /-(low|medium|high|xhigh|max)$/i.test(selectedModel))) ||
    (hid === 'claude-code' && /haiku/i.test(selectedModel)) ||
    (hid === 'opencode' && selectedModel.indexOf('#') >= 0)
  ));
  if (modelUnsupported) {
    var isEmbedded = modelMeta?.effortReason === 'embedded' ||
      (hid === 'agy' && /-(low|medium|high|xhigh|max)$/i.test(selectedModel)) ||
      (hid === 'opencode' && selectedModel.indexOf('#') >= 0);
    var naLbl = isEmbedded
      ? cliText('模型名称已内置档位', 'Tier embedded in model')
      : cliText('该模型不支持 --effort', 'Not supported by this model');
    sel.innerHTML = '<option value="">' + esc(naLbl) + '</option>';
    sel.dataset.optSig = '';
    sel.value = '';
    sel.disabled = true;
    hintEl.textContent = isEmbedded
      ? cliText('当前模型名称已包含档位/变体后缀，调用时不会再传额外档位', 'Selected model already includes a tier/variant; extra effort is omitted.')
      : cliText('所选模型不支持 --effort，调用时自动省略', 'Selected model does not support --effort; omitted automatically.');
    if (window.uiSelectSync) window.uiSelectSync(sel);
    return;
  }
  var fallbackModelEfforts = null;
  if (!(modelMeta?.efforts && modelMeta.efforts.length) && selectedModel) {
    if (hid === 'claude-code' && /sonnet/i.test(selectedModel)) fallbackModelEfforts = ['low', 'medium', 'high', 'max'];
    else if (hid === 'codex' && /luna/i.test(selectedModel)) fallbackModelEfforts = ['low', 'medium', 'high', 'xhigh', 'max'];
  }
  var effortList = (modelMeta?.efforts && modelMeta.efforts.length)
    ? modelMeta.efforts
    : (fallbackModelEfforts || caps.defaultEfforts || []).map(x => ({id: x, label: x}));
  var defEffort = modelMeta?.defaultEffort || '';
  var defLabel = defEffort
    ? cliText('客户端默认 (' + defEffort + ')', 'Client default (' + defEffort + ')')
    : cliText('客户端默认档位', 'Client default tier');
  var opts = [{value: '', label: defLabel}];
  var seen = {'': true};
  effortList.forEach(e => {
    if (!e || !e.id || seen[e.id]) return;
    seen[e.id] = true;
    var lbl = e.description ? (e.label + ' · ' + e.description) : e.label;
    opts.push({value: e.id, label: lbl});
  });
  var saved = cliEfforts[cliDraftKey()];
  if (saved === undefined) saved = item?.configuredEffort || '';
  if (saved && !seen[saved]) saved = '';
  var sig = JSON.stringify(opts);
  if (sel.dataset.optSig !== sig) {
    sel.innerHTML = opts.map(o => '<option value="' + esc(o.value) + '">' + esc(o.label) + '</option>').join('');
    sel.dataset.optSig = sig;
  }
  sel.value = saved;
  sel.disabled = !item || state.role !== 'operator';
  var hint = cliText(caps.effortHintZh || '', caps.effortHintEn || '');
  if (sel.value && caps.effortFlag) {
    hint += ' · ' + caps.effortFlag.replace('<level>', sel.value).replace('<variant>', sel.value).replace('<档位>', sel.value);
  }
  hintEl.textContent = hint;
  if (window.uiSelectSync) window.uiSelectSync(sel);
}

function cliRenderModels() {
  var list = $('wb-model-list');
  if (!list) return;
  if (list.options.length === 0) {
    cliModelSelectOpen = false;
    cliPendingModelsRender = false;
  }
  var load = $('wb-load-models');
  var source = $('wb-model-source');
  var inlineInst = $('wb-inline-install');
  var record = cliModels[cliModelKey()];
  var input = $('wb-model');
  var item = currentHarness();
  var usable = !!(item && item.available && state.role === 'operator');
  var execPill = document.querySelector('[data-exec-mode="exec"]');
  if (execPill && item) {
    execPill.disabled = !item.supportsExec;
    if (!item.supportsExec && state.execMode === 'exec') {
      state.execMode = 'handoff';
      execPill.classList.remove('active');
      document.querySelector('[data-exec-mode="handoff"]')?.classList.add('active');
    }
  }
  if (inlineInst) {
    if (item && item.kind === 'cli' && !item.available && state.role === 'operator' && item.install?.canInstall) {
      inlineInst.innerHTML = '<button type="button" class="btn sm primary" data-cli-install="' + esc(item.id) + '"' +
        (cliInstalls[item.id] ? ' disabled' : '') + '>' +
        (cliInstalls[item.id] ? cliText('安装中…', 'Installing…') : cliText('一键安装此 CLI', 'Install CLI')) + '</button>';
    } else {
      inlineInst.innerHTML = '';
    }
  }
  var options = (record?.models || []).slice();
  var fallbackModel = item?.detectedModel || item?.defaultModel || '';
  if (fallbackModel && !options.some(m => m.id === fallbackModel)) {
    options.unshift({id: fallbackModel, label: fallbackModel});
  }
  var saved = item?.configuredModel || '';
  var draft = cliDrafts[cliDraftKey()] || {choice: saved, custom: ''};
  load.disabled = !usable || !!record?.pending;
  list.disabled = !item || state.role !== 'operator';
  $('wb-save-model').disabled = list.disabled;
  var defaultLabel = fallbackModel
    ? cliText('使用默认模型 (' + fallbackModel + ')', 'Use default model (' + fallbackModel + ')')
    : cliText('使用默认模型', 'Use default model');
  var optItems = [{value: '', label: defaultLabel}];
  var seen = Object.create(null);
  seen[''] = true;
  if (saved && !options.some(m => m.id === saved)) {
    optItems.push({value: saved, label: cliText('已保存 · ', 'Saved · ') + saved});
    seen[saved] = true;
  }
  if (draft.choice && draft.choice !== customModelOption && !seen[draft.choice] && !options.some(m => m.id === draft.choice)) {
    optItems.push({value: draft.choice, label: draft.choice});
    seen[draft.choice] = true;
  }
  options.forEach(m => {
    if (seen[m.id]) return;
    seen[m.id] = true;
    optItems.push({value: m.id, label: m.label === m.id ? m.id : m.label + ' · ' + m.id});
  });
  optItems.push({value: customModelOption, label: cliText('输入自定义模型 ID', 'Enter a custom model ID')});
  var optSig = JSON.stringify(optItems);
  input.hidden = draft.choice !== customModelOption;
  input.value = draft.custom;
  var labels = {
    cli: cliText('CLI 返回的目录', 'CLI catalog'),
    ide: cliText('IDE 本地状态/配置识别', 'IDE local state/config'),
    state: cliText('IDE 状态文件识别', 'IDE state file'),
    session: cliText('本地会话历史识别', 'Local session history'),
    config: cliText('本地配置文件识别', 'Local config file'),
    aliases: cliText('官方别名，具体可用性由客户端验证', 'Official aliases, availability checked by the client'),
    catalog: cliText('支持目录，账号权限由供应商验证', 'Supported catalog, account access checked by provider'),
    authRequired: cliText('客户端未登录，请先在终端完成认证', 'Client not logged in. Authenticate in terminal first.'),
    empty: cliText('未探测到可用模型，可保留默认或手动输入', 'No models discovered. Use default or enter custom ID.'),
    probeFailed: cliText('模型探测失败，请检查客户端登录或配置', 'Model probe failed. Check client login or configuration.')
  };
  if (list.dataset.optSig !== optSig) {
    if (cliModelSelectOpen && list.options.length > 0) {
      cliPendingModelsRender = true;
      source.textContent = cliText('已发现 ' + options.length + ' 个模型，收起下拉后自动更新',
        'Discovered ' + options.length + ' models; will update after closing');
      return;
    }
    list.innerHTML = optItems.map(o => '<option value="' + esc(o.value) + '">' + esc(o.label) + '</option>').join('');
    list.dataset.optSig = optSig;
    list.value = draft.choice;
    cliPendingModelsRender = false;
  } else if (list.value !== draft.choice) {
    list.value = draft.choice;
  }
  source.textContent = record?.pending ? cliText('正在探测…', 'Discovering…') :
    [record?.version, record?.error || labels[record?.modelCatalogSource]].filter(Boolean).join(' · ');
  cliRenderEffort();
  cliRenderPermHint();
}

async function cliLoadModels(refresh) {
  var key = cliModelKey();
  var item = currentHarness();
  if (!item?.available || state.role !== 'operator' ||
      cliModels[key]?.pending || (!refresh && cliModels[key])) return;
  cliModels[key] = {pending: true};
  cliRenderModels();
  var res = await postBoard('harnesses/models', {harness: item.id, cwd: $('wb-cwd')?.value || '', refresh}, 40000);
  cliModels[key] = res.ok ? res.body : {error: res.body?.error || cliText('无法探测模型', 'Unable to discover models')};
  if (key === cliModelKey()) cliRenderModels();
}

async function cliSaveModel() {
  var harness = state.targetHarness;
  var key = cliDraftKey();
  var model = cliSelectedModel();
  if ($('wb-model-list').value === customModelOption && !model) {
    logOp(cliText('请先输入自定义模型 ID', 'Enter a custom model ID first'), true);
    $('wb-model').focus();
    return;
  }
  var res = await postBoard('harnesses/config', {
    harness,
    model,
    effort: cliSelectedEffort(),
    permissionMode: cliSelectedPermission(),
    agent: operator()
  });
  if (!res.ok) {
    logOp(res.body?.error || t('workbench.modelSaveFailed'), true);
    return;
  }
  state.harnesses.items = res.body.items || state.harnesses.items;
  delete cliDrafts[key];
  delete cliEfforts[key];
  delete cliPerms[key];
  cliRenderModels();
  renderHarnessCatalog();
  logOp(t('workbench.modelSaved') + ' · ' + harness);
}

async function cliCheckUpdates(id, force) {
  if (id) {
    if (cliCheckingUpdates[id]) return;
    cliCheckingUpdates[id] = true;
  } else {
    if (cliCheckAllBusy) return;
    cliCheckAllBusy = true;
    var allBtn = $('btn-check-all-updates');
    if (allBtn) {
      allBtn.disabled = true;
      allBtn.textContent = cliText('正在检查更新…', 'Checking updates…');
    }
  }
  renderHarnessCatalog();
  var res = await postBoard('harnesses/check-updates', {harness: id || '', force: !!force}, 30000);
  if (id) {
    delete cliCheckingUpdates[id];
  } else {
    cliCheckAllBusy = false;
    var allBtn2 = $('btn-check-all-updates');
    if (allBtn2) {
      allBtn2.disabled = false;
      allBtn2.textContent = cliText('检查全部 CLI 更新', 'Check all CLI updates');
    }
  }
  if (res.ok && res.body?.items) {
    Object.keys(res.body.items).forEach(k => {
      cliUpdates[k] = res.body.items[k];
    });
    logOp(id ? (res.body.items[id]?.message || cliText('检查更新完成', 'Update check done'))
      : cliText('已完成全部 CLI 版本检查', 'Checked all CLI versions'));
  } else {
    logOp(res.body?.error || cliText('检查更新失败', 'Update check failed'), true);
  }
  renderHarnessCatalog();
}

async function cliUpdate(id) {
  if (cliUpdateJobs[id]) return;
  cliUpdateJobs[id] = true;
  renderHarnessCatalog();
  var res = await postBoard('harnesses/update', {harness: id});
  while (res.ok && res.body.status === 'running') {
    await new Promise(resolve => setTimeout(resolve, 1500));
    res = await postBoard('harnesses/update', {harness: id, statusOnly: true});
  }
  delete cliUpdateJobs[id];
  var success = res.ok && res.body.status === 'succeeded';
  if (success && res.body?.update) {
    cliUpdates[id] = res.body.update;
  }
  logOp(success ? cliText('更新完成' + (res.body?.version ? ' · 当前 ' + res.body.version : ''),
    'Updated' + (res.body?.version ? ' · ' + res.body.version : ''))
    : (res.body?.error || cliText('更新失败，请查看官方说明', 'Update failed. See official guide.')), !success);
  if (success) {
    var probe = await postBoard('harnesses/probe', {});
    if (probe.ok) state.harnesses = probe.body;
    cliModels = Object.create(null);
    renderWorkbench();
  }
  renderHarnessCatalog();
}

async function cliLogin(id, opts) {
  if (!id || cliLogins[id]) return;
  cliLogins[id] = true;
  renderHarnessCatalog();
  var res = await postBoard('harnesses/login', {harness: id, cwd: $('wb-cwd')?.value || ''}, 15000);
  delete cliLogins[id];
  renderHarnessCatalog();
  var b = res.body || {};
  if (res.ok && b.ok) {
    var prefix = opts && opts.auto
      ? cliText('首次接入已自动拉起登录终端', 'First-time onboarding launched login terminal')
      : cliText('已拉起登录终端', 'Login terminal launched');
    logOp(prefix + (b.command ? (' · ' + b.command) : ''));
  } else {
    logOp(b.error || cliText('自动发起登录失败，请在终端手动登录', 'Failed to launch login terminal'), true);
  }
}

async function cliInstall(id) {
  if (cliInstalls[id]) return;
  cliInstalls[id] = true;
  renderHarnessCatalog();
  renderWorkbench();
  var res = await postBoard('harnesses/install', {harness: id});
  while (res.ok && res.body.status === 'running') {
    await new Promise(resolve => setTimeout(resolve, 1500));
    res = await postBoard('harnesses/install', {harness: id, statusOnly: true});
  }
  delete cliInstalls[id];
  var success = res.ok && res.body.status === 'succeeded';
  logOp(success ? cliText('安装完成，正在重新探测', 'Installed. Probing again.') :
    res.body?.error || cliText('安装失败，请查看官方说明', 'Install failed. See the official guide.'), !success);
  if (success) {
    delete cliUpdates[id];
    var probe = await postBoard('harnesses/probe', {});
    if (probe.ok) state.harnesses = probe.body;
    cliModels = Object.create(null);
    renderWorkbench();
    var installedItem = ((state.harnesses && state.harnesses.items) || []).find(h => h.id === id);
    if (installedItem && cliNeedsLoginHint(installedItem)) {
      await cliLogin(id, {auto: true});
    }
  }
  renderHarnessCatalog();
}

function cliBind() {
  var probeBtn = $('btn-probe-harnesses');
  if (probeBtn && !$('btn-check-all-updates') && probeBtn.parentElement) {
    var wrap = document.createElement('div');
    wrap.className = 'actions';
    probeBtn.parentElement.insertBefore(wrap, probeBtn);
    wrap.appendChild(probeBtn);
    var checkBtn = document.createElement('button');
    checkBtn.className = 'btn sm';
    checkBtn.type = 'button';
    checkBtn.id = 'btn-check-all-updates';
    checkBtn.textContent = cliText('检查全部 CLI 更新', 'Check all CLI updates');
    wrap.appendChild(checkBtn);
  }
  document.addEventListener('mousedown', function(ev) {
    if (ev.target && ev.target.id === 'wb-model-list') {
      cliModelSelectOpen = true;
    }
  });
  document.addEventListener('keydown', function(ev) {
    if (!ev.target || ev.target.id !== 'wb-model-list') return;
    if (ev.key === 'Escape') {
      cliModelSelectOpen = false;
      cliFlushPending(220);
    } else if (ev.key === ' ' || ev.key === 'ArrowDown' || ev.key === 'ArrowUp' || ev.key === 'F4') {
      cliModelSelectOpen = true;
    }
  });
  document.addEventListener('focusout', function(ev) {
    if (ev.target && ev.target.id === 'wb-model-list') {
      cliModelSelectOpen = false;
    }
    cliFlushPending(220);
  });
  document.addEventListener('input', function(ev) {
    if (ev.target.id === 'wb-model') {
      cliDrafts[cliDraftKey()] = {choice: customModelOption, custom: ev.target.value};
      cliRenderEffort();
    }
    var id = ev.target.getAttribute('data-cli-path');
    if (id) cliPaths[id] = ev.target.value;
  });
  document.addEventListener('change', function(ev) {
    if (ev.target.id === 'wb-model-list') {
      cliModelSelectOpen = false;
      var custom = ev.target.value === customModelOption;
      cliDrafts[cliDraftKey()] = {choice: ev.target.value, custom: custom ? $('wb-model').value : ''};
      cliRenderModels();
      if (custom) $('wb-model').focus();
      cliFlushPending(250);
    }
    if (ev.target.id === 'wb-effort') {
      cliEfforts[cliDraftKey()] = ev.target.value;
      cliRenderEffort();
    }
    if (ev.target.id === 'wb-cwd') {
      cliWorktrees[state.selectedTaskId] = ev.target.value;
      cliRenderModels();
      cliLoadModels(false);
    }
    if (ev.target.id === 'wb-perm') {
      cliPerms[cliDraftKey()] = ev.target.value;
      cliRenderPermHint();
    }
  });
  document.addEventListener('click', async function(ev) {
    if (ev.target.id === 'wb-load-models') return cliLoadModels(true);
    if (ev.target.id === 'btn-check-all-updates') return cliCheckUpdates('', true);
    var chk = ev.target.closest('[data-cli-check-update]');
    if (chk) return cliCheckUpdates(chk.getAttribute('data-cli-check-update'), true);
    var upd = ev.target.closest('[data-cli-update]');
    if (upd) return cliUpdate(upd.getAttribute('data-cli-update'));
    var inst = ev.target.closest('[data-cli-install]');
    if (inst) return cliInstall(inst.getAttribute('data-cli-install'));
    var loginBtn = ev.target.closest('[data-cli-login]');
    if (loginBtn) return cliLogin(loginBtn.getAttribute('data-cli-login'));
    var save = ev.target.closest('[data-cli-save]');
    if (!save) return;
    var id = save.getAttribute('data-cli-save');
    var path = save.closest('details').querySelector('input').value.trim();
    var res = await postBoard('harnesses/config', {harness: id, binaryPath: path});
    if (res.ok) {
      state.harnesses.items = res.body.items;
      cliModels = Object.create(null);
      delete cliPaths[id];
      delete cliUpdates[id];
      renderHarnessCatalog();
      renderWorkbench();
      logOp(path ? cliText('CLI 路径已验证并保存', 'CLI path verified and saved') :
        cliText('已恢复自动发现 CLI', 'Automatic CLI discovery restored'));
    } else {
      logOp(res.body?.error || cliText('无法验证 CLI 路径', 'Unable to verify CLI path'), true);
    }
  });
}
