/* AllHarness Supernova · 默认超级主理人前端大脑工作台与防删锁定组件 */
(function(){
'use strict';

var SUPERNOVA_ID = 'supernova-default-lead';
var state = { tab: 'god', stats: null, modalEl: null, escHandler: null, reqSeq: 0, evoPollTimer: null };

function stopEvoPoll(){
  if(state.evoPollTimer){
    clearInterval(state.evoPollTimer);
    state.evoPollTimer = null;
  }
}

function esc(s){
  return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
    return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
  });
}

function isZh(){
  return typeof window.state === 'undefined' || window.state.lang !== 'en';
}

function tr(zh, en){
  return isZh() ? zh : en;
}

function isSupernova(expert){
  if(!expert) return false;
  if(typeof expert === 'string') return expert === SUPERNOVA_ID;
  return expert.id === SUPERNOVA_ID || !!expert.supernova;
}

function defaultLeadId(experts, fallbackId){
  var list = Array.isArray(experts) ? experts : [];
  var sn = list.find(function(e){ return e && e.enabled !== false && e.role === 'lead' && isSupernova(e); });
  return (sn && sn.id) || fallbackId || '';
}

function apiReq(path, body, timeoutMs){
  var url = '/_board/api/collaboration/supernova' + path;
  var reqHeaders = typeof headers === 'function'
    ? headers({'Content-Type':'application/json'})
    : {'Content-Type':'application/json'};
  if(!reqHeaders['X-Maintenance-Key']){
    var k = (typeof KEY !== 'undefined' && KEY) || window.__BOARD_KEY__ || window.BOARD_KEY || '';
    if(k) reqHeaders['X-Maintenance-Key'] = k;
  }
  var ms = Number(timeoutMs || 25000);
  var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
  var timer = ctrl ? setTimeout(function(){ ctrl.abort(); }, ms) : null;
  var opts = {
    method: body ? 'POST' : 'GET',
    headers: reqHeaders
  };
  if(ctrl) opts.signal = ctrl.signal;
  if(body) opts.body = JSON.stringify(body);
  return fetch(url, opts).then(function(r){
    if(timer) clearTimeout(timer);
    return r.json().then(function(d){
      if(!r.ok || (d && d.ok === false)) throw new Error((d && d.error) || ('HTTP ' + r.status));
      return d;
    });
  }).catch(function(err){
    if(timer) clearTimeout(timer);
    if(err && err.name === 'AbortError') throw new Error(tr('请求超时，请检查网关状态后重试', 'Request timed out'));
    throw err;
  });
}

function fmtTime(ts){
  if(!ts) return '-';
  try{ return new Date(Number(ts) * 1000).toLocaleString(); }catch(_){ return '-'; }
}

function notify(msg){
  if(typeof window.toast === 'function'){ window.toast(msg); return; }
  var el = document.getElementById('mas-sn-toast');
  if(el){ el.textContent = msg; el.hidden = false; setTimeout(function(){ el.hidden = true; }, 2600); }
}

function enhanceConversationHeader(room){
  var actions = document.querySelector('#mas-conversation .mas-head-actions');
  if(!actions) return;
  var existing = document.getElementById('mas-sn-open-brain');
  if(!existing){
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'mas-sn-open-brain';
    btn.className = 'btn sm mas-sn-btn';
    btn.title = tr('打开 Supernova 跨群上帝视角记忆与超进化大脑', 'Open Supernova God-View Memory & Evolution Brain');
    btn.innerHTML = '<span class="mas-sn-star" aria-hidden="true">✦</span><span>Supernova</span><span id="mas-sn-pending-badge" class="mas-sn-badge" hidden>0</span>';
    btn.onclick = function(){ openBrainModal('god'); };
    var memBtn = document.getElementById('mas-mem-pill');
    if(memBtn && memBtn.parentNode === actions){
      actions.insertBefore(btn, memBtn);
    } else {
      actions.appendChild(btn);
    }
  }
  apiReq('/status').then(function(res){
    state.stats = res.stats || null;
    var badge = document.getElementById('mas-sn-pending-badge');
    if(badge && state.stats){
      var pending = Number(state.stats.pendingConfirm || 0);
      badge.textContent = String(pending);
      badge.hidden = pending <= 0;
    }
  }).catch(function(){});
}

