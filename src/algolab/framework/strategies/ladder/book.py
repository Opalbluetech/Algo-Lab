"""Order book for one MTF cycle (plan 6.5). Pure: sizes orders and tracks planned risk and carry.

Ported rules (Algo-Pro risk_ladder.py at commit 32442ef) and the plan's numbers:
- Order risk = min(tree budget, per-order cap 0.4 % of equity, buffer room). Buffer room is an input: the funded
  checks of section 6.7 supply it. Missing room refuses the order (fail closed).
- Lots come from live.sizing.lots_for_stop on the sizing stop (rounded down to the lot step), plus carry.
- Ceiling: planned loss at the HTF stop (lots x contract x (price - HTF L) x rate) per HTF cycle may not exceed
  loss_ceiling x equity. A refused order keeps its carry in the pool.
- Carry: unfilled lots of an invalidated order join the next accepted order in the same MTF cycle.
Planned risk stays counted after an order is invalidated, as in the source.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

from algolab.live.sizing import lots_for_stop

_EPS = 1e-9


@dataclass(frozen=True)
class LotSpec:
    """Broker facts for one symbol: from the MT5 spec, never assumed."""
    contract_size: float
    lot_step: float
    min_lot: float
    max_lots: float
    rate: float            # account currency per unit of the quote currency


@dataclass
class Order:
    ocl_id: str
    price: float
    lots: float
    risk_fraction: float   # the fraction of equity this order was sized on (after the cap)
    htf_risk: float        # planned loss at the HTF stop, account currency
    carry: float = 0.0     # lots carried in from an earlier invalidated order
    stop: Optional[float] = None
    htf_low: float = 0.0    # the stop the broker holds this order to (plan 6.5: HTF L for every level)
    tier: Optional[str] = None   # MTF entry tier: "aggressive" | "conservative" (sets the exit rule of its group)
    filled: float = 0.0
    closed: bool = False

    @property
    def unfilled(self) -> float:
        return 0.0 if self.closed else max(0.0, round(self.lots - self.filled, 8))


@dataclass
class LadderBook:
    equity: float
    htf_low: float
    loss_ceiling: float = 0.005      # 0.5 % of equity per HTF cycle (personal config per_cycle_loss_ceiling_pct)
    per_order_cap: float = 0.004     # 0.4 % of equity (personal config per_order_max_loss_pct)
    carry: float = 0.0
    htf_planned: float = 0.0
    orders: List[Order] = field(default_factory=list)

    def htf_planned_risk(self) -> float:
        return self.htf_planned

    def new_htf_cycle(self) -> None:
        """A new HTF cycle starts: the ceiling resets. Carry does not reset (it lives in the MTF cycle)."""
        self.htf_planned = 0.0

    def place(self, ocl_id: str, price: float, fraction: Optional[float], sizing_stop: Optional[float],
              spec: LotSpec, buffer_room: Optional[float] = None,
              tier: Optional[str] = None) -> Tuple[Optional[Order], Optional[str]]:
        """Size one entry (a child). Returns (order, None) or (None, reason).

        The slot budget (fraction) sizes the fresh lots; carry is added. The cap (min of per-order cap and buffer
        room) clamps the CHILD. Lots above the cap are not dropped: they go back into the carry pool for the
        next OCL (Algo-Pro rules 11.9 #26). A refusal changes nothing, carry included."""
        if fraction is None or fraction <= 0:
            return None, "no_budget"
        if price <= self.htf_low:
            return None, "price_at_or_below_htf_low"
        if sizing_stop is None or not math.isfinite(float(sizing_stop)) or float(sizing_stop) <= 0:
            return None, "invalid sizing inputs"
        if buffer_room is None:
            return None, "no_buffer_room"
        cap_frac = min(float(self.per_order_cap), float(buffer_room))
        if cap_frac <= 0:
            return None, "no_buffer_room"
        stop = float(sizing_stop)
        slot_lots, _ = lots_for_stop(self.equity, float(fraction), stop, spec.rate, spec.contract_size,
                                     spec.lot_step, 0.0, spec.max_lots)
        cap_lots, _ = lots_for_stop(self.equity, cap_frac, stop, spec.rate, spec.contract_size,
                                    spec.lot_step, 0.0, spec.max_lots)
        uncapped = round(slot_lots + self.carry, 8)
        child = round(min(uncapped, cap_lots), 8)
        if child < spec.min_lot - 1e-12:
            return None, "below_min_lot"
        # Planned loss at the sizing stop (>= the broker stop distance, which sits beyond the HTF low).
        risk = child * spec.contract_size * stop * spec.rate
        if self.htf_planned + risk > self.loss_ceiling * self.equity + _EPS:
            return None, "loss_ceiling"
        blocked = round(uncapped - child, 8)
        order = Order(ocl_id=ocl_id, price=float(price), lots=child, risk_fraction=min(float(fraction), cap_frac),
                      htf_risk=risk, carry=self.carry, stop=stop, htf_low=self.htf_low, tier=tier)
        self.orders.append(order)
        self.carry = blocked                 # what the cap blocked waits for the next OCL
        self.htf_planned += risk
        return order, None

    def record_fill(self, order: Order, lots: float) -> None:
        order.filled = min(order.lots, order.filled + max(0.0, float(lots)))

    def invalidate(self, ocl_id: str) -> float:
        """The OCL closed below its low. Its unfilled lots travel with the next accepted order."""
        carried = 0.0
        for o in self.orders:
            if o.ocl_id == ocl_id and o.unfilled > 0:
                carried += o.unfilled
                o.closed = True
        self.carry = round(self.carry + carried, 8)
        return carried


def personal_buffer_room(equity: float, open_planned_risk: float, portfolio_cap_pct: float) -> float:
    """Personal account buffer room as a fraction of equity (owner confirmed 2026-12-05):
    portfolio cap x equity minus the risk already planned across all open positions, never below zero.
    Fails closed (0.0) on non-positive equity or cap. The caller passes personal config portfolio_cap_pct."""
    if equity is None or equity <= 0 or portfolio_cap_pct is None or portfolio_cap_pct <= 0:
        return 0.0
    room = float(portfolio_cap_pct) / 100.0 * float(equity) - float(open_planned_risk or 0.0)
    return max(0.0, room / float(equity))
