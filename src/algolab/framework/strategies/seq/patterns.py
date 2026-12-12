"""Pattern rules for the seq_* strategies (plan 6.1). Detection and confirmation only.

Ported from Algo-Pro src/quant/engines/alpha/strategies/owner_patterns.py at commit 32442ef: the detection
functions and the confirm, body and swing rules. The ATR, sizing and sequence code is not ported here.

Rules (owner, 2026-11-19 and 2026-11-22):
- Input: closed bars, oldest first, columns open, high, low, close. Only the last closed bar counts as a trigger.
- A body is over 50 % when |close - open| / (high - low) > 0.5. Red: close < open. Green: close > open.
- Egpattern (engulfing): red then green, both bodies over 50 %, green closes above the red high.
- OCL (RRG): C1 red, C2 red, C3 green. The first break wins:
    3-candle: C3 closes above C2 open (key = C2 open).
    4-candle: C3 does not break, C4 closes above C2 open (key = C3 close).
    5-candle (LTF only): C3 and C4 do not break, C5 closes above C2 open (key = C4 close).
- Fail patterns: every candle of the pattern has a body over 50 %, and need a confirm candle: the first close
  above the pattern's highest high must be green with a body over 50 %. Any other first close voids it. Until
  then the pattern is pending and its level cannot be touched.
- HTF swing: level = lowest low of the pattern candles. A sweep counts only after the break candle has closed.
- Freshness: a trigger counts only on the newest closed bar.
Pure functions: no file, network or broker access.
"""
from __future__ import annotations

from typing import Optional

import pandas as pd

BODY_MIN = 0.5
_C1_OFFSET = {"3-candle": 2, "4-candle": 3, "5-candle": 4}     # C1 is this many bars before the trigger
_PATTERN_LEN = {"3-candle": 3, "4-candle": 3, "5-candle": 4}   # candles from C1 used for the pattern low


_ARR_CACHE: dict[int, tuple[pd.DataFrame, tuple]] = {}
_ARR_CACHE_MAX = 16


def _arrays(df: pd.DataFrame):
    """(open, high, low, close) as float arrays. The pattern scans call this once per candidate bar, and each
    call used to re-convert the whole frame (the replay's main cost). A frame is converted once while it is in
    use. The cache holds the frame itself, so a reused id() can never match a different frame. Frames are
    never edited in place in the signal path; the arrays are read-only by convention."""
    hit = _ARR_CACHE.get(id(df))
    if hit is not None and hit[0] is df:
        return hit[1]
    arrs = (df["open"].to_numpy(dtype=float), df["high"].to_numpy(dtype=float),
            df["low"].to_numpy(dtype=float), df["close"].to_numpy(dtype=float))
    if len(_ARR_CACHE) >= _ARR_CACHE_MAX:
        _ARR_CACHE.clear()
    _ARR_CACHE[id(df)] = (df, arrs)
    return arrs


def _body_over_half(o, h, l, c, i: int) -> bool:
    rng = h[i] - l[i]
    return bool(rng > 0 and abs(c[i] - o[i]) / rng > BODY_MIN)


def is_red_green_engulf(df: pd.DataFrame, i: int) -> bool:
    """Bar i-1 red, bar i green, both bodies over 50 %, bar i closes above the high of bar i-1."""
    if i < 1 or i >= len(df):
        return False
    o, h, l, c = _arrays(df)
    return bool(c[i - 1] < o[i - 1] and c[i] > o[i]
                and _body_over_half(o, h, l, c, i - 1) and _body_over_half(o, h, l, c, i)
                and c[i] > h[i - 1])


def _ocl_rrg_raw(df: pd.DataFrame, last: int, ltf: bool = False) -> Optional[dict]:
    """OCL check on closed bars; `last` is the newest closed bar (the trigger candle).
    ltf=False (HTF and MTF) never returns the 5-candle break. Conservative = lowest body bottom of the pattern.
    Returns {"break", "key_level", "conservative", "trigger_index"} or None."""
    if last < 2 or last >= len(df):
        return None
    o, _, _, c = _arrays(df)

    def is_rrg(a: int) -> bool:
        return bool(c[a] < o[a] and c[a + 1] < o[a + 1] and c[a + 2] > o[a + 2])

    def conservative(a: int, n: int) -> float:
        return float(min(min(o[k], c[k]) for k in range(a, a + n)))

    a = last - 2                                    # 3-candle: pattern last-2..last
    if a >= 0 and is_rrg(a) and c[last] > o[a + 1]:
        return {"break": "3-candle", "key_level": float(o[a + 1]),
                "conservative": conservative(a, 3), "trigger_index": last}
    a = last - 3                                    # 4-candle: C4 = last
    if a >= 0 and is_rrg(a) and not (c[a + 2] > o[a + 1]) and c[last] > o[a + 1]:
        return {"break": "4-candle", "key_level": float(c[a + 2]),
                "conservative": conservative(a, 3), "trigger_index": last}
    a = last - 4                                    # 5-candle (LTF only): C5 = last
    if ltf and a >= 0 and is_rrg(a) and not (c[a + 2] > o[a + 1]) and not (c[a + 3] > o[a + 1]) \
            and c[last] > o[a + 1]:
        return {"break": "5-candle", "key_level": float(c[a + 3]),
                "conservative": conservative(a, 4), "trigger_index": last}
    return None


