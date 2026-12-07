"""Global Multiple-Testing Trial Ledger, Counterfactual Stress Suite & Pre-Registered Experiment Bridge.

Zero third-party dependencies, zero host-specific hardcoding:
- Tracks global independent trials across sessions/agents per (project_key, dataset_key)
  to prevent distributed overfitting / DSR under-counting.
- Runs deterministic 4-case counterfactual stress checks (double cost, IS/Val decay,
  tradability margin, sample sufficiency) before Red-Team falsification.
- Bridges generic `<workspace_root>/experiments/*/manifest.json` dead-ends & freeze exports.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from .research_guardrails import compute_deflated_sharpe_ratio

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

TRIAL_LEDGER_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS research_trial_registry (
    id TEXT PRIMARY KEY,
    project_key TEXT NOT NULL DEFAULT '_global',
    dataset_key TEXT NOT NULL DEFAULT 'unspecified',
    session_id TEXT NOT NULL DEFAULT '',
    node_id TEXT NOT NULL DEFAULT '',
    code_sha256 TEXT NOT NULL DEFAULT '',
    val_sharpe REAL,
    net_expectancy REAL,
    evidence_hash TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    UNIQUE(project_key, dataset_key, code_sha256)
);
CREATE INDEX IF NOT EXISTS idx_rtr_proj_ds ON research_trial_registry(project_key, dataset_key, created_at DESC);
"""


def _ensure_ledger_table(storage: Any) -> None:
    with storage._db_lock, storage.conn:
        storage.conn.executescript(TRIAL_LEDGER_SCHEMA_SQL)


def _safe_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        num = float(val)
        return num if math.isfinite(num) else None
    except (TypeError, ValueError):
        return None


def _sha256_text(text: str) -> str:
    return hashlib.sha256(str(text or "").encode("utf-8")).hexdigest()


def record_trial_and_stats(
    storage: Any,
    *,
    project_key: str = "_global",
    dataset_key: str = "unspecified",
    session_id: str = "",
    node_id: str = "",
    code_sha256: str = "",
    sharpe: float | None = None,
    net_expectancy: float | None = None,
    evidence_hash: str = "",
    num_obs: int = 60,
) -> dict[str, Any]:
    """Record a unique strategy trial and compute cross-session multiple-testing stats."""
    _ensure_ledger_table(storage)
    pk = str(project_key or "_global").strip() or "_global"
    dk = str(dataset_key or "unspecified").strip() or "unspecified"
    csh = str(code_sha256 or "").strip() or f"adhoc_{uuid.uuid4().hex[:12]}"
    sr_val = _safe_float(sharpe)
    exp_val = _safe_float(net_expectancy)
    now = time.time()

    with storage._db_lock, storage.conn:
        storage.conn.execute(
            """
            INSERT INTO research_trial_registry(
                id, project_key, dataset_key, session_id, node_id,
                code_sha256, val_sharpe, net_expectancy, evidence_hash, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(project_key, dataset_key, code_sha256) DO UPDATE SET
                val_sharpe = COALESCE(excluded.val_sharpe, research_trial_registry.val_sharpe),
                net_expectancy = COALESCE(excluded.net_expectancy, research_trial_registry.net_expectancy),
                evidence_hash = COALESCE(NULLIF(excluded.evidence_hash, ''), research_trial_registry.evidence_hash),
                created_at = excluded.created_at
            """,
            (f"trl_{uuid.uuid4().hex[:12]}", pk, dk, str(session_id or ""), str(node_id or ""), csh, sr_val, exp_val, str(evidence_hash or ""), now),
        )
        cnt_row = storage.conn.execute(
            "SELECT COUNT(*) FROM research_trial_registry WHERE project_key=? AND dataset_key=?",
            (pk, dk),
        ).fetchone()
        global_trials = max(1, int(cnt_row[0] if cnt_row else 1))
        rows = storage.conn.execute(
            "SELECT val_sharpe FROM research_trial_registry WHERE project_key=? AND dataset_key=? AND val_sharpe IS NOT NULL ORDER BY created_at DESC LIMIT 500",
            (pk, dk),
        ).fetchall()

    sharpes = [float(r[0]) for r in rows if r and r[0] is not None and math.isfinite(float(r[0]))]
    if len(sharpes) >= 2:
        mean_sr = sum(sharpes) / len(sharpes)
        var_sr = sum((x - mean_sr) ** 2 for x in sharpes) / max(1, len(sharpes) - 1)
        sharpe_std = max(0.25, min(2.5, math.sqrt(var_sr)))
    else:
        sharpe_std = 0.5

    dsr_ref = compute_deflated_sharpe_ratio(
        sr_val if sr_val is not None else 0.0,
        num_trials=global_trials,
        num_obs=max(20, int(num_obs or 60)),
        sharpe_std=sharpe_std,
    )
    return {
        "projectKey": pk,
        "datasetKey": dk,
        "globalTrials": global_trials,
        "sharpeStd": round(sharpe_std, 4),
        "minRequiredSharpe": round(float(dsr_ref.get("expectedMaxSharpe") or 0.0), 4),
        "dsrAtGlobalTrials": round(float(dsr_ref.get("dsr") or 0.0), 4),
    }


