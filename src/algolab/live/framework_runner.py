"""Connects the framework Bot to the live pipeline (run every 5 minutes with --framework).

One run, in order:
  1. Prop rules (if enabled): update the account state from equity, and flatten if FAILED or weekend.
  2. Manage open framework positions: close-based LTF stop, ATR trail, HTF floor (positions.py).
  3. Reconcile: a position the broker holds for this magic number but nothing tracks blocks NEW entries
     and raises a CRITICAL alert until it is resolved.
  4. Build the Bot. Restore each multi-timeframe strategy's saved state and the signal keys already traded.
  5. Apply closure events to the strategies (retry ladder or pattern finished).
  6. Run the Bot: new entries. Each fill is recorded at once (tracked position + journal). Prop rules gate
     each entry and cap its size. Volume is snapped to the broker's step; margin is checked first.
  7. Save strategy state, tracked positions, prop state and the traded-signal keys.

It runs only after the pipeline's guard() has passed. It uses DRY_RUN from the profile, so nothing reaches
the broker unless DRY_RUN=false. The framework is OFF by default (config/framework.json "enabled": false).
"""
from __future__ import annotations

import json
import logging
import math
import weakref
from datetime import datetime

from algolab.framework import Bot, ForexSymbol, TimeFrame
from algolab.framework import matrix
from algolab.framework.prop import FAILED, session_open, PROP_CONFIG, PROP_STATE, PropGuard, guard_from_config, utc_naive
from algolab.framework.personal import PersonalError, PersonalRules, load_personal
from algolab.framework.protect import Protection
from algolab.framework.symbol import CandleCache
from algolab.framework.strategies import MultiTimeframeStrategy
from algolab.framework.strategies import registry
from algolab.framework.strategies.ladder.book import LotSpec, personal_buffer_room
from algolab.framework.strategies.ladder.group import PositionGroup
from algolab.framework.strategies.ladder.tree import symbol_allocation_pct
from algolab.framework.strategies.seq.strategies import AtrCache, LadderContext, SeqStrategy
from algolab.live import groups as groupstore
from algolab.live import positions
from algolab.live import peg
from algolab.live.adapter import AdapterError
from algolab.live.sizing import lots_for_stop, matrix_risk_factor, quote_to_account_rate, scaled_lots
from algolab.ops import alerts, journal, news_scraper
from algolab.ops.state import now_utc, read_json, write_json
from algolab.profile import ROOT

log = logging.getLogger("algolab.framework")
STRATEGY_STATE = "framework_strategies.json"
POSITIONS_STATE = "framework_positions.json"
SEEN_STATE = "framework_seen.json"
SEEN_KEEP = 2000                      # traded-signal keys kept (about a month at this frequency)
DEFAULT_MAX_MARGIN_USE = 0.5          # never commit more than this share of free margin to one order
PERSONAL_CONFIG = ROOT / "config" / "risk.json"


def load_config() -> dict:
    return json.loads((ROOT / "config" / "framework.json").read_text())


def load_prop_config() -> dict:
    if not PROP_CONFIG.exists():
        return {"enabled": False}
    return json.loads(PROP_CONFIG.read_text())


def _snap_volume(lots: float, info: dict) -> float:
    """Round DOWN to the broker's volume step (never above the risk budget), then clamp to the broker's max."""
    step = float(info.get("volume_step") or 0.01)
    snapped = math.floor(lots / step + 1e-9) * step
    vmax = float(info.get("volume_max") or snapped)
    return round(min(snapped, vmax), 8)


def _ladder_plan(ad, rec: dict, info: dict, guard, max_margin_use: float, *, entry: float, equity: float,
                 account_ccy: str, now, exposure=None, news=(), max_lots: float | None = None):
    """Sizer for a ladder child (plan 6.5). The ladder book already sized the lots and placed the broker stop
    at the HTF low. This checks the volume floor and the margin share, and under prop the flat rules (6.7)
    with the planned stop risk of the child order (lots x distance to the HTF low)."""
    lots = float(rec["lots"])
    if not lots > 0 or lots < float(info["volume_min"]):
        return None
    if max_lots is not None and lots > float(max_lots) + 1e-9:
        # Audit A3: the framework max_lots caps every order, ladder children included (fail closed).
        return {"skip": f"lots {lots:g} above max_lots {float(max_lots):g} (fail closed)"}
    if guard is not None:
        open_risk, open_lots, n_open = exposure()
        rate = quote_to_account_rate(ad, rec["symbol"], account_ccy)
        if rate is None:
            return {"skip": "no account conversion pair for ladder risk (fail closed)"}
        risk = abs(entry - float(rec["sl"])) * lots * float(info["contract_size"]) * rate
        ok, why = guard.check_entry(now, equity, n_open, risk, symbol=rec["symbol"],
                                    open_risk=open_risk, open_lots=open_lots, news_windows=news)
        if not ok:
            return {"skip": why}
    try:
        margin = ad.margin_for(rec["symbol"], rec["side"], lots)
        free = ad.free_margin()
    except AdapterError as e:
        return {"skip": f"margin unknown (fail closed): {e}"}
    if margin > free * max_margin_use:
        return {"skip": f"margin {margin:.2f} exceeds {max_margin_use:.0%} of free margin {free:.2f}"}
    return {"lots": lots, "sl": round(float(rec["sl"]), info["digits"]), "tp": 0.0}


