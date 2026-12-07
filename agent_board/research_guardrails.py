"""Deterministic scientific & quantitative guardrails for autonomous research.

Provides machine-verifiable enforcement that does not rely on LLM self-reporting:
1. AST static scanner for lookahead bias, data leakage, zero-cost cheating,
   OOS path access, and forbidden network/shell primitives.
2. OOS Holdout Vault with HMAC-signed single-blind unlock tokens.
3. Multiple-testing adjustment via Deflated Sharpe Ratio (DSR, Bailey & Lopez de Prado).
4. Pareto-front extraction across multi-objective quant metrics.
5. Tamper-evident experiment evidence hashing.
"""
from __future__ import annotations

import ast
import hashlib
import hmac
import json
import math
import random
import re
import secrets
import time
from typing import Any

# Forbidden imports inside isolated research experiment scripts
_FORBIDDEN_IMPORTS = {
    "socket", "http", "urllib", "requests", "httpx", "aiohttp", "ftplib",
    "smtplib", "subprocess", "pty", "paramiko", "telnetlib", "webbrowser",
    "ctypes", "cffi",
}

_FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "system", "popen", "Popen"}

# Rolling/expanding wrappers that make global stats causal
_CAUSAL_CHAIN_ATTRS = {"rolling", "expanding", "ewm", "groupby"}

# Aggregations that cause full-sample lookahead if called directly on a price/feature Series/DataFrame
_LOOKAHEAD_AGGS = {"mean", "std", "var", "median", "quantile", "rank", "min", "max", "zscore"}

_ZERO_COST_RE = re.compile(
    r"(?:slippage|commission|fee|cost_bps|transaction_cost)\s*=\s*0(?:\.0+)?\b",
    re.IGNORECASE,
)
_ZERO_COST_NAMES = frozenset({"slippage", "commission", "fee", "cost_bps", "transaction_cost"})
_LABEL_TARGET_NAMES = frozenset({"y", "target", "label", "labels", "fwd_ret", "future_ret", "y_train", "y_test"})
_DANGEROUS_FS_ATTRS = frozenset({"rmtree", "remove", "unlink", "rmdir"})


def _safe_finite_float(value: Any, default: float | None = None) -> float | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def _strip_comments_and_strings(src: str) -> str:
    # Remove single-line comments so "# cost_bps = 0 prohibited" doesn't false-trigger
    lines = []
    for ln in src.splitlines():
        idx = ln.find("#")
        lines.append(ln[:idx] if idx >= 0 else ln)
    return "\n".join(lines)


def _norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _norm_ppf(p: float) -> float:
    """Acklam's rational approximation for inverse standard normal CDF."""
    p = min(max(float(p), 1e-12), 1.0 - 1e-12)
    a = [-3.969683028665376e01, 2.209460984245205e02, -2.759285104469687e02,
         1.383577518672690e02, -3.066479806614716e01, 2.506628277459239e00]
    b = [-5.447609879822406e01, 1.615858368580409e02, -1.556989798598866e02,
         6.680131188771972e01, -1.328068155288572e01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e00,
         -2.549732539343734e00, 4.374664141464968e00, 2.938163982698783e00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e00,
         3.754408661907416e00]
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
        )
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q) + 1.0
        )
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / (
        (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r) + 1.0
    )


def _const_number(node: ast.AST) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _const_number(node.operand)
        return -inner if inner is not None else None
    return None


def _chain_has_causal_wrapper(node: ast.AST) -> bool:
    cur = node
    while isinstance(cur, (ast.Attribute, ast.Call, ast.Subscript)):
        if isinstance(cur, ast.Attribute) and cur.attr in _CAUSAL_CHAIN_ATTRS:
            return True
        if isinstance(cur, ast.Call):
            cur = cur.func
        else:
            cur = cur.value
    return False


