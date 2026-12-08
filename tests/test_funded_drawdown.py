"""Drawdown and daily-loss limits measured against the funded capital (net deposits).

Regression: the 100,000 funding deposit made adjusted equity 0 before any trade, and the old peak rule
(equity <= peak * (1 - limit)) then reported a 15% drawdown breach on every start."""
import algolab.ops.state as st
from algolab.ops import risk

LIMITS = {"max_drawdown_kill": 0.15, "max_daily_loss": 0.03}


def _state(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "STATE_DIR", tmp_path)
    return tmp_path


def test_untraded_funded_account_is_not_in_breach(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    # equity 100000 with 100000 deposited: trading P&L is 0
    ok, why, breach = risk.check_limits(risk.adjusted_equity(100_000, 100_000), LIMITS, funded=100_000)
    assert ok and not breach, why


def test_drawdown_is_measured_on_funded_capital(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    dep = 100_000
    assert risk.check_limits(risk.adjusted_equity(100_000, dep), LIMITS, funded=dep)[0]   # peak 0
    # trading loss of 14,000 (14% of funded): inside the 15% kill limit (the 3% daily pause still applies)
    ok, why, breach = risk.check_limits(risk.adjusted_equity(86_000, dep), LIMITS, funded=dep)
    assert not breach and "daily loss" in why, why
    # loss of 15,000 (15%): kill
    ok, why, breach = risk.check_limits(risk.adjusted_equity(85_000, dep), LIMITS, funded=dep)
    assert not ok and breach and "drawdown" in why


def test_peak_of_trading_pnl_is_kept(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    dep = 100_000
    assert risk.check_limits(5_000, LIMITS, funded=dep)[0]          # trading P&L +5,000 is the peak
    # back to 0: a 5,000 drop from peak (5% of funded) is no kill; it is more than the 3% daily limit
    ok, why, breach = risk.check_limits(0, LIMITS, funded=dep)
    assert not ok and not breach and "daily loss" in why, why
    # -10,000 from peak is 15% of funded: breach
    ok, why, breach = risk.check_limits(-10_000, LIMITS, funded=dep)
    assert not ok and breach


def test_daily_loss_is_a_share_of_funded_capital(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    dep = 100_000
    assert risk.check_limits(0, LIMITS, funded=dep)[0]              # day starts at trading P&L 0
    ok, why, breach = risk.check_limits(-2_500, LIMITS, funded=dep)  # 2.5% < 3%: fine
    assert ok and not breach, why
    ok, why, breach = risk.check_limits(-3_500, LIMITS, funded=dep)  # 3.5% >= 3%: pause, not kill
    assert not ok and not breach and "daily loss" in why


def test_zero_or_negative_funded_base_uses_the_peak_rule(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    # no funded base: the old rule applies, so equity at 0 with peak 0 is still a breach
    ok, why, breach = risk.check_limits(0, LIMITS, funded=0)
    assert not ok and breach and "drawdown" in why
    ok, why, breach = risk.check_limits(0, LIMITS, funded=-1)
    assert not ok and breach


def test_legacy_call_without_funded_keeps_the_peak_rule(tmp_path, monkeypatch):
    _state(tmp_path, monkeypatch)
    legacy = {"max_drawdown_kill": 0.10, "max_daily_loss": 0.03}
    risk.check_limits(10_000, legacy)
    ok, why, breach = risk.check_limits(8_900, legacy)
    assert not ok and breach and "drawdown" in why