def make_sizer(ad, equity: float, cfg: dict, account_ccy: str = "USD",
               guard: PropGuard | None = None, now: datetime | None = None, exposure=None, news=(), caps=None,
               matrix_scaling: bool = True, slots: int | None = None):
    """Lots from the risk budget, risk converted to account currency, and prop limits applied.

    Structural stop (OCL, sl_price): the broker stop LEVEL is kept, distance measured from the live price,
    and the target is recomputed as target_rr x (live price - HTF floor).
    Distance-based stops (scalp, engulfing): the distance is kept and the level is placed from the live price.
    Lots are snapped to the broker's volume step. Margin for the order must fit within max_margin_use of free
    margin, or the signal is skipped. A returned {"skip": reason} tells the Bot why no order was sent."""
    max_margin_use = float(cfg.get("max_margin_use", DEFAULT_MAX_MARGIN_USE))

    def sizer(rec: dict):
        sym = rec["symbol"]
        info = ad.symbol_info(sym)
        t = ad.tick(sym)
        sign = 1 if rec["side"] == "BUY" else -1
        entry = t["ask"] if sign > 0 else t["bid"]

        atr = rec.get("atr")
        max_sp = rec.get("max_spread_atr", cfg.get("max_spread_atr"))
        if atr and max_sp is not None and (t["ask"] - t["bid"]) > float(max_sp) * float(atr):
            log.info("[%s] spread %.5f too wide for ATR %.5f; skipped", sym, t["ask"] - t["bid"], atr)
            return {"skip": "spread too wide for ATR"}

        if rec.get("ladder"):
            return _ladder_plan(ad, rec, info, guard, max_margin_use, entry=entry, equity=equity,
                                account_ccy=account_ccy, now=now, exposure=exposure, news=news,
                                max_lots=cfg.get("max_lots"))

        # N x M matrix: risk per trade shrinks with the number of live matrix slots (docs plan section 6).
        factor = matrix_risk_factor(matrix.active_slots(cfg) if slots is None else slots, matrix_scaling)
        seq_stop = "sizing_stop" in rec              # seq_* signals: the stop distance is the sizing stop (6.4)
        if seq_stop:
            if rec["sizing_stop"] is None:
                return {"skip": "no sizing stop (no ATR or HTF low): fail closed"}
            sl_dist = float(rec["sizing_stop"])
            tp_dist = None
            sl = entry - sign * sl_dist
        elif rec.get("sl_price") is not None:
            sl = float(rec["sl_price"])
            sl_dist = sign * (entry - sl)
            if rec.get("tp_dist") is not None and rec.get("htf_sl") is not None:
                tp_dist = float(rec["target_rr"]) * sign * (entry - float(rec["htf_sl"]))
            else:
                tp_dist = None
        else:
            sl_dist = float(rec["sl_dist"])
            tp_dist = float(rec["tp_dist"]) if rec.get("tp_dist") is not None else None
            sl = entry - sign * sl_dist
        if not sl_dist > 0:
            return None

        rate = quote_to_account_rate(ad, sym, account_ccy)
        if rate is None:
            log.warning("[%s] no %s conversion pair; trade skipped (fail closed)", sym, account_ccy)
            return {"skip": f"no {account_ccy} conversion pair"}
        risk_per_lot = sl_dist * info["contract_size"] * rate
        if seq_stop:
            cap = min(float(cfg["max_lots"]), float(info.get("volume_max") or cfg["max_lots"]))
            lots, why = lots_for_stop(equity, float(cfg["risk_per_trade"]) * factor, sl_dist, rate,
                                      float(info["contract_size"]), float(info.get("volume_step") or 0.01),
                                      float(info["volume_min"]), cap)
            if why:
                return {"skip": why}
        else:
            lots, why = scaled_lots(equity, float(cfg["risk_per_trade"]), risk_per_lot, float(cfg["max_lots"]),
                                    info, factor)
            if why:
                return {"skip": why}
        if guard is not None:
            open_risk, open_lots, n_open = exposure()
            lots = min(lots, _snap_volume(
                guard.max_lots_for(equity, risk_per_lot, open_lots=open_lots, open_risk=open_risk), info))
            ok, why = guard.check_entry(now, equity, n_open, lots * risk_per_lot, symbol=sym,
                                        open_risk=open_risk, open_lots=open_lots, news_windows=news)
            if not ok:
                return {"skip": why}
        if caps is not None and lots >= info["volume_min"]:
            ok, why = caps(sym, lots, lots * risk_per_lot)            # audit A4/A7: personal caps, live
            if not ok:
                return {"skip": why}
        if lots < info["volume_min"]:
            return None                                  # Bot reports "size below broker minimum"

        try:
            margin = ad.margin_for(sym, rec["side"], lots)
            free = ad.free_margin()
        except AdapterError as e:
            return {"skip": f"margin unknown (fail closed): {e}"}
        if margin > free * max_margin_use:
            return {"skip": f"margin {margin:.2f} exceeds {max_margin_use:.0%} of free margin {free:.2f}"}

        digits = info["digits"]
        return {"lots": lots,
                "sl": round(sl, digits),
                "tp": round(entry + sign * tp_dist, digits) if tp_dist is not None else 0.0}
    return sizer


