"""Dashboard audit D3, D4, D5 (Monitor panels).

D3: the risk panel shows the figures the kill switch used (ops/risk.py check_limits writes them), so a withdrawal
or a deposit does not change what the panel says about trading.
D4: a corrupt risk.json shows "unknown" and blocks trading. It never shows 0 % and "ok".
D5: status never says can_trade while automation or the framework is off, or while a state file is unreadable.
Every state file is in a temporary folder (conftest), and config is a temporary tree."""
import json

import pytest

from algolab.dashboard import panels
from algolab.ops import automation
from algolab.ops import risk as R
from algolab.ops import state as st

OPS_RISK = {"max_daily_loss": 0.03, "max_drawdown_kill": 0.15}


def _write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj), encoding="utf-8")


def _corrupt(name):
    st.STATE_DIR.mkdir(parents=True, exist_ok=True)
    (st.STATE_DIR / name).write_text("{not json")


@pytest.fixture
def root(tmp_path):
    _write(tmp_path / "config" / "ops.json", {"risk": OPS_RISK})
    _write(tmp_path / "config" / "llm.json", {"daily_token_budget": 1000})
    _write(tmp_path / "config" / "framework.json", {"enabled": True})
    return tmp_path


def _item(r, name):
    return next(i for i in r["items"] if i["name"] == name)


def _validated(root, monkeypatch):
    from algolab.backtest import validate as v
    monkeypatch.setattr(v, "config_fingerprint", lambda: "abc")
    _write(root / "reports" / "validation.json", {"passed": True, "reasons": [], "fingerprint": "abc"})


# ---------- D3: the panel uses the kill switch's figures

def test_a_withdrawal_does_not_show_as_a_drawdown(root):
    # Same calls the live cycle makes: baseline 0 at the first cycle, then 2000 is withdrawn.
    assert R.check_limits(10000.0, OPS_RISK, net_deposits=0.0)[0] is True
    ok, _, breach = R.check_limits(8000.0, OPS_RISK, net_deposits=-2000.0)
    assert ok is True and breach is False                       # the bot does not trip
    st.write_json("framework_last_cycle.json", {"ts": "t", "equity": 8000.0, "net_deposits": -2000.0})
    dd = _item(panels.risk(root), "Drawdown (ops, kill switch)")
    assert dd["status"] == "ok" and dd["used_pct"] == 0.0


def test_a_deposit_after_a_loss_shows_the_loss_the_bot_sees(root):
    R.check_limits(10000.0, OPS_RISK, net_deposits=0.0)
    ok, why, _ = R.check_limits(14200.0, OPS_RISK, net_deposits=5000.0)   # 800 lost, 5000 deposited
    assert ok is False and "daily loss" in why                  # the bot is paused on daily loss
    st.write_json("framework_last_cycle.json", {"ts": "t", "equity": 14200.0, "net_deposits": 5000.0})
    daily = _item(panels.risk(root), "Daily loss (ops)")
    assert daily["status"] == "breach" and daily["used_pct"] == 8.0


def test_the_panel_reads_the_same_peak_and_day_start_as_the_kill_switch(root):
    R.check_limits(10000.0, OPS_RISK, net_deposits=0.0)
    R.check_limits(9500.0, OPS_RISK, net_deposits=0.0)
    st.write_json("framework_last_cycle.json", {"ts": "t", "equity": 9500.0, "net_deposits": 0.0})
    daily = _item(panels.risk(root), "Daily loss (ops)")
    assert daily["used_pct"] == 5.0 and daily["status"] == "breach"


def test_no_deposit_figure_from_a_cycle_is_unknown_not_ok(root):
    R.check_limits(10000.0, OPS_RISK, net_deposits=0.0)
    st.write_json("framework_last_cycle.json", {"ts": "t", "equity": 9500.0})     # no net_deposits recorded
    r = panels.risk(root)
    assert r["items"] and all(i["status"] == "unknown" for i in r["items"])


# ---------- D4: corrupt risk.json is unknown, never 0 % and ok

def test_a_corrupt_risk_file_shows_unknown_for_every_limit(root):
    _corrupt("risk.json")
    st.write_json("framework_last_cycle.json", {"ts": "t", "equity": 7000.0})
    r = panels.risk(root)
    assert r["items"], "the limits are still listed"
    for i in r["items"]:
        assert i["status"] == "unknown" and i["used_pct"] is None
    assert "ok" not in {i["status"] for i in r["items"]}


def test_a_corrupt_risk_file_blocks_trading_in_status(root, monkeypatch):
    _validated(root, monkeypatch)
    automation.set_enabled(True, "test")
    _corrupt("risk.json")
    s = panels.status(root)
    assert s["can_trade"] is False
    assert any("risk.json" in h for h in s["halts"])


def test_a_corrupt_positions_file_blocks_trading_in_status(root, monkeypatch):
    _validated(root, monkeypatch)
    automation.set_enabled(True, "test")
    _corrupt("framework_positions.json")
    s = panels.status(root)
    assert s["can_trade"] is False
    assert any("framework_positions.json" in h for h in s["halts"])


# ---------- D5: status never says can_trade with automation or the framework off

def test_can_trade_is_false_when_automation_and_framework_are_off(root, monkeypatch):
    _validated(root, monkeypatch)
    _write(root / "config" / "framework.json", {"enabled": False})
    s = panels.status(root)
    assert s["can_trade"] is False
    assert any("automation off" in h for h in s["halts"])
    assert any("framework disabled" in h for h in s["halts"])


def test_can_trade_is_false_when_only_automation_is_off(root, monkeypatch):
    _validated(root, monkeypatch)
    s = panels.status(root)
    assert s["can_trade"] is False and any("automation off" in h for h in s["halts"])


def test_can_trade_is_true_only_when_everything_allows_it(root, monkeypatch):
    _validated(root, monkeypatch)
    automation.set_enabled(True, "test")
    s = panels.status(root)
    assert s["halts"] == [] and s["can_trade"] is True