function enhanceExpertForm(expert){
  if(!isSupernova(expert)) return;
  var roleSel = document.getElementById('mas-role');
  if(roleSel) roleSel.disabled = true;
  var enChk = document.getElementById('mas-enabled');
  if(enChk) enChk.disabled = true;
  var archBtn = document.querySelector('#mas-expert-form [data-mas="archive-expert"]');
  if(archBtn){
    var lockPill = document.createElement('span');
    lockPill.className = 'mas-sn-lock-pill';
    lockPill.innerHTML = '<span aria-hidden="true">✦</span>' + esc(tr('系统默认主理人 · 不可删除', 'System Default Lead · Immutable'));
    archBtn.parentNode.replaceChild(lockPill, archBtn);
  }
  var heroActions = document.querySelector('#mas-hero-card .mas-hero-actions');
  if(heroActions && !document.getElementById('mas-sn-hero-brain')){
    var b = document.createElement('button');
    b.type = 'button';
    b.id = 'mas-sn-hero-brain';
    b.className = 'btn sm mas-sn-btn';
    b.innerHTML = '<span class="mas-sn-star">✦</span>' + esc(tr('打开 Supernova 大脑', 'Open Supernova Brain'));
    b.onclick = function(){ openBrainModal('core'); };
    heroActions.appendChild(b);
  }
}

function closeBrainModal(){
  stopEvoPoll();
  state.reqSeq++;
  if(state.escHandler){
    document.removeEventListener('keydown', state.escHandler);
    state.escHandler = null;
  }
  if(state.modalEl && state.modalEl.parentNode){
    state.modalEl.parentNode.removeChild(state.modalEl);
  }
  state.modalEl = null;
}

function openBrainModal(initialTab){
  closeBrainModal();
  if(initialTab) state.tab = initialTab;
  var wrap = document.createElement('div');
  wrap.className = 'mas-sn-modal-backdrop';
  wrap.innerHTML =
    '<div class="mas-sn-modal" role="dialog" aria-modal="true" aria-label="Supernova Brain">'
    + '<div class="mas-sn-head"><div class="mas-sn-head-title"><span class="mas-sn-star">✦</span><h3>' + esc(tr('Supernova 超级个人助手大脑中枢', 'Supernova Brain & Evolution Console')) + '</h3><span class="mas-sn-pill">God-View · Hermes + Flow</span></div>'
    + '<div style="display:flex;align-items:center;gap:8px;"><span id="mas-sn-toast" class="mas-sn-chip is-ok" hidden></span><button type="button" class="btn sm" id="mas-sn-close">' + esc(tr('关闭', 'Close')) + '</button></div></div>'
    + '<div class="mas-sn-tabs">'
    + tabBtn('god', tr('上帝视角检索', 'God-View Search'))
    + tabBtn('core', tr('核心记忆与画像', 'Core & Honcho Profile'))
    + tabBtn('mem', tr('长时记忆与安全门', 'Long-Term & Safety'))
    + tabBtn('corr', tr('纠错与排错题本', 'Corrections & Lessons'))
    + tabBtn('evo', tr('夜间超进化引擎', 'Nightly Super-Evolution'))
    + '</div>'
    + '<div class="mas-sn-body" id="mas-sn-body"><p class="mas-sn-muted">' + esc(tr('正在加载大脑状态…', 'Loading brain state…')) + '</p></div>'
    + '</div>';
  wrap.addEventListener('click', function(e){
    if(e.target === wrap) closeBrainModal();
    var tb = e.target.closest('[data-sn-tab]');
    if(tb){
      state.tab = tb.getAttribute('data-sn-tab');
      wrap.querySelectorAll('.mas-sn-tab').forEach(function(n){ n.classList.toggle('is-active', n === tb); });
      renderTab();
    }
  });
  wrap.querySelector('#mas-sn-close').onclick = closeBrainModal;
  state.escHandler = function(e){ if(e.key === 'Escape') closeBrainModal(); };
  document.addEventListener('keydown', state.escHandler);
  document.body.appendChild(wrap);
  state.modalEl = wrap;
  renderTab();
}

