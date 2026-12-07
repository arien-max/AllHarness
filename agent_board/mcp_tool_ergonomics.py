"""Tool ergonomics, argument normalization, smart edit v2, pre-write syntax gating & health analytics.

Pure-stdlib module serving both external MCP clients (`mcp_http.py` / `mcp_catalog_ext.py`)
and internal collaboration agents (`collaboration_tools.py`).
"""
from __future__ import annotations

import ast
import copy
import difflib
import json
import math
import os
from pathlib import Path
import re
import time
from typing import Any
import xml.etree.ElementTree as ET

_INT_STR_RE = re.compile(r"^[+-]?\d+$")

_COMMON_KEY_ALIASES: dict[str, str] = {
    "file_path": "path",
    "filePath": "path",
    "filepath": "path",
    "file_paths": "paths",
    "filePaths": "paths",
    "old_string": "target",
    "oldString": "target",
    "old_text": "target",
    "oldText": "target",
    "search": "target",
    "new_string": "replacement",
    "newString": "replacement",
    "new_text": "replacement",
    "newText": "replacement",
    "replace": "replacement",
    "start_line": "startLine",
    "end_line": "endLine",
    "replace_all": "replaceAll",
    "dry_run": "dryRun",
    "auto_rebase": "autoRebase",
    "match_mode": "matchMode",
    "expected_sha256": "expectedSha256",
    "sha256": "expectedSha256",
    "verify_syntax": "verifySyntax",
    "near_line": "nearLine",
    "task_id": "taskId",
    "from_path": "fromPath",
    "to_path": "toPath",
    "old_name": "oldName",
    "new_name": "newName",
    "include_outline": "includeOutline",
    "case_sensitive": "caseSensitive",
    "is_regex": "isRegex",
    "regex": "isRegex",
    "context_lines": "contextLines",
    "max_results": "maxResults",
    "max_per_file": "maxPerFile",
    "exclude_glob": "excludeGlob",
    "file_type": "fileType",
    "word_boundary": "wordBoundary",
    "include_symbol": "includeSymbol",
    "include_sha256": "includeSha256",
    "with_line_numbers": "withLineNumbers",
    "metadata_only": "metadataOnly",
    "create_only": "createOnly",
    "only_failing": "onlyFailing",
    "window_hours": "windowHours",
    "claimed_only": "claimedOnly",
    "scope_only": "claimedOnly",
    "only_claimed": "claimedOnly",
    "include_image": "includeImage",
    "skill_id": "id",
    "skillId": "id",
    "page_size": "pageSize",
}


def _coerce_value(val: Any, prop_schema: dict[str, Any], path_label: str, notes: list[str]) -> Any:
    if not isinstance(prop_schema, dict):
        return val
    kind = prop_schema.get("type")

    if kind == "integer":
        if isinstance(val, str):
            s = val.strip()
            if _INT_STR_RE.match(s):
                notes.append(f"{path_label}: str->int")
                return int(s)
        return val

    if kind == "number":
        if isinstance(val, str):
            s = val.strip()
            try:
                num = float(s)
                if math.isfinite(num):
                    notes.append(f"{path_label}: str->float")
                    return num
            except ValueError:
                pass
        return val

    if kind == "boolean":
        if isinstance(val, str):
            low = val.strip().lower()
            if low in ("true", "1", "yes"):
                notes.append(f"{path_label}: str->bool(True)")
                return True
            if low in ("false", "0", "no"):
                notes.append(f"{path_label}: str->bool(False)")
                return False
        return val

    if kind == "string":
        enum_vals = prop_schema.get("enum")
        if isinstance(val, str) and isinstance(enum_vals, list) and val not in enum_vals:
            low = val.strip().lower()
            for cand in enum_vals:
                if isinstance(cand, str) and cand.lower() == low:
                    notes.append(f"{path_label}: enum->{cand}")
                    return cand
        return val

    if kind == "array":
        item_schema = prop_schema.get("items")
        if isinstance(val, str) and isinstance(item_schema, dict) and item_schema.get("type") == "string":
            s = val.strip()
            if s:
                notes.append(f"{path_label}: str->list[str]")
                return [s]
            return val
        if isinstance(val, list) and isinstance(item_schema, dict):
            return [
                _coerce_object(it, item_schema, f"{path_label}[{idx}]", notes)
                if item_schema.get("type") == "object" and isinstance(it, dict)
                else _coerce_value(it, item_schema, f"{path_label}[{idx}]", notes)
                for idx, it in enumerate(val)
            ]
        return val

    if kind == "object" and isinstance(val, dict):
        return _coerce_object(val, prop_schema, path_label, notes)

    return val


