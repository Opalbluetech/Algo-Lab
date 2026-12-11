#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
algolab.discovery.factory  -  strategy discovery for Algo-Lab (REPORT ONLY)
==========================================================================

Breeds, tests and ranks candidate strategies on the SAME history CSVs the rest of
Algo-Lab uses (data/{SYMBOL}_{TF}.csv). It follows the repo's own safety rules:

  * Reads CSVs only. It never imports MetaTrader5 (live/adapter.py stays the only MT5 module).
  * The final 10% of every history file is SEALED: never loaded into breeding, gates or
    ledger statistics, so `algolab sealed` stays a clean one-time test.
  * Every run that reaches the hold-out gate is counted in state/discovery_ledger.json.
    After max_holdout_uses on the same data window the factory refuses until new data arrives.
  * It never edits config/strategy.json or config/framework.json. It only writes
    reports/discovery.json (+ csv). A person reviews, then promotes a candidate.

Pipeline (one run): breeding (GA) -> optimizer (hill-climb) -> auto-tuner (adaptive mutation)
-> loop feedback (family weights + gene bank) -> built-in backtester -> gates
(validation, beat-random, Monte-Carlo, nudge, hold-out) -> top-N report.

Public API for later live wiring:
    from algolab.discovery_factory import sig_and_fill_for_genome
    sig, fill = sig_and_fill_for_genome(df, genome)   # sig[-1] / fill[-1] = last CLOSED bar

NOT financial advice. Backtests are estimates. Forward-test on demo first.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

# Live Hilega-Milega math (the same functions the live strategies use). Pure numpy, no MT5.
from algolab.framework.strategies.indicators import hm_ema_series, hm_rsi_series
from algolab.framework.timeframe import TimeFrame

# --------------------------------------------------------------------------------------
# numba is optional but makes everything ~10-20x faster.   pip install numba
# --------------------------------------------------------------------------------------
try:
    from numba import njit
    HAVE_NUMBA = True
except Exception:  # pragma: no cover
    HAVE_NUMBA = False

    def njit(*args, **kwargs):
        if len(args) == 1 and callable(args[0]):
            return args[0]
        return lambda f: f

np.seterr(all="ignore")


# ======================================================================================
# 1. BUILT-IN BACKTESTER
# ======================================================================================
@njit(cache=True)
def run_bt_loop(o, h, l, c, atr, sig, fill, sl_m, tp_m, max_hold, cost):
    """Reference bar-by-bar trade loop. Kept as the oracle for run_bt_vec (see tests).
    Under numba this is compiled; without numba it is plain Python and very slow.

    Two fill models, chosen per signal bar by `fill` (NaN = not set):
      * fill is NaN : signal at close of bar i -> entry at OPEN of bar i+1 (no look-ahead).
                      Exits are checked from bar i+1.
      * fill is set : a resting limit at that price, filled during bar i (the touch bar).
                      Exits are checked from bar i, so the touch bar's range counts.
    One trade at a time. SL/TP in ATR multiples. If SL and TP both touched in the same
    bar, SL is assumed first (pessimistic). Result per trade is in R (risk multiples):
    R = (price move - cost) / stop distance.
    """
    n = len(c)
    out_r = np.empty(n, np.float64)
    out_i = np.empty(n, np.int64)
    k = 0
    idx = np.nonzero(sig)[0]
    m = len(idx)
    p = 0
    while p < m:
        i = idx[p]
        if i >= n - 2:
            break
        a = atr[i]
        if not a > 0.0:
            p += 1
            continue
        s = sig[i]
        if np.isnan(fill[i]):
            entry = o[i + 1]
            start = i + 1
        else:
            entry = fill[i]
            start = i
        sl_d = a * sl_m
        tp_d = a * tp_m
        if s == 1:
            sl = entry - sl_d
            tp = entry + tp_d
        else:
            sl = entry + sl_d
            tp = entry - tp_d
        last = start + max_hold
        if last > n - 1:
            last = n - 1
        j_exit = last
        exit_p = c[last]
        for j in range(start, last + 1):
            if s == 1:
                hit_sl = l[j] <= sl
                hit_tp = h[j] >= tp
            else:
                hit_sl = h[j] >= sl
                hit_tp = l[j] <= tp
            if hit_sl:
                exit_p = sl
                j_exit = j
                break
            if hit_tp:
                exit_p = tp
                j_exit = j
                break
        pnl = (exit_p - entry) * s - cost
        out_r[k] = pnl / sl_d
        out_i[k] = j_exit
        k += 1
        p += 1                                   # always move past this signal, even if it exits on its own bar
        while p < m and idx[p] < j_exit:
            p += 1
    return out_r[:k], out_i[:k]


def run_bt_vec(o, h, l, c, atr, sig, fill, sl_m, tp_m, max_hold, cost, chunk=2048):
    """Vectorized trade simulator. Same rules and same output as run_bt_loop, without a per-bar
    Python loop.

    Every signal's exit depends only on its own entry, so all exits are found at once with a
    sliding window (first bar that touches SL or TP, SL first if both, else the last bar of the
    hold). The one-trade-at-a-time rule is then a short greedy pass over the candidates, which
    is the only sequential step left. Signals are processed in chunks to bound memory.
    """
    n = len(c)
    sig = np.asarray(sig)
    idx = np.nonzero(sig)[0]
    idx = idx[idx < n - 2]                       # loop: "if i >= n - 2: break"
    idx = idx[atr[idx] > 0.0]                    # loop: "if not a > 0: skip" (NaN fails too)
    m = len(idx)
    if m == 0:
        return np.empty(0, np.float64), np.empty(0, np.int64)

    sv = sig[idx].astype(np.float64)             # raw signal value, used in pnl as the loop does
    long_ = sig[idx] == 1                        # loop: "if s == 1" picks the long branch
    d = np.where(long_, 1.0, -1.0)
    fl = fill[idx]
    no_fill = np.isnan(fl)
    start = np.where(no_fill, idx + 1, idx)      # next-open entry, or the touch bar
    entry = np.where(no_fill, o[idx + 1], fl)
    a = atr[idx]
    sl_d = a * sl_m
    tp_d = a * tp_m
    sl = entry - d * sl_d
    tp = entry + d * tp_d
    last = np.minimum(start + max_hold, n - 1)

    W = int(max_hold) + 1
    L = np.concatenate([l, np.full(W, np.nan)])  # pad so the window never runs off the end
    H = np.concatenate([h, np.full(W, np.nan)])
    ar = np.arange(W)
    j_exit = np.empty(m, np.int64)
    exit_p = np.empty(m, np.float64)
    for lo in range(0, m, chunk):
        s_ = slice(lo, min(m, lo + chunk))
        st, lst = start[s_], last[s_]
        win = st[:, None] + ar[None, :]
        valid = win <= lst[:, None]
        lw, hw = L[win], H[win]
        lg = long_[s_][:, None]
        slc, tpc = sl[s_][:, None], tp[s_][:, None]
        hit_sl = np.where(lg, lw <= slc, hw >= slc) & valid
        hit_tp = np.where(lg, hw >= tpc, lw <= tpc) & valid
        hit = hit_sl | hit_tp
        any_hit = hit.any(axis=1)
        first = hit.argmax(axis=1)
        rows = np.arange(len(st))
        ex = np.where(hit_sl[rows, first], sl[s_], tp[s_])   # SL wins a same-bar tie
        j_exit[s_] = np.where(any_hit, st + first, lst)
        exit_p[s_] = np.where(any_hit, ex, c[lst])

    r_all = ((exit_p - entry) * sv - cost) / sl_d
    keep = []
    nxt = -1                                     # loop: skip signals with i < previous exit bar
    for k in range(m):
        if idx[k] < nxt:
            continue
        keep.append(k)
        nxt = j_exit[k]
    keep = np.asarray(keep, np.int64)
    return r_all[keep], j_exit[keep]


# Numba users keep the compiled loop. Everyone else gets the vectorized path. Both are tested equal.
run_bt = run_bt_loop if HAVE_NUMBA else run_bt_vec


def metrics(r, risk=0.01):
    """Trade statistics from an array of R multiples. risk = fraction of equity per trade."""
    n = len(r)
    if n == 0:
        return dict(n=0, exp=0.0, pf=0.0, wr=0.0, tot=0.0, dd_r=0.0, dd_pct=0.0,
                    ret_pct=0.0, t=0.0, recovery=0.0)
    gp = r[r > 0].sum()
    gl = -r[r < 0].sum()
    pf = gp / gl if gl > 1e-12 else (99.0 if gp > 0 else 0.0)
    cum = np.cumsum(r)
    peak = np.maximum.accumulate(np.concatenate(([0.0], cum)))[1:]
    dd_r = float((peak - cum).max())
    eq = np.cumprod(1.0 + risk * r)
    pk = np.maximum.accumulate(np.maximum(eq, 1.0))
    dd_pct = float((1.0 - eq / pk).max() * 100.0)
    sd = r.std(ddof=1) if n > 1 else 0.0
    t = r.mean() / sd * np.sqrt(n) if sd > 1e-12 else 0.0
    tot = float(cum[-1])
    rec = tot / dd_r if dd_r > 1e-9 else (tot if tot > 0 else 0.0)
    return dict(n=int(n), exp=float(r.mean()), pf=float(min(pf, 99.0)),
                wr=float((r > 0).mean() * 100.0), tot=tot, dd_r=dd_r, dd_pct=dd_pct,
                ret_pct=float((eq[-1] - 1.0) * 100.0), t=float(t), recovery=float(rec))


def fit_from_r(r, min_n, risk):
    """Fitness used by the breeding loop (TRAIN slice only)."""
    n = len(r)
    if n < min_n:
        return -5.0 + n / max(min_n, 1)          # strongly penalise too few trades
    m = metrics(r, risk)
    if m["t"] <= 0:
        return m["t"]
    return m["t"] * (1.0 - min(0.7, m["dd_pct"] / 60.0)) + 0.3 * min(m["recovery"], 5.0)


# ======================================================================================
# 2. INDICATORS (all causal - value at bar i uses data up to bar i only)
# ======================================================================================
def _sma(x, n):
    return pd.Series(x).rolling(n, min_periods=n).mean().to_numpy()


def _ema(x, n):
    return pd.Series(x).ewm(span=n, adjust=False, min_periods=n).mean().to_numpy()


def _wilder(x, n):
    return pd.Series(x).ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean().to_numpy()


def _std(x, n):
    return pd.Series(x).rolling(n, min_periods=n).std(ddof=0).to_numpy()


def _hh(x, n):
    return pd.Series(x).rolling(n, min_periods=n).max().to_numpy()


def _ll(x, n):
    return pd.Series(x).rolling(n, min_periods=n).min().to_numpy()


def _sh(x, k=1):
    out = np.empty_like(x, dtype=np.float64)
    out[:k] = np.nan
    out[k:] = x[:-k]
    return out


def _shb(x):
    out = np.roll(x, 1)
    out[0] = False
    return out


def _xup(a, b):
    return (a > b) & (_sh(a) <= _sh(b))


def _xdn(a, b):
    return (a < b) & (_sh(a) >= _sh(b))


def _sig(long_m, short_m, inv=0):
    if inv:
        long_m, short_m = short_m, long_m
    s = np.zeros(len(long_m), np.int8)
    s[long_m] = 1
    s[short_m] = -1
    return s


@njit(cache=True)
def _supertrend(h, l, c, atr, mult):
    n = len(c)
    out = np.zeros(n, np.int8)
    direction = 0
    fub_p = np.nan
    flb_p = np.nan
    for i in range(n):
        a = atr[i]
        if np.isnan(a):
            continue
        hl2 = (h[i] + l[i]) * 0.5
        ub = hl2 + mult * a
        lb = hl2 - mult * a
        if np.isnan(fub_p):
            fub = ub
            flb = lb
            direction = 1 if c[i] >= hl2 else -1
        else:
            fub = ub if (ub < fub_p or c[i - 1] > fub_p) else fub_p
            flb = lb if (lb > flb_p or c[i - 1] < flb_p) else flb_p
            if direction == -1 and c[i] > fub_p:
                direction = 1
            elif direction == 1 and c[i] < flb_p:
                direction = -1
        fub_p = fub
        flb_p = flb
        out[i] = direction
    return out