function tabBtn(id, label){
  return '<button type="button" class="mas-sn-tab' + (state.tab === id ? ' is-active' : '') + '" data-sn-tab="' + id + '">' + esc(label) + '</button>';
}

function renderTab(){
  stopEvoPoll();
  state.reqSeq++;
  var body = document.getElementById('mas-sn-body');
  if(!body) return;
  if(state.tab === 'god') renderGodTab(body);
  else if(state.tab === 'core') renderCoreTab(body);
  else if(state.tab === 'mem') renderMemTab(body);
  else if(state.tab === 'corr') renderCorrTab(body);
  else renderEvoTab(body);
}

function renderGodTab(body){
  body.innerHTML =
    '<div class="mas-sn-search-row"><input id="mas-sn-god-q" type="text" placeholder="' + esc(tr('跨所有群聊、记忆与归档结论极速检索（如：回测指标 / 网关发布 / 用户偏好）…', 'Search across all rooms, memories & archives…')) + '"><button type="button" class="btn sm primary" id="mas-sn-god-go">' + esc(tr('上帝视角检索', 'God Search')) + '</button></div>'
    + '<div id="mas-sn-god-res"></div>';
  var go = function(){
    var q = (document.getElementById('mas-sn-god-q') || {}).value || '';
    apiReq('/god-search?q=' + encodeURIComponent(q)).then(function(d){
      var box = document.getElementById('mas-sn-god-res');
      if(!box) return;
      var html = '';
      if(d.hits && d.hits.length){
        html += '<h4>' + esc(tr('命中片段（' + d.hits.length + '）', 'Matched Snippets (' + d.hits.length + ')')) + '</h4><div class="mas-sn-grid-2">'
          + d.hits.map(function(h){
            return '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(h.title) + '</span><span class="mas-sn-chip">' + esc(h.kind) + ' · ' + h.score + '</span></div>'
              + '<div class="mas-sn-muted">' + esc(h.roomName) + ' · ' + esc(h.sender) + '</div>'
              + '<div style="font-size:12px;line-height:1.5;">' + esc(h.snippet) + '</div></div>';
          }).join('') + '</div>';
      } else if(q.trim()){
        html += '<p class="mas-sn-muted">' + esc(tr('未命中匹配内容。', 'No matching results.')) + '</p>';
      }
      html += '<h4 style="margin-top:8px;">' + esc(tr('全群聊上帝视角摘要目录', 'All Rooms Digest')) + '</h4><div class="mas-sn-grid-2">'
        + (d.roomDigests || []).map(function(r){
          return '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(r.roomName) + '</span><span class="mas-sn-chip">' + esc(r.latestStatus || 'idle') + '</span></div>'
            + (r.memorySummary ? '<div style="font-size:12px;">' + esc(r.memorySummary) + '</div>' : '')
            + (r.latestObjective ? '<div class="mas-sn-muted">' + esc(tr('最近任务：', 'Latest: ') + r.latestObjective) + '</div>' : '')
            + '</div>';
        }).join('') + '</div>';
      box.innerHTML = html;
    }).catch(function(e){ notify(e.message); });
  };
  document.getElementById('mas-sn-god-go').onclick = go;
  document.getElementById('mas-sn-god-q').onkeydown = function(e){ if(e.key === 'Enter') go(); };
  go();
}