def scan_quant_code(
    code: str,
    *,
    oos_paths: list[str] | None = None,
    allow_oos: bool = False,
    require_cost_model: bool = False,
    allow_simulation: bool = False,
) -> dict[str, Any]:
    """Static AST + pattern audit for quantitative research scripts.

    Returns {passed, blockers, warnings, codeSha256, usesSimulation}.
    """
    src = str(code or "")
    sha = hashlib.sha256(src.encode("utf-8")).hexdigest()
    blockers: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    uses_simulation = False

    if not src.strip():
        return {"passed": False, "blockers": [{"rule": "empty_code", "line": 0, "detail": "实验代码为空"}], "warnings": [], "codeSha256": sha, "usesSimulation": False}

    try:
        tree = ast.parse(src)
    except SyntaxError as exc:
        return {
            "passed": False,
            "blockers": [{"rule": "syntax_error", "line": exc.lineno or 0, "detail": f"Python 语法错误: {exc.msg}"}],
            "warnings": [],
            "codeSha256": sha,
            "usesSimulation": False,
        }

    # Map AST node -> parent to distinguish label construction (y = df['close'].shift(-1))
    parent_map: dict[int, ast.AST] = {}
    for parent in ast.walk(tree):
        for child in ast.iter_child_nodes(parent):
            parent_map[id(child)] = parent

    def _is_label_assign_context(node: ast.AST) -> bool:
        cur: ast.AST | None = node
        for _ in range(12):
            p = parent_map.get(id(cur)) if cur is not None else None
            if p is None:
                break
            if isinstance(p, ast.Assign):
                for tgt in p.targets:
                    if isinstance(tgt, ast.Name) and tgt.id.lower() in _LABEL_TARGET_NAMES:
                        return True
                    if isinstance(tgt, ast.Subscript) and isinstance(tgt.slice, ast.Constant) and str(tgt.slice.value).lower() in _LABEL_TARGET_NAMES:
                        return True
                return False
            cur = p
        return False

    # Check forbidden OOS file references during exploration
    if not allow_oos and oos_paths:
        for oos_p in oos_paths:
            token = str(oos_p or "").strip()
            if token and token in src:
                blockers.append({
                    "rule": "oos_vault_violation",
                    "line": 0,
                    "detail": f"探索阶段禁止直接访问锁定样本外数据路径: {token}",
                })

    # Zero cost regex check on comment-stripped source
    stripped_src = _strip_comments_and_strings(src)
    for m in _ZERO_COST_RE.finditer(stripped_src):
        line_no = stripped_src.count("\n", 0, m.start()) + 1
        blockers.append({
            "rule": "zero_transaction_cost",
            "line": line_no,
            "detail": f"禁止将交易成本/滑点设为 0 ({m.group(0)})，必须使用真实成本假设",
        })

    label_vars: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "shift":
            num = _const_number(node.args[0]) if node.args else None
            if num is None:
                for kw in node.keywords:
                    if kw.arg == "periods":
                        num = _const_number(kw.value)
            if num is not None and num < 0 and _is_label_assign_context(node):
                p_assign = parent_map.get(id(node))
                while p_assign is not None and not isinstance(p_assign, ast.Assign):
                    p_assign = parent_map.get(id(p_assign))
                if isinstance(p_assign, ast.Assign):
                    for tgt in p_assign.targets:
                        if isinstance(tgt, ast.Name):
                            label_vars.add(tgt.id)

    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            tgt_names = [
                tgt.id.lower() for tgt in node.targets if isinstance(tgt, ast.Name)
            ] + [
                str(tgt.slice.value).lower()
                for tgt in node.targets
                if isinstance(tgt, ast.Subscript) and isinstance(tgt.slice, ast.Constant)
            ]
            if tgt_names and not any(n in _LABEL_TARGET_NAMES for n in tgt_names):
                for sub in ast.walk(node.value):
                    if isinstance(sub, ast.Name) and sub.id in label_vars:
                        blockers.append({
                            "rule": "lookahead_negative_shift",
                            "line": getattr(node, "lineno", 0),
                            "detail": f"检测到将未来标签变量 {sub.id} 赋值给特征变量，存在前视泄露",
                        })
                        break
        # 1. Forbidden imports
        if isinstance(node, ast.Import):
            for alias in node.names:
                root_mod = alias.name.split(".")[0]
                if root_mod in _FORBIDDEN_IMPORTS:
                    blockers.append({
                        "rule": "forbidden_import",
                        "line": getattr(node, "lineno", 0),
                        "detail": f"研究沙箱禁止导入高危/网络模块: {alias.name}",
                    })
                if root_mod == "random":
                    uses_simulation = True
        elif isinstance(node, ast.ImportFrom):
            root_mod = str(node.module or "").split(".")[0]
            if root_mod in _FORBIDDEN_IMPORTS:
                blockers.append({
                    "rule": "forbidden_import",
                    "line": getattr(node, "lineno", 0),
                    "detail": f"研究沙箱禁止导入高危/网络模块: {node.module}",
                })
            if root_mod == "random":
                uses_simulation = True

        # Detect synthetic random data calls (random.* / np.random.*)
        if isinstance(node, ast.Attribute):
            if node.attr == "random" and isinstance(node.value, ast.Name) and node.value.id in ("np", "numpy"):
                uses_simulation = True
            elif isinstance(node.value, ast.Name) and node.value.id == "random" and node.attr in ("gauss", "normalvariate", "uniform", "random", "randint", "randrange", "choices"):
                uses_simulation = True

        if isinstance(node, ast.Call):
            fn = node.func
            fn_name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
            line_no = getattr(node, "lineno", 0)

            # 2. Forbidden dynamic execution & dangerous FS deletions
            if fn_name in _FORBIDDEN_CALLS:
                blockers.append({
                    "rule": "forbidden_call",
                    "line": line_no,
                    "detail": f"研究沙箱禁止调用动态执行/系统命令接口: {fn_name}()",
                })
            if isinstance(fn, ast.Attribute) and fn.attr in _DANGEROUS_FS_ATTRS:
                blockers.append({
                    "rule": "forbidden_fs_mutation",
                    "line": line_no,
                    "detail": f"研究沙箱禁止调用高危文件删除接口: .{fn.attr}()",
                })

            # Keyword cost_bps=0 check
            for kw in node.keywords:
                if kw.arg and kw.arg.lower() in _ZERO_COST_NAMES and _const_number(kw.value) == 0.0:
                    blockers.append({
                        "rule": "zero_transaction_cost",
                        "line": line_no,
                        "detail": f"禁止传入零交易成本参数 {kw.arg}=0",
                    })

            # 3. Lookahead shift(-k) / bfill() / rolling(center=True)
            if isinstance(fn, ast.Attribute) and fn.attr == "rolling":
                for kw in node.keywords:
                    if kw.arg == "center" and isinstance(kw.value, ast.Constant) and kw.value.value is True:
                        blockers.append({
                            "rule": "lookahead_centered_rolling",
                            "line": line_no,
                            "detail": "检测到 rolling(center=True) 居中窗口前视偏差",
                        })
            if isinstance(fn, ast.Attribute) and fn.attr == "shift":
                num = _const_number(node.args[0]) if node.args else None
                if num is None:
                    for kw in node.keywords:
                        if kw.arg == "periods":
                            num = _const_number(kw.value)
                if num is not None and num < 0:
                    if _is_label_assign_context(node):
                        p_assign = parent_map.get(id(node))
                        while p_assign is not None and not isinstance(p_assign, ast.Assign):
                            p_assign = parent_map.get(id(p_assign))
                        if isinstance(p_assign, ast.Assign):
                            for tgt in p_assign.targets:
                                if isinstance(tgt, ast.Name):
                                    label_vars.add(tgt.id)
                        warnings.append({
                            "rule": "label_negative_shift",
                            "line": line_no,
                            "detail": f"检测到标签变量赋值含 shift({int(num)})，请确保仅用于训练目标而非特征输入",
                        })
                    else:
                        blockers.append({
                            "rule": "lookahead_negative_shift",
                            "line": line_no,
                            "detail": f"检测到未来函数 shift({int(num)})：禁止使用负偏移读取未来数据",
                        })
            if isinstance(fn, ast.Attribute) and fn.attr in ("bfill", "backfill"):
                blockers.append({
                    "rule": "lookahead_bfill",
                    "line": line_no,
                    "detail": f"检测到未来数据回填 {fn.attr}()，会导致前视偏差",
                })
            if isinstance(fn, ast.Attribute) and fn.attr == "fillna":
                for kw in node.keywords:
                    if kw.arg == "method" and isinstance(kw.value, ast.Constant) and str(kw.value.value) in ("bfill", "backfill"):
                        blockers.append({
                            "rule": "lookahead_bfill",
                            "line": line_no,
                            "detail": "检测到 fillna(method='bfill') 未来数据回填",
                        })

            # 4. Full-sample fit_transform / scaler leakage
            if isinstance(fn, ast.Attribute) and fn.attr == "fit_transform":
                warnings.append({
                    "rule": "potential_full_sample_fit_transform",
                    "line": line_no,
                    "detail": "检测到 fit_transform()，请确认仅在训练集拟合而非全样本拟合",
                })

            # 5. Suspicious non-causal full-series mean/std/rank (warning unless inside rolling/expanding/groupby)
            if isinstance(fn, ast.Attribute) and fn.attr in _LOOKAHEAD_AGGS:
                if not _chain_has_causal_wrapper(fn.value):
                    is_cross_sectional = any(
                        kw.arg == "axis" and _const_number(kw.value) == 1.0
                        for kw in node.keywords
                    )
                    if not is_cross_sectional:
                        warnings.append({
                            "rule": "potential_full_sample_stat",
                            "line": line_no,
                            "detail": f"调用 .{fn.attr}() 未显式包裹 rolling/expanding/groupby/axis=1，请核查是否存在全样本前视偏差",
                        })

    if uses_simulation and not allow_simulation:
        warnings.append({
            "rule": "synthetic_random_data",
            "line": 0,
            "detail": "检测到使用 random 模拟生成收益数据，产物将降级为仿真层级，不可直接进入实盘验证/Pareto榜",
        })

    if require_cost_model:
        cost_hints = ("slippage", "commission", "fee", "cost_bps", "transaction_cost", "net_return")
        if not any(h in src.lower() for h in cost_hints):
            blockers.append({
                "rule": "missing_explicit_cost_model",
                "line": 0,
                "detail": "未检测到显式交易成本/滑点建模字段，违反强制成本模型要求",
            })

    return {
        "passed": len(blockers) == 0,
        "blockers": blockers,
        "warnings": warnings,
        "codeSha256": sha,
        "usesSimulation": uses_simulation,
    }