class Ind:
    """Indicator cache over one symbol/timeframe."""

    def __init__(self, df):
        self.o = df["open"].to_numpy(np.float64).copy()
        self.h = df["high"].to_numpy(np.float64).copy()
        self.l = df["low"].to_numpy(np.float64).copy()
        self.c = df["close"].to_numpy(np.float64).copy()
        self.hour = df.index.hour.to_numpy()
        self._m = {}
        pc = _sh(self.c)
        tr = np.maximum(self.h - self.l, np.maximum(np.abs(self.h - pc), np.abs(self.l - pc)))
        tr[0] = self.h[0] - self.l[0]
        self.tr = tr

    def _memo(self, key, fn):
        v = self._m.get(key)
        if v is None:
            if len(self._m) > 1500:
                self._m.clear()
            v = fn()
            self._m[key] = v
        return v

    def sma(self, n): return self._memo(("sma", n), lambda: _sma(self.c, n))
    def ema(self, n): return self._memo(("ema", n), lambda: _ema(self.c, n))
    def std(self, n): return self._memo(("std", n), lambda: _std(self.c, n))
    def hh(self, n): return self._memo(("hh", n), lambda: _hh(self.h, n))
    def ll(self, n): return self._memo(("ll", n), lambda: _ll(self.l, n))
    def atr(self, n): return self._memo(("atr", n), lambda: _wilder(self.tr, n))

    def atr_ratio(self, n):
        return self._memo(("atrr", n), lambda: self.atr(n) / _sma(self.atr(n), 100))

    def rsi(self, n):
        def f():
            d = np.diff(self.c, prepend=self.c[0])
            au = _wilder(np.maximum(d, 0.0), n)
            ad = _wilder(np.maximum(-d, 0.0), n)
            return 100.0 - 100.0 / (1.0 + au / ad)
        return self._memo(("rsi", n), f)

    def stoch(self, n):
        def f():
            hh, ll = _hh(self.h, n), _ll(self.l, n)
            return _sma((self.c - ll) / (hh - ll) * 100.0, 3)
        return self._memo(("stoch", n), f)

    def cci(self, n):
        def f():  # std-based approximation of mean deviation (fast)
            tp = (self.h + self.l + self.c) / 3.0
            return (tp - _sma(tp, n)) / (0.015 * 0.7979 * _std(tp, n))
        return self._memo(("cci", n), f)

    def willr(self, n):
        def f():
            hh, ll = _hh(self.h, n), _ll(self.l, n)
            return (hh - self.c) / (hh - ll) * -100.0
        return self._memo(("willr", n), f)

    def adx(self, n):
        def f():
            up = self.h - _sh(self.h)
            dn = _sh(self.l) - self.l
            pdm = np.where((up > dn) & (up > 0), up, 0.0)
            mdm = np.where((dn > up) & (dn > 0), dn, 0.0)
            a = _wilder(self.tr, n)
            pdi = 100.0 * _wilder(pdm, n) / a
            mdi = 100.0 * _wilder(mdm, n) / a
            dx = 100.0 * np.abs(pdi - mdi) / (pdi + mdi)
            return _wilder(dx, n), pdi, mdi
        return self._memo(("adx", n), f)

    def mom(self, n):  # momentum in ATR units (scale free across instruments)
        return self._memo(("mom", n), lambda: (self.c - _sh(self.c, n)) / self.atr(14))

    def supertrend(self, n, m):
        return self._memo(("st", n, m), lambda: _supertrend(self.h, self.l, self.c, self.atr(n), float(m)))

    # ---- Hilega-Milega (exact port of algolab/hilega_milega.py: SIMPLE-average RSI) ----
    def hilega_milega_rsi(self, n):
        """Simple-average RSI, same convention as hilega_milega.hilega_milega_rsi."""
        def f():
            c = self.c
            d = np.diff(c, prepend=c[0])
            g = pd.Series(np.maximum(d, 0.0)).rolling(n, min_periods=n).mean().to_numpy()
            lo = pd.Series(np.maximum(-d, 0.0)).rolling(n, min_periods=n).mean().to_numpy()
            rs = np.where(lo > 0, g / np.maximum(lo, 1e-12), np.inf)
            return 100.0 - 100.0 / (1.0 + rs)
        return self._memo(("hmrsi", n), f)

    def hilega_milega_line(self, rsi_n, e_n):
        def f(): return _ema(self.hilega_milega_rsi(rsi_n), e_n)
        return self._memo(("hmline", rsi_n, e_n), f)

    def engulf(self):
        def f():
            po, pc = _sh(self.o), _sh(self.c)
            bull = (pc < po) & (self.c > self.o) & (self.o <= pc) & (self.c >= po)
            bear = (pc > po) & (self.c < self.o) & (self.o >= pc) & (self.c <= po)
            return np.where(bull, 1, np.where(bear, -1, 0))
        return self._memo(("engulf",), f)

    def hilega_milega(self, rsi_n, e_n):
        """Hilega-Milega direction: +1 RSI above EMA(RSI), -1 below, 0 unknown."""
        def f():
            r, e = self.hilega_milega_rsi(rsi_n), self.hilega_milega_line(rsi_n, e_n)
            return np.where(r > e, 1, np.where(r < e, -1, 0))
        return self._memo(("hm", rsi_n, e_n), f)


# ======================================================================================
# 3. STRATEGY LIBRARY  (entry families)
# ======================================================================================
def f_ema_cross(I, p):
    a, b = I.ema(p["fast"]), I.ema(p["slow"])
    return _sig(_xup(a, b), _xdn(a, b), p["inv"])


# Engulfing setup, mirrored from the LIVE rule in
# algolab/framework/strategies/engulfing_strategy.py. Keep these equal to the live values:
#   DEFAULT_MIN_BODY_PCT = 0.5, FIB_ENTRY = 0.886, Engulfing.max_wait default = 5.
ENG_MIN_BODY_PCT = 0.5
ENG_FIB = 0.886
ENG_MAX_WAIT = 5


def _engulf_pattern(I, p):
    """+1 / -1 / 0 per bar: live engulfing() shape with the body filter, AND the Hilega-Milega
    direction on that same bar (RSI above EMA(RSI) for BUY, below for SELL). inv flips it."""
    o, h, l, c = I.o, I.h, I.l, I.c
    rng = h - l
    body = np.abs(c - o)
    ratio = np.where(rng > 0, body / np.where(rng > 0, rng, 1.0), 0.0)
    big = (ratio > ENG_MIN_BODY_PCT) & (_sh(ratio) > ENG_MIN_BODY_PCT)   # both candles
    eng = np.where(big, I.engulf(), 0)
    conf = I.hilega_milega(p["rsi_period"], p["ema_period"])
    d = np.where((eng > 0) & (conf > 0), 1, np.where((eng < 0) & (conf < 0), -1, 0))
    return -d if p["inv"] else d


def _fib_fills(h, l, d, max_wait=ENG_MAX_WAIT, fib=ENG_FIB):
    """Entry model of the live Engulfing strategy, bar by bar.

    A pattern at bar j arms a level 88.6% of the way back into its candle (BUY: high - fib*range,
    SELL: low + fib*range). The trade fires on the FIRST later bar k (k-j <= max_wait) whose range
    reaches that level. An earlier touch voids the pattern. If several patterns touch on the same
    bar, the newest one wins (the live code scans newest first).

    Returns (sig, fill): sig[k] = side on the fill bar, fill[k] = the level (NaN elsewhere)."""
    n = len(d)
    rng = h - l
    level = np.where(d > 0, h - fib * rng, np.where(d < 0, l + fib * rng, np.nan))
    sig = np.zeros(n, np.int8)
    fill = np.full(n, np.nan)
    assigned = np.zeros(n, bool)   # fill bar k already has a trade
    done = np.zeros(n, bool)       # pattern j was already touched (or voided)
    for dd in range(1, max_wait + 1):   # dd = k - j, ascending = newest pattern first
        j = np.arange(0, n - dd)
        k = j + dd
        lev = level[j]
        dj = d[j]
        valid = (dj != 0) & ~done[j]
        touch = np.where(dj > 0, l[k] <= lev, h[k] >= lev)   # NaN level -> False
        newly = valid & touch
        done[j[newly]] = True
        take = newly & ~assigned[k]
        kk = k[take]
        sig[kk] = dj[take]
        fill[kk] = lev[take]
        assigned[kk] = True
    return sig, fill


def f_engulfing_ocl(I, p):
    """Engulfing strategy (live engulfing_ocl) with the fib-touch entry. Returns (sig, fill)."""
    d = _engulf_pattern(I, p)
    return _fib_fills(I.h, I.l, d)


def f_macd(I, p):
    m = I.ema(p["fast"]) - I.ema(p["slow"])
    s = _ema(m, p["sig"])
    return _sig(_xup(m, s), _xdn(m, s), p["inv"])


def f_hm_cross(I, p):
    """Hilega-Milega entry: the HM RSI crosses its own EMA. Uses the LIVE HM math (simple-average
    RSI and the seeded EMA from indicators/hm.py), so the signals match the live strategy."""
    r = I._memo(("hm_rsi", p["rsi_n"]), lambda: hm_rsi_series(I.c, p["rsi_n"]))
    line = I._memo(("hm_line", p["rsi_n"], p["ema_n"]), lambda: hm_ema_series(r, p["ema_n"]))
    return _sig(_xup(r, line), _xdn(r, line), p["inv"])


def f_rsi_rev(I, p):
    r = I.rsi(p["n"])
    return _sig(r < p["lo"], r > p["hi"])


def f_boll_rev(I, p):
    m, s = I.sma(p["n"]), I.std(p["n"])
    return _sig(I.c < m - p["k"] * s, I.c > m + p["k"] * s)


def f_boll_break(I, p):
    m, s = I.sma(p["n"]), I.std(p["n"])
    up, lo = m + p["k"] * s, m - p["k"] * s
    return _sig(_xup(I.c, up), _xdn(I.c, lo), p["inv"])


def f_donchian(I, p):
    hi, lo = _sh(I.hh(p["n"])), _sh(I.ll(p["n"]))
    return _sig(I.c > hi, I.c < lo, p["inv"])


def f_stoch(I, p):
    k = I.stoch(p["n"])
    return _sig(k < p["lo"], k > 100 - p["lo"])


def f_cci(I, p):
    x = I.cci(p["n"])
    return _sig(x < -p["lvl"], x > p["lvl"])


def f_willr(I, p):
    w = I.willr(p["n"])
    return _sig(w < -100 + p["lvl"], w > -p["lvl"])


def f_mom(I, p):
    x = I.mom(p["n"])
    return _sig(_xup(x, np.full_like(x, p["thr"])), _xdn(x, np.full_like(x, -p["thr"])), p["inv"])


def f_keltner(I, p):
    mid, a = I.ema(p["n"]), I.atr(p["n"])
    return _sig(_xup(I.c, mid + p["m"] * a), _xdn(I.c, mid - p["m"] * a), p["inv"])


def f_supertrend(I, p):
    d = I.supertrend(p["n"], p["m"]).astype(np.int16)
    pd_ = np.roll(d, 1)
    pd_[0] = 0
    flip = (d != pd_) & (pd_ != 0) & (d != 0)
    return _sig(flip & (d == 1), flip & (d == -1), p["inv"])


def f_adx_di(I, p):
    a, pdi, mdi = I.adx(p["n"])
    ok = a > p["thr"]
    return _sig(_xup(pdi, mdi) & ok, _xup(mdi, pdi) & ok)


def f_ichimoku(I, p):
    t = (I.hh(p["t"]) + I.ll(p["t"])) / 2.0
    k = (I.hh(p["k"]) + I.ll(p["k"])) / 2.0
    return _sig(_xup(t, k), _xdn(t, k), p["inv"])


def f_zscore(I, p):
    z = (I.c - I.sma(p["n"])) / I.std(p["n"])
    return _sig(z < -p["z"], z > p["z"])


def f_consec(I, p):
    d = np.diff(I.c, prepend=I.c[0])
    dn = pd.Series((d < 0).astype(float)).rolling(p["n"]).sum().to_numpy() == p["n"]
    up = pd.Series((d > 0).astype(float)).rolling(p["n"]).sum().to_numpy() == p["n"]
    return _sig(dn, up, p["inv"])


def f_squeeze(I, p):
    m, s, a = I.sma(p["n"]), I.std(p["n"]), I.atr(p["n"])
    sq = (p["k"] * s) < (p["km"] * a)
    rel = _shb(sq) & ~sq
    return _sig(rel & (I.c > m), rel & (I.c < m))


def f_hour_break(I, p):
    at = I.hour == p["hour"]
    hi, lo = _sh(I.hh(p["n"])), _sh(I.ll(p["n"]))
    return _sig(at & (I.c > hi), at & (I.c < lo), p["inv"])


def f_trend_pullback(I, p):
    e, r = I.ema(p["trend"]), I.rsi(p["rn"])
    return _sig((I.c > e) & (r < p["lo"]), (I.c < e) & (r > 100 - p["lo"]))


