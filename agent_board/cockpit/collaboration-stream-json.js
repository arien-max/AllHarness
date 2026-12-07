/* AllHarness Multi-Agent Collaboration · Real-Time Structured JSON Streaming Renderer */
(function () {
  'use strict';

  var MAX_SCAN_CHARS = 240000;
  var MAX_DEPTH = 16;
  var SCHEMA_KEYS_RE = /"(?:action|verdict|tasks|ledger|findings|options|reply|question|reason|expertId|conclusionTruth)"\s*:/;
  var STRICT_SCHEMA_KEYS_RE = /"(?:action|verdict|tasks|ledger|findings|options)"\s*:/;

  function tr(zh, en) {
    return (typeof state !== 'undefined' && state && state.lang === 'en') ? en : zh;
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function shortText(s, n) {
    var txt = String(s || '').replace(/\s+/g, ' ').trim();
    return txt.length > n ? txt.slice(0, n - 1) + '…' : txt;
  }

  function stripLeadingThoughts(raw) {
    return String(raw || '').replace(/^\s*(?:<(?:think|thinking|reasoning)>[\s\S]*?<\/(?:think|thinking|reasoning)>\s*)+/i, '');
  }

  function isJsonStep(step) {
    var s = String(step || '').trim().toLowerCase();
    return s === 'clarify' || s.indexOf('clarify:') === 0 || s === 'review' || s.indexOf('review:') === 0;
  }

  function isReviewStep(step) {
    var s = String(step || '').trim().toLowerCase();
    return s === 'review' || s.indexOf('review:') === 0;
  }

  function findJsonStart(raw) {
    var cleaned = stripLeadingThoughts(raw);
    var trimmed = cleaned.replace(/^\s+/, '');
    if (!trimmed) return { cleaned: cleaned, jsonStart: -1, preamble: '', fenceStart: false };

    if (trimmed.indexOf('```') === 0) {
      var nl = trimmed.indexOf('\n');
      if (nl < 0) return { cleaned: trimmed, jsonStart: -1, preamble: '', fenceStart: true };
      var afterFence = trimmed.slice(nl + 1);
      var braceInFence = afterFence.indexOf('{');
      if (braceInFence >= 0 && braceInFence < 40) {
        return {
          cleaned: trimmed,
          jsonStart: nl + 1 + braceInFence,
          preamble: '',
          fenceStart: true
        };
      }
      return { cleaned: trimmed, jsonStart: -1, preamble: '', fenceStart: true };
    }

    if (trimmed.charAt(0) === '{') {
      return { cleaned: trimmed, jsonStart: 0, preamble: '', fenceStart: false };
    }

    var fenceIdx = trimmed.search(/```(?:json)?\s*\n?\s*\{/i);
    if (fenceIdx >= 0 && fenceIdx <= 600) {
      var bIdx = trimmed.indexOf('{', fenceIdx);
      var pre = trimmed.slice(0, fenceIdx).trim();
      if (pre.length > 400) pre = pre.slice(0, 399) + '…';
      return { cleaned: trimmed, jsonStart: bIdx, preamble: pre, fenceStart: true };
    }

    var firstBrace = trimmed.indexOf('{');
    if (firstBrace > 0 && firstBrace <= 600) {
      var pre2 = trimmed.slice(0, firstBrace).trim();
      var sliceAfter = trimmed.slice(firstBrace, firstBrace + 240);
      if (SCHEMA_KEYS_RE.test(sliceAfter)) {
        if (pre2.length > 400) pre2 = pre2.slice(0, 399) + '…';
        return { cleaned: trimmed, jsonStart: firstBrace, preamble: pre2, fenceStart: false };
      }
    }

    return { cleaned: trimmed, jsonStart: -1, preamble: '', fenceStart: false };
  }

  function isStructured(rawText, step) {
    var s = stripLeadingThoughts(rawText).trim();
    if (!s) return false;
    var jsonStep = isJsonStep(step);
    if (jsonStep) {
      if (s.charAt(0) === '{' || s.indexOf('```') === 0) return true;
      var loc = findJsonStart(s);
      if (loc.jsonStart >= 0) return true;
      if (/```(?:json)?/i.test(s.slice(0, 600))) return true;
      return false;
    }
    var probe = s;
    if (probe.indexOf('```') === 0) {
      var nl = probe.indexOf('\n');
      if (nl < 0) return false;
      probe = probe.slice(nl + 1).replace(/^\s+/, '');
    }
    if (probe.charAt(0) !== '{') return false;
    return STRICT_SCHEMA_KEYS_RE.test(probe.slice(0, 260));
  }

  function parsePartial(rawText, step) {
    var loc = findJsonStart(rawText);
    var revStep = isReviewStep(step);
    if (loc.jsonStart < 0) {
      return {
        ok: true,
        pending: true,
        kind: revStep ? 'review' : 'lead',
        preamble: loc.preamble || '',
        data: {},
        complete: false,
        activePath: ''
      };
    }

    var src = loc.cleaned;
    var endLimit = Math.min(src.length, loc.jsonStart + MAX_SCAN_CHARS);
    var pos = loc.jsonStart;
    var eofHit = false;
    var activePath = '';
    var closedRoot = false;

    function skipWs() {
      while (pos < endLimit) {
        var ch = src.charCodeAt(pos);
        if (ch === 32 || ch === 10 || ch === 13 || ch === 9) pos++;
        else break;
      }
    }

    function parseString(pathHint) {
      if (pos >= endLimit || src.charCodeAt(pos) !== 34) return '';
      pos++; // skip opening "
      var out = [];
      var segStart = pos;
      while (pos < endLimit) {
        var ch = src.charCodeAt(pos);
        if (ch === 34) {
          if (pos > segStart) out.push(src.slice(segStart, pos));
          pos++;
          return out.join('');
        }
        if (ch === 92) { // backslash
          if (pos > segStart) out.push(src.slice(segStart, pos));
          if (pos + 1 >= endLimit) {
            eofHit = true;
            if (pathHint) activePath = pathHint;
            pos = endLimit;
            return out.join('');
          }
          var escCh = src.charAt(pos + 1);
          if (escCh === 'n') { out.push('\n'); pos += 2; }
          else if (escCh === 'r') { out.push('\r'); pos += 2; }
          else if (escCh === 't') { out.push('\t'); pos += 2; }
          else if (escCh === 'b') { out.push('\b'); pos += 2; }
          else if (escCh === 'f') { out.push('\f'); pos += 2; }
          else if (escCh === '"' || escCh === '\\' || escCh === '/') { out.push(escCh); pos += 2; }
          else if (escCh === 'u') {
            if (pos + 5 >= endLimit) {
              eofHit = true;
              if (pathHint) activePath = pathHint;
              pos = endLimit;
              return out.join('');
            }
            var hex = src.slice(pos + 2, pos + 6);
            var code = parseInt(hex, 16);
            if (!isNaN(code)) out.push(String.fromCharCode(code));
            pos += 6;
          } else {
            out.push(escCh);
            pos += 2;
          }
          segStart = pos;
          continue;
        }
        pos++;
      }
      if (pos > segStart) out.push(src.slice(segStart, pos));
      eofHit = true;
      if (pathHint) activePath = pathHint;
      return out.join('');
    }

    function parsePrimitive() {
      var start = pos;
      while (pos < endLimit) {
        var c = src.charCodeAt(pos);
        if (c === 44 || c === 125 || c === 93 || c === 32 || c === 10 || c === 13 || c === 9) break;
        pos++;
      }
      var tok = src.slice(start, pos);
      if (pos >= endLimit && tok !== 'true' && tok !== 'false' && tok !== 'null' && !/^-?\d+(?:\.\d+)?$/.test(tok)) {
        eofHit = true;
        return undefined;
      }
      if (tok === 'true') return true;
      if (tok === 'false') return false;
      if (tok === 'null') return null;
      if (/^-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(tok)) {
        var num = Number(tok);
        return isFinite(num) ? num : tok;
      }
      eofHit = true;
      return undefined;
    }

    function parseValue(depth, pathHint) {
      if (depth > MAX_DEPTH) return undefined;
      skipWs();
      if (pos >= endLimit) {
        eofHit = true;
        if (pathHint) activePath = pathHint;
        return undefined;
      }
      var c = src.charCodeAt(pos);
      if (c === 34) return parseString(pathHint);
      if (c === 123) return parseObject(depth + 1, pathHint);
      if (c === 91) return parseArray(depth + 1, pathHint);
      return parsePrimitive();
    }

    function parseObject(depth, pathPrefix) {
      var obj = {};
      pos++; // skip {
      var isRoot = depth === 1;
      while (pos < endLimit) {
        skipWs();
        if (pos >= endLimit) { eofHit = true; break; }
        var ch = src.charCodeAt(pos);
        if (ch === 125) {
          pos++;
          if (isRoot) closedRoot = true;
          return obj;
        }
        if (ch === 44) { pos++; continue; }
        if (ch !== 34) {
          eofHit = true;
          break;
        }
        var keyPath = pathPrefix ? (pathPrefix + '.<key>') : '<key>';
        var key = parseString(keyPath);
        if (eofHit) break;
        skipWs();
        if (pos >= endLimit || src.charCodeAt(pos) !== 58) {
          eofHit = true;
          break;
        }
        pos++; // skip :
        var nextPath = pathPrefix ? (pathPrefix + '.' + key) : key;
        var val = parseValue(depth, nextPath);
        if (val !== undefined) obj[key] = val;
        if (eofHit) break;
      }
      return obj;
    }

    function parseArray(depth, pathPrefix) {
      var arr = [];
      pos++; // skip [
      while (pos < endLimit) {
        skipWs();
        if (pos >= endLimit) { eofHit = true; break; }
        var ch = src.charCodeAt(pos);
        if (ch === 93) { pos++; return arr; }
        if (ch === 44) { pos++; continue; }
        var itemPath = (pathPrefix || '') + '[' + arr.length + ']';
        var val = parseValue(depth, itemPath);
        if (val !== undefined) arr.push(val);
        if (eofHit) break;
      }
      return arr;
    }

    var parsed = parseObject(1, '');
    if (!parsed || typeof parsed !== 'object') parsed = {};
    var kind = (revStep || ((parsed.verdict != null || Array.isArray(parsed.findings)) && parsed.action == null))
      ? 'review'
      : 'lead';

    return {
      ok: true,
      pending: false,
      kind: kind,
      preamble: loc.preamble || '',
      data: parsed,
      complete: !eofHit && closedRoot,
      activePath: activePath
    };
  }

  function resolveExpertInfo(rawId, c) {
    var rid = String(rawId || '').trim();
    if (!rid) return { id: '', name: '', hue: 0 };
    if (c && typeof c.expertById === 'function') {
      var exp = c.expertById(rid);
      if (exp) {
        return {
          id: exp.id || rid,
          name: exp.name || rid,
          hue: typeof c.expertHue === 'function' ? c.expertHue(exp.id || rid) : 0
        };
      }
    }
    var nm = (c && typeof c.name === 'function') ? c.name(rid) : rid;
    var hue = (c && typeof c.expertHue === 'function') ? c.expertHue(rid) : 0;
    return { id: rid, name: nm || rid, hue: hue || 0 };
  }

  function renderMdBlock(text, streaming) {
    var s = String(text || '');
    if (!s) return '';
    if (typeof cgRenderMarkdown === 'function') {
      var html = cgRenderMarkdown(s, !!streaming);
      return (typeof window !== 'undefined' && window.masEnhanceRichHtml)
        ? window.masEnhanceRichHtml(html)
        : html;
    }
    return '<p>' + esc(s).replace(/\n/g, '<br>') + '</p>';
  }

  function splitTopLevelBlocks(mdText) {
    var lines = String(mdText || '').split('\n');
    var blocks = [];
    var cur = [];
    var inFence = false;
    var inTable = false;

    for (var i = 0; i < lines.length; i++) {
      var line = lines[i];
      var trimmed = line.trim();
      if (/^```/.test(trimmed)) {
        inFence = !inFence;
        inTable = false;
        cur.push(line);
        continue;
      }
      if (inFence) {
        cur.push(line);
        continue;
      }
      var isTableLine = /^\|.*\|$/.test(trimmed) || (/^\|/.test(trimmed) && trimmed.indexOf('|', 1) > 0);
      if (trimmed === '') {
        if (cur.length) {
          blocks.push(cur.join('\n'));
          cur = [];
        }
        inTable = false;
        continue;
      }
      if (isTableLine) {
        inTable = true;
        cur.push(line);
        continue;
      }
      if (inTable) {
        if (cur.length) {
          blocks.push(cur.join('\n'));
          cur = [];
        }
        inTable = false;
      }
      cur.push(line);
    }
    if (cur.length) blocks.push(cur.join('\n'));
    return blocks;
  }

  function syncMdReply(container, replyText, isFinal, mdState) {
    if (!container) return;
    var blocks = splitTopLevelBlocks(replyText);
    if (!blocks.length) {
      if (mdState.committedEl.innerHTML) mdState.committedEl.innerHTML = '';
      if (mdState.tailEl.innerHTML) mdState.tailEl.innerHTML = '';
      mdState.committed = [];
      mdState.tailSig = '';
      return;
    }

    var commitCount = isFinal ? blocks.length : Math.max(0, blocks.length - 1);
    var divergeAt = 0;
    while (divergeAt < mdState.committed.length && divergeAt < commitCount && mdState.committed[divergeAt] === blocks[divergeAt]) {
      divergeAt++;
    }
    if (divergeAt < mdState.committed.length) {
      while (mdState.committedEl.children.length > divergeAt) {
        var lastCh = mdState.committedEl.children[mdState.committedEl.children.length - 1];
        if (lastCh && lastCh.remove) lastCh.remove();
        else mdState.committedEl.removeChild(lastCh);
      }
      mdState.committed.length = divergeAt;
    }
    for (var i = divergeAt; i < commitCount; i++) {
      var blkDiv = document.createElement('div');
      blkDiv.className = 'mas-sjson-md-blk';
      blkDiv.innerHTML = renderMdBlock(blocks[i], false);
      mdState.committedEl.appendChild(blkDiv);
      mdState.committed.push(blocks[i]);
    }

    if (isFinal) {
      if (mdState.tailSig !== '') {
        mdState.tailEl.innerHTML = '';
        mdState.tailSig = '';
      }
    } else {
      var tailText = blocks[blocks.length - 1] || '';
      var tailSig = 'S:' + tailText;
      if (tailSig !== mdState.tailSig) {
        mdState.tailSig = tailSig;
        mdState.tailEl.innerHTML = renderMdBlock(tailText, true);
      }
    }
  }

  function formatFindingHtml(item) {
    var txt = '';
    if (typeof item === 'string') {
      txt = item;
    } else if (item && typeof item === 'object') {
      var sev = item.severity || item.level || '';
      var msg = item.detail || item.message || item.title || item.description || JSON.stringify(item);
      txt = sev ? ('[' + sev + '] ' + msg) : msg;
    }
    var m = String(txt || '').match(/^\s*\[(阻断(?:·[^\]]+)?|建议|WARN|BLOCK|PASS|P0|P1|P2|高危|注意)\]\s*([\s\S]*)$/);
    if (m) {
      var tag = m[1];
      var tone = /阻断|BLOCK|P0|高危/.test(tag) ? 'rose' : (/建议|PASS|P2/.test(tag) ? 'sky' : 'amber');
      return '<span class="mas-tag mas-tag-' + tone + '">' + esc(tag) + '</span> ' + esc(m[2]);
    }
    return esc(txt);
  }

  function setHidden(el, hide) {
    if (!el) return;
    el.hidden = !!hide;
  }

  function createCardState() {
    var card = document.createElement('div');
    card.className = 'mas-sjson-card is-streaming';

    var head = document.createElement('div');
    head.className = 'mas-sjson-head';

    var badge = document.createElement('span');
    badge.className = 'mas-sjson-badge';
    badge.setAttribute('data-tone', 'pending');

    var dot = document.createElement('span');
    dot.className = 'mas-sjson-dot';
    dot.setAttribute('aria-hidden', 'true');

    var badgeText = document.createElement('span');
    badgeText.className = 'mas-sjson-badge-text';
    badge.appendChild(dot);
    badge.appendChild(badgeText);

    var meta = document.createElement('div');
    meta.className = 'mas-sjson-meta';

    var rawBtn = document.createElement('button');
    rawBtn.type = 'button';
    rawBtn.className = 'mas-sjson-raw-btn';
    rawBtn.setAttribute('aria-expanded', 'false');
    rawBtn.title = tr('查看/隐藏原始 JSON', 'Toggle raw JSON');
    rawBtn.textContent = '{ }';

    head.appendChild(badge);
    head.appendChild(meta);
    head.appendChild(rawBtn);

    var preambleEl = document.createElement('div');
    preambleEl.className = 'mas-sjson-preamble';
    preambleEl.hidden = true;

    var reasonEl = document.createElement('div');
    reasonEl.className = 'mas-sjson-reason';
    reasonEl.hidden = true;
    var reasonLbl = document.createElement('span');
    reasonLbl.className = 'mas-sjson-reason-lbl';
    reasonLbl.textContent = tr('判断依据', 'Rationale');
    var reasonBody = document.createElement('span');
    reasonBody.className = 'mas-sjson-reason-body';
    reasonEl.appendChild(reasonLbl);
    reasonEl.appendChild(reasonBody);

    var skeletonEl = document.createElement('div');
    skeletonEl.className = 'mas-sjson-skeleton';
    skeletonEl.textContent = tr('正在分析需求并生成结构化方案…', 'Analyzing intent & streaming structured plan…');

    var bodyEl = document.createElement('div');
    bodyEl.className = 'mas-sjson-body';

    // Mode containers inside bodyEl
    var replyBox = document.createElement('div');
    replyBox.className = 'mas-sjson-reply mas-md';
    replyBox.hidden = true;
    var replyCommitted = document.createElement('div');
    replyCommitted.className = 'mas-sjson-md-committed';
    var replyTail = document.createElement('div');
    replyTail.className = 'mas-sjson-md-tail';
    replyBox.appendChild(replyCommitted);
    replyBox.appendChild(replyTail);

    var askBox = document.createElement('div');
    askBox.className = 'mas-sjson-ask';
    askBox.hidden = true;
    var questionEl = document.createElement('div');
    questionEl.className = 'mas-sjson-question mas-md';
    var optionsEl = document.createElement('div');
    optionsEl.className = 'mas-sjson-options';
    askBox.appendChild(questionEl);
    askBox.appendChild(optionsEl);

    var directBox = document.createElement('div');
    directBox.className = 'mas-sjson-direct';
    directBox.hidden = true;
    var directHead = document.createElement('div');
    directHead.className = 'mas-sjson-direct-head';
    var directInst = document.createElement('div');
    directInst.className = 'mas-sjson-direct-inst';
    var directAcc = document.createElement('div');
    directAcc.className = 'mas-sjson-direct-acc';
    directAcc.hidden = true;
    directBox.appendChild(directHead);
    directBox.appendChild(directInst);
    directBox.appendChild(directAcc);

    var planBox = document.createElement('div');
    planBox.className = 'mas-sjson-tasks';
    planBox.hidden = true;

    var reviewBox = document.createElement('div');
    reviewBox.className = 'mas-sjson-review';
    reviewBox.hidden = true;
    var revTruth = document.createElement('div');
    revTruth.className = 'mas-sjson-rev-truth';
    revTruth.hidden = true;
    var revFindings = document.createElement('ul');
    revFindings.className = 'mas-sjson-findings';
    var revAffected = document.createElement('div');
    revAffected.className = 'mas-sjson-affected';
    revAffected.hidden = true;
    var revFolds = document.createElement('div');
    revFolds.className = 'mas-sjson-rev-folds';
    reviewBox.appendChild(revTruth);
    reviewBox.appendChild(revFindings);
    reviewBox.appendChild(revAffected);
    reviewBox.appendChild(revFolds);

    bodyEl.appendChild(replyBox);
    bodyEl.appendChild(askBox);
    bodyEl.appendChild(directBox);
    bodyEl.appendChild(planBox);
    bodyEl.appendChild(reviewBox);

    var ledgerDet = document.createElement('details');
    ledgerDet.className = 'mas-sjson-ledger';
    ledgerDet.hidden = true;
    var ledgerSum = document.createElement('summary');
    ledgerSum.className = 'mas-sjson-ledger-sum';
    var ledgerBody = document.createElement('div');
    ledgerBody.className = 'mas-sjson-ledger-body';
    ledgerDet.appendChild(ledgerSum);
    ledgerDet.appendChild(ledgerBody);

    var rawPre = document.createElement('pre');
    rawPre.className = 'mas-sjson-raw';
    rawPre.hidden = true;

    card.appendChild(head);
    card.appendChild(preambleEl);
    card.appendChild(reasonEl);
    card.appendChild(skeletonEl);
    card.appendChild(bodyEl);
    card.appendChild(ledgerDet);
    card.appendChild(rawPre);

    var st = {
      card: card,
      badge: badge,
      badgeText: badgeText,
      meta: meta,
      rawBtn: rawBtn,
      rawPre: rawPre,
      rawOpen: false,
      latestRaw: '',
      preambleEl: preambleEl,
      reasonEl: reasonEl,
      reasonBody: reasonBody,
      skeletonEl: skeletonEl,
      replyBox: replyBox,
      mdState: { committedEl: replyCommitted, tailEl: replyTail, committed: [], tailSig: '' },
      askBox: askBox,
      questionEl: questionEl,
      optionsEl: optionsEl,
      optSigs: [],
      directBox: directBox,
      directHead: directHead,
      directInst: directInst,
      directAcc: directAcc,
      planBox: planBox,
      taskSigs: [],
      reviewBox: reviewBox,
      revTruth: revTruth,
      revFindings: revFindings,
      findingSigs: [],
      revAffected: revAffected,
      revFolds: revFolds,
      foldState: {},
      ledgerDet: ledgerDet,
      ledgerSum: ledgerSum,
      ledgerBody: ledgerBody,
      ledgerData: null,
      ledgerSig: '',
      ledgerRenderedSig: '',
      sigs: {},
      finalized: false
    };

    rawBtn.addEventListener('click', function () {
      st.rawOpen = !st.rawOpen;
      rawBtn.setAttribute('aria-expanded', st.rawOpen ? 'true' : 'false');
      rawPre.hidden = !st.rawOpen;
      if (st.rawOpen) rawPre.textContent = st.latestRaw || '';
    });

    ledgerDet.addEventListener('toggle', function () {
      if (ledgerDet.open && st.ledgerData && st.ledgerRenderedSig !== st.ledgerSig) {
        renderLedgerBody(st.ledgerBody, st.ledgerData);
        st.ledgerRenderedSig = st.ledgerSig;
      }
    });

    return st;
  }

  function renderLedgerBody(bodyEl, ledger) {
    var html = [];
    if (ledger.intent) {
      html.push('<div class="mas-sjson-ledger-row"><strong>' + esc(tr('核心意图', 'Intent')) + '</strong><span>' + esc(ledger.intent) + '</span></div>');
    }
    var lists = [
      ['facts', tr('已知事实', 'Facts')],
      ['assumptions', tr('待核验假设', 'Assumptions')],
      ['decisions', tr('约束决策', 'Decisions')],
      ['openQuestions', tr('待解疑问', 'Open questions')]
    ];
    lists.forEach(function (pair) {
      var arr = Array.isArray(ledger[pair[0]]) ? ledger[pair[0]] : [];
      if (!arr.length) return;
      html.push('<div class="mas-sjson-ledger-row"><strong>' + esc(pair[1]) + '</strong><ul>' +
        arr.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('') +
      '</ul></div>');
    });
    if (Array.isArray(ledger.dimensions) && ledger.dimensions.length) {
      html.push('<div class="mas-sjson-ledger-row"><strong>' + esc(tr('分析维度', 'Dimensions')) + '</strong><div class="mas-sjson-chips">' +
        ledger.dimensions.map(function (d) { return '<span class="mas-sjson-chip">' + esc(d) + '</span>'; }).join('') +
      '</div></div>');
    }
    bodyEl.innerHTML = html.join('');
  }

  function badgeMetaFor(parsed, data) {
    if (parsed.kind === 'review') {
      var v = String(data.verdict || '').toUpperCase();
      if (v === 'PASS') return { label: tr('审计通过 PASS', 'Review PASS'), tone: 'emerald' };
      if (v === 'REJECT') return { label: tr('审计驳回 REJECT', 'Review REJECT'), tone: 'rose' };
      return { label: tr('独立审计研判中', 'Reviewing…'), tone: 'pending' };
    }
    var act = String(data.action || '').toLowerCase();
    if (act === 'reply') return { label: tr('主理人直复', 'Direct Reply'), tone: 'emerald' };
    if (act === 'ask') return { label: tr('需求澄清', 'Clarification'), tone: 'amber' };
    if (act === 'direct') return { label: tr('定向直派', 'Direct Dispatch'), tone: 'sky' };
    if (act === 'plan') return { label: tr('任务拆解', 'Task Plan'), tone: 'violet' };
    return { label: tr('主理人研判中', 'Orchestrating…'), tone: 'pending' };
  }

  function syncOptions(optionsEl, opts, st) {
    var list = Array.isArray(opts) ? opts : [];
    for (var i = 0; i < list.length; i++) {
      var item = list[i];
      var oid = (item && typeof item === 'object') ? (item.id || String(i + 1)) : String(i + 1);
      var lbl = (item && typeof item === 'object') ? (item.label || item.title || oid) : String(item || '');
      var desc = (item && typeof item === 'object') ? (item.description || item.detail || '') : '';
      var sig = oid + '\x00' + lbl + '\x00' + desc;
      var card = optionsEl.children[i];
      if (!card) {
        card = document.createElement('div');
        card.className = 'mas-sjson-opt';
        var head = document.createElement('div');
        head.className = 'mas-sjson-opt-head';
        var idSpan = document.createElement('span');
        idSpan.className = 'mas-sjson-opt-id';
        var lblStrong = document.createElement('strong');
        lblStrong.className = 'mas-sjson-opt-label';
        head.appendChild(idSpan);
        head.appendChild(lblStrong);
        var descEl = document.createElement('p');
        descEl.className = 'mas-sjson-opt-desc';
        card.appendChild(head);
        card.appendChild(descEl);
        optionsEl.appendChild(card);
      }
      if (st.optSigs[i] !== sig) {
        st.optSigs[i] = sig;
        var hEl = card.children[0];
        if (hEl && hEl.children[0]) hEl.children[0].textContent = String(oid).toUpperCase();
        if (hEl && hEl.children[1]) hEl.children[1].textContent = String(lbl);
        if (card.children[1]) {
          card.children[1].textContent = String(desc);
          card.children[1].hidden = !desc;
        }
      }
    }
    while (optionsEl.children.length > list.length) {
      var tail = optionsEl.children[optionsEl.children.length - 1];
      if (tail && tail.remove) tail.remove();
      else optionsEl.removeChild(tail);
    }
    st.optSigs.length = list.length;
  }

  function syncTasks(planBox, tasks, st, c) {
    var list = Array.isArray(tasks) ? tasks : [];
    for (var i = 0; i < list.length; i++) {
      var t = list[i] || {};
      var tid = String(t.id || ('t' + (i + 1)));
      var rawEid = t.expertId != null ? t.expertId : t.expert_id;
      var exp = resolveExpertInfo(rawEid, c);
      var deps = Array.isArray(t.dependsOn || t.depends_on) ? (t.dependsOn || t.depends_on) : [];
      var inst = String(t.instruction || '');
      var acc = String(t.acceptance || '');
      var vcmd = String(t.verifyCommand || '');
      var sig = [tid, exp.name, exp.hue, deps.join(','), inst, acc, vcmd].join('\x00');
      var card = planBox.children[i];
      if (!card) {
        card = document.createElement('div');
        card.className = 'mas-sjson-task';
        var th = document.createElement('div');
        th.className = 'mas-sjson-task-head';
        var tInst = document.createElement('div');
        tInst.className = 'mas-sjson-task-inst';
        var tAcc = document.createElement('div');
        tAcc.className = 'mas-sjson-task-acc';
        card.appendChild(th);
        card.appendChild(tInst);
        card.appendChild(tAcc);
        planBox.appendChild(card);
      }
      if (st.taskSigs[i] !== sig) {
        st.taskSigs[i] = sig;
        var depsHtml = deps.length
          ? '<span class="mas-sjson-deps">' + esc(tr('依赖 ', 'Deps: ') + deps.join(', ')) + '</span>'
          : '';
        var cmdHtml = vcmd ? '<code class="mas-sjson-cmd">' + esc(shortText(vcmd, 64)) + '</code>' : '';
        card.children[0].innerHTML =
          '<span class="mas-sjson-tid">' + esc(tid) + '</span>' +
          (exp.name ? '<span class="mas-sjson-expert" data-hue="' + esc(exp.hue) + '">@' + esc(exp.name) + '</span>' : '') +
          depsHtml + cmdHtml;
        card.children[1].textContent = inst;
        card.children[1].hidden = !inst;
        if (acc) {
          card.children[2].textContent = tr('验收：', 'Acceptance: ') + acc;
          card.children[2].hidden = false;
        } else {
          card.children[2].hidden = true;
        }
      }
    }
    while (planBox.children.length > list.length) {
      var tail = planBox.children[planBox.children.length - 1];
      if (tail && tail.remove) tail.remove();
      else planBox.removeChild(tail);
    }
    st.taskSigs.length = list.length;
  }

  function syncReview(st, data) {
    var truth = String(data.conclusionTruth || '');
    if (truth !== st.sigs.revTruth) {
      st.sigs.revTruth = truth;
      st.revTruth.textContent = truth;
      st.revTruth.hidden = !truth;
    }

    var findings = Array.isArray(data.findings) ? data.findings : [];
    for (var i = 0; i < findings.length; i++) {
      var fStr = typeof findings[i] === 'string' ? findings[i] : JSON.stringify(findings[i]);
      if (st.findingSigs[i] !== fStr) {
        st.findingSigs[i] = fStr;
        var li = st.revFindings.children[i];
        if (!li) {
          li = document.createElement('li');
          st.revFindings.appendChild(li);
        }
        li.innerHTML = formatFindingHtml(findings[i]);
      }
    }
    while (st.revFindings.children.length > findings.length) {
      var tail = st.revFindings.children[st.revFindings.children.length - 1];
      if (tail && tail.remove) tail.remove();
      else st.revFindings.removeChild(tail);
    }
    st.findingSigs.length = findings.length;

    var aff = Array.isArray(data.affectedTaskIds) ? data.affectedTaskIds : [];
    var affSig = aff.join(',');
    if (affSig !== st.sigs.revAffected) {
      st.sigs.revAffected = affSig;
      if (aff.length) {
        st.revAffected.innerHTML = '<span class="mas-sjson-aff-lbl">' + esc(tr('需定向返工：', 'Affected tasks: ')) + '</span>' +
          aff.map(function (id) { return '<span class="mas-sjson-tid">' + esc(id) + '</span>'; }).join('');
        st.revAffected.hidden = false;
      } else {
        st.revAffected.hidden = true;
      }
    }

    var foldSpecs = [
      ['limitations', tr('局限与边界', 'Limitations')],
      ['consensus', tr('专家共识', 'Consensus')],
      ['divergences', tr('关键分歧', 'Divergences')]
    ];
    foldSpecs.forEach(function (sp) {
      var key = sp[0];
      var arr = Array.isArray(data[key]) ? data[key] : [];
      var fs = st.foldState[key];
      if (!arr.length) {
        if (fs && fs.det) fs.det.hidden = true;
        return;
      }
      if (!fs) {
        var det = document.createElement('details');
        det.className = 'mas-sjson-fold';
        var sum = document.createElement('summary');
        var ul = document.createElement('ul');
        ul.className = 'mas-sjson-fold-list';
        det.appendChild(sum);
        det.appendChild(ul);
        st.revFolds.appendChild(det);
        fs = st.foldState[key] = { det: det, sum: sum, ul: ul, sig: '' };
      }
      fs.det.hidden = false;
      var sig = arr.join('\x00');
      if (fs.sig !== sig) {
        fs.sig = sig;
        fs.sum.textContent = sp[1] + ' (' + arr.length + ')';
        fs.ul.innerHTML = arr.map(function (x) { return '<li>' + esc(x) + '</li>'; }).join('');
      }
    });
  }

  function render(txEl, lane, c) {
    if (!txEl || !lane) return false;
    var raw = String(lane.text || '');
    var step = String(lane.step || '');
    if (!isStructured(raw, step)) {
      if (lane._sjsonState) {
        lane._sjsonState = null;
        txEl.innerHTML = '';
      }
      return false;
    }

    var parsed = parsePartial(raw, step);
    var st = lane._sjsonState;
    if (!st || st.card.parentNode !== txEl) {
      st = lane._sjsonState = createCardState();
      txEl.innerHTML = '';
      txEl.appendChild(st.card);
    }

    st.latestRaw = raw;
    if (st.rawOpen) st.rawPre.textContent = raw;

    var isFinal = !!(lane._completing || parsed.complete);
    st.finalized = isFinal;
    st.card.classList.toggle('is-streaming', !isFinal);

    var data = parsed.data || {};
    var bMeta = badgeMetaFor(parsed, data);
    if (st.sigs.badge !== bMeta.tone + '|' + bMeta.label) {
      st.sigs.badge = bMeta.tone + '|' + bMeta.label;
      st.badge.setAttribute('data-tone', bMeta.tone);
      st.badgeText.textContent = bMeta.label;
    }

    var metaParts = [];
    if (parsed.kind === 'lead') {
      if (data.action === 'plan' && Array.isArray(data.tasks) && data.tasks.length) {
        metaParts.push('<span class="mas-sjson-chip">' + esc(data.tasks.length + tr(' 项任务', ' tasks')) + '</span>');
      } else if (data.action === 'direct') {
        var dirExp = resolveExpertInfo(data.expertId != null ? data.expertId : data.expert_id, c);
        if (dirExp.name) metaParts.push('<span class="mas-sjson-chip">@' + esc(dirExp.name) + '</span>');
        if (data.fastTrack) metaParts.push('<span class="mas-sjson-chip is-accent">FastTrack</span>');
      } else if (data.action === 'ask' && Array.isArray(data.options) && data.options.length) {
        metaParts.push('<span class="mas-sjson-chip">' + esc(data.options.length + tr(' 选项', ' opts')) + '</span>');
      }
    } else if (parsed.kind === 'review' && Array.isArray(data.findings)) {
      metaParts.push('<span class="mas-sjson-chip">' + esc(data.findings.length + tr(' 条发现', ' findings')) + '</span>');
    }
    var metaHtml = metaParts.join('');
    if (st.sigs.meta !== metaHtml) {
      st.sigs.meta = metaHtml;
      st.meta.innerHTML = metaHtml;
    }

    if (st.sigs.preamble !== parsed.preamble) {
      st.sigs.preamble = parsed.preamble;
      st.preambleEl.textContent = parsed.preamble || '';
      setHidden(st.preambleEl, !parsed.preamble);
    }

    var reasonTxt = String(data.reason || '');
    if (st.sigs.reason !== reasonTxt) {
      st.sigs.reason = reasonTxt;
      st.reasonBody.textContent = reasonTxt;
      setHidden(st.reasonEl, !reasonTxt);
    }

    var act = parsed.kind === 'review' ? 'review' : String(data.action || '').toLowerCase();
    var hasBody = false;

    setHidden(st.replyBox, act !== 'reply');
    setHidden(st.askBox, act !== 'ask');
    setHidden(st.directBox, act !== 'direct');
    setHidden(st.planBox, act !== 'plan');
    setHidden(st.reviewBox, act !== 'review');

    if (act === 'reply') {
      var repTxt = String(data.reply || data.answer || data.message || '');
      hasBody = !!repTxt || !parsed.pending;
      syncMdReply(st.replyBox, repTxt, isFinal, st.mdState);
    } else if (act === 'ask') {
      hasBody = true;
      var qTxt = String(data.question || '');
      if (st.sigs.question !== qTxt) {
        st.sigs.question = qTxt;
        st.questionEl.innerHTML = qTxt ? renderMdBlock(qTxt, !isFinal) : '';
      }
      syncOptions(st.optionsEl, data.options, st);
    } else if (act === 'direct') {
      hasBody = true;
      var dExp = resolveExpertInfo(data.expertId != null ? data.expertId : data.expert_id, c);
      var dHeadSig = dExp.name + '|' + dExp.hue + '|' + (data.fastTrack ? '1' : '0');
      if (st.sigs.directHead !== dHeadSig) {
        st.sigs.directHead = dHeadSig;
        st.directHead.innerHTML =
          (dExp.name ? '<span class="mas-sjson-expert" data-hue="' + esc(dExp.hue) + '">@' + esc(dExp.name) + '</span>' : '') +
          (data.fastTrack ? '<span class="mas-sjson-chip is-accent">FastTrack</span>' : '');
      }
      var dInst = String(data.instruction || '');
      if (st.sigs.directInst !== dInst) {
        st.sigs.directInst = dInst;
        st.directInst.textContent = dInst;
      }
      var dAcc = String(data.acceptance || '');
      if (st.sigs.directAcc !== dAcc) {
        st.sigs.directAcc = dAcc;
        st.directAcc.textContent = dAcc ? (tr('验收：', 'Acceptance: ') + dAcc) : '';
        setHidden(st.directAcc, !dAcc);
      }
    } else if (act === 'plan') {
      hasBody = true;
      syncTasks(st.planBox, data.tasks, st, c);
    } else if (act === 'review') {
      hasBody = !!(data.verdict || (Array.isArray(data.findings) && data.findings.length) || data.conclusionTruth);
      syncReview(st, data);
    }

    if (!hasBody && !reasonTxt) {
      st.skeletonEl.textContent = parsed.kind === 'review'
        ? tr('正在汇总证据并生成审计裁定…', 'Synthesizing evidence & review verdict…')
        : tr('正在分析需求并生成结构化方案…', 'Analyzing intent & streaming structured plan…');
      setHidden(st.skeletonEl, false);
    } else {
      setHidden(st.skeletonEl, true);
    }

    var ledger = (data.ledger && typeof data.ledger === 'object') ? data.ledger : null;
    if (ledger && (ledger.intent || (ledger.facts && ledger.facts.length) || (ledger.decisions && ledger.decisions.length) || (ledger.assumptions && ledger.assumptions.length) || (ledger.openQuestions && ledger.openQuestions.length))) {
      setHidden(st.ledgerDet, false);
      st.ledgerData = ledger;
      var lSig = JSON.stringify(ledger);
      if (st.ledgerSig !== lSig) {
        st.ledgerSig = lSig;
        var fCnt = Array.isArray(ledger.facts) ? ledger.facts.length : 0;
        var dCnt = Array.isArray(ledger.decisions) ? ledger.decisions.length : 0;
        var aCnt = Array.isArray(ledger.assumptions) ? ledger.assumptions.length : 0;
        st.ledgerSum.textContent = tr('共享任务台账', 'Shared Ledger') +
          ' · ' + fCnt + tr(' 事实', ' facts') +
          ' · ' + dCnt + tr(' 决策', ' decisions') +
          (aCnt ? (' · ' + aCnt + tr(' 假设', ' assumptions')) : '');
        if (st.ledgerDet.open) {
          renderLedgerBody(st.ledgerBody, ledger);
          st.ledgerRenderedSig = lSig;
        }
      }
    } else {
      setHidden(st.ledgerDet, true);
    }

    return true;
  }

  function summarize(rawText, step, c) {
    if (!isStructured(rawText, step)) return '';
    var parsed = parsePartial(rawText, step);
    var d = parsed.data || {};
    if (parsed.kind === 'review') {
      var v = String(d.verdict || '').toUpperCase();
      var cnt = Array.isArray(d.findings) ? d.findings.length : 0;
      return tr('审计 ', 'Review ') + (v || tr('研判中', 'running')) + (cnt ? (' · ' + cnt + tr(' 条发现', ' findings')) : '');
    }
    var act = String(d.action || '').toLowerCase();
    if (act === 'reply') return tr('直复 · ', 'Reply · ') + shortText(d.reply || d.answer || d.message || d.reason || '', 48);
    if (act === 'ask') return tr('澄清提问 · ', 'Clarify · ') + shortText(d.question || d.reason || '', 48);
    if (act === 'direct') {
      var exp = resolveExpertInfo(d.expertId != null ? d.expertId : d.expert_id, c);
      return tr('直派 ', 'Direct ') + (exp.name ? ('@' + exp.name + ' · ') : '') + shortText(d.instruction || d.reason || '', 44);
    }
    if (act === 'plan') {
      var tCnt = Array.isArray(d.tasks) ? d.tasks.length : 0;
      return tr('拆解 ', 'Plan ') + tCnt + tr(' 项任务 · ', ' tasks · ') + shortText(d.reason || '', 40);
    }
    return d.reason ? shortText(d.reason, 56) : tr('正在研判调度…', 'Orchestrating…');
  }

  if (typeof window !== 'undefined') {
    window.MasStreamJson = {
      isStructured: isStructured,
      parsePartial: parsePartial,
      render: render,
      summarize: summarize
    };
  }
})();
