"""The seq strategies' ATR map is built incrementally (SeqStrategy._atr_map). It must give the same ATR per bar
as computing the whole series from scratch, both while history grows (replay) and for a sliding window (live
candles returns only the last `count` bars)."""
import math

import numpy as np
import pandas as pd

from algolab.backtest.engine import atr
from algolab.framework.strategies import registry
from algolab.framework.symbol import ForexSymbol

PERIOD = 14


def _ltf(n: int, seed: int = 3) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 1.1 + np.cumsum(rng.normal(0, 0.0005, n))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, 0.0004, n)
    low = np.minimum(open_, close) - rng.uniform(0, 0.0004, n)
    idx = pd.date_range("2026-01-05 00:00", periods=n, freq="1min")
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close}, index=idx)


def _strategy():
    return registry.load("seq_ocl")(ForexSymbol("EURUSD"), htf="M5", mtf="M15", ltf="M1", atr_period=PERIOD)


def _close(a: float, b: float) -> bool:
    return math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-15)


def test_growing_history_matches_full_series_at_every_step():
    ltf = _ltf(900)
    full = atr(ltf, PERIOD).dropna()
    strat = _strategy()
    # Uneven steps, including single-bar steps, like the replay grows one bar at a time.
    for length in [5, 6, 7, 20, 21, 22, 60, 61, 300, 301, 302, 650, 900]:
        got = strat._atr_map(ltf.iloc[:length])
        want = full[full.index <= ltf.index[length - 1]]
        assert set(got) == set(want.index), f"bars differ at length {length}"
        for t, v in want.items():
            assert _close(got[t], float(v)), f"ATR differs at {t} (length {length})"


def test_sliding_window_matches_recomputing_on_the_window():
    ltf = _ltf(900, seed=11)
    full = atr(ltf, PERIOD).dropna()
    strat = _strategy()
    for start in [0, 40, 41, 200, 333, 500]:
        window = ltf.iloc[start:start + 250]
        got = strat._atr_map(window)
        # What the original code computed: ATR over this window alone.
        own = atr(window, PERIOD).dropna()
        for t, v in own.items():
            assert t in got, f"window {start}: bar {t} missing"
            assert _close(got[t], float(v)), f"window {start}: ATR differs at {t}"
        # Cached extras from earlier windows are full-history values, which are the same numbers.
        for t in got:
            if t in full.index:
                assert _close(got[t], float(full[t])), f"window {start}: cached {t} differs"


def test_empty_frame_returns_the_cache_unchanged():
    ltf = _ltf(100)
    strat = _strategy()
    strat._atr_map(ltf)
    before = dict(strat.atr_cache.by_time)
    assert strat._atr_map(ltf.iloc[:0]) == before


def test_runner_shares_the_atr_cache_within_one_adapter_only():
    from algolab.live.framework_runner import _atr_cache

    class Adapter:
        pass

    ad, other = Adapter(), Adapter()
    first = _atr_cache(ad, "EURUSD", "M1", PERIOD)
    assert _atr_cache(ad, "EURUSD", "M1", PERIOD) is first          # rebuilt strategies see the same cache
    assert _atr_cache(other, "EURUSD", "M1", PERIOD) is not first   # another run starts empty
    assert _atr_cache(ad, "USDJPY", "M1", PERIOD) is not first      # per symbol
    assert _atr_cache(ad, "EURUSD", "M5", PERIOD) is not first      # per LTF