function renderCoreTab(body){
  apiReq('/memory').then(function(d){
    var blocks = d.coreBlocks || [];
    var fields = d.profileFields || [];
    body.innerHTML =
      '<h4>' + esc(tr('六块核心记忆（每块上限 1000 字；soul/agent 仅手动编辑）', '6 Core Memory Blocks (1000 chars each; soul/agent manual-only)')) + '</h4>'
      + '<div class="mas-sn-grid-2">' + blocks.map(function(b){
        return '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(b.label) + ' (' + esc(b.key) + ')</span><span class="mas-sn-chip">' + b.chars + ' / ' + b.budget + (b.manual ? ' · 手写保护' : '') + '</span></div>'
          + '<textarea rows="3" data-sn-core-text="' + esc(b.key) + '">' + esc(b.content) + '</textarea>'
          + '<div><button type="button" class="btn sm" data-sn-save-core="' + esc(b.key) + '">' + esc(tr('保存此块', 'Save Block')) + '</button></div></div>';
      }).join('') + '</div>'
      + '<h4>' + esc(tr('Honcho 结构化用户画像字段（[锁] 不可被自动反思覆写）', 'Honcho Structured Profile Fields ([Locked] protected)')) + '</h4>'
      + '<div class="mas-sn-card"><div class="mas-sn-search-row">'
      + '<input id="sn-pf-key" type="text" placeholder="key (e.g. role / stack)">'
      + '<input id="sn-pf-label" type="text" placeholder="' + esc(tr('中文名', 'Label')) + '">'
      + '<input id="sn-pf-val" type="text" placeholder="' + esc(tr('取值', 'Value')) + '">'
      + '<label style="display:flex;align-items:center;gap:4px;font-size:12px;white-space:nowrap;"><input id="sn-pf-lock" type="checkbox" checked>' + esc(tr('锁定', 'Lock')) + '</label>'
      + '<button type="button" class="btn sm primary" id="sn-pf-add">' + esc(tr('保存字段', 'Save Field')) + '</button></div>'
      + '<div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:6px;">' + (fields.length ? fields.map(function(f){
        return '<span class="mas-sn-chip' + (f.locked ? ' is-lock' : '') + '">' + esc(f.label) + '=' + esc(f.value) + (f.locked ? ' [锁]' : '') + ' <button type="button" data-sn-del-pf="' + esc(f.key) + '" style="border:none;background:none;color:inherit;cursor:pointer;">×</button></span>';
      }).join('') : '<span class="mas-sn-muted">' + esc(tr('暂无画像字段', 'No profile fields yet')) + '</span>') + '</div></div>';

    body.querySelectorAll('[data-sn-save-core]').forEach(function(btn){
      btn.onclick = function(){
        var k = btn.getAttribute('data-sn-save-core');
        var ta = body.querySelector('[data-sn-core-text="' + k + '"]');
        apiReq('/core/save', {key: k, content: ta ? ta.value : ''}).then(function(){
          notify(tr('核心记忆块已保存', 'Core block saved'));
          renderCoreTab(body);
        }).catch(function(e){ notify(e.message); });
      };
    });
    document.getElementById('sn-pf-add').onclick = function(){
      apiReq('/profile/save', {
        key: document.getElementById('sn-pf-key').value,
        label: document.getElementById('sn-pf-label').value,
        value: document.getElementById('sn-pf-val').value,
        locked: document.getElementById('sn-pf-lock').checked
      }).then(function(){ notify(tr('画像字段已保存', 'Profile field saved')); renderCoreTab(body); }).catch(function(e){ notify(e.message); });
    };
    body.querySelectorAll('[data-sn-del-pf]').forEach(function(btn){
      btn.onclick = function(){
        apiReq('/profile/delete', {key: btn.getAttribute('data-sn-del-pf')}).then(function(){ renderCoreTab(body); }).catch(function(e){ notify(e.message); });
      };
    });
  }).catch(function(e){ body.innerHTML = '<p class="mas-sn-muted">' + esc(e.message) + '</p>'; });
}

