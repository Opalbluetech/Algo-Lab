"""Item 7: one candle fetch per (symbol, timeframe) per cycle, and a memoised HM direction. The cache must never
serve data from an earlier cycle, and a shorter request must return the newest bars of the longer frame."""
import asyncio

import numpy as np
import pandas as pd

from algolab.framework.strategies.indicators.hm import hm_direction, hm_direction_cached
from algolab.framework.symbol import CandleCache, ForexSymbol


class CountingAdapter:
    def __init__(self, bars=400):
        self.calls = []
        idx = pd.date_range("2026-01-01", periods=bars, freq="5min")
        close = 1.0 + 0.001 * np.sin(np.arange(bars) / 7.0)
        self.df = pd.DataFrame({"open": close, "high": close + 0.0005, "low": close - 0.0005,
                                "close": close}, index=idx)

    async def candles(self, symbol, timeframe, count):
        self.calls.append((symbol, timeframe, count))
        return self.df.iloc[-count:].copy()


def run(coro):
    return asyncio.run(coro)


def test_shorter_request_is_served_from_the_longer_cached_frame():
    ad = CountingAdapter()
    cache = CandleCache()
    sym = ForexSymbol("GBPUSD")
    big = run(cache.get(ad, sym, "M1", 300))
    small = run(cache.get(ad, sym, "M1", 60))
    assert len(ad.calls) == 1
    assert len(big) == 300 and len(small) == 60
    assert small.index[-1] == big.index[-1]
    assert (small["close"].to_numpy() == big["close"].to_numpy()[-60:]).all()


def test_a_longer_request_fetches_again_and_replaces_the_cache():
    ad = CountingAdapter()
    cache = CandleCache()
    sym = ForexSymbol("GBPUSD")
    run(cache.get(ad, sym, "M1", 60))
    run(cache.get(ad, sym, "M1", 300))
    run(cache.get(ad, sym, "M1", 100))
    assert [c[2] for c in ad.calls] == [60, 300]


def test_symbol_and_timeframe_are_separate_keys():
    ad = CountingAdapter()
    cache = CandleCache()
    run(cache.get(ad, ForexSymbol("GBPUSD"), "M1", 300))
    run(cache.get(ad, ForexSymbol("EURUSD"), "M1", 300))
    run(cache.get(ad, ForexSymbol("GBPUSD"), "M5", 300))
    assert len(ad.calls) == 3


def test_a_new_cache_is_a_new_cycle_and_refetches():
    ad = CountingAdapter()
    sym = ForexSymbol("GBPUSD")
    run(CandleCache().get(ad, sym, "M1", 300))
    run(CandleCache().get(ad, sym, "M1", 300))
    assert len(ad.calls) == 2


def test_returned_frame_is_a_copy_the_caller_can_mutate():
    ad = CountingAdapter()
    cache = CandleCache()
    sym = ForexSymbol("GBPUSD")
    first = run(cache.get(ad, sym, "M1", 300))
    first.iloc[:, :] = 0.0
    again = run(cache.get(ad, sym, "M1", 300))
    assert again["close"].iloc[-1] != 0.0


def test_hm_memo_matches_hm_direction_and_is_read_only():
    closes = 1.0 + 0.001 * np.sin(np.arange(300) / 5.0)
    want = hm_direction(closes, 9, 3)
    got = hm_direction_cached(closes, 9, 3)
    assert (got == want).all()
    assert not got.flags.writeable
    assert hm_direction_cached(closes.copy(), 9, 3) is got     # same content: memo hit