def _key(strategy_name: str, symbol: str) -> str:
    return f"{strategy_name}:{symbol}"


def open_planned_risk(ad, groups: dict, account_ccy: str, symbol: str | None = None) -> float:
    """Account-currency risk planned by the open ladder groups: lots x distance to the HTF low x contract size
    x rate. If any conversion is unknown the total is infinite, so the buffer room is zero (fail closed)."""
    total = 0.0
    for g in groups.values():
        if g.open_lots <= 0 or (symbol is not None and g.symbol != symbol):
            continue
        # Audit A6: each child is priced at its broker stop (lots x (entry - stop)), not at the HTF low.
        dist = g.planned_loss_distance
        if dist is None:
            log.error("open risk of %s unknown: a child has no broker stop (fail closed)", g.group_id)
            return float("inf")
        try:
            rate = quote_to_account_rate(ad, g.symbol, account_ccy)
            size = float(ad.symbol_info(g.symbol)["contract_size"])
        except AdapterError as e:
            log.error("open risk of %s unknown (fail closed): %s", g.group_id, e)
            return float("inf")
        if rate is None:
            log.error("no %s conversion for %s: open risk unknown (fail closed)", account_ccy, g.symbol)
            return float("inf")
        total += dist * size * rate
    return total


def run_gates(checks) -> tuple[bool, str]:
    """Run entry checks in order; the first failure is returned. No checks means the entry passes."""
    for check in checks:
        ok, why = check()
        if not ok:
            return False, why
    return True, "ok"


def _record_risk(ad, rec: dict, account_ccy: str) -> float:
    """Account-currency stop risk of one tracked plain or OCL position (entry to broker stop). Group children
    are priced by their group (open_planned_risk). Unknown conversion gives infinity (fail closed)."""
    if rec.get("group_id") is not None:
        return 0.0
    if "sl" in rec:
        entry, stop = float(rec["entry"]), float(rec["sl"])
    else:
        trade = rec.get("trade") or {}
        if "broker_sl" not in trade or "entry" not in trade:
            return float("inf")
        entry, stop = float(trade["entry"]), float(trade["broker_sl"])     # mirrored: distance is unchanged
    try:
        rate = quote_to_account_rate(ad, rec["symbol"], account_ccy)
        size = float(ad.symbol_info(rec["symbol"])["contract_size"])
    except AdapterError as e:
        log.error("open risk of %s unknown (fail closed): %s", rec.get("ticket"), e)
        return float("inf")
    if rate is None:
        return float("inf")
    return abs(entry - stop) * float(rec["volume"]) * size * rate


def _planned_risk_money(ad, symbol: str, entry: float, stop: float, lots: float, account_ccy: str) -> float | None:
    """Account-currency loss planned at the stop: |entry - stop| x lots x contract size x rate. The unit of R in the
    journal (audit A5). None when the conversion or the spec is unknown (the journal then keeps no R)."""
    try:
        rate = quote_to_account_rate(ad, symbol, account_ccy)
        size = float(ad.symbol_info(symbol)["contract_size"])
    except (AdapterError, KeyError, TypeError, ValueError):
        return None
    if rate is None:
        return None
    return abs(float(entry) - float(stop)) * float(lots) * size * rate