INV = ("i", 0, 1)
FAMILIES = {
    "engulfing_ocl":  dict(fn=f_engulfing_ocl, space=dict(rsi_period=("i", 5, 21), ema_period=("i", 2, 8), inv=INV)),
    "ema_cross":      dict(fn=f_ema_cross, space=dict(fast=("i", 3, 30), slow=("i", 20, 200), inv=INV)),
    "macd_cross":     dict(fn=f_macd, space=dict(fast=("i", 5, 20), slow=("i", 15, 50), sig=("i", 3, 15), inv=INV)),
    "hm_cross":       dict(fn=f_hm_cross, space=dict(rsi_n=("i", 5, 21), ema_n=("i", 2, 9), inv=INV)),
    "rsi_reversion":  dict(fn=f_rsi_rev, space=dict(n=("i", 2, 21), lo=("i", 10, 35), hi=("i", 65, 90))),
    "boll_reversion": dict(fn=f_boll_rev, space=dict(n=("i", 10, 60), k=("f", 1.5, 3.0))),
    "boll_breakout":  dict(fn=f_boll_break, space=dict(n=("i", 10, 60), k=("f", 1.5, 3.0), inv=INV)),
    "donchian":       dict(fn=f_donchian, space=dict(n=("i", 10, 100), inv=INV)),
    "stochastic":     dict(fn=f_stoch, space=dict(n=("i", 5, 21), lo=("i", 10, 30))),
    "cci_reversion":  dict(fn=f_cci, space=dict(n=("i", 10, 50), lvl=("i", 80, 200))),
    "williams_r":     dict(fn=f_willr, space=dict(n=("i", 7, 30), lvl=("i", 10, 30))),
    "momentum":       dict(fn=f_mom, space=dict(n=("i", 5, 60), thr=("f", 0.5, 5.0), inv=INV)),
    "keltner":        dict(fn=f_keltner, space=dict(n=("i", 10, 50), m=("f", 1.0, 3.0), inv=INV)),
    "supertrend":     dict(fn=f_supertrend, space=dict(n=("i", 7, 21), m=("f", 1.5, 4.0), inv=INV)),
    "adx_di":         dict(fn=f_adx_di, space=dict(n=("i", 7, 30), thr=("i", 15, 35))),
    "ichimoku_tk":    dict(fn=f_ichimoku, space=dict(t=("i", 5, 15), k=("i", 20, 60), inv=INV)),
    "zscore_rev":     dict(fn=f_zscore, space=dict(n=("i", 10, 100), z=("f", 1.0, 3.0))),
    "consecutive":    dict(fn=f_consec, space=dict(n=("i", 2, 7), inv=INV)),
    "squeeze":        dict(fn=f_squeeze, space=dict(n=("i", 15, 40), k=("f", 1.5, 2.5), km=("f", 1.0, 2.0))),
    "hour_breakout":  dict(fn=f_hour_break, space=dict(hour=("i", 0, 23), n=("i", 4, 40), inv=INV)),
    "trend_pullback": dict(fn=f_trend_pullback, space=dict(trend=("i", 50, 200), rn=("i", 2, 5), lo=("i", 10, 40))),
}
FAM_NAMES = list(FAMILIES)


# --------------------------------------------------------------------------------------
# Filters: return (long_allowed, short_allowed) boolean arrays, or None
# --------------------------------------------------------------------------------------
def flt_none(I, p): return None
def flt_trend(I, p):
    e = I.ema(p["n"]); return I.c > e, I.c < e
def flt_adx_min(I, p):
    m = I.adx(p["n"])[0] > p["thr"]; return m, m
def flt_adx_max(I, p):
    m = I.adx(p["n"])[0] < p["thr"]; return m, m
def flt_vol_high(I, p):
    m = I.atr_ratio(p["n"]) > p["ratio"]; return m, m
def flt_vol_low(I, p):
    m = I.atr_ratio(p["n"]) < p["ratio"]; return m, m
def flt_session(I, p):
    m = ((I.hour - p["start"]) % 24) < p["len"]; return m, m


def flt_rsi_align(I, p):
    r = I.rsi(p["n"]); return r > p["mid"], r < p["mid"]


FILTERS = {
    "none":      dict(fn=flt_none, space={}),
    "trend_ema": dict(fn=flt_trend, space=dict(n=("i", 20, 200))),
    "adx_min":   dict(fn=flt_adx_min, space=dict(n=("i", 7, 30), thr=("i", 15, 35))),
    "adx_max":   dict(fn=flt_adx_max, space=dict(n=("i", 7, 30), thr=("i", 15, 30))),
    "vol_high":  dict(fn=flt_vol_high, space=dict(n=("i", 14, 30), ratio=("f", 0.8, 1.6))),
    "vol_low":   dict(fn=flt_vol_low, space=dict(n=("i", 14, 30), ratio=("f", 0.6, 1.2))),
    "session":   dict(fn=flt_session, space=dict(start=("i", 0, 23), len=("i", 4, 12))),
    "rsi_align": dict(fn=flt_rsi_align, space=dict(n=("i", 5, 21), mid=("i", 40, 60))),
}
FLT_NAMES = list(FILTERS)
FLT_P = np.array([0.28, 0.14, 0.11, 0.09, 0.09, 0.07, 0.12, 0.10])
FLT_P = FLT_P / FLT_P.sum()

# Exits are FIXED to what the live bot can execute: a broker-side stop and target (ATR multiples,
# optimized), and no time exit. The hold is a constant cap far beyond typical trade length, so it is
# not searched. Live has no time-based close, so a short hold would make backtest and live disagree.
SLTP_HOLD = 500
EXIT_SPACE = dict(sl=("f", 0.8, 4.0), tp=("f", 0.8, 6.0), hold=("i", SLTP_HOLD, SLTP_HOLD))

# Families whose entry is a resting limit (fib touch). The live bot places market orders only, so these
# cannot be promoted to live yet.
FIB_FAMILIES = {"engulfing_ocl"}


def live_compatible(genome, ltf=None) -> tuple[bool, str]:
    """Can the live bot run this genome as written? Returns (ok, reason). ltf is the execution timeframe
    (the entry's timeframe), checked against the genome's mtf/htf when given."""
    if ("mflt" in genome or "hflt" in genome) and not ("mtf" in genome and "htf" in genome):
        return False, "higher-timeframe filter without mtf and htf"
    if "mtf" in genome or "htf" in genome:
        if not ("mtf" in genome and "htf" in genome):
            return False, "multi-timeframe genome needs both mtf and htf"
        ltf = ltf if ltf is not None else genome.get("ltf")
        try:
            mtf, htf = (TimeFrame(str(genome[k]).upper()).seconds for k in ("mtf", "htf"))
            ltf_s = TimeFrame(str(ltf).upper()).seconds if ltf is not None else None
        except (KeyError, ValueError) as e:
            return False, f"multi-timeframe genome has an unknown timeframe: {e}"
        if not mtf > htf:
            return False, "multi-timeframe genome: mtf must be higher than htf"
        if ltf_s is not None and not htf > ltf_s:
            return False, "multi-timeframe genome: htf must be higher than the execution timeframe"
        if genome.get("mflt", "none") not in TF_ROLE_FILTERS["m"]:
            return False, f"mflt {genome.get('mflt')} is not a higher-timeframe filter"
        if genome.get("hflt", "none") not in TF_ROLE_FILTERS["h"]:
            return False, f"hflt {genome.get('hflt')} is not a higher-timeframe filter"
    if genome.get("fam") in FIB_FAMILIES:
        return False, f"entry family {genome.get('fam')} uses a resting fib limit (live places market orders only)"
    if int(genome.get("hold", -1)) != SLTP_HOLD:
        return False, f"hold {genome.get('hold')} is not the fixed SL/TP cap ({SLTP_HOLD}); live applies only that hold"
    if int(genome.get("dir", 0)) not in (-1, 0, 1):
        return False, "invalid direction"
    return True, "ok"


# ======================================================================================
# 4. GENOME helpers: random / repair / mutate / crossover / nudge
# ======================================================================================
def gkey(g):
    return json.dumps(g, sort_keys=True)


def _rand_val(spec, rng, name=""):
    kind, lo, hi = spec
    if name == "inv":
        return int(rng.random() < 0.25)
    if kind == "i":
        return int(rng.integers(lo, hi + 1))
    return float(round(rng.uniform(lo, hi), 2))


def rand_params(space, rng):
    return {k: _rand_val(v, rng, k) for k, v in space.items()}


def _clip(v, spec):
    kind, lo, hi = spec
    v = min(hi, max(lo, v))
    return int(round(v)) if kind == "i" else float(round(v, 2))


# ---- Phase 7: timeframe genes. Hierarchy (owner rule): MTF > HTF > LTF, MTF is the HIGHEST. ----
TF_ROLE_FILTERS = {   # same filter functions as LTF, minus session (an hour of day means nothing on HTF bars)
    "m": {n: FILTERS[n] for n in ("none", "trend_ema", "adx_min", "adx_max", "vol_high", "vol_low", "rsi_align")},
    "h": {n: FILTERS[n] for n in ("none", "trend_ema", "adx_min", "rsi_align")},
}
TF_KEYS = ("ltf", "mtf", "htf")


# ---- Lean search space (docs/DISCOVERY_MATRIX_PLAN.md section 3). ---------------------------------------
# Limits NEW candidate generation, mutation and breeding only. valid_genome() still accepts every family and
# filter, so genomes already promoted into framework.json keep validating and replaying.
# Lists live in config/autotune.json under "discovery_lean". Exits are not searched beyond EXIT_SPACE, so there
# are no trailing-stop genes to remove.
_LEAN_CFG_FILE = Path(__file__).resolve().parents[2] / "config" / "autotune.json"


def _load_lean_space(path=_LEAN_CFG_FILE):
    block = json.loads(Path(path).read_text(encoding="utf-8")).get("discovery_lean")
    if not isinstance(block, dict):
        raise RuntimeError(f"{path} has no discovery_lean block")
    lists = {k: list(block.get(k) or []) for k in ("families", "filters", "mtf_filters", "htf_filters")}
    # Breeding is OFF unless the config says true. A missing or non-boolean value also means off (fail closed).
    lists["breeding_enabled"] = block.get("breeding_enabled") is True
    known = {"families": FAMILIES, "filters": FILTERS, "mtf_filters": TF_ROLE_FILTERS["m"],
             "htf_filters": TF_ROLE_FILTERS["h"]}
    for k in known:
        names = lists[k]
        bad = [n for n in names if n not in known[k]]
        if not names or bad:
            raise RuntimeError(f"discovery_lean.{k} must be non-empty known names; bad: {bad or 'empty'}")
    return lists


_LEAN = _load_lean_space()
LEAN_FAMILIES = _LEAN["families"]
LEAN_FILTERS = _LEAN["filters"]
LEAN_MTF_FILTERS = _LEAN["mtf_filters"]
LEAN_HTF_FILTERS = _LEAN["htf_filters"]
DISCOVERY_BREEDING_ENABLED = _LEAN["breeding_enabled"]
LEAN_FAM_MASK = np.array([1.0 if f in LEAN_FAMILIES else 0.0 for f in FAM_NAMES])
LEAN_FLT_P = FLT_P * np.array([1.0 if f in LEAN_FILTERS else 0.0 for f in FLT_NAMES])
LEAN_FLT_P = LEAN_FLT_P / LEAN_FLT_P.sum()


def _lean_fam_p(fw):
    """Family draw probabilities restricted to the lean families. `fw` keeps its FAM_NAMES alignment."""
    p = np.asarray(fw, float) * LEAN_FAM_MASK
    if p.sum() <= 0:                                  # no weight on any lean family: fall back to uniform
        p = LEAN_FAM_MASK.copy()
    return p / p.sum()


def tf_seconds(tf):
    return TimeFrame(str(tf).upper()).seconds


def tf_hierarchy_ok(ltf, mtf, htf):
    """MTF > HTF > LTF by bar length. Equal or inverted timeframes are refused."""
    return tf_seconds(mtf) > tf_seconds(htf) > tf_seconds(ltf)


def align_pos(ltf_index, htf_index, htf_seconds):
    """For each LTF bar (by OPEN time): the position of the last HTF bar that had CLOSED at or before that open.
    -1 = no completed HTF bar yet. This is the conservative no-lookahead rule (owner decision A)."""
    htf_close = htf_index + pd.Timedelta(seconds=htf_seconds)
    return np.asarray(htf_close.searchsorted(ltf_index, side="right")) - 1


class AlignedInd:
    """Higher-timeframe indicators mapped onto LTF bars through `pos`. Same method names as Ind, so the existing
    filters run on it unchanged. Each mapped array is memoised. NaN where pos < 0 (no completed bar yet)."""

    def __init__(self, src, pos):
        self._src, self._pos, self._m = src, pos, {}

    def _gather(self, x):
        if isinstance(x, tuple):
            return tuple(self._gather(v) for v in x)
        xx = np.append(np.asarray(x, dtype=np.float64), np.nan)
        return xx[self._pos]                      # pos == -1 picks the appended NaN

    def _memo(self, key, fn):
        v = self._m.get(key)
        if v is None:
            if len(self._m) > 1500:
                self._m.clear()
            v = fn()
            self._m[key] = v
        return v

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        attr = getattr(self._src, name)
        if not callable(attr):
            return self._memo((name,), lambda: self._gather(attr))

        def call(*args):
            return self._memo((name,) + args, lambda: self._gather(attr(*args)))
        return call