def compute_deflated_sharpe_ratio(
    sharpe: float,
    *,
    num_trials: int = 1,
    num_obs: int = 252,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    sharpe_std: float = 0.5,
    annualized: bool = False,
    periods_per_year: int = 252,
) -> dict[str, Any]:
    """Compute Bailey & Lopez de Prado Deflated Sharpe Ratio (DSR).

    Penalizes observed Sharpe ratio as cumulative trial count N grows to guard
    against multiple-testing overfitting.
    """
    n_trials = max(1, int(num_trials))
    t_obs = max(5, int(num_obs))
    sr_raw = _safe_finite_float(sharpe, 0.0)
    assert sr_raw is not None
    sr = sr_raw / math.sqrt(max(1, int(periods_per_year))) if annualized else sr_raw
    sr_std = max(1e-6, _safe_finite_float(sharpe_std, 0.5) or 0.5)
    sk = _safe_finite_float(skewness, 0.0) or 0.0
    kt = _safe_finite_float(kurtosis, 3.0) or 3.0
    euler_gamma = 0.5772156649015329

    if n_trials <= 1:
        sr_star = 0.0
    else:
        z1 = _norm_ppf(1.0 - 1.0 / n_trials)
        z2 = _norm_ppf(1.0 - 1.0 / (n_trials * math.e))
        sr_star = sr_std * ((1.0 - euler_gamma) * z1 + euler_gamma * z2)

    denom_inner = max(1e-6, 1.0 - sk * sr + ((kt - 1.0) / 4.0) * (sr ** 2))
    z_stat = (sr - sr_star) * math.sqrt(max(1.0, t_obs - 1.0)) / math.sqrt(denom_inner)
    dsr_prob = _norm_cdf(z_stat)
    return {
        "sharpe": round(sr_raw, 4),
        "periodSharpe": round(sr, 4),
        "expectedMaxSharpe": round(sr_star, 4),
        "numTrials": n_trials,
        "numObs": t_obs,
        "dsr": round(dsr_prob, 4),
        "pValue": round(max(0.0, 1.0 - dsr_prob), 4),
        "significant": dsr_prob >= 0.95,
    }