def open_exposure(ad, tracked: dict, groups: dict, account_ccy: str,
                  symbol: str | None = None) -> tuple[float, float, int]:
    """(open stop risk, open lots, open position count) for the prop rules. Counts every tracked position.
    With symbol, only that instrument (the personal per-symbol caps, audit A4)."""
    risk = open_planned_risk(ad, groups, account_ccy, symbol=symbol)
    recs = [r for r in tracked.values() if symbol is None or r.get("symbol") == symbol]
    if risk == float("inf"):
        return risk, 0.0, len(recs)
    lots = 0.0
    for rec in recs:
        lots += float(rec.get("volume") or 0.0)
        risk += _record_risk(ad, rec, account_ccy)
    return risk, lots, len(recs)


def personal_entry_check(ad, tracked: dict, groups: dict, account_ccy: str, equity: float, personal: PersonalRules,
                         symbol: str, lots: float, risk_money: float | None) -> tuple[bool, str]:
    """Personal account caps on ONE new order, checked against the exposure open at this moment (audit A4, A7).
    - portfolio (the buffer room, live): open planned risk + this order <= portfolio_cap_pct of equity
    - per symbol: the same for this instrument <= per_symbol_cap_pct of equity
    - max_open_lots_per_instrument (null = not set): open lots on the instrument + this order <= the cap
    Called for every order, so an order placed earlier in the same cycle already counts. Unknown open risk or
    an unknown conversion blocks the order (fail closed)."""
    if risk_money is None or not math.isfinite(risk_money):
        return False, "order risk unknown (no account conversion or spec): fail closed"
    open_risk, _, _ = open_exposure(ad, tracked, groups, account_ccy)
    if not math.isfinite(open_risk):
        return False, "open risk unknown (fail closed)"
    portfolio_cap = personal.portfolio_cap_pct / 100.0 * equity
    if open_risk + risk_money > portfolio_cap + 1e-6:
        return False, (f"buffer room used: open risk {open_risk:.2f} + this order {risk_money:.2f} exceeds the "
                       f"portfolio cap {portfolio_cap:.2f} ({personal.portfolio_cap_pct:g}% of equity)")
    sym_risk, sym_lots, _ = open_exposure(ad, tracked, groups, account_ccy, symbol=symbol)
    if not math.isfinite(sym_risk):
        return False, f"open risk of {symbol} unknown (fail closed)"
    sym_cap = personal.per_symbol_cap_pct / 100.0 * equity
    if sym_risk + risk_money > sym_cap + 1e-6:
        return False, (f"per-symbol risk cap: {symbol} open {sym_risk:.2f} + this order {risk_money:.2f} exceeds "
                       f"{sym_cap:.2f} ({personal.per_symbol_cap_pct:g}% of equity)")
    if personal.max_open_lots_per_instrument is not None:
        cap = float(personal.max_open_lots_per_instrument)
        if sym_lots + lots > cap + 1e-9:
            return False, (f"max_open_lots_per_instrument: {symbol} open {sym_lots:g} + this order {lots:g} "
                           f"exceeds {cap:g} lots")
    return True, "ok"


def _ladder_context(ad, symbol: str, personal: PersonalRules, equity: float, account_ccy: str,
                    allocation_pct: float, buffer_room: float, max_lots: float | None = None, *,
                    atr_multiplier: float) -> LadderContext | None:
    """The ladder inputs for one symbol, from the broker spec and the personal settings. None when the
    conversion rate is unknown: the strategy is then not run for that symbol (fail closed)."""
    rate = quote_to_account_rate(ad, symbol, account_ccy)
    if rate is None:
        log.warning("[%s] no %s conversion pair; ladder not run for this symbol", symbol, account_ccy)
        return None
    info = ad.symbol_info(symbol)
    if not info.get("volume_max"):
        # A missing maximum would cap every order at zero and drop each entry silently. Fail closed, loudly.
        log.error("[%s] volume_max unknown; ladder not run for this symbol (fail closed)", symbol)
        return None
    # Audit A3: the framework max_lots is a cap too, not only the broker maximum.
    cap = float(info["volume_max"]) if max_lots is None else min(float(info["volume_max"]), float(max_lots))
    spec = LotSpec(contract_size=float(info["contract_size"]), lot_step=float(info.get("volume_step") or 0.01),
                   min_lot=float(info["volume_min"]), max_lots=cap, rate=rate)
    return LadderContext(equity=equity, spec=spec, allocation_pct=allocation_pct, atr_multiplier=atr_multiplier,
                         aggressive_share=personal.aggressive_share_pct / 100.0,
                         loss_ceiling=personal.per_cycle_loss_ceiling_pct / 100.0,
                         per_order_cap=personal.per_order_max_loss_pct / 100.0, buffer_room=buffer_room)


