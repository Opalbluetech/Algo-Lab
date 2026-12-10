"""A12 step 2: the vectorised HTF scans must return exactly what the original loops returned. The reference copies
below are the loops as they were before the change. They run on random frames that grow bar by bar (the replay),
with many touch times and stage floors."""
import numpy as np
import pandas as pd
import pytest

from algolab.framework.strategies.seq import cycle as C
from algolab.framework.strategies.seq import patterns as P


def _frame(n: int, seed: int, freq: str = "5min") -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 1.10 + np.cumsum(rng.normal(0, 0.0005, n))
    open_ = np.r_[close[0], close[:-1]] + rng.normal(0, 0.0003, n)
    high = np.maximum(open_, close) + np.abs(rng.normal(0, 0.0004, n))
    low = np.minimum(open_, close) - np.abs(rng.normal(0, 0.0004, n))
    idx = pd.date_range("2026-01-01", periods=n, freq=freq)
    return pd.DataFrame({"open": open_, "high": high, "low": low, "close": close}, index=idx)


# ---- reference: the loops as they were before A12 step 2 ----------------------------------------------------
def _first_sweep_after_ref(htf, touch_time):
    low = htf["low"].to_numpy(dtype=float)
    pos = int(htf.index.searchsorted(touch_time, side="left"))
    best = None
    for i in range(1, min(pos, len(htf) - 1)):
        got = P.swing_pattern(htf, i)
        if got is None:
            continue
        j, level = got
        for k in range(max(i + 1, j + 1, pos), len(htf)):
            if low[k] < level:
                best = (i, k)
                break
    return best


def _htf_stage_ref(htf, start_time, floor):
    _, hh, hl, _ = P._arrays(htf)
    for m in range(3, len(htf)):
        if htf.index[m] < start_time:
            continue
        o = P.ocl_rrg(htf, m)
        if o is None:
            continue
        if floor is not None and not (o["key_level"] < floor):
            continue
        touches = [p for p in range(m + 1, len(htf)) if hl[p] <= o["key_level"] <= hh[p]]
        if not touches:
            return None
        return m, o, touches[0]
    return None


@pytest.fixture(autouse=True)
def _fresh_memo():
    P.clear_memo()
    yield
    P.clear_memo()


@pytest.mark.parametrize("seed", [1, 2, 3])
def test_first_sweep_after_matches_the_reference_on_growing_frames(seed):
    full = _frame(260, seed=seed)
    rng = np.random.default_rng(seed + 100)
    for n in range(30, len(full) + 1, 13):
        htf = full.iloc[:n]
        for _ in range(4):
            touch = htf.index[int(rng.integers(0, n))] + pd.Timedelta(seconds=int(rng.integers(0, 300)))
            assert C.first_sweep_after(htf, touch) == _first_sweep_after_ref(htf, touch), (n, touch)


@pytest.mark.parametrize("seed", [4, 5])
def test_htf_stage_matches_the_reference_on_growing_frames(seed):
    full = _frame(260, seed=seed)
    rng = np.random.default_rng(seed + 200)
    for n in range(30, len(full) + 1, 11):
        htf = full.iloc[:n]
        for _ in range(4):
            start = htf.index[int(rng.integers(0, n))] - pd.Timedelta(seconds=int(rng.integers(0, 600)))
            floor = None if rng.random() < 0.5 else float(htf["low"].iloc[: n].min() + rng.random() * 0.002)
            got = C.htf_stage(htf, start, floor)
            ref = _htf_stage_ref(htf, start, floor)
            if ref is None:
                assert got is None, (n, start, floor)
            else:
                assert got is not None and got[0] == ref[0] and got[2] == ref[2], (n, start, floor)
                assert got[1] == ref[1], (n, start, floor)


# ---- A12 step 2: HTF/MTF-only scans are reused while their frame's bars are unchanged -----------------------
def test_interleaved_frames_each_get_their_own_correct_answer():
    a = _frame(200, seed=21)
    b = _frame(200, seed=22)
    rng = np.random.default_rng(7)
    for n in range(40, 201, 9):
        for frame in (a.iloc[:n], b.iloc[:n]):
            touch = frame.index[int(rng.integers(0, n))]
            assert C.first_sweep_after(frame, touch) == _first_sweep_after_ref(frame, touch), n
            start = frame.index[int(rng.integers(0, n))]
            assert (C.htf_stage(frame, start, None) is None) == (_htf_stage_ref(frame, start, None) is None)


def test_an_unchanged_frame_does_not_rescan_the_history(monkeypatch):
    htf = _frame(150, seed=31)
    touch = htf.index[120]
    first = C.first_sweep_after(htf, touch)
    calls = []
    real = C._first_sweep_after_raw
    monkeypatch.setattr(C, "_first_sweep_after_raw", lambda *a: calls.append(1) or real(*a))
    copy = htf.copy()                              # same bars, new object: a hit, not a rescan
    assert C.first_sweep_after(copy, touch) == first
    assert calls == []


def test_a_new_bar_on_the_frame_is_scanned_again():
    full = _frame(160, seed=41)
    touch = full.index[100]
    C.first_sweep_after(full.iloc[:150], touch)
    assert C.first_sweep_after(full, touch) == _first_sweep_after_ref(full, touch)


def test_mtf_touch_matches_the_raw_scan_on_a_growing_frame():
    full = _frame(300, seed=51)
    for n in range(20, len(full) + 1, 17):
        mtf = full.iloc[:n]
        for kind in ("egpattern_open", "egpattern_body", "ocl_key", "ocl_top", "ocl_bottom"):
            assert C.mtf_touch(kind, mtf) == C._mtf_touch_raw(kind, mtf), (n, kind)
