"""Audit H2: one bad position record does not stop management of the others.
Audit H3: corrupt trading state fails closed (raises), it is never reset to empty; a .bak is kept per write."""
import asyncio

import pandas as pd
import pytest

from algolab.live import framework_runner as FR
from algolab.live import positions as P
from algolab.ops import alerts
from algolab.ops import state as S

MAGIC = 20262002


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE_DIR", tmp_path)
    sent = []
    monkeypatch.setattr(alerts, "send", lambda text, level="INFO", **kw: sent.append((level, text)))
    return tmp_path, sent


class Ad:
    def __init__(self, live, bars):
        self.live = dict(live)
        self.bars = bars
        self.closed = []

    def positions_by_magic(self, magic):
        return [dict(p, ticket=t) for t, p in self.live.items()]

    async def candles(self, symbol, tf, count):
        return self.bars

    def close_position(self, ticket, symbol, side, volume, magic, deviation):
        self.closed.append(ticket)
        self.live.pop(ticket)
        return {"fill_price": 1.1}

    def realized_pnl(self, ticket):
        return None

    def account_currency(self):
        return "USD"


def bars():
    idx = pd.date_range("2026-01-01", periods=6, freq="5min")
    return pd.DataFrame({"open": 1.1, "high": 1.1, "low": 1.1, "close": 1.1}, index=idx)


def good_plain(ticket, b):
    closed = b.iloc[:-1]
    return {"ticket": ticket, "strategy": "scalp", "symbol": "EURUSD", "side": "BUY", "kind": "plain",
            "sl": 1.0, "tp": None, "entry": 1.1, "volume": 0.1, "ltf": "M5", "delta_s": 300,
            "last_bar": str(closed.index[0]), "exit_after": str(closed.index[-2])}


def test_a_malformed_record_does_not_stop_the_other_positions(state_dir):
    _, sent = state_dir
    b = bars()
    ad = Ad({1: {"symbol": "EURUSD", "side": 1, "volume": 0.1}, 2: {"symbol": "EURUSD", "side": 1, "volume": 0.1}}, b)
    tracked = {"1": {"ticket": 1, "kind": "plain"},            # malformed: no symbol, no ltf
               "2": good_plain(2, b)}
    events = asyncio.run(P.manage(ad, tracked, magic=MAGIC, deviation=20))
    assert [e["ticket"] for e in events] == [2] and ad.closed == [2]
    assert "1" in tracked                                        # kept tracked, not dropped
    assert any(level == "CRITICAL" and "1" in text for level, text in sent)


def test_strict_read_raises_on_a_corrupt_file(state_dir):
    d, _ = state_dir
    (d / "positions.json").write_text("{not json")
    with pytest.raises(S.StateCorrupt, match="positions.json"):
        S.read_json("positions.json", {}, strict=True)


def test_lenient_read_still_returns_the_default_for_display(state_dir):
    d, _ = state_dir
    (d / "positions.json").write_text("{not json")
    assert S.read_json("positions.json", {}) == {}


def test_strict_read_of_a_missing_file_is_the_default(state_dir):
    assert S.read_json("nothing.json", {}, strict=True) == {}


def test_each_write_keeps_the_previous_version_as_bak(state_dir):
    d, _ = state_dir
    S.write_json("risk.json", {"peak": 1})
    S.write_json("risk.json", {"peak": 2})
    assert S.read_json("risk.json", {}, strict=True) == {"peak": 2}
    assert S.read_json("risk.json.bak", {}, strict=True) == {"peak": 1}


def test_a_corrupt_positions_file_stops_the_cycle_before_any_order(state_dir):
    d, _ = state_dir
    (d / "framework_positions.json").write_text("garbage")
    ad = Ad({}, bars())
    cfg = {"enabled": True, "magic": MAGIC, "deviation_points": 20, "max_open": 3, "timeframe": "M5",
           "strategies": []}
    with pytest.raises(S.StateCorrupt):
        asyncio.run(FR.run_framework(ad, {"dry_run": False}, [], 10_000.0, cfg=cfg,
                                     prop_cfg={"enabled": False}))
    assert ad.closed == []
