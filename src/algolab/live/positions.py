"""Live position manager for OCL trades.

Broker side: each entry is a market order with a disaster stop (broker_sl) and the fixed target (tp, if any).
Strategy side: the LTF stop, the ATR trail, breakeven and the HTF floor are judged on CLOSED bars, as in
ocl_keylevel.py. This manager closes at market when one of those rules fires.

Each cycle, per tracked position:
  1. Broker no longer holds it: classify the closure from the bars since the last cycle
     (DISASTER / TP / BROKER_CLOSE). No order is sent. P&L is the broker's realised profit.
  2. Otherwise run protect.Trade.on_closed_bar() on each new closed LTF bar. SL or TRAIL closes at market.
  3. The last closed HTF bar closed below the HTF floor: close at market (HTF).

P&L is never estimated: it is the broker's realised profit from the deal history, or None (unknown).
A partial close keeps the position tracked with the remaining volume and retries next cycle.
reconcile() reports broker positions with this project's magic number that are not tracked (orphans).
State is only written after a broker call succeeds. If a close fails, the next cycle re-evaluates the same bar.
"""
from __future__ import annotations

import logging

import pandas as pd

from algolab.framework.protect import Protection, Trade
from algolab.framework.symbol import ForexSymbol
from algolab.framework.timeframe import TimeFrame
from algolab.hilega_milega import atr as atr_series
from algolab.live.adapter import AdapterError, PartialClose
from algolab.ops import alerts

log = logging.getLogger("algolab.positions")


def _mirror_of(side: str) -> int:
    """+1 for BUY, -1 for SELL. A SELL trade is tracked in mirrored prices (see the module note)."""
    return -1 if side == "SELL" else 1


def _broker_side(rec: dict) -> int:
    """The side the broker sees, used to close: +1 for a BUY position, -1 for a SELL position."""
    return _mirror_of(rec.get("side", "BUY"))


def new_record(rec: dict, *, strategy: str, ltf: str, htf: str) -> dict:
    """Build the tracked record from a Bot result that really filled.

    A SELL trade is stored with every price negated. Protect.Trade then runs its BUY rules unchanged, and the
    manager feeds it negated bars, so the same code protects both sides."""
    side = rec.get("side", "BUY")
    m = _mirror_of(side)
    fill = float(rec["fill_price"])
    tp = float(rec["tp"]) if float(rec.get("tp") or 0) > 0 else None
    protect = Protection.from_dict(rec["protect"])
    trade = Trade.open(entry=m * fill, trigger=m * float(rec["trigger"]), htf_sl=m * float(rec["htf_sl"]),
                       broker_sl=m * float(rec["sl"]), tp=None if tp is None else m * tp, p=protect,
                       pip=ForexSymbol(rec["symbol"]).pip)
    delta = TimeFrame(ltf).seconds
    return {
        "ticket": int(rec["ticket"]), "strategy": strategy, "symbol": rec["symbol"], "side": side,
        "entry_index": rec.get("entry_index"),
        "ltf": ltf, "htf": htf, "volume": float(rec["lots"]),
        "protect": protect.to_dict(), "trade": trade.to_dict(),
        "atr_period": int(rec.get("atr_period", 14)),
        # The entry bar is the one that was forming when the signal was made: rec["bar"] + one bar.
        "last_bar": str(pd.Timestamp(rec["bar"]) + pd.Timedelta(seconds=delta)),
        "delta_s": delta,
    }


def new_group_record(rec: dict, *, strategy: str) -> dict:
    """Tracking record for a ladder child. Its exits belong to the position group (live/groups.py), so manage()
    skips it. It stays tracked so reconcile() sees the broker position and flatten() can close it."""
    return {"ticket": int(rec["ticket"]), "strategy": strategy, "symbol": rec["symbol"], "side": rec.get("side", "BUY"),
            "entry_index": rec.get("entry_index"),
            "volume": float(rec["lots"]), "group_id": rec["group_id"],
            "entry": float(rec.get("fill_price") or rec.get("entry") or 0.0)}