function renderMemTab(body){
  apiReq('/memory').then(function(d){
    var pending = d.pendingConfirm || [];
    var mems = d.memories || [];
    body.innerHTML =
      '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(tr('新增跨群长时记忆（自动过 2 级安全门）', 'Add Long-Term Memory (2-Tier Safety Gate)')) + '</span></div>'
      + '<div class="mas-sn-search-row"><select id="sn-mem-kind" style="max-width:140px;"><option value="fact">fact</option><option value="preference">preference</option><option value="decision">decision</option><option value="knowledge">knowledge</option><option value="project_context">project_context</option><option value="goal">goal</option></select>'
      + '<input id="sn-mem-title" type="text" placeholder="' + esc(tr('标题', 'Title')) + '"><input id="sn-mem-content" type="text" placeholder="' + esc(tr('记忆正文', 'Content')) + '">'
      + '<button type="button" class="btn sm primary" id="sn-mem-add">' + esc(tr('写入记忆', 'Save')) + '</button></div></div>'
      + (pending.length ? ('<h4>' + esc(tr('待人工仲裁（安全门拦截可疑注入）', 'Pending Safety Arbitration')) + '</h4><div class="mas-sn-grid-2">' + pending.map(function(m){
        return '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(m.title) + '</span><span class="mas-sn-chip is-warn">needs_confirm</span></div>'
          + '<div style="font-size:12px;">' + esc(m.content) + '</div>'
          + '<div style="display:flex;gap:6px;"><button type="button" class="btn sm primary" data-sn-rev="' + esc(m.id) + '" data-dec="approve">' + esc(tr('批准', 'Approve')) + '</button>'
          + '<button type="button" class="btn sm" data-sn-rev="' + esc(m.id) + '" data-dec="reject">' + esc(tr('拒绝', 'Reject')) + '</button></div></div>';
      }).join('') + '</div>') : '')
      + '<h4>' + esc(tr('活跃长时记忆（' + mems.length + '）', 'Active Long-Term Memories (' + mems.length + ')')) + '</h4>'
      + '<div class="mas-sn-grid-2">' + mems.slice(0, 24).map(function(m){
        return '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(m.title) + '</span><span class="mas-sn-chip">' + esc(m.kind) + ' · imp ' + m.importance + '</span></div>'
          + '<div style="font-size:12px;">' + esc(m.content) + '</div>'
          + '<div class="mas-sn-muted">' + esc(m.sourceRoomName || '全局') + ' · hits ' + m.hitCount + ' <button type="button" class="btn sm" data-sn-rev="' + esc(m.id) + '" data-dec="archive">' + esc(tr('归档', 'Archive')) + '</button></div></div>';
      }).join('') + '</div>';

    document.getElementById('sn-mem-add').onclick = function(){
      apiReq('/memory/save', {
        kind: document.getElementById('sn-mem-kind').value,
        title: document.getElementById('sn-mem-title').value,
        content: document.getElementById('sn-mem-content').value
      }).then(function(r){
        notify(r.memory && r.memory.rejected ? tr('安全门拒绝写入：' + r.memory.reason, 'Rejected: ' + r.memory.reason) : tr('记忆已写入', 'Memory saved'));
        renderMemTab(body);
      }).catch(function(e){ notify(e.message); });
    };
    body.querySelectorAll('[data-sn-rev]').forEach(function(btn){
      btn.onclick = function(){
        apiReq('/memory/review', {id: btn.getAttribute('data-sn-rev'), decision: btn.getAttribute('data-dec')}).then(function(){ renderMemTab(body); }).catch(function(e){ notify(e.message); });
      };
    });
  }).catch(function(e){ body.innerHTML = '<p class="mas-sn-muted">' + esc(e.message) + '</p>'; });
}