class TFSpace:
    """Timeframe space of one LTF run: valid (mtf, htf) pairs drawn from the pool (owner decision B), and which
    symbols have files for all three timeframes of each pair (decision C)."""

    def __init__(self, ltf, pool, avail):
        self.ltf = str(ltf).upper()
        self.avail = {sym: set(tfs) for sym, tfs in avail.items()}
        pool = [str(t).upper() for t in pool]
        cand = [(m, h) for m in pool for h in pool if tf_hierarchy_ok(self.ltf, m, h)]
        self.pairs = [(m, h) for m, h in cand if self.pair_symbols(m, h)]
        self._cand = cand

    def pair_symbols(self, mtf, htf):
        return [sym for sym, tfs in self.avail.items() if {self.ltf, mtf, htf} <= tfs]

    def dropped(self, mtf, htf):
        """Symbols with an LTF file that lack the MTF or HTF file of this pair."""
        return [sym for sym, tfs in self.avail.items() if self.ltf in tfs and not {mtf, htf} <= tfs]

    def report(self):
        lines = []
        for m, h in self._cand:
            miss = self.dropped(m, h)
            if miss:
                lines.append(f"   pair mtf={m} htf={h}: dropped symbols {miss} (missing files)")
            if (m, h) not in self.pairs:
                lines.append(f"   pair mtf={m} htf={h}: no symbol has all three files - not used")
        lines.append(f"   usable (mtf, htf) pairs: {self.pairs or 'none'}")
        return lines


def repair(g):
    _check_symbol(g)
    if any(k in g for k in TF_KEYS):
        _check_tf_genes(g)
    p, f = g["p"], g["fam"]
    if f in ("ema_cross", "macd_cross"):
        p["slow"] = max(p["slow"], p["fast"] + 3)
    elif f == "ichimoku_tk":
        p["k"] = max(p["k"], p["t"] + 3)
    elif f == "engulfing_ocl":
        p["ema_period"] = max(p["ema_period"], 2)
    for k, spec in FAMILIES[f]["space"].items():
        p[k] = _clip(p[k], spec)
    # filters that were re-rolled (e.g. pinned-genome shortcut) get a fresh param dict
    if not isinstance(g.get("fp"), dict) or set(g["fp"]) != set(FILTERS[g["flt"]]["space"]):
        g["fp"] = {}
    for k, spec in FILTERS[g["flt"]]["space"].items():
        if not isinstance(g["fp"].get(k), (int, float)) or g["fp"][k] is None:
            g["fp"][k] = (spec[1] + spec[2]) / 2.0   # midpoint fallback
        g["fp"][k] = _clip(g["fp"][k], spec)
    _repair_tf_filter(g, "m")
    _repair_tf_filter(g, "h")
    for k, spec in EXIT_SPACE.items():
        g[k] = _clip(g[k], spec)
    return g


def _check_tf_genes(g):
    """Fail closed: a multi-timeframe genome needs ltf, mtf and htf, with mtf > htf > ltf."""
    if any(k not in g for k in TF_KEYS):
        raise ValueError(f"multi-timeframe genome needs {TF_KEYS}, has {sorted(k for k in TF_KEYS if k in g)}")
    if not tf_hierarchy_ok(g["ltf"], g["mtf"], g["htf"]):
        raise ValueError(f"timeframe hierarchy violated: need mtf > htf > ltf, got "
                         f"mtf={g['mtf']} htf={g['htf']} ltf={g['ltf']}")


def _repair_tf_filter(g, role):
    name_k, p_k = ("mflt", "mfp") if role == "m" else ("hflt", "hfp")
    if name_k not in g:
        return
    table = TF_ROLE_FILTERS[role]
    if g[name_k] not in table:
        raise ValueError(f"{name_k} {g[name_k]!r} is not an allowed filter for this timeframe")
    space = table[g[name_k]]["space"]
    if not isinstance(g.get(p_k), dict) or set(g[p_k]) != set(space):
        g[p_k] = {}
    for k, spec in space.items():
        if not isinstance(g[p_k].get(k), (int, float)) or g[p_k][k] is None:
            g[p_k][k] = (spec[1] + spec[2]) / 2.0
        g[p_k][k] = _clip(g[p_k][k], spec)


def _draw_symbol(symbols, sw, rng):
    """Draw one symbol from `symbols`. sw = optional weights aligned with symbols (default uniform)."""
    p = None
    if sw is not None:
        w = np.asarray(sw, float)
        p = w / w.sum()
    return str(rng.choice(list(symbols), p=p))


def _check_symbol(g):
    """Fail closed: a genome's symbol, when present, must be a non-empty string."""
    if "symbol" in g and not (isinstance(g["symbol"], str) and g["symbol"]):
        raise ValueError(f"genome symbol must be a non-empty string, got {g['symbol']!r}")


def _subset_weights(all_syms, sw, subset):
    if sw is None or all_syms is None:
        return None
    return [sw[list(all_syms).index(s)] for s in subset]


def _tf_genes(rng, tfs, symbols, sw):
    """A (mtf, htf) pair from the pool, and a symbol that has files for all three timeframes of that pair."""
    mtf, htf = tfs.pairs[int(rng.integers(len(tfs.pairs)))]
    subset = tfs.pair_symbols(mtf, htf)
    sym = _draw_symbol(subset, _subset_weights(symbols, sw, subset), rng)
    return dict(ltf=tfs.ltf, mtf=mtf, htf=htf, symbol=sym)


def _tf_filters(rng):
    mf = str(rng.choice(LEAN_MTF_FILTERS))
    hf = str(rng.choice(LEAN_HTF_FILTERS))
    return dict(mflt=mf, mfp=rand_params(TF_ROLE_FILTERS["m"][mf]["space"], rng),
                hflt=hf, hfp=rand_params(TF_ROLE_FILTERS["h"][hf]["space"], rng))


def random_genome(rng, fw, symbols=None, sw=None, tfs=None):
    fam = str(rng.choice(FAM_NAMES, p=_lean_fam_p(fw)))
    flt = str(rng.choice(FLT_NAMES, p=LEAN_FLT_P))
    g = dict(fam=fam, p=rand_params(FAMILIES[fam]["space"], rng),
             flt=flt, fp=rand_params(FILTERS[flt]["space"], rng),
             sl=_rand_val(EXIT_SPACE["sl"], rng), tp=_rand_val(EXIT_SPACE["tp"], rng),
             hold=_rand_val(EXIT_SPACE["hold"], rng),
             dir=int(rng.choice([0, 1, -1], p=[0.6, 0.2, 0.2])))
    if tfs is not None:
        g.update(_tf_genes(rng, tfs, symbols, sw))
        g.update(_tf_filters(rng))
    elif symbols:
        g["symbol"] = _draw_symbol(symbols, sw, rng)
    return repair(g)


def _pinned_genome(pin, rng, symbols=None, sw=None, tfs=None):
    g = dict(fam=pin, p=rand_params(FAMILIES[pin]["space"], rng),
             flt=str(rng.choice(FLT_NAMES, p=LEAN_FLT_P)), fp=None,
             sl=_rand_val(EXIT_SPACE["sl"], rng), tp=_rand_val(EXIT_SPACE["tp"], rng),
             hold=_rand_val(EXIT_SPACE["hold"], rng),
             dir=int(rng.choice([0, 1, -1], p=[0.6, 0.2, 0.2])))
    if tfs is not None:
        g.update(_tf_genes(rng, tfs, symbols, sw))
        g.update(_tf_filters(rng))
    elif symbols:
        g["symbol"] = _draw_symbol(symbols, sw, rng)
    return repair(g)


def valid_genome(g, symbols=None, tfs=None):
    try:
        ok = (g["fam"] in FAMILIES and g["flt"] in FILTERS and
              set(g["p"]) == set(FAMILIES[g["fam"]]["space"]) and
              set(g["fp"]) == set(FILTERS[g["flt"]]["space"]))
        if any(k in g for k in TF_KEYS) or tfs is not None:
            ok = ok and all(k in g for k in TF_KEYS) and tf_hierarchy_ok(g["ltf"], g["mtf"], g["htf"])
            ok = ok and g.get("mflt") in TF_ROLE_FILTERS["m"] and g.get("hflt") in TF_ROLE_FILTERS["h"]
            ok = ok and set(g.get("mfp") or {}) == set(TF_ROLE_FILTERS["m"][g["mflt"]]["space"])
            ok = ok and set(g.get("hfp") or {}) == set(TF_ROLE_FILTERS["h"][g["hflt"]]["space"])
            if tfs is not None:
                ok = ok and (g["mtf"], g["htf"]) in tfs.pairs and g.get("symbol") in tfs.pair_symbols(g["mtf"], g["htf"])
        if symbols is not None:
            ok = ok and g.get("symbol") in symbols
        elif "symbol" in g:
            ok = ok and isinstance(g["symbol"], str) and bool(g["symbol"])
        return bool(ok)
    except Exception:
        return False


def _perturb(v, spec, rng, scale):
    kind, lo, hi = spec
    span = hi - lo
    if kind == "i":
        if lo == 0 and hi == 1:
            return 1 - int(v)
        step = int(round(rng.normal(0, scale * span)))
        if step == 0:
            step = int(rng.choice([-1, 1]))
        return int(min(hi, max(lo, v + step)))
    return float(round(min(hi, max(lo, v + rng.normal(0, scale * span))), 2))


def numeric_keys(g):
    keys = []
    for k, spec in FAMILIES[g["fam"]]["space"].items():
        keys.append(("p", k, spec))
    for k, spec in FILTERS[g["flt"]]["space"].items():
        keys.append(("fp", k, spec))
    if "mflt" in g:
        for k, spec in TF_ROLE_FILTERS["m"][g["mflt"]]["space"].items():
            keys.append(("mp", k, spec))
    if "hflt" in g:
        for k, spec in TF_ROLE_FILTERS["h"][g["hflt"]]["space"].items():
            keys.append(("hp", k, spec))
    for k, spec in EXIT_SPACE.items():
        keys.append(("x", k, spec))
    return keys


_SEC_KEY = {"p": "p", "fp": "fp", "mp": "mfp", "hp": "hfp"}


def _get(g, sec, k):
    return g[k] if sec == "x" else g[_SEC_KEY[sec]][k]


def _set(g, sec, k, v):
    if sec == "x":
        g[k] = v
    else:
        g[_SEC_KEY[sec]][k] = v


def _mutate_genes(g, rng, rate, fw, pinned_fam=None):
    g = copy.deepcopy(g)
    if pinned_fam is None and rng.random() < rate * 0.15:
        fam = str(rng.choice(FAM_NAMES, p=_lean_fam_p(fw)))
        g["fam"], g["p"] = fam, rand_params(FAMILIES[fam]["space"], rng)
    if rng.random() < rate * 0.15:
        flt = str(rng.choice(FLT_NAMES, p=LEAN_FLT_P))
        g["flt"], g["fp"] = flt, rand_params(FILTERS[flt]["space"], rng)
    for name_k, p_k, table, lean in (("mflt", "mfp", TF_ROLE_FILTERS["m"], LEAN_MTF_FILTERS),
                                     ("hflt", "hfp", TF_ROLE_FILTERS["h"], LEAN_HTF_FILTERS)):
        if name_k in g and rng.random() < rate * 0.15:
            nm = str(rng.choice(lean))
            g[name_k], g[p_k] = nm, rand_params(table[nm]["space"], rng)
    for sec, k, spec in numeric_keys(g):
        if rng.random() < rate:
            _set(g, sec, k, _perturb(_get(g, sec, k), spec, rng, 0.15))
    if rng.random() < rate * 0.1:
        g["dir"] = int(rng.choice([0, 1, -1]))
    return repair(g)


def mutate(g, rng, rate, fw, pinned_fam=None, symbols=None, sw=None, tfs=None):
    """Gene mutation. Single timeframe: symbol re-draw at rate * 0.15 (phase 1). Multi timeframe: move to another
    valid (mtf, htf) pair at rate * 0.15, or keep the pair and move to another symbol with files for it."""
    out = _mutate_genes(g, rng, rate, fw, pinned_fam)
    if tfs is None:
        if symbols and len(symbols) > 1 and "symbol" in out and rng.random() < rate * 0.15:
            out["symbol"] = _draw_symbol(symbols, sw, rng)
    elif "mtf" in out:
        if rng.random() < rate * 0.15:
            out.update(_tf_genes(rng, tfs, symbols, sw))
        elif rng.random() < rate * 0.15:
            subset = tfs.pair_symbols(out["mtf"], out["htf"])
            out["symbol"] = _draw_symbol(subset, _subset_weights(symbols, sw, subset), rng)
    return repair(out)


