"""Persistent MCP telemetry, performance profiling, and admin analytics routes.

Aggregates call frequency, latency percentiles (P50/P90/P95/P99/Max/Total),
structured error codes, retry-waste detection, request/response/wire/image
bandwidth, time-series trends, and Top-5 actionable bottleneck priorities from
``mcp-logs.db``.
"""
from __future__ import annotations

import copy
import csv
from datetime import datetime, timezone
import io
import json
import math
import os
from pathlib import Path
import re
import threading
import time
from typing import Any

from . import api as board_api
from . import mcp_audit, mcp_settings

_ERROR_TAXONOMY: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("CAS_CONFLICT", re.compile(r"(?:sha256|乐观锁|cas\s*冲突|文件已变更)", re.IGNORECASE)),
    ("CLAIM_REQUIRED", re.compile(r"(?:CLAIM_REQUIRED|认领|scope\s*内)", re.IGNORECASE)),
    ("AMBIGUOUS_TASK", re.compile(r"(?:多个活跃任务|无法唯一确定)", re.IGNORECASE)),
    ("TARGET_NOT_FOUND", re.compile(r"(?:未在文件中找到|匹配到\s*\d+\s*处|target\s*必须)", re.IGNORECASE)),
    ("FILE_NOT_FOUND", re.compile(r"(?:文件不存在|目录不存在|no such file|not found)", re.IGNORECASE)),
    ("SYNTAX_GATE", re.compile(r"(?:语法校验未通过|syntaxError|syntax)", re.IGNORECASE)),
    ("TIMEOUT", re.compile(r"(?:超时|timed?\s*out|TimeoutError|Deadline)", re.IGNORECASE)),
    ("WORKTREE_CONFLICT", re.compile(r"(?:合并冲突|worktree|主工作区已存在同名)", re.IGNORECASE)),
    ("AUTH_DENIED", re.compile(r"(?:权限|未开启|operator|credential|token|401|403)", re.IGNORECASE)),
    ("POLICY_DENIED", re.compile(r"(?:安全策略|禁止|受保护目录|仅允许)", re.IGNORECASE)),
    ("SCHEMA_INVALID", re.compile(r"(?:Invalid\s+tool\s+arguments|expected\s+|missing\s+required)", re.IGNORECASE)),
    ("RATE_LIMITED", re.compile(r"(?:rate\s*limit|429)", re.IGNORECASE)),
    ("BLANK_FRAME", re.compile(r"(?:黑屏|blank_frame|纯色)", re.IGNORECASE)),
    ("CHECK_FAILED", re.compile(r"(?:exit\s*code|FAILED\s*\(|AssertionError)", re.IGNORECASE)),
)

_FIX_HINTS: dict[str, str] = {
    "CAS_CONFLICT": "传 autoRebase=true 或先 fs_read 刷新 sha256 再编辑",
    "CLAIM_REQUIRED": "写操作前先调用 task_claim 认领覆盖路径的 scope",
    "AMBIGUOUS_TASK": "多任务并行时在写入/校验参数中显式传入 taskId",
    "TARGET_NOT_FOUND": "使用 fs_read 获取最新缩进与行上下文后再 fs_edit",
    "FILE_NOT_FOUND": "先用 fs_find / fs_stat 确认目标路径与当前 worktree",
    "SYNTAX_GATE": "修复语法错误后重试，仅特殊文本可传 verifySyntax=false",
    "TIMEOUT": "长耗时命令开启 background=true / autoDetachAfterSec 或缩小 targets",
    "WORKTREE_CONFLICT": "先 worktree_diff/worktree_integrate 消解冲突再继续修改",
    "AUTH_DENIED": "检查令牌角色(operator)、项目 writable 开关与远程写权限",
    "POLICY_DENIED": "勿触碰受保护目录(.allharness/var)或禁止绕过钩子(noVerify)",
    "SCHEMA_INVALID": "对照工具 schema 或用 gateway_toolsets/claude 预设减少参数误填",
    "BLANK_FRAME": "存在远控隐私屏时改用 mode='desktop' / mode='window' / mode='browser'",
    "CHECK_FAILED": "缩小 tests targets 或 keyword 精准定位失败用例",
}