def _coerce_object(
    obj: dict[str, Any],
    schema: dict[str, Any],
    prefix: str,
    notes: list[str],
    *,
    tool_name: str = "",
) -> dict[str, Any]:
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    req = set(schema.get("required") or [])
    out: dict[str, Any] = copy.deepcopy(obj)

    # 1) Tool-specific cross-aliases
    if tool_name == "fs_search" and "pattern" in out and "query" in props and out.get("query") in (None, ""):
        out["query"] = out.pop("pattern")
        notes.append(f"{prefix}.pattern->query")
    elif tool_name == "fs_find" and "query" in out and "pattern" in props and out.get("pattern") in (None, ""):
        out["pattern"] = out.pop("query")
        notes.append(f"{prefix}.query->pattern")

    if "limit" in out and "limit" not in props and "maxResults" in props and out.get("maxResults") is None:
        out["maxResults"] = out.pop("limit")
        notes.append(f"{prefix}.limit->maxResults")
    elif "limit" in out and "limit" not in props and "pageSize" in props and out.get("pageSize") is None:
        out["pageSize"] = out.pop("limit")
        notes.append(f"{prefix}.limit->pageSize")

    # 2) Common aliases (only when canonical key exists in schema and is absent/None)
    for alias, canon in _COMMON_KEY_ALIASES.items():
        if alias in out and canon in props and out.get(canon) is None:
            val = out.pop(alias)
            if val is not None:
                out[canon] = val
                notes.append(f"{prefix}.{alias}->{canon}")

    # 3) Strip None for optional fields
    for k in list(out.keys()):
        if out[k] is None and k not in req:
            del out[k]
            notes.append(f"{prefix}.{k}: drop None")

    # 4) Scalar/nested coercion
    for k in list(out.keys()):
        if k in props:
            out[k] = _coerce_value(out[k], props[k], f"{prefix}.{k}", notes)

    return out


def normalize_tool_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    schema: dict[str, Any],
) -> tuple[dict[str, Any], list[str]]:
    """Return a normalized copy of `arguments` without mutating caller input."""
    if not isinstance(arguments, dict):
        return {}, []
    if not isinstance(schema, dict) or schema.get("type") != "object":
        return copy.deepcopy(arguments), []
    notes: list[str] = []
    norm = _coerce_object(arguments, schema, "$", notes, tool_name=str(tool_name or ""))
    return norm, notes


def normalize_batch_args(args: dict[str, Any]) -> dict[str, Any]:
    """Normalize nested sub-call arguments inside `mcp_batch`."""
    if not isinstance(args, dict):
        return args
    calls = args.get("calls")
    if not isinstance(calls, list):
        return args
    from . import mcp_catalog

    out = dict(args)
    norm_calls: list[Any] = []
    for raw_call in calls:
        if not isinstance(raw_call, dict):
            norm_calls.append(raw_call)
            continue
        tname = str(raw_call.get("tool") or "").strip()
        targs = raw_call.get("arguments")
        tool = mcp_catalog.TOOLS_BY_NAME.get(tname)
        if tool is not None and isinstance(targs, dict):
            norm_targs, _ = normalize_tool_arguments(tname, targs, tool.schema)
            norm_calls.append({**raw_call, "arguments": norm_targs})
        else:
            norm_calls.append(raw_call)
    out["calls"] = norm_calls
    return out


def enrich_schema_error(err_msg: str, arguments: Any, schema: dict[str, Any]) -> dict[str, Any]:
    """Build actionable validation recovery payload with didYouMean and requiredFields."""
    props = schema.get("properties") if isinstance(schema, dict) and isinstance(schema.get("properties"), dict) else {}
    req = list(schema.get("required") or []) if isinstance(schema, dict) else []
    did_you_mean: dict[str, str] = {}
    if isinstance(arguments, dict) and props:
        prop_names = list(props.keys())
        for k in arguments.keys():
            if k not in props:
                matches = difflib.get_close_matches(str(k), prop_names, n=1, cutoff=0.55)
                if matches:
                    did_you_mean[str(k)] = matches[0]
    hint_parts = []
    if req:
        hint_parts.append(f"必填参数: {', '.join(req)}")
    if did_you_mean:
        hint_parts.append("疑似拼写映射: " + ", ".join(f"{k}->{v}" for k, v in did_you_mean.items()))
    return {
        "ok": False,
        "error": err_msg,
        "requiredFields": req,
        "didYouMean": did_you_mean,
        "hint": "；".join(hint_parts) if hint_parts else "请核对工具入参 Schema 类型与必填字段。",
    }


def normalize_rel_path_for_root(root_str: str, raw_path: str) -> str:
    """Convert an in-root absolute path to a relative POSIX path; leave out-of-root paths untouched."""
    raw = str(raw_path or "").strip()
    if not raw or raw == ".":
        return raw
    norm = raw.replace("\\", "/")
    while norm.startswith("./") and len(norm) > 2:
        norm = norm[2:]
    is_abs = os.path.isabs(norm) or (len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha())
    if not is_abs:
        return norm
    try:
        root = Path(root_str).resolve()
        cand = Path(raw).resolve()
        if cand == root:
            return "."
        if root in cand.parents:
            return cand.relative_to(root).as_posix()
    except OSError:
        pass
    return raw_path


