"""Position groups across cycles (plan 6.6 wiring). The runner builds a new Bot every cycle, so the groups
are stored here between cycles and their exits are checked on every cycle.

- load/save: the groups file (open groups only).
- sync: drop child tickets that flatten() already closed and groups left with no children.
- manage: exit check per group on its last closed LTF bar. Children the broker already closed are recorded as
  BROKER_CLOSE. The group closes its children through Bot.manage_group, which reopens on a failed close.
"""
from __future__ import annotations

import copy
import logging
import math

from algolab.backtest.engine import atr as atr_series
from algolab.framework.bot import Bot
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.framework.symbol import CandleCache, ForexSymbol
from algolab.framework.timeframe import TimeFrame
from algolab.live import positions
from algolab.live.adapter import AdapterError
from algolab.ops import alerts

log = logging.getLogger("algolab.groups")
GROUPS_STATE = "framework_groups.json"
# Same count as the seq strategies' default fetch, so the cycle's shared CandleCache serves both with one call.
# The trail ATR is a rolling mean over its period, so the last bar's value does not depend on the extra history.
GROUP_BARS = 300


def load(read_json) -> dict:
    """read_json must be strict (ops.state.read_json with strict=True): a corrupt groups file must raise
    StateCorrupt. Loading it as empty (audit A2) would drop the exit management of open groups, and the next
    save would overwrite the file."""
    raw = read_json(GROUPS_STATE, {}) or {}
    return {gid: PositionGroup.from_dict(d) for gid, d in raw.items()}


def save(write_json, groups: dict) -> None:
    write_json(GROUPS_STATE, {gid: g.to_dict() for gid, g in groups.items() if not g.closed})


def sync(groups: dict, tracked: dict) -> list[str]:
    """Remove children that are no longer tracked (flatten() closed them and already recorded the events),
    and drop groups with no children left. Returns the dropped group ids."""
    tracked_tickets = {int(r["ticket"]) for r in tracked.values()}
    dropped = []
    for gid, g in list(groups.items()):
        g.children = [c for c in g.children if c.ticket in tracked_tickets]
        if not g.children:
            del groups[gid]
            dropped.append(gid)
    return dropped


async def manage(ad, groups: dict, tracked: dict, *, magic: int, deviation: int,
                 dry_run: bool = False, candle_cache: CandleCache | None = None) -> list[dict]:
    """Exit checks for every open group. Mutates groups and tracked. Returns the closure events.
    Audit H2: a group that fails is reported and kept; the other groups are still checked."""
    live = {int(p["ticket"]) for p in ad.positions_by_magic(magic)}
    events: list[dict] = []
    cache = CandleCache() if candle_cache is None else candle_cache
    for gid, g in list(groups.items()):
        if g.closed:
            continue
        try:
            events += await _manage_one_group(ad, groups, gid, g, tracked, live, magic, deviation, dry_run, cache)
        except Exception as e:
            log.exception("group %s could not be managed: %s", gid, e)
            alerts.send(f"CRITICAL: {g.symbol} group {gid} could not be managed ({type(e).__name__}: {e}). "
                        f"It stays open; the other groups are still managed.",
                        "CRITICAL", key=f"group-manage-{gid}", cooldown_min=15)
    return events


def _exit_price(ad, ticket: int) -> float | None:
    """The broker's exit price of a closed position, or None when it cannot be read (audit A10)."""
    try:
        return ad.closed_price(int(ticket))
    except AdapterError as e:
        log.error("exit price for ticket %s unavailable: %s", ticket, e)
        return None


def _exit_event(strategy: str, symbol: str, ticket: int, reason: str, price: float, source: str,
                pnl: float | None) -> dict:
    """source says where the price came from: "fill" (the close order's fill), "deal" (the broker's closing
    deal) or "bar_close" (neither was known; the last closed bar's close stands in for it)."""
    ev = positions._event({"ticket": ticket, "strategy": strategy, "symbol": symbol}, reason, price, pnl)
    ev["price_source"] = source
    return ev


async def _manage_one_group(ad, groups: dict, gid: str, g, tracked: dict, live: set, magic: int,
                            deviation: int, dry_run: bool, cache: CandleCache) -> list[dict]:
    events: list[dict] = []
    strategy = gid.split("|", 1)[0]
    df = await cache.get(ad, ForexSymbol(g.symbol), TimeFrame(g.ltf), GROUP_BARS)   # before any state changes
    closed = df.iloc[:-1]                                # the last row is still forming
    last = closed.iloc[-1]
    bar_close = float(last["close"])
    for c in list(g.children):                           # closed at the broker outside this bot
        if c.ticket not in live:
            tracked.pop(str(c.ticket), None)
            g.children = [x for x in g.children if x.ticket != c.ticket]
            exit_px = _exit_price(ad, c.ticket)
            price, source = (exit_px, "deal") if exit_px is not None else (bar_close, "bar_close")
            events.append(_exit_event(strategy, g.symbol, c.ticket, "BROKER_CLOSE", price, source,
                                      positions._realized(ad, c.ticket)))
    if not g.children:
        g.closed = True
        del groups[gid]
        return events
    a = atr_series(closed, g.atr_period).iloc[-1]
    atr = float(a) if a is not None and math.isfinite(float(a)) and float(a) > 0 else None
    if atr is None and g.be_armed:
        # Exits never refuse on missing data: the soft stop and the broker disaster stop still apply. The trail
        # just cannot move this bar, so say so (the last trail value stays in force).
        alerts.send(f"{g.symbol} group {gid}: ATR unavailable, trail not advanced this cycle "
                    f"(soft stop and disaster stop still active)", "WARNING",
                    key=f"group-atr-{gid}", cooldown_min=30)
    if dry_run:
        # DRY_RUN (audit H1): evaluate the exit on a copy. Nothing is closed and the group is unchanged.
        probe = copy.deepcopy(g)
        why = probe.intrabar_exit(high=float(last["high"]), low=float(last["low"])) or \
            probe.on_closed_bar(high=float(last["high"]), close=float(last["close"]), atr=atr)
        if why:
            log.warning("DRY RUN: group %s would exit (%s); nothing sent", gid, why)
            alerts.send(f"DRY RUN: {g.symbol} group would exit ({why}); nothing sent", "WARNING",
                        key=f"dry-group-{gid}", cooldown_min=60)
        return events
    before = {c.ticket: c.price for c in g.children}
    bot = Bot(adapter=ad, magic=magic, deviation=deviation, groups={gid: g}, dry_run=dry_run)
    reason = await bot.manage_group(gid, high=float(last["high"]), low=float(last["low"]),
                                    close=float(last["close"]), atr=atr)
    for ticket in set(before) - {c.ticket for c in g.children}:
        tracked.pop(str(ticket), None)
        fill = bot.fills.get(ticket)
        price, source = (fill, "fill") if fill is not None else (bar_close, "bar_close")
        events.append(_exit_event(strategy, g.symbol, ticket, reason, price, source,
                                  positions._realized(ad, ticket)))
    if g.closed:
        del groups[gid]
    return events
