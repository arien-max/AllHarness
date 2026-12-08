"""多Agent协作 · 网关 MCP 与 Skills 高效 FTS5 BM25 检索引擎与分层按需直出编排。"""
from __future__ import annotations

from collections import OrderedDict
import hashlib
import math
import re
import sqlite3
import threading
import time
from typing import Any, Callable

from . import collaboration_hermes, collaboration_mcp

_INDEX_LOCK = threading.RLock()
_MAX_LRU_CACHES = 8
_MCP_FTS_CACHE: OrderedDict[str, sqlite3.Connection] = OrderedDict()
_SKILL_FTS_CACHE: OrderedDict[str, sqlite3.Connection] = OrderedDict()

_CORE_READ = (
    "fs_read", "fs_read_batch", "fs_search", "fs_find",
    "code_symbols", "git_status", "git_diff", "git_log", "context_pack",
)
_CORE_WRITE = ("fs_edit", "fs_multi_edit", "fs_write", "fs_patch", "project_check")
_CORE_BYPASS = ("gateway_api_call",)

_SYNONYMS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("文件", "目录", "读取", "编辑", "写入", "路径"), ("fs", "file", "read", "edit", "write", "list", "stat")),
    (("批量", "批处理"), ("batch", "multi")),
    (("搜索", "查找", "检索", "grep"), ("search", "find", "list")),
    (("代码", "符号", "函数", "类", "重命名"), ("code", "symbol", "symbols", "rename")),
    (("回测", "量化", "因子", "选股", "策略", "收益"), ("quant", "backtest", "factor", "alpha")),
    (("审计", "审查", "核查", "质检", "门禁"), ("audit", "review", "check", "qa")),
    (("部署", "发布", "重启", "网关"), ("deploy", "gateway", "restart")),
    (("知识库", "文档", "百科", "记忆"), ("kb", "wiki", "doc", "memory")),
    (("浏览器", "网页", "截图", "页面", "前端", "ui"), ("browser", "playwright", "web", "screenshot", "ui", "frontend")),
    (("技能", "能力"), ("skill", "skills")),
    (("任务", "看板", "认领", "排队"), ("board", "task", "claim")),
    (("调度", "协作", "群聊", "主理人"), ("mesh", "collab", "agent", "dispatch")),
    (("git", "提交", "分支", "差异"), ("git", "commit", "branch", "diff", "status")),
)


def tokenize_capability_query(text: str, *, expand_synonyms: bool = True) -> list[str]:
    """中英双语 + 标识符拆分 + 领域同义词扩展分词。"""
    s = str(text or "").strip()[:512]
    if not s:
        return []
    tokens: list[str] = []
    # 1) 保留完整英文标识符并拆分 snake_case / camelCase / - / /
    for raw_tok in re.findall(r"[A-Za-z0-9_./:-]{2,}", s):
        low = raw_tok.lower()
        tokens.append(low)
        camel_split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", raw_tok)
        for sub in re.split(r"[_\-./:\s]+", camel_split):
            sub_l = sub.strip().lower()
            if len(sub_l) >= 2 and sub_l != low:
                tokens.append(sub_l)
    # 2) 中文 2-gram + 短词
    for seg in re.findall(r"[\u4e00-\u9fff]+", s):
        if len(seg) == 1:
            tokens.append(seg)
        else:
            if len(seg) <= 4:
                tokens.append(seg)
            for i in range(len(seg) - 1):
                tokens.append(seg[i : i + 2])
    # 3) 轻量同义词扩展
    if expand_synonyms:
        s_low = s.lower()
        for zh_keys, en_vals in _SYNONYMS:
            if any(k in s_low for k in zh_keys):
                tokens.extend(en_vals)
    return list(dict.fromkeys(tokens))[:48]


def _fts_str(tokens: list[str]) -> str:
    return " ".join(tokens)


def _rebuild_fts_conn(rows: list[tuple[str, str, str, str, str]]) -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute(
        "CREATE VIRTUAL TABLE cap_fts USING fts5(item_id UNINDEXED, group_key UNINDEXED, title, search_tokens, meta)"
    )
    conn.executemany(
        "INSERT INTO cap_fts (item_id, group_key, title, search_tokens, meta) VALUES (?,?,?,?,?)",
        rows,
    )
    return conn


