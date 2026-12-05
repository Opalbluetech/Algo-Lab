"""The five seq_* strategies (plan 6.3): registry, disabled by default, trigger output, no-trigger, no I/O."""
import builtins
import json
import socket
from pathlib import Path

import pandas as pd
import pytest

from algolab.backtest.engine import atr
from algolab.framework.e2e import required_timeframes
from algolab.framework.strategies import registry
from algolab.framework.symbol import ForexSymbol
from seq_fixtures import FILL_M, T0, htf_frame, ltf_frame, mtf_frame

ROOT = Path(__file__).resolve().parents[1]
CASES = {  # strategy type -> MTF setup kind and whether it sweeps the HTF
    "seq_engulfing": ("egpattern_open", True),
    "seq_engulfing_fail": ("egpattern_body", True),
    "seq_ocl": ("ocl_key", True),
    "seq_ocl_sell_fail_top": ("ocl_top", True),
    "seq_ocl_sell_fail_bottom": ("ocl_bottom", False),
}
ENTRY = 1.0960
HTF_LOW = 1.0880


def strat(name, **over):
    params = dict(htf="H1", mtf="M15", ltf="M5", sizing_stop_atr_mult=1.0, sizing_stop_buffer_pct=0.05,
                  atr_period=14)
    params.update(over)
    return registry.load(name)(ForexSymbol("EURUSD"), **params)


def with_forming(df, minutes):
    """Add the still-forming last row that the Bot always delivers."""
    last = df.iloc[-1]
    row = pd.DataFrame([last.to_dict()], index=[df.index[-1] + pd.Timedelta(minutes=minutes)])
    return pd.concat([df, row])


def frames(kind, sweep=True):
    return {"H1": with_forming(htf_frame(sweep=sweep), 60),
            "M15": with_forming(mtf_frame(kind), 15),
            "M5": with_forming(ltf_frame(), 5)}


def test_all_five_are_registered_under_their_type_names():
    for name in CASES:
        assert registry.load(name).name == name


def test_all_five_are_disabled_in_the_framework_config():
    fw = json.loads((ROOT / "config" / "framework.json").read_text())
    by_type = {e["type"]: e for e in fw["strategies"]}
    for name in CASES:
        assert name in by_type, f"{name} missing from framework.json"
        assert by_type[name]["enabled"] is False
        assert by_type[name]["params"]["htf"] and by_type[name]["params"]["mtf"] and by_type[name]["params"]["ltf"]


def test_replay_reads_the_middle_timeframe_too():
    entry = {"type": "seq_ocl", "params": {"htf": "H4", "mtf": "H1", "ltf": "M15"}}
    assert required_timeframes([entry]) == ["M15", "H1", "H4"]


def test_timeframes_come_from_params_and_the_lower_one_is_the_bar_identity():
    s = strat("seq_engulfing")
    assert s.timeframes == ("H1", "M15", "M5")


@pytest.mark.parametrize("name", list(CASES))
def test_trigger_emits_a_buy_signal_with_the_stop_inputs(name):
    kind, sweep = CASES[name]
    sig = strat(name).signal_frames(frames(kind, sweep))
    assert sig is not None, f"{name} should trigger"
    assert sig["side"] == "BUY"
    assert sig["entry"] == pytest.approx(ENTRY)
    assert sig["trigger_time"] == str(T0 + pd.Timedelta(minutes=145))
    assert sig["atr"] > 0
    if sweep:
        assert sig["htf_low"] == pytest.approx(HTF_LOW)
        expected = max(sig["atr"], (ENTRY - HTF_LOW) + 0.0005 * ENTRY)   # plan 6.4: max(1 x ATR, HTF stop + 0.05 %)
        assert sig["sizing_stop"] == pytest.approx(expected)
    else:
        assert sig["htf_low"] is None and sig["sizing_stop"] is None   # no stop reference: no order (fail closed)


def test_atr_on_the_touch_bar_is_the_one_used():
    sig = strat("seq_engulfing").signal_frames(frames("egpattern_open"))
    closed = ltf_frame()
    assert sig["atr"] == pytest.approx(float(atr(closed, 14).iloc[29]))


@pytest.mark.parametrize("name", list(CASES))
def test_no_trigger_without_the_pieces(name):
    kind, sweep = CASES[name]
    if sweep:
        assert strat(name).signal_frames(frames(kind, sweep=False)) is None     # no HTF sweep
    else:
        f = frames(kind)
        f["M15"] = with_forming(mtf_frame(kind).iloc[:6], 15)                    # setup before the touch only
        assert strat(name).signal_frames(f) is None


@pytest.mark.parametrize("name", list(CASES))
def test_signal_does_no_file_or_network_io(name, monkeypatch):
    kind, sweep = CASES[name]

    def forbidden(*a, **k):
        raise AssertionError("signal_frames must not do I/O")
    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    strat(name).signal_frames(frames(kind, sweep))


def test_state_round_trip_and_lifecycle_hooks_exist():
    s = strat("seq_engulfing")
    s.restore({"entries": 2, "exits": 1})
    assert s.state() == {"entries": 2, "exits": 1}
    s.on_entry()
    s.on_exit("TP", 1.1)
    assert s.state() == {"entries": 3, "exits": 2}