def evaluate_quant_metrics(
    metrics: dict[str, Any],
    *,
    num_trials: int = 1,
    trials_sharpe_std: float = 0.5,
    thresholds: dict[str, float] | None = None,
    require_real_evidence: bool = False,
) -> dict[str, Any]:
    """Evaluate standardized quant backtest metrics against scientific thresholds."""
    cfg = {
        "minSharpe": 1.0,
        "maxDrawdown": 0.20,
        "minDsr": 0.80,
        "maxDailyTurnover": 0.50,
        "minTrades": 20,
        "minNetExpectancy": 0.0,
    }
    if isinstance(thresholds, dict):
        for k, v in thresholds.items():
            if k in cfg and v is not None:
                cfg[k] = float(v)

    failures: list[str] = []
    insufficient_reasons: list[str] = []

    raw_sr = metrics.get("valSharpe", metrics.get("sharpe"))
    sharpe = _safe_finite_float(raw_sr)
    if sharpe is None:
        failures.append("验证集 Sharpe 缺失或非有限数值 (NaN/Inf)")
        sharpe = 0.0

    is_sharpe = _safe_finite_float(metrics.get("isSharpe"), sharpe)
    if is_sharpe is None:
        failures.append("样本内 Sharpe 非有限数值 (NaN/Inf)")
        is_sharpe = 0.0

    raw_dd = metrics.get("maxDrawdown", metrics.get("maxDD"))
    max_dd = _safe_finite_float(raw_dd)
    if max_dd is None:
        failures.append("最大回撤缺失或非有限数值")
        max_dd = 1.0
    else:
        max_dd = abs(max_dd)
        if max_dd > 1.0:
            max_dd = max_dd / 100.0

    turnover = _safe_finite_float(metrics.get("dailyTurnover", metrics.get("turnover")), 0.0)
    if turnover is None:
        failures.append("日换手率非有限数值")
        turnover = 1.0

    raw_trades = metrics.get("tradeCount", metrics.get("events", metrics.get("trades")))
    has_trades_key = raw_trades is not None
    if has_trades_key:
        tf = _safe_finite_float(raw_trades)
        trades = int(tf) if tf is not None else -1
    else:
        trades = None

    raw_fill = metrics.get("fillRate", metrics.get("fill_rate"))
    if raw_fill is None and require_real_evidence:
        insufficient_reasons.append("缺少可成交率 fillRate 字段")
        fill_rate = 0.0
    else:
        fill_rate = _safe_finite_float(raw_fill, 1.0 if raw_fill is None else None)
        if fill_rate is None or fill_rate < 0.0 or fill_rate > 1.0:
            failures.append("可成交率 fillRate 非法或超出 [0, 1]")
            fill_rate = 0.0

    raw_net = metrics.get("fillableNetExpectancy", metrics.get("netExpectancy", metrics.get("netReturn")))
    net_exp = _safe_finite_float(raw_net)
    if net_exp is None:
        failures.append("成本后净期望缺失或非有限数值 (NaN/Inf)")
        net_exp = 0.0
    elif "fillableNetExpectancy" not in metrics and raw_fill is not None:
        net_exp = net_exp * fill_rate

    raw_obs = metrics.get("numObs", metrics.get("valDays"))
    if raw_obs is not None:
        n_obs = int(raw_obs) if isinstance(raw_obs, (int, float)) and math.isfinite(float(raw_obs)) else 0
        if n_obs < 20:
            insufficient_reasons.append(f"有效观测期不足 (numObs={n_obs} < 20)")
    else:
        n_obs = 252
        if require_real_evidence:
            insufficient_reasons.append("缺少有效观测期 numObs")

    dsr_info = compute_deflated_sharpe_ratio(
        sharpe,
        num_trials=num_trials,
        num_obs=max(20, n_obs),
        skewness=_safe_finite_float(metrics.get("skewness"), 0.0) or 0.0,
        kurtosis=_safe_finite_float(metrics.get("kurtosis"), 3.0) or 3.0,
        sharpe_std=trials_sharpe_std,
    )

    if trades is not None and trades < int(cfg["minTrades"]):
        failures.append(f"有效成交笔数 {max(0, trades)} 不足（至少 {int(cfg['minTrades'])} 笔）")
    elif trades is None and require_real_evidence:
        insufficient_reasons.append(f"缺少成交笔数 tradeCount/events（至少 {int(cfg['minTrades'])} 笔）")
    if fill_rate <= 0.0:
        failures.append("可成交率 fillRate <= 0，无法实际成交")
    if sharpe < cfg["minSharpe"]:
        failures.append(f"验证集 Sharpe={sharpe:.2f} 低于门槛 {cfg['minSharpe']:.2f}")
    if max_dd > cfg["maxDrawdown"]:
        failures.append(f"最大回撤 {max_dd:.1%} 超出红线 {cfg['maxDrawdown']:.1%}")
    if dsr_info["dsr"] < cfg["minDsr"]:
        failures.append(f"多重检验校正 DSR={dsr_info['dsr']:.3f} (N={num_trials}) 低于 {cfg['minDsr']:.2f}")
    if turnover > cfg["maxDailyTurnover"]:
        failures.append(f"日换手率 {turnover:.1%} 过高（上限 {cfg['maxDailyTurnover']:.1%}）")
    if net_exp <= cfg["minNetExpectancy"]:
        failures.append(f"成本后可成交净期望 {net_exp:.4f} 非正")
    if is_sharpe > 0 and sharpe < is_sharpe * 0.45:
        failures.append(f"样本内外衰减过剧（IS={is_sharpe:.2f} -> Val={sharpe:.2f}），疑似过拟合")

    cost_bps = _safe_finite_float(metrics.get("costBps", metrics.get("cost_bps")))
    if cost_bps is not None and cost_bps < 30.0:
        failures.append(f"双边交易成本 {cost_bps} bps < 30 bps 下限")
    if require_real_evidence:
        if cost_bps is None:
            insufficient_reasons.append("缺少显式双边成本 costBps 字段")
        data_rows = _safe_finite_float(metrics.get("dataRows"))
        if data_rows is None or data_rows <= 0:
            insufficient_reasons.append("缺少真实行情样本量 dataRows > 0")

    all_failures = insufficient_reasons + failures
    return {
        "passed": len(all_failures) == 0,
        "insufficientEvidence": len(insufficient_reasons) > 0,
        "failures": all_failures,
        "dsr": dsr_info,
        "normalized": {
            "valSharpe": round(sharpe, 4),
            "isSharpe": round(is_sharpe, 4),
            "maxDrawdown": round(max_dd, 4),
            "dailyTurnover": round(turnover, 4),
            "netExpectancy": round(net_exp, 6),
            "fillRate": round(fill_rate, 4),
            "dsr": dsr_info["dsr"],
        },
    }


def compute_pareto_front(nodes: list[dict[str, Any]]) -> list[str]:
    """Return node IDs on the non-dominated Pareto front across verified non-simulation nodes."""
    candidates: list[tuple[str, tuple[float, float, float, float, float]]] = []
    for n in nodes:
        if n.get("status") not in ("verified", "oos_verified"):
            continue
        m = n.get("metrics") or {}
        if not m or m.get("_simulation") is True:
            continue
        sr = _safe_finite_float(m.get("valSharpe") if m.get("valSharpe") is not None else m.get("sharpe"), 0.0)
        raw_dd = m.get("maxDrawdown") if m.get("maxDrawdown") is not None else m.get("maxDD")
        dd = _safe_finite_float(raw_dd, 1.0)
        assert sr is not None and dd is not None
        dd = abs(dd)
        if dd > 1.0:
            dd /= 100.0
        dsr = _safe_finite_float(m.get("dsr"), 0.0) or 0.0
        raw_to = m.get("dailyTurnover") if m.get("dailyTurnover") is not None else m.get("turnover")
        to = _safe_finite_float(raw_to, 0.5)
        assert to is not None
        fill_rate = _safe_finite_float(m.get("fillRate", m.get("fill_rate")), 1.0)
        fill_rate = max(0.0, min(1.0, fill_rate if fill_rate is not None else 1.0))
        raw_exp = m.get("fillableNetExpectancy")
        has_explicit_exp = raw_exp is not None
        if raw_exp is None:
            cand_exp = m.get("netExpectancy", m.get("net_pct"))
            has_explicit_exp = cand_exp is not None
            exp_val = (_safe_finite_float(cand_exp, 0.0) or 0.0) * fill_rate if cand_exp is not None else 0.0
        else:
            exp_val = _safe_finite_float(raw_exp, 0.0) or 0.0
        if has_explicit_exp and exp_val <= 0.0:
            continue
        candidates.append((n["id"], (exp_val, sr, -dd, dsr, -to)))

    front: list[str] = []
    for nid, vec in candidates:
        dominated = False
        for oid, ovec in candidates:
            if oid == nid:
                continue
            if all(o >= v for o, v in zip(ovec, vec)) and any(o > v for o, v in zip(ovec, vec)):
                dominated = True
                break
        if not dominated:
            front.append(nid)
    return front