def new_plain_record(rec: dict, *, strategy: str, tf: str, hold_bars: int | None = None) -> dict:
    """Tracking record for a plain (non-OCL) strategy. Exits are the broker's stop and target, plus an optional
    time exit (hold_bars). No trail, no breakeven, no HTF floor. The manager's job is to classify the close and
    record P&L, so the trade reaches the journal and the entry gate, and it stops blocking new entries as an orphan.

    hold_bars follows the discovery backtest exactly: the signal is on closed bar i, the entry is at the open of
    bar i+1, and the trade closes at the close of bar i+1+hold_bars (run_bt_loop, `last = start + max_hold`).
    exit_after is the open time of that last bar; the close happens once that bar has closed."""
    tp = float(rec["tp"]) if float(rec.get("tp") or 0) > 0 else None
    delta = TimeFrame(tf).seconds
    signal_bar = pd.Timestamp(rec["bar"])
    exit_after = None
    if hold_bars is not None:
        exit_after = str(signal_bar + pd.Timedelta(seconds=delta * (1 + int(hold_bars))))
    return {
        "kind": "plain", "ticket": int(rec["ticket"]), "strategy": strategy, "symbol": rec["symbol"],
        "entry_index": rec.get("entry_index"),
        "side": rec.get("side", "BUY"), "ltf": tf, "volume": float(rec["lots"]),
        "sl": float(rec["sl"]), "tp": tp, "entry": float(rec["fill_price"]),
        "last_bar": str(signal_bar + pd.Timedelta(seconds=delta)), "delta_s": delta,
        "exit_after": exit_after,
    }


def _event(rec: dict, reason: str, price: float, pnl: float | None) -> dict:
    return {"strategy": rec["strategy"], "entry_index": rec.get("entry_index"), "symbol": rec["symbol"],
            "reason": reason,
            "price": float(price), "ticket": rec["ticket"], "pnl": pnl}


def _realized(ad, ticket: int) -> float | None:
    """Broker realised P&L of a closed position, or None when it cannot be read (recorded as unknown)."""
    try:
        return ad.realized_pnl(int(ticket))
    except AdapterError as e:
        log.error("realised P&L for ticket %s unavailable: %s", ticket, e)
        return None


def _classify(trade: Trade, lows: list[float], highs: list[float], closes: list[float]) -> tuple[str, float]:
    """Closure reason from the bars since the last cycle. Inputs and the returned price are in trade space
    (mirrored for SELL, so the caller converts the price back)."""
    for lo, hi in zip(lows, highs):
        if lo <= trade.broker_sl:
            return "DISASTER", trade.broker_sl
        if trade.tp is not None and hi >= trade.tp:
            return "TP", trade.tp
    last = closes[-1] if closes else trade.entry
    return "BROKER_CLOSE", last


class _StillOpen(Exception):
    """A partial close left the position open. The record keeps its old trade state and is re-evaluated."""


class _DryRunSkip(_StillOpen):
    """DRY_RUN: the close is reported, never sent. The position stays open in the record, so it is
    re-evaluated next cycle (audit H1)."""


def _close_at_market(ad, rec: dict, side: int, magic: int, deviation: int,
                     dry_run: bool = False) -> tuple[float, float | None]:
    """Close the whole position. Returns (fill_price, realised_pnl). Raises _StillOpen after a partial close,
    with rec["volume"] reduced to what is still open. In dry run nothing is sent: raises _DryRunSkip and
    reports the would-be exit (audit H1)."""
    if dry_run:
        log.warning("DRY RUN: would close ticket %s (%s) at market", rec["ticket"], rec["symbol"])
        alerts.send(f"DRY RUN: would close {rec['symbol']} ticket {rec['ticket']} (strategy {rec.get('strategy')}) "
                    f"at market; nothing sent", "WARNING", key=f"dry-exit-{rec['ticket']}", cooldown_min=60)
        raise _DryRunSkip()
    try:
        res = ad.close_position(rec["ticket"], rec["symbol"], side, rec["volume"], magic, deviation)
    except PartialClose as e:
        rec["volume"] = float(e.remaining)
        log.error("ticket %s partially closed; %s lots still open, retrying next cycle", rec["ticket"], e.remaining)
        raise _StillOpen() from e
    return float(res["fill_price"]), _realized(ad, rec["ticket"])


async def _manage_plain(ad, rec: dict, live_pos, lookback: int, magic: int, deviation: int,
                        dry_run: bool = False) -> dict | None:
    """Plain record: the broker holds the stop and target. While it is open, advance the bar marker and apply the
    time exit (exit_after) once its bar has closed. Once the position is gone, classify the close from the bars
    since the last cycle and book the realised P&L."""
    bars = await ad.candles(rec["symbol"], rec["ltf"], lookback)
    closed = bars.iloc[:-1]
    delta = pd.Timedelta(seconds=rec["delta_s"])
    start = pd.Timestamp(rec["last_bar"])
    new = [i for i, t in enumerate(closed.index) if t >= start]
    last_bar = str(closed.index[-1] + delta) if len(closed) else rec["last_bar"]
    if live_pos is not None:
        rec["last_bar"] = last_bar
        if rec.get("exit_after") and len(closed) and closed.index[-1] >= pd.Timestamp(rec["exit_after"]):
            try:
                fill, pnl = _close_at_market(ad, rec, _broker_side(rec), magic, deviation, dry_run)
            except _StillOpen:
                return None                    # partial close: retried next cycle
            return _event(rec, "TIME", fill, pnl)
        return None
    buy = rec["side"] == "BUY"
    sl, tp = rec["sl"], rec["tp"]
    reason, price = "BROKER_CLOSE", (float(closed["close"].iloc[-1]) if len(closed) else rec["entry"])
    for i in new:
        lo, hi = float(closed["low"].iloc[i]), float(closed["high"].iloc[i])
        if buy:
            stop, target = lo <= sl, tp is not None and hi >= tp
        else:
            stop, target = hi >= sl, tp is not None and lo <= tp
        if stop:
            reason, price = "DISASTER", sl
            break
        if target:
            reason, price = "TP", tp
            break
    return _event(rec, reason, price, _realized(ad, rec["ticket"]))