def make_group_factory(cfg: dict, personal: PersonalRules | None, groups: dict):
    """rec -> the position group of a ladder fill (created once per group_id, then reused)."""
    def factory(rec: dict):
        gid = rec.get("group_id")
        if gid is None or not rec.get("ladder"):
            return None
        if gid in groups:
            return groups[gid]
        sym = rec["symbol"]
        return PositionGroup(group_id=gid, symbol=sym, htf_low=float(rec["htf_low"]),
                             protection=Protection.from_dict(cfg.get("protect", {})),
                             target_rr=personal.target_rr if personal is not None else None,
                             pip=ForexSymbol(sym).pip, ltf=rec["ltf"], atr_period=int(rec["atr_period"]))
    return factory


# The strategies are rebuilt on every cycle, so their ATR cache lives here: one per adapter and (symbol, LTF,
# period). A replay has one SimBroker for the whole run, so its history grows bar by bar and the cache pays off.
# The live pipeline opens a new Mt5Adapter every cycle, so there the cache starts empty each cycle: the same cost
# as before this cache, not more. Nothing is shared between adapters.
_ATR_CACHES: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def _atr_cache(ad, symbol: str, ltf: str, period: int) -> AtrCache:
    return _ATR_CACHES.setdefault(ad, {}).setdefault((symbol, ltf, int(period)), AtrCache())