def _query_fts(conn: sqlite3.Connection, query: str, *, limit: int) -> list[tuple[str, float]]:
    toks = tokenize_capability_query(query, expand_synonyms=True)
    if not toks:
        return []
    seen: dict[str, float] = {}

    def _run(expr: str, boost: float) -> None:
        if not expr:
            return
        try:
            sql = "SELECT item_id, bm25(cap_fts) AS r FROM cap_fts WHERE cap_fts MATCH ? ORDER BY r ASC LIMIT ?"
            for row in conn.execute(sql, (expr, limit * 3)).fetchall():
                iid = str(row["item_id"])
                sc = max(0.05, -float(row["r"] or 0.0)) * boost
                if iid not in seen or sc > seen[iid]:
                    seen[iid] = sc
        except sqlite3.OperationalError:
            pass

    if len(toks) >= 2:
        and_expr = " AND ".join(f'"{t.replace(chr(34), "")}"' for t in toks[:3])
        _run(and_expr, 1.8)
    or_expr = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in toks[:20])
    _run(or_expr, 1.0)
    ranked = sorted(seen.items(), key=lambda x: x[1], reverse=True)
    return ranked[:limit]


# ── 1) MCP 工具 FTS5 检索引擎 ────────────────────────────────────────────────

def _get_or_build_lru(cache: OrderedDict[str, sqlite3.Connection], sig: str, build_rows_fn: Callable[[], list[tuple[str, str, str, str, str]]]) -> sqlite3.Connection:
    conn = cache.get(sig)
    if conn is not None:
        cache.move_to_end(sig)
        return conn
    conn = _rebuild_fts_conn(build_rows_fn())
    cache[sig] = conn
    while len(cache) > _MAX_LRU_CACHES:
        _, old = cache.popitem(last=False)
        try:
            old.close()
        except Exception:
            pass
    return conn


def _query_mcp_fts_locked(items: list[dict[str, Any]], query: str, *, limit: int, force_refresh: bool = False) -> list[tuple[str, float]]:
    sig_src = "|".join(
        f"{x['server']}:{x['tool']}:{hashlib.sha1((str(x.get('description') or '') + '|' + ','.join(x.get('properties') or [])).encode('utf-8')).hexdigest()[:10]}"
        for x in items
    )
    sig = hashlib.sha1(sig_src.encode("utf-8")).hexdigest()

    def _rows() -> list[tuple[str, str, str, str, str]]:
        out = []
        for x in items:
            iid = f"{x['server']}::{x['tool']}"
            toks = tokenize_capability_query(
                f"{x['tool']} {x.get('toolset', '')} {x.get('description', '')} {' '.join(x.get('properties') or [])}",
                expand_synonyms=False,
            )
            out.append((iid, str(x["server"]), str(x["tool"]), _fts_str(toks), str(x.get("toolset") or "")))
        return out

    with _INDEX_LOCK:
        if force_refresh and sig in _MCP_FTS_CACHE:
            old_conn = _MCP_FTS_CACHE.pop(sig)
            try:
                old_conn.close()
            except Exception:
                pass
        conn = _get_or_build_lru(_MCP_FTS_CACHE, sig, _rows)
        return _query_fts(conn, query, limit=limit)