def normalize_client_family(client_name: str, token_label: str = "") -> str:
    raw = f"{client_name or ''} {token_label or ''}".strip().lower()
    if not raw:
        return "mcp-other"
    if "claude-code" in raw or "claude_code" in raw or "claude code" in raw:
        return "claude-code"
    if "claude" in raw or "anthropic" in raw:
        return "claude"
    if "codex" in raw or "openai" in raw:
        return "codex"
    if "gemini" in raw:
        return "gemini"
    if "cursor" in raw:
        return "cursor"
    if "windsurf" in raw:
        return "windsurf"
    if "allharness" in raw or "executor-mcp" in raw:
        return "allharness-cli"
    if "rmcp" in raw:
        return "rmcp"
    return "mcp-other"


def classify_error_code(detail: str, ok: bool) -> str:
    if ok:
        return "OK"
    txt = str(detail or "").strip()
    if not txt:
        return "INTERNAL_ERROR"
    for code, rx in _ERROR_TAXONOMY:
        if rx.search(txt):
            return code
    return "INTERNAL_ERROR"


def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 2)
    pos = (len(sorted_vals) - 1) * p
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return round(sorted_vals[lo], 2)
    frac = pos - lo
    return round(sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac, 2)


def _norm_err_msg(detail: str) -> str:
    s = re.sub(r"\s+", " ", str(detail or "").strip())
    s = re.sub(r"[0-9a-f]{16,64}", "<hash>", s, flags=re.IGNORECASE)
    return s[:140] or "unknown_error"


def _suggest_tool_hint(b: dict[str, Any], top_code: str) -> str:
    if top_code and top_code in _FIX_HINTS and b["errors"] > 0:
        return _FIX_HINTS[top_code]
    p95 = b.get("p95Ms", 0.0)
    tname = b["tool"]
    if tname == "project_check" and p95 > 10000:
        return "开启 autoDetachAfterSec=25 或 background=true，避免远程反代超时"
    if tname in ("fs_find", "fs_search") and p95 > 2000:
        return "传入路径前缀或 glob 缩小范围；高并发写后仅必要时传 fresh=true"
    if tname == "worktree_list" and p95 > 2000:
        return "快速枚举传 includeStats=false，仅需分支脏数时开启统计"
    if tname in ("page_observe", "page_interact") and p95 > 2500:
        return "使用预热浏览器池与 imageFormat='auto'/preset='agent' 降耗时与体积"
    if b["avgRespBytes"] > 80_000:
        return "响应偏大，建议使用 fs_read 区间读取或 fs_transfer 签名直链"
    return "运行健康"


_TELEMETRY_CACHE_LOCK = threading.Lock()
_TELEMETRY_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_TELEMETRY_CACHE_TTL_SEC = 5.0


