"""Orders for the newest closed bar, from the cycle events and the risk ladder (plan 6.5 + 6.6 wiring).

The cycle engine replays the history on every call, so the ladder book is replayed the same way: no state is
stored between bars. Full fill is assumed for each child during the replay (as in Algo-Pro ladder_plan); live
fills are reconciled by the bot. One book serves one MTF setup: its HTF low changes with each HTF cycle, and its
carry runs across HTF cycles inside the setup.

Pure: no broker calls. Returns the orders whose touch is on the newest closed LTF bar (the only ones that can
become orders), each with its lots and sizing stop.
"""
from __future__ import annotations

from typing import Dict, List, Optional

import pandas as pd

from algolab.framework.strategies.ladder import tree as T
from algolab.framework.strategies.ladder.book import LadderBook, LotSpec, Order
from algolab.framework.strategies.seq import cycle as C
from algolab.framework.strategies.seq import funnel as F
from algolab.framework.strategies.seq.stops import sizing_stop

TOUCH_EVENT = {"aggressive": "ltf_agg_touch", "conservative": "ltf_cons_touch"}
TIERS = ("aggressive", "conservative")


def _count_substages(tree_events: list, newest) -> None:
    """Sub-stage counts for the newest closed LTF bar, read from the cycle's timed tree events (no extra scans).
    Only called while a funnel collects. An event counts when its time is the newest bar (LTF patterns and
    touches), or when it has happened by then (the MTF conservative touch, which holds for the whole setup)."""
    cons_touched = False
    for e in tree_events:
        name, t = e[0], e[-1]
        if name == "mtf_cons_touch":
            cons_touched = cons_touched or t <= newest
        elif t == newest:
            if name == "ltf_ocl":
                F.hit("ltf_pattern_found")
            elif name == "ltf_agg_touch":
                F.hit("ltf_aggressive_trigger")
                F.hit("ltf_level_touched")
            elif name == "ltf_cons_touch":
                F.hit("ltf_level_touched")
    if cons_touched:
        F.hit("mtf_conservative_touch_htf_ocl")       # reached here, so the HTF sweep is confirmed too


def _count_ocl_ordinals(plan: list, newest) -> None:
    """Ordinal of each accepted LTF OCL draw within its HTF OCL level, as the ladder tree numbers them: aggressive
    1..AGGRESSIVE_COUNT, then conservative 1..CONSERVATIVE_COUNT. A new htf_ocl starts a fresh level. Counted only
    for draws on the newest closed LTF bar. The HTF OCL's own draw is not an LTF OCL, so it is not counted."""
    agg = cons = 0
    for d in plan:
        if d.event[0] == "htf_ocl":
            agg = cons = 0
            continue
        if d.event[0] != "ltf_ocl" or d.refused is not None or d.fraction <= 0:
            continue
        if d.stage == T.AGGRESSIVE:
            agg += 1
            name = f"mtf_aggressive_ocl_{agg}" if agg <= T.AGGRESSIVE_COUNT else None
        elif d.stage == T.CONSERVATIVE:
            cons += 1
            name = f"mtf_conservative_ocl_{cons}" if cons <= T.CONSERVATIVE_COUNT else None
        else:
            continue
        if name is not None and d.event[-1] == newest:
            F.hit(name)


def _mtf_tier(d) -> Optional[str]:
    """The MTF entry tier of an LTF touch: the stage of the MTF OCL it belongs to (tree context[0][0])."""
    ctx = d.context[0] if d.context else None
    stage = ctx[0] if ctx else None
    return stage if stage in TIERS else None


def _exit_rule_configured(tier: str, target_rr: Optional[float], trail_enabled: bool) -> bool:
    if tier == "aggressive":
        return target_rr is not None
    return bool(trail_enabled)


def newest_orders(kind: str, mtf: pd.DataFrame, htf: pd.DataFrame, ltf: pd.DataFrame, *, equity: float,
                  spec: LotSpec, allocation_pct: float, aggressive_share: float = 0.60,
                  loss_ceiling: float = 0.005, per_order_cap: float = 0.004, buffer_room: Optional[float] = None,
                  atr_by_time: Optional[Dict[object, float]] = None, atr_mult: float = 1.0,
                  buffer_pct: float = 0.05, target_rr: Optional[float] = None,
                  trail_enabled: bool = True) -> List[Order]:
    """Orders placed on the newest closed LTF bar by the ladder. Empty list = nothing to place (fail closed).

    Each order carries its MTF entry tier. An aggressive order needs a fixed RR target (target_rr); a conservative
    order needs the trailing stop. An order whose exit rule is not configured is refused before any broker action."""
    ev = C.run(kind, mtf, htf, ltf)
    if ev is None:
        F.block("no_htf_sweep")
        return []
    if not ev.cycles:
        F.block("no_htf_cycle")
        return []
    F.hit("htf_sweep_ok")
    if equity is None or equity <= 0:
        F.block("no_equity")
        return []
    plan = T.plan(ev.tree_events, allocation_pct, aggressive_share)
    decisions = {(d.event[0], d.event[1], d.event[-1]): d for d in plan}
    newest = ltf.index[-1]
    book = LadderBook(equity=float(equity), htf_low=ev.cycles[0].htf_low, loss_ceiling=loss_ceiling,
                      per_order_cap=per_order_cap)
    fresh: List[Order] = []
    trigger = False                                       # a touch on the newest closed LTF bar
    for cycle in ev.cycles:
        book.htf_low = float(cycle.htf_low)
        book.new_htf_cycle()
        for name, ocl_id, price, t in cycle.events:
            if name == "invalidated":
                book.invalidate(ocl_id)
                continue
            if name not in TOUCH_EVENT:
                continue
            # Counters look only at the newest bar; the book still sees every touch, as before.
            on_newest = t == newest
            trigger = trigger or on_newest
            d = decisions.get((TOUCH_EVENT[name], ocl_id, t))
            if d is None or d.refused is not None or d.fraction <= 0:
                if on_newest:
                    F.block("no_plan" if d is None else "plan_refused" if d.refused is not None else "no_fraction")
                continue
            tier = _mtf_tier(d)
            if tier is None:
                if on_newest:
                    F.block("no_tier")
                continue
            if not _exit_rule_configured(tier, target_rr, trail_enabled):
                if on_newest:                             # fail closed: the tier's exit rule is off
                    F.block("no_target_rr" if target_rr is None else "exit_rule_off")
                continue
            atr = atr_by_time.get(t) if atr_by_time is not None else None
            stop = sizing_stop(float(price), float(cycle.htf_low), atr, atr_mult, buffer_pct)
            order, why = book.place(ocl_id, float(price), d.fraction, stop, spec, buffer_room=buffer_room,
                                    tier=tier)
            if order is None:
                if on_newest:
                    F.block("min_lot_skip" if why == "below_min_lot" else why)
                continue
            book.record_fill(order, order.lots)     # full fill assumed for the replay
            if t == newest:
                fresh.append(order)
    if F.active():
        _count_substages(ev.tree_events, newest)
        _count_ocl_ordinals(plan, newest)
    if trigger:
        F.hit("ltf_trigger_ok")
    else:
        F.block("no_ltf_trigger")
    if fresh:
        F.hit("risk_rr_ok")
    return fresh