def resolve_project_path_arg(raw_path: str, project_arg: str, ctx: Any) -> tuple[str, str, str]:
    """Safely normalize an in-root absolute path and bind/validate its owning project.

    Returns (normalized_path_or_raw, effective_project_arg, conflict_error).
    """
    raw = str(raw_path or "").strip()
    explicit_proj = str(project_arg or getattr(ctx, "project", "") or "").strip()
    if not raw or raw == ".":
        return raw, explicit_proj, ""
    norm = raw.replace("\\", "/")
    is_abs = os.path.isabs(norm) or (len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha())
    if not is_abs:
        return normalize_rel_path_for_root(".", norm), explicit_proj, ""

    board = getattr(ctx, "board", None)
    if board is None:
        return raw_path, explicit_proj, ""
    try:
        from . import mcp_fs

        projects = mcp_fs._list_registered_projects(board)
        # Longest root first so nested subprojects match their deepest owning root.
        ranked: list[tuple[int, str, str]] = []
        for p in projects:
            pkey = str(p.get("key") or "").strip()
            proot = str(p.get("root") or "").strip()
            if not pkey or not proot:
                continue
            try:
                res_root = str(Path(proot).resolve())
            except OSError:
                res_root = proot
            ranked.append((len(res_root), pkey, res_root))
        ranked.sort(key=lambda item: -item[0])

        matched_key = ""
        matched_rel = ""
        for _, pkey, proot in ranked:
            converted = normalize_rel_path_for_root(proot, raw)
            if converted != raw:
                matched_key = pkey
                matched_rel = converted
                break

        if not matched_key:
            return raw_path, explicit_proj, ""
        if explicit_proj and explicit_proj != matched_key:
            return "", explicit_proj, f"绝对路径属于项目 '{matched_key}'，与指定的 project='{explicit_proj}' 不一致，已拒绝跨项目访问"
        return matched_rel, matched_key, ""
    except Exception:
        return raw_path, explicit_proj, ""


def prenormalize_project_path_arg(raw_path: str, project_arg: str, ctx: Any) -> str:
    """Legacy wrapper: converts in-root abs path only when explicit project matches or single project exists."""
    rel, matched_key, conflict_err = resolve_project_path_arg(raw_path, project_arg, ctx)
    if conflict_err:
        return raw_path
    explicit_proj = str(project_arg or getattr(ctx, "project", "") or "").strip()
    if explicit_proj and matched_key == explicit_proj:
        return rel
    board = getattr(ctx, "board", None)
    if board is not None and matched_key:
        try:
            from . import mcp_fs
            if len(mcp_fs._list_registered_projects(board)) == 1:
                return rel
        except Exception:
            pass
    return raw_path if os.path.isabs(str(raw_path or "").strip()) or (len(str(raw_path or "").strip()) >= 2 and str(raw_path or "").strip()[1] == ":") else rel


# ── Smart Edit Engine v2 ─────────────────────────────────────────────────────


def _leading_indent(line: str) -> str:
    i = 0
    while i < len(line) and line[i] in (" ", "\t"):
        i += 1
    return line[:i]


def _common_nonempty_indent(lines: list[str]) -> str:
    indents = [_leading_indent(ln) for ln in lines if ln.strip()]
    if not indents:
        return ""
    prefix = indents[0]
    for ind in indents[1:]:
        while prefix and not ind.startswith(prefix):
            prefix = prefix[:-1]
    return prefix


def _reindent_replacement(orig_lines: list[str], target_lines: list[str], rep_lines: list[str]) -> list[str]:
    """Preserve file's actual leading indentation when target indent drifted."""
    orig_ind = _common_nonempty_indent(orig_lines)
    targ_ind = _common_nonempty_indent(target_lines)
    if orig_ind == targ_ind:
        return rep_lines
    out: list[str] = []
    for ln in rep_lines:
        if not ln.strip():
            out.append("")
            continue
        if targ_ind:
            stripped = ln[len(targ_ind):] if ln.startswith(targ_ind) else ln.lstrip(" \t")
            out.append(orig_ind + stripped)
        else:
            # targ_ind is empty: guard against double-indenting if rep_lines already start with orig_ind
            if orig_ind and ln.startswith(orig_ind):
                out.append(ln)
            else:
                out.append(orig_ind + ln)
    return out


def _find_exact_line_spans(cur_lines: list[str], target_lines: list[str]) -> list[tuple[int, int]]:
    n = len(target_lines)
    if n == 0 or n > len(cur_lines):
        return []
    first = target_lines[0]
    hits: list[tuple[int, int]] = []
    for i in range(0, len(cur_lines) - n + 1):
        if cur_lines[i] == first and cur_lines[i : i + n] == target_lines:
            hits.append((i, i + n))
    return hits


def _find_rstrip_line_spans(cur_lines: list[str], target_lines: list[str]) -> list[tuple[int, int]]:
    n = len(target_lines)
    if n == 0 or n > len(cur_lines):
        return []
    norm_t = [ln.rstrip() for ln in target_lines]
    norm_c = [ln.rstrip() for ln in cur_lines]
    hits: list[tuple[int, int]] = []
    for i in range(0, len(cur_lines) - n + 1):
        if norm_c[i : i + n] == norm_t:
            hits.append((i, i + n))
    return hits


def _find_whitespace_tolerant_span(cur_lines: list[str], target_lines: list[str]) -> list[tuple[int, int]]:
    n = len(target_lines)
    if n == 0 or n > len(cur_lines):
        return []
    norm_t = [ln.strip() for ln in target_lines]
    norm_c = [ln.strip() for ln in cur_lines]
    hits: list[tuple[int, int]] = []
    for i in range(0, len(cur_lines) - n + 1):
        if norm_c[i : i + n] == norm_t:
            hits.append((i, i + n))
    return hits