def search_mcp_tools(
    gateway_tools_map: dict[str, Any],
    external_servers: list[dict[str, Any]],
    query: str = "",
    *,
    server_filter: str = "",
    toolset_filter: str = "",
    hot_usage_map: dict[str, int] | None = None,
    registry: Any = None,
    refresh: bool = False,
    limit: int = 16,
) -> list[dict[str, Any]]:
    """对网关内置 MCP 与外部 MCP 工具执行 FTS5 BM25 + 热度综合检索。"""
    hot = hot_usage_map or {}
    candidates: list[dict[str, Any]] = []
    if not server_filter or server_filter == collaboration_mcp.BUILTIN_SERVER_ID:
        for t in (gateway_tools_map or {}).values():
            if isinstance(t, dict):
                t_name = str(t.get("name") or "")
                t_set = str(t.get("toolset") or "")
                t_desc = str(t.get("description") or "")
                t_ann = t.get("annotations") if isinstance(t.get("annotations"), dict) else {}
                t_sch = t.get("schema") if isinstance(t.get("schema"), dict) else {}
            else:
                t_name = str(getattr(t, "name", "") or "")
                t_set = str(getattr(t, "toolset", "") or "")
                t_desc = str(getattr(t, "description", "") or "")
                raw_ann = getattr(t, "annotations", None)
                raw_sch = getattr(t, "schema", None)
                t_ann = raw_ann if isinstance(raw_ann, dict) else {}
                t_sch = raw_sch if isinstance(raw_sch, dict) else {}
            if not t_name:
                continue
            if toolset_filter and t_set.lower() != toolset_filter.lower():
                continue
            candidates.append({
                "server": collaboration_mcp.BUILTIN_SERVER_ID,
                "tool": t_name,
                "toolset": t_set,
                "readOnly": bool(t_ann.get("readOnlyHint")),
                "description": t_desc[:220],
                "required": t_sch.get("required") or [],
                "properties": list((t_sch.get("properties") or {}).keys())[:15],
            })
    for srv in external_servers or []:
        sid = str(srv.get("id") or "")
        if not sid or (server_filter and server_filter != sid):
            continue
        ext_tools = srv.get("tools") or []
        if registry is not None:
            try:
                probed = registry.probe_server(sid, force=refresh)
                ext_tools = probed.get("tools") or ext_tools
            except Exception:
                pass
        for t in ext_tools:
            tname = str(t.get("name") or "")
            if not tname:
                continue
            sch = t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}
            candidates.append({
                "server": sid,
                "tool": tname,
                "toolset": "external",
                "readOnly": False,
                "description": str(t.get("description") or "")[:220],
                "required": sch.get("required") or [],
                "properties": list((sch.get("properties") or {}).keys())[:15],
            })

    if not candidates:
        return []
    q_raw = str(query or "").strip()
    lim = max(1, min(40, int(limit or 16)))
    if not q_raw:
        candidates.sort(key=lambda x: (hot.get(x["tool"], 0), 1 if x["server"] != collaboration_mcp.BUILTIN_SERVER_ID else 0), reverse=True)
        return candidates[:lim]

    by_id = {f"{x['server']}::{x['tool']}": x for x in candidates}
    fts_hits = _query_mcp_fts_locked(candidates, q_raw, limit=lim * 2, force_refresh=refresh)
    scored: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for iid, bm in fts_hits:
        item = by_id.get(iid)
        if not item:
            continue
        seen_ids.add(iid)
        h_cnt = hot.get(item["tool"], 0)
        sc = bm * (1.0 + 0.25 * math.log1p(h_cnt))
        scored.append({**item, "_score": sc})

    # 子串精准兜底
    q_low = q_raw.lower()
    for iid, item in by_id.items():
        if iid in seen_ids:
            continue
        hay = f"{item['tool']} {item['toolset']} {item['description']}".lower()
        if all(tok in hay for tok in q_low.split()):
            scored.append({**item, "_score": 0.4 + 0.1 * math.log1p(hot.get(item["tool"], 0))})

    scored.sort(key=lambda x: x.pop("_score", 0.0), reverse=True)
    return scored[:lim]


# ── 2) 网关 Skills FTS5 检索引擎 ─────────────────────────────────────────────