function renderCorrTab(body){
  apiReq('/corrections').then(function(d){
    var corrs = d.corrections || [];
    var lessons = d.errorLessons || [];
    body.innerHTML =
      '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(tr('添加用户纠错硬规则（累计 ≥3 次自动升级核心规则块）', 'Add User Correction Rule (≥3 times escalates to core rules)')) + '</span></div>'
      + '<div class="mas-sn-search-row"><input id="sn-corr-topic" type="text" style="max-width:180px;" placeholder="' + esc(tr('主题 (如 回答语言)', 'Topic')) + '"><input id="sn-corr-rule" type="text" placeholder="' + esc(tr('以后必须遵守的规则', 'Rule to follow')) + '">'
      + '<button type="button" class="btn sm primary" id="sn-corr-add">' + esc(tr('保存规则', 'Save Rule')) + '</button></div></div>'
      + '<h4>' + esc(tr('活跃纠错规则（' + corrs.length + '）', 'Active Correction Rules (' + corrs.length + ')')) + '</h4>'
      + '<div class="mas-sn-grid-2">' + (corrs.length ? corrs.map(function(c){
        return '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(c.topic) + '</span><span class="mas-sn-chip' + (c.times >= 3 ? ' is-warn' : '') + '">×' + c.times + '</span></div>'
          + '<div style="font-size:12px;">' + esc(c.rule) + '</div>'
          + '<div><button type="button" class="btn sm" data-sn-forget-corr="' + esc(c.id) + '">' + esc(tr('撤销', 'Forget')) + '</button></div></div>';
      }).join('') : '<p class="mas-sn-muted">' + esc(tr('暂无纠错记录', 'No correction rules yet')) + '</p>') + '</div>'
      + '<h4>' + esc(tr('跨会话排错题本（' + lessons.length + '）', 'Cross-Session Error Lessons (' + lessons.length + ')')) + '</h4>'
      + '<div class="mas-sn-grid-2">' + (lessons.length ? lessons.map(function(l){
        return '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(l.toolName) + '</span><span class="mas-sn-chip">' + esc(l.errorCode) + ' · 错' + l.occurrences + '/修' + l.recoveries + '</span></div>'
          + '<div class="mas-sn-muted">' + esc(l.errorPattern) + '</div>'
          + '<input type="text" data-sn-lesson-txt="' + esc(l.signature) + '" value="' + esc(l.fixAdvice || '') + '" placeholder="' + esc(tr('填写已验证的修复建议…', 'Verified fix advice…')) + '">'
          + '<div style="display:flex;gap:6px;"><button type="button" class="btn sm" data-sn-save-lesson="' + esc(l.signature) + '">' + esc(tr('保存修复', 'Save Fix')) + '</button>'
          + '<button type="button" class="btn sm" data-sn-retire-lesson="' + esc(l.signature) + '">' + esc(tr('退休', 'Retire')) + '</button></div></div>';
      }).join('') : '<p class="mas-sn-muted">' + esc(tr('暂无工具排错记录', 'No error lessons yet')) + '</p>') + '</div>';

    document.getElementById('sn-corr-add').onclick = function(){
      apiReq('/corrections/save', {topic: document.getElementById('sn-corr-topic').value, rule: document.getElementById('sn-corr-rule').value})
        .then(function(){ notify(tr('纠错规则已记录', 'Correction saved')); renderCorrTab(body); }).catch(function(e){ notify(e.message); });
    };
    body.querySelectorAll('[data-sn-forget-corr]').forEach(function(btn){
      btn.onclick = function(){ apiReq('/corrections/forget', {id: btn.getAttribute('data-sn-forget-corr')}).then(function(){ renderCorrTab(body); }); };
    });
    body.querySelectorAll('[data-sn-save-lesson]').forEach(function(btn){
      btn.onclick = function(){
        var sig = btn.getAttribute('data-sn-save-lesson');
        var inp = body.querySelector('[data-sn-lesson-txt="' + sig + '"]');
        apiReq('/error-lessons/save', {signature: sig, fixAdvice: inp ? inp.value : '', status: 'active'})
          .then(function(){ notify(tr('修复建议已保存', 'Lesson updated')); renderCorrTab(body); }).catch(function(e){ notify(e.message); });
      };
    });
    body.querySelectorAll('[data-sn-retire-lesson]').forEach(function(btn){
      btn.onclick = function(){
        apiReq('/error-lessons/save', {signature: btn.getAttribute('data-sn-retire-lesson'), status: 'retired'}).then(function(){ renderCorrTab(body); });
      };
    });
  }).catch(function(e){ body.innerHTML = '<p class="mas-sn-muted">' + esc(e.message) + '</p>'; });
}

