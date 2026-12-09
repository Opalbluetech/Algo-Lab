"""Replay realism (audit A8, A9): broker stops respect the spread and gap through the stop at the open;
conversion to the account currency works for any quote currency that the replay data can convert."""
import pandas as pd
import pytest

from algolab.framework.replay import CONTRACT, SimBroker
from algolab.live.adapter import AdapterError

HALF = 0.00006          # half of the 0.00012 spread in config/backtest.json
SPREAD = 2 * HALF


def frame(rows, start="2026-01-05 00:00"):
    """rows: list of (open, high, low, close)."""
    idx = pd.date_range(start, periods=len(rows), freq="5min")
    o, h, l, c = zip(*rows)
    return pd.DataFrame({"open": o, "high": h, "low": l, "close": c}, index=idx)


def broker(bars_by_symbol, spreads=None, commission=0.0):
    """bars_by_symbol: {symbol: [(open, high, low, close), ...]} on one shared M5 index. The first symbol is traded."""
    data = {s: {"M5": frame(rows)} for s, rows in bars_by_symbol.items()}
    index = next(iter(data.values()))["M5"].index
    sp = spreads if spreads is not None else {s: SPREAD for s in data}
    return SimBroker(data, index, sp, 10000.0, ltf="M5", commission_per_lot=commission)


EURUSD_FLAT = [(1.1000, 1.1005, 1.0995, 1.1000)]


def open_at_bar0(sim, side, sl, tp=0.0, lots=0.1):
    sim.set_index(0)
    return sim.market_order("EURUSD", side, lots, sl, tp, magic=1, deviation=0)


# ---- A8: stops and targets on the bid (long) or ask (short); a gap fills at the open ----

def test_long_stop_gapping_through_fills_at_the_open_not_the_stop():
    sim = broker({"EURUSD": EURUSD_FLAT + [(1.0900, 1.0910, 1.0890, 1.0905)]})
    open_at_bar0(sim, "BUY", sl=1.0980)
    sim.intrabar(1)
    assert len(sim.trades) == 1
    t = sim.trades[0]
    assert t["reason"] == "DISASTER"
    assert t["exit"] == pytest.approx(1.0900 - HALF)      # the bid at the open, 80 pips below the stop


def test_long_stop_triggers_when_the_bid_reaches_it_not_only_the_mid():
    # Mid low 1.09805 is above the stop, but the bid low (mid - half spread) is 1.09799: the stop is hit.
    sim = broker({"EURUSD": EURUSD_FLAT + [(1.0990, 1.0995, 1.09805, 1.0992)]})
    open_at_bar0(sim, "BUY", sl=1.0980)
    sim.intrabar(1)
    assert [t["reason"] for t in sim.trades] == ["DISASTER"]
    assert sim.trades[0]["exit"] == pytest.approx(1.0980)  # no gap: fills at the stop


def test_long_stop_not_reached_on_the_bid_does_not_fire():
    sim = broker({"EURUSD": EURUSD_FLAT + [(1.0990, 1.0995, 1.09810, 1.0992)]})
    open_at_bar0(sim, "BUY", sl=1.0980)
    sim.intrabar(1)
    assert sim.trades == [] and len(sim.positions) == 1


def test_short_stop_gapping_up_fills_at_the_open_ask():
    sim = broker({"EURUSD": EURUSD_FLAT + [(1.1050, 1.1055, 1.1040, 1.1048)]})
    open_at_bar0(sim, "SELL", sl=1.1020)
    sim.intrabar(1)
    assert len(sim.trades) == 1 and sim.trades[0]["reason"] == "DISASTER"
    assert sim.trades[0]["exit"] == pytest.approx(1.1050 + HALF)


