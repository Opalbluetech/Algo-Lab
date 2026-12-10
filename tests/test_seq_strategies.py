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


def hm_passes(monkeypatch):
    """The sequence tests check the trigger and stops. The Hilega-Milega gate has its own tests below, so here it
    is set to pass on the synthetic frames."""
    from algolab.framework.strategies.seq.strategies import SeqStrategy
    monkeypatch.setattr(SeqStrategy, "hm_confirms", lambda self, side, htf, mtf: True)


@pytest.mark.parametrize("name", list(CASES))
def test_trigger_emits_a_buy_signal_with_the_stop_inputs(name, monkeypatch):
    hm_passes(monkeypatch)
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


def test_atr_on_the_touch_bar_is_the_one_used(monkeypatch):
    hm_passes(monkeypatch)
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


# ---- ladder path: with a LadderContext the strategy emits one BUY per order on the newest bar ----

from algolab.framework.strategies.ladder.book import LotSpec  # noqa: E402
from algolab.framework.strategies.seq.strategies import LadderContext  # noqa: E402
from test_seq_cycle import frames as seeded_frames  # noqa: E402
from algolab.framework.strategies.seq import cycle as C  # noqa: E402

SPEC = LotSpec(contract_size=100_000, lot_step=0.01, min_lot=0.01, max_lots=50.0, rate=1.0)


def ladder_case(kind):
    """Truncate seeded data at a real touch, so the touch is the newest closed bar."""
    for seed in range(60):
        m, h, l = seeded_frames(seed)
        ev = C.run(kind, m, h, l)
        if ev is None:
            continue
        for c in ev.cycles[:1]:
            for name, ocl, price, t in [e for e in c.events if e[0] in ("aggressive", "conservative")][:1]:
                def cut(df):
                    part = df.loc[:t]
                    nxt = part.iloc[-1:].copy()
                    nxt.index = [part.index[-1] + pd.Timedelta(seconds=(part.index[-1] - part.index[-2]).total_seconds())]
                    return pd.concat([part, nxt])            # the forming last row, as the Bot always sends
                return {"H1": cut(h), "M15": cut(m), "M5": cut(l)}, t
    return None, None


def ladder_strat(kind_name, buffer_room=0.01):
    s = strat(kind_name)
    s.ladder = LadderContext(equity=1_000_000, spec=SPEC, allocation_pct=2.5, buffer_room=buffer_room)
    return s


def test_ladder_path_emits_a_list_of_buys_with_the_htf_low_as_the_broker_stop(monkeypatch):
    hm_passes(monkeypatch)
    frames_, t = ladder_case("egpattern_open")
    if frames_ is None:
        pytest.skip("no seeded touch")
    sigs = ladder_strat("seq_engulfing").signal_frames(frames_)
    assert isinstance(sigs, list)
    for s_ in sigs:
        assert s_["side"] == "BUY" and s_["tp"] == 0.0
        # the broker stop sits beyond the HTF low by the sizing buffer (not on it)
        assert s_["sl"] == pytest.approx(s_["htf_low"] - 0.05 / 100.0 * s_["entry"]) and s_["sl"] < s_["htf_low"]
        assert s_["lots"] >= SPEC.min_lot and s_["order_key"] and s_["group_id"].startswith("seq_engulfing|EURUSD|")
        assert s_["trigger_time"] == str(t)


def test_ladder_path_without_a_buffer_room_places_nothing():
    frames_, _ = ladder_case("egpattern_open")
    if frames_ is None:
        pytest.skip("no seeded touch")
    assert ladder_strat("seq_engulfing", buffer_room=None).signal_frames(frames_) == []


def test_ladder_path_with_no_mtf_touch_places_nothing():
    flat = pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1},
                        index=pd.date_range("2026-01-01", periods=60, freq="15min"))
    f = {"H1": with_forming(flat.iloc[::4], 60), "M15": with_forming(flat, 15), "M5": with_forming(flat, 5)}
    assert ladder_strat("seq_engulfing").signal_frames(f) == []


def test_broker_stop_is_the_sizing_structure_term_so_lots_match_the_stop():
    from algolab.framework.strategies.seq.stops import broker_stop, sizing_stop

    entry, htf_low, buf = 1.1000, 1.0950, 0.05
    sl = broker_stop(entry, htf_low, buf)
    assert sl < htf_low
    # sizing measures the stop distance as (entry - HTF L) + buffer: the broker stop is exactly that distance
    assert entry - sl == pytest.approx(sizing_stop(entry, htf_low, 1e-9, 0.0, buf))


# ---- Hilega-Milega gate (HTF + MTF must agree with the side) -------------------------------------------

def _hm_series(drift: float) -> pd.DataFrame:
    """Seeded random walk with drift. Seed 0 gives a clean sign: +1 for a rising drift, -1 for a falling one.
    The test checks the sign itself, so a change in the HM helper shows up here rather than silently."""
    import numpy as np
    from algolab.framework.strategies.indicators.hm import hm_direction
    rng = np.random.default_rng(0)
    close = 100 + np.cumsum(drift + rng.normal(0, 0.5, 400))
    frame = pd.DataFrame({"close": close}, index=pd.date_range("2024-01-01", periods=400, freq="h"))
    assert int(hm_direction(frame["close"].to_numpy(), 9, 3)[-1]) == (1 if drift > 0 else -1)
    return frame


UP, DOWN = _hm_series(0.2), _hm_series(-0.2)


def test_hm_gate_passes_a_buy_when_htf_and_mtf_are_both_bullish():
    assert strat("seq_engulfing").hm_confirms("BUY", UP, UP)


def test_hm_gate_blocks_a_buy_when_either_layer_is_bearish():
    s = strat("seq_engulfing")
    assert not s.hm_confirms("BUY", UP, DOWN)            # mtf bearish
    assert not s.hm_confirms("BUY", DOWN, UP)            # htf bearish
    assert not s.hm_confirms("BUY", DOWN, DOWN)


def test_hm_gate_for_a_sell_needs_bearish_and_fails_closed_on_empty_data():
    s = strat("seq_engulfing")
    assert s.hm_confirms("SELL", DOWN, DOWN)
    assert not s.hm_confirms("SELL", UP, DOWN)
    assert not s.hm_confirms("BUY", UP.iloc[:0], UP)     # no data: no confirmation


def test_signal_is_blocked_when_hm_disagrees(monkeypatch):
    from algolab.framework.strategies.seq.strategies import SeqStrategy
    monkeypatch.setattr(SeqStrategy, "hm_confirms", lambda self, side, htf, mtf: False)
    assert strat("seq_engulfing").signal_frames(frames("egpattern_open")) is None


def test_ladder_places_nothing_when_hm_disagrees(monkeypatch):
    from algolab.framework.strategies.seq.strategies import SeqStrategy
    frames_, _ = ladder_case("egpattern_open")
    if frames_ is None:
        pytest.skip("no seeded touch")
    monkeypatch.setattr(SeqStrategy, "hm_confirms", lambda self, side, htf, mtf: False)
    assert ladder_strat("seq_engulfing").signal_frames(frames_) == []
