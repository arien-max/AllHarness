(function () {
  'use strict';
  var state = {
    windowHours: 24,
    scope: 'all',
    loading: false,
    reqSeq: 0,
    pendingReload: false,
    data: null,
    error: '',
    showAll: false
  };

  function esc(v) {
    return String(v == null ? '' : v)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function fmtBytes(b) {
    var n = Number(b || 0);
    if (n >= 1048576) return (n / 1048576).toFixed(1) + ' MB';
    if (n >= 1024) return (n / 1024).toFixed(1) + ' KB';
    return n + ' B';
  }

  function hdrs() {
    if (typeof headers === 'function') return headers();
    var h = {};
    try {
      var tok = localStorage.getItem('allharness_maint_key') || localStorage.getItem('maintKey') || '';
      if (tok) h['X-Maintenance-Key'] = tok;
    } catch (e) {}
    return h;
  }

  function loadTelemetry() {
    var root = document.getElementById('mh-telemetry-panel');
    if (!root) return;
    if (state.loading) {
      state.pendingReload = true;
      return;
    }
    state.loading = true;
    state.pendingReload = false;
    state.error = '';
    var seq = ++state.reqSeq;
    var qs = 'windowHours=' + encodeURIComponent(state.windowHours) + '&scope=' + encodeURIComponent(state.scope) + '&limit=40';
    if (typeof gpGetProject === 'function') {
      var gp = gpGetProject();
      if (gp) qs += '&project=' + encodeURIComponent(gp);
    }
    fetchJson('/_board/mcp/admin/telemetry?' + qs, { headers: hdrs() }, 8000)
      .then(function (res) {
        state.loading = false;
        if (seq !== state.reqSeq) return;
        if (res.ok && res.body && res.body.ok) {
          state.data = res.body;
        } else {
          state.error = (res.body && res.body.error) || 'Failed to load telemetry';
        }
        render();
        if (state.pendingReload) loadTelemetry();
      })
      .catch(function () {
        state.loading = false;
        if (seq !== state.reqSeq) return;
        state.error = 'Network error loading telemetry';
        render();
        if (state.pendingReload) loadTelemetry();
      });
  }

  function exportCsv() {
    var qs = 'format=csv&windowHours=' + encodeURIComponent(state.windowHours) + '&scope=' + encodeURIComponent(state.scope);
    if (typeof gpGetProject === 'function') {
      var gp = gpGetProject();
      if (gp) qs += '&project=' + encodeURIComponent(gp);
    }
    fetch('/_board/mcp/admin/telemetry/export?' + qs, { headers: hdrs() })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.blob();
      })
      .then(function (blob) {
        var url = URL.createObjectURL(blob);
        var a = document.createElement('a');
        a.href = url;
        a.download = 'mcp-telemetry-' + state.windowHours + 'h.csv';
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        setTimeout(function () { URL.revokeObjectURL(url); }, 1000);
      })
      .catch(function (err) {
        state.error = 'CSV export failed: ' + (err && err.message ? err.message : 'auth/network');
        render();
      });
  }

  function render() {
    var root = document.getElementById('mh-telemetry-panel');
    if (!root) return;
    var d = state.data;
    var t = typeof mhT === 'function' ? mhT : function (zh, en) { return zh; };

    var controls = '<div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:10px">'
      + '<div style="font-weight:600;font-size:13px">' + esc(t('MCP 性能画像与瓶颈诊断 (Top 5 优先修复)', 'MCP Telemetry & Top 5 Bottlenecks')) + '</div>'
      + '<div style="display:flex;gap:6px;align-items:center;flex-wrap:wrap">'
      + '<select id="mh-tel-win" class="mh-sel" style="font-size:12px;padding:3px 8px">'
      + [1, 24, 168, 720].map(function (h) {
          var lbl = h === 1 ? '1h' : (h === 24 ? '24h' : (h === 168 ? '7d' : '30d'));
          return '<option value="' + h + '"' + (state.windowHours === h ? ' selected' : '') + '>' + lbl + '</option>';
        }).join('')
      + '</select>'
      + '<select id="mh-tel-scope" class="mh-sel" style="font-size:12px;padding:3px 8px">'
      + '<option value="all"' + (state.scope === 'all' ? ' selected' : '') + '>' + esc(t('全部', 'All')) + '</option>'
      + '<option value="remote"' + (state.scope === 'remote' ? ' selected' : '') + '>' + esc(t('仅远程', 'Remote')) + '</option>'
      + '<option value="local"' + (state.scope === 'local' ? ' selected' : '') + '>' + esc(t('仅本机', 'Local')) + '</option>'
      + '</select>'
      + '<button type="button" id="mh-tel-refresh" class="mh-btn mh-btn-sm">' + esc(state.loading ? '...' : t('刷新', 'Refresh')) + '</button>'
      + '<button type="button" id="mh-tel-csv" class="mh-btn mh-btn-sm">' + esc(t('导出 CSV', 'CSV')) + '</button>'
      + '</div></div>';

    if (state.error && !d) {
      root.innerHTML = controls + '<div class="mh-muted" style="color:#f87171">' + esc(state.error) + '</div>';
      bindEvents();
      return;
    }
    if (!d) {
      root.innerHTML = controls + '<div class="mh-muted">' + esc(t('加载中…', 'Loading…')) + '</div>';
      bindEvents();
      return;
    }

    var errBanner = state.error
      ? '<div class="mh-muted" style="color:#f87171;margin-bottom:8px;padding:6px 8px;border:1px solid rgba(248,113,113,0.35);border-radius:6px">' + esc(state.error) + '</div>'
      : '';
    var s = d.summary || {};
    var bw = d.bandwidth || {};
    var rw = d.retryWaste || {};
    var truncNote = s.truncated ? (' · ' + esc(t('样本上限截断至 ' + (s.sampleLimit || 25000) + ' 条', 'Truncated to ' + (s.sampleLimit || 25000)))) : '';
    var scopeTag = (d.project ? esc(d.project) : esc(t('全部项目', 'All projects')))
      + ' / ' + esc(String(d.windowHours || state.windowHours) + 'h')
      + ' / ' + esc(String(d.scope || state.scope));
    var genNote = d.generatedAt ? (' · ' + esc(t('截至 ', 'As of ') + d.generatedAt)) : '';
    var syncNote = (state.pendingReload || d.windowHours !== state.windowHours || d.scope !== state.scope)
      ? (' · ' + esc(t('切换刷新中…', 'Switching…')))
      : '';
    var kpi = '<div class="mh-muted" style="font-size:11px;margin-bottom:6px">' + (d.oneLiner ? (esc(d.oneLiner) + ' · ') : '') + scopeTag + genNote + truncNote + syncNote + '</div>'
      + '<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin-bottom:10px">'
      + '<div class="mh-kpi"><div class="mh-muted">' + esc(t('总调用 (远程)', 'Calls (Remote)')) + '</div><div style="font-size:15px;font-weight:700">' + esc(s.totalCalls || 0) + ' <span class="mh-muted" style="font-size:11px">(' + esc(s.remoteCalls || 0) + ')</span></div></div>'
      + '<div class="mh-kpi"><div class="mh-muted">' + esc(t('失败率', 'Error Rate')) + '</div><div style="font-size:15px;font-weight:700;color:' + ((s.errorRate || 0) > 0.1 ? '#f87171' : '#34d399') + '">' + (((s.errorRate || 0) * 100).toFixed(1)) + '%</div></div>'
      + '<div class="mh-kpi"><div class="mh-muted">P50 / P95</div><div style="font-size:15px;font-weight:700">' + esc(Math.round(s.p50DurationMs || 0)) + ' / ' + esc(Math.round(s.p95DurationMs || 0)) + ' ms</div></div>'
      + '<div class="mh-kpi"><div class="mh-muted">' + esc(t('重试浪费', 'Retry Waste')) + '</div><div style="font-size:15px;font-weight:700">' + esc(rw.calls || 0) + ' <span class="mh-muted" style="font-size:11px">(' + esc(Math.round((rw.wastedMs || 0) / 1000)) + 's)</span></div></div>'
      + '<div class="mh-kpi"><div class="mh-muted">' + esc(t('响应流量 (画像/图)', 'Traffic / Images')) + '</div><div style="font-size:15px;font-weight:700">' + esc(fmtBytes(bw.totalRespBytes)) + ' <span class="mh-muted" style="font-size:11px">(' + esc(fmtBytes(bw.totalImageBytes)) + ')</span></div></div>'
      + '</div>';

    var top5 = d.priorityTop5 || [];
    var rows = top5.map(function (it) {
      return '<tr>'
        + '<td><code>' + esc(it.tool) + '</code></td>'
        + '<td>' + esc(it.calls) + ' (' + esc(it.callsPerHour) + '/h)</td>'
        + '<td style="color:' + (it.errorRate > 0.1 ? '#f87171' : 'inherit') + '">' + (it.errorRate * 100).toFixed(1) + '%</td>'
        + '<td>' + esc(Math.round(it.p50Ms)) + ' / ' + esc(Math.round(it.p95Ms)) + ' / ' + esc(Math.round(it.maxMs)) + ' ms</td>'
        + '<td>' + esc(fmtBytes(it.avgRespBytes)) + '</td>'
        + '<td class="mh-muted" style="font-size:12px">' + esc(it.hint) + '</td>'
        + '</tr>';
    }).join('');

    var tbl = '<div style="overflow-x:auto"><table class="mh-tbl" style="width:100%;font-size:12px"><thead><tr>'
      + '<th>' + esc(t('工具', 'Tool')) + '</th>'
      + '<th>' + esc(t('频次', 'Calls')) + '</th>'
      + '<th>' + esc(t('错误率', 'Err%')) + '</th>'
      + '<th>P50 / P95 / Max</th>'
      + '<th>' + esc(t('均响应', 'Avg Resp')) + '</th>'
      + '<th>' + esc(t('优先修复建议', 'Actionable Hint')) + '</th>'
      + '</tr></thead><tbody>' + (rows || '<tr><td colspan="6" class="mh-muted">No data</td></tr>') + '</tbody></table></div>';

    var moreBtn = '<div style="margin-top:8px"><button type="button" id="mh-tel-toggle" class="mh-btn mh-btn-sm">'
      + esc(state.showAll ? t('收起全量明细', 'Hide Full Breakdown') : t('展开全量工具 & 慢调用溯源', 'Show All Tools & Slow Calls'))
      + '</button></div>';

    var extra = '';
    if (state.showAll) {
      var allTools = (d.tools || []).slice(0, 25).map(function (it) {
        return '<tr><td><code>' + esc(it.tool) + '</code></td><td>' + esc(it.calls) + '</td><td>' + (it.errorRate * 100).toFixed(1) + '%</td><td>' + esc(Math.round(it.p95Ms)) + ' ms</td><td>' + esc(Math.round(it.totalTimeMs / 1000)) + 's</td><td>' + esc(fmtBytes(it.totalRespBytes)) + '</td></tr>';
      }).join('');
      var slowRows = (d.slowCalls || []).slice(0, 10).map(function (sc) {
        return '<tr><td class="mh-muted">' + esc(String(sc.ts || '').slice(11, 19)) + '</td><td><code>' + esc(sc.tool) + '</code></td><td>' + esc(Math.round(sc.durationMs || 0)) + ' ms</td><td>' + esc(fmtBytes(sc.respBytes)) + '</td><td style="color:' + (sc.ok ? '#34d399' : '#f87171') + '">' + esc(sc.ok ? 'OK' : (sc.errorCode || 'ERR')) + '</td><td class="mh-muted" style="font-size:11px">' + esc(sc.argsSummary || '') + '</td></tr>';
      }).join('');
      extra = '<div style="margin-top:8px;overflow-x:auto"><table class="mh-tbl" style="width:100%;font-size:12px"><thead><tr><th>Tool</th><th>Calls</th><th>Err%</th><th>P95</th><th>Total</th><th>Resp</th></tr></thead><tbody>' + allTools + '</tbody></table></div>'
        + (slowRows ? '<div style="margin-top:10px;overflow-x:auto"><div class="mh-muted" style="font-size:11px;margin-bottom:4px">' + esc(t('Top 10 慢调用溯源', 'Top 10 Slow Calls')) + '</div><table class="mh-tbl" style="width:100%;font-size:12px"><thead><tr><th>Time</th><th>Tool</th><th>Duration</th><th>Resp</th><th>Status</th><th>Args</th></tr></thead><tbody>' + slowRows + '</tbody></table></div>' : '');
    }

    root.innerHTML = controls + errBanner + kpi + tbl + moreBtn + extra;
    bindEvents();
  }

  function bindEvents() {
    var winEl = document.getElementById('mh-tel-win');
    var scEl = document.getElementById('mh-tel-scope');
    var refEl = document.getElementById('mh-tel-refresh');
    var csvEl = document.getElementById('mh-tel-csv');
    var togEl = document.getElementById('mh-tel-toggle');
    if (winEl) winEl.onchange = function () { state.windowHours = Number(winEl.value || 24); loadTelemetry(); };
    if (scEl) scEl.onchange = function () { state.scope = scEl.value || 'all'; loadTelemetry(); };
    if (refEl) refEl.onclick = function () { loadTelemetry(); };
    if (csvEl) csvEl.onclick = function () { exportCsv(); };
    if (togEl) togEl.onclick = function () { state.showAll = !state.showAll; render(); };
  }

  window.MhTelemetry = {
    mount: function (container) {
      if (!container) return;
      if (!document.getElementById('mh-telemetry-panel')) {
        var box = document.createElement('div');
        box.id = 'mh-telemetry-panel';
        box.className = 'mh-card';
        box.style.marginBottom = '12px';
        container.insertBefore(box, container.firstChild);
      }
      if (!state.data && !state.loading) {
        loadTelemetry();
      } else {
        render();
      }
    },
    refresh: loadTelemetry
  };
})();
