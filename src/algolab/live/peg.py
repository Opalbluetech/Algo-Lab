"""Plan 6.10: bounded peg entry, with top-ups.

An entry is placed as a LIMIT child at the best price on its side, one tick inside the spread, and never beyond
the reference price plus the spread limit. Exits stay MARKET (bot.manage_group).

Anything of a planned entry that is not filled (an unfilled entry, or the rest after a child) is kept as a
REMAINDER in state/peg_remainders.json. Each later cycle, run_topups() sends the remainder through the same gates
and peg as a new entry, until it fills, or its attempts run out (peg_topup_attempts). Remainders survive a restart.

Interpretation (plan 6.10, owner to confirm):
- child size = the remaining lots, capped at peg_bid_fraction (50 %) of the volume at the best level on the
  side we trade. Missing depth gives a child of the remaining lots and logs depth_missing (it does not become
  zero or a refusal).
- the attempts count cycles, not placements: each cycle sends one child (at most peg_max_attempts LIMIT
  placements inside it).
"""
from __future__ import annotations

import asyncio
import logging
import math
from dataclasses import dataclass
from typing import Any, Callable

from algolab.live.adapter import AdapterError
from algolab.ops.state import read_json, write_json

log = logging.getLogger("algolab.peg")
EPS = 1e-9
REMAINDERS = "peg_remainders.json"


@dataclass(frozen=True)
class PegRules:
    tick_size_ticks: int
    bid_fraction: float
    max_attempts: int
    wait_seconds: float
    spread_limit_mult: float
    topup_attempts: int

    @classmethod
    def from_personal(cls, p) -> "PegRules":
        return cls(tick_size_ticks=int(p.peg_tick_size_ticks), bid_fraction=float(p.peg_bid_fraction),
                   max_attempts=int(p.peg_max_attempts), wait_seconds=float(p.peg_wait_seconds),
                   spread_limit_mult=float(p.spread_limit_mult), topup_attempts=int(p.peg_topup_attempts))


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


def child_lots(remaining: float, fraction: float, step: float, vmin: float, best_depth: float | None) -> float | None:
    """The child: the remaining lots, capped at fraction x the best level's volume when depth is known (plan 6.10:
    "at most 50 % of volume at the best price"). Rounded down to the volume step. None when that is below the
    broker minimum (refuse)."""
    target = remaining if best_depth is None else min(remaining, fraction * best_depth)
    lots = round(math.floor(target / step + EPS) * step, 8)
    return lots if lots >= vmin - EPS else None


def remainder_id(rec: dict) -> str:
    """Stable id of one planned entry: the same signal gives the same id on every cycle."""
    return "|".join(str(x) for x in (rec.get("strategy"), rec.get("symbol"), rec.get("side"), rec.get("bar"),
                                     f"{float(rec['entry']):.6f}", rec.get("sl"), rec.get("tp")))


# ---- remainder store ----------------------------------------------------------------------------
def load_remainders() -> list[dict]:
    return read_json(REMAINDERS, [], strict=True)


def save_remainders(items: list[dict]) -> None:
    write_json(REMAINDERS, items)


def _settle(rec: dict, remaining: float, cycles_left: int, group_id, started: bool) -> None:
    """Keep the unfilled rest of this entry, or drop it when nothing is left.
    started: a child has filled, so the entry's group exists (or existed). The group-creating fields are kept so
    a top-up that fills first can open the group (the group is only created on a fill)."""
    rid = rec.get("remainder_id") or remainder_id(rec)
    items = [it for it in load_remainders() if it["id"] != rid]
    if remaining > EPS:
        items.append({"id": rid, "strategy": rec.get("strategy"), "symbol": rec["symbol"], "side": rec["side"],
                      "bar": rec.get("bar"), "lots": round(remaining, 8), "entry": float(rec["entry"]),
                      "sl": float(rec["sl"]), "tp": float(rec["tp"]), "cycles_left": int(cycles_left),
                      "group_id": group_id, "started": bool(started), "ladder": bool(rec.get("ladder")),
                      "htf_low": rec.get("htf_low"), "ltf": rec.get("ltf")})
    save_remainders(items)


