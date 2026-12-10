#!/usr/bin/env python3
"""Benchmark: genome evaluations per second, one symbol vs a multi-symbol market (plan Phase 2, open item 1).

  python scripts/bench_discovery.py                 # synthetic data (pipeline speed only, not a trading result)
  python scripts/bench_discovery.py --root . --tf H1 --symbols EURUSD,GBPUSD   # your CSVs in data/

Each evaluation is a fresh genome scored on the TRAIN slice (what breeding does), with no cache hits.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from types import SimpleNamespace

import numpy as np
import pandas as pd

from algolab import discovery_factory as df_mod


def _synthetic(symbol, start, n, seed, tf):
    raw = df_mod.synth(n, seed)
    raw.index = pd.date_range(start, periods=n, freq="h")
    cut = int(n * 0.9)
    return df_mod.Data(symbol, tf, raw.iloc[:cut], cost=0.0001, note="synthetic",
                       window="bench", seal_at=raw.index[cut])


def _args():
    return SimpleNamespace(risk=1.0, min_train_trades=10)


def _time_evals(eng, genomes):
    t0 = time.perf_counter()
    for g in genomes:
        eng.trades(g, "train")
    dt = time.perf_counter() - t0
    return len(genomes) / dt, dt


def bench(datas, n_genomes=200, seed=7):
    """Returns evaluations per second for one engine built from `datas` (one or many symbols)."""
    eng = df_mod.Engine(datas, _args())
    rng = np.random.default_rng(seed)
    fw = np.ones(len(df_mod.FAM_NAMES)) / len(df_mod.FAM_NAMES)
    syms = eng.symbols if len(eng.symbols) > 1 else None
    genomes = [df_mod.random_genome(rng, fw, syms) for _ in range(n_genomes)]
    for g in genomes[:5]:                       # warm the numba compile before timing
        eng.trades(g, "train")
    rate, dt = _time_evals(eng, genomes)
    return {"symbols": eng.symbols, "bars_per_view": {s: int(v.ind.h.size) for s, v in eng.views.items()},
            "genomes": n_genomes, "seconds": round(dt, 3), "evals_per_sec": round(rate, 1)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", help="repo root holding data/SYMBOL_TF.csv (omit for synthetic data)")
    ap.add_argument("--tf", default="H1")
    ap.add_argument("--symbols", default="EURUSD,GBPUSD")
    ap.add_argument("--genomes", type=int, default=200)
    a = ap.parse_args(argv)
    syms = [s.strip() for s in a.symbols.split(",") if s.strip()]
    if a.root:
        from pathlib import Path
        root = Path(a.root)
        datas = []
        for s in syms:
            p = root / "data" / f"{s}_{a.tf}.csv"
            df = df_mod.read_csv_flexible(p)
            cut = int(len(df) * 0.9)
            datas.append(df_mod.Data(s, a.tf, df.iloc[:cut], cost=0.0001, note=str(p),
                                     window="bench", seal_at=df.index[cut]))
        source = "csv"
    else:
        datas = [_synthetic(s, "2021-01-01", 20000, 1 + i, a.tf) for i, s in enumerate(syms)]
        source = "synthetic (pipeline speed only)"
    single = bench(datas[:1], a.genomes)
    market = bench(datas, a.genomes)
    out = {"source": source, "single": single, "market": market,
           "market_vs_single_ratio": round(market["evals_per_sec"] / single["evals_per_sec"], 3)}
    print(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
