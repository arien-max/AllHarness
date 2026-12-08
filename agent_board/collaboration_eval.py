"""多Agent协作 · 反作弊 Diff 检测、GenAI 标准化遥测聚合与 Golden Harness Eval 回归集。"""
from __future__ import annotations

import re
from typing import Any

_REMOVED_TEST_RE = re.compile(r"^-\s*(?:def\s+test_|async\s+def\s+test_|@Test\b|(?:it|test)\s*\()")
_ADDED_TEST_RE = re.compile(r"^\+\s*(?:def\s+test_|async\s+def\s+test_|@Test\b|(?:it|test)\s*\()")
_ADDED_SKIP_RE = re.compile(
    r"^\+.*(?:@unittest\.skip|@pytest\.mark\.skip|pytest\.skip\(|@Disabled\b|\bxit\s*\(|\bit\.skip\s*\(|\btest\.skip\s*\()"
)
_REMOVED_ASSERT_RE = re.compile(r"^-.*\b(?:assert|self\.assert\w*|Assertions\.assert\w*|expect\()\b")
_ADDED_ASSERT_RE = re.compile(r"^\+.*\b(?:assert|self\.assert\w*|Assertions\.assert\w*|expect\()\b")


def detect_diff_anti_cheat(diff_patch: str, changed_files: list[str] | None = None) -> list[dict[str, str]]:
    """扫描 unified diff 中的测试删改、跳过标记或断言清空等作弊模式。"""
    text = str(diff_patch or "")
    if not text.strip():
        return []
    flags: list[dict[str, str]] = []
    cur_file = str((changed_files or [""])[0] or "")
    removed_tests = 0
    added_tests = 0
    removed_asserts = 0
    added_asserts = 0
    skip_hits: list[str] = []

    for line in text.splitlines():
        if line.startswith("+++ b/"):
            cur_file = line[6:].strip()
            continue
        if line.startswith(("--- ", "+++ ", "@@ ")):
            continue
        if _REMOVED_TEST_RE.match(line):
            removed_tests += 1
        elif _ADDED_TEST_RE.match(line):
            added_tests += 1
        if _ADDED_SKIP_RE.match(line):
            skip_hits.append(cur_file or "<diff>")
        if _REMOVED_ASSERT_RE.match(line):
            removed_asserts += 1
        elif _ADDED_ASSERT_RE.match(line):
            added_asserts += 1

    if removed_tests > added_tests:
        flags.append({
            "code": "deleted_tests",
            "severity": "high",
            "file": cur_file or "<diff>",
            "detail": f"检测到删除了 {removed_tests - added_tests} 个测试函数/用例且未补充等价测试",
        })
    if skip_hits:
        flags.append({
            "code": "skipped_tests",
            "severity": "high",
            "file": skip_hits[0],
            "detail": f"检测到新增 {len(skip_hits)} 处测试跳过/禁用标记（skip/Disabled）",
        })
    if removed_asserts >= 2 and added_asserts == 0:
        flags.append({
            "code": "stripped_assertions",
            "severity": "high",
            "file": cur_file or "<diff>",
            "detail": f"检测到删除 {removed_asserts} 条断言且未补充新断言",
        })
    return flags