# ---- closed-bar memo (audit A12) ---------------------------------------------------------------------------
# A check on closed bars is a pure function of the bars it reads. Those bars never change once closed, so the
# answer can be reused, keyed by the content of those bars. The key holds the bars' bytes, so two frames that
# hold the same bars share one entry and a different symbol or timeframe can never collide. The stored answer is
# relative to the check's own index, so it is rebuilt at the absolute position of the caller.
#   ocl_rrg(df, last) reads only bars last-4..last: cacheable as soon as bar `last` is closed.
#   swing_pattern(df, i) reads bars i-4..i+3 and depends on the frame end: cached only when i+4 <= len(df).
_MEMO: dict = {}
_MEMO_MAX = 2_000_000
_MEMO_ON = True
_MISS = object()


def clear_memo() -> None:
    _MEMO.clear()


def memo_size(kind: str) -> int:
    """Entries of one kind ("swing" or "ocl"). For tests."""
    return sum(1 for k in _MEMO if k[0] == kind)


def _store(key, value) -> None:
    if len(_MEMO) >= _MEMO_MAX:
        _MEMO.clear()
    _MEMO[key] = value


def ocl_rrg(df: pd.DataFrame, last: int, ltf: bool = False) -> Optional[dict]:
    """Memoised _ocl_rrg_raw. Same result, same return value (the dict is a fresh copy)."""
    if last < 2 or last >= len(df):
        return None
    if not _MEMO_ON:
        return _ocl_rrg_raw(df, last, ltf)
    o, _, _, c = _arrays(df)
    lo = max(0, last - 4)
    key = ("ocl", bool(ltf), min(last, 4), o[lo: last + 1].tobytes(), c[lo: last + 1].tobytes())
    hit = _MEMO.get(key, _MISS)
    if hit is _MISS:
        got = _ocl_rrg_raw(df, last, ltf)
        hit = None if got is None else {k: v for k, v in got.items() if k != "trigger_index"}
        _store(key, hit)
    if hit is None:
        return None
    return {**hit, "trigger_index": last}


def swing_pattern(df: pd.DataFrame, i: int) -> Optional[tuple]:
    """Memoised _swing_pattern_raw. Same result: (completion_index, level) or None."""
    n = len(df)
    if i < 0 or i >= n:
        return None
    if not _MEMO_ON or i + 4 > n:                 # bars i..i+3 not all closed in this frame: never cached
        return _swing_pattern_raw(df, i)
    o, h, l, c = _arrays(df)
    lo, hi = max(0, i - 4), i + 4
    key = ("swing", min(i, 4), o[lo:hi].tobytes(), h[lo:hi].tobytes(), l[lo:hi].tobytes(), c[lo:hi].tobytes())
    hit = _MEMO.get(key, _MISS)
    if hit is _MISS:
        got = _swing_pattern_raw(df, i)
        hit = None if got is None else (got[0] - i, got[1])
        _store(key, hit)
    if hit is None:
        return None
    return (i + hit[0], hit[1])


def _with_span(ocl: dict, last: int) -> dict:
    """Adds start (index of C1) and pattern_len to an OCL dict."""
    return {**ocl, "start": last - _C1_OFFSET[ocl["break"]], "pattern_len": _PATTERN_LEN[ocl["break"]]}


def all_bodies_over_half(df: pd.DataFrame, start: int, end: int) -> bool:
    """True when every candle from start to end (both included) has a body over 50 %."""
    o, h, l, c = _arrays(df)
    return all(_body_over_half(o, h, l, c, k) for k in range(start, end + 1))


def ocl_fail_top(df: pd.DataFrame, last: int) -> Optional[dict]:
    """Sell-fail top: a 3- or 4-candle OCL whose C1..C3 bodies are all over 50 %.
    Level = highest body top of C1..C3. Conservative = open of the candle before the trigger.
    Confirmation is checked by fail_touch_from. Returns the OCL dict plus level, or None."""
    ocl = ocl_rrg(df, last)
    if ocl is None:
        return None
    ocl = _with_span(ocl, last)
    if not all_bodies_over_half(df, ocl["start"], ocl["start"] + 2):
        return None
    mo, _, _, mc = _arrays(df)
    a = ocl["start"]
    level = float(max(max(mo[k], mc[k]) for k in range(a, a + 3)))
    return {**ocl, "level": level, "conservative": float(mo[last - 1])}