def build_bot(ad, p: dict, symbols: list[str], equity: float, cfg: dict, account_ccy: str,
              tracked: dict, guard: PropGuard | None = None, now: datetime | None = None,
              block_reason: str | None = None, personal: PersonalRules | None = None,
              groups: dict | None = None, news=(), entry_mode: str = "peg") -> tuple[Bot, dict]:
    if entry_mode not in ("peg", "market"):
        raise ValueError(f"entry_mode must be 'peg' or 'market', got {entry_mode!r}")
    tf = TimeFrame(cfg["timeframe"])
    groups = {} if groups is None else groups
    # Recomputed on every call, so an order placed earlier in the cycle counts against the next one.
    exposure = lambda: open_exposure(ad, tracked, groups, account_ccy)  # noqa: E731

    def entry_caps(symbol: str, lots: float, risk_money: float | None) -> tuple[bool, str]:
        if personal is None:
            return False, "personal settings invalid: entry caps unknown (fail closed)"
        return personal_entry_check(ad, tracked, groups, account_ccy, equity, personal, symbol, lots, risk_money)

    bot = Bot(adapter=ad, dry_run=p["dry_run"], max_open=cfg["max_open"],
              magic=cfg["magic"], deviation=cfg["deviation_points"],
              sizer=make_sizer(ad, equity, cfg, account_ccy, guard, now, exposure, news, caps=entry_caps,
                               matrix_scaling=(getattr(personal, "matrix_risk_scaling", True) if personal is not None else True),
                               slots=matrix.live_slots(cfg, symbols)),
              group_factory=make_group_factory(cfg, personal, groups), groups=groups)
    if entry_mode == "peg":                     # plan 6.10: live entries are bounded pegs; exits stay market
        rules = peg.PegRules.from_personal(personal) if personal is not None else None
        bot.entry_executor = peg.make_executor(ad, rules, cfg["magic"], cfg["deviation_points"])
    buffer_room = None
    if personal is not None:
        buffer_room = personal_buffer_room(equity, open_planned_risk(ad, groups, account_ccy),
                                           personal.portfolio_cap_pct)
    prev_gate = bot.gate
    gate_ok, gate_why = journal.entry_gate(cfg.get("entry_gate"))

    def combined_gate(rec: dict) -> tuple[bool, str]:
        """Every check runs in order and the first failure wins: the runner's blocks, the journal gate, the
        Bot's own gate (if one is set), then the prop rules. A prop pass never skips the others (audit M4)."""
        def runner_blocks():
            if block_reason:
                return False, block_reason
            return (False, gate_why) if not gate_ok else (True, "ok")

        def prop_rules():
            open_risk, open_lots, n_open = exposure()
            return guard.check_entry(now, equity, n_open, 0.0, symbol=rec.get("symbol"),
                                     open_risk=open_risk, open_lots=open_lots, news_windows=news)

        def personal_caps():
            # Ladder children and top-ups carry their lots, entry and stop: priced here, against the live exposure.
            # Other signals have no lots until the sizer runs, which applies the same check (see make_sizer).
            if not (rec.get("ladder") or rec.get("remainder_id")):
                return True, "ok"
            sym = rec.get("symbol")
            if not sym or any(rec.get(k) is None for k in ("lots", "entry", "sl")):
                return False, "order has no lots, entry or stop: personal caps unknown (fail closed)"
            lots = float(rec["lots"])
            risk = _planned_risk_money(ad, sym, float(rec["entry"]), float(rec["sl"]), lots, account_ccy)
            return entry_caps(sym, lots, risk)

        def session():
            # Plan 6.7 rule 4 (session part), for every entry in every account mode. Fail closed on an unknown spec.
            sym = rec.get("symbol")
            if not sym:
                return False, "session: signal has no symbol (fail closed)"
            try:
                spec = ad.symbol_info(sym)
            except AdapterError as e:
                return False, f"session: symbol spec unavailable ({e})"
            return session_open(spec)

        checks = [runner_blocks, session]
        if prev_gate is not None:
            checks.append(lambda: prev_gate(rec))
        if guard is not None:
            checks.append(prop_rules)
        checks.append(personal_caps)
        return run_gates(checks)

    bot.gate = combined_gate
    saved = read_json(STRATEGY_STATE, {}, strict=True)
    objs: dict[tuple[int, str, str], object] = {}   # (entry index, strategy name, symbol)

    def on_fill(rec: dict) -> None:
        """Runs the moment an order fills: track the position and journal it, both persisted now."""
        obj = _strategy_obj(objs, rec["strategy"], rec["symbol"], rec.get("entry_index"))
        if rec.get("ladder") and obj is not None:
            obj.on_entry()
            tracked[str(rec["ticket"])] = positions.new_group_record(rec, strategy=rec["strategy"])
        elif "protect" in rec and obj is not None:
            obj.on_entry()
            tracked[str(rec["ticket"])] = positions.new_record(
                rec, strategy=rec["strategy"], ltf=obj.ltf_tf, htf=obj.htf_tf)
        elif obj is not None and not isinstance(obj, MultiTimeframeStrategy):
            # Plain strategies (scalp, discovered): broker stop and target, tracked so the close is
            # classified, journaled, and no longer blocks entries as an unmanaged position.
            # A discovered candidate carries its backtested hold, which becomes a time exit live.
            hold = (getattr(obj, "genome", None) or {}).get("hold")
            tracked[str(rec["ticket"])] = positions.new_plain_record(
                rec, strategy=rec["strategy"], tf=obj.timeframe.value,
                hold_bars=None if hold is None else int(hold))
        write_json(POSITIONS_STATE, tracked)
        entry = float(rec.get("fill_price") or rec.get("entry") or 0.0)
        journal.record_open(source="framework", strategy=rec["strategy"], symbol=rec["symbol"],
                            side=rec["side"], ticket=rec.get("ticket"), lots=rec["lots"],
                            entry=entry, sl=rec["sl"], tp=rec.get("tp") or None,
                            setup=rec.get("group_id") if rec.get("ladder") else None,
                            risk=_planned_risk_money(ad, rec["symbol"], entry, rec["sl"], rec["lots"], account_ccy))

    def on_seen(key: str) -> None:
        keys = read_json(SEEN_STATE, {}, strict=True).get("keys", [])
        keys.append(key)
        write_json(SEEN_STATE, {"keys": keys[-SEEN_KEEP:]})

    bot.on_fill = on_fill
    bot.on_seen = on_seen
    bot.seen = set(read_json(SEEN_STATE, {}, strict=True).get("keys", []))

    async def notify(rec: dict) -> None:
        if "error" in rec:
            alerts.send(f"framework {rec['strategy']}: {rec['error']}", "CRITICAL",
                        key=f"fw-err-{rec['strategy']}", cooldown_min=30)
            return
        mode = "DRY RUN" if p["dry_run"] else "LIVE"
        if rec.get("record_error"):
            alerts.send(f"[{rec['strategy']}] {rec['symbol']} filled (ticket {rec.get('ticket')}) "
                        f"but recording failed: {rec['record_error']}. Check positions now.", "CRITICAL")
        if rec.get("executed") and "protect" in rec:
            text = (f"{rec['symbol']} BUY {rec['lots']} lots | SL {rec['sl']} "
                    f"TP {rec['tp'] or 'none (trail)'} | {mode}")
            alerts.send(f"[{rec['strategy']}] {text}", "WARNING")
        elif rec.get("executed"):
            alerts.send(f"[{rec['strategy']}] {rec['symbol']} {rec['side']} {rec['lots']} lots | "
                        f"SL {rec['sl']} TP {rec['tp']} | {mode}", "WARNING")
        else:
            why = rec.get("why", rec.get("error", "not placed"))
            if why.startswith("prop"):
                alerts.send(f"[{rec['strategy']}] {rec['symbol']} {rec['side']} blocked by prop rules: "
                            f"{why} | {mode}", "WARNING", key=f"prop-block-{rec['symbol']}", cooldown_min=60)
            else:
                alerts.send(f"[{rec['strategy']}] {rec['symbol']} {rec['side']} signal ({why}) | {mode}",
                            "WARNING", key=f"fw-skip-{rec['strategy']}-{rec['symbol']}", cooldown_min=60)

    bot.on_signal = notify
    clashes = matrix.seq_clashes(cfg["strategies"], enabled_only=True)
    for entry_index, entry in enumerate(cfg["strategies"]):
        if not registry.enabled(entry):
            log.info("strategy %s disabled in config; skipped", entry.get("type"))
            continue
        if entry.get("type") in clashes:                  # fail closed: no entry of a clashing type trades
            log.error("%s: symbol-less and keyed entries are both enabled (double trades); entry skipped",
                      entry.get("type"))
            alerts.send(f"framework: {entry.get('type')} has a symbol-less and a keyed entry enabled; "
                        f"both skipped until one is disabled", "WARNING",
                        key=f"fw-seq-clash-{entry.get('type')}", cooldown_min=1440)
            continue
        try:
            cls = registry.load(entry["type"])
        except KeyError as e:
            log.error("%s; entry skipped", e)
            alerts.send(f"framework: unknown strategy type {entry.get('type')!r} (skipped)",
                        "WARNING", key=f"fw-unknown-{entry.get('type')}", cooldown_min=1440)
            continue
        params = dict(entry.get("params", {}))
        strategy_tf = params.pop("timeframe", tf)
        for s in matrix.entry_symbols(entry, symbols):    # a keyed seq_* entry is built for its own symbol only
            if issubclass(cls, MultiTimeframeStrategy):
                obj = cls(ForexSymbol(s), **params)
            else:
                obj = cls(ForexSymbol(s), strategy_tf, **params)
            if isinstance(obj, SeqStrategy):
                if personal is None:
                    log.error("[%s] %s not run: personal settings invalid (fail closed)", s, obj.name)
                    continue
                ctx = _ladder_context(ad, s, personal, equity, account_ccy,
                                      symbol_allocation_pct(len(symbols)), buffer_room,
                                      max_lots=cfg.get("max_lots"),
                                      atr_multiplier=float(cfg["protect"]["atr_multiplier"]))
                if ctx is None:
                    continue
                obj.ladder = ctx
                obj.atr_cache = _atr_cache(ad, s, obj.ltf, obj.atr_period)
            obj.entry_index = entry_index
            objs[(entry_index, obj.name, s)] = obj
            if isinstance(obj, MultiTimeframeStrategy) and _key(obj.name, s) in saved:
                obj.restore(saved[_key(obj.name, s)])
            bot.add(obj)
    return bot, objs