function renderEvoTab(body){
  var mySeq = ++state.reqSeq;
  apiReq('/evolution/status').then(function(d){
    if(!state.modalEl || state.tab !== 'evo' || mySeq !== state.reqSeq) return;
    var st = d.stats || {};
    var sc = d.scheduler || {};
    var cfg = sc.config || {};
    var jobs = sc.jobs || {};
    var pendingJobs = Number(jobs.pending || 0) + Number(jobs.running || 0);
    var deadJobs = Number(jobs.dead || 0);
    var runs = sc.recentEvolutionRuns || [];
    var topCaps = d.topCapabilities || {};
    var topMcp = topCaps.mcp || [];
    var topSkills = topCaps.skill || [];
    var schedLabel = sc.healthy
      ? (sc.evoBusy ? tr('进化中', 'Evolving') : tr('心跳健康', 'Healthy'))
      : (sc.running ? tr('心跳异常', 'Stale') : tr('待机', 'Idle'));
    var hotHtml = '<div class="mas-sn-grid-2">'
      + '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(tr('高频常用 MCP 工具 Top 8', 'Top Used MCP Tools')) + '</span></div>'
      + '<div style="display:flex;flex-wrap:wrap;gap:6px;">' + (topMcp.length ? topMcp.map(function(x){
          return '<span class="mas-sn-chip">' + esc(x.name) + ' ×' + x.useCount + '</span>';
        }).join('') : '<span class="mas-sn-muted">' + esc(tr('暂无记录', 'No usage yet')) + '</span>') + '</div></div>'
      + '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(tr('高频常用 Skills Top 8', 'Top Used Skills')) + '</span></div>'
      + '<div style="display:flex;flex-wrap:wrap;gap:6px;">' + (topSkills.length ? topSkills.map(function(x){
          return '<span class="mas-sn-chip">' + esc(x.name) + ' ×' + x.useCount + '</span>';
        }).join('') : '<span class="mas-sn-muted">' + esc(tr('暂无记录', 'No usage yet')) + '</span>') + '</div></div>'
      + '</div>';
    var errBanner = sc.lastLoopError
      ? '<div class="mas-sn-card" style="border-color:rgba(239,68,68,.5);"><div class="mas-sn-card-head"><span style="color:#f87171;">' + esc(tr('最近调度循环异常', 'Last Scheduler Error')) + '</span><span class="mas-sn-muted">' + esc(fmtTime(sc.lastLoopErrorAt)) + '</span></div><div style="font-size:12px;">' + esc(sc.lastLoopError) + '</div></div>'
      : '';
    body.innerHTML =
      '<div class="mas-sn-kpi-row">'
      + '<div class="mas-sn-kpi"><strong>' + (st.coreChars || 0) + ' / ' + (st.coreBudget || 6000) + '</strong><span>' + esc(tr('核心记忆字数', 'Core Memory Chars')) + '</span></div>'
      + '<div class="mas-sn-kpi"><strong>' + (st.activeMemories || 0) + '</strong><span>' + esc(tr('活跃长时记忆', 'Active Memories')) + '</span></div>'
      + '<div class="mas-sn-kpi"><strong>' + pendingJobs + ' / <span style="' + (deadJobs > 0 ? 'color:#f87171;' : '') + '">' + deadJobs + '</span></strong><span>' + esc(tr('队列待办 / 死信', 'Pending / Dead Jobs')) + '</span></div>'
      + '<div class="mas-sn-kpi"><strong>' + esc(schedLabel) + '</strong><span>' + esc(tr('调度器真实状态', 'Scheduler Health')) + '</span></div>'
      + '</div>'
      + errBanner
      + '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(tr('夜间自动蒸馏超进化调度设置与异步触发', 'Nightly Super-Evolution Schedule & Async Trigger')) + '</span></div>'
      + '<div class="mas-sn-search-row">'
      + '<label style="display:flex;align-items:center;gap:6px;font-size:12px;"><input id="sn-evo-enabled" type="checkbox" ' + (cfg.nightlyEnabled !== false ? 'checked' : '') + '>' + esc(tr('启用夜间自动超进化', 'Enable nightly evolution')) + '</label>'
      + '<label style="display:flex;align-items:center;gap:6px;font-size:12px;">' + esc(tr('执行时刻(0-23时)', 'Hour')) + '<input id="sn-evo-hour" type="number" min="0" max="23" style="width:70px;" value="' + Number(cfg.nightlyHour != null ? cfg.nightlyHour : 3) + '"></label>'
      + '<button type="button" class="btn sm" id="sn-evo-save-cfg">' + esc(tr('保存配置', 'Save Config')) + '</button>'
      + '<button type="button" class="btn sm primary" id="sn-evo-run-now"' + (sc.evoBusy ? ' disabled' : '') + '>' + esc(sc.evoBusy ? tr('后台进化中…', 'Evolving…') : tr('立即执行全链路超进化', 'Run Super-Evolution Now')) + '</button>'
      + '<button type="button" class="btn sm" id="sn-evo-reflect"' + (sc.evoBusy ? ' disabled' : '') + '>' + esc(tr('仅核心反思', 'Reflect Only')) + '</button>'
      + '</div></div>'
      + hotHtml
      + '<h4>' + esc(tr('最近进化记录（' + runs.length + '）', 'Recent Evolution Runs (' + runs.length + ')')) + '</h4>'
      + '<div class="mas-sn-grid-2">' + (runs.length ? runs.map(function(r){
        return '<div class="mas-sn-card"><div class="mas-sn-card-head"><span>' + esc(r.trigger) + ' · ' + r.durationSec + 's</span><span class="mas-sn-chip ' + (r.status === 'completed' ? 'is-ok' : 'is-warn') + '">' + esc(r.status) + '</span></div>'
          + '<div class="mas-sn-muted">' + esc(fmtTime(r.startedAt)) + '</div>'
          + (r.error ? '<div style="font-size:11px;color:#f87171;margin-bottom:4px;">' + esc(r.error) + '</div>' : '')
          + '<pre style="margin:0;font-size:11px;white-space:pre-wrap;word-break:break-word;">' + esc(JSON.stringify(r.summary || {}, null, 2)) + '</pre></div>';
      }).join('') : '<p class="mas-sn-muted">' + esc(tr('尚未运行夜间超进化，可点击上方按钮立即体验。', 'No evolution runs yet.')) + '</p>') + '</div>';

    document.getElementById('sn-evo-save-cfg').onclick = function(){
      apiReq('/evolution/config', {
        nightlyEnabled: document.getElementById('sn-evo-enabled').checked,
        nightlyHour: Number(document.getElementById('sn-evo-hour').value || 3)
      }).then(function(){ notify(tr('夜间调度配置已保存', 'Config saved')); renderEvoTab(body); }).catch(function(e){ notify(e.message); });
    };
    var runBtn = document.getElementById('sn-evo-run-now');
    var refBtn = document.getElementById('sn-evo-reflect');
    var startPoll = function(){
      stopEvoPoll();
      var polls = 0;
      state.evoPollTimer = setInterval(function(){
        polls++;
        if(!state.modalEl || state.tab !== 'evo' || polls > 20){ stopEvoPoll(); return; }
        renderEvoTab(body);
      }, 3000);
    };
    runBtn.onclick = function(){
      runBtn.disabled = true; refBtn.disabled = true;
      runBtn.textContent = tr('入队中…', 'Queueing…');
      apiReq('/evolution/run', {mode: 'nightly', sync: false, forceReflect: true})
        .then(function(res){
          notify(res && res.busy ? tr('已有超进化任务正在后台运行', 'Evolution already running') : tr('全链路超进化已入队，后台异步执行中', 'Super-Evolution queued'));
          renderEvoTab(body);
          startPoll();
        })
        .catch(function(e){ notify(e.message); runBtn.disabled = false; refBtn.disabled = false; runBtn.textContent = tr('立即执行全链路超进化', 'Run Super-Evolution Now'); });
    };
    refBtn.onclick = function(){
      runBtn.disabled = true; refBtn.disabled = true;
      refBtn.textContent = tr('入队中…', 'Queueing…');
      apiReq('/evolution/run', {mode: 'reflect', sync: false, forceReflect: true})
        .then(function(res){
          notify(res && res.busy ? tr('已有超进化任务正在后台运行', 'Evolution already running') : tr('核心反思已入队，后台执行中', 'Reflection queued'));
          renderEvoTab(body);
          startPoll();
        })
        .catch(function(e){ notify(e.message); runBtn.disabled = false; refBtn.disabled = false; refBtn.textContent = tr('仅核心反思', 'Reflect Only'); });
    };
  }).catch(function(e){
    if(!state.modalEl || state.tab !== 'evo' || mySeq !== state.reqSeq) return;
    notify(e.message);
    if(!body.querySelector('.mas-sn-kpi-row')) body.innerHTML = '<p class="mas-sn-muted">' + esc(e.message) + '</p>';
  });
}

window.MasSupernova = {
  SUPERNOVA_ID: SUPERNOVA_ID,
  isSupernova: isSupernova,
  defaultLeadId: defaultLeadId,
  enhanceConversationHeader: enhanceConversationHeader,
  enhanceExpertForm: enhanceExpertForm,
  openBrainModal: openBrainModal,
  closeBrainModal: closeBrainModal
};
})();
