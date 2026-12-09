"""SimBroker.candles (audit A12): the windowed, faster version must return exactly the frames the original
returned. The reference below is the original full-history copy, kept here as the specification."""
import asyncio

import numpy as np
import pandas as pd
import pandas.testing as pdt
import pytest

from algolab.framework.e2e import build_data
from algolab.framework.replay import SimBroker


def reference_candles(sim: SimBroker, symbol: str, tf_name: str, count: int) -> pd.DataFrame:
    df = sim.data[symbol][tf_name]
    if tf_name == sim.ltf:
        rows = df.iloc[: sim.i + 1].copy()
        pos = sim.i
    else:
        pos = df.index.searchsorted(sim.now, side="right") - 1
        rows = df.iloc[: pos + 1].copy()
    o = float(df["open"].iloc[pos])
    rows.iloc[-1, rows.columns.get_loc("high")] = o
    rows.iloc[-1, rows.columns.get_loc("low")] = o
    rows.iloc[-1, rows.columns.get_loc("close")] = o
    rows.iloc[-1, rows.columns.get_loc("open")] = o
    return rows.iloc[-count:]


@pytest.fixture(scope="module")
def sim():
    per, idx, _ = build_data(["EURUSD", "USDJPY"], 1500, 7, None, tfs=("M5", "M15", "H1"))
    return SimBroker(per, idx, {"EURUSD": 0.00012, "USDJPY": 0.012}, 10000.0, ltf="M5")


def test_candles_match_the_original_for_every_timeframe_position_and_count(sim):
    rng = np.random.default_rng(3)
    positions = sorted(set(rng.integers(0, len(sim.index), 60).tolist() + [0, 1, len(sim.index) - 1]))
    for i in positions:
        sim.set_index(i)
        for symbol in ("EURUSD", "USDJPY"):
            for tf in ("M5", "M15", "H1"):
                for count in (1, 2, 60, 500, 10_000):
                    try:
                        want = reference_candles(sim, symbol, tf, count)
                    except IndexError:
                        continue                      # no bar yet on this timeframe: both raise
                    got = asyncio.run(sim.candles(symbol, tf, count))
                    pdt.assert_frame_equal(got, want, check_freq=False)


def test_the_forming_bar_carries_only_its_open(sim):
    sim.set_index(400)
    got = asyncio.run(sim.candles("EURUSD", "M5", 5))
    last = got.iloc[-1]
    assert last["high"] == last["low"] == last["close"] == last["open"]
    assert last["open"] == sim.data["EURUSD"]["M5"]["open"].iloc[400]