def _strategy_obj(objs: dict, strategy: str, symbol: str, entry_index: int | None):
    """The live strategy object a record or event belongs to. The entry index is exact. A record written before
    indexes were stored has none, so it falls back to the (name, symbol) pair, and only when that pair is unique.
    An ambiguous old record gets None: the caller then skips the strategy hook, it does not guess."""
    if entry_index is not None and (entry_index, strategy, symbol) in objs:
        return objs[(entry_index, strategy, symbol)]
    matches = [o for (_, name, sym), o in objs.items() if name == strategy and sym == symbol]
    return matches[0] if len(matches) == 1 else None


def _apply_events(objs: dict, events: list[dict]) -> None:
    for ev in events:
        obj = _strategy_obj(objs, ev["strategy"], ev["symbol"], ev.get("entry_index"))
        if obj is not None and hasattr(obj, "on_exit"):
            obj.on_exit(ev["reason"], ev["price"])
        pnl = ev.get("pnl")
        pnl_txt = "P&L unknown" if pnl is None else f"P&L {pnl:+.2f}"
        alerts.send(f"[{ev['strategy']}] {ev['symbol']} closed: {ev['reason']} at {ev['price']:.5f} "
                    f"({pnl_txt}, ticket {ev['ticket']})", "WARNING")