def get_trial_ledger_summary(
    storage: Any,
    *,
    project_key: str = "",
    dataset_key: str = "",
    limit: int = 20,
) -> dict[str, Any]:
    """Read-only summary of global trial counts per dataset."""
    _ensure_ledger_table(storage)
    lim = max(1, min(100, int(limit or 20)))
    clauses = ["1=1"]
    args: list[Any] = []
    if project_key:
        clauses.append("project_key=?")
        args.append(str(project_key))
    if dataset_key:
        clauses.append("dataset_key=?")
        args.append(str(dataset_key))
    where_sql = " AND ".join(clauses)
    with storage._db_lock:
        agg_rows = storage.conn.execute(
            f"SELECT project_key, dataset_key, COUNT(*) AS cnt, MAX(val_sharpe) AS max_sr, MAX(created_at) AS last_at "
            f"FROM research_trial_registry WHERE {where_sql} GROUP BY project_key, dataset_key ORDER BY last_at DESC LIMIT ?",
            [*args, lim],
        ).fetchall()
        tot_row = storage.conn.execute(
            f"SELECT COUNT(*) FROM research_trial_registry WHERE {where_sql}",
            args,
        ).fetchone()
    buckets = []
    for pk, dk, cnt, max_sr, last_at in agg_rows:
        g_trials = max(1, int(cnt or 1))
        dsr_ref = compute_deflated_sharpe_ratio(float(max_sr or 0.0), num_trials=g_trials, num_obs=60)
        buckets.append({
            "projectKey": pk,
            "datasetKey": dk,
            "globalTrials": g_trials,
            "maxValSharpe": round(float(max_sr), 4) if max_sr is not None else None,
            "minRequiredSharpe": round(float(dsr_ref.get("expectedMaxSharpe") or 0.0), 4),
            "lastTrialAt": float(last_at or 0.0),
        })
    return {
        "ok": True,
        "totalTrials": int(tot_row[0] if tot_row else 0),
        "buckets": buckets,
    }


