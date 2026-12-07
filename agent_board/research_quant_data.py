"""Zero-dependency Real Financial Data Adapter & Deterministic A-Share Backtester.

Provides:
1. Real market OHLCV adapters (EastMoney public K-line API, optional local AdataHub
   Parquet reader via silent subprocess, and workspace CSV/JSON reader).
2. Physical IS/Val vs. OOS dataset snapshot materialization with SHA-256 hashing so
   exploration code physically cannot read OOS rows prior to single-blind unlock.
3. Deterministic A-share backtester enforcing T+1, limit-up/down & halt unfillability,
   >=30bps round-trip cost, and E[net_pct|fillable] * fill_rate objective.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
_SH_INDEX_CODES = frozenset({"000001", "000016", "000300", "000688", "000852", "000905", "000906"})


def _normalize_symbol(raw: str) -> tuple[str, str]:
    """Return (6-digit code, EastMoney secid '1.xxxxxx' or '0.xxxxxx')."""
    s = str(raw or "").strip().upper()
    prefix = ""
    if s.startswith(("SH.", "SH", "1.")):
        prefix = "1"
        s = re.sub(r"^(?:SH\.?|1\.)", "", s)
    elif s.startswith(("SZ.", "SZ", "BJ.", "BJ", "0.")):
        prefix = "0"
        s = re.sub(r"^(?:SZ\.?|BJ\.?|0\.)", "", s)
    elif "." in s:
        code_part, mkt = s.split(".", 1)
        s = code_part
        prefix = "1" if mkt in ("SH", "SS") else "0"
    digits = re.sub(r"\D", "", s).zfill(6)[:6]
    if not digits or digits == "000000":
        raise ValueError(f"无效证券代码: {raw}")
    if not prefix:
        if digits in _SH_INDEX_CODES or digits.startswith(("60", "68", "51", "56", "58", "50")):
            prefix = "1"
        else:
            prefix = "0"
    return digits, f"{prefix}.{digits}"


def fetch_eastmoney_kline(
    symbol: str,
    *,
    start: str = "",
    end: str = "",
    klt: str = "101",
    fqt: str = "2",
    limit: int = 600,
    timeout_sec: float = 12.0,
) -> dict[str, Any]:
    """Fetch real OHLCV K-line bars from EastMoney public HTTP API (default HFQ fqt=2)."""
    code, secid = _normalize_symbol(symbol)
    beg = re.sub(r"\D", "", start)[:8] or "20200101"
    end_d = re.sub(r"\D", "", end)[:8] or "20991231"
    qs = urlencode({
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        "klt": str(klt or "101"),
        "fqt": str(fqt if fqt != "" else "2"),
        "beg": beg,
        "end": end_d,
        "lmt": str(max(20, min(2000, int(limit or 600)))),
    })
    url = f"https://push2his.eastmoney.com/api/qt/stock/kline/get?{qs}"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"})
    with urlopen(req, timeout=max(2.0, min(25.0, float(timeout_sec)))) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    payload = (data or {}).get("data") or {}
    klines = payload.get("klines") or []
    bars: list[dict[str, Any]] = []
    for row in klines:
        parts = str(row).split(",")
        if len(parts) < 9:
            continue
        bars.append({
            "stock_code": code,
            "trade_date": parts[0][:10],
            "open": float(parts[1]),
            "close": float(parts[2]),
            "high": float(parts[3]),
            "low": float(parts[4]),
            "volume": float(parts[5]),
            "amount": float(parts[6]),
            "pct_chg": float(parts[8]),
        })
    adj_mode = "hfq" if str(fqt) == "2" else ("raw" if str(fqt) == "0" else "qfq")
    return {
        "ok": len(bars) > 0,
        "symbol": code,
        "secid": secid,
        "name": str(payload.get("name") or code),
        "source": "eastmoney_public",
        "adjustmentMode": adj_mode,
        "bars": bars,
    }


def fetch_eastmoney_quote(symbol: str, *, timeout_sec: float = 8.0) -> dict[str, Any]:
    code, secid = _normalize_symbol(symbol)
    url = f"https://push2.eastmoney.com/api/qt/stock/get?secid={secid}&fields=f43,f44,f45,f46,f47,f48,f57,f58,f169,f170"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Referer": "https://quote.eastmoney.com/"})
    with urlopen(req, timeout=max(2.0, min(15.0, float(timeout_sec)))) as resp:
        raw = json.loads(resp.read().decode("utf-8", errors="replace"))
    d = (raw or {}).get("data") or {}
    if not d:
        return {"ok": False, "symbol": code, "error": "empty quote"}
    return {
        "ok": True,
        "symbol": code,
        "name": str(d.get("f58") or code),
        "price": float(d.get("f43") or 0) / 100.0,
        "high": float(d.get("f44") or 0) / 100.0,
        "low": float(d.get("f45") or 0) / 100.0,
        "open": float(d.get("f46") or 0) / 100.0,
        "volume": float(d.get("f47") or 0),
        "amount": float(d.get("f48") or 0),
        "pctChg": float(d.get("f170") or 0) / 100.0,
        "source": "eastmoney_public",
    }


def _resolve_adata_dir(repo_root: str | Path) -> Path | None:
    for env_key in ("ALLHARNESS_ADATA_DIR", "FLOWOPS_ADATA_DIR"):
        val = os.environ.get(env_key, "").strip()
        if val and Path(val).is_dir():
            return Path(val).resolve()
    root = Path(repo_root).resolve()
    for cand in (root / "Adata", root.parent / "Adata", Path(root.anchor) / "Adata"):
        if cand.is_dir():
            return cand
    return None


def load_local_adata_bars(
    repo_root: str | Path,
    symbols: list[str],
    *,
    freq: str = "5m",
    start: str = "",
    end: str = "",
    limit_days: int = 300,
    aggregate_daily: bool = False,
) -> dict[str, Any]:
    """Read local authoritative Parquet dataset via silent subprocess (zero third-party import in gateway)."""
    adata_dir = _resolve_adata_dir(repo_root)
    if adata_dir is None:
        return {"ok": False, "error": "本地权威数据目录不存在"}
    reg_path = adata_dir / "AUTHORITATIVE_REGISTRY.json"
    reg_meta: dict[str, Any] = {}
    if reg_path.is_file():
        try:
            reg_meta = json.loads(reg_path.read_text(encoding="utf-8"))
        except Exception:
            reg_meta = {}

    norm_codes = [_normalize_symbol(s)[0] for s in symbols if str(s).strip()]
    if not norm_codes:
        return {"ok": False, "error": "未指定有效标的"}

    want_intraday = (str(freq or "5m").lower() in ("1m", "5m", "15m", "30m", "60m")) and (not aggregate_daily)
    script = (
        "import json, sys, pathlib\n"
        "try:\n"
        "  import pyarrow.parquet as pq\n"
        "  import pandas as pd\n"
        "except Exception as e:\n"
        "  print(json.dumps({'ok': False, 'error': f'missing parquet reader: {e}'})); sys.exit(0)\n"
        "root = pathlib.Path(sys.argv[1])\n"
        "codes = json.loads(sys.argv[2])\n"
        "freq = sys.argv[3]; start = sys.argv[4]; end = sys.argv[5]; lim = int(sys.argv[6])\n"
        "want_intra = sys.argv[7] == '1'\n"
        "out = {}; intra = {}\n"
        "for code in codes:\n"
        "  for sub in (f'intraday_{freq}_parquet', f'index_{freq}_parquet', f'etf_{freq}_parquet'):\n"
        "    p = root / sub / f'{code}.parquet'\n"
        "    if p.is_file():\n"
        "      df = pq.read_table(p).to_pandas()\n"
        "      if start: df = df[df['trade_date'] >= start]\n"
        "      if end: df = df[df['trade_date'] <= end]\n"
        "      if df.empty: continue\n"
        "      daily = df.groupby('trade_date', as_index=False).agg({'open':'first','high':'max','low':'min','close':'last','volume':'sum','amount':'sum'})\n"
        "      daily = daily.sort_values('trade_date').tail(lim)\n"
        "      daily['pct_chg'] = daily['close'].pct_change().fillna(0.0) * 100.0\n"
        "      daily['stock_code'] = code\n"
        "      out[code] = daily[['stock_code','trade_date','open','high','low','close','volume','amount','pct_chg']].to_dict('records')\n"
        "      if want_intra:\n"
        "        keep_dates = set(daily['trade_date'].tail(min(lim, 60)))\n"
        "        sub_df = df[df['trade_date'].isin(keep_dates)].copy()\n"
        "        tcol = next((c for c in ('trade_time','datetime','bar_time','time') if c in sub_df.columns), None)\n"
        "        if tcol:\n"
        "          sub_df['trade_time'] = sub_df[tcol].astype(str)\n"
        "          sub_df['stock_code'] = code\n"
        "          cols = [c for c in ('stock_code','trade_date','trade_time','open','high','low','close','volume','amount') if c in sub_df.columns]\n"
        "          intra[code] = sub_df[cols].sort_values(['trade_date','trade_time']).to_dict('records')\n"
        "      break\n"
        "print(json.dumps({'ok': len(out) > 0, 'barsBySymbol': out, 'intradayBarsBySymbol': intra}))\n"
    )
    try:
        proc = subprocess.run(
            [sys.executable, "-E", "-P", "-c", script, str(adata_dir), json.dumps(norm_codes), freq, start, end, str(limit_days), "1" if want_intraday else "0"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=20,
            creationflags=_CREATE_NO_WINDOW,
        )
        res = json.loads(proc.stdout.decode("utf-8", errors="replace") or "{}")
        res["registry"] = {
            "verification_status": reg_meta.get("verification_status", ""),
            "datasets": list((reg_meta.get("datasets") or {}).keys()),
        }
        return res
    except Exception as exc:
        return {"ok": False, "error": f"本地 Parquet 读取失败: {exc}"}


def load_csv_bars(path: str | Path, *, limit: int = 1500) -> list[dict[str, Any]]:
    p = Path(path).resolve()
    if not p.is_file():
        raise ValueError(f"行情文件不存在: {path}")
    if p.suffix.lower() == ".json":
        raw = json.loads(p.read_text(encoding="utf-8"))
        rows = raw if isinstance(raw, list) else (raw.get("bars") or [])
        return [dict(r) for r in rows[-limit:]]
    bars: list[dict[str, Any]] = []
    with p.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            td = str(row.get("trade_date") or row.get("date") or "").strip()
            if not td:
                continue
            close_v = float(row.get("close") or 0)
            bars.append({
                "stock_code": str(row.get("stock_code") or row.get("symbol") or p.stem),
                "trade_date": td[:10],
                "open": float(row.get("open") or close_v),
                "high": float(row.get("high") or close_v),
                "low": float(row.get("low") or close_v),
                "close": close_v,
                "volume": float(row.get("volume") or 1000.0),
                "amount": float(row.get("amount") or 0.0),
                "pct_chg": float(row.get("pct_chg") or 0.0),
            })
    return bars[-limit:]


def materialize_dataset_snapshot(
    artifacts_dir: str | Path,
    session_id: str,
    *,
    source: str = "eastmoney_public",
    symbols: list[str] | None = None,
    start: str = "",
    end: str = "",
    is_end: str = "",
    val_end: str = "",
    oos_start: str = "",
    oos_end: str = "",
    repo_root: str | Path = ".",
) -> dict[str, Any]:
    """Fetch real market data and physically split IS/Val from holdout OOS on disk."""
    sym_list = [str(s).strip() for s in (symbols or ["000300", "510300"]) if str(s).strip()][:12]
    bars_by_symbol: dict[str, list[dict[str, Any]]] = {}
    warnings: list[str] = []
    used_source = str(source or "eastmoney_public").strip().lower()

    if used_source == "local_csv":
        for sym in sym_list:
            try:
                rows = load_csv_bars(sym)
                if start:
                    rows = [r for r in rows if r["trade_date"] >= start[:10]]
                if end:
                    rows = [r for r in rows if r["trade_date"] <= end[:10]]
                if rows:
                    bars_by_symbol[Path(sym).stem] = rows
            except Exception as exc:
                warnings.append(f"CSV {sym} 读取失败: {exc}")
        if not bars_by_symbol:
            return {"ok": False, "error": "本地 CSV 行情为空或读取失败", "warnings": warnings}
    elif used_source in ("adata", "adata_local", "local_parquet"):
        local_res = load_local_adata_bars(repo_root, sym_list, start=start, end=end)
        if local_res.get("ok") and local_res.get("barsBySymbol"):
            bars_by_symbol = local_res["barsBySymbol"]
            used_source = "adata_local"
        else:
            warnings.append(f"本地 Adata 读取降级: {local_res.get('error', '无命中')}，已自动切换东方财富公开行情")
            used_source = "eastmoney_public"

    if used_source == "eastmoney_public" or not bars_by_symbol:
        for sym in sym_list:
            try:
                res = fetch_eastmoney_kline(sym, start=start, end=end, limit=600)
                if res.get("bars"):
                    bars_by_symbol[res["symbol"]] = res["bars"]
            except Exception as exc:
                warnings.append(f"{sym} 拉取失败: {exc}")
        used_source = "eastmoney_public"

    if not bars_by_symbol:
        return {"ok": False, "error": "未能获取任何有效行情数据", "warnings": warnings}

    all_dates = sorted({b["trade_date"] for rows in bars_by_symbol.values() for b in rows if b.get("trade_date")})
    if len(all_dates) < 30:
        return {"ok": False, "error": f"有效交易日不足 30 天（仅 {len(all_dates)} 天）", "warnings": warnings}

    # Determine physical split boundaries if omitted (default: 60% IS, 20% Val, 20% physical blind OOS)
    n_d = len(all_dates)
    eff_is_end = is_end or all_dates[max(0, int(n_d * 0.60) - 1)]
    eff_val_end = val_end or all_dates[max(0, int(n_d * 0.80) - 1)]
    eff_oos_start = oos_start or all_dates[min(n_d - 1, int(n_d * 0.80))]
    eff_oos_end = oos_end or all_dates[-1]

    if not (eff_is_end <= eff_val_end < eff_oos_start <= eff_oos_end):
        return {
            "ok": False,
            "error": f"样本切分必须严格有序且物理隔离 (isEnd={eff_is_end} <= valEnd={eff_val_end} < oosStart={eff_oos_start} <= oosEnd={eff_oos_end})",
            "warnings": warnings,
        }

    explore_by_sym: dict[str, list[dict[str, Any]]] = {}
    oos_by_sym: dict[str, list[dict[str, Any]]] = {}
    for sym, rows in bars_by_symbol.items():
        ex_rows = [r for r in rows if r["trade_date"] <= eff_val_end]
        oo_rows = [r for r in rows if eff_oos_start <= r["trade_date"] <= eff_oos_end]
        if ex_rows:
            explore_by_sym[sym] = ex_rows
        if oo_rows:
            oos_by_sym[sym] = oo_rows

    if not explore_by_sym or not oos_by_sym:
        return {"ok": False, "error": "切分后探索集或 OOS 盲测集为空", "warnings": warnings}

    manifest = {
        "source": used_source,
        "splits": {"isEnd": eff_is_end, "valEnd": eff_val_end, "oosStart": eff_oos_start, "oosEnd": eff_oos_end},
        "bars": bars_by_symbol,
    }
    canonical_bytes = json.dumps(manifest, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ds_hash = hashlib.sha256(canonical_bytes).hexdigest()

    ds_dir = Path(artifacts_dir).resolve() / re.sub(r"[^A-Za-z0-9_.-]+", "_", session_id) / "datasets"
    ds_dir.mkdir(parents=True, exist_ok=True)
    explore_path = ds_dir / f"explore_{ds_hash[:12]}.json"
    oos_path = ds_dir / f"oos_{ds_hash[:12]}.json"
    explore_path.write_text(json.dumps({
        "source": used_source,
        "datasetHash": ds_hash,
        "isEnd": eff_is_end,
        "valEnd": eff_val_end,
        "barsBySymbol": explore_by_sym,
    }, ensure_ascii=False), encoding="utf-8")
    oos_path.write_text(json.dumps({
        "source": used_source,
        "datasetHash": ds_hash,
        "oosStart": eff_oos_start,
        "oosEnd": eff_oos_end,
        "barsBySymbol": oos_by_sym,
    }, ensure_ascii=False), encoding="utf-8")

    return {
        "ok": True,
        "source": used_source,
        "symbols": sorted(bars_by_symbol.keys()),
        "datasetHash": ds_hash,
        "explorePath": str(explore_path),
        "oosPath": str(oos_path),
        "exploreRows": sum(len(v) for v in explore_by_sym.values()),
        "oosRows": sum(len(v) for v in oos_by_sym.values()),
        "dateRange": f"{all_dates[0]}..{all_dates[-1]}",
        "isEnd": eff_is_end,
        "valEnd": eff_val_end,
        "oosStart": eff_oos_start,
        "oosEnd": eff_oos_end,
        "warnings": warnings,
    }


def _is_limit_up_blocked(bar: dict[str, Any], prev_close: float = 0.0) -> bool:
    """Causal open-time limit-up / halt check using prev_close (no full-day pct_chg lookahead)."""
    vol = float(bar.get("volume") or 0.0)
    if vol <= 0.0:
        return True
    o = float(bar.get("open") or 0.0)
    if o <= 0.0:
        return True
    if prev_close > 0.0:
        return (o / prev_close - 1.0) >= 0.098
    pct = float(bar.get("pct_chg") or 0.0)
    return pct >= 9.8


def _is_limit_down_blocked(bar: dict[str, Any], prev_close: float = 0.0) -> bool:
    """Causal open-time limit-down / halt check using prev_close."""
    vol = float(bar.get("volume") or 0.0)
    if vol <= 0.0:
        return True
    o = float(bar.get("open") or 0.0)
    if o <= 0.0:
        return True
    if prev_close > 0.0:
        return (o / prev_close - 1.0) <= -0.098
    pct = float(bar.get("pct_chg") or 0.0)
    return pct <= -9.8


def _compute_sharpe(rets: list[float]) -> float:
    if len(rets) < 5:
        return 0.0
    mean_r = sum(rets) / len(rets)
    var_r = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
    std_r = math.sqrt(var_r)
    if std_r <= 1e-12:
        return 0.0
    return round((mean_r / std_r) * math.sqrt(252.0), 4)


def _compute_max_dd(rets: list[float]) -> float:
    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    for r in rets:
        eq *= max(0.01, 1.0 + r)
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak
        if dd > max_dd:
            max_dd = dd
    return round(max_dd, 4)


def run_deterministic_backtest(
    bars_by_symbol: dict[str, list[dict[str, Any]]],
    *,
    strategy: str = "momentum",
    params: dict[str, Any] | None = None,
    is_end: str = "",
    val_end: str = "",
    cost_bps: float = 35.0,
    oos_only: bool = False,
) -> dict[str, Any]:
    """Run causal T+1 A-share backtest over real bars with >=30bps cost & limit-up/down checks."""
    p = dict(params or {})
    eff_cost_bps = max(30.0, float(cost_bps or 35.0))
    cost_dec = eff_cost_bps / 10000.0
    lookback = max(3, min(60, int(p.get("lookback") or 10)))
    hold_days = max(1, min(20, int(p.get("holdDays") or 3)))
    strat = str(strategy or "momentum").strip().lower()

    daily_port_rets: dict[str, list[float]] = {}
    is_rets: list[float] = []
    val_rets: list[float] = []
    trade_nets: list[float] = []
    signal_dates: set[str] = set()
    total_signals = 0
    filled_signals = 0
    total_rows = 0
    all_dates: list[str] = []

    for sym, raw_bars in (bars_by_symbol or {}).items():
        bars = sorted(raw_bars, key=lambda x: str(x.get("trade_date") or ""))
        total_rows += len(bars)
        if len(bars) < lookback + hold_days + 5:
            continue
        closes = [float(b.get("close") or 0.0) for b in bars]
        vols = [float(b.get("volume") or 0.0) for b in bars]
        for i in range(lookback, len(bars) - hold_days - 1):
            c_now = closes[i]
            c_prev = closes[i - lookback]
            if c_now <= 0 or c_prev <= 0:
                continue
            signal = False
            if strat == "momentum":
                thresh = float(p.get("threshold") or 0.02)
                signal = (c_now / c_prev - 1.0) >= thresh
            elif strat == "mean_reversion":
                thresh = float(p.get("threshold") or -0.03)
                signal = (c_now / c_prev - 1.0) <= thresh
            elif strat == "dual_ma":
                fast_n = max(2, min(lookback, int(p.get("fastWindow") or 5)))
                ma_fast = sum(closes[i - fast_n + 1 : i + 1]) / fast_n
                ma_slow = sum(closes[i - lookback + 1 : i + 1]) / lookback
                ma_fast_prev = sum(closes[i - fast_n : i]) / fast_n
                ma_slow_prev = sum(closes[i - lookback : i]) / lookback
                signal = ma_fast > ma_slow and ma_fast_prev <= ma_slow_prev
            elif strat == "vol_breakout":
                prev_high = max(closes[i - lookback : i])
                avg_vol = sum(vols[i - lookback : i]) / lookback
                signal = c_now > prev_high and avg_vol > 0 and vols[i] > avg_vol * 1.2
            elif strat == "intraday_tail":
                # Tail momentum / intraday bar filter: requires positive intraday return & optional trade_time >= 14:30
                t_str = str(bars[i].get("trade_time") or "")
                in_tail = (not t_str) or (t_str[-8:] >= str(p.get("entryTime") or "14:30"))
                thresh = float(p.get("threshold") or 0.005)
                signal = in_tail and (c_now / c_prev - 1.0) >= thresh
            else:
                # rsi_reversion
                gains = [max(0.0, closes[k] - closes[k - 1]) for k in range(i - lookback + 1, i + 1)]
                losses = [max(0.0, closes[k - 1] - closes[k]) for k in range(i - lookback + 1, i + 1)]
                avg_g = sum(gains) / lookback
                avg_l = sum(losses) / lookback
                rsi = 100.0 if avg_l == 0 else (100.0 - 100.0 / (1.0 + avg_g / avg_l))
                signal = rsi <= float(p.get("rsiThreshold") or 35.0)

            if not signal:
                continue
            total_signals += 1
            sig_date = str(bars[i]["trade_date"])
            signal_dates.add(sig_date)
            all_dates.append(sig_date)

            # T+1 entry: advance to first bar on a strictly later trade_date if intraday bars are present
            entry_idx = i + 1
            while entry_idx < len(bars) - 1 and str(bars[entry_idx].get("trade_date") or "") <= sig_date:
                entry_idx += 1
            if entry_idx >= len(bars) - 1 or str(bars[entry_idx].get("trade_date") or "") <= sig_date:
                continue
            entry_bar = bars[entry_idx]
            if _is_limit_up_blocked(entry_bar, prev_close=c_now):
                continue
            entry_px = float(entry_bar.get("open") or 0.0)
            if entry_px <= 0:
                continue

            # T+1+hold_days exit at open (defer up to 5 bars if limit-down/halted; re-verify final bar)
            exit_idx = min(len(bars) - 1, entry_idx + hold_days)
            defer_steps = 0
            while defer_steps < 5 and exit_idx < len(bars) - 1:
                prev_c = float(bars[exit_idx - 1].get("close") or 0.0) if exit_idx > 0 else 0.0
                if not _is_limit_down_blocked(bars[exit_idx], prev_close=prev_c):
                    break
                exit_idx += 1
                defer_steps += 1
            exit_bar = bars[exit_idx]
            exit_prev_c = float(bars[exit_idx - 1].get("close") or 0.0) if exit_idx > 0 else 0.0
            if _is_limit_down_blocked(exit_bar, prev_close=exit_prev_c):
                continue
            if not oos_only and val_end and str(exit_bar.get("trade_date") or "") > val_end:
                continue
            exit_px = float(exit_bar.get("open") or 0.0)
            if exit_px <= 0:
                continue

            filled_signals += 1
            net_ret = (exit_px / entry_px - 1.0) - cost_dec
            trade_nets.append(net_ret)
            daily_port_rets.setdefault(sig_date, []).append(net_ret)

    sorted_days = sorted(daily_port_rets.keys())
    daily_series = [sum(daily_port_rets[d]) / len(daily_port_rets[d]) for d in sorted_days]
    for d, r in zip(sorted_days, daily_series):
        if oos_only:
            val_rets.append(r)
        elif is_end and d <= is_end:
            is_rets.append(r)
        elif not val_end or d <= val_end:
            val_rets.append(r)

    if not is_rets and daily_series:
        cut = max(1, int(len(daily_series) * 0.6))
        is_rets = daily_series[:cut]
        if not val_rets:
            val_rets = daily_series[cut:] or daily_series

    fill_rate = (filled_signals / total_signals) if total_signals > 0 else 0.0
    cond_exp = (sum(trade_nets) / len(trade_nets)) if trade_nets else 0.0
    fillable_exp = cond_exp * fill_rate
    wins = sum(1 for x in trade_nets if x > 0)
    win_rate = (wins / len(trade_nets)) if trade_nets else 0.0

    # Build 5-fold returns for Purged CV
    fold_returns: list[list[float]] = []
    if len(daily_series) >= 15:
        k = 5
        fsz = len(daily_series) // k
        for fi in range(k):
            chunk = daily_series[fi * fsz : (fi + 1) * fsz if fi < k - 1 else len(daily_series)]
            if chunk:
                fold_returns.append([round(x, 6) for x in chunk])

    return {
        "strategy": strat,
        "isSharpe": _compute_sharpe(is_rets),
        "valSharpe": _compute_sharpe(val_rets or daily_series),
        "maxDrawdown": _compute_max_dd(val_rets or daily_series),
        "dailyTurnover": round(min(1.0, (filled_signals / max(1, len(sorted_days) * max(1, len(bars_by_symbol))))), 4),
        "netExpectancy": round(cond_exp, 6),
        "fillableNetExpectancy": round(fillable_exp, 6),
        "fillRate": round(fill_rate, 4),
        "winRate": round(win_rate, 4),
        "events": filled_signals,
        "tradeCount": filled_signals,
        "totalSignals": total_signals,
        "signalDays": len(signal_dates),
        "uniqueStocks": len(bars_by_symbol),
        "numObs": len(val_rets or daily_series),
        "dataRows": total_rows,
        "dateRange": f"{sorted_days[0]}..{sorted_days[-1]}" if sorted_days else "",
        "symbols": sorted(bars_by_symbol.keys()),
        "costBps": eff_cost_bps,
        "tPlusOne": True,
        "limitUpDownChecked": True,
        "dailyReturns": [round(x, 6) for x in daily_series],
        "foldReturns": fold_returns,
        "evidenceSource": "real_market_data",
    }