def _cross_tf(c, a, b, rng):
    """Timeframe genes in crossover. The pair travels with its symbol (the symbol must have files for the pair).
    The MTF and HTF filters are each inherited on their own, like the other filters."""
    if not all("mtf" in x for x in (a, b, c)):
        return
    if (a["mtf"], a["htf"]) != (b["mtf"], b["htf"]) and rng.random() < 0.5:
        c["mtf"], c["htf"], c["symbol"] = b["mtf"], b["htf"], b["symbol"]
    for name_k, p_k in (("mflt", "mfp"), ("hflt", "hfp")):
        if a[name_k] == b[name_k]:
            for k in c[p_k]:
                if rng.random() < 0.5:
                    c[p_k][k] = b[p_k][k]
        elif rng.random() < 0.5:
            c[name_k], c[p_k] = b[name_k], copy.deepcopy(b[p_k])


def _crossover_genes(a, b, rng, pinned_fam=None):
    c = copy.deepcopy(a)
    if pinned_fam is not None:
        if a["flt"] == b["flt"]:
            for k in c["fp"]:
                if rng.random() < 0.5:
                    c["fp"][k] = b["fp"][k]
        elif rng.random() < 0.5:
            c["flt"], c["fp"] = b["flt"], copy.deepcopy(b["fp"])
        for k in ("sl", "tp", "hold", "dir"):
            if rng.random() < 0.5:
                c[k] = b[k]
        _cross_tf(c, a, b, rng)
        return repair(c)
    if a["fam"] == b["fam"]:
        for k in c["p"]:
            if rng.random() < 0.5:
                c["p"][k] = b["p"][k]
    elif rng.random() < 0.5:
        c["fam"], c["p"] = b["fam"], copy.deepcopy(b["p"])
    if a["flt"] == b["flt"]:
        for k in c["fp"]:
            if rng.random() < 0.5:
                c["fp"][k] = b["fp"][k]
    elif rng.random() < 0.5:
        c["flt"], c["fp"] = b["flt"], copy.deepcopy(b["fp"])
    for k in ("sl", "tp", "hold", "dir"):
        if rng.random() < 0.5:
            c[k] = b[k]
    _cross_tf(c, a, b, rng)
    return repair(c)


def crossover(a, b, rng, pinned_fam=None):
    """Gene crossover. Single timeframe: the symbol swaps independently (phase 1). Multi timeframe: the symbol
    travels with its (mtf, htf) pair, and is inherited on its own only when both parents share that pair."""
    c = _crossover_genes(a, b, rng, pinned_fam)
    if "mtf" in c:
        if "mtf" in b and (a["mtf"], a["htf"]) == (b["mtf"], b["htf"]) and rng.random() < 0.5:
            c["symbol"] = b["symbol"]
        return c
    if "symbol" in b and ("symbol" not in a or rng.random() < 0.5):
        c["symbol"] = b["symbol"]
    return c


def nudge(g, rng, mag=0.15):
    """Small random change of every numeric gene - used for robustness testing. Symbol, timeframes and filter
    names are not numeric, so they are never changed (owner decision E)."""
    g = copy.deepcopy(g)
    for sec, k, spec in numeric_keys(g):
        if spec == INV or spec[1] == spec[2]:      # flags and fixed genes are never nudged
            continue
        v = _get(g, sec, k)
        nv = v * (1.0 + rng.uniform(-mag, mag))
        if spec[0] == "i":
            nv = int(round(nv))
            if nv == v and rng.random() < 0.5:
                nv += int(rng.choice([-1, 1]))
        _set(g, sec, k, nv)
    return repair(g)


def describe(g):
    p = ", ".join(f"{k}={v}" for k, v in g["p"].items())
    f = ", ".join(f"{k}={v}" for k, v in g["fp"].items())
    d = {0: "long+short", 1: "long only", -1: "short only"}[g["dir"]]
    tf = ""
    if "mtf" in g:
        tf = (f" | ltf {g['ltf']} htf {g['htf']} mtf {g['mtf']} | mflt {g['mflt']} hflt {g['hflt']}")
    return (f"{g['fam']}({p}) | filter {g['flt']}({f}) | SL {g['sl']}xATR TP {g['tp']}xATR "
            f"hold<={g['hold']} bars | {d}{tf}")


# ======================================================================================
# 5. ENGINE: signal -> backtest -> fitness
# ======================================================================================
@dataclass
class Data:
    symbol: str
    tf: str
    df: pd.DataFrame
    cost: float          # round-trip cost in PRICE units (spread*mult + commission)
    note: str = ""
    window: str = ""
    seal_at: object = None      # first SEALED bar time of this file (None for demo data)

    @property
    def key(self):
        return f"{self.symbol}|{self.tf}"


@dataclass
class SymbolView:
    """One symbol's arrays inside a market: data, indicators, ATR, split ranges and cost. For multi-timeframe runs
    also the higher timeframes: tf -> (Ind on bars that closed by the shared seal, position of the last completed
    higher bar for each LTF bar)."""
    data: Data
    ind: Ind
    atr: np.ndarray
    seg: dict
    cost: float
    index: object = None
    higher: dict = field(default_factory=dict)
    aligned_cache: dict = field(default_factory=dict)

    def aligned(self, tf):
        if tf not in self.aligned_cache:
            ind, pos = self.higher[tf]            # KeyError: this symbol has no usable file for tf
            self.aligned_cache[tf] = AlignedInd(ind, pos)
        return self.aligned_cache[tf]


def _legacy_seg(n):
    """Single-symbol split: 60/20/20 by bar index (unchanged from before the symbol gene)."""
    a_, b_ = int(n * 0.6), int(n * 0.8)
    return dict(train=(0, a_), val=(a_, b_), test=(b_, n), dev=(0, b_), all=(0, n))


def shared_window(datas):
    """Common time window for several symbols of ONE timeframe (plan Phase 2, decision 4).
    End = the EARLIEST per-file seal time, so no bar that any per-file rule seals is ever read.
    Start = the LATEST first bar, so every symbol has data in every split."""
    if any(d.seal_at is None for d in datas):
        raise ValueError("multi-symbol run needs each file's seal time (load with load_csv_datasets)")
    t_end = min(d.seal_at for d in datas)
    t_start = max(d.df.index[0] for d in datas)
    if t_end <= t_start:
        raise ValueError("the symbols share no time window before the sealed data")
    return t_start, t_end


def _aligned_seg(idx, t_start, t_end):
    """TRAIN 60 / VAL 20 / TEST 20 by TIME over the shared window, so every symbol's split covers the same dates.
    Bars before t_start only warm up the indicators; no gate reads them."""
    span = t_end - t_start
    t1, t2 = t_start + span * 0.6, t_start + span * 0.8
    s0, s1, s2, s3 = (int(idx.searchsorted(t, side="left")) for t in (t_start, t1, t2, t_end))
    return dict(train=(s0, s1), val=(s1, s2), test=(s2, s3), dev=(s0, s2), all=(s0, s3))


def _make_view(d, bounds):
    df = d.df if bounds is None else d.df[d.df.index < bounds[1]]
    I = Ind(df)
    if bounds is None:
        seg = _legacy_seg(len(df))
    else:
        seg = _aligned_seg(df.index, bounds[0], bounds[1])
        short = [k for k in ("train", "val", "test") if seg[k][1] - seg[k][0] < 300]
        if short:
            raise ValueError(f"{d.symbol}: split(s) {short} have under 300 bars in the shared window")
    return SymbolView(d, I, I.atr(14), seg, float(d.cost), index=df.index)


def _apply_tf_filters(g, s_, ctx):
    """Apply the genome's MTF and HTF filters to a signal array (returns a new array)."""
    s_ = s_.copy()
    for role, name_k, p_k in (("m", "mflt", "mfp"), ("h", "hflt", "hfp")):
        if name_k not in g:
            continue
        fl = TF_ROLE_FILTERS[role][g[name_k]]["fn"](ctx["mtf" if role == "m" else "htf"], g[p_k])
        if fl is not None:
            lm, sm = fl
            s_[(s_ > 0) & ~lm] = 0
            s_[(s_ < 0) & ~sm] = 0
    return s_


def _sig_fill_with(I, g, ctx=None):
    """(signal, fill) for genome g on indicator cache I. Pure: used by Engine and the live API. Multi-timeframe
    genomes need ctx (Engine.tf_ctx); the live API has none, so it refuses them."""
    out = FAMILIES[g["fam"]]["fn"](I, g["p"])
    s_, fill = out if isinstance(out, tuple) else (out, None)
    s_ = s_.copy()
    if g["dir"] == 1:
        s_[s_ < 0] = 0
    elif g["dir"] == -1:
        s_[s_ > 0] = 0
    fl = FILTERS[g["flt"]]["fn"](I, g["fp"])
    if fl is not None:
        lm, sm = fl
        s_[(s_ > 0) & ~lm] = 0
        s_[(s_ < 0) & ~sm] = 0
    if "mflt" in g or "hflt" in g:
        if ctx is None:
            raise ValueError("multi-timeframe genome needs higher-timeframe data (ctx)")
        s_ = _apply_tf_filters(g, s_, ctx)
    return s_, fill


class Engine:
    """Signal -> backtest -> fitness for ONE timeframe. Holds one view per symbol and routes every genome
    by its own `symbol` gene (plan Phase 2). A single Data behaves exactly as before the symbol gene."""

    def __init__(self, data, args, ltf=None, pool=None):
        datas = list(data) if isinstance(data, (list, tuple)) else [data]
        if not datas:
            raise ValueError("no data")
        if ltf is None:
            if len({d.tf for d in datas}) > 1:
                raise ValueError("one timeframe per Engine (pass ltf= for a multi-timeframe market)")
            base, higher = datas, []
        else:
            ltf = str(ltf).upper()
            base = [d for d in datas if d.tf == ltf]
            higher = [d for d in datas if d.tf != ltf]
            if not base:
                raise ValueError(f"no {ltf} data")
        if len({d.symbol for d in base}) != len(base):
            raise ValueError("the same symbol appears twice in one market")
        if len({(d.symbol, d.tf) for d in higher}) != len(higher):
            raise ValueError("the same symbol and timeframe appear twice in one market")
        self.args = args
        self.risk = args.risk / 100.0
        self.cache, self.seen = {}, {}
        self.reached_holdout = set()          # symbols whose candidates were scored on the hold-out
        self.nudge_passed = []                # symbols of candidates that passed the nudge gate (before hold-out)
        multi = ltf is not None
        bounds = shared_window(datas) if (len(base) > 1 or multi) else None
        self.views = {d.symbol: _make_view(d, bounds) for d in base}
        if multi:
            for h in higher:
                v = self.views.get(h.symbol)
                if v is None:
                    continue                  # no LTF file for this symbol: nothing to align to
                secs = tf_seconds(h.tf)
                hdf = h.df[h.df.index + pd.Timedelta(seconds=secs) <= bounds[1]]   # closed by the shared seal
                if len(hdf) == 0:
                    continue
                v.higher[h.tf] = (Ind(hdf), align_pos(v.index, hdf.index, secs))
            self.tfs = TFSpace(ltf, pool or [], {s: {ltf} | set(v.higher) for s, v in self.views.items()})
        else:
            self.tfs = None
        self.symbols = [d.symbol for d in base]
        self.single = self.symbols[0] if len(base) == 1 else None
        if bounds is None:
            self.data = base[0]
        else:
            tfnote = (f"LTF {ltf} with higher {sorted({d.tf for d in higher}, key=tf_seconds)} | " if multi else "")
            self.data = Data("+".join(self.symbols), ltf or base[0].tf, None, 0.0,
                             note=f"{len(self.symbols)} symbols | {tfnote}shared window "
                                  f"{bounds[0]:%Y-%m-%d}..{bounds[1]:%Y-%m-%d} | SEALED untouched from {bounds[1]:%Y-%m-%d}",
                             window=f"{bounds[0].isoformat()}..{bounds[1].isoformat()}")

    def tf_ctx(self, g):
        """Higher-timeframe context of a genome: {"mtf": AlignedInd, "htf": AlignedInd}, or None for single timeframe."""
        if "mtf" not in g:
            return None
        v = self.view(g)
        try:
            return {"mtf": v.aligned(g["mtf"]), "htf": v.aligned(g["htf"])}
        except KeyError as e:
            raise ValueError(f"symbol {v.data.symbol} has no {e.args[0]} file for this genome") from e

    def tf_mask(self, g, sig):
        """sig with the genome's MTF and HTF filters applied (the random baseline uses this too)."""
        ctx = self.tf_ctx(g)
        return sig if ctx is None else _apply_tf_filters(g, sig, ctx)

    def view(self, g):
        """The view a genome trades on. Fails closed on a missing or unknown symbol."""
        sym = g.get("symbol")
        if sym is None:
            if self.single is None:
                raise ValueError("multi-symbol market: genome has no symbol")
            return self.views[self.single]
        v = self.views.get(sym)
        if v is None:
            raise ValueError(f"symbol {sym!r} is not in this market {self.symbols}")
        return v

    def _only(self):
        if self.single is None:
            raise AttributeError("multi-symbol engine: use view(genome)")
        return self.views[self.single]

    @property
    def ind(self): return self._only().ind

    @property
    def seg(self): return self._only().seg

    @property
    def atr(self): return self._only().atr

    @property
    def cost(self): return self._only().cost

    def sig_fill(self, g):
        """(signal, fill) for a genome. fill is None for families that use next-open entries."""
        return _sig_fill_with(self.view(g).ind, g, self.tf_ctx(g))

    def signal(self, g):
        return self.sig_fill(g)[0]

    def trades(self, g, seg, sig=None, fill=None):
        """Trade R-multiples on one slice of the genome's own symbol. Pass sig (and fill) to score a specific
        signal array, e.g. the random baseline, which has no fill prices and so uses next-open entries."""
        v = self.view(g)
        if sig is None:
            sig, fill = self.sig_fill(g)
        a_, b_ = v.seg[seg]
        I = v.ind
        if fill is None:
            fill = np.full(len(sig), np.nan)
        r, _ = run_bt(I.o[a_:b_], I.h[a_:b_], I.l[a_:b_], I.c[a_:b_], v.atr[a_:b_], sig[a_:b_], fill[a_:b_],
                      float(g["sl"]), float(g["tp"]), int(g["hold"]), v.cost)
        return r

    def fitness(self, g):
        k = gkey(g)
        v = self.cache.get(k)
        if v is None:
            v = fit_from_r(self.trades(g, "train"), self.args.min_train_trades, self.risk)
            self.cache[k], self.seen[k] = v, g
        return v