def evaluate_counterfactual_stress(metrics: dict[str, Any], *, code: str = "") -> dict[str, Any]:
    """Deterministic 4-case counterfactual ablation & stress evaluation."""
    m = dict(metrics or {})
    fill_rate = _safe_float(m.get("fillRate", m.get("fill_rate")))
    eff_fill = max(0.0, min(1.0, fill_rate if fill_rate is not None else 1.0))
    raw_exp = _safe_float(m.get("fillableNetExpectancy", m.get("netExpectancy", m.get("net_pct"))))
    base_exp = (raw_exp * (eff_fill if "fillableNetExpectancy" not in m else 1.0)) if raw_exp is not None else 0.0
    cost_bps = _safe_float(m.get("costBps", m.get("cost_bps", m.get("roundTripCostBps")))) or 30.0
    is_sr = _safe_float(m.get("isSharpe"))
    val_sr = _safe_float(m.get("valSharpe", m.get("sharpe"))) or 0.0
    sig_days = m.get("signalDays", m.get("signal_days"))
    trades = m.get("events", m.get("tradeCount", m.get("trades")))

    # Case 1: Double transaction cost stress (+30bps..cost_bps)
    extra_cost_dec = max(30.0, cost_bps) / 10000.0
    stressed_exp = base_exp - extra_cost_dec
    c1_pass = raw_exp is not None and stressed_exp > 0.0

    # Case 2: IS -> Val Sharpe retention ratio (>= 0.50 when IS is positive)
    if is_sr is not None and is_sr > 0.2:
        retention = val_sr / is_sr
        c2_pass = retention >= 0.50
        c2_detail = f"Val/IS={retention:.2f} ({val_sr:.2f}/{is_sr:.2f})"
    else:
        c2_pass = val_sr > 0.5
        c2_detail = f"ValSharpe={val_sr:.2f}"

    # Case 3: Tradability margin (20% haircut on fill rate + 15bps execution delay slippage)
    haircut_exp = base_exp * 0.80 - 0.0015
    c3_pass = raw_exp is not None and haircut_exp > 0.0

    # Case 4: Sample sufficiency (signalDays >= 30 or tradeCount >= 30)
    sd_val = int(sig_days) if sig_days is not None else None
    tr_val = int(trades) if trades is not None else None
    c4_pass = (sd_val is None or sd_val >= 30) and (tr_val is None or tr_val >= 30) and (sd_val is not None or tr_val is not None)

    cases = [
        {"name": "double_cost_60bps", "label": "双倍成本压测", "passed": c1_pass, "detail": f"折算净期望={stressed_exp:.5f}"},
        {"name": "is_val_decay", "label": "样本内外衰减比", "passed": c2_pass, "detail": c2_detail},
        {"name": "tradability_margin", "label": "可成交率8折+延迟滑点", "passed": c3_pass, "detail": f"边际净期望={haircut_exp:.5f}"},
        {"name": "sample_robustness", "label": "独立样本充足度", "passed": c4_pass, "detail": f"signalDays={sd_val}, trades={tr_val}"},
    ]
    passed_cnt = sum(1 for c in cases if c["passed"])
    score = int(round((passed_cnt / len(cases)) * 100))
    summary = f"反事实压测 {passed_cnt}/{len(cases)} 通过 (得分 {score}/100): " + "; ".join(
        f"{c['label']}={'PASS' if c['passed'] else 'FAIL'}({c['detail']})" for c in cases
    )
    return {
        "passed": passed_cnt >= 3 and c1_pass,
        "survivalScore": score,
        "passedCount": passed_cnt,
        "totalCases": len(cases),
        "cases": cases,
        "summary": summary,
    }


def scan_workspace_dead_ends(workspace_root: str | Path, limit: int = 15) -> dict[str, Any]:
    """Cleanroom-safe scan of `<workspace_root>/experiments/*/manifest.json` for dead-ends & trial count."""
    exp_dir = Path(workspace_root).resolve() / "experiments"
    if not exp_dir.is_dir():
        return {"deadEnds": [], "experimentCount": 0}
    dead_ends: list[dict[str, Any]] = []
    total_count = 0
    try:
        entries = sorted(exp_dir.iterdir(), key=lambda p: p.name, reverse=True)
    except OSError:
        return {"deadEnds": [], "experimentCount": 0}
    for sub in entries:
        if not sub.is_dir():
            continue
        mf = sub / "manifest.json"
        if not mf.is_file():
            continue
        total_count += 1
        if len(dead_ends) >= limit:
            continue
        try:
            data = json.loads(mf.read_text(encoding="utf-8", errors="replace"))
        except Exception:
            continue
        verdict = data.get("verdict") or {}
        st = str(verdict.get("status") or "").lower()
        if st in ("rejected", "inconclusive"):
            hyp = str(data.get("hypothesis") or sub.name).strip()
            vtext = str(verdict.get("text") or st).strip()
            dead_ends.append({
                "runId": sub.name,
                "title": f"[历史实验:{sub.name}] {hyp[:72]}",
                "reason": f"{st}: {vtext[:240]}",
                "dataset": str((data.get("dataset") or {}).get("authoritative_id") or ""),
            })
    return {"deadEnds": dead_ends, "experimentCount": total_count}