def compute_telemetry_report(
    board: Any,
    *,
    window_hours: float = 24.0,
    project: str = "",
    tool: str = "",
    client_family: str = "",
    scope: str = "all",
    limit: int = 30,
    only_failing: bool = False,
    fmt: str = "full",
    fresh: bool = False,
) -> dict[str, Any]:
    """Build rich, persisted MCP telemetry & profiling report from mcp-logs.db."""
    if board is None or not getattr(board, "dir", None):
        return {"ok": False, "error": "board 上下文未初始化，无法查询工具遥测"}

    store = mcp_audit.get_store(board)
    win_h = max(0.1, min(float(window_hours or 24.0), 720.0))
    lim = max(1, min(int(limit or 30), 100))
    cutoff = time.time() - win_h * 3600.0
    proj_f = str(project or "").strip()
    tool_f = str(tool or "").strip()
    cf_f = str(client_family or "").strip().lower()
    sc_f = str(scope or "all").strip().lower()
    fmt_f = str(fmt or "full").strip().lower()
    sample_limit = 25000

    db_sig: tuple[int, int] = (0, 0)
    try:
        st = (Path(str(board.dir)) / "mcp-logs.db").stat()
        db_sig = (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        pass
    cache_key = (str(board.dir), db_sig, round(win_h, 2), proj_f, tool_f, cf_f, sc_f, lim, bool(only_failing), fmt_f)
    now_mono = time.monotonic()
    if not fresh:
        with _TELEMETRY_CACHE_LOCK:
            cached = _TELEMETRY_CACHE.get(cache_key)
            if cached and (now_mono - cached[0]) < _TELEMETRY_CACHE_TTL_SEC:
                return copy.deepcopy(cached[1])

    rows, truncated = store.query_telemetry_rows(
        cutoff_epoch=cutoff,
        project=proj_f,
        tool=tool_f,
        client_family=cf_f,
        scope=sc_f,
        include_http=False,
        limit=sample_limit,
    )

    total_calls = len(rows)
    total_errors = 0
    remote_calls = 0
    total_req_bytes = 0
    total_resp_bytes = 0
    total_wire_bytes = 0
    total_image_bytes = 0
    all_durs: list[float] = []

    by_tool: dict[str, dict[str, Any]] = {}
    by_client: dict[str, dict[str, Any]] = {}
    by_project: dict[str, dict[str, Any]] = {}
    series_buckets: dict[str, dict[str, Any]] = {}
    hourly_mode = win_h <= 72.0

    # For retry waste detection (chronological order)
    chron_rows = sorted(rows, key=lambda x: x["ts_epoch"])
    last_fail: dict[tuple[str, str, str], tuple[float, float]] = {}
    retry_waste_calls = 0
    retry_waste_ms = 0.0
    retry_waste_by_tool: dict[str, int] = {}

    for r in chron_rows:
        tname = r["tool"]
        tset = r["toolset"]
        ok_flag = bool(r["ok"])
        dur = max(0.0, float(r["duration_ms"] or 0.0))
        req_b = max(0, int(r["req_bytes"] or 0))
        resp_b = max(0, int(r["resp_bytes"] or 0))
        wire_b = max(0, int(r["wire_bytes"] or 0))
        img_b = max(0, int(r["image_bytes"] or 0))
        is_loc = bool(r["is_local"])
        c_fam = r["client_family"] or normalize_client_family(r["client_name"])
        ecode = r["error_code"] or classify_error_code(r["detail"], ok_flag)
        ts_ep = float(r["ts_epoch"] or 0.0)

        all_durs.append(dur)
        total_req_bytes += req_b
        total_resp_bytes += resp_b
        total_wire_bytes += wire_b
        total_image_bytes += img_b
        if not is_loc:
            remote_calls += 1
        if not ok_flag:
            total_errors += 1

        # Retry waste detection within 20s for same (session_or_client, tool, path)
        rkey = (r["session_id"] or c_fam, tname, r["path"])
        if rkey in last_fail:
            prev_ts, prev_dur = last_fail[rkey]
            if 0.0 <= (ts_ep - prev_ts) <= 20.0:
                retry_waste_calls += 1
                retry_waste_ms += prev_dur
                retry_waste_by_tool[tname] = retry_waste_by_tool.get(tname, 0) + 1
            if ok_flag:
                last_fail.pop(rkey, None)
        if not ok_flag:
            last_fail[rkey] = (ts_ep, dur)

        tb = by_tool.get(tname)
        if tb is None:
            tb = {
                "tool": tname,
                "toolset": tset,
                "calls": 0,
                "remoteCalls": 0,
                "localCalls": 0,
                "errors": 0,
                "durs": [],
                "totalTimeMs": 0.0,
                "reqBytes": 0,
                "respBytes": 0,
                "wireBytes": 0,
                "imageBytes": 0,
                "errCounts": {},
                "codeCounts": {},
            }
            by_tool[tname] = tb
        tb["calls"] += 1
        if is_loc:
            tb["localCalls"] += 1
        else:
            tb["remoteCalls"] += 1
        tb["durs"].append(dur)
        tb["totalTimeMs"] += dur
        tb["reqBytes"] += req_b
        tb["respBytes"] += resp_b
        tb["wireBytes"] += wire_b
        tb["imageBytes"] += img_b
        if not ok_flag:
            tb["errors"] += 1
            ekey = _norm_err_msg(r["detail"])
            tb["errCounts"][ekey] = tb["errCounts"].get(ekey, 0) + 1
            tb["codeCounts"][ecode] = tb["codeCounts"].get(ecode, 0) + 1

        cb_key = f"{c_fam}:{'local' if is_loc else 'remote'}"
        cb = by_client.get(cb_key)
        if cb is None:
            cb = {"clientFamily": c_fam, "isLocal": is_loc, "calls": 0, "errors": 0, "totalTimeMs": 0.0, "respBytes": 0}
            by_client[cb_key] = cb
        cb["calls"] += 1
        cb["totalTimeMs"] += dur
        cb["respBytes"] += resp_b
        if not ok_flag:
            cb["errors"] += 1

        pkey = r["project"] or "(none)"
        pb = by_project.get(pkey)
        if pb is None:
            pb = {"project": pkey, "calls": 0, "errors": 0, "totalTimeMs": 0.0}
            by_project[pkey] = pb
        pb["calls"] += 1
        pb["totalTimeMs"] += dur
        if not ok_flag:
            pb["errors"] += 1

        if ts_ep > 0:
            lt = time.localtime(ts_ep)
            b_lbl = time.strftime("%m-%d %H:00", lt) if hourly_mode else time.strftime("%Y-%m-%d", lt)
            sb = series_buckets.get(b_lbl)
            if sb is None:
                sb = {"bucket": b_lbl, "calls": 0, "errors": 0, "durs": [], "respBytes": 0}
                series_buckets[b_lbl] = sb
            sb["calls"] += 1
            sb["durs"].append(dur)
            sb["respBytes"] += resp_b
            if not ok_flag:
                sb["errors"] += 1

    tool_stats: list[dict[str, Any]] = []
    for tb in by_tool.values():
        if only_failing and tb["errors"] == 0:
            continue
        durs_s = sorted(tb["durs"])
        c_n = tb["calls"]
        e_n = tb["errors"]
        err_rate = round(e_n / c_n, 4) if c_n else 0.0
        p50 = _pct(durs_s, 0.50)
        p90 = _pct(durs_s, 0.90)
        p95 = _pct(durs_s, 0.95)
        p99 = _pct(durs_s, 0.99)
        max_m = round(durs_s[-1], 2) if durs_s else 0.0
        avg_m = round(tb["totalTimeMs"] / c_n, 2) if c_n else 0.0
        top_codes = [
            {"code": k, "count": v}
            for k, v in sorted(tb["codeCounts"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        ]
        top_errs = [
            {"message": msg, "count": cnt}
            for msg, cnt in sorted(tb["errCounts"].items(), key=lambda kv: (-kv[1], kv[0]))[:3]
        ]
        top_code = top_codes[0]["code"] if top_codes else ""
        comp_save = (
            round((1.0 - tb["wireBytes"] / tb["respBytes"]) * 100.0, 1)
            if tb["respBytes"] > 0 and tb["wireBytes"] > 0 and tb["wireBytes"] <= tb["respBytes"]
            else 0.0
        )
        remote_weight = 1.5 if tb["remoteCalls"] > 0 else 1.0
        prio_score = round(tb["totalTimeMs"] * (1.0 + err_rate * 2.0) * remote_weight, 1)
        item: dict[str, Any] = {
            "tool": tb["tool"],
            "toolset": tb["toolset"],
            "calls": c_n,
            "remoteCalls": tb["remoteCalls"],
            "localCalls": tb["localCalls"],
            "callsPerHour": round(c_n / win_h, 2),
            "sharePct": round((c_n * 100.0) / max(1, total_calls), 2),
            "errors": e_n,
            "errorRate": err_rate,
            "avgMs": avg_m,
            "p50Ms": p50,
            "p90Ms": p90,
            "p95Ms": p95,
            "p99Ms": p99,
            "maxMs": max_m,
            "totalTimeMs": round(tb["totalTimeMs"], 1),
            "avgReqBytes": int(tb["reqBytes"] / c_n) if c_n else 0,
            "avgRespBytes": int(tb["respBytes"] / c_n) if c_n else 0,
            "totalRespBytes": tb["respBytes"],
            "totalWireBytes": tb["wireBytes"],
            "totalImageBytes": tb["imageBytes"],
            "compressionSavingsPct": comp_save,
            "estTokens": int(tb["respBytes"] // 3.5) if tb["respBytes"] else 0,
            "priorityScore": prio_score,
            "retryWasteCount": retry_waste_by_tool.get(tb["tool"], 0),
            "topErrorCodes": top_codes,
            "topErrors": top_errs,
        }
        item["hint"] = _suggest_tool_hint(item, top_code)
        tool_stats.append(item)

    tool_stats.sort(key=lambda it: (-it["errors"], -it["calls"], -it["p95Ms"]))
    priority_top5 = sorted(
        [t for t in tool_stats if t["errors"] > 0 or t["p95Ms"] >= 500 or t["totalTimeMs"] >= 1000],
        key=lambda it: (-it["priorityScore"], -it["errors"]),
    )[:5]
    if not priority_top5:
        priority_top5 = sorted(tool_stats, key=lambda it: (-it["priorityScore"], -it["calls"]))[:5]

    all_durs.sort()
    slowest_tools = sorted(tool_stats, key=lambda it: (-it["p95Ms"], -it["calls"]))[:5]
    highest_err = [t for t in tool_stats if t["errors"] > 0][:5]
    slow_calls = [
        {
            "ts": r["ts"],
            "tool": r["tool"],
            "project": r["project"],
            "clientName": r["client_name"],
            "clientFamily": r["client_family"] or normalize_client_family(r["client_name"]),
            "isLocal": r["is_local"],
            "durationMs": round(float(r["duration_ms"] or 0.0), 1),
            "respBytes": int(r["resp_bytes"] or 0),
            "ok": r["ok"],
            "errorCode": r["error_code"] or classify_error_code(r["detail"], r["ok"]),
            "argsSummary": r["args_summary"][:120],
        }
        for r in sorted(rows, key=lambda x: -float(x["duration_ms"] or 0.0))[:15]
    ]

    ts_list = [
        {
            "bucket": sb["bucket"],
            "calls": sb["calls"],
            "errors": sb["errors"],
            "p95Ms": _pct(sorted(sb["durs"]), 0.95),
            "totalRespBytes": sb["respBytes"],
        }
        for sb in series_buckets.values()
    ][-48:]

    bw_savings = (
        round((1.0 - total_wire_bytes / total_resp_bytes) * 100.0, 1)
        if total_resp_bytes > 0 and total_wire_bytes > 0 and total_wire_bytes <= total_resp_bytes
        else 0.0
    )

    top_issue_str = (
        f"Top1={priority_top5[0]['tool']}(err={priority_top5[0]['errorRate']*100:.1f}%, p95={priority_top5[0]['p95Ms']}ms)"
        if priority_top5
        else "无异常"
    )
    one_liner = (
        f"[{win_h:.0f}h] calls={total_calls} (remote={remote_calls}), "
        f"err={total_errors} ({(total_errors*100.0/max(1,total_calls)):.1f}%), "
        f"p95={_pct(all_durs, 0.95)}ms, retryWaste={retry_waste_calls}, {top_issue_str}"
    )

    generated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if fmt_f == "one_liner":
        res_one = {
            "ok": True,
            "generatedAt": generated_at,
            "windowHours": win_h,
            "oneLiner": one_liner,
            "priorityTop5": [
                {
                    "tool": t["tool"],
                    "calls": t["calls"],
                    "errorRate": t["errorRate"],
                    "p95Ms": t["p95Ms"],
                    "hint": t["hint"],
                }
                for t in priority_top5
            ],
            "retryWaste": {"calls": retry_waste_calls, "wastedMs": round(retry_waste_ms, 1)},
        }
        with _TELEMETRY_CACHE_LOCK:
            if len(_TELEMETRY_CACHE) >= 32:
                _TELEMETRY_CACHE.clear()
            _TELEMETRY_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(res_one))
        return res_one

    res_full = {
        "ok": True,
        "generatedAt": generated_at,
        "windowHours": win_h,
        "project": proj_f or None,
        "scope": sc_f,
        "oneLiner": one_liner,
        "summary": {
            "totalCalls": total_calls,
            "remoteCalls": remote_calls,
            "localCalls": total_calls - remote_calls,
            "successCalls": total_calls - total_errors,
            "errorCalls": total_errors,
            "errorRate": round(total_errors / total_calls, 4) if total_calls else 0.0,
            "avgDurationMs": round(sum(all_durs) / total_calls, 2) if total_calls else 0.0,
            "p50DurationMs": _pct(all_durs, 0.50),
            "p90DurationMs": _pct(all_durs, 0.90),
            "p95DurationMs": _pct(all_durs, 0.95),
            "p99DurationMs": _pct(all_durs, 0.99),
            "distinctTools": len(by_tool),
            "truncated": truncated,
            "sampleLimit": sample_limit,
        },
        "bandwidth": {
            "totalReqBytes": total_req_bytes,
            "totalRespBytes": total_resp_bytes,
            "totalWireBytes": total_wire_bytes,
            "totalImageBytes": total_image_bytes,
            "compressionSavingsPct": bw_savings,
            "estRespTokens": int(total_resp_bytes // 3.5) if total_resp_bytes else 0,
        },
        "retryWaste": {
            "calls": retry_waste_calls,
            "wastedMs": round(retry_waste_ms, 1),
        },
        "priorityTop5": priority_top5,
        "tools": tool_stats[:lim],
        "slowestTools": slowest_tools,
        "highestErrorTools": highest_err,
        "clients": sorted(by_client.values(), key=lambda c: -c["calls"]),
        "projects": sorted(by_project.values(), key=lambda p: -p["calls"]),
        "timeSeries": ts_list,
        "slowCalls": slow_calls,
    }
    with _TELEMETRY_CACHE_LOCK:
        if len(_TELEMETRY_CACHE) >= 32:
            _TELEMETRY_CACHE.clear()
        _TELEMETRY_CACHE[cache_key] = (time.monotonic(), copy.deepcopy(res_full))
    return res_full


def export_telemetry_csv(report: dict[str, Any]) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([
        "tool", "toolset", "calls", "remoteCalls", "callsPerHour", "sharePct",
        "errors", "errorRate", "avgMs", "p50Ms", "p90Ms", "p95Ms", "p99Ms", "maxMs",
        "totalTimeMs", "avgReqBytes", "avgRespBytes", "totalWireBytes", "totalImageBytes",
        "retryWasteCount", "priorityScore", "hint",
    ])
    for t in report.get("tools") or []:
        writer.writerow([
            t.get("tool", ""), t.get("toolset", ""), t.get("calls", 0), t.get("remoteCalls", 0),
            t.get("callsPerHour", 0), t.get("sharePct", 0), t.get("errors", 0), t.get("errorRate", 0),
            t.get("avgMs", 0), t.get("p50Ms", 0), t.get("p90Ms", 0), t.get("p95Ms", 0),
            t.get("p99Ms", 0), t.get("maxMs", 0), t.get("totalTimeMs", 0),
            t.get("avgReqBytes", 0), t.get("avgRespBytes", 0), t.get("totalWireBytes", 0),
            t.get("totalImageBytes", 0), t.get("retryWasteCount", 0), t.get("priorityScore", 0),
            t.get("hint", ""),
        ])
    return buf.getvalue()


def handle_admin_telemetry_route(
    handler,
    *,
    method: str,
    route: str,
    query: dict[str, list[str]],
    is_local: bool,
    board,
    json_response_fn,
    send_tuple_fn,
    header_fn,
) -> bool:
    """Handle `/_board/mcp/admin/{telemetry,telemetry/export,tool-health,logs,audit,logs/detail}`."""
    if route not in (
        "/_board/mcp/admin/telemetry",
        "/_board/mcp/admin/telemetry/export",
        "/_board/mcp/admin/tool-health",
        "/_board/mcp/admin/logs",
        "/_board/mcp/admin/audit",
        "/_board/mcp/admin/logs/detail",
    ):
        return False
    if method not in ("GET", "HEAD"):
        return False

    auth = board_api.auth_context(handler.headers, is_local, False, board=board)
    if not is_local or str((auth or {}).get("role") or "") != "operator":
        st, hdrs, pl = json_response_fn(403, {"ok": False, "error": "查看 MCP 遥测与审计日志需要本机 operator 权限"})
        send_tuple_fn(handler, st, hdrs, pl, head_only=(method == "HEAD"))
        return True

    qval = lambda k, d="": str((query.get(k) or [d])[0] or d).strip()
    accept_enc = header_fn(handler.headers, "Accept-Encoding")

    if route in ("/_board/mcp/admin/telemetry", "/_board/mcp/admin/telemetry/export", "/_board/mcp/admin/tool-health"):
        try:
            win_h = float(qval("windowHours", "24") or 24.0)
        except ValueError:
            win_h = 24.0
        try:
            lim = int(qval("limit", "100" if route.endswith("/export") else "30") or 30)
        except ValueError:
            lim = 30
        only_fail = qval("onlyFailing").lower() in ("1", "true", "yes")
        report = compute_telemetry_report(
            board,
            window_hours=win_h,
            project=qval("project"),
            tool=qval("tool"),
            client_family=qval("clientFamily"),
            scope=qval("scope", "all"),
            limit=lim,
            only_failing=only_fail,
            fmt=qval("format", "full"),
            fresh=qval("fresh").lower() in ("1", "true", "yes"),
        )
        if route.endswith("/export") and qval("format", "csv").lower() == "csv":
            csv_bytes = export_telemetry_csv(report).encode("utf-8-sig")
            hdrs = {
                "Content-Type": "text/csv; charset=utf-8",
                "Content-Disposition": 'attachment; filename="mcp-telemetry.csv"',
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
                "Content-Length": str(len(csv_bytes)),
            }
            send_tuple_fn(handler, 200, hdrs, csv_bytes, head_only=(method == "HEAD"))
            return True
        st, hdrs, pl = json_response_fn(200, report, accept_encoding=accept_enc)
        send_tuple_fn(handler, st, hdrs, pl, head_only=(method == "HEAD"))
        return True

    if route in ("/_board/mcp/admin/logs", "/_board/mcp/admin/audit"):
        try:
            pg = int(qval("page", "1") or 1)
        except ValueError:
            pg = 1
        default_ps = "80" if route.endswith("/audit") else "20"
        try:
            ps = int(qval("pageSize", default_ps) or default_ps)
        except ValueError:
            ps = int(default_ps)
        try:
            bid = int(qval("beforeId", "0") or 0)
        except ValueError:
            bid = 0
        res = mcp_settings.get_store(board).query_logs(
            page=pg,
            page_size=ps,
            before_id=bid,
            project=qval("project"),
            tool=qval("tool"),
            toolset=qval("toolset"),
            category=qval("category"),
            scope=qval("scope", "all"),
            result=qval("result", "all"),
            q=qval("q"),
        )
        if route.endswith("/audit"):
            res = dict(res)
            res["audit"] = res.get("items") or []
        st, hdrs, pl = json_response_fn(200, res, accept_encoding=accept_enc)
        send_tuple_fn(handler, st, hdrs, pl, head_only=(method == "HEAD"))
        return True

    # /_board/mcp/admin/logs/detail
    try:
        lid = int(qval("id", "0") or 0)
    except ValueError:
        lid = 0
    detail_res = mcp_settings.get_store(board).get_log_detail(log_id=lid, op_id=qval("opId"))
    if detail_res is None:
        st, hdrs, pl = json_response_fn(404, {"ok": False, "error": "Log record not found"})
    else:
        st, hdrs, pl = json_response_fn(200, detail_res, accept_encoding=accept_enc)
    send_tuple_fn(handler, st, hdrs, pl, head_only=(method == "HEAD"))
    return True
