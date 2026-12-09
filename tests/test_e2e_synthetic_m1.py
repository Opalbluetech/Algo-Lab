"""Synthetic replay data must cover the framework's LTF (M1), not only M5 and coarser. Regression: the seq_*
config uses ltf M1, and synthetic() raised "synthetic data has no M1" for every seq replay without CSVs."""
import pandas as pd

from algolab.framework.e2e import synthetic


def test_m1_base_is_built_and_every_timeframe_agrees_with_it():
    out = synthetic("EURUSD", 200, 7, ("M1", "M5", "M15"))
    m1, m5, m15 = out["M1"], out["M5"], out["M15"]
    assert (m1.index[1] - m1.index[0]) == pd.Timedelta("1min")
    assert len(m1) == 200 * 5
    # M5 bar k is the aggregate of M1 bars 5k..5k+4 (same prices, no second random walk)
    first = m1.iloc[:5]
    assert m5.iloc[0]["open"] == first["open"].iloc[0]
    assert m5.iloc[0]["high"] == first["high"].max()
    assert m5.iloc[0]["low"] == first["low"].min()
    assert m5.iloc[0]["close"] == first["close"].iloc[-1]
    assert len(m5) == 200
    assert len(m15) == 67                      # 1000 M1 minutes: 66 full 15-minute bars and one partial


def test_m5_only_output_is_unchanged_by_the_m1_support():
    out = synthetic("EURUSD", 300, 7, ("M5", "M15"))
    assert len(out["M5"]) == 300
    assert (out["M5"].index[1] - out["M5"].index[0]) == pd.Timedelta("5min")


def test_unknown_timeframe_still_fails_loudly():
    import pytest
    with pytest.raises(ValueError):
        synthetic("EURUSD", 10, 7, ("M5", "H7"))