def _select_span_disambiguated(
    spans: list[tuple[int, int]],
    cur_lines: list[str],
    *,
    near_line: int | None,
    occurrence: int | None,
) -> tuple[tuple[int, int] | None, dict[str, Any] | None]:
    """Select one span via occurrence or nearLine, or return candidate diagnostics."""
    if len(spans) == 1:
        return spans[0], None
    if occurrence is not None:
        idx = occurrence - 1 if occurrence > 0 else (len(spans) + occurrence)
        if 0 <= idx < len(spans):
            return spans[idx], None
    if near_line is not None and near_line >= 1:
        target_0 = near_line - 1
        scored = sorted(
            ((abs(((s + e - 1) / 2.0) - target_0), abs(s - target_0), s, e) for s, e in spans),
            key=lambda x: (x[0], x[1]),
        )
        if len(scored) == 1 or scored[0][0] < scored[1][0]:
            return (scored[0][2], scored[0][3]), None
    cands = []
    for occ_idx, (s, e) in enumerate(spans[:8], start=1):
        prev = "\n".join(cur_lines[s : min(e, s + 3)])[:180]
        cands.append({"occurrence": occ_idx, "line": s + 1, "endLine": e, "preview": prev})
    return None, {
        "reason": "multiple_matches",
        "matchCount": len(spans),
        "candidates": cands,
        "hint": "匹配到多处；请传 nearLine=<行号>、occurrence=<第几处>、replaceAll=true 或提供更长上下文。",
    }