def ocl_fail_bottom_level(df: pd.DataFrame, last: int) -> Optional[dict]:
    """Sell-fail bottom: a 3- or 4-candle OCL whose bodies from C1 up to the breakout candle are all over 50 %.
    Single level = lowest body bottom from C1 up to the breakout candle."""
    ocl = ocl_rrg(df, last)
    if ocl is None:
        return None
    ocl = _with_span(ocl, last)
    if not all_bodies_over_half(df, ocl["start"], last):
        return None
    mo, _, _, mc = _arrays(df)
    a = ocl["start"]
    return {**ocl, "level": float(min(min(mo[k], mc[k]) for k in range(a, last + 1)))}


def engulf_ltf(df: pd.DataFrame, last: int) -> Optional[dict]:
    """LTF engulfing: candles last-1 and last. Key = open of the red candle. Conservative = lowest body bottom."""
    if last < 1 or last >= len(df) or not is_red_green_engulf(df, last):
        return None
    o, _, _, c = _arrays(df)
    a = last - 1
    return {"break": "engulf", "key_level": float(o[a]),
            "conservative": float(min(o[a], c[a], o[last], c[last])),
            "trigger_index": last, "start": a, "pattern_len": 2}


def fail_touch_from(df: pd.DataFrame, end: int, start: int) -> Optional[int]:
    """Confirm rule for a fail pattern that ends at candle `end` and starts at `start`.
    The first close after `end` above the pattern's highest high must be a green candle with a body over 50 %:
    that is the confirm, and touches count from the next bar. Any other first close voids the pattern (None).
    Before any close above the high: pending, returns len(df) + 1 (the level cannot be touched yet)."""
    o, h, l, c = _arrays(df)
    pattern_high = float(max(h[start: end + 1]))
    for k in range(end + 1, len(df)):
        if c[k] > pattern_high:
            if c[k] > o[k] and _body_over_half(o, h, l, c, k):
                return k + 1
            return None
    return len(df) + 1


def ltf_patterns(df: pd.DataFrame, last: int) -> list:
    """Every LTF entry candidate that completes on bar `last`: OCL (3/4/5-candle), engulfing, sell-fail top and
    sell-fail bottom. Each carries touch_from, the first bar whose range may touch its key level. A sell-fail
    pattern voided by its confirm rule is left out; one still pending gets a touch_from beyond the data."""
    out = []
    ocl = ocl_rrg(df, last, ltf=True)
    if ocl is not None:
        out.append({**_with_span(ocl, last), "touch_from": last + 1})
    eng = engulf_ltf(df, last)
    if eng is not None:
        out.append({**eng, "touch_from": last + 1})
    for fail in (ocl_fail_top(df, last), ocl_fail_bottom_level(df, last)):
        if fail is None:
            continue
        touch_from = fail_touch_from(df, end=last, start=fail["start"])
        if touch_from is not None:
            out.append({**fail, "key_level": fail["level"], "touch_from": touch_from})
    return out


def _swing_pattern_raw(df: pd.DataFrame, i: int) -> Optional[tuple]:
    """Candle i is part of a break pattern on this timeframe (engulfing, 3- or 4-candle OCL). Returns
    (completion_index, level) for the earliest such break, or None. Level = the low of candle i for an
    engulfing, and the lowest low of C1..trigger for an OCL. A sweep counts only after completion_index."""
    n = len(df)
    if i < 0 or i >= n:
        return None
    _, _, low, _ = _arrays(df)
    for a in (i - 1, i):                            # engulfing: candle i is the red or the green candle
        if a >= 0 and a + 1 < n and is_red_green_engulf(df, a + 1):
            return a + 1, float(low[i])
    for j in range(i, min(i + 4, n)):               # OCL 3- and 4-candle breaks containing candle i
        ocl = ocl_rrg(df, j)
        if ocl is None:
            continue
        c1 = j - _C1_OFFSET[ocl["break"]]
        if c1 < 0 or c1 > i:
            continue
        return j, float(min(low[c1: j + 1]))
    return None


def swing_low_sweep(df: pd.DataFrame, last: int, lookback: int = 20) -> Optional[dict]:
    """Sweep of a swing level on closed bars; `last` = newest closed bar. Newest swing first. A sweep is a later
    bar, after the break candle has closed, whose low goes below the level (a wick or a body close both count).
    Returns {"swing_index", "swing_low", "sweep_index"} or None."""
    if last < 2 or last >= len(df):
        return None
    _, _, low, _ = _arrays(df)
    for i in range(last - 1, max(1, last - lookback) - 1, -1):
        got = swing_pattern(df, i)
        if got is None or got[0] > last:
            continue
        completion, level = got
        for k in range(max(i + 1, completion + 1), last + 1):
            if low[k] < level:
                return {"swing_index": i, "swing_low": float(level), "sweep_index": k}
    return None


def is_fresh_touch(touch_index: int, last_index: int) -> bool:
    """A trigger counts only when the touch is on the newest closed bar (an older touch is stale)."""
    return touch_index == last_index