def _dedupe_skills(all_skills: list[dict[str, Any]], pinned_keys: set[str], hot: dict[str, int]) -> list[dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    for s in all_skills:
        nk = str(s.get("name") or s.get("id") or "").strip().lower()
        if not nk:
            continue
        cur = by_name.get(nk)
        if cur is None:
            by_name[nk] = s
            continue
        s_pin = nk in pinned_keys or str(s.get("id") or "").lower() in pinned_keys
        c_pin = nk in pinned_keys or str(cur.get("id") or "").lower() in pinned_keys
        if s_pin and not c_pin:
            by_name[nk] = s
        elif hot.get(str(s.get("name") or ""), 0) > hot.get(str(cur.get("name") or ""), 0):
            by_name[nk] = s
    return list(by_name.values())


def _query_skills_fts_locked(items: list[dict[str, Any]], query: str, *, limit: int) -> list[tuple[str, float]]:
    sig_src = "|".join(
        f"{x.get('id')}:{x.get('name')}:{hashlib.sha1(str(x.get('description') or '').encode('utf-8')).hexdigest()[:8]}"
        for x in items
    )
    sig = hashlib.sha1(sig_src.encode("utf-8")).hexdigest()

    def _rows() -> list[tuple[str, str, str, str, str]]:
        out = []
        for s in items:
            iid = str(s.get("id") or s.get("name") or "")
            toks = tokenize_capability_query(
                f"{s.get('name', '')} {s.get('description', '')} {s.get('clientLabel', '')}",
                expand_synonyms=False,
            )
            out.append((iid, str(s.get("harness") or ""), str(s.get("name") or ""), _fts_str(toks), str(s.get("origin") or "")))
        return out

    with _INDEX_LOCK:
        conn = _get_or_build_lru(_SKILL_FTS_CACHE, sig, _rows)
        return _query_fts(conn, query, limit=limit)


def search_gateway_skills(
    all_skills: list[dict[str, Any]],
    query: str = "",
    *,
    pinned_keys: set[str] | None = None,
    hot_usage_map: dict[str, int] | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    """对网关全量 Skills 执行去重 + FTS5 BM25 + 常用度综合检索。"""
    pins = pinned_keys or set()
    hot = hot_usage_map or {}
    deduped = _dedupe_skills(all_skills, pins, hot)
    if not deduped:
        return []
    lim = max(1, min(100, int(limit or 30)))
    q_raw = str(query or "").strip()
    if not q_raw:
        deduped.sort(
            key=lambda s: (
                1 if (str(s.get("id") or "").lower() in pins or str(s.get("name") or "").lower() in pins) else 0,
                hot.get(str(s.get("name") or ""), 0),
                str(s.get("name") or "").lower(),
            ),
            reverse=True,
        )
        return deduped[:lim]

    by_id = {str(s.get("id") or s.get("name") or ""): s for s in deduped}
    fts_hits = _query_skills_fts_locked(deduped, q_raw, limit=lim * 2)
    scored: list[tuple[float, dict[str, Any]]] = []
    seen_ids: set[str] = set()
    for iid, bm in fts_hits:
        item = by_id.get(iid)
        if not item:
            continue
        seen_ids.add(iid)
        sname = str(item.get("name") or "")
        is_pin = 1.0 if (str(item.get("id") or "").lower() in pins or sname.lower() in pins) else 0.0
        sc = bm * (1.0 + 0.25 * math.log1p(hot.get(sname, 0))) + is_pin * 2.0
        scored.append((sc, item))

    q_low = q_raw.lower()
    for iid, item in by_id.items():
        if iid in seen_ids:
            continue
        hay = f"{item.get('name', '')} {item.get('description', '')} {item.get('sourcePath', '')}".lower()
        if all(tok in hay for tok in q_low.split()):
            scored.append((0.45, item))

    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [pair[1] for pair in scored[:lim]]


# ── 3) 分层按需直出编排（严控上下文不浪费） ────────────────────────────────────

def select_hot_direct_mcp_tools(
    gateway_visible_by_name: dict[str, Any],
    policy: dict[str, Any],
    *,
    hot_usage_map: dict[str, int] | None = None,
    objective: str = "",
    max_slots: int = 16,
) -> list[str]:
    """选择精简直出核心集：基座工具 + 历史高频常用 MCP + 本轮 FTS5 Top-2 高相关工具。"""
    selected: list[str] = []
    seen: set[str] = set()

    def _add(name: str) -> None:
        if name not in seen and name in gateway_visible_by_name and len(selected) < max_slots:
            seen.add(name)
            selected.append(name)

    for n in _CORE_READ:
        _add(n)
    if policy.get("canWrite"):
        for n in _CORE_WRITE:
            _add(n)
    if policy.get("isBypass"):
        for n in _CORE_BYPASS:
            _add(n)

    # 补充历史高频常用工具
    if hot_usage_map:
        hot_sorted = sorted(hot_usage_map.items(), key=lambda kv: kv[1], reverse=True)
        for tname, cnt in hot_sorted:
            if cnt >= 1:
                _add(tname)

    # 补充本轮任务 FTS5 Top-2 高相关工具（仅当已有明确目标且高分命中）
    if str(objective or "").strip() and len(selected) < max_slots:
        hits = search_mcp_tools(gateway_visible_by_name, [], objective, hot_usage_map=hot_usage_map, limit=4)
        added_rel = 0
        for h in hits:
            if added_rel >= 2 or len(selected) >= max_slots:
                break
            tname = str(h.get("tool") or "")
            if tname and tname not in seen:
                _add(tname)
                added_rel += 1
    return selected


def build_compact_skills_prompt_index(
    board: Any,
    all_items: list[dict[str, Any]],
    total: int,
    objective: str,
    policy: dict[str, Any],
    *,
    hot_usage_map: dict[str, int] | None = None,
    include_paths: bool = False,
    max_items: int = 8,
    get_skill_fn: Callable[[Any, str], dict[str, Any] | None] | None = None,
) -> str:
    """严控上下文的 Skills 分层提示词索引：只注入置顶 + 常用 + FTS5 命中最相关（<=8 个），其余全部按需检索。"""
    pins = {x.lower() for x in (policy.get("pinnedSkills") or [])}
    hot = hot_usage_map or {}
    deduped = _dedupe_skills(all_items, pins, hot)
    if not deduped:
        return ""

    chosen: list[tuple[str, dict[str, Any]]] = []
    seen_names: set[str] = set()

    def _pick(tag: str, item: dict[str, Any]) -> bool:
        nk = str(item.get("name") or item.get("id") or "").strip().lower()
        if not nk or nk in seen_names or len(chosen) >= max_items:
            return False
        seen_names.add(nk)
        chosen.append((tag, item))
        return True

    # 1) 置顶 Skills
    for s in deduped:
        if str(s.get("id") or "").lower() in pins or str(s.get("name") or "").lower() in pins:
            _pick("[置顶] ", s)

    # 2) 历史高频常用 Skills（最多 3 个）
    hot_added = 0
    for s in sorted(deduped, key=lambda x: hot.get(str(x.get("name") or ""), 0), reverse=True):
        if hot_added >= 3:
            break
        sname = str(s.get("name") or "")
        if hot.get(sname, 0) >= 1 and _pick("[常用] ", s):
            hot_added += 1

    # 3) 本轮任务 FTS5 高分命中 Skills（补齐至 <= max_items）
    if str(objective or "").strip():
        rel_hits = search_gateway_skills(deduped, objective, pinned_keys=pins, hot_usage_map=hot, limit=max_items)
        for s in rel_hits:
            _pick("[相关] ", s)
    if len(chosen) < max_items:
        for s in deduped:
            if len(chosen) >= max_items:
                break
            _pick("", s)

    lines = [
        f"网关已注册 Skills 分层索引（共注册 {total} 项，去重 {len(deduped)} 个；为严控上下文仅展示置顶/常用/高相关 {len(chosen)} 项，其余全部通过 `gateway_skills_list(q=...)` 极速 FTS5 按需检索，再用 `gateway_skill_read` 读取全文"
        + ("，支持 `gateway_skill_run_script` 执行自带脚本" if policy.get("allowSkillScripts") else "")
        + "）："
    ]
    for tag, s in chosen:
        desc = re.sub(r"\s+", " ", str(s.get("description") or "")).strip()[:84]
        src_hint = f" · path={s.get('sourcePath')}" if (include_paths and s.get("sourcePath")) else ""
        lines.append(f"- {tag}`{s.get('name')}` (id={s.get('id')}, {s.get('clientLabel') or s.get('harness') or 'local'}): {desc}{src_hint}")

    remaining = max(0, len(deduped) - len(chosen))
    if remaining > 0:
        lines.append(f"…其余 {remaining} 个已注册 Skill 已建立 FTS5 极速索引，严禁全量列出，请按需调用 `gateway_skills_list(q=...)` 检索调用。")

    if pins and get_skill_fn is not None:
        pinned_blocks: list[str] = []
        for raw_pin in (policy.get("pinnedSkills") or [])[:4]:
            det = get_skill_fn(board, raw_pin)
            if det and det.get("content"):
                pinned_blocks.append(f"### 置顶 Skill：{det['name']}\n{det['content'][:2200]}")
        if pinned_blocks:
            lines.append("\n".join(pinned_blocks))
    return "\n".join(lines)
