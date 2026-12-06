"""Plan 6.7 rule 4 (session part) and 6.9 (trade mode in the symbol spec). Fail closed on unknown spec."""
from types import SimpleNamespace

import pytest

from algolab.framework import prop as PR
from algolab.framework.replay import SimBroker
from algolab.live import adapter as A


@pytest.mark.parametrize("spec", [None, {}, {"contract_size": 100000}])
def test_an_unknown_trade_mode_blocks(spec):
    ok, why = PR.session_open(spec)
    assert not ok and "unknown" in why


@pytest.mark.parametrize("mode", [0, 1, 2, 3])          # disabled, long-only, short-only, close-only
def test_a_restricted_trade_mode_blocks_a_new_entry(mode):
    ok, why = PR.session_open({"trade_mode": mode})
    assert not ok and f"trade mode {mode}" in why


def test_full_trading_mode_is_open():
    assert PR.session_open({"trade_mode": PR.SYMBOL_TRADE_MODE_FULL}) == (True, "ok")


def test_the_adapter_reads_the_trade_mode_from_the_symbol_spec(monkeypatch):
    ad = A.Mt5Adapter()
    ad.mt5 = SimpleNamespace(symbol_info=lambda s: SimpleNamespace(
        trade_contract_size=100000.0, volume_min=0.01, volume_step=0.01, volume_max=100.0, digits=5,
        filling_mode=0, trade_mode=4))
    assert ad.symbol_info("EURUSD")["trade_mode"] == 4
    ad.mt5 = SimpleNamespace(symbol_info=lambda s: SimpleNamespace(
        trade_contract_size=100000.0, volume_min=0.01, volume_step=0.01, digits=5, filling_mode=0))
    assert ad.symbol_info("EURUSD")["trade_mode"] is None      # missing field: the gate blocks it


def test_the_replay_models_an_open_session():
    sim = SimBroker.__new__(SimBroker)
    assert SimBroker.symbol_info(sim, "EURUSD")["trade_mode"] == PR.SYMBOL_TRADE_MODE_FULL


def test_the_entry_gate_blocks_when_the_symbol_is_not_trading(tmp_path, monkeypatch):
    from algolab.live import framework_runner as FR
    from algolab.ops import state as st
    monkeypatch.setattr(st, "STATE_DIR", tmp_path)

    class ClosedAd:
        def symbol_info(self, sym):
            return {"contract_size": 100000.0, "volume_min": 0.01, "volume_step": 0.01, "digits": 5,
                    "trade_mode": 0}

    cfg = {"timeframe": "M5", "max_open": 1, "magic": 1, "deviation_points": 20, "risk_per_trade": 0.5,
           "max_lots": 1.0, "max_spread_atr": 0.25, "max_margin_use": 0.5, "strategies": [], "enabled": True}
    bot, _ = FR.build_bot(ClosedAd(), {"dry_run": True}, ["EURUSD"], 10000.0, cfg, "USD", {},
                          guard=None, now=None, block_reason=None, personal=None, groups={})
    ok, why = bot.gate({"symbol": "EURUSD", "side": "BUY"})
    assert not ok and "session" in why
