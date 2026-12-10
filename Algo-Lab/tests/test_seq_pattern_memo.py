"""A12 step 1: the closed-bar pattern memo must give exactly the raw scan's answers. The memo is keyed by the
content of the bars a check reads, so a frame that grows bar by bar (the replay) must match the raw scan at every
step, and two frames with the same bars must share one entry."""
import numpy as np
import pandas as pd
import pytest

from algolab.framework.strategies.seq import patterns as P


def _frame(n: int, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 1.10 + np.cumsum(rng.normal(0, 0.0004, n))
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, 0.0002, n)
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 0.0003, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.0003, n))
    idx = pd.date_range("2026-01-01", periods=n, freq="5min")
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close}, index=idx)


@pytest.fixture(autouse=True)
def _fresh_memo():
    P.clear_memo()
    yield
    P.clear_memo()


def test_swing_pattern_memo_matches_the_raw_scan_on_a_growing_frame():
    full = _frame(400, seed=3)
    for n in range(40, len(full) + 1, 7):
        df = full.iloc[:n]
        for i in range(0, n):
            assert P.swing_pattern(df, i) == P._swing_pattern_raw(df, i), (n, i)


def test_ocl_rrg_memo_matches_the_raw_scan_for_both_break_sets():
    full = _frame(400, seed=5)
    for n in range(20, len(full) + 1, 11):
        df = full.iloc[:n]
        for last in range(0, n):
            for ltf in (False, True):
                assert P.ocl_rrg(df, last, ltf) == P._ocl_rrg_raw(df, last, ltf), (n, last, ltf)


def test_the_memo_is_shared_by_frames_with_the_same_bars():
    df = _frame(300, seed=9)
    P.swing_pattern(df, 150)
    before = P.memo_size("swing")
    copy = df.copy()                      # a new object with identical bars: no new work
    P.swing_pattern(copy, 150)
    assert P.memo_size("swing") == before


def test_a_swing_check_whose_bars_are_not_closed_yet_is_not_cached():
    df = _frame(60, seed=11)
    n = len(df)
    P.swing_pattern(df, n - 2)            # reads bars past the frame end: must not be stored
    assert P.memo_size("swing") == 0