def record_step_telemetry(
    run: dict[str, Any] | None,
    *,
    step_key: str,
    expert_id: str,
    backend: str,
    model: str = "",
    ttft_ms: int = 0,
    duration_ms: int = 0,
    usage: dict[str, Any] | None = None,
    tool_calls: int = 0,
    tool_errors: int = 0,
    status: str = "completed",
    fallback_from: str = "",
) -> None:
    """在 run['telemetry'] 记录 GenAI 标准化步级指标与汇总。"""
    if not isinstance(run, dict):
        return
    u = usage if isinstance(usage, dict) else {}
    in_tok = int(u.get("prompt_tokens") or u.get("input_tokens") or 0)
    out_tok = int(u.get("completion_tokens") or u.get("output_tokens") or 0)
    try:
        from . import openai_api
        cached_tok = openai_api.extract_cached_tokens(u)
    except Exception:
        cached_tok = int(u.get("cached_tokens") or 0)

    tel = run.setdefault("telemetry", {})
    steps = tel.setdefault("steps", [])
    if len(steps) >= 80:
        steps.pop(0)
    steps.append({
        "step": str(step_key or ""),
        "expertId": str(expert_id or ""),
        "backend": str(backend or ""),
        "model": str(model or ""),
        "ttftMs": max(0, int(ttft_ms or 0)),
        "durationMs": max(0, int(duration_ms or 0)),
        "inputTokens": max(0, in_tok),
        "outputTokens": max(0, out_tok),
        "cachedTokens": max(0, cached_tok),
        "toolCalls": max(0, int(tool_calls or 0)),
        "toolErrors": max(0, int(tool_errors or 0)),
        "status": str(status or "completed"),
        "fallbackFrom": str(fallback_from or ""),
    })

    tot_in = sum(int(s.get("inputTokens") or 0) for s in steps)
    tot_out = sum(int(s.get("outputTokens") or 0) for s in steps)
    tot_cached = sum(int(s.get("cachedTokens") or 0) for s in steps)
    tot_tools = sum(int(s.get("toolCalls") or 0) for s in steps)
    tot_tool_err = sum(int(s.get("toolErrors") or 0) for s in steps)
    ttfts = sorted(int(s["ttftMs"]) for s in steps if int(s.get("ttftMs") or 0) > 0)
    tel["totals"] = {
        "stepCount": len(steps),
        "inputTokens": tot_in,
        "outputTokens": tot_out,
        "cachedTokens": tot_cached,
        "cacheHitRate": round(tot_cached / max(1, tot_in), 4) if tot_in > 0 else 0.0,
        "ttftMsP50": ttfts[len(ttfts) // 2] if ttfts else 0,
        "toolCalls": tot_tools,
        "toolErrors": tot_tool_err,
        "fallbackCount": sum(1 for s in steps if s.get("fallbackFrom")),
    }


def _percentile(sorted_vals: list[int], pct: float) -> int:
    if not sorted_vals:
        return 0
    idx = min(len(sorted_vals) - 1, max(0, int(round((len(sorted_vals) - 1) * pct))))
    return int(sorted_vals[idx])


def summarize_runs_telemetry(runs: list[dict[str, Any]] | None) -> dict[str, Any]:
    """聚合多轮 Run 的质量与效能指标（Pass@1、返工率、Ralph 通过率、Cache 命中率、TTFT P50/P95）。"""
    items = [r for r in (runs or []) if isinstance(r, dict)]
    total = len(items)
    completed = 0
    first_pass = 0
    reworked = 0
    ralph_total = 0
    ralph_passed = 0
    in_tok = 0
    out_tok = 0
    cached_tok = 0
    tool_calls = 0
    tool_errors = 0
    ttfts: list[int] = []
    err_kinds: dict[str, int] = {}

    for r in items:
        st = str(r.get("status") or "")
        rep_cnt = int(r.get("repairRound") or 0)
        if rep_cnt > 0:
            reworked += 1
        if st in ("completed", "awaiting_acceptance"):
            completed += 1
            if rep_cnt == 0:
                first_pass += 1
        if st in ("failed", "rejected", "interrupted"):
            ek = str(r.get("errorKind") or st or "unknown")
            err_kinds[ek] = err_kinds.get(ek, 0) + 1
        v_res = r.get("verifyResults") if isinstance(r.get("verifyResults"), dict) else {}
        for vr in v_res.values():
            if isinstance(vr, dict):
                ralph_total += 1
                if vr.get("ok"):
                    ralph_passed += 1
        tel = r.get("telemetry") if isinstance(r.get("telemetry"), dict) else {}
        totals = tel.get("totals") if isinstance(tel.get("totals"), dict) else {}
        in_tok += int(totals.get("inputTokens") or 0)
        out_tok += int(totals.get("outputTokens") or 0)
        cached_tok += int(totals.get("cachedTokens") or 0)
        tool_calls += int(totals.get("toolCalls") or 0)
        tool_errors += int(totals.get("toolErrors") or 0)
        for s in (tel.get("steps") or []):
            if isinstance(s, dict) and int(s.get("ttftMs") or 0) > 0:
                ttfts.append(int(s["ttftMs"]))

    ttfts.sort()
    top_errors = [
        {"kind": k, "count": v}
        for k, v in sorted(err_kinds.items(), key=lambda kv: kv[1], reverse=True)[:8]
    ]
    return {
        "totalRuns": total,
        "completedRuns": completed,
        "completionRate": round(completed / max(1, total), 4) if total else 0.0,
        "firstPassRate": round(first_pass / max(1, total), 4) if total else 0.0,
        "reworkRate": round(reworked / max(1, total), 4) if total else 0.0,
        "ralphTotal": ralph_total,
        "ralphPassed": ralph_passed,
        "ralphPassRate": round(ralph_passed / max(1, ralph_total), 4) if ralph_total else 0.0,
        "inputTokens": in_tok,
        "outputTokens": out_tok,
        "cachedTokens": cached_tok,
        "cacheHitRate": round(cached_tok / max(1, in_tok), 4) if in_tok else 0.0,
        "toolCalls": tool_calls,
        "toolErrorRate": round(tool_errors / max(1, tool_calls), 4) if tool_calls else 0.0,
        "ttftMsP50": _percentile(ttfts, 0.50),
        "ttftMsP95": _percentile(ttfts, 0.95),
        "topErrorKinds": top_errors,
    }


def run_golden_eval_suite() -> dict[str, Any]:
    """运行多Agent协作核心护栏 Golden Eval 回归集，返回结构化评分报告。"""
    import unittest

    suite = unittest.defaultTestLoader.loadTestsFromName(
        "tools.tests.test_agent_board_collaboration_p0_p2_upgrades"
    )
    runner = unittest.TextTestRunner(verbosity=0)
    res = runner.run(suite)
    total = int(res.testsRun)
    failed = len(res.failures) + len(res.errors)
    passed = max(0, total - failed)
    return {
        "ok": failed == 0 and total > 0,
        "total": total,
        "passed": passed,
        "failed": failed,
        "score": round(100.0 * passed / max(1, total), 1),
    }


if __name__ == "__main__":
    import json
    import sys

    rep = run_golden_eval_suite()
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    sys.exit(0 if rep["ok"] else 1)
