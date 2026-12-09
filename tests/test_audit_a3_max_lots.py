"""Audit A3: ladder orders honour the framework max_lots (config/framework.json), not only the broker maximum.
Repro: a broker maximum of 50 lots let a 3.6-lot ladder child through with max_lots 0.5."""
import types

from algolab.framework.personal import PersonalRules
from algolab.framework.strategies.ladder.book import LadderBook, LotSpec
from algolab.live import framework_runner as FR
from algolab.live.adapter import AdapterError


class Ad:
    def symbol_info(self, sym):
        return {"contract_size": 100_000.0, "volume_min": 0.01, "volume_step": 0.01, "volume_max": 50.0,
                "digits": 5, "trade_mode": 4}

    def tick(self, sym):
        raise AdapterError("no tick")

    def account_currency(self):
        return "USD"

    def margin_for(self, sym, side, lots):
        return 1.0 * lots

    def free_margin(self):
        return 100_000.0


def _rules():
    return PersonalRules.from_dict({
        "per_cycle_loss_ceiling_pct": 0.5, "per_order_max_loss_pct": 0.4, "portfolio_cap_pct": 8.0,
        "per_symbol_cap_pct": 2.5, "aggressive_share_pct": 60, "aggressive_share_min_pct": 50,
        "aggressive_share_max_pct": 80, "internal_buffer_pct": 8.0, "sizing_stop_atr_mult": 1.0,
        "sizing_stop_buffer_pct": 0.05, "spread_window_bars": 100, "spread_limit_mult": 1.5,
        "peg_tick_size_ticks": 1, "peg_bid_fraction": 0.5, "peg_max_attempts": 3, "peg_wait_seconds": 5,
        "peg_topup_attempts": 2, "target_rr": None, "max_open_lots_per_instrument": None})


def test_ladder_context_caps_the_spec_at_the_framework_max_lots():
    ctx = FR._ladder_context(Ad(), "EURUSD", _rules(), 10_000.0, "USD", 2.5, 1000.0, max_lots=0.5)
    assert ctx is not None and ctx.spec.max_lots == 0.5


def test_ladder_book_never_sizes_above_the_spec_cap():
    # Equity 1,000,000: the per-order cap alone allows about 4 lots on a 100-pip stop.
    spec = LotSpec(contract_size=100_000.0, lot_step=0.01, min_lot=0.01, max_lots=0.5, rate=1.0)
    book = LadderBook(equity=1_000_000.0, htf_low=1.0, per_order_cap=0.004, loss_ceiling=1.0)
    order, why = book.place("ocl", 1.10, 1.0, 0.01, spec, buffer_room=1.0)
    assert why is None and order is not None
    assert order.lots <= 0.5 + 1e-9


def test_ladder_plan_refuses_lots_above_max_lots():
    ad = Ad()
    rec = {"symbol": "EURUSD", "side": "BUY", "lots": 3.6, "sl": 1.09, "tp": 0.0, "ladder": True}
    plan = FR._ladder_plan(ad, rec, ad.symbol_info("EURUSD"), None, 0.5, entry=1.10, equity=1e6,
                           account_ccy="USD", now=None, max_lots=0.5)
    assert plan == {"skip": "lots 3.6 above max_lots 0.5 (fail closed)"}


def test_ladder_plan_passes_lots_within_max_lots():
    ad = Ad()
    rec = {"symbol": "EURUSD", "side": "BUY", "lots": 0.4, "sl": 1.09, "tp": 0.0, "ladder": True}
    plan = FR._ladder_plan(ad, rec, ad.symbol_info("EURUSD"), None, 0.5, entry=1.10, equity=1e6,
                           account_ccy="USD", now=None, max_lots=0.5)
    assert plan == {"lots": 0.4, "sl": 1.09, "tp": 0.0}