class OOSVault:
    """Single-blind Holdout OOS vault enforcing human-gated unlock and anti-peeking."""

    @staticmethod
    def create_lock(
        *,
        is_end: str = "",
        val_end: str = "",
        oos_start: str = "",
        oos_end: str = "",
        oos_paths: list[str] | None = None,
        max_unlocks: int = 1,
    ) -> dict[str, Any]:
        return {
            "locked": True,
            "isEnd": str(is_end or ""),
            "valEnd": str(val_end or ""),
            "oosStart": str(oos_start or ""),
            "oosEnd": str(oos_end or ""),
            "oosPaths": [str(p).strip() for p in (oos_paths or []) if str(p or "").strip()],
            "maxUnlocks": max(1, min(3, int(max_unlocks))),
            "unlockCount": 0,
            "secret": secrets.token_hex(16),
            "grants": [],
        }

    @staticmethod
    def issue_unlock_token(lock: dict[str, Any], session_id: str, node_id: str, actor: str = "operator") -> tuple[dict[str, Any], str]:
        updated = dict(lock or {})
        used = int(updated.get("unlockCount") or 0)
        cap = int(updated.get("maxUnlocks") or 1)
        if used >= cap:
            raise ValueError(f"OOS 盲测保险箱解锁次数已用尽 ({used}/{cap})，禁止反复窥探测试集")
        secret = str(updated.get("secret") or secrets.token_hex(16))
        updated["secret"] = secret
        issued_at = int(time.time())
        payload = f"{session_id}:{node_id}:{issued_at}:{used + 1}"
        sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()[:24]
        token = f"{payload}:{sig}"
        grants = list(updated.get("grants") or [])
        grants.append({"nodeId": node_id, "actor": actor, "at": issued_at, "used": False, "sig": sig})
        updated["grants"] = grants
        updated["unlockCount"] = used + 1
        updated["locked"] = False
        return updated, token

    @staticmethod
    def verify_unlock_token(lock: dict[str, Any], session_id: str, node_id: str, token: str) -> bool:
        parts = str(token or "").split(":")
        if len(parts) != 5:
            return False
        t_sess, t_node, t_at, t_seq, t_sig = parts
        if t_sess != session_id or t_node != node_id:
            return False
        secret = str((lock or {}).get("secret") or "")
        if not secret:
            return False
        expected = hmac.new(secret.encode("utf-8"), f"{t_sess}:{t_node}:{t_at}:{t_seq}".encode("utf-8"), hashlib.sha256).hexdigest()[:24]
        if not hmac.compare_digest(expected, t_sig):
            return False
        grants = (lock or {}).get("grants") or []
        for g in grants:
            if g.get("sig") == t_sig and g.get("nodeId") == node_id:
                return not bool(g.get("used"))
        return False

    @staticmethod
    def consume_unlock_token(lock: dict[str, Any], session_id: str, node_id: str, token: str) -> tuple[dict[str, Any], bool]:
        if not OOSVault.verify_unlock_token(lock, session_id, node_id, token):
            return dict(lock or {}), False
        t_sig = str(token).split(":")[4]
        updated = dict(lock or {})
        consumed_set = set(updated.get("consumedTokens") or [])
        if t_sig in consumed_set:
            return updated, False
        new_grants = []
        consumed = False
        for g in (updated.get("grants") or []):
            item = dict(g)
            if not consumed and item.get("sig") == t_sig and item.get("nodeId") == node_id and not item.get("used"):
                item["used"] = True
                item["usedAt"] = int(time.time())
                consumed = True
            new_grants.append(item)
        if not updated.get("grants"):
            consumed = True
        if consumed:
            consumed_set.add(t_sig)
            updated["consumedTokens"] = sorted(consumed_set)
        updated["grants"] = new_grants
        return updated, consumed

    @staticmethod
    def public_view(lock: dict[str, Any] | None) -> dict[str, Any]:
        clean = dict(lock or {})
        clean.pop("secret", None)
        if isinstance(clean.get("grants"), list):
            clean["grants"] = [
                {k: v for k, v in g.items() if k not in ("sig", "at")} if isinstance(g, dict) else g
                for g in clean["grants"]
            ]
        return clean