def test_short_stop_triggers_on_the_ask_without_a_gap_fills_at_the_stop():
    # Mid high 1.10195 is below the stop 1.1020, but the ask high (mid + half) is 1.10201: hit at the stop.
    sim = broker({"EURUSD": EURUSD_FLAT + [(1.1010, 1.10195, 1.1005, 1.1012)]})
    open_at_bar0(sim, "SELL", sl=1.1020)
    sim.intrabar(1)
    assert [t["reason"] for t in sim.trades] == ["DISASTER"]
    assert sim.trades[0]["exit"] == pytest.approx(1.1020)


def test_long_target_needs_the_bid_to_reach_it():
    # Mid high 1.10500 equals the target, but the bid high is 1.10494: no fill.
    sim = broker({"EURUSD": EURUSD_FLAT + [(1.1000, 1.10500, 1.0995, 1.1002)]})
    open_at_bar0(sim, "BUY", sl=1.0980, tp=1.1050)
    sim.intrabar(1)
    assert sim.trades == [] and len(sim.positions) == 1


def test_long_target_fills_at_the_target_when_the_bid_reaches_it():
    sim = broker({"EURUSD": EURUSD_FLAT + [(1.1000, 1.10520, 1.0995, 1.1002)]})
    open_at_bar0(sim, "BUY", sl=1.0980, tp=1.1050)
    sim.intrabar(1)
    assert [t["reason"] for t in sim.trades] == ["TP"]
    assert sim.trades[0]["exit"] == pytest.approx(1.1050)


# ---- A9: account conversion from the replay data, for any quote currency ----

def test_usdcad_pnl_is_converted_to_usd_at_the_usdcad_bar():
    # USDCAD is quoted in CAD: the CAD profit converts at 1 / USDCAD. No spread, so the arithmetic is exact.
    rows = [(1.3000, 1.3000, 1.3000, 1.3000), (1.3010, 1.3010, 1.3010, 1.3010)]
    sim = broker({"USDCAD": rows}, spreads={"USDCAD": 0.0})
    sim.set_index(0)
    sim.market_order("USDCAD", "BUY", 1.0, 1.2900, 0.0, magic=1, deviation=0)
    sim.set_index(1)
    sim.intrabar(1)
    sim.close_all("CLOSE")
    gross_cad = (1.3010 - 1.3000) * CONTRACT
    assert sim.trades[0]["pnl"] == pytest.approx(gross_cad / 1.3010)


def test_cad_quote_converts_through_usdcad():
    sim = broker({"EURCAD": [(1.5000, 1.5010, 1.4990, 1.5000)], "USDCAD": [(1.3000, 1.3010, 1.2990, 1.3000)]})
    sim.set_index(0)
    assert sim.rate("EURCAD") == pytest.approx(1 / 1.3000)


def test_chf_quote_converts_through_usdchf():
    sim = broker({"EURCHF": [(0.9500, 0.9510, 0.9490, 0.9500)], "USDCHF": [(0.9000, 0.9010, 0.8990, 0.9000)]})
    sim.set_index(0)
    assert sim.rate("EURCHF") == pytest.approx(1 / 0.9000)


def test_quote_with_a_direct_usd_pair_converts_through_that_pair():
    sim = broker({"EURGBP": [(0.8500, 0.8510, 0.8490, 0.8500)], "GBPUSD": [(1.2700, 1.2710, 1.2690, 1.2700)]})
    sim.set_index(0)
    assert sim.rate("EURGBP") == pytest.approx(1.2700)


def test_a_quote_with_no_conversion_pair_in_the_data_fails_closed():
    with pytest.raises(ValueError, match="conversion"):
        broker({"EURGBP": [(0.8500, 0.8510, 0.8490, 0.8500)]})   # no GBPUSD or USDGBP in the data


def test_rate_lookup_without_a_pair_raises_instead_of_guessing():
    sim = broker({"EURUSD": EURUSD_FLAT})
    sim.data["EURGBP"] = {"M5": sim.data["EURUSD"]["M5"]}       # bypass the constructor check
    with pytest.raises(AdapterError):
        sim.rate("EURGBP")
