"""Bot: runs a list of strategies, dedupes signals, and places orders only when allowed.

Safety defaults (same as the live pipeline):
  - dry_run=True: signals are reported, nothing is sent to the broker.
  - An error in one strategy or one order is recorded and the others still run.
  - If the open-position count is unknown, no order is placed (fail closed).
  - Each (strategy, symbol, side, bar time) is acted on once. The key is handed to on_seen BEFORE the order,
    so a store that persists it (the live cycle does) also prevents a repeat after a restart. If the key
    cannot be stored, the signal is not traded.
  - on_fill runs immediately after a real fill, before anything else, so the position is recorded the moment it
    exists. If recording fails the fill is still reported (record_error) and the next reconciliation catches it.
  - gate(rec) runs before sizing (e.g. prop-firm rules). A False result skips the signal with a reason.
  - sizer(rec) may return {"skip": reason} to skip with a specific reason, or None for a generic skip.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from typing import Any, Callable

from algolab.framework.strategies import MultiTimeframeStrategy, Strategy
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.framework.symbol import CandleCache

log = logging.getLogger("algolab.bot")
REQUIRED_ORDER_KEYS = ("lots", "sl", "tp")


async def _maybe_await(value):
    return await value if inspect.isawaitable(value) else value


@dataclass
class Bot:
    adapter: Any                                    # Mt5Adapter, or any object with the same methods
    strategies: list[Strategy] = field(default_factory=list)
    dry_run: bool = True
    max_open: int = 3
    magic: int = 0
    deviation: int = 20
    on_signal: Callable[[dict], Any] | None = None  # optional hook (alerts, logging); may be async
    sizer: Callable[[dict], Any] | None = None      # signal -> {"lots", "sl", "tp"} | {"skip": why} | None
    gate: Callable[[dict], tuple[bool, str]] | None = None
    on_fill: Callable[[dict], Any] | None = None    # called right after a real fill; may be async
    entry_executor: Callable[[dict], Any] | None = None   # plan 6.10: places the entry (peg); None = market
    on_seen: Callable[[str], Any] | None = None     # persists a signal key before its order; may be async
    seen: set = field(default_factory=set, repr=False)
    group_factory: Callable[[dict], PositionGroup | None] | None = None   # rec -> the MTF cycle's group, or None
    groups: dict = field(default_factory=dict, repr=False)               # group_id -> PositionGroup
    fills: dict = field(default_factory=dict, repr=False)                # ticket -> broker fill of a group close (A10)

    def add(self, strategy: Strategy) -> "Bot":
        self.strategies.append(strategy)
        return self

    async def _place(self, rec: dict) -> dict:
        if self.gate:
            ok, why = self.gate(rec)
            if not ok:
                return {**rec, "executed": False, "why": why}
        if self.sizer and (rec.get("ladder") or any(k not in rec for k in REQUIRED_ORDER_KEYS)):
            plan = await _maybe_await(self.sizer(rec))
            if isinstance(plan, dict) and "skip" in plan:
                return {**rec, "executed": False, "why": plan["skip"]}
            if not plan:
                return {**rec, "executed": False, "why": "size below broker minimum or invalid stop"}
            rec = {**rec, **plan}
        missing = [k for k in REQUIRED_ORDER_KEYS if k not in rec]
        if missing:
            return {**rec, "executed": False, "why": f"order skipped, missing {missing}"}
        if self.dry_run:
            return {**rec, "executed": False, "why": "dry run"}
        open_now = await self.adapter.open_positions()
        if open_now is None:
            return {**rec, "executed": False, "why": "open positions unknown - failing closed"}
        if open_now >= self.max_open:
            return {**rec, "executed": False, "why": "max open positions reached"}
        if self.entry_executor is not None:
            out = await _maybe_await(self.entry_executor(rec))
            if not out.get("ok"):
                return {**rec, "executed": False, "why": out["why"]}
            res = {k: v for k, v in out.items() if k != "ok"}
        else:
            res = await asyncio.to_thread(self.adapter.market_order, rec["symbol"], rec["side"],
                                          rec["lots"], rec["sl"], rec["tp"],
                                          self.magic, self.deviation)
        return await self._after_fill(rec, res)

    async def _after_fill(self, rec: dict, res: dict) -> dict:
        """Books a real fill: the record, the group. Shared by new entries and top-ups (plan 6.10)."""
        filled = {**rec, "executed": True, **res}
        filled["lots"] = float(res.get("volume") or rec["lots"])     # the volume that actually filled
        if self.on_fill:
            try:
                await _maybe_await(self.on_fill(filled))
            except Exception as e:                  # the fill is real: report it, do not hide it
                log.critical("fill %s recorded with error: %s (reconciliation will check it)",
                             res.get("ticket"), e)
                filled["record_error"] = f"{type(e).__name__}: {e}"
        try:
            group = self.group_factory(rec) if self.group_factory else None
            if group is None and rec.get("group_id") in self.groups:        # a top-up joins its open group
                group = self.groups[rec["group_id"]]
            if group is not None:
                group = self.groups.setdefault(group.group_id, group)
                price = res.get("fill_price", res.get("price"))       # market orders: fill_price; peg: price
                if price is None:
                    raise KeyError("fill price missing from the broker result")
                group.add_fill(ticket=int(res["ticket"]), lots=filled["lots"], price=float(price),
                               stop=rec.get("sl"))                                  # audit A6: the broker stop
                filled["group_id"] = group.group_id
        except Exception as e:                  # the position exists: report, the group check catches it
            log.critical("fill %s not added to its group: %s", res.get("ticket"), e)
            filled["group_error"] = f"{type(e).__name__}: {e}"
        return filled

    async def place_remainder(self, rec: dict) -> dict:
        """Plan 6.10 top-up: the unplaced rest of an entry from an earlier cycle. The same gates and entry
        executor as a new entry, but no sizing: the lots are fixed by the original plan. A ladder remainder
        is added only to its own group, which must still be open (fail closed)."""
        if self.gate:
            ok, why = self.gate(rec)
            if not ok:
                return {**rec, "executed": False, "why": why}
        if self.dry_run:
            return {**rec, "executed": False, "why": "dry run"}
        gid = rec.get("group_id")
        if gid is not None:
            g = self.groups.get(gid)
            # A group that exists must be open. A group that is missing is refused only when a child already
            # filled (it closed). An entry that never filled has no group yet: its first fill creates it, from
            # the context the remainder carries (fail closed when that context is missing).
            if (g is not None and g.closed) or (g is None and rec.get("started")):
                return {**rec, "executed": False, "why": f"top-up refused: group {gid} is not open"}
            if g is None and not (rec.get("ladder") and rec.get("htf_low") is not None and rec.get("ltf")):
                return {**rec, "executed": False, "why": f"top-up refused: group {gid} context missing (fail closed)"}
        open_now = await self.adapter.open_positions()
        if open_now is None:
            return {**rec, "executed": False, "why": "open positions unknown - failing closed"}
        if open_now >= self.max_open:
            return {**rec, "executed": False, "why": "max open positions reached"}
        if self.entry_executor is None:
            return {**rec, "executed": False, "why": "top-up refused: no entry executor (fail closed)"}
        out = await _maybe_await(self.entry_executor(rec))
        if not out.get("ok"):
            return {**rec, "executed": False, "why": out["why"]}
        res = {k: v for k, v in out.items() if k != "ok"}
        return await self._after_fill(rec, res)

    async def manage_group(self, group_id: str, *, high: float, low: float, close: float,
                           atr: float | None) -> str | None:
        """Exit check for one group on the latest bar. Closes every child at the broker when the group
        decides to exit. If a broker close fails, the group is reopened: the children are still live, so the
        group stays open and is checked again next time (fail closed). Returns the exit reason or None."""
        g = self.groups.get(group_id)
        if g is None or g.closed or g.open_lots <= 0:
            return None
        reason = g.intrabar_exit(high=high, low=low) or g.on_closed_bar(high=high, close=close, atr=atr)
        if reason is None:
            return None
        side = 1
        failed = []
        for child in list(g.children):
            try:
                res = await asyncio.to_thread(self.adapter.close_position, child.ticket, g.symbol, side,
                                              child.lots, self.magic, self.deviation)
                if isinstance(res, dict) and res.get("fill_price") is not None:
                    self.fills[child.ticket] = float(res["fill_price"])     # the real exit, not the bar close
                g.children = [c for c in g.children if c.ticket != child.ticket]   # closed: no longer open
            except Exception as e:
                failed.append(child.ticket)
                log.critical("group %s close failed for ticket %s: %s", group_id, child.ticket, e)
        if failed:
            g.reopen()
            return None
        return reason

    async def run_once(self, candle_cache: CandleCache | None = None) -> list[dict]:
        """candle_cache: the cycle's shared fetches (see CandleCache). None = a cache for this call only."""
        results: list[dict] = []
        cache = CandleCache() if candle_cache is None else candle_cache
        for s in self.strategies:
            try:
                if isinstance(s, MultiTimeframeStrategy) or getattr(s, "uses_frames", False):
                    frames = {tf: await cache.get(self.adapter, s.symbol, tf, s.count)
                              for tf in s.timeframes}
                    sig = s.signal_frames(frames)
                    df = frames[s.timeframes[-1]]       # bar identity comes from the lower timeframe
                else:
                    df = await cache.get(self.adapter, s.symbol, s.timeframe, s.count)
                    sig = s.signal(df)
            except Exception as e:                      # one broken strategy must not stop the rest
                log.error("strategy %s failed: %s", s.name, e)
                results.append({"strategy": s.name, "error": f"{type(e).__name__}: {e}"})
                continue
            sigs = sig if isinstance(sig, list) else [sig]
            for one in sigs:
                if not one:
                    continue
                bar = str(df.index[-2]) if len(df) >= 2 else str(df.index[-1])
                key = f"{s.name}|{s.symbol.name}|{one['side']}|{bar}"
                if one.get("order_key"):                # ladder orders: one key per order on the same bar
                    key += f"|{one['order_key']}"
                # One setup, one order: two strategies on the same symbol, side and bar (and, for a ladder child,
                # the same order_key) are the same trade. Found by the e2e replay: seq_ocl_sell_fail_top and
                # _bottom both fired. Distinct ladder children of one strategy have distinct order_keys.
                setup = f"setup|{s.symbol.name}|{one['side']}|{bar}" + (
                    f"|{one['order_key']}" if one.get("order_key") else "")
                if key in self.seen:
                    continue
                if setup and setup in self.seen:
                    log.warning("signal %s skipped: the same setup was already acted on (%s)", key, setup)
                    continue
                keys = [key] + ([setup] if setup else [])
                self.seen.update(keys)                  # marked before acting: no duplicate orders on retry
                try:
                    if self.on_seen:
                        for k in keys:
                            await _maybe_await(self.on_seen(k))
                except Exception as e:
                    log.critical("signal %s not traded: could not persist its key (%s)", key, e)
                    self.seen.difference_update(keys)
                    results.append({"strategy": s.name, "symbol": s.symbol.name, "executed": False,
                                    "error": f"key not persisted: {type(e).__name__}: {e}"})
                    continue

                entry_index = getattr(s, "entry_index", None)   # which framework.json entry (two may share a name)
                rec = {"strategy": s.name, "symbol": s.symbol.name, "bar": bar, "entry_index": entry_index, **one}
                try:
                    rec = await self._place(rec)
                except Exception as e:                  # an order error must not stop the other signals
                    log.error("order for %s failed: %s", key, e)
                    rec = {"strategy": s.name, "symbol": s.symbol.name, "bar": bar, "entry_index": entry_index, **one,
                           "executed": False, "error": f"{type(e).__name__}: {e}"}
                if self.on_signal:
                    try:
                        await _maybe_await(self.on_signal(rec))
                    except Exception as e:
                        log.error("signal hook failed for %s: %s", key, e)
                results.append(rec)
        return results