# ---- executor -----------------------------------------------------------------------------------
def _refuse(why: str) -> dict:
    return {"ok": False, "why": why}


def make_executor(ad, rules: PegRules | None, magic: int, deviation: int,
                  wait: Callable[[float], Any] | None = None) -> Callable[[dict], Any]:
    """Async entry executor for the Bot. rules=None (personal settings invalid) refuses every entry.
    After each attempt the unfilled rest is kept as a remainder (see module doc)."""
    sleep = wait or asyncio.sleep

    async def child(rec: dict) -> tuple[dict, float]:
        """One child: returns (result, lots filled). Raises AdapterError on an unknown broker state."""
        sym, side = rec["symbol"], rec["side"]
        remaining = float(rec["lots"])
        try:
            spec = await asyncio.to_thread(ad.symbol_info, sym)
            depth = await asyncio.to_thread(ad.best_level_volume, sym, side)
        except AdapterError as e:
            return _refuse(f"peg: broker data unavailable ({e})"), 0.0
        if depth is None:
            log.warning("peg %s %s: depth_missing, child at the remaining size", sym, side)
        digits = int(spec["digits"])
        tick = rules.tick_size_ticks * 10 ** (-digits)
        lots = child_lots(remaining, rules.bid_fraction, float(spec["volume_step"]), float(spec["volume_min"]),
                          depth)
        if lots is None:
            return _refuse("peg: child below the broker minimum volume"), 0.0

        for attempt in range(1, rules.max_attempts + 1):
            t = await asyncio.to_thread(ad.tick, sym)
            bid, ask = float(t["bid"]), float(t["ask"])
            px = peg_price(side, bid, ask, float(rec["entry"]), rules.spread_limit_mult * (ask - bid), tick, digits)
            if px is None:
                return _refuse("peg: best price is beyond the reference price plus spread limit"), 0.0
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
                return ({"ok": True, "ticket": info["position"],
                         "price": info["price"] if info["price"] is not None else order["price"],
                         "volume": info["filled"], "partial": partial}, info["filled"])
            log.info("peg %s %s: placement %d unfilled, repricing", sym, side, attempt)
        return _refuse(f"peg: unfilled after {rules.max_attempts} placements (kept for the next cycle)"), 0.0

    async def execute(rec: dict) -> dict:
        if rules is None:
            return _refuse("peg: personal settings invalid, entries refused (fail closed)")
        sym, side = rec.get("symbol"), rec.get("side")
        if not sym or side not in ("BUY", "SELL") or rec.get("entry") is None:
            return _refuse("peg: signal lacks symbol, side or reference price (fail closed)")
        result, filled = await child(rec)
        cycles = int(rec.get("cycles_left", rules.topup_attempts))
        started = bool(rec.get("started")) or filled > EPS
        _settle(rec, float(rec["lots"]) - filled, cycles, rec.get("group_id"), started)
        return result

    return execute


async def run_topups(bot) -> list[dict]:
    """Once per cycle, before new signals: each remainder uses one attempt and is sent through the Bot's gates and
    the peg. The attempt is written before anything is placed, so a crash cannot grant extra attempts."""
    items = load_remainders()
    if not items:
        return []
    keep = []
    for it in items:
        left = int(it["cycles_left"]) - 1
        if left < 0:
            log.warning("peg remainder %s: attempts used up, not sent", it["id"])
            continue
        keep.append({**it, "cycles_left": left})
    save_remainders(keep)
    out = []
    for it in keep:
        rec = {"strategy": it["strategy"], "symbol": it["symbol"], "bar": it["bar"], "side": it["side"],
               "lots": it["lots"], "entry": it["entry"], "sl": it["sl"], "tp": it["tp"],
               "remainder_id": it["id"], "cycles_left": it["cycles_left"], "group_id": it.get("group_id"),
               "started": it.get("started", False), "ladder": it.get("ladder"), "htf_low": it.get("htf_low"),
               "ltf": it.get("ltf")}
        out.append(await bot.place_remainder(rec))
    return out
