// Lossless DOM & attribute i18n runtime for AllHarness Gateway Cockpit.
// Active only when lang === 'en' (or 'both'); switching back to 'zh' restores exact original nodes.
(function () {
  var CJK_RE = /[\u4e00-\u9fff]/;
  var SKIP_TAGS = { SCRIPT: 1, STYLE: 1, NOSCRIPT: 1, TEXTAREA: 1, CODE: 1, PRE: 1, KBD: 1, SAMP: 1, SVG: 1 };
  var SKIP_SELECTOR = '[contenteditable="true"],[data-i18n-skip],.log-pre,.rd-log,.cg-msg-text,.mas-msg-body,.kb-md-body,.hljs,pre,code,textarea';
  var ATTRS = ['title', 'placeholder', 'aria-label', 'data-tooltip'];

  var textRecords = new WeakMap();
  var attrRecords = new WeakMap();
  var trackedTextNodes = new Set();
  var trackedAttrEls = new Set();

  var observer = null;
  var pendingRoots = new Set();
  var flushScheduled = false;
  var applying = false;
  var currentLang = 'en';
  var reverseDict = null;

  var PREFIX_RULES = [
    ['新建', 'New '], ['创建', 'Create '], ['编辑', 'Edit '], ['修改', 'Modify '],
    ['删除', 'Delete '], ['移除', 'Remove '], ['查看', 'View '], ['导出', 'Export '],
    ['导入', 'Import '], ['全部', 'All '], ['暂无', 'No '], ['正在', ''],
    ['确认', 'Confirm '], ['同步', 'Sync '], ['复制', 'Copy '], ['打开', 'Open '],
    ['关闭', 'Close '], ['清空', 'Clear '], ['重置', 'Reset '], ['选择', 'Select '],
    ['搜索', 'Search '], ['检索', 'Search '], ['返回', 'Back to '], ['加载', 'Load '],
    ['配置', 'Configure '], ['管理', 'Manage '], ['启用', 'Enable '], ['停用', 'Disable '],
    ['已', ''], ['未', 'Not '], ['待', 'Pending ']
  ];
  var SUFFIX_RULES = [
    ['失败', ' failed'], ['成功', ' succeeded'], ['中…', '…'], ['中...', '...'],
    ['列表', ' List'], ['详情', ' Details'], ['设置', ' Settings'], ['配置', ' Config'],
    ['管理', ' Management'], ['统计', ' Stats'], ['记录', ' Records'], ['状态', ' Status'],
    ['类型', ' Type'], ['时间', ' Time']
  ];

  function getReverseDict() {
    if (reverseDict) return reverseDict;
    reverseDict = {};
    var dict = window.__AB_ZH_EN__;
    if (dict) {
      for (var k in dict) {
        if (Object.prototype.hasOwnProperty.call(dict, k)) {
          var v = dict[k];
          if (v && !Object.prototype.hasOwnProperty.call(reverseDict, v)) {
            reverseDict[v] = k;
          }
        }
      }
    }
    return reverseDict;
  }

  function lookupExact(s) {
    var dict = window.__AB_ZH_EN__;
    if (dict && Object.prototype.hasOwnProperty.call(dict, s)) return dict[s];
    return null;
  }

  function translateCore(trimmed, depth) {
    if (!trimmed || !CJK_RE.test(trimmed)) return trimmed;
    depth = depth || 0;
    var exact = lookupExact(trimmed);
    if (exact != null) return exact;

    var patterns = window.__AB_ZH_EN_PATTERNS__;
    if (Array.isArray(patterns)) {
      for (var i = 0; i < patterns.length; i++) {
        var pat = patterns[i][0], fn = patterns[i][1];
        if (pat.test(trimmed)) return trimmed.replace(pat, fn);
      }
    }

    // Compound splitting: "A：B", "A · B", "A / B", "A | B", "A (B)"
    var seps = ['：', ': ', ' · ', ' / ', ' | '];
    for (var s = 0; s < seps.length; s++) {
      var sep = seps[s];
      if (trimmed.indexOf(sep) !== -1) {
        var parts = trimmed.split(sep);
        if (parts.length >= 2 && parts.length <= 5) {
          var out = [];
          var allOk = true;
          for (var j = 0; j < parts.length; j++) {
            var p = parts[j].trim();
            if (!p) { out.push(''); continue; }
            if (!CJK_RE.test(p)) { out.push(p); continue; }
            var tp = translateCore(p, depth + 1);
            if (tp === p || CJK_RE.test(tp)) { allOk = false; break; }
            out.push(tp);
          }
          if (allOk) return out.join(sep === '：' ? ': ' : sep);
        }
      }
    }

    var paren = trimmed.match(/^(.+?)[（(]([^）)]+)[）)]$/);
    if (paren) {
      var a = paren[1].trim(), b = paren[2].trim();
      var ta = CJK_RE.test(a) ? translateCore(a, depth + 1) : a;
      var tb = CJK_RE.test(b) ? translateCore(b, depth + 1) : b;
      if (!CJK_RE.test(ta) && !CJK_RE.test(tb)) {
        return ta + ' (' + tb + ')';
      }
    }

    // Compositional prefix/suffix rules (only commit when inner term has zero CJK left)
    if (depth < 2 && trimmed.length <= 28) {
      for (var pi = 0; pi < PREFIX_RULES.length; pi++) {
        var pfx = PREFIX_RULES[pi][0], enPfx = PREFIX_RULES[pi][1];
        if (trimmed.length > pfx.length && trimmed.indexOf(pfx) === 0) {
          var rest = trimmed.slice(pfx.length).trim();
          var tRest = CJK_RE.test(rest) ? translateCore(rest, depth + 1) : rest;
          if (tRest && !CJK_RE.test(tRest)) {
            if (pfx === '正在') return tRest + '…';
            if (pfx === '已') return tRest;
            return enPfx + tRest;
          }
        }
      }
      for (var si = 0; si < SUFFIX_RULES.length; si++) {
        var sfx = SUFFIX_RULES[si][0], enSfx = SUFFIX_RULES[si][1];
        if (trimmed.length > sfx.length && trimmed.slice(-sfx.length) === sfx) {
          var stem = trimmed.slice(0, trimmed.length - sfx.length).trim();
          var tStem = CJK_RE.test(stem) ? translateCore(stem, depth + 1) : stem;
          if (tStem && !CJK_RE.test(tStem)) {
            return tStem + enSfx;
          }
        }
      }
    }

    return trimmed;
  }

  function translateText(raw, lang) {
    if (!raw || typeof raw !== 'string') return raw;
    if (lang === 'zh') {
      if (CJK_RE.test(raw)) return raw;
      var rLead = raw.match(/^\s*/)[0], rTrail = raw.match(/\s*$/)[0];
      var rCore = raw.slice(rLead.length, raw.length - rTrail.length);
      var rev = getReverseDict();
      if (rCore && Object.prototype.hasOwnProperty.call(rev, rCore)) {
        return rLead + rev[rCore] + rTrail;
      }
      return raw;
    }
    if (!CJK_RE.test(raw)) return raw;
    var lead = raw.match(/^\s*/)[0];
    var trail = raw.match(/\s*$/)[0];
    var core = raw.slice(lead.length, raw.length - trail.length);
    if (!core) return raw;
    var translated = translateCore(core, 0);
    if (translated === core || CJK_RE.test(translated)) return raw;
    if (lang === 'both') return lead + core + ' / ' + translated + trail;
    return lead + translated + trail;
  }

  function isSkippedElement(el) {
    if (!el || el.nodeType !== 1) return false;
    if (SKIP_TAGS[el.tagName]) return true;
    if (el.id === 'lang-toggle' || el.id === 'lang-toggle-badge') return true;
    if (typeof el.closest === 'function' && el.closest(SKIP_SELECTOR)) return true;
    return false;
  }

  function processTextNode(node, lang) {
    if (!node || node.nodeType !== 3) return;
    var parent = node.parentElement;
    if (!parent || isSkippedElement(parent)) return;
    if (parent.hasAttribute('data-i18n')) return;
    var val = node.nodeValue;
    if (!val || !CJK_RE.test(val)) return;

    var rec = textRecords.get(node);
    var orig = rec ? rec.orig : val;
    if (rec && val !== rec.translated && val !== rec.orig) {
      orig = val;
    }
    var next = translateText(orig, lang);
    if (next !== val) {
      textRecords.set(node, { orig: orig, translated: next });
      trackedTextNodes.add(node);
      node.nodeValue = next;
    }
  }

  function processElementAttrs(el, lang) {
    if (!el || el.nodeType !== 1 || isSkippedElement(el)) return;
    var map = attrRecords.get(el);
    for (var i = 0; i < ATTRS.length; i++) {
      var attr = ATTRS[i];
      if (el.hasAttribute('data-i18n-' + attr)) continue;
      var cur = el.getAttribute(attr);
      if (!cur || !CJK_RE.test(cur)) continue;
      var prev = map && map[attr];
      var orig = prev ? prev.orig : cur;
      if (prev && cur !== prev.translated && cur !== prev.orig) orig = cur;
      var next = translateText(orig, lang);
      if (next !== cur) {
        if (!map) { map = {}; attrRecords.set(el, map); }
        map[attr] = { orig: orig, translated: next };
        trackedAttrEls.add(el);
        el.setAttribute(attr, next);
      }
    }
  }

  function walkRoot(root, lang) {
    if (!root) return;
    if (root.nodeType === 3) {
      processTextNode(root, lang);
      return;
    }
    if (root.nodeType !== 1) return;
    if (isSkippedElement(root)) return;
    processElementAttrs(root, lang);

    if (typeof document.createTreeWalker === 'function') {
      var walker = document.createTreeWalker(root, 5 /* SHOW_ELEMENT | SHOW_TEXT */);
      var n = walker.currentNode;
      while (n) {
        if (n.nodeType === 1) {
          if (isSkippedElement(n)) {
            // Skip subtree by advancing past sibling
            var sib = n.nextSibling;
            while (!sib && n.parentNode && n.parentNode !== root) {
              n = n.parentNode;
              sib = n.nextSibling;
            }
            if (!sib) break;
            walker.currentNode = sib;
            n = sib;
            continue;
          }
          processElementAttrs(n, lang);
        } else if (n.nodeType === 3) {
          processTextNode(n, lang);
        }
        n = walker.nextNode();
      }
    }
  }

  function restoreAll() {
    trackedTextNodes.forEach(function (node) {
      var rec = textRecords.get(node);
      if (rec && node.nodeValue === rec.translated) {
        node.nodeValue = rec.orig;
      }
    });
    trackedTextNodes.clear();
    trackedAttrEls.forEach(function (el) {
      var map = attrRecords.get(el);
      if (!map) return;
      for (var k in map) {
        if (el.getAttribute(k) === map[k].translated) {
          el.setAttribute(k, map[k].orig);
        }
      }
    });
    trackedAttrEls.clear();
  }

  function flushPending() {
    flushScheduled = false;
    if (currentLang === 'zh') { pendingRoots.clear(); return; }
    applying = true;
    try {
      pendingRoots.forEach(function (r) { walkRoot(r, currentLang); });
      pendingRoots.clear();
    } finally {
      applying = false;
    }
  }

  function ensureObserver() {
    if (observer || typeof MutationObserver !== 'function' || !document.body) return;
    observer = new MutationObserver(function (mutations) {
      if (applying || currentLang === 'zh') return;
      for (var i = 0; i < mutations.length; i++) {
        var m = mutations[i];
        if (m.type === 'characterData') {
          pendingRoots.add(m.target);
        } else if (m.type === 'attributes') {
          pendingRoots.add(m.target);
        } else if (m.addedNodes && m.addedNodes.length) {
          for (var j = 0; j < m.addedNodes.length; j++) {
            pendingRoots.add(m.addedNodes[j]);
          }
        }
      }
      if (pendingRoots.size && !flushScheduled) {
        flushScheduled = true;
        Promise.resolve().then(flushPending);
      }
    });
    observer.observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true,
      attributes: true,
      attributeFilter: ATTRS
    });
  }

  function applyI18n(lang) {
    currentLang = (lang === 'zh' || lang === 'both') ? lang : 'en';
    applying = true;
    try {
      if (currentLang === 'zh') {
        if (observer) { observer.disconnect(); observer = null; }
        pendingRoots.clear();
        restoreAll();
      } else {
        if (document.body) {
          walkRoot(document.body, currentLang);
          ensureObserver();
        }
      }
    } finally {
      applying = false;
    }
  }

  window.__abTranslateText = translateText;
  window.__abI18nApply = applyI18n;

  if (typeof window.addEventListener === 'function') {
    var sweepingView = false;
    window.addEventListener('cockpit:viewchange', function () {
      if (sweepingView) return;
      if (currentLang !== 'zh') applyI18n(currentLang);
    });
    window.addEventListener('cockpit:langchange', function (ev) {
      if (sweepingView) return;
      sweepingView = true;
      try {
        var v = window.state && window.state.view;
        if (v === 'harnesses' && typeof window.harnessCatalogRender === 'function') window.harnessCatalogRender();
        if (v === 'chat' && typeof window.cgRenderWorkbench === 'function') window.cgRenderWorkbench();
        if (v && v !== 'tasks' && v !== 'chat') {
          window.dispatchEvent(new CustomEvent('cockpit:viewchange', { detail: { view: v, fromLang: true } }));
        }
        if (ev && ev.detail && ev.detail.lang === 'zh' && document.body) {
          // Reverse-translate any static English labels when booted in English and switched to Chinese
          var rev = getReverseDict();
          if (typeof document.createTreeWalker === 'function') {
            var w = document.createTreeWalker(document.body, 4 /* SHOW_TEXT */);
            var tn = w.nextNode();
            while (tn) {
              var p = tn.parentElement;
              if (p && !isSkippedElement(p) && !p.hasAttribute('data-i18n')) {
                var val = tn.nodeValue;
                if (val && !CJK_RE.test(val)) {
                  var ld = val.match(/^\s*/)[0], tr = val.match(/\s*$/)[0];
                  var cr = val.slice(ld.length, val.length - tr.length);
                  if (cr && Object.prototype.hasOwnProperty.call(rev, cr)) {
                    tn.nodeValue = ld + rev[cr] + tr;
                  }
                }
              }
              tn = w.nextNode();
            }
          }
        }
      } finally {
        sweepingView = false;
      }
    });
    window.addEventListener('storage', function (ev) {
      if (!ev || (ev.key !== 'allharness.lang' && ev.key !== 'allharness.cockpit.lang' && ev.key !== ('flow' + 'ops.lang') && ev.key !== ('flow' + 'ops.cockpit.lang'))) return;
      var next = ev.newValue === 'zh' ? 'zh' : (ev.newValue === 'both' ? 'both' : 'en');
      if (typeof applyLang === 'function' && window.state && window.state.lang !== next) {
        applyLang(next);
      }
    });
  }
})();