# ======================================================================================
# 6. BREEDING LOOP  (GA + optimizer + auto-tuner + loop feedback)
# ======================================================================================
def local_opt(eng, g, rounds=2):
    """OPTIMIZER: coordinate hill-climb around a genome (train fitness only)."""
    best, bf = g, eng.fitness(g)
    for _ in range(rounds):
        improved = False
        for sec, k, spec in numeric_keys(best):
            kind, lo, hi = spec
            if spec == INV or lo == hi:          # fixed genes (the hold cap) are never tuned
                continue
            step = max(1, int(round(0.08 * (hi - lo)))) if kind == "i" else 0.08 * (hi - lo)
            for sgn in (1, -1):
                cand = copy.deepcopy(best)
                _set(cand, sec, k, _get(cand, sec, k) + sgn * step)
                cand = repair(cand)
                if gkey(cand) == gkey(best):
                    continue
                f = eng.fitness(cand)
                if f > bf + 1e-9:
                    best, bf, improved = cand, f, True
        if not improved:
            break
    return best


class GeneBankError(Exception):
    """The gene bank exists but cannot be read. The run stops and nothing is overwritten."""


def load_bank(path):
    """Missing file -> empty bank (first run). Unreadable or wrong shape -> GeneBankError. A silent reset would
    lose the learned weights and the next save would overwrite them (plan open item 6: fail closed)."""
    p = Path(path)
    if not p.exists():
        return {"weights": {}, "elite": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise GeneBankError(f"gene bank {p} is unreadable ({e}). Move it aside or repair it. "
                            f"The run will not overwrite it.") from e
    if not isinstance(data, dict):
        raise GeneBankError(f"gene bank {p} is not a JSON object. The run will not overwrite it.")
    data.setdefault("weights", {})
    data.setdefault("elite", {})
    return data


def autotune_cap(root):
    """holdout_end from config/autotune.json window_dates, or None. The autotune sealed tail starts there, so
    discovery must never read at or after it (plan open item 2, decision 4). Fails closed on a bad value."""
    p = Path(root) / "config" / "autotune.json"
    if not p.exists():
        return None
    try:
        wd = (json.loads(p.read_text(encoding="utf-8")) or {}).get("window_dates")
    except (OSError, json.JSONDecodeError) as e:
        raise ValueError(f"config/autotune.json unreadable: {e}") from e
    if not wd:
        return None
    try:
        return pd.Timestamp(wd["holdout_end"])
    except (KeyError, TypeError, ValueError) as e:
        raise ValueError("config/autotune.json window_dates.holdout_end is missing or invalid") from e


# ======================================================================================
# 6a. SYMBOL WEIGHTS (plan Phase 4): the same feedback loop as the family weights, with a floor
# ======================================================================================
SYM_FLOOR = 0.05    # every symbol keeps at least 5 % of the breeding weight


def _floored(p, floor=SYM_FLOOR):
    """Normalise p and lift every entry to at least `floor`. The result sums to 1 exactly, and the
    formula is one step: floor + (1 - n*floor) * p, so no entry can fall below the floor."""
    p = np.asarray(p, float)
    n = len(p)
    if n * floor > 1.0:
        raise ValueError("too many symbols for the symbol weight floor")
    p = np.where(np.isfinite(p) & (p > 0), p, 0.0)
    p = p / p.sum() if p.sum() > 0 else np.full(n, 1.0 / n)
    return floor + (1.0 - n * floor) * p


def _share(names, syms):
    """Share of each symbol among a list of symbol names. None when the list is empty."""
    cnt = np.array([sum(1 for x in names if x == s) for s in syms], float)
    return cnt / cnt.sum() if cnt.sum() > 0 else None


def symbol_prior(bank, syms):
    """Breeding weights for these symbols from the gene bank. A missing, non-numeric, non-finite or
    non-positive value counts as missing and takes the mean of the valid ones (1.0 if none), so an old bank
    with no symbol weights gives uniform weights."""
    stored = bank.get("symbol_weights") or {}
    vals = {}
    for s_ in syms:
        try:
            v = float(stored[s_])
        except (KeyError, TypeError, ValueError):
            continue
        if np.isfinite(v) and v > 0:
            vals[s_] = v
    default = float(np.mean(list(vals.values()))) if vals else 1.0
    return _floored([vals.get(s_, default) for s_ in syms])


def update_symbol_weights(sw, shares, rate=0.2):
    """Same rule as the family loop: 0.8 * old + 0.2 * share, then floored. No shares: unchanged."""
    if shares is None:
        return sw
    return _floored((1.0 - rate) * np.asarray(sw, float) + rate * shares)


def store_symbol_weights(bank, syms, w):
    """Write weights for these symbols only. w must already be floored (see _floored)."""
    bank.setdefault("symbol_weights", {})
    for s_, v in zip(syms, w):
        bank["symbol_weights"][s_] = float(v)


def seed_pool(bank, eng):
    """Elite genomes that may seed this market. Single symbol: the bank's own key, as before.
    Multi-symbol: the market key, plus old SYM|TF elites (migration) with the symbol injected from the key.
    The bank itself is never changed."""
    elite = bank.get("elite") or {}
    pool = list(elite.get(eng.data.key, []))
    if len(eng.symbols) > 1:
        for s_ in eng.symbols:
            for g in elite.get(f"{s_}|{eng.data.tf}", []):
                if isinstance(g, dict) and "symbol" not in g:
                    pool.append(dict(copy.deepcopy(g), symbol=s_))
    return pool


def gate_feedback(bank, eng):
    """Post-gate update from NUDGE-stage survivors only, before the hold-out (plan Phase 4, decision 2).
    Hold-out results never reach this function."""
    syms = eng.symbols
    if len(syms) < 2:
        return
    shares = _share(eng.nudge_passed, syms)
    if shares is None:
        return
    prior = symbol_prior(bank, syms)
    store_symbol_weights(bank, syms, _floored(0.5 * prior + 0.5 * shares))


def breed(eng: Engine, args, rng, bank):
    if not DISCOVERY_BREEDING_ENABLED:
        sys.exit("discovery breeding is off: config/autotune.json discovery_lean.breeding_enabled is false")
    N, key = args.pop, eng.data.key
    pin = getattr(args, "pin", None)
    if pin and pin not in LEAN_FAMILIES:
        sys.exit(f"--pin family '{pin}' is not a lean family (config/autotune.json discovery_lean: {LEAN_FAMILIES})")
    w = np.array([bank.get("weights", {}).get(f, 1.0) for f in FAM_NAMES], float)
    fw = w / w.sum()
    syms = eng.symbols if len(eng.symbols) > 1 else None   # single symbol: no symbol gene (as before)
    tfs = eng.tfs
    sw = symbol_prior(bank, eng.symbols) if syms else None
    prior_sw = sw

    pop, keys = [], set()

    def add(g):
        k = gkey(g)
        if k not in keys:
            keys.add(k)
            pop.append(g)
            return True
        return False

    seeds = [s for s in seed_pool(bank, eng) if valid_genome(s, syms, tfs)]
    if pin:
        seeds = [s for s in seeds if s["fam"] == pin]
    for s in seeds[: int(N * 0.3)]:
        add(repair(s))
    n_seed = len(pop)
    while len(pop) < N:
        add(_pinned_genome(pin, rng, syms, sw, tfs) if pin else random_genome(rng, fw, syms, sw, tfs))
    print(f"   population {N}  (seeded from gene bank: {n_seed}, random: {N - n_seed}" +
          (f", PINNED fam={pin})" if pin else ")"))

    mr, best_hist, stagn = 0.25, -1e9, 0
    for gen in range(1, args.gens + 1):
        t0 = time.time()
        fits = np.array([eng.fitness(g) for g in pop])
        order = np.argsort(-fits)
        pop = [pop[i] for i in order]
        fits = fits[order]

        # ---- LOOP FEEDBACK: reward families that produce winners -------------------
        top = [g for g, f in zip(pop[: max(10, N // 5)], fits[: max(10, N // 5)]) if f > 0]
        if top:
            share = np.array([sum(1 for g in top if g["fam"] == f) for f in FAM_NAMES], float)
            share /= share.sum()
            fw = 0.8 * fw + 0.2 * share
            fw = np.maximum(fw, 0.01)
            fw /= fw.sum()
            if syms:   # same loop for symbols: winners' symbols get more breeding weight
                sw = update_symbol_weights(sw, _share([g["symbol"] for g in top], syms))

        # ---- AUTO-TUNER: adapt mutation rate -------------------------------------------
        if fits[0] > best_hist + 1e-9:
            best_hist, stagn = fits[0], 0
            mr = max(0.12, mr * 0.92)
        else:
            stagn += 1
            if stagn >= 3:
                mr = min(0.60, mr * 1.3)

        promising = int((fits > 1.0).sum())
        print(f"   gen {gen:>2}/{args.gens}  best {fits[0]:6.2f}  top10-avg {fits[:10].mean():6.2f}  "
              f"promising {promising:>4}  evaluated {len(eng.cache):>6}  mut {mr:.2f}  {time.time() - t0:4.1f}s")
        if gen == args.gens:
            break

        # ---- build next generation -----------------------------------------------------
        n_el = max(2, int(0.10 * N))
        n_opt = max(3, int(0.03 * N))
        tuned = [local_opt(eng, g) for g in pop[:n_opt]]
        elites = tuned + pop[n_opt:n_el]
        nxt, keys = [], set()
        for g in elites:
            add_k = gkey(g)
            if add_k not in keys:
                keys.add(add_k)
                nxt.append(g)
        n_imm = int(0.10 * N)
        tries = 0
        while len(nxt) < N - n_imm and tries < N * 20:
            tries += 1
            a = pop[int(rng.integers(0, N, 4).min())]
            b = pop[int(rng.integers(0, N, 4).min())]
            child = crossover(a, b, rng, pinned_fam=pin) if rng.random() < 0.7 else a
            child = mutate(child, rng, mr, fw, pinned_fam=pin, symbols=syms, sw=sw, tfs=tfs)
            if tfs is not None and not valid_genome(child, syms, tfs):
                continue
            k = gkey(child)
            if k in keys:
                continue
            keys.add(k)
            nxt.append(child)
        while len(nxt) < N:
            g = _pinned_genome(pin, rng, syms, sw, tfs) if pin else random_genome(rng, fw, syms, sw, tfs)
            k = gkey(g)
            if k not in keys:
                keys.add(k)
                nxt.append(g)
        pop = nxt

    bank.setdefault("weights", {})
    for f, x in zip(FAM_NAMES, fw):
        bank["weights"][f] = float(0.5 * bank["weights"].get(f, 1.0 / len(FAM_NAMES)) + 0.5 * x)
    if syms:
        store_symbol_weights(bank, syms, _floored(0.5 * prior_sw + 0.5 * sw))

    # finalists = best distinct train genomes (cap per family to keep diversity)
    ranked = sorted(eng.cache.items(), key=lambda kv: -kv[1])
    per_fam, fin = {}, []
    for k, f in ranked:
        if f <= 0.5 or len(fin) >= args.finalists:
            break
        g = eng.seen[k]
        if per_fam.get(g["fam"], 0) >= max(8, args.finalists // 5):
            continue
        per_fam[g["fam"]] = per_fam.get(g["fam"], 0) + 1
        fin.append((f, g))
    return fin


# ======================================================================================
# 7. FILTER GATES  (validation, random baseline, Monte Carlo, nudge, hold-out)
# ======================================================================================
def run_gates(eng: Engine, finalists, args, rng):
    funnel = dict(candidates=len(finalists), val=0, rand=0, mc=0, nudge=0, holdout=0)
    out = []
    risk = eng.risk
    for fit_train, g in finalists:
        v = eng.view(g)
        sig, fill = eng.sig_fill(g)
        mt = metrics(eng.trades(g, "train", sig, fill), risk)
        r_val = eng.trades(g, "val", sig, fill)
        mv = metrics(r_val, risk)

        # GATE 1: validation slice
        if mv["n"] < args.min_val_trades or mv["exp"] <= 0 or mv["pf"] < args.min_pf:
            continue
        funnel["val"] += 1

        # GATE 2: must beat most of 100 random-entry strategies using the SAME exits
        a, b = v.seg["val"]
        freq = float((sig[a:b] != 0).mean())
        rand_exp = []
        for _ in range(100):
            rs = np.zeros(len(sig), np.int8)
            hit = rng.random(len(sig)) < freq
            if g["dir"] == 0:
                rs[hit] = rng.choice(np.array([-1, 1], np.int8), hit.sum())
            else:
                rs[hit] = g["dir"]
            rs = eng.tf_mask(g, rs)
            rr = eng.trades(g, "val", rs)
            rand_exp.append(rr.mean() if len(rr) else -1.0)
        beat = float((np.array(rand_exp) < mv["exp"]).mean())
        if beat < args.min_beat_random:
            continue
        funnel["rand"] += 1

        # GATE 3: Monte-Carlo shuffle of trade order -> 95th percentile drawdown
        r_dev = eng.trades(g, "dev", sig, fill)
        idx = rng.random((1000, len(r_dev))).argsort(axis=1)
        eq = np.cumprod(1.0 + risk * r_dev[idx], axis=1)
        pk = np.maximum.accumulate(np.maximum(eq, 1.0), axis=1)
        dd95 = float(np.percentile((1.0 - eq / pk).max(axis=1) * 100.0, 95))
        if dd95 > args.max_dd:
            continue
        funnel["mc"] += 1

        # GATE 4: nudge parameters - most neighbours must stay profitable
        ok = 0
        for _ in range(20):
            gg = nudge(g, rng)
            rr = eng.trades(gg, "dev")
            mm = metrics(rr, risk)
            if mm["n"] >= args.min_train_trades // 2 and mm["exp"] > 0 and mm["pf"] >= 1.0:
                ok += 1
        nudge_rate = ok / 20.0
        if nudge_rate < args.min_nudge:
            continue
        funnel["nudge"] += 1
        eng.nudge_passed.append(v.data.symbol)

        # GATE 5: final hold-out slice (never used in breeding or earlier gates)
        eng.reached_holdout.add(v.data.symbol)
        mte = metrics(eng.trades(g, "test", sig, fill), risk)
        if mte["n"] < args.min_test_trades or mte["exp"] <= 0 or mte["pf"] < 1.0:
            continue
        funnel["holdout"] += 1

        dev_exp = (mt["n"] * mt["exp"] + mv["n"] * mv["exp"]) / max(1, mt["n"] + mv["n"])
        persist = min(1.0, max(0.0, mte["exp"] / dev_exp)) if dev_exp > 0 else 0.0
        n_all = mt["n"] + mv["n"] + mte["n"]
        score = (30 * persist + 20 * nudge_rate + 15 * beat
                 + 15 * max(0.0, 1 - dd95 / args.max_dd)
                 + 10 * min(1.0, max(0.0, mte["pf"] - 1.0))
                 + 10 * min(1.0, n_all / 200.0))
        out.append(dict(symbol=v.data.symbol, tf=v.data.tf, score=round(float(score), 1),
                        genome=g, desc=describe(g), train=mt, val=mv, test=mte,
                        mc_dd95=round(dd95, 1), nudge=nudge_rate, beat_random=beat, trades=n_all))
    return out, funnel


# ======================================================================================
# 8. REPO INTEGRATION: root, config, CSV loader, ledger, public API
# ======================================================================================
DEFAULT_CFG = dict(
    symbols=["EURUSD", "GBPUSD", "USDJPY", "XAUUSD"],
    timeframes=["M5", "M15", "M30", "H1", "H4", "D1"],
    data_dir="data",
    pop=1000, gens=25, finalists=150, top=10, max_per_family=3,
    risk=1.0, spread_mult=1.8,
    min_train_trades=80, min_val_trades=25, min_test_trades=15,
    min_pf=1.15, min_beat_random=0.90, min_nudge=0.50, max_dd=25.0,
    sealed_frac=0.10, max_holdout_uses=3, max_bars=60000, seed=42,
    # round-trip SPREAD in PRICE units. Replace with your broker's real numbers.
    costs={"EURUSD": 0.00012, "GBPUSD": 0.00015, "USDJPY": 0.012, "AUDUSD": 0.00014,
           "USDCAD": 0.00016, "USDCHF": 0.00016, "NZDUSD": 0.00018, "EURJPY": 0.020,
           "GBPJPY": 0.030, "XAUUSD": 0.30, "XAGUSD": 0.03},
)


def find_root(explicit=None):
    """Repo root = nearest parent holding pyproject.toml + src/algolab."""
    if explicit:
        return Path(explicit).resolve()
    for base in (Path.cwd(), Path(__file__).resolve()):
        for p in [base, *base.parents]:
            if (p / "pyproject.toml").exists() and (p / "src" / "algolab").is_dir():
                return p
    return Path.cwd()


def load_cfg(root):
    cfg = copy.deepcopy(DEFAULT_CFG)
    p = root / "config" / "discovery.json"
    if p.exists():
        try:
            user = json.loads(p.read_text(encoding="utf-8"))
            costs = user.pop("costs", {})
            cfg.update(user)
            cfg["costs"].update(costs)
        except Exception as e:  # fail loudly but do not crash the whole run
            print(f"!! could not read {p}: {e} - using defaults")
    return cfg


def read_csv_flexible(path):
    """Reads OHLC CSVs written by MT5 exports, pandas, or the Windows sync.
    Accepts , ; tab separators, <DATE>/<TIME> headers, epoch seconds/ms, any column case."""
    df = pd.read_csv(path, sep=None, engine="python")
    df.columns = [str(c).strip().strip("<>").lower() for c in df.columns]
    if "date" in df.columns and "time" in df.columns:
        ts = pd.to_datetime(df["date"].astype(str) + " " + df["time"].astype(str))
    else:
        col = next((c for c in ("time", "timestamp", "datetime", "date", "dt", "open_time", "open time")
                    if c in df.columns), df.columns[0])
        s = df[col]
        if pd.api.types.is_numeric_dtype(s):
            ts = pd.to_datetime(s, unit="ms" if float(s.median()) > 1e11 else "s")
        else:
            ts = pd.to_datetime(s)
    for need in ("open", "high", "low", "close"):
        if need not in df.columns:
            raise ValueError(f"{path}: missing column '{need}' (found {list(df.columns)})")
    out = pd.DataFrame({k: pd.to_numeric(df[k], errors="coerce") for k in ("open", "high", "low", "close")})
    out.index = pd.DatetimeIndex(ts)
    if out.index.tz is not None:
        out.index = out.index.tz_convert(None)
    out = out.dropna().sort_index()
    out = out[~out.index.duplicated(keep="last")]
    return out


def cost_for(symbol, df, cfg):
    c = cfg["costs"].get(symbol)
    if isinstance(c, dict):
        spread = float(c.get("spread", 0.0)) * cfg["spread_mult"] + float(c.get("commission", 0.0))
        return spread, "config"
    if c is not None:
        return float(c) * cfg["spread_mult"], "config"
    h, l, cl = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    tr = np.maximum(h - l, np.abs(h - np.roll(cl, 1)))[1:]
    guess = 0.06 * float(np.median(tr)) * cfg["spread_mult"]
    return guess, "GUESS (set costs." + symbol + " in config/discovery.json)"


def load_csv_datasets(args, cfg, root):
    out = []
    for sym in args.symbols:
        for tf in args.timeframes:
            p = root / cfg["data_dir"] / f"{sym}_{tf}.csv"
            if not p.exists():
                print(f"-- {p.name} not found in {p.parent} - skipped")
                continue
            try:
                df = read_csv_flexible(p)
            except Exception as e:
                print(f"!! {p.name}: {e} - skipped")
                continue
            if len(df) > cfg["max_bars"]:
                df = df.iloc[-cfg["max_bars"]:]
            cut = int(len(df) * (1.0 - cfg["sealed_frac"]))
            work, sealed = df.iloc[:cut], df.iloc[cut:]
            seal_time = sealed.index[0] if len(sealed) else None
            cap = autotune_cap(root)
            if cap is not None:
                seal_time = cap if seal_time is None else min(seal_time, cap)
                work = work[work.index < seal_time]
            need = 3000 if tf_seconds(tf) <= 3600 else 300     # higher frames only need indicator history
            if len(work) < need:
                print(f"!! {p.name}: only {len(work)} usable bars after sealing - skipped (need >= {need})")
                continue
            cost, src = cost_for(sym, work, cfg)
            d = Data(sym, tf, work, cost,
                     note=f"{len(work)} bars {work.index[0]:%Y-%m-%d}..{work.index[-1]:%Y-%m-%d} | "
                          f"SEALED {len(sealed)} bars from {sealed.index[0]:%Y-%m-%d} untouched | "
                          f"cost/trade {cost:.5g} [{src}]")
            d.window = f"{work.index[0].isoformat()}..{work.index[-1].isoformat()}"
            d.seal_at = seal_time
            out.append(d)
    return out


def synth(n=30000, seed=1):
    """Synthetic demo series with weak regime-switching autocorrelation (NOT real market)."""
    rng = np.random.default_rng(seed)
    vol = 0.0006 * (1 + 0.5 * np.sin(np.arange(n) / 800.0))
    r = np.zeros(n)
    phi = 0.0
    for i in range(1, n):
        if i % 2500 == 0:
            phi = float(rng.choice([-0.12, 0.0, 0.12]))
        r[i] = phi * r[i - 1] + rng.normal(0, vol[i])
    c = 1.10 * np.exp(np.cumsum(r))
    o = np.roll(c, 1)
    o[0] = c[0]
    h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.0002, n)))
    l = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.0002, n)))
    idx = pd.date_range("2021-01-01", periods=n, freq="h")
    return pd.DataFrame(dict(open=o, high=h, low=l, close=c), index=idx)


