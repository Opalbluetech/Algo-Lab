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
from algolab.framework.strategies.seq.stops import sizing_stop

TOUCH_EVENT = {"aggressive": "ltf_agg_touch", "conservative": "ltf_cons_touch"}
TIERS = ("aggressive", "conservative")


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
    if ev is None or not ev.cycles or equity is None or equity <= 0:
        return []
    decisions = {(d.event[0], d.event[1], d.event[-1]): d for d in T.plan(ev.tree_events, allocation_pct,
                                                                          aggressive_share)}
    newest = ltf.index[-1]
    book = LadderBook(equity=float(equity), htf_low=ev.cycles[0].htf_low, loss_ceiling=loss_ceiling,
                      per_order_cap=per_order_cap)
    fresh: List[Order] = []
    for cycle in ev.cycles:
        book.htf_low = float(cycle.htf_low)
        book.new_htf_cycle()
        for name, ocl_id, price, t in cycle.events:
            if name == "invalidated":
                book.invalidate(ocl_id)
                continue
            if name not in TOUCH_EVENT:
                continue
            d = decisions.get((TOUCH_EVENT[name], ocl_id, t))
            if d is None or d.refused is not None or d.fraction <= 0:
                continue
            tier = _mtf_tier(d)
            if tier is None or not _exit_rule_configured(tier, target_rr, trail_enabled):
                continue                                  # fail closed: no tier, or its exit rule is off
            atr = atr_by_time.get(t) if atr_by_time is not None else None
            stop = sizing_stop(float(price), float(cycle.htf_low), atr, atr_mult, buffer_pct)
            order, _why = book.place(ocl_id, float(price), d.fraction, stop, spec, buffer_room=buffer_room,
                                     tier=tier)
            if order is None:
                continue
            book.record_fill(order, order.lots)     # full fill assumed for the replay
            if t == newest:
                fresh.append(order)
    return fresh
