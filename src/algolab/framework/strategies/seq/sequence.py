"""Sequence engine for the seq_* strategies (plan 6.2).

Port of Algo-Pro owner_patterns.py `sequence()` (commit 32442ef), using the pattern rules in patterns.py.
Order of steps on closed bars of three timeframes:
  1. MTF setup (newest completed pattern for the kind), with its level.
  2. MTF touch of that level (fail kinds: only after the confirm candle).
  3. HTF sweep of a swing low after the touch (not required for ocl_bottom).
  4. LTF candidate pattern that completes after the sweep, whose key level is touched on the trigger bar.

Pure functions: no file, network or broker access.
"""
from __future__ import annotations

from typing import Optional

import pandas as pd

from algolab.framework.strategies.seq import patterns as P

FAIL_KINDS = {"egpattern_body", "ocl_top", "ocl_bottom"}
NO_SWEEP_KINDS = {"ocl_bottom"}
SETUP_KINDS = ("egpattern_open", "egpattern_body", "ocl_key", "ocl_top", "ocl_bottom")


def _arrays(df: pd.DataFrame):
    return (df["open"].to_numpy(dtype=float), df["high"].to_numpy(dtype=float),
            df["low"].to_numpy(dtype=float), df["close"].to_numpy(dtype=float))


def _fail_start(mtf: pd.DataFrame, kind: str, end: int) -> Optional[int]:
    """First candle of the fail pattern that ends at `end` (C1)."""
    if kind == "egpattern_body":
        return end - 1
    if kind == "ocl_top":
        got = P.ocl_fail_top(mtf, end)
    else:
        got = P.ocl_fail_bottom_level(mtf, end)
    return None if got is None else got["start"]


def setup_touch_from(mtf: pd.DataFrame, kind: str, end: int) -> Optional[int]:
    """First MTF bar whose range may touch the setup level. Non-fail kinds: the bar after the pattern.
    Fail kinds: the bar after the confirm candle. None when voided, or still pending."""
    if kind not in FAIL_KINDS:
        return end + 1
    start = _fail_start(mtf, kind, end)
    if start is None:
        return None
    tf = P.fail_touch_from(mtf, end=end, start=start)
    if tf is None or tf >= len(mtf):
        return None
    return tf


def newest_setup(mtf: pd.DataFrame, kind: str) -> Optional[tuple]:
    """Newest completed MTF setup as (end_index, level). The pattern needs a later bar, so the search
    starts one bar before the newest."""
    mo, _, _, mc = _arrays(mtf)
    n_m = len(mtf) - 1
    if kind in ("egpattern_open", "egpattern_body"):
        j = next((i for i in range(n_m - 1, 0, -1) if P.is_red_green_engulf(mtf, i)), None)
        if j is None:
            return None
        if kind == "egpattern_open":
            return j, float(mo[j - 1])
        return j, float(max(max(mo[j - 1], mc[j - 1]), max(mo[j], mc[j])))
    if kind == "ocl_key":
        for m in range(n_m - 1, 1, -1):
            ocl = P.ocl_rrg(mtf, m)
            if ocl is not None:
                return m, float(ocl["key_level"])
        return None
    if kind in ("ocl_top", "ocl_bottom"):
        for m in range(n_m - 1, 1, -1):
            fail = P.ocl_fail_top(mtf, m) if kind == "ocl_top" else P.ocl_fail_bottom_level(mtf, m)
            if fail is not None:
                return m, float(fail["level"])
        return None
    raise ValueError(f"unknown setup kind {kind!r}")


def mtf_conservative(mtf: pd.DataFrame, kind: str, end: int) -> Optional[float]:
    """Conservative level of the MTF setup that ends at candle `end` (rules section 4.1)."""
    mo, _, _, mc = _arrays(mtf)
    if kind in ("egpattern_open", "egpattern_body"):
        return float(min(mo[end - 1], mc[end - 1], mo[end], mc[end]))
    if kind == "ocl_top":
        return float(mo[end - 1])
    if kind == "ocl_key":
        ocl = P.ocl_rrg(mtf, end)                 # same definition as the HTF and LTF OCL: lowest body bottom
        return None if ocl is None else float(ocl["conservative"])
    return None


def evaluate(kind: str, mtf: pd.DataFrame, htf: pd.DataFrame, ltf: pd.DataFrame, fresh: bool = True) -> Optional[dict]:
    """Sequence check on closed bars. Returns the entry and the time of each step, or None (fail closed).

    fresh=True: the trigger counts only when the touch is on the newest closed LTF bar; an older touch means
    the setup is already stale. kind is one of SETUP_KINDS."""
    if kind not in SETUP_KINDS:
        raise ValueError(f"unknown setup kind {kind!r}")
    if len(mtf) < 3 or len(htf) < 4 or len(ltf) < 4:
        return None
    setup = newest_setup(mtf, kind)
    if setup is None:
        return None
    end, level = setup
    conservative_level = mtf_conservative(mtf, kind, end)
    first_touch_bar = setup_touch_from(mtf, kind, end)
    if first_touch_bar is None:
        return None
    _, mh, ml, _ = _arrays(mtf)
    n_m = len(mtf) - 1
    touch = next((k for k in range(first_touch_bar, n_m + 1) if ml[k] <= level <= mh[k]), None)
    if touch is None:
        return None
    touch_time = mtf.index[touch]

    htf_low = None
    if kind in NO_SWEEP_KINDS:
        sweep_time = touch_time
    else:
        sweep = P.swing_low_sweep(htf, len(htf) - 1)
        if sweep is None or htf.index[sweep["sweep_index"]] < touch_time:
            return None
        sweep_time = htf.index[sweep["sweep_index"]]
        htf_low = sweep["swing_low"]

    _, lh, ll, _ = _arrays(ltf)
    n_l = len(ltf) - 1
    for m in range(n_l, 1, -1):
        if ltf.index[m] < sweep_time:
            break
        for pat in P.ltf_patterns(ltf, m):
            key = pat["key_level"]
            touches = [p for p in range(max(m + 1, pat["touch_from"]), n_l + 1) if ll[p] <= key <= lh[p]]
            if not touches:
                continue
            if fresh and touches[0] != n_l:
                continue
            return {
                "pattern_time": mtf.index[end],
                "touch_time": touch_time,
                "sweep_time": sweep_time,
                "htf_low": htf_low,
                "conservative": pat["conservative"] if kind == "ocl_key" else conservative_level,
                "ocl_time": ltf.index[m],
                "trigger_time": ltf.index[touches[0]],
                "entry": float(key),
                "level": float(level),
            }
    return None