def load_demo(args, cfg):
    d = Data("DEMO", "H1", synth(20000, args.seed), cost=0.00012 * cfg["spread_mult"],
             note="synthetic data - pipeline test only, results are meaningless")
    d.window = "demo"
    return [d]


def write_atomic(path, text):
    """Write text to a temp file next to path, then replace. A crash never leaves a half-written file, and an
    error before the replace keeps the old file (plan Phase 5)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def ledger_path(root):
    return root / "state" / "discovery_ledger.json"


def ledger_load(root):
    try:
        return json.loads(ledger_path(root).read_text(encoding="utf-8"))
    except Exception:
        return {}


def ledger_save(root, led):
    p = ledger_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    write_atomic(p, json.dumps(led, indent=1))


def holdout_key(sym, tf, window):
    return f"{sym}|{tf}|{window}"


def holdout_spent(led, eng, max_uses):
    """Symbols of this market whose hold-out is already used up on this window (plan Phase 3).
    Fail closed: if any symbol is spent, the whole market is refused."""
    return [s for s in eng.symbols
            if int(led.get(holdout_key(s, eng.data.tf, eng.data.window), {}).get("uses", 0)) >= max_uses]


def holdout_record(led, eng, stamp):
    """Count one hold-out look for every symbol whose candidates reached the hold-out slice."""
    for s in sorted(eng.reached_holdout):
        k = holdout_key(s, eng.data.tf, eng.data.window)
        led[k] = dict(uses=int(led.get(k, {}).get("uses", 0)) + 1, last=stamp)


def sig_and_fill_for_genome(df, genome):
    """PUBLIC API for live use. df = recent CLOSED-bar OHLC (DatetimeIndex), >= ~300 bars.
    Returns (sig, fill):
      sig  - int8 array (+1 buy / -1 sell / 0 none) for each bar.
      fill - float array: the entry price for a bar whose sig is set, or NaN.
             For fib-entry families (engulfing_ocl) the trade is a resting limit at fill[k], filled on
             bar k. For other families the entry is the NEXT bar's open, and fill is NaN.
    Only the last closed bar matters for live decisions: check sig[-1] and fill[-1]."""
    class _S:  # minimal stand-in so we reuse Engine.sig_fill without a full Engine
        pass
    s = _S()
    s.ind = Ind(df)
    sig, fill = _sig_fill_with(s.ind, genome)
    if fill is None:
        fill = np.full(len(sig), np.nan)
    return sig, fill


def higher_tf_ctx(genome, ltf_closed, higher_closed):
    """Higher-timeframe context for LIVE closed bars, built exactly as Engine builds it for the backtest:
    align_pos maps each LTF bar to the last HIGHER bar that had closed at or before that bar's open, so the
    filters never see a forming or future bar. Fails closed (raises) when a needed higher-timeframe bar is
    missing or stale. higher_closed maps timeframe name -> closed bars only (the caller drops forming bars)."""
    if len(ltf_closed) == 0:
        raise ValueError("no closed LTF bars")
    t_open = ltf_closed.index[-1]
    ctx = {}
    for role in ("mtf", "htf"):
        tf = genome.get(role)
        if tf is None:
            continue
        hdf = higher_closed.get(tf)
        if hdf is None or len(hdf) == 0:
            raise ValueError(f"no closed {role} {tf} bars (fail closed)")
        secs = tf_seconds(tf)
        pos = align_pos(ltf_closed.index, hdf.index, secs)
        last = int(pos[-1])
        if last < 0:
            raise ValueError(f"no completed {role} {tf} bar before {t_open} (fail closed)")
        # Stale check, calendar-aware: if the next higher bar has finished before t_open AND the LTF market
        # traded inside it, that bar must be in the feed. Weekends and holidays have no LTF bars, so they pass.
        nxt_start = hdf.index[last] + pd.Timedelta(seconds=secs)
        nxt_end = nxt_start + pd.Timedelta(seconds=secs)
        if nxt_end <= t_open and ((ltf_closed.index >= nxt_start) & (ltf_closed.index < nxt_end)).any():
            raise ValueError(f"stale {role} {tf}: the bar opening {nxt_start} is missing (fail closed)")
        ctx[role] = AlignedInd(Ind(hdf), pos)
    return ctx


def sig_and_fill_for_genome_mtf(ltf_closed, genome, higher_closed):
    """LIVE API for multi-timeframe genomes: same signal as the backtest on the same bars. ltf_closed is the
    closed LTF frame; higher_closed maps each mtf/htf name to its closed frame. Returns (sig, fill) like
    sig_and_fill_for_genome. Raises ValueError when a higher-timeframe bar is missing or stale."""
    ctx = higher_tf_ctx(genome, ltf_closed, higher_closed)
    sig, fill = _sig_fill_with(Ind(ltf_closed), genome, ctx)
    if fill is None:
        fill = np.full(len(sig), np.nan)
    return sig, fill


def signal_for_genome(df, genome):
    """Signal array only (see sig_and_fill_for_genome for the fill prices)."""
    return sig_and_fill_for_genome(df, genome)[0]


# ======================================================================================
# 9. MAIN
# ======================================================================================
def _py(o):
    if isinstance(o, np.integer): return int(o)
    if isinstance(o, np.floating): return float(o)
    return str(o)


def parse(argv=None, cfg=None):
    cfg = cfg or DEFAULT_CFG
    ap = argparse.ArgumentParser(prog="algolab discover",
                                 description="Breed, test and rank candidate strategies (report only).")
    ap.add_argument("--root", help="repo root (auto-detected)")
    ap.add_argument("--symbols", default=",".join(cfg["symbols"]))
    ap.add_argument("--timeframes", default=",".join(cfg["timeframes"]), help="M5,M15,H4 ... must exist in data/")
    ap.add_argument("--pop", type=int, default=cfg["pop"])
    ap.add_argument("--gens", type=int, default=cfg["gens"])
    ap.add_argument("--finalists", type=int, default=cfg["finalists"])
    ap.add_argument("--top", type=int, default=cfg["top"])
    ap.add_argument("--max-per-family", type=int, default=cfg["max_per_family"])
    ap.add_argument("--risk", type=float, default=cfg["risk"], help="%% risk per trade for DD/return stats")
    ap.add_argument("--min-train-trades", type=int, default=cfg["min_train_trades"])
    ap.add_argument("--min-val-trades", type=int, default=cfg["min_val_trades"])
    ap.add_argument("--min-test-trades", type=int, default=cfg["min_test_trades"])
    ap.add_argument("--min-pf", type=float, default=cfg["min_pf"])
    ap.add_argument("--min-beat-random", type=float, default=cfg["min_beat_random"])
    ap.add_argument("--min-nudge", type=float, default=cfg["min_nudge"])
    ap.add_argument("--max-dd", type=float, default=cfg["max_dd"])
    ap.add_argument("--seed", type=int, default=cfg["seed"])
    ap.add_argument("--force", action="store_true", help="ignore the hold-out use limit (NOT recommended)")
    ap.add_argument("--pin", default=None,
                    help="pin the entry family (e.g. engulfing_ocl) - the GA then only evolves the filter, "
                         "exits and direction; filter weights stay fixed and every genome uses the pin")
    ap.add_argument("--demo", action="store_true", help="synthetic data, no CSV needed")
    a = ap.parse_args(argv)
    a.symbols = [s.strip() for s in str(a.symbols).split(",") if s.strip()]
    a.timeframes = [t.strip().upper() for t in str(a.timeframes).split(",") if t.strip()]
    return a


def main(argv=None):
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--root")
    known, _ = pre.parse_known_args(argv)
    root = find_root(known.root)
    cfg = load_cfg(root)
    args = parse(argv, cfg)
    rng = np.random.default_rng(args.seed)
    print("=" * 100)
    print(f" ALGO-LAB DISCOVERY | root {root} | numba: {'ON' if HAVE_NUMBA else 'OFF (pip install numba = 10-20x faster)'}"
          f" | families {len(FAMILIES)} | filters {len(FILTERS)}"
          + (f" | PINNED: {args.pin}" if getattr(args, 'pin', None) else ""))
    print(" REPORT ONLY - never changes config/strategy.json or framework.json. Sealed final "
          f"{int(cfg['sealed_frac'] * 100)}% is never read.")
    print("=" * 100)

    datasets = load_demo(args, cfg) if args.demo else load_csv_datasets(args, cfg, root)
    if not datasets:
        sys.exit(f"No data found. Put CSVs in {root / cfg['data_dir']} as SYMBOL_TF.csv "
                 f"(e.g. EURUSD_M15.csv) or use scripts/export_history.py, or try --demo.")

    state_dir = root / "state"
    state_dir.mkdir(parents=True, exist_ok=True)
    bank_path = state_dir / "discovery_gene_bank.json"
    try:
        bank = load_bank(bank_path)
    except GeneBankError as e:
        sys.exit(f"STOP: {e}")
    led = ledger_load(root)
    results, skipped, funnels = [], [], []

    pool = list(args.timeframes)
    for tf in sorted(set(pool), key=tf_seconds):          # one run per execution timeframe (LTF)
        group = [d for d in datasets if d.tf == tf]
        if not group:
            continue
        above = [t for t in sorted(set(pool), key=tf_seconds) if tf_seconds(t) > tf_seconds(tf)]
        if len(above) < 2:
            print(f"\n>>> {tf}: skipped - needs two timeframes above it in the pool (have {above})")
            skipped.append(tf)
            continue
        try:
            eng = Engine(group + [d for d in datasets if d.tf in above], args, ltf=tf, pool=pool)
        except ValueError as e:
            print(f"\n>>> {tf}: refused - {e}")
            skipped.append(tf)
            continue
        if not eng.tfs.pairs:
            print(f"\n>>> {tf}: skipped - no (mtf, htf) pair has files for any symbol")
            print("\n".join(eng.tfs.report()))
            skipped.append(tf)
            continue
        print("\n".join(eng.tfs.report()))
        d = eng.data
        print(f"\n>>> {d.key}   {d.note}")
        if len(group) > 1:
            print(f"   one search for {tf}: the symbol is a gene across {eng.symbols}")
        spent = holdout_spent(led, eng, cfg["max_holdout_uses"])
        if not args.demo and spent and not args.force:
            print(f"   !! hold-out already used up for {spent} on this exact window (limit "
                  f"{cfg['max_holdout_uses']}). Refusing - more looks = overfitting the hold-out.\n"
                  f"      Add fresh bars to the CSV, or run `algolab sealed` on your best candidate.")
            skipped.append(d.key)
            continue
        t0 = time.time()
        fin = breed(eng, args, rng, bank)
        res, fn = run_gates(eng, fin, args, rng)
        print(f"   FUNNEL: finalists {fn['candidates']} -> validation {fn['val']} -> beat-random {fn['rand']} "
              f"-> monte-carlo {fn['mc']} -> nudge {fn['nudge']} -> hold-out {fn['holdout']}   "
              f"({time.time() - t0:.0f}s)")
        gate_feedback(bank, eng)
        if not args.demo and eng.reached_holdout:   # this run really looked at the hold-out
            holdout_record(led, eng, datetime.now(timezone.utc).isoformat())
            ledger_save(root, led)
        results += res
        funnels.append(dict(dataset=d.key, **{k: int(v) for k, v in fn.items()}))
        elite = sorted(res, key=lambda x: -x["score"])[:30]
        bank.setdefault("elite", {})[d.key] = [x["genome"] for x in elite] or [g for _, g in fin[:20]]
        write_atomic(bank_path, json.dumps(bank, indent=1, default=_py))

    results.sort(key=lambda x: -x["score"])
    final, per = [], {}
    for r in results:
        f = r["genome"]["fam"]
        if per.get(f, 0) >= args.max_per_family:
            continue
        per[f] = per.get(f, 0) + 1
        final.append(r)
        if len(final) >= args.top:
            break

    print("\n" + "=" * 100)
    print(f" FINAL TOP {len(final)}  (all gates passed, robustness score 0-100)")
    print("=" * 100)
    if not final:
        print(" No candidate survived all gates. That is a valid, honest result: no robust edge found in")
        print(" this data. Do not loosen the gates to force a result. Try more history, another timeframe,")
        print(" or more generations.")
    else:
        print(f"{'#':>2} {'Symbol':<8}{'TF':<4}{'Family':<15}{'Score':>6}{'Trades':>7}{'PF(hold)':>9}"
              f"{'ExpR':>6}{'Win%':>5}{'Ret%':>6}{'MCdd95':>8}{'Nudge':>6}")
        for i, r in enumerate(final, 1):
            t = r["test"]
            print(f"{i:>2} {r['symbol']:<8}{r['tf']:<4}{r['genome']['fam']:<15}{r['score']:>6.1f}{r['trades']:>7}"
                  f"{t['pf']:>9.2f}{t['exp']:>6.2f}{t['wr']:>5.0f}{t['ret_pct']:>6.1f}"
                  f"{r['mc_dd95']:>7.1f}%{r['nudge'] * 100:>5.0f}%")
        print()
        for i, r in enumerate(final, 1):
            print(f" {i:>2}. {r['symbol']} {r['tf']}  {r['desc']}")
            print(f"     train PF {r['train']['pf']:.2f} | val PF {r['val']['pf']:.2f} | hold-out PF "
                  f"{r['test']['pf']:.2f} ({r['test']['n']} trades) | beat-random {r['beat_random'] * 100:.0f}%")

    rep_dir = root / "reports"
    rep_dir.mkdir(parents=True, exist_ok=True)
    report = dict(generated_at=datetime.now(timezone.utc).isoformat(), applied=False,
                  note="REPORT ONLY. Review, then forward-test on demo. Sealed final data untouched.",
                  settings={k: v for k, v in vars(args).items() if k != "root"},
                  skipped_datasets=skipped, funnel=funnels, candidates=final)
    jp = rep_dir / "discovery.json"
    write_atomic(jp, json.dumps(report, indent=1, default=_py))
    if final:
        rows = [dict(rank=i, symbol=r["symbol"], tf=r["tf"], family=r["genome"]["fam"], score=r["score"],
                     trades=r["trades"], pf_holdout=round(r["test"]["pf"], 2), exp_r=round(r["test"]["exp"], 3),
                     win_pct=round(r["test"]["wr"], 1), mc_dd95=r["mc_dd95"], nudge=r["nudge"],
                     rule=r["desc"]) for i, r in enumerate(final, 1)]
        _csv_tmp = rep_dir / "discovery_top.csv.tmp"
        pd.DataFrame(rows).to_csv(_csv_tmp, index=False)
        os.replace(_csv_tmp, rep_dir / "discovery_top.csv")
    print(f"\nSaved: {jp}\n       {bank_path}  (gene bank seeds the next run)\n       {ledger_path(root)}")
    print("\nNEXT: review the report -> forward-test top picks on DEMO 4-8 weeks -> only then promote one by hand.")
    print("Compare each candidate against your live rule on the same window before replacing anything.")
    return final


if __name__ == "__main__":
    main()
