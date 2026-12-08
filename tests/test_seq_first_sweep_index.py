"""first_sweep_after uses one searchsorted on the time index instead of a pandas lookup per candidate bar (the
replay was spending most of its time there). It must return exactly what the original loop returned."""
import numpy as np
import pandas as pd
import pytest

from algolab.framework.strategies.seq import cycle as C
from algolab.framework.strategies.seq import patterns as P


def _reference(htf: pd.DataFrame, touch_time):
    """The original loop, unchanged except that it is written against the same helpers."""
    low = htf["low"].to_numpy(dtype=float)
    best = None
    for i in range(1, len(htf) - 1):
        if htf.index[i] >= touch_time:
            break
        got = P.swing_pattern(htf, i)
        if got is None:
            continue
        j, level = got
        for k in range(max(i + 1, j + 1), len(htf)):
            if htf.index[k] >= touch_time and low[k] < level:
                best = (i, k)
                break
    return best


def _frame(seed: int, n: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 1.1 + np.cumsum(rng.normal(0, 0.001, n))
    open_ = np.r_[close[0], close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, 0.0008, n)
    low = np.minimum(open_, close) - rng.uniform(0, 0.0008, n)
    idx = pd.date_range("2026-01-05 00:00", periods=n, freq="5min")
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close}, index=idx)


@pytest.mark.parametrize("seed", range(12))
def test_first_sweep_matches_the_original_loop(seed):
    htf = _frame(seed, 120)
    rng = np.random.default_rng(100 + seed)
    for pos in rng.integers(0, len(htf), size=8):
        touch = htf.index[pos] + pd.Timedelta(seconds=int(rng.integers(0, 300)))
        assert C.first_sweep_after(htf, touch) == _reference(htf, touch)
