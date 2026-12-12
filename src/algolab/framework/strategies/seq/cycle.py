"""Cycle event generator for the seq_* strategies (plan 6.6 prerequisite: the ladder's event stream).

Port of Algo-Pro cycle.py `run_cycles` (commit 32442ef, the same commit as sequence.py) without its sizing: the
bot's ladder book sizes orders, and this module only emits what happened and when.

Replays the closed-bar history (no state kept between calls):
  MTF setup -> MTF touch -> HTF sweep (once; none for ocl_bottom) -> HTF OCL forms after the sweep and its key is
  touched -> LTF OCL loop after the HTF key touch (aggressive touch, then the conservative touch of the same OCL;
  a close below its low invalidates it and arms the wait for a new LTF OCL below that level)
  -> HTF invalidated (an HTF close below its low): a new HTF OCL must form below that price (no new sweep).
  MTF invalidated (an MTF close below the setup low): the replay ends.

Output: CycleEvents with the tree events (for tree.plan) in time order, and the per-cycle LTF events.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import numpy as np
import pandas as pd

from algolab.framework.strategies.seq import funnel as F
from algolab.framework.strategies.seq import patterns as P
from algolab.framework.strategies.seq import sequence as Q
from algolab.framework.strategies.seq.patterns import _C1_OFFSET, _arrays

NO_SWEEP_KINDS = {"ocl_bottom"}
HIGHER_LEVEL_EVENTS = ("htf_ocl", "htf_cons_touch", "htf_invalidated", "mtf_cons_touch")


@dataclass
class Cycle:
    status: str                      # waiting | open | htf_invalidated | mtf_invalidated
    htf_low: Optional[float]
    htf_key_time: object
    events: List[Tuple] = field(default_factory=list)   # (event, ocl_id, price, time)


@dataclass
class CycleEvents:
    cycles: List[Cycle]
    tree_events: List[Tuple]         # ("htf_ocl", id, time) etc., ready for tree.plan after sorting


def _ocl_start(end: int, ocl: dict) -> int:
    return end - _C1_OFFSET[ocl["break"]]


def _mtf_touch_raw(kind: str, mtf: pd.DataFrame):
    """(touch_time, mtf_inval_time or None, pattern_low) for the newest touched MTF setup, else None."""
    if len(mtf) < 3:
        return None
    setup = Q.newest_setup(mtf, kind)
    if setup is None:
        return None
    end, level = setup
    pattern_low = setup_low(mtf, kind, end)
    if pattern_low is None:
        return None
    _, mh, ml, _ = _arrays(mtf)
    mc = mtf["close"].to_numpy(dtype=float)
    n_m = len(mtf) - 1
    first = Q.setup_touch_from(mtf, kind, end)
    if first is None:
        return None
    touch = next((k for k in range(first, n_m + 1) if ml[k] <= level <= mh[k]), None)
    if touch is None:
        return None
    inval = next((k for k in range(touch + 1, n_m + 1) if mc[k] < pattern_low), None)
    return mtf.index[touch], (mtf.index[inval] if inval is not None else None), pattern_low


def setup_low(mtf: pd.DataFrame, kind: str, end: int) -> Optional[float]:
    """Lowest low of the MTF setup candles: the MTF invalidation price."""
    _, _, ml, _ = _arrays(mtf)
    if kind in ("egpattern_open", "egpattern_body"):
        return float(min(ml[end - 1], ml[end]))
    ocl = P.ocl_rrg(mtf, end)
    if ocl is None:
        return None
    start = _ocl_start(end, ocl)
    return float(min(ml[start: end + 1]))


def _first_sweep_after_raw(htf: pd.DataFrame, touch_time) -> Optional[tuple]:
    """The newest HTF swing low formed before the MTF touch that is broken at or after it: (swing_i, sweep_k)."""
    low = htf["low"].to_numpy(dtype=float)
    # The index is time-ordered, so "index[k] >= touch_time" is "k >= pos". One searchsorted replaces a pandas
    # lookup per candidate (the replay's main cost before this change).
    pos = int(htf.index.searchsorted(touch_time, side="left"))
    best = None
    for i in range(1, min(pos, len(htf) - 1)):
        got = P.swing_pattern(htf, i)
        if got is None:
            continue
        j, level = got
        first = max(i + 1, j + 1, pos)
        # The first bar from `first` on whose low is under the level: one vector compare (A12 step 2), the
        # same bar the original Python loop stopped on.
        hit = np.flatnonzero(low[first:] < level)
        if hit.size:
            best = (i, first + int(hit[0]))
    return best


def htf_swing_seen(htf: pd.DataFrame, touch_time) -> bool:
    """A swing low formed before the MTF touch (the level a sweep would break), swept or not. Same bar range as
    _first_sweep_after_raw, so a sweep always implies a swing here. Only called while a funnel collects."""
    pos = int(htf.index.searchsorted(touch_time, side="left"))
    return any(P.swing_pattern(htf, i) is not None for i in range(1, min(pos, len(htf) - 1)))


def _htf_stage_raw(htf: pd.DataFrame, start_time, floor: Optional[float]):
    """First HTF OCL (oldest first) forming at or after start_time, with its key touched after it forms.
    With a floor, the key must sit below it. Returns (end_index, ocl, touch_index) or None."""
    _, hh, hl, _ = _arrays(htf)
    # The index is sorted, so "index[m] < start_time" is "m < first": one binary search, not a scan from bar 3.
    first = max(3, int(htf.index.searchsorted(start_time, side="left")))
    for m in range(first, len(htf)):
        o = P.ocl_rrg(htf, m)
        if o is None:
            continue
        if floor is not None and not (o["key_level"] < floor):
            continue
        key = o["key_level"]
        hit = np.flatnonzero((hl[m + 1:] <= key) & (key <= hh[m + 1:]))   # first touch after m, vectorised
        if not hit.size:
            return None                       # OCL formed, key not touched yet
        return m, o, m + 1 + int(hit[0])
    return None


def htf_low_of(htf: pd.DataFrame, m: int, ocl: dict) -> float:
    _, _, hl, _ = _arrays(htf)
    return float(min(hl[_ocl_start(m, ocl): m + 1]))


def htf_invalid_time(htf: pd.DataFrame, after_index: int, htf_low: float):
    hc = htf["close"].to_numpy(dtype=float)
    for p in range(after_index + 1, len(htf)):
        if hc[p] < htf_low:
            return htf.index[p]
    return None


def htf_cons_touch_time(htf: pd.DataFrame, hp: int, ocl: dict, inval_time):
    _, hh, hl, _ = _arrays(htf)
    level = ocl["conservative"]
    for q in range(hp + 1, len(htf)):
        t = htf.index[q]
        if inval_time is not None and t >= inval_time:
            break
        if hl[q] <= level <= hh[q]:
            return t
    return None


def mtf_cons_touch_time(kind: str, mtf: pd.DataFrame, touch_time, mtf_inval_time):
    setup = Q.newest_setup(mtf, kind)
    if setup is None:
        return None
    end, _ = setup
    cons = Q.mtf_conservative(mtf, kind, end)
    if cons is None:
        return None
    _, mh, ml, _ = _arrays(mtf)
    for k in range(mtf.index.get_loc(touch_time) + 1, len(mtf)):
        t = mtf.index[k]
        if mtf_inval_time is not None and t >= mtf_inval_time:
            break
        if ml[k] <= cons <= mh[k]:
            return t
    return None


def ltf_loop(ltf: pd.DataFrame, after_time, htf_low: float, htf_inval_time, mtf_inval_time, tree: list):
    """LTF OCL loop after after_time. Returns (status, end_time, paused, events). Tree events are appended to tree."""
    _, lh, ll, lc = _arrays(ltf)
    n_l = len(ltf) - 1
    events: List[Tuple] = []
    cur = None
    pending: list = []
    prev_low = None
    status = "waiting"
    end_time = None
    for k in range(n_l + 1):
        t = ltf.index[k]
        if t <= after_time:
            continue
        if mtf_inval_time is not None and t >= mtf_inval_time:
            status = "mtf_invalidated"
            break
        if htf_inval_time is not None and t >= htf_inval_time:
            status = "htf_invalidated"
            end_time = htf_inval_time
            break
        if k == n_l:
            F.hit("ltf_window_checked")           # the loop reached the newest bar without an invalidation
        if cur is not None and k > cur["end"]:
            if lc[k] < cur["low"]:
                prev_low = cur["low"]
                events.append(("invalidated", cur["id"], cur["low"], t))
                tree.append(("ltf_invalidated", cur["id"], t))
                cur = None
            else:
                if cur["agg_touched"] and not cur["cons_touched"] and ll[k] <= cur["cons"] <= lh[k]:
                    events.append(("conservative", cur["id"], cur["cons"], t))
                    tree.append(("ltf_cons_touch", cur["id"], t))
                    cur["cons_touched"] = True
                continue
        if cur is None:
            pending = [p for p in pending if not (k > p["end"] and lc[k] < p["low"])]
            chosen = next((p for p in pending
                           if k > p["end"] and k >= p["touch_from"] and ll[k] <= p["agg"] <= lh[k]), None)
            if chosen is not None:
                cur = chosen
                cur["agg_touched"] = True
                pending = []
                events.append(("aggressive", cur["id"], cur["agg"], t))
                tree.append(("ltf_agg_touch", cur["id"], t))
                continue
            found = P.ltf_patterns(ltf, k)
            formed = [o for o in found if prev_low is None or o["key_level"] < prev_low]
            if k == n_l and len(formed) < len(found):
                F.hit("ltf_duplicate_or_cooldown_blocked")   # newest bar: a pattern cut by the cooldown below prev_low
            for o in formed:
                s = o["start"]
                cand = {"id": f"{ltf.index[k]}|{o['break']}", "end": k, "agg": o["key_level"],
                        "cons": o["conservative"], "low": float(min(ll[s: s + o["pattern_len"]])),
                        "touch_from": o["touch_from"], "agg_touched": False, "cons_touched": False}
                pending.append(cand)
                tree.append(("ltf_ocl", cand["id"], t))
            if formed:
                prev_low = None
    paused = prev_low is not None and status == "waiting"
    return status, end_time, paused, events


# ---- A12 step 2: scans that read one frame only -------------------------------------------------------------
# mtf_touch, first_sweep_after and htf_stage read one closed frame (MTF or HTF) and their own arguments. An LTF
# cycle passes the same MTF and HTF bars again and again: they change only when their own timeframe closes a bar.
# Results are kept per frame content (exact arrays, never identity or timestamps alone) for the last few frames,
# so a repeat call on unchanged bars does no scan. A frame with a new bar is a new content and is scanned again.
_SNAP_SLOTS = 32
_SNAPS: list = []          # [(arrays, results)], most recent first


def clear_scan_memo() -> None:
    _SNAPS.clear()


def _results_for(df: pd.DataFrame) -> dict:
    o, h, l, c = _arrays(df)
    arrs = (o, h, l, c, df.index.asi8)
    for n_, (snap, res) in enumerate(_SNAPS):
        if all(len(a) == len(b) and np.array_equal(a, b) for a, b in zip(snap, arrs)):
            if n_:
                _SNAPS.insert(0, _SNAPS.pop(n_))
            return res
    res: dict = {}
    _SNAPS.insert(0, (tuple(np.array(a, copy=True) for a in arrs), res))
    del _SNAPS[_SNAP_SLOTS:]
    return res


def mtf_touch(kind: str, mtf: pd.DataFrame):
    """Memoised _mtf_touch_raw, keyed by the MTF bars and the setup kind."""
    res = _results_for(mtf)
    key = ("touch", kind)
    if key not in res:
        res[key] = _mtf_touch_raw(kind, mtf)
    return res[key]


def first_sweep_after(htf: pd.DataFrame, touch_time) -> Optional[tuple]:
    """Memoised _first_sweep_after_raw, keyed by the HTF bars and the touch time."""
    res = _results_for(htf)
    key = ("sweep", touch_time)
    if key not in res:
        res[key] = _first_sweep_after_raw(htf, touch_time)
    return res[key]


def htf_stage(htf: pd.DataFrame, start_time, floor: Optional[float]):
    """Memoised _htf_stage_raw, keyed by the HTF bars, start and floor. Returns a fresh copy of the OCL dict."""
    res = _results_for(htf)
    key = ("stage", start_time, floor)
    if key not in res:
        got = _htf_stage_raw(htf, start_time, floor)
        res[key] = None if got is None else (got[0], dict(got[1]), got[2])
    got = res[key]
    return None if got is None else (got[0], dict(got[1]), got[2])


def run(kind: str, mtf: pd.DataFrame, htf: pd.DataFrame, ltf: pd.DataFrame) -> Optional[CycleEvents]:
    """All HTF cycles of the current MTF setup, and the timed tree events. None when no MTF setup was touched
    or no sweep has happened yet (nothing to trade)."""
    if len(mtf) < 3 or len(htf) < 4 or len(ltf) < 4:
        return None
    got = mtf_touch(kind, mtf)
    if got is None:
        return None
    touch_time, mtf_inval_time, _ = got
    if kind in NO_SWEEP_KINDS:
        start = touch_time
    else:
        sweep = first_sweep_after(htf, touch_time)
        if F.active() and htf_swing_seen(htf, touch_time):
            F.hit("htf_swing_found")
        if sweep is None:
            return None
        start = htf.index[sweep[1]]
    cycles: List[Cycle] = []
    tree_events: List[Tuple] = []
    mtf_cons_t = mtf_cons_touch_time(kind, mtf, touch_time, mtf_inval_time)
    if mtf_cons_t is not None:
        tree_events.append(("mtf_cons_touch", mtf_cons_t))
    floor = None
    while True:
        h = htf_stage(htf, start, floor)
        if h is None:
            break
        m, ocl, hp = h
        low = htf_low_of(htf, m, ocl)
        key_time = htf.index[hp]
        inval_time = htf_invalid_time(htf, hp, low)
        tree_events.append(("htf_ocl", str(key_time), key_time))
        cons_t = htf_cons_touch_time(htf, hp, ocl, inval_time)
        if cons_t is not None:
            tree_events.append(("htf_cons_touch", cons_t))
        ltf_tree: list = []
        status, _, _, events = ltf_loop(ltf, key_time, low, inval_time, mtf_inval_time, ltf_tree)
        tree_events.extend(ltf_tree)
        cycles.append(Cycle(status=status, htf_low=low, htf_key_time=key_time, events=events))
        if status != "htf_invalidated":
            break
        tree_events.append(("htf_invalidated", inval_time))
        floor = low
        start = inval_time
    if not cycles:
        return None
    timed = [e for e in tree_events if mtf_inval_time is None or e[-1] < mtf_inval_time]
    timed.sort(key=lambda e: (e[-1], 0 if e[0] in HIGHER_LEVEL_EVENTS else 1))
    return CycleEvents(cycles=cycles, tree_events=timed)