def compute_evidence_hash(
    *,
    session_id: str,
    node_id: str,
    code_sha256: str,
    dataset_hash: str,
    params: dict[str, Any],
    metrics: dict[str, Any],
    guardrail_passed: bool,
) -> str:
    canonical = json.dumps(
        {
            "sessionId": session_id,
            "nodeId": node_id,
            "codeSha256": code_sha256,
            "datasetHash": dataset_hash,
            "params": params,
            "metrics": metrics,
            "guardrailPassed": bool(guardrail_passed),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_purged_kfold_splits(
    n_samples: int,
    n_splits: int = 5,
    purge_gap: int = 5,
    embargo_pct: float = 0.01,
) -> list[dict[str, Any]]:
    """Deterministic Purged K-Fold + Embargo splitter with zero train/test leakage."""
    n = max(0, int(n_samples))
    k = max(2, int(n_splits))
    if n < k:
        raise ValueError(f"n_samples ({n}) must be >= n_splits ({k})")
    purge = max(0, int(purge_gap))
    embargo = max(0, int(math.ceil(n * max(0.0, float(embargo_pct)))))
    fold_size = n // k
    rem = n % k
    splits: list[dict[str, Any]] = []
    cursor = 0
    for fold in range(k):
        size = fold_size + (1 if fold < rem else 0)
        t_start = cursor
        t_end = cursor + size  # exclusive
        cursor = t_end
        purge_start = max(0, t_start - purge)
        embargo_end = min(n, t_end + embargo)
        train_ranges: list[list[int]] = []
        if purge_start > 0:
            train_ranges.append([0, purge_start])
        if embargo_end < n:
            train_ranges.append([embargo_end, n])
        splits.append({
            "fold": fold,
            "trainRanges": train_ranges,
            "testRange": [t_start, t_end],
            "purgedCount": t_start - purge_start,
            "embargoCount": embargo_end - t_end,
        })
        if not train_ranges:
            raise ValueError(f"样本量 ({n}) 不足以在 purge={purge}, embargo={embargo} 下形成非空训练折 (fold={fold})")
    return splits


def evaluate_purged_cv(
    fold_returns: list[list[float]] | list[float],
    *,
    min_positive_ratio: float = 0.6,
) -> dict[str, Any]:
    """Evaluate Purged K-Fold consistency across folds (fold series or fold scores)."""
    if not fold_returns:
        return {"meanSharpe": 0.0, "stdSharpe": 0.0, "positiveFoldRatio": 0.0, "worstFold": 0.0, "foldCount": 0, "passed": False}
    scores: list[float] = []
    for item in fold_returns:
        if isinstance(item, (list, tuple)):
            vals = [float(x) for x in item if x is not None]
            if not vals:
                scores.append(0.0)
                continue
            mean_v = sum(vals) / len(vals)
            var_v = sum((x - mean_v) ** 2 for x in vals) / max(1, len(vals) - 1)
            std_v = math.sqrt(var_v)
            scores.append((mean_v / std_v) * math.sqrt(252.0) if std_v > 1e-12 else (1.0 if mean_v > 0 else (-1.0 if mean_v < 0 else 0.0)))
        else:
            scores.append(float(item or 0.0))
    n = len(scores)
    mean_sr = sum(scores) / n
    var_sr = sum((s - mean_sr) ** 2 for s in scores) / max(1, n - 1)
    std_sr = math.sqrt(var_sr)
    pos_ratio = sum(1 for s in scores if s > 0.0) / n
    worst = min(scores)
    passed = (pos_ratio >= float(min_positive_ratio)) and (mean_sr > 0.0)
    return {
        "meanSharpe": round(mean_sr, 4),
        "stdSharpe": round(std_sr, 4),
        "positiveFoldRatio": round(pos_ratio, 4),
        "worstFold": round(worst, 4),
        "foldCount": n,
        "passed": passed,
    }


def compute_reality_check_pvalue(
    strategy_returns: list[float],
    benchmark_returns: list[float] | None = None,
    *,
    num_bootstrap: int = 400,
    block_size: int = 5,
    seed: int = 42,
    candidate_returns_matrix: list[list[float]] | None = None,
) -> dict[str, Any]:
    """White's Reality Check / stationary block bootstrap p-value across candidate family."""
    strat = [float(x) for x in (strategy_returns or []) if _safe_finite_float(x) is not None]
    n = len(strat)
    if n < 5:
        return {"meanExcess": 0.0, "tStat": 0.0, "pValue": 1.0, "passed": False, "numBootstrap": 0, "reason": "insufficient_samples"}
    bench = [float(x) if _safe_finite_float(x) is not None else 0.0 for x in (benchmark_returns or [])]
    excess = [strat[i] - (bench[i] if i < len(bench) else 0.0) for i in range(n)]
    mean_ex = sum(excess) / n
    var_ex = sum((d - mean_ex) ** 2 for d in excess) / max(1, n - 1)
    if var_ex <= 1e-18:
        return {"meanExcess": round(mean_ex, 6), "tStat": 0.0, "pValue": 1.0, "passed": False, "numBootstrap": 0, "reason": "zero_variance_degenerate"}
    se_ex = math.sqrt(var_ex / n)
    t_obs = mean_ex / se_ex

    # Build candidate family (fallback to single strategy if matrix not supplied)
    family: list[list[float]] = []
    if candidate_returns_matrix:
        for row in candidate_returns_matrix:
            if len(row) >= n:
                ex_row = [float(row[i]) - (bench[i] if i < len(bench) else 0.0) for i in range(n)]
                m_r = sum(ex_row) / n
                family.append([d - m_r for d in ex_row])
    if not family:
        family = [[d - mean_ex for d in excess]]

    rng = random.Random(int(seed))
    p_restart = 1.0 / max(1.0, float(block_size))
    boots = max(50, int(num_bootstrap))
    exceed = 0
    for _ in range(boots):
        indices: list[int] = []
        idx = rng.randrange(n)
        while len(indices) < n:
            indices.append(idx)
            idx = rng.randrange(n) if rng.random() < p_restart else ((idx + 1) % n)
        max_b_t = -1e18
        for centered_cand in family:
            sample = [centered_cand[k] for k in indices]
            b_mean = sum(sample) / n
            b_var = sum((x - b_mean) ** 2 for x in sample) / max(1, n - 1)
            b_se = math.sqrt(b_var / n) if b_var > 1e-18 else 0.0
            b_t = (b_mean / b_se) if b_se > 1e-18 else 0.0
            if b_t > max_b_t:
                max_b_t = b_t
        if max_b_t >= t_obs:
            exceed += 1
    p_val = (exceed + 1.0) / (boots + 1.0)
    return {
        "meanExcess": round(mean_ex, 6),
        "tStat": round(t_obs, 4),
        "pValue": round(p_val, 4),
        "passed": (mean_ex > 0.0) and (p_val <= 0.10),
        "numBootstrap": boots,
        "numCandidates": len(family),
    }


def build_quant_evidence_card(
    metrics: dict[str, Any],
    *,
    stage: str = "L2",
    ast_scan: dict[str, Any] | None = None,
    reality_check: dict[str, Any] | None = None,
    purged_cv: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build 5-part standardized quantitative evidence card (L0-L6)."""
    m = dict(metrics or {})
    fill_rate = float(m.get("fillRate", m.get("fill_rate", 1.0)) if m.get("fillRate", m.get("fill_rate")) is not None else 1.0)
    cond_exp = float(m.get("fillableNetExpectancy", m.get("netExpectancy", m.get("net_pct", m.get("expectancy", 0.0)))) or 0.0)
    if "fillableNetExpectancy" not in m and m.get("fillRate") is not None:
        obj_val = cond_exp * max(0.0, min(1.0, fill_rate))
    else:
        obj_val = cond_exp
    cost_bps = m.get("costBps", m.get("cost_bps", m.get("roundTripCostBps")))
    cost_val = float(cost_bps) if cost_bps is not None else None
    t_plus_one = bool(m.get("tPlusOne", not bool(m.get("tPlusZero", False))))
    limit_checked = bool(m.get("limitUpDownChecked", m.get("limitChecked", False)))
    events = m.get("events", m.get("trades", m.get("sampleSize")))
    signal_days = m.get("signalDays", m.get("signal_days"))
    unique_stocks = m.get("uniqueStocks", m.get("unique_stocks"))
    dsr_val = m.get("dsr")
    rc_pval = (reality_check or {}).get("pValue", m.get("realityCheckPValue"))
    blockers: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    if cost_val is not None and cost_val < 30.0:
        blockers.append({"rule": "cost_floor_30bps", "detail": f"双边成本 {cost_val} bps < 30 bps 下限"})
    if not t_plus_one:
        blockers.append({"rule": "a_share_t_plus_0", "detail": "违规使用 A 股 T+0 当日买卖假设"})
    if signal_days is not None and int(signal_days) > 0 and int(signal_days) < 30:
        blockers.append({"rule": "sample_signal_days", "detail": f"signalDays={signal_days} < 30 个独立信号日"})
    if ast_scan and not ast_scan.get("passed"):
        for b in (ast_scan.get("blockers") or []):
            blockers.append({"rule": b.get("rule", "ast_leakage"), "detail": b.get("detail", "AST guardrail failed")})
    if stage in ("L2", "L3", "L4", "L5", "L6") and obj_val <= 0.0 and ("netExpectancy" in m or "net_pct" in m or "fillableNetExpectancy" in m):
        blockers.append({"rule": "objective_function", "detail": f"成本后净期望 {obj_val:.6f} <= 0"})
    if not limit_checked:
        warnings.append({"rule": "limit_up_down_unhandled", "detail": "未显式声明涨跌停/可成交率检查"})
    evidence_grade = "measured" if (m.get("evidenceHash") or m.get("_fromSandbox")) else "inferred"
    return {
        "stage": stage,
        "objective": {
            "formula": "E[net_pct|fillable] * fill_rate",
            "fillableNetExpectancy": round(obj_val, 6),
            "fillRate": round(fill_rate, 4),
            "winRateDiagnosticOnly": m.get("winRate", m.get("win_rate")),
        },
        "costAndTradability": {
            "costBps": cost_val,
            "tPlusOne": t_plus_one,
            "limitUpDownChecked": limit_checked,
        },
        "threeLayerSample": {
            "events": int(events) if events is not None else None,
            "signalDays": int(signal_days) if signal_days is not None else None,
            "uniqueStocks": int(unique_stocks) if unique_stocks is not None else None,
        },
        "antiOverfit": {
            "dsr": dsr_val,
            "purgedCv": purged_cv,
            "realityCheckPValue": rc_pval,
            "numTrials": m.get("numTrials"),
        },
        "verdict": {
            "passed": len(blockers) == 0,
            "evidenceGrade": evidence_grade,
            "blockers": blockers,
            "warnings": warnings,
        },
    }


_QUANT_DETECT_RE = re.compile(
    r"(?:sharpe|夏普|回测|backtest|alpha\s*策略|因子\s*(?:回测|评估|挖掘|有效性)|最大?回撤|max\s*drawdown|胜率|win[_\s]?rate|net[_\s]?pct|净期望|涨跌停|滑点|bps|样本外|purged|deflated)",
    re.IGNORECASE,
)
_PY_BLOCK_RE = re.compile(r"```python\s*\n([\s\S]*?)```", re.IGNORECASE)


def _extract_num(pattern: str, text: str) -> float | None:
    m = re.search(pattern, text, re.IGNORECASE)
    if not m:
        return None
    try:
        return float(m.group(1))
    except Exception:
        return None


def audit_quant_submission(
    text_or_payload: str | dict[str, Any],
    *,
    stage: str = "L2",
) -> dict[str, Any]:
    """Enforce the 10 deterministic anti-overfitting & quant engineering rules."""
    is_dict = isinstance(text_or_payload, dict)
    raw_text = json.dumps(text_or_payload, ensure_ascii=False) if is_dict else str(text_or_payload or "")
    quant_detected = is_dict or bool(_QUANT_DETECT_RE.search(raw_text))
    if not quant_detected:
        return {"quantDetected": False, "passed": True, "stage": stage, "blockers": [], "warnings": [], "codeScans": [], "evidenceCard": None}

    metrics: dict[str, Any] = dict(text_or_payload) if is_dict else {}
    code_blocks = _PY_BLOCK_RE.findall(raw_text) if not is_dict else ([text_or_payload.get("code", "")] if text_or_payload.get("code") else [])
    code_scans = [scan_quant_code(cb, require_cost_model=False) for cb in code_blocks if cb.strip()]

    if not is_dict:
        if (v := _extract_num(r"(?:win[_\s]?rate|胜率)\s*[:=：]?\s*([0-9]+(?:\.[0-9]+)?)", raw_text)) is not None:
            metrics["winRate"] = v
        if (v := _extract_num(r"(?:fillableNetExpectancy|netExpectancy|net_pct|净期望)\s*[:=：]?\s*(-?[0-9]+(?:\.[0-9]+)?)", raw_text)) is not None:
            metrics["netExpectancy"] = v
        if (v := _extract_num(r"(?:valSharpe|sharpe|夏普)\s*[:=：]?\s*(-?[0-9]+(?:\.[0-9]+)?)", raw_text)) is not None:
            metrics["valSharpe"] = v
        if (v := _extract_num(r"(?:costBps|cost_bps|双边成本|手续费)\s*[:=：]?\s*([0-9]+(?:\.[0-9]+)?)\s*(?:bps)?", raw_text)) is not None:
            metrics["costBps"] = v
        elif (v := _extract_num(r"(?:slippage[_\s]?bps|滑点)\s*[:=：]?\s*([0-9]+(?:\.[0-9]+)?)\s*(?:bps)?", raw_text)) is not None:
            metrics["costBps"] = round(float(v) * 2.0, 2)
        elif (m_zero := re.search(r"(?:\b0\s*bps|零成本|无手续费|免手续费|zero[\s_-]?cost)", raw_text, re.IGNORECASE)):
            z_prefix = raw_text[max(0, m_zero.start() - 32) : m_zero.start()]
            if not re.search(r"(?:禁止|严禁|不得|并非|而非|不是|不能|误报|驳回|\bavoid\b|\bno\b|\bnot\b|\bnever\b|<)", z_prefix, re.IGNORECASE):
                metrics["costBps"] = 0.0
        if (v := _extract_num(r"(?:signalDays|signal_days|信号日)\s*[:=：]?\s*([0-9]+)", raw_text)) is not None:
            metrics["signalDays"] = int(v)
        if (v := _extract_num(r"(?:events|样本事件数|成交笔数)\s*[:=：]?\s*([0-9]+)", raw_text)) is not None:
            metrics["events"] = int(v)
        if (v := _extract_num(r"(?:uniqueStocks|unique_stocks|覆盖标的|股票数)\s*[:=：]?\s*([0-9]+)", raw_text)) is not None:
            metrics["uniqueStocks"] = int(v)
        if (v := _extract_num(r"(?:dsr|deflated\s*sharpe)\s*[:=：]?\s*(-?[0-9]+(?:\.[0-9]+)?)", raw_text)) is not None:
            metrics["dsr"] = v
        if (v := _extract_num(r"(?:realityCheckPValue|rc[_\s]?p(?:val|value)?)\s*[:=：]?\s*([0-9]+(?:\.[0-9]+)?)", raw_text)) is not None:
            metrics["realityCheckPValue"] = v
        for m_t0 in re.finditer(r"\bT\s*\+\s*0\b", raw_text, re.IGNORECASE):
            prefix = raw_text[max(0, m_t0.start() - 36) : m_t0.start()]
            if not re.search(r"(?:禁止|严禁|不得|不用|不使用|杜绝|并非|而非|不是|违规|误报|驳回|禁止采用|\bavoid\b|\bno\b|\bnot\s+use\b|\bnever\s+use\b)", prefix, re.IGNORECASE):
                metrics["tPlusZero"] = True
                metrics["tPlusOne"] = False
                break
        if re.search(r"(?:涨跌停|limit[_\s-]?up|fillable|fill[_\s]?rate)", raw_text, re.IGNORECASE):
            metrics["limitUpDownChecked"] = True
    elif metrics.get("costBps") is None and metrics.get("slippage_bps", metrics.get("slippageBps")) is not None:
        metrics["costBps"] = round(float(metrics.get("slippage_bps", metrics.get("slippageBps"))) * 2.0, 2)

    blockers: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []
    if is_dict and not any(k in metrics for k in ("netExpectancy", "fillableNetExpectancy", "net_pct", "valSharpe", "sharpe", "winRate")):
        blockers.append({"rule": "insufficient_evidence", "detail": "缺少核心回测指标 (netExpectancy / valSharpe / events)"})
    has_exp = any(k in metrics for k in ("netExpectancy", "fillableNetExpectancy", "net_pct", "expectancy")) or bool(
        re.search(r"(?:net[_\s]?pct|净期望|netExpectancy|fillableNetExpectancy)", raw_text, re.IGNORECASE)
    )
    has_perf_claim = bool(
        any(k in metrics for k in ("netExpectancy", "fillableNetExpectancy", "net_pct", "valSharpe", "sharpe", "winRate"))
        or code_blocks
    )
    if stage in ("L2", "L3", "L4", "L5", "L6") and has_perf_claim:
        if metrics.get("costBps") is None:
            blockers.append({"rule": "cost_model_missing", "detail": "未声明双边交易成本 (强制要求 costBps >= 30 bps)"})
        if (metrics.get("valSharpe") is not None or metrics.get("sharpe") is not None) and not has_exp:
            blockers.append({"rule": "objective_missing", "detail": "缺少核心目标函数 E[net_pct|fillable] * fill_rate（不得仅报夏普或胜率）"})
        if not is_dict and metrics.get("signalDays") is None:
            blockers.append({"rule": "sample_signal_days_missing", "detail": "未汇报独立有效信号日 signalDays（硬门禁要求 >= 30）"})
    # 1. Win-rate fallacy
    if metrics.get("winRate") is not None and not has_exp:
        blockers.append({"rule": "win_rate_fallacy", "detail": "仅以胜率论英雄，未给出核心目标函数 E[net_pct|fillable] * fill_rate"})
    # 2. Objective function <= 0
    exp_val = metrics.get("fillableNetExpectancy", metrics.get("netExpectancy", metrics.get("net_pct")))
    if exp_val is not None and float(exp_val) <= 0.0:
        blockers.append({"rule": "objective_function", "detail": f"成本后净期望 {float(exp_val):.6f} <= 0，不满足正期望门禁"})
    # 3. Cost floor >= 30bps
    if metrics.get("costBps") is not None and float(metrics["costBps"]) < 30.0:
        blockers.append({"rule": "cost_floor_30bps", "detail": f"双边交易成本 {metrics['costBps']} bps < 30 bps 强制下限"})
    # 4. A-share T+0 prohibition
    if metrics.get("tPlusZero") or metrics.get("tPlusOne") is False:
        blockers.append({"rule": "a_share_t_plus_0", "detail": "违规采用 A 股 T+0 当日回转假设，必须强制 T+1"})
    # 5. Limit-up/down tradability check
    if not metrics.get("limitUpDownChecked"):
        item = {"rule": "limit_up_down_unhandled", "detail": "未显式核查一字板涨跌停不可成交与 fill_rate 折算"}
        (blockers if metrics.get("requireTradability") else warnings).append(item)
    # 6. Minimum 30 signal days
    if metrics.get("signalDays") is not None and int(metrics["signalDays"]) < 30:
        blockers.append({"rule": "sample_signal_days", "detail": f"有效信号日 {metrics['signalDays']} < 30 天"})
    # 7. Three-layer sample completeness
    if any(metrics.get(k) is None for k in ("events", "signalDays", "uniqueStocks")):
        warnings.append({"rule": "three_layer_sample_incomplete", "detail": "缺少三层样本完整汇报 (events / signalDays / uniqueStocks)"})
    # 8. AST scan blockers
    for cs in code_scans:
        for b in (cs.get("blockers") or []):
            blockers.append({"rule": b.get("rule", "ast_lookahead_or_leakage"), "detail": b.get("detail", "Python AST 检测到前视/泄漏风险")})
    # 9. OOS / Purged CV / DSR presence
    has_oos = bool(re.search(r"(?:\boos\b|样本外|walk[-\s]?forward|purged|dsr|reality\s*check)", raw_text, re.IGNORECASE)) or metrics.get("dsr") is not None
    if not has_oos:
        warnings.append({"rule": "oos_missing", "detail": "缺少样本外 (OOS) / Purged K-Fold / DSR 防过拟合验证"})
    # 10. DSR / Reality Check significance
    if metrics.get("dsr") is not None and float(metrics["dsr"]) < 0.50:
        blockers.append({"rule": "dsr_or_rc_insignificant", "detail": f"DSR={metrics['dsr']} < 0.50，未通过多重检验校正"})
    if metrics.get("realityCheckPValue") is not None and float(metrics["realityCheckPValue"]) > 0.20:
        blockers.append({"rule": "dsr_or_rc_insignificant", "detail": f"Reality Check p={metrics['realityCheckPValue']} > 0.20，无法拒绝零假设"})

    card = build_quant_evidence_card(metrics, stage=stage, ast_scan=code_scans[0] if code_scans else None)
    seen_rules = {(b.get("rule"), b.get("detail")) for b in blockers}
    for cb in (card.get("verdict") or {}).get("blockers") or []:
        key = (cb.get("rule"), cb.get("detail"))
        if key not in seen_rules:
            blockers.append(cb)
            seen_rules.add(key)
    return {
        "quantDetected": True,
        "passed": len(blockers) == 0 and bool((card.get("verdict") or {}).get("passed", True)),
        "stage": stage,
        "blockers": blockers,
        "warnings": warnings,
        "codeScans": code_scans,
        "evidenceCard": card,
    }