async def run_framework(ad, p: dict, symbols: list[str], equity: float, now: datetime | None = None,
                        cfg: dict | None = None, prop_cfg: dict | None = None, *,
                        allow_entries: bool = True, entry_block_reason: str | None = None,
                        personal: PersonalRules | None = None, entry_mode: str = "peg") -> dict | None:
    """Returns {"results", "events", "prop", "orphans", "entries_blocked"}, or None when the framework is disabled.
    cfg and prop_cfg default to the config files; tests and the e2e replay pass their own.

    Position management (exits, trailing stops, prop flatten, reconciliation) ALWAYS runs. allow_entries only
    decides whether this cycle may open new positions. The live cycle passes False when a guard blocks trading
    (kill switch, drawdown, validation, max open trades), so managed exits keep working during a halt."""
    cfg = load_config() if cfg is None else cfg
    if not cfg.get("enabled"):
        return None
    now = utc_naive(now if now is not None else now_utc())
    prop_cfg = load_prop_config() if prop_cfg is None else prop_cfg
    account_ccy = ad.account_currency()
    tracked = read_json(POSITIONS_STATE, {}, strict=True)
    if personal is None:
        try:
            personal = load_personal(PERSONAL_CONFIG)
        except PersonalError as e:
            log.error("personal settings invalid: %s (ladder strategies off, fail closed)", e)
            personal = None
    group_book = groupstore.load(lambda name, default: read_json(name, default, strict=True))  # audit A2

    guard, changes = None, []
    if prop_cfg.get("enabled"):
        guard = guard_from_config(prop_cfg, read_json(PROP_STATE, None, strict=True))  # PropError: fail closed
        changes = guard.update(now, equity)

    dry = bool(p["dry_run"])
    events = await positions.manage(ad, tracked, magic=cfg["magic"], deviation=cfg["deviation_points"],
                                    dry_run=dry)
    candle_cache = CandleCache()     # one fetch per (symbol, timeframe) for this whole cycle
    events += await groupstore.manage(ad, group_book, tracked, magic=cfg["magic"],
                                      deviation=cfg["deviation_points"], dry_run=dry,
                                      candle_cache=candle_cache)

    orphans = positions.reconcile(ad, tracked, magic=cfg["magic"])
    block_reason = None
    if orphans:
        block_reason = f"unmanaged broker position(s) {orphans}: entries blocked until resolved"
        alerts.send(f"CRITICAL: broker holds position(s) {orphans} with no tracking record. "
                    f"No new entries until they are closed or adopted.", "CRITICAL",
                    key="orphan-positions", cooldown_min=30)

    if guard is not None:
        for ch in changes:
            alerts.send(f"prop account {ch}: {guard.s.fail_reason or 'profile target reached'} "
                        f"(profile {guard.s.profile}, equity {equity:.2f})",
                        "CRITICAL" if ch == FAILED else "WARNING", key=f"prop-{ch}", cooldown_min=1440)
        why = guard.must_flatten(now)
        if why:
            # Audit C3: tracked positions and orphans (broker positions nothing tracks) are both closed.
            reason = "PROP" if FAILED in why else "WEEKEND"
            # Audit C3: resting orders are cancelled first, so none can fill during the flatten.
            positions.cancel_pending(ad, magic=cfg["magic"], reason=reason, dry_run=dry)
            if FAILED in why:
                # Owner decision: a FAILED account must not get peg top-ups. Their intent is dropped here.
                peg.save_remainders([])
            if tracked:
                events += positions.flatten(ad, tracked, magic=cfg["magic"],
                                            deviation=cfg["deviation_points"], reason=reason, dry_run=dry)
            events += positions.flatten_orphans(ad, tracked, magic=cfg["magic"],
                                                deviation=cfg["deviation_points"], reason=reason, dry_run=dry)

    groupstore.sync(group_book, tracked)
    news = []
    if guard is not None and guard.r is not None:
        news, news_status = news_scraper.windows_for_gate(guard.r.news, now)
        if news_status in ("stale", "none"):
            log.warning("news calendar %s: manual blackout list only", news_status)
    bot, objs = build_bot(ad, p, symbols, equity, cfg, account_ccy, tracked, guard, now, block_reason,
                          personal=personal, groups=group_book, news=news, entry_mode=entry_mode)
    _apply_events(objs, events)
    for ev in events:
        journal.record_close(ev)
    if allow_entries:
        # Remainders of earlier entries go first (plan 6.10). Nothing is sent when entries are blocked.
        results = await peg.run_topups(bot) if bot.entry_executor is not None else []
        results += await bot.run_once(candle_cache)
    else:
        # No new entries this cycle. Signals are not consumed, so nothing is marked as traded.
        results = []
        log.info("new entries not allowed this cycle: %s", entry_block_reason)

    write_json(STRATEGY_STATE, {_key(name, sym): o.state() for (_, name, sym), o in objs.items()
                                if isinstance(o, MultiTimeframeStrategy)})
    write_json(POSITIONS_STATE, tracked)
    groupstore.save(write_json, group_book)
    if guard is not None:
        write_json(PROP_STATE, {**guard.state_dict(), "profile": guard.s.profile})
    return {"results": results, "events": events, "orphans": orphans,
            "entries_blocked": None if allow_entries else entry_block_reason,
            "prop": guard.summary() if guard is not None else None}
