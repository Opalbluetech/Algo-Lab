"""Plan 6.10: bounded peg entry. An entry is placed as a LIMIT child at the best price on its side, one tick inside
the spread, and never beyond the reference price plus the spread limit. Exits stay MARKET (bot.manage_group).

Pure rules first (peg_price, child_lots), then the executor the Bot calls for each entry. The executor returns a
fill dict the Bot records, or {"ok": False, "why"} when the entry is refused or unfilled. A failed cancel or an
unknown broker state raises AdapterError: the Bot's caller reports it and the next cycle reconciles.

Interpretation (plan 6.10, owner to confirm):
- child size = planned lots x peg_bid_fraction, capped by the volume at the best level when depth is known.
  Missing depth keeps the planned child size and logs depth_missing (it does not become zero or a refusal).
- one child per signal per cycle. The rest of the planned size is not placed. A signal key is not retried, so
  an unfilled entry is not re-sent on a later cycle.
"""
from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from typing import Any, Callable

from algolab.live.adapter import AdapterError

log = logging.getLogger("algolab.peg")
EPS = 1e-9


@dataclass(frozen=True)
class PegRules:
    tick_size_ticks: int
    bid_fraction: float
    max_attempts: int
    wait_seconds: float
    spread_limit_mult: float

    @classmethod
    def from_personal(cls, p) -> "PegRules":
        return cls(tick_size_ticks=int(p.peg_tick_size_ticks), bid_fraction=float(p.peg_bid_fraction),
                   max_attempts=int(p.peg_max_attempts), wait_seconds=float(p.peg_wait_seconds),
                   spread_limit_mult=float(p.spread_limit_mult))


def peg_price(side: str, bid: float, ask: float, reference: float, spread_limit: float, tick: float,
              digits: int) -> float | None:
    """BUY: bid + one tick, or the bid when that reaches the ask. Never above reference + spread_limit.
    SELL mirrors it. None when the price would be beyond that cap (refuse, fail closed)."""
    if side == "BUY":
        px = bid + tick
        if px >= ask:
            px = bid
        px = round(px, digits)
        return px if px <= round(reference + spread_limit, digits) + EPS else None
    if side == "SELL":
        px = ask - tick
        if px <= bid:
            px = ask
        px = round(px, digits)
        return px if px >= round(reference - spread_limit, digits) - EPS else None
    raise ValueError(f"side must be BUY or SELL, got {side!r}")


def child_lots(planned: float, fraction: float, step: float, vmin: float, best_depth: float | None) -> float | None:
    """The child: planned x fraction, capped by the best level's volume when depth is known, rounded down to the
    volume step. None when that is below the broker minimum (refuse)."""
    target = planned * fraction
    if best_depth is not None:
        target = min(target, best_depth)
    lots = math.floor(target / step + EPS) * step
    lots = round(lots, 8)
    return lots if lots >= vmin - EPS else None


def _refuse(why: str) -> dict:
    return {"ok": False, "why": why}


def make_executor(ad, rules: PegRules | None, magic: int, deviation: int,
                  wait: Callable[[float], Any] | None = None) -> Callable[[dict], Any]:
    """Async entry executor for the Bot. rules=None (personal settings invalid) refuses every entry."""
    sleep = wait or asyncio.sleep

    async def execute(rec: dict) -> dict:
        if rules is None:
            return _refuse("peg: personal settings invalid, entries refused (fail closed)")
        sym, side = rec.get("symbol"), rec.get("side")
        reference = rec.get("entry")
        if not sym or side not in ("BUY", "SELL") or reference is None:
            return _refuse("peg: signal lacks symbol, side or reference price (fail closed)")
        try:
            spec = await asyncio.to_thread(ad.symbol_info, sym)
            depth = await asyncio.to_thread(ad.best_level_volume, sym, side)
        except AdapterError as e:
            return _refuse(f"peg: broker data unavailable ({e})")
        if depth is None:
            log.warning("peg %s %s: depth_missing, child at planned size", sym, side)
        digits = int(spec["digits"])
        tick = rules.tick_size_ticks * 10 ** (-digits)
        lots = child_lots(float(rec["lots"]), rules.bid_fraction, float(spec["volume_step"]),
                          float(spec["volume_min"]), depth)
        if lots is None:
            return _refuse("peg: child below the broker minimum volume")

        for attempt in range(1, rules.max_attempts + 1):
            t = await asyncio.to_thread(ad.tick, sym)
            bid, ask = float(t["bid"]), float(t["ask"])
            px = peg_price(side, bid, ask, float(reference), rules.spread_limit_mult * (ask - bid), tick, digits)
            if px is None:
                return _refuse("peg: best price is beyond the reference price plus spread limit")
            order = await asyncio.to_thread(ad.limit_order, sym, side, lots, px, float(rec["sl"]),
                                            float(rec["tp"]), magic, deviation)
            await sleep(rules.wait_seconds)
            info = await asyncio.to_thread(ad.order_fill, order["order"])
            if info["state"] == "PENDING":
                # Reprice only after a clean cancel. A failed cancel raises (state unknown, nothing else is sent).
                await asyncio.to_thread(ad.cancel_order, order["order"])
                info = await asyncio.to_thread(ad.order_fill, order["order"])
            if info["filled"] > EPS:
                if info["position"] is None:
                    raise AdapterError(f"peg {sym}: order {order['order']} filled with no position id: "
                                       "state unknown, check positions")
                partial = info["filled"] < lots - EPS
                if partial:
                    log.warning("peg %s %s: partial fill %.2f of %.2f, stopped", sym, side, info["filled"], lots)
                return {"ok": True, "ticket": info["position"],
                        "price": info["price"] if info["price"] is not None else order["price"],
                        "volume": info["filled"], "partial": partial}
            log.info("peg %s %s: placement %d unfilled, repricing", sym, side, attempt)
        return _refuse(f"peg: unfilled after {rules.max_attempts} placements (not retried this signal)")

    return execute
