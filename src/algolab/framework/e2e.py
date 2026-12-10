"""End-to-end offline run of the framework: data -> OCL signals -> prop rules -> sizing -> simulated broker
-> position management -> closures -> report, with invariant checks.

    python -m algolab.framework.e2e --symbols EURUSD,USDJPY --bars 6000

Data: one CSV per symbol and timeframe, {SYMBOL}_{TF}.csv in --data-dir (the scanner's format: time, open,
high, low, close). The timeframes are whatever the enabled strategies name in config/framework.json (htf, ltf,
timeframe), so an H4 setup needs {SYMBOL}_H4.csv. With no files, a SYNTHETIC random walk is used. Synthetic results say nothing about
edge; they only prove the wiring works. The report says which data was used.

Writes state to a temporary directory (never the repo's state/), replaces alerts with a recorder, and
restores everything it patched. Exit code 0 when every invariant holds.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import tempfile
from collections import namedtuple
from pathlib import Path

import numpy as np
import pandas as pd

from algolab.backtest.engine import load_csv
from algolab.framework.prop import PropRules, load_prop_config
from algolab.framework.replay import SimBroker, run_replay
from algolab.framework.timeframe import TimeFrame, normalize_tf
from algolab.ops import alerts, state as ops_state
from algolab.profile import ROOT

log = logging.getLogger("algolab.e2e")
def cost_model(symbols: list[str]) -> tuple[dict[str, float], float]:
    """Spreads (price units) and commission per lot from config/backtest.json, the same costs the legacy backtest
    uses (audit M1). The configured spread is for 4-decimal pairs; JPY pairs are scaled by 100 (pip 0.01)."""
    costs = json.loads((ROOT / "config" / "backtest.json").read_text())["costs"]
    base = float(costs["spread"])
    spreads = {s: base * 100 if s.endswith("JPY") else base for s in symbols}
    return spreads, float(costs["commission_per_lot"])
START = {"EURUSD": (1.10, 0.0004), "GBPUSD": (1.27, 0.0005), "USDJPY": (150.0, 0.06), "EURJPY": (165.0, 0.07)}
KNOWN_REASONS = {"SL", "TRAIL", "TP", "DISASTER", "HTF", "PROP", "WEEKEND", "CLOSE", "EOD", "BROKER_CLOSE", "TIME"}
PANDAS_RULE = {"M5": "5min", "M15": "15min", "M30": "30min", "H1": "1h", "H4": "4h", "D1": "1D"}
DEFAULT_TFS = ("M5", "M15")


def required_timeframes(entries: list[dict], default_tf: str = "M5") -> list[str]:
    """Every timeframe the given framework entries read, from their own config: params "timeframe", "htf", "mtf" and
    "ltf" (any spelling normalize_tf accepts). An entry that names none uses default_tf (the framework timeframe).
    Returned finest first: the first name is the replay clock that every other timeframe is aligned to."""
    tfs: set[str] = set()
    for e in entries:
        params = e.get("params", {})
        named = [params[k] for k in ("timeframe", "htf", "mtf", "ltf") if k in params]
        for name in (named or [default_tf]):
            tfs.add(normalize_tf(name))
    return sorted(tfs, key=lambda t: TimeFrame(t).seconds)


def tf_file(data_dir: Path, symbol: str, tf: str) -> Path:
    return data_dir / f"{symbol}_{tf}.csv"


def synthetic(symbol: str, n: int, seed: int, tfs: tuple[str, ...] = DEFAULT_TFS) -> dict[str, pd.DataFrame]:
    """Random walk built at M1 when M1 is requested (the framework's LTF can be M1), otherwise at M5. Every
    other timeframe is resampled from that base, so all of them show the same prices. n counts M5 bars: the base
    series has n * (300 / base seconds) bars, and its per-bar volatility is scaled so each 5-minute span moves the
    same as before."""
    start, vol = START.get(symbol, (1.0, 0.0004))
    for tf in tfs:
        if tf not in PANDAS_RULE and tf != "M1":
            raise ValueError(f"synthetic data has no {tf}; use M1 or coarser")
    base = "M1" if "M1" in tfs else "M5"
    base_sec = TimeFrame(base).seconds
    ratio = 300 // base_sec
    m = n * ratio
    bar_vol = vol / np.sqrt(ratio)
    rng = np.random.default_rng(seed + sum(map(ord, symbol)))
    close = start + np.cumsum(rng.normal(0, bar_vol, m))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, bar_vol, m)
    low = np.minimum(open_, close) - rng.uniform(0, bar_vol, m)
    rule = {"M1": "1min", **PANDAS_RULE}[base]
    idx = pd.date_range("2026-01-05 00:00", periods=m, freq=rule)
    fine = pd.DataFrame({"open": open_, "high": high, "low": low, "close": close}, index=idx)
    out = {}
    for tf in tfs:
        if tf == base:
            out[tf] = fine
        elif tf in PANDAS_RULE:
            out[tf] = fine.resample(PANDAS_RULE[tf], label="left", closed="left").agg(
                {"open": "first", "high": "max", "low": "min", "close": "last"}).dropna()
        else:
            raise ValueError(f"synthetic data has no {tf}; use M1 or coarser")
    return out


def load_real(symbol: str, data_dir: Path, tfs: tuple[str, ...] = DEFAULT_TFS) -> dict[str, pd.DataFrame]:
    return {tf: load_csv(tf_file(data_dir, symbol, tf)) for tf in tfs}


WindowData = namedtuple("WindowData", "per index source start tfs")


def build_window(symbols: list[str], bars: int, seed: int, data_dir: Path | None,
                 keep_fraction: float = 1.0, tfs: tuple[str, ...] = DEFAULT_TFS,
                 window: tuple = (0.0, 1.0), warm: int = 0) -> WindowData:
    """Data for one slice of history. window = (start, end). Each bound is a fraction of the clock index, or a
    calendar time (pd.Timestamp, UTC, naive: the first bar at or after a start, the bars before an end), or
    None (the start or the end of the data). Calendar bounds keep a window fixed as history grows (audit H4). The replay
    runs on [start, end) with `warm` extra clock bars before it so indicators are warm. start is the first
    bar of the window proper: trades that open before it belong to the warm-up and must be dropped.
    tfs is finest first (see required_timeframes). keep_fraction < 1 keeps only the first part of real
    history. Every timeframe is cut at the same last bar, so no replay step can read a bar that opened after
    the clock."""
    tfs = tuple(tfs)
    if not tfs:
        raise ValueError("nothing to replay: no strategy types selected")
    a, b = window
    dated = any(isinstance(x, pd.Timestamp) for x in (a, b))
    if not dated and not (0.0 <= a < b <= 1.0):
        raise ValueError(f"window must satisfy 0 <= start < end <= 1 (got {window})")
    clock = tfs[0]
    real = data_dir is not None and all(tf_file(data_dir, s, tf).exists() for s in symbols for tf in tfs)
    if real:
        per = {s: load_real(s, data_dir, tfs) for s in symbols}
        index = per[symbols[0]][clock].index
        for s in symbols[1:]:
            index = index.intersection(per[s][clock].index)
        index = index.sort_values()
        if keep_fraction < 1.0:
            index = index[: max(int(len(index) * keep_fraction), 1)]
        end = index[-1]
        for s in symbols:
            for tf in tfs:
                df = per[s][tf]
                per[s][tf] = df.loc[index] if tf == clock else df[df.index <= end]
        source = f"CSV in {data_dir}"
    else:
        per = {s: synthetic(s, bars, seed, tfs) for s in symbols}
        index = per[symbols[0]][clock].index
        source = "SYNTHETIC random walk (not market data; proves wiring only)"

    n = len(index)
    lo, hi = _bound(index, a, n, end=False), _bound(index, b, n, end=True)
    if lo >= hi:
        raise ValueError(f"window {window} is empty for {n} bars")
    start_at = index[lo]
    idx = index[max(lo - warm, 0):hi]
    for s in symbols:
        for tf in tfs:
            df = per[s][tf]
            per[s][tf] = df.loc[idx] if tf == clock else df[df.index <= idx[-1]]
    return WindowData(per, idx, source, start_at, tfs)


def _bound(index: pd.DatetimeIndex, bound, n: int, *, end: bool) -> int:
    """Bar position of one window bound: None is the data edge, a Timestamp is a calendar time, a number is a
    fraction of the bars."""
    if bound is None:
        return n if end else 0
    if isinstance(bound, pd.Timestamp):
        if index.tz is not None:
            raise ValueError("calendar window bounds need a naive UTC index")
        return int(index.searchsorted(bound, side="left"))
    return int(n * bound)


def build_data(symbols: list[str], bars: int, seed: int, data_dir: Path | None,
               keep_fraction: float = 1.0, tfs: tuple[str, ...] = DEFAULT_TFS
               ) -> tuple[dict, pd.DatetimeIndex, str]:
    """Whole-history data (no window). See build_window."""
    w = build_window(symbols, bars, seed, data_dir, keep_fraction, tfs)
    return w.per, w.index, w.source


def check_invariants(sim: SimBroker, curve: list[dict], prop_rules: PropRules | None, cfg_ocl: dict) -> list[dict]:
    """Each check returns {name, ok, detail}. A failed check means the run must not be trusted."""
    checks = []

    total = sum(t["pnl"] for t in sim.trades)
    checks.append({"name": "balance reconciles with trades",
                   "ok": abs(sim.start_balance + total - sim.balance) < 1e-6,
                   "detail": f"start {sim.start_balance:.2f} + pnl {total:.2f} vs balance {sim.balance:.2f}"})
    checks.append({"name": "no position left open", "ok": not sim.positions,
                   "detail": f"open: {len(sim.positions)}"})
    checks.append({"name": "all close reasons known",
                   "ok": all(t["reason"] in KNOWN_REASONS for t in sim.trades),
                   "detail": sorted({t["reason"] for t in sim.trades})})

    if prop_rules is not None:
        failed_at = next((pt["t"] for pt in curve if pt["status"] == "FAILED"), None)
        if failed_at is not None:
            late = [o for o in sim.orders if o["time"] >= failed_at]
            checks.append({"name": "no order after prop FAILED", "ok": not late,
                           "detail": f"{len(late)} order(s) after {failed_at}"})
        if prop_rules.drawdown_type == "static":
            floor = prop_rules.account_size_usd * (1 - prop_rules.max_drawdown_pct / 100)
            breaches = [pt for pt in curve if pt["equity"] <= floor and pt["status"] != "FAILED"]
            checks.append({"name": "equity never below the total-loss floor unless FAILED",
                           "ok": not breaches,
                           "detail": f"floor {floor:.2f}; unflagged breaches: {len(breaches)}"})
        max_lots = prop_rules.max_lots_total or 0
        bad_size = []
        for o in sim.orders:
            risk = abs(o["fill"] - o["sl"]) * o["lots"] * CONTRACT_SIZE * 1.0
            limit = o["equity"] * prop_rules.per_order_max_pct / 100
            if max_lots and o["lots"] > max_lots + 1e-9:
                bad_size.append(f"{o['ticket']} lots {o['lots']} > {max_lots}")
            if o["symbol"][3:6] == "USD" and risk > limit * 1.001:
                bad_size.append(f"{o['ticket']} risk {risk:.2f} > {limit:.2f}")
        checks.append({"name": "sizes within prop risk and lot caps", "ok": not bad_size,
                       "detail": bad_size[:3] or "ok"})
    checks.append({"name": "every order has its broker stop on the losing side of the fill",
                   "ok": all((o["sl"] < o["fill"]) if o.get("side", "BUY") == "BUY" else (o["sl"] > o["fill"])
                             for o in sim.orders),
                   "detail": f"{len(sim.orders)} order(s)"})
    return checks


CONTRACT_SIZE = 100000.0


def run_e2e(symbols: list[str], bars: int = 3000, seed: int = 7, data_dir: Path | None = None,
            prop_enabled: bool = True, balance: float = 10000.0,
            out_dir: Path | None = None, prop_override: dict | None = None,
            warmup: int = 130, strategy_types: tuple[str, ...] = (),
            keep_fraction: float = 1.0, framework_cfg: dict | None = None,
            strategy_params: dict[str, dict] | None = None,
            prebuilt: WindowData | None = None,
            strategy_indexes: tuple[int, ...] | None = None) -> dict:
    base = framework_cfg if framework_cfg is not None else json.loads(
        (ROOT / "config" / "framework.json").read_text())
    # strategy_types is the explicit list to replay (validation passes only the strategies it enabled).
    # Selected entries are replayed as enabled; the others are left out. strategy_params overrides the
    # named strategy's params for this replay only (the tuner uses it for each trial).
    # strategy_indexes, when given, selects exact framework.json entries by position instead. Several entries can
    # share a type (two "discovered" candidates), so a type alone cannot say which one to replay. Every position
    # is kept in that case, with the unselected entries switched off, so an entry's index in the replay is its
    # framework.json index, the same index the live runner uses.
    entries = []
    for idx, s in enumerate(base["strategies"]):
        if strategy_indexes is not None:
            chosen = idx in strategy_indexes
        else:
            chosen = s["type"] in strategy_types
            if not chosen:
                continue
        params = dict(s.get("params", {}))
        if chosen:
            params.update((strategy_params or {}).get(s["type"], {}))
        entries.append({**s, "enabled": chosen, "params": params})
    cfg = {**base, "enabled": True, "strategies": entries}
    cfg["max_spread_atr"] = cfg.get("max_spread_atr", 0.25)

    pcfg = load_prop_config()
    if prop_override is not None:
        pcfg = {**pcfg, **prop_override}                 # tests: override fields of config/prop.json
    pcfg = {**pcfg, "enabled": prop_enabled}
    rules = PropRules.from_dict(pcfg) if prop_enabled else None

    tfs = required_timeframes([e for e in cfg["strategies"] if e["enabled"]], cfg.get("timeframe", "M5"))
    if prebuilt is not None:
        per, index, source = prebuilt.per, prebuilt.index, prebuilt.source
    else:
        per, index, source = build_data(symbols, bars, seed, data_dir, keep_fraction, tuple(tfs))
    tmp = Path(tempfile.mkdtemp(prefix="algolab-e2e-"))
    old_state_dir, old_send = ops_state.STATE_DIR, alerts.send
    recorded: list[str] = []
    try:
        ops_state.STATE_DIR = tmp / "state"
        alerts.send = lambda text, *a, **k: recorded.append(text) or True
        spreads, commission = cost_model(symbols)
        sim = SimBroker(per, index, spreads, balance, ltf=tfs[0], commission_per_lot=commission)
        with ops_state.skip_unchanged_writes():                          # A12: private state folder, skip no-op writes
            out = asyncio.run(run_replay(sim, symbols, cfg, pcfg, warmup))   # always explicit: never the real config/prop.json
        checks = check_invariants(sim, out["curve"], rules, cfg)
    finally:
        ops_state.STATE_DIR, alerts.send = old_state_dir, old_send

    pnl = [t["pnl"] for t in sim.trades]
    report = {
        "data": source, "symbols": symbols, "bars": len(index), "seed": seed,
        "strategy_types": list(strategy_types),
        "strategy_indexes": None if strategy_indexes is None else list(strategy_indexes), "timeframes": tfs,
        "profile": pcfg.get("firm") if prop_enabled else None,
        "balance": {"start": sim.start_balance, "end": round(sim.balance, 2)},
        "orders": len(sim.orders), "trades": len(sim.trades),
        "wins": int(sum(1 for x in pnl if x > 0)), "net": round(sum(pnl), 2),
        "reasons": pd.Series([t["reason"] for t in sim.trades]).value_counts().to_dict() if sim.trades else {},
        "framework_closures": pd.Series([e["reason"] for e in out["events"]]).value_counts().to_dict()
        if out["events"] else {},
        "prop_final": out["curve"][-1]["status"] if out["curve"] else None,
        "alerts": len(recorded),
        "checks": checks,
        "passed": all(c["ok"] for c in checks),
        "trade_log": sim.trades,
    }
    if out_dir is not None:
        out_dir.mkdir(parents=True, exist_ok=True)
        (out_dir / "e2e_report.json").write_text(json.dumps(report, indent=2, default=str))
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m algolab.framework.e2e")
    ap.add_argument("--symbols", default="EURUSD,USDJPY")
    ap.add_argument("--bars", type=int, default=6000, help="M5 bars per symbol (synthetic only)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--data-dir", default=str(ROOT / "data"))
    ap.add_argument("--no-prop", action="store_true", help="run without prop rules")
    ap.add_argument("--balance", type=float, default=10000.0)
    ap.add_argument("--out", default=str(ROOT / "reports" / "e2e"))
    ap.add_argument("--types", default="",
                    help="comma list of strategy types to replay (default: the five seq_* types). They are "
                         "replayed as enabled for this run only; config/framework.json is not changed.")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.WARNING)
    from algolab.backtest.validate import SEQ_TYPES            # local import: validate imports this module
    types = tuple(t.strip() for t in args.types.split(",") if t.strip()) or tuple(SEQ_TYPES)
    rep = run_e2e([s.strip() for s in args.symbols.split(",") if s.strip()], bars=args.bars,
                  seed=args.seed, data_dir=Path(args.data_dir), strategy_types=types,
                  prop_enabled=not args.no_prop, balance=args.balance, out_dir=Path(args.out))
    print(f"data: {rep['data']}  bars: {rep['bars']}  symbols: {', '.join(rep['symbols'])}")
    print(f"profile: {rep['profile']}  prop final: {rep['prop_final']}")
    print(f"orders: {rep['orders']}  trades: {rep['trades']}  wins: {rep['wins']}  net: {rep['net']}")
    print(f"broker exits: {rep['reasons']}")
    print(f"framework closures: {rep['framework_closures']}")
    print(f"balance: {rep['balance']['start']} -> {rep['balance']['end']}")
    for c in rep["checks"]:
        print(f"  [{'OK' if c['ok'] else 'FAIL'}] {c['name']}: {c['detail']}")
    print(f"report: {Path(args.out) / 'e2e_report.json'}")
    print("RESULT:", "PASS" if rep["passed"] else "FAIL")
    return 0 if rep["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