def export_node_to_workspace_experiment(
    workspace_root: str | Path,
    session: dict[str, Any],
    node: dict[str, Any],
    experiment: dict[str, Any] | None,
    code: str,
) -> dict[str, Any]:
    """Export a verified research node into `<workspace_root>/experiments/<slug>/` with freeze.lock.json."""
    root = Path(workspace_root).resolve()
    exp_root = root / "experiments"
    exp_root.mkdir(parents=True, exist_ok=True)
    raw_slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", f"research-{node.get('id', 'node')}").strip("-").lower()
    date_tag = time.strftime("%Y%m%d")
    slug = f"{raw_slug[:42]}-{date_tag}"
    target = exp_root / slug
    idx = 2
    while target.exists():
        target = exp_root / f"{raw_slug[:38]}-{date_tag}-{idx}"
        idx += 1
    target.mkdir(parents=True, exist_ok=True)

    metrics = node.get("metrics") or {}
    ds_spec = session.get("datasetSpec") or {}
    is_oos = node.get("status") == "oos_verified"
    spec_text = (
        f"# {node.get('title') or session.get('title')}\n\n"
        f"- **Hypothesis**: {node.get('hypothesis') or session.get('objective')}\n"
        f"- **Mechanism**: {node.get('mechanism') or 'Autonomous research hypothesis'}\n"
        f"- **Primary Objective**: `E[net_pct|fillable] * fill_rate`\n"
        f"- **Data Split**: IS <= `{ds_spec.get('isEnd') or 'auto'}`, Val <= `{ds_spec.get('valEnd') or 'auto'}`\n"
    )
    (target / "SPEC.md").write_text(spec_text, encoding="utf-8")
    (target / "run.py").write_text(str(code or "# empty\n"), encoding="utf-8")

    exp_obj = float(metrics.get("fillableNetExpectancy", metrics.get("netExpectancy", 0.0)) or 0.0)
    cost_bps = float(metrics.get("costBps", 35.0) or 35.0)
    manifest = {
        "schema": "allharness-exp-v2",
        "run_id": target.name,
        "hypothesis": str(node.get("hypothesis") or ""),
        "strategy": {"id": str(node.get("id") or "research-node"), "version": f"e{node.get('epoch', 1)}"},
        "dataset": {
            "authoritative_id": str(ds_spec.get("source") or "adata://research_snapshot"),
            "version": str(ds_spec.get("datasetHash") or "snapshot")[:16],
            "window": str(ds_spec.get("dateRange") or "2020-01-01..2026-12-01"),
        },
        "cost": {"bps": cost_bps},
        "metrics": {"objective": "fillable_net_expectancy", "fillableNetExpectancy": exp_obj, **metrics},
        "evidence": {"level": "shadow-only" if is_oos else "exploration"},
        "verdict": {
            "status": "inconclusive",
            "text": f"Exported from Research Session {session.get('id')} (node {node.get('id')}, Elo={node.get('eloScore')})",
        },
    }
    (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    report_text = (
        f"# Research Export Report · {target.name}\n\n"
        f"- Status: `{node.get('status')}`\n"
        f"- Elo: `{node.get('eloScore')}`\n"
        f"- Metrics: `{json.dumps(metrics, ensure_ascii=False)}`\n"
    )
    (target / "REPORT.md").write_text(report_text, encoding="utf-8")

    git_head = ""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(root),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=_CREATE_NO_WINDOW,
        )
        if proc.returncode == 0:
            git_head = proc.stdout.strip()
    except Exception:
        pass
    lock_payload = {
        "schema": "allharness-exp-freeze-v1",
        "run_id": target.name,
        "frozen_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "git_commit": git_head,
        "spec_sha256": _sha256_text(spec_text),
        "script_sha256": _sha256_text(str(code or "")),
        "evidence_hash": str((experiment or {}).get("evidenceHash") or ""),
    }
    (target / "freeze.lock.json").write_text(json.dumps(lock_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return {
        "ok": True,
        "runId": target.name,
        "dir": str(target),
        "relDir": f"experiments/{target.name}",
        "freezeLock": lock_payload,
    }