async def _manage_one(ad, rec: dict, live_pos, magic: int, deviation: int, lookback: int,
                      dry_run: bool = False) -> dict | None:
    if rec.get("kind") == "plain":
        return await _manage_plain(ad, rec, live_pos, lookback, magic, deviation, dry_run)
    sym, ltf, htf = rec["symbol"], rec["ltf"], rec["htf"]
    protect = Protection.from_dict(rec["protect"])
    trade = Trade.from_dict(rec["trade"])
    delta = pd.Timedelta(seconds=rec["delta_s"])
    m = _mirror_of(rec.get("side", "BUY"))        # trade space: prices negated for SELL
    side = _broker_side(rec)

    bars = await ad.candles(sym, ltf, lookback)
    closed = bars.iloc[:-1]
    if m > 0:
        highs = [float(x) for x in closed["high"]]
        lows = [float(x) for x in closed["low"]]
        closes = [float(x) for x in closed["close"]]
    else:                                         # SELL: the mirrored chart swaps high and low
        highs = [-float(x) for x in closed["low"]]
        lows = [-float(x) for x in closed["high"]]
        closes = [-float(x) for x in closed["close"]]
    atr_vals = atr_series(highs, lows, closes, period=rec.get("atr_period", 14))
    start = pd.Timestamp(rec["last_bar"])
    positions = [i for i, t in enumerate(closed.index) if t >= start]

    if live_pos is None:
        new = positions
        reason, price = _classify(trade, [lows[i] for i in new], [highs[i] for i in new],
                                  [closes[i] for i in new])
        return _event(rec, reason, m * price, _realized(ad, rec["ticket"]))

    last_bar = rec["last_bar"]
    for pos in positions:
        idx = closed.index[pos]
        reason = trade.on_closed_bar(high=highs[pos], close=closes[pos], atr=atr_vals[pos], p=protect)
        last_bar = str(idx + delta)
        if reason:
            try:
                fill, pnl = _close_at_market(ad, rec, side, magic, deviation, dry_run)
            except _StillOpen:
                return None                  # nothing saved: the same bar is re-evaluated next cycle
            rec["last_bar"], rec["trade"] = last_bar, trade.to_dict()
            return _event(rec, reason, fill, pnl)

    hbars = await ad.candles(sym, htf, 10)
    hclosed = hbars.iloc[:-1]
    if len(hclosed) and m * float(hclosed["close"].iloc[-1]) < trade.htf_sl:
        try:
            fill, pnl = _close_at_market(ad, rec, side, magic, deviation, dry_run)
        except _StillOpen:
            return None
        rec["last_bar"], rec["trade"] = last_bar, trade.to_dict()
        return _event(rec, "HTF", fill, pnl)

    rec["last_bar"], rec["trade"] = last_bar, trade.to_dict()
    return None


async def manage(ad, tracked: dict, *, magic: int, deviation: int, lookback: int = 120,
                 dry_run: bool = False) -> list[dict]:
    """Mutates `tracked` in place. Returns closure events for the strategies to act on.
    A failed candle or close call keeps the position tracked and is retried next cycle."""
    live = {int(p["ticket"]): p for p in ad.positions_by_magic(magic)}
    events: list[dict] = []
    for key in list(tracked):
        rec = tracked[key]
        if "group_id" in rec:                     # group children: exits are decided per group
            continue
        try:
            ev = await _manage_one(ad, rec, live.get(int(rec["ticket"])), magic, deviation, lookback, dry_run)
        except AdapterError as e:
            log.error("position %s: %s (kept tracking; retried next cycle)", key, e)
            continue
        except Exception as e:                    # audit H2: one bad record must not stop the others
            log.exception("position %s could not be managed: %s", key, e)
            alerts.send(f"CRITICAL: position {rec.get('ticket', key)} ({rec.get('strategy', '?')}) could not be "
                        f"managed ({type(e).__name__}: {e}). It stays tracked; the other positions are still managed.",
                        "CRITICAL", key=f"pos-manage-{key}", cooldown_min=15)
            continue
        if ev is not None:
            events.append(ev)
            del tracked[key]
    return events