def _candidate_anchor_indices(cur_lines: list[str], target_lines: list[str]) -> list[int]:
    """Pre-filter candidate start indices so mismatch diagnostics stay <15ms on 2200-line files."""
    n = len(target_lines)
    total = len(cur_lines)
    if total == 0 or n == 0:
        return []
    anchors = [ln.strip() for ln in target_lines if ln.strip()]
    if not anchors:
        return list(range(0, max(1, total - n + 1)))
    anchor_tokens = set(re.findall(r"[A-Za-z0-9_]{2,}", " ".join(anchors[:6])))
    scored_starts: list[tuple[int, int]] = []
    for i in range(0, max(1, total - n + 1)):
        win = cur_lines[i : min(total, i + n)]
        win_txt = " ".join(win)
        hits = sum(1 for tok in anchor_tokens if tok in win_txt) if anchor_tokens else 0
        if hits > 0 or total <= 120:
            scored_starts.append((hits, i))
    if not scored_starts:
        return list(range(0, max(1, total - n + 1), max(1, n // 2)))
    scored_starts.sort(key=lambda x: (-x[0], x[1]))
    return [i for _, i in scored_starts[:40]]


def _find_fuzzy_spans(
    cur_lines: list[str],
    target_lines: list[str],
    *,
    near_line: int | None = None,
) -> tuple[list[tuple[float, int, int]], bool]:
    """Find fuzzy line-block candidates; returns (sorted (ratio, s, e), confident_unique)."""
    n = len(target_lines)
    if n < 2 or len(cur_lines) == 0:
        return [], False
    targ_norm = "\n".join(ln.strip() for ln in target_lines)
    cand_starts = _candidate_anchor_indices(cur_lines, target_lines)
    scored: list[tuple[float, int, int]] = []
    seen_spans: set[tuple[int, int]] = set()
    for s in cand_starts:
        e = min(len(cur_lines), s + n)
        if (s, e) in seen_spans:
            continue
        seen_spans.add((s, e))
        win_norm = "\n".join(ln.strip() for ln in cur_lines[s:e])
        ratio = difflib.SequenceMatcher(None, targ_norm, win_norm, autojunk=False).ratio()
        if ratio >= 0.55:
            scored.append((ratio, s, e))
    scored.sort(key=lambda x: (-x[0], x[1]))
    if not scored:
        return [], False
    best_r, bs, be = scored[0]
    if best_r >= 0.92:
        if len(scored) == 1 or (best_r - scored[1][0]) >= 0.06:
            return scored[:3], True
        if near_line is not None:
            near_hits = [x for x in scored if x[0] >= 0.92 and abs((x[1] + 1) - near_line) <= 15]
            if len(near_hits) == 1:
                return [near_hits[0]], True
    return scored[:3], False


def diagnose_edit_mismatch(cur_lines: list[str], target_lines: list[str]) -> dict[str, Any]:
    """Return top-2 closest matching line spans when an edit target fails to match."""
    n = max(1, len(target_lines))
    targ_norm = "\n".join(ln.strip() for ln in target_lines)
    cand_starts = _candidate_anchor_indices(cur_lines, target_lines)
    scored: list[tuple[float, int, int]] = []
    for s in cand_starts:
        e = min(len(cur_lines), s + n)
        win_norm = "\n".join(ln.strip() for ln in cur_lines[s:e])
        ratio = difflib.SequenceMatcher(None, targ_norm, win_norm, autojunk=False).ratio()
        scored.append((ratio, s, e))
    scored.sort(key=lambda x: (-x[0], x[1]))
    closest = []
    for ratio, s, e in scored[:2]:
        if ratio < 0.25:
            continue
        closest.append({
            "startLine": s + 1,
            "endLine": e,
            "similarity": round(ratio, 3),
            "actualText": "\n".join(cur_lines[s:e])[:600],
        })
    return {
        "reason": "target_not_found",
        "closestMatches": closest,
        "hint": "请核对 closestMatches 中的实际行号与缩进，或使用 matchMode='smart' / 'line_range'。",
    }


def apply_smart_edits_v2(
    lf_before: str,
    edits: list[dict[str, Any]],
    *,
    match_mode: str = "exact",
) -> tuple[str, int, str, dict[str, Any]]:
    """Apply edits with `exact`, `whitespace`, `smart`, or `line_range` matching + rich diagnostics."""
    mode = str(match_mode or "exact").strip().lower()
    if mode not in ("exact", "whitespace", "smart", "line_range"):
        return "", 0, f"不支持的 matchMode: {mode}", {"reason": "invalid_match_mode"}

    cur = lf_before
    total_replaced = 0
    for idx, item in enumerate(edits, start=1):
        old_str = item.get("target")
        new_str = item.get("replacement")
        start_ln = item.get("startLine")
        end_ln = item.get("endLine")
        replace_all = bool(item.get("replaceAll", False))
        near_line_raw = item.get("nearLine")
        occ_raw = item.get("occurrence")
        near_line = int(near_line_raw) if isinstance(near_line_raw, int) and not isinstance(near_line_raw, bool) else None
        occurrence = int(occ_raw) if isinstance(occ_raw, int) and not isinstance(occ_raw, bool) else None

        if not isinstance(new_str, str):
            return "", 0, f"第 {idx} 项 edit 的 replacement 必须是字符串", {}
        new_norm = new_str.replace("\r\n", "\n")

        if mode == "line_range" and start_ln is not None:
            try:
                s_i = int(start_ln)
                e_i = int(end_ln if end_ln is not None else s_i)
            except (TypeError, ValueError):
                return "", 0, f"第 {idx} 项 edit 的 startLine/endLine 必须是整数", {}
            lines = cur.split("\n")
            if s_i < 1 or e_i < s_i or e_i > len(lines):
                return "", 0, f"第 {idx} 项 edit 行区间 [{s_i}, {e_i}] 超出文件范围 (1..{len(lines)})", {"totalLines": len(lines)}
            slice_text = "\n".join(lines[s_i - 1 : e_i])
            if isinstance(old_str, str) and old_str:
                old_norm = old_str.replace("\r\n", "\n")
                if old_norm not in slice_text and old_norm.strip() != slice_text.strip():
                    return (
                        "",
                        0,
                        f"第 {idx} 项 edit 在行区间 [{s_i}, {e_i}] 未匹配到期望的 target 锚点",
                        {"reason": "line_range_mismatch", "actualSlice": slice_text[:600]},
                    )
            rep_lines = new_norm.split("\n") if new_norm != "" else []
            lines[s_i - 1 : e_i] = rep_lines
            cur = "\n".join(lines)
            total_replaced += 1
            continue

        if not isinstance(old_str, str) or not old_str:
            return "", 0, f"第 {idx} 项 edit 的 target 必须是非空字符串", {}
        old_norm = old_str.replace("\r\n", "\n")
        cur_lines = cur.split("\n")
        t_lines = old_norm.split("\n")
        rep_lines = new_norm.split("\n") if new_norm != "" else []

        # 1) Exact match (supports inline substrings too)
        count = cur.count(old_norm)
        if count > 0:
            if count == 1 or replace_all:
                cur = cur.replace(old_norm, new_norm) if replace_all else cur.replace(old_norm, new_norm, 1)
                total_replaced += count if replace_all else 1
                continue
            # Multiple exact matches: disambiguate via line spans if line-aligned, else char offsets
            spans = _find_exact_line_spans(cur_lines, t_lines)
            if len(spans) == count:
                chosen, diag = _select_span_disambiguated(spans, cur_lines, near_line=near_line, occurrence=occurrence)
                if chosen is not None:
                    s_idx, e_idx = chosen
                    cur_lines[s_idx:e_idx] = rep_lines
                    cur = "\n".join(cur_lines)
                    total_replaced += 1
                    continue
                return "", 0, f"第 {idx} 项 edit 的 target 匹配到 {count} 处，请提供更长的上下文或设置 replaceAll=true", diag or {}
            # Substring multi-match (e.g. inline token): O(n) incremental line counting + cap
            positions: list[tuple[int, int]] = []
            pos = 0
            last_pos = 0
            cur_ln = 1
            max_pos_cap = 2000
            capped_positions = False
            while True:
                hit = cur.find(old_norm, pos)
                if hit < 0:
                    break
                cur_ln += cur.count("\n", last_pos, hit)
                last_pos = hit
                positions.append((hit, cur_ln))
                pos = hit + len(old_norm)
                if len(positions) >= max_pos_cap:
                    capped_positions = True
                    break
            chosen_pos: int | None = None
            if occurrence is not None and not capped_positions:
                oi = occurrence - 1 if occurrence > 0 else (len(positions) + occurrence)
                if 0 <= oi < len(positions):
                    chosen_pos = positions[oi][0]
            elif near_line is not None and not capped_positions:
                by_dist = sorted((abs(ln - near_line), off) for off, ln in positions)
                if len(by_dist) == 1 or by_dist[0][0] < by_dist[1][0]:
                    chosen_pos = by_dist[0][1]
            if chosen_pos is not None:
                cur = cur[:chosen_pos] + new_norm + cur[chosen_pos + len(old_norm) :]
                total_replaced += 1
                continue
            cands = [
                {"occurrence": i, "line": ln, "preview": cur_lines[ln - 1][:160] if 1 <= ln <= len(cur_lines) else ""}
                for i, (_, ln) in enumerate(positions[:8], start=1)
            ]
            return (
                "",
                0,
                f"第 {idx} 项 edit 的 target 匹配到 {count} 处，请提供更长的上下文或设置 replaceAll=true",
                {"reason": "multiple_matches", "matchCount": count, "candidates": cands, **({"candidatesCapped": True} if capped_positions else {})},
            )

        # 2) Whitespace / Smart cascade
        if mode in ("whitespace", "smart"):
            if mode == "smart":
                r_spans = _find_rstrip_line_spans(cur_lines, t_lines)
                if r_spans:
                    if replace_all:
                        for s_idx, e_idx in reversed(r_spans):
                            cur_lines[s_idx:e_idx] = rep_lines
                            total_replaced += 1
                        cur = "\n".join(cur_lines)
                        continue
                    chosen, diag = _select_span_disambiguated(r_spans, cur_lines, near_line=near_line, occurrence=occurrence)
                    if chosen is not None:
                        s_idx, e_idx = chosen
                        cur_lines[s_idx:e_idx] = rep_lines
                        cur = "\n".join(cur_lines)
                        total_replaced += 1
                        continue
                    return "", 0, f"第 {idx} 项 edit（smart/rstrip 模式）匹配到 {len(r_spans)} 处", diag or {}

            ws_spans = _find_whitespace_tolerant_span(cur_lines, t_lines)
            if ws_spans:
                if replace_all:
                    for s_idx, e_idx in reversed(ws_spans):
                        adj_rep = _reindent_replacement(cur_lines[s_idx:e_idx], t_lines, rep_lines)
                        cur_lines[s_idx:e_idx] = adj_rep
                        total_replaced += 1
                    cur = "\n".join(cur_lines)
                    continue
                chosen, diag = _select_span_disambiguated(ws_spans, cur_lines, near_line=near_line, occurrence=occurrence)
                if chosen is not None:
                    s_idx, e_idx = chosen
                    adj_rep = _reindent_replacement(cur_lines[s_idx:e_idx], t_lines, rep_lines)
                    cur_lines[s_idx:e_idx] = adj_rep
                    cur = "\n".join(cur_lines)
                    total_replaced += 1
                    continue
                return "", 0, f"第 {idx} 项 edit（{mode} 模式）匹配到 {len(ws_spans)} 处，请提供更长上下文或设置 replaceAll=true", diag or {}

            if mode == "smart":
                fuzzy_cands, unique_ok = _find_fuzzy_spans(cur_lines, t_lines, near_line=near_line)
                if unique_ok and fuzzy_cands:
                    _, s_idx, e_idx = fuzzy_cands[0]
                    adj_rep = _reindent_replacement(cur_lines[s_idx:e_idx], t_lines, rep_lines)
                    cur_lines[s_idx:e_idx] = adj_rep
                    cur = "\n".join(cur_lines)
                    total_replaced += 1
                    continue

            diag = diagnose_edit_mismatch(cur_lines, t_lines)
            return "", 0, f"第 {idx} 项 edit（{mode} 模式）未找到匹配的 target 文本", diag

        diag = diagnose_edit_mismatch(cur_lines, t_lines)
        return "", 0, f"第 {idx} 项 edit 未在文件中找到完全匹配的 target 文本（请先用 fs_read 确认缩进和内容）", diag

    return cur, total_replaced, "", {}


# ── Pre-Write Syntax Gate ────────────────────────────────────────────────────


_BRACE_PAIRS = {"(": ")", "[": "]", "{": "}"}
_BRACE_CLOSE = {")": "(", "]": "[", "}": "{"}
_REGEX_PREV_CHARS = frozenset("=(,:;!?[{+-*%&|^~<>")


def _validate_brace_lang_syntax(rel_posix: str, lf_text: str) -> dict[str, Any]:
    """Conservative lexical syntax check for JS/TS/Vue (<script>) in pure stdlib (<2ms)."""
    ext = Path(str(rel_posix or "")).suffix.lower()
    lang = "vue-script" if ext == ".vue" else "js/ts"
    segments: list[tuple[int, str]] = []
    if ext == ".vue":
        for m in re.finditer(r"<script\b[^>]*>([\s\S]*?)</script>", lf_text, flags=re.IGNORECASE):
            start_ln = lf_text.count("\n", 0, m.start(1)) + 1
            segments.append((start_ln, m.group(1)))
        if not segments:
            return {"ok": True, "skipped": True}
    else:
        segments.append((1, lf_text))

    for base_line, src in segments:
        stack: list[tuple[str, int, int]] = []
        i = 0
        n = len(src)
        line = base_line
        col = 1
        state = "code"
        quote_ch = ""
        str_line = base_line
        str_col = 1
        last_sig_ch = ""
        last_word = ""

        while i < n:
            ch = src[i]
            nxt = src[i + 1] if i + 1 < n else ""
            if state == "line_comment":
                if ch == "\n":
                    state = "code"
                    line += 1
                    col = 1
                else:
                    col += 1
                i += 1
                continue
            if state == "block_comment":
                if ch == "*" and nxt == "/":
                    state = "code"
                    i += 2
                    col += 2
                    continue
                if ch == "\n":
                    line += 1
                    col = 1
                else:
                    col += 1
                i += 1
                continue
            if state == "string":
                if ch == "\\":
                    if nxt == "\n":
                        line += 1
                        col = 1
                    else:
                        col += 2
                    i += 2
                    continue
                if ch == quote_ch:
                    state = "code"
                    last_sig_ch = quote_ch
                    last_word = ""
                    i += 1
                    col += 1
                    continue
                if ch == "\n":
                    if quote_ch != "`":
                        return {"ok": False, "language": lang, "line": str_line, "column": str_col, "message": f"未闭合字符串 ({quote_ch})"}
                    line += 1
                    col = 1
                else:
                    col += 1
                i += 1
                continue
            if state == "regex":
                if ch == "\\":
                    i += 2
                    col += 2
                    continue
                if ch == "[":
                    state = "regex_class"
                    i += 1
                    col += 1
                    continue
                if ch == "/":
                    state = "code"
                    last_sig_ch = "/"
                    last_word = ""
                    i += 1
                    col += 1
                    continue
                if ch == "\n":
                    return {"ok": False, "language": lang, "line": str_line, "column": str_col, "message": "未闭合正则字面量"}
                i += 1
                col += 1
                continue
            if state == "regex_class":
                if ch == "\\":
                    i += 2
                    col += 2
                    continue
                if ch == "]":
                    state = "regex"
                if ch == "\n":
                    return {"ok": False, "language": lang, "line": str_line, "column": str_col, "message": "未闭合正则字符类"}
                i += 1
                col += 1
                continue

            # state == "code"
            if ch == "\n":
                line += 1
                col = 1
                i += 1
                continue
            if ch in (" ", "\t", "\r"):
                i += 1
                col += 1
                continue
            if ch == "/" and nxt == "/":
                state = "line_comment"
                i += 2
                col += 2
                continue
            if ch == "/" and nxt == "*":
                state = "block_comment"
                i += 2
                col += 2
                continue
            if ch == "/" and (last_sig_ch == "" or last_sig_ch in _REGEX_PREV_CHARS or last_word in ("return", "throw", "case", "typeof", "void", "delete", "await", "yield")):
                state = "regex"
                str_line, str_col = line, col
                i += 1
                col += 1
                continue
            if ch in ("'", '"', "`"):
                state = "string"
                quote_ch = ch
                str_line, str_col = line, col
                i += 1
                col += 1
                continue
            if ch in _BRACE_PAIRS:
                stack.append((ch, line, col))
            elif ch in _BRACE_CLOSE:
                want = _BRACE_CLOSE[ch]
                if not stack or stack[-1][0] != want:
                    return {"ok": False, "language": lang, "line": line, "column": col, "message": f"多余或错位的闭合符 '{ch}'"}
                stack.pop()

            if ch.isalnum() or ch in ("_", "$"):
                last_word = (last_word + ch) if (last_sig_ch.isalnum() or last_sig_ch in ("_", "$")) else ch
            else:
                last_word = ""
            last_sig_ch = ch
            i += 1
            col += 1

        if state == "string":
            return {"ok": False, "language": lang, "line": str_line, "column": str_col, "message": f"文件结束前存在未闭合字符串 ({quote_ch})"}
        if state in ("regex", "regex_class"):
            return {"ok": False, "language": lang, "line": str_line, "column": str_col, "message": "文件结束前存在未闭合正则字面量"}
        if stack:
            opener, ol, oc = stack[-1]
            return {"ok": False, "language": lang, "line": ol, "column": oc, "message": f"未闭合的 '{opener}'"}
    return {"ok": True, "language": lang}


def validate_syntax_text(rel_posix: str, lf_text: str) -> dict[str, Any]:
    """Validate syntax for Python, JSON, XML/SVG, and JS/TS/Vue in pure stdlib (<2ms)."""
    ext = Path(str(rel_posix or "")).suffix.lower()
    if ext == ".py":
        try:
            ast.parse(lf_text, filename=rel_posix or "<edit>")
            return {"ok": True, "language": "python"}
        except SyntaxError as exc:
            return {
                "ok": False,
                "language": "python",
                "line": int(exc.lineno or 1),
                "column": int(exc.offset or 1),
                "message": str(exc.msg or exc),
                "text": str(exc.text or "").rstrip("\r\n")[:200],
            }
    if ext == ".json":
        try:
            json.loads(lf_text)
            return {"ok": True, "language": "json"}
        except json.JSONDecodeError as exc:
            return {
                "ok": False,
                "language": "json",
                "line": int(exc.lineno or 1),
                "column": int(exc.colno or 1),
                "message": str(exc.msg),
            }
    if ext in (".xml", ".svg"):
        try:
            ET.fromstring(lf_text)
            return {"ok": True, "language": "xml"}
        except ET.ParseError as exc:
            ln, col = getattr(exc, "position", (1, 0))
            return {
                "ok": False,
                "language": "xml",
                "line": int(ln or 1),
                "column": int(col or 0) + 1,
                "message": str(exc),
            }
    if ext in (".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue"):
        return _validate_brace_lang_syntax(rel_posix, lf_text)
    return {"ok": True, "skipped": True}


def check_write_syntax_gate(
    rel_posix: str,
    lf_before: str | None,
    lf_after: str,
    verify_syntax: Any = None,
) -> tuple[bool, dict[str, Any] | None, dict[str, Any] | None]:
    """Evaluate pre-write syntax gate.

    Returns (allowed, blocking_error_dict, non_blocking_warning_dict).
    """
    if verify_syntax is False:
        return True, None, None
    res_after = validate_syntax_text(rel_posix, lf_after)
    if res_after.get("ok"):
        return True, None, None
    if verify_syntax is True:
        return False, res_after, None
    # Auto mode (verify_syntax is None): block if editing/overwriting a previously valid file
    if lf_before is not None:
        res_before = validate_syntax_text(rel_posix, lf_before)
        if res_before.get("ok"):
            return False, res_after, None
    return True, None, res_after


# ── Tool Health & Error Rate Analytics ───────────────────────────────────────


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    pos = (len(sorted_vals) - 1) * pct
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return round(sorted_vals[lo], 2)
    frac = pos - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 2)


def _normalize_error_msg(detail: str) -> str:
    s = re.sub(r"\s+", " ", str(detail or "").strip())
    s = re.sub(r"[0-9a-f]{16,64}", "<hash>", s, flags=re.IGNORECASE)
    return s[:140] or "unknown_error"


def compute_tool_health(
    board: Any,
    *,
    window_hours: float = 24.0,
    project: str = "",
    tool: str = "",
    limit: int = 30,
    only_failing: bool = False,
) -> dict[str, Any]:
    """Aggregate call volume, error rates, P50/P95 latency, and top failure reasons from mcp-logs.db."""
    if board is None or not getattr(board, "dir", None):
        return {"ok": False, "error": "board 上下文未初始化，无法查询工具健康度"}
    from . import mcp_audit

    store = mcp_audit.get_store(board)
    win_h = max(0.1, min(float(window_hours or 24.0), 720.0))
    lim = max(1, min(int(limit or 30), 100))
    cutoff = time.time() - win_h * 3600.0
    proj_f = str(project or "").strip()
    tool_f = str(tool or "").strip()
    sample_limit = 10000
    rows, truncated = store.query_health_rows(
        cutoff_epoch=cutoff, project=proj_f, tool=tool_f, limit=sample_limit
    )

    total_calls = len(rows)
    total_errors = 0
    all_durs: list[float] = []
    by_tool: dict[str, dict[str, Any]] = {}

    for r in rows:
        tname = str(r["tool"] or "")
        tset = str(r["toolset"] or "")
        ok_flag = bool(r["ok"])
        dur = max(0.0, float(r["duration_ms"] or 0.0))
        detail = str(r["detail"] or "")
        all_durs.append(dur)
        if not ok_flag:
            total_errors += 1

        bucket = by_tool.get(tname)
        if bucket is None:
            bucket = {
                "tool": tname,
                "toolset": tset,
                "calls": 0,
                "errors": 0,
                "durs": [],
                "errCounts": {},
            }
            by_tool[tname] = bucket
        bucket["calls"] += 1
        bucket["durs"].append(dur)
        if not ok_flag:
            bucket["errors"] += 1
            ekey = _normalize_error_msg(detail)
            bucket["errCounts"][ekey] = bucket["errCounts"].get(ekey, 0) + 1

    tool_stats: list[dict[str, Any]] = []
    for b in by_tool.values():
        if only_failing and b["errors"] == 0:
            continue
        durs_s = sorted(b["durs"])
        calls_n = b["calls"]
        errs_n = b["errors"]
        top_errs = [
            {"message": msg, "count": cnt}
            for msg, cnt in sorted(b["errCounts"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        ]
        tool_stats.append({
            "tool": b["tool"],
            "toolset": b["toolset"],
            "calls": calls_n,
            "errors": errs_n,
            "errorRate": round(errs_n / calls_n, 4) if calls_n else 0.0,
            "avgMs": round(sum(durs_s) / len(durs_s), 2) if durs_s else 0.0,
            "p50Ms": _percentile(durs_s, 0.50),
            "p95Ms": _percentile(durs_s, 0.95),
            "maxMs": round(durs_s[-1], 2) if durs_s else 0.0,
            "topErrors": top_errs,
        })

    tool_stats.sort(key=lambda item: (-item["errors"], -item["calls"], -item["p95Ms"]))
    all_durs.sort()
    slowest = sorted(tool_stats, key=lambda item: (-item["p95Ms"], -item["calls"]))[:5]
    highest_err = [t for t in tool_stats if t["errors"] > 0][:5]

    return {
        "ok": True,
        "windowHours": win_h,
        "project": proj_f or None,
        "summary": {
            "totalCalls": total_calls,
            "successCalls": total_calls - total_errors,
            "errorCalls": total_errors,
            "errorRate": round(total_errors / total_calls, 4) if total_calls else 0.0,
            "avgDurationMs": round(sum(all_durs) / total_calls, 2) if total_calls else 0.0,
            "p50DurationMs": _percentile(all_durs, 0.50),
            "p95DurationMs": _percentile(all_durs, 0.95),
            "distinctTools": len(by_tool),
            "truncated": truncated,
            "sampleLimit": sample_limit,
        },
        "tools": tool_stats[:lim],
        "slowestTools": slowest,
        "highestErrorTools": highest_err,
    }