def reconcile(ad, tracked: dict, *, magic: int) -> list[int]:
    """Tickets that the broker holds for this project's magic number but that are NOT tracked.
    Such a position has no trailing stop or HTF exit. The caller must alert and block new entries."""
    tracked_tickets = {int(r["ticket"]) for r in tracked.values()}
    return sorted(ad.position_tickets(magic) - tracked_tickets)


def flatten_orphans(ad, tracked: dict, *, magic: int, deviation: int, reason: str,
                    dry_run: bool = False) -> list[dict]:
    """Close every broker position with this magic number that nothing tracks (audit C3). Used on a prop
    FAILED or weekend flatten: an orphan must not stay open through a breach. An orphan that cannot be closed
    stays open and raises a CRITICAL alert. Tracked positions are left to flatten()."""
    tracked_tickets = {int(r["ticket"]) for r in tracked.values()}
    events: list[dict] = []
    for pos in ad.positions_by_magic(magic):
        ticket = int(pos["ticket"])
        if ticket in tracked_tickets:
            continue
        rec = {"ticket": ticket, "strategy": "orphan", "symbol": pos["symbol"], "volume": float(pos["volume"])}
        try:
            fill, pnl = _close_at_market(ad, rec, int(pos["side"]), magic, deviation, dry_run)
        except _DryRunSkip:
            continue
        except (AdapterError, _StillOpen) as e:
            log.critical("orphan %s (%s) not closed on %s: %s", ticket, pos["symbol"], reason, e)
            alerts.send(f"CRITICAL: orphan position {ticket} ({pos['symbol']}) could not be closed on {reason}: "
                        f"{e}. It is still open.", "CRITICAL", key=f"orphan-close-{ticket}", cooldown_min=15)
            continue
        events.append(_event(rec, reason, fill, pnl))
    return events


def cancel_pending(ad, *, magic: int, reason: str, dry_run: bool = False) -> list[int]:
    """Cancel every resting (pending) order with this magic number (audit C3). Run on a prop FAILED or weekend
    flatten BEFORE positions are closed, so a resting LIMIT cannot fill during the flatten. Returns the cancelled
    tickets. A listing or cancel that fails leaves the order resting and raises a CRITICAL alert. In dry run
    nothing is sent."""
    cancelled: list[int] = []
    try:
        pending = ad.pending_orders_by_magic(magic)
    except AdapterError as e:
        log.critical("pending orders not listed on %s: %s", reason, e)
        alerts.send(f"CRITICAL: pending orders could not be listed on {reason}: {e}. Resting orders may still "
                    f"fill.", "CRITICAL", key=f"pending-list-{reason}", cooldown_min=15)
        return cancelled
    for order in pending:
        ticket = int(order["ticket"])
        if dry_run:
            log.info("DRY_RUN: pending order %s (%s) would be cancelled on %s", ticket, order["symbol"], reason)
            continue
        try:
            ad.cancel_order(ticket)
        except AdapterError as e:
            log.critical("pending order %s (%s) not cancelled on %s: %s", ticket, order["symbol"], reason, e)
            alerts.send(f"CRITICAL: pending order {ticket} ({order['symbol']}) could not be cancelled on {reason}: "
                        f"{e}. It may still fill.", "CRITICAL", key=f"pending-cancel-{ticket}", cooldown_min=15)
            continue
        cancelled.append(ticket)
    return cancelled


def flatten(ad, tracked: dict, *, magic: int, deviation: int, reason: str, dry_run: bool = False) -> list[dict]:
    """Close every tracked position now (prop-firm rule). Positions the broker already closed are
    recorded as BROKER_CLOSE and dropped. A position that could not be closed stays tracked."""
    live = {int(p["ticket"]): p for p in ad.positions_by_magic(magic)}
    events: list[dict] = []
    for key in list(tracked):
        rec = tracked[key]
        if int(rec["ticket"]) in live:
            side = int(live[int(rec["ticket"])]["side"])
            try:
                fill, pnl = _close_at_market(ad, rec, side, magic, deviation, dry_run)
            except (AdapterError, _StillOpen) as e:
                log.error("flatten %s failed: %s (kept tracking)", key, e)
                continue
            events.append(_event(rec, reason, fill, pnl))
        else:
            entry = float(rec["entry"]) if "entry" in rec else float(rec["trade"]["entry"])
            events.append(_event(rec, "BROKER_CLOSE", entry, _realized(ad, rec["ticket"])))
        del tracked[key]
    return events
