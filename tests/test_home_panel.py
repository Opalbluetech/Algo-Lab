"""Dashboard audit D1 and D8: the home page is fed from state, not from a random demo.

A value with no data is None (the page shows "no data"). Nothing is invented. The headline figures are EV per
trade, profit factor, win rate, R multiple and risk use. Today's P&L is secondary. R is the journal's r as
recorded; this module does not compute it from money or price distance (audit D7)."""
import json

import pytest

from algolab.dashboard import panels
from algolab.ops import automation
from algolab.ops import journal
from algolab.ops import state as st


def _write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj), encoding="utf-8")


@pytest.fixture
def root(tmp_path):
    _write(tmp_path / "config" / "ops.json", {"risk": {"max_daily_loss": 0.03, "max_drawdown_kill": 0.15}})
    _write(tmp_path / "config" / "llm.json", {"daily_token_budget": 1000})
    _write(tmp_path / "config" / "framework.json", {"enabled": True})
    return tmp_path


def _close(ticket, pnl, r_entry_sl=(1.10, 1.09)):
    """A closed trade written through the journal. Its r is computed by the journal (not by this test)."""
    journal.record_open(source="framework", strategy="seq_x", symbol="EURUSD", side="BUY", ticket=ticket,
                        lots=0.1, entry=r_entry_sl[0], sl=r_entry_sl[1], tp=None,
                        risk=100.0)            # planned loss at the stop, account currency (audit A5)
    journal.record_close({"strategy": "seq_x", "symbol": "EURUSD", "reason": "SL", "price": 1.09,
                          "ticket": ticket, "pnl": pnl})


def test_with_no_data_every_headline_value_is_none(root):
    h = panels.home(root)
    assert h["has_data"] is False
    p = h["perf"]
    assert p["ev_r"] is None and p["profit_factor"] is None and p["win_rate_pct"] is None
    assert p["r_multiple"] is None and p["pnl_total"] is None and p["closed_trades"] == 0
    assert h["equity"] is None and h["today_pnl"] is None and h["risk"]["items"] == []
    assert h["trades"] == [] and h["equity_rows"] == []


def test_headline_figures_come_from_the_journal(root):
    _close(1, 20.0)        # the journal records r = pnl / planned risk (100) for this trade
    _close(2, -10.0)
    _close(3, 30.0)
    h = panels.home(root)
    p = h["perf"]
    assert p["closed_trades"] == 3
    assert p["win_rate_pct"] == pytest.approx(66.7, abs=0.1)
    assert p["profit_factor"] == pytest.approx(5.0)            # 50 won / 10 lost
    rs = [r["r"] for r in journal.read() if r.get("kind") == "close"]
    assert p["r_multiple"] == pytest.approx(sum(rs), abs=0.02)   # total of the journal's own r values
    assert p["ev_r"] == pytest.approx(sum(rs) / 3, abs=0.02)


def test_an_unknown_pnl_close_is_not_counted_in_the_stats(root):
    _close(1, 20.0)
    journal.record_open(source="framework", strategy="seq_x", symbol="EURUSD", side="BUY", ticket=9,
                        lots=0.1, entry=1.1, sl=1.09, tp=None)
    journal.record_close({"strategy": "seq_x", "symbol": "EURUSD", "reason": "SL", "price": 1.09,
                          "ticket": 9, "pnl": None})
    p = panels.home(root)["perf"]
    assert p["closed_trades"] == 1 and p["win_rate_pct"] == 100.0


def test_home_says_the_bot_cannot_trade_while_automation_is_off(root):
    h = panels.home(root)
    assert h["can_trade"] is False and h["automation"] is False
    assert any("automation off" in x for x in h["halts"])


def test_a_corrupt_risk_file_makes_risk_use_unknown(root):
    st.STATE_DIR.mkdir(parents=True, exist_ok=True)
    (st.STATE_DIR / "risk.json").write_text("{not json")
    st.write_json("framework_last_cycle.json", {"ts": "t", "equity": 9000.0, "net_deposits": 0.0})
    h = panels.home(root)
    assert h["risk"]["items"] and all(i["status"] == "unknown" for i in h["risk"]["items"])
    assert h["can_trade"] is False


def test_the_page_payload_has_no_simulated_flag_set(root):
    h = panels.home(root)
    assert "simulated" not in h or h["simulated"] is False
    assert h["source"] == "state"


def test_recent_trades_show_the_journal_r_unchanged(root):
    _close(1, 20.0)
    recorded = [r for r in journal.read() if r.get("kind") == "close"][0]["r"]
    shown = [t for t in panels.home(root)["trades"] if t["kind"] == "close"][0]
    assert shown["R"] == round(recorded, 2)                    # display only: no R computed here (audit D7)


def test_api_home_needs_a_session_and_returns_the_payload(tmp_path, monkeypatch, owner_account):
    pytest.importorskip("httpx")
    import base64
    from fastapi.testclient import TestClient
    from algolab.dashboard import api
    client = TestClient(api.app)
    auth = {"Authorization": "Basic " + base64.b64encode(b"owner:correct-horse").decode()}
    assert client.get("/api/home").status_code == 401
    r = client.get("/api/home", headers=auth)
    assert r.status_code == 200
    body = r.json()
    assert body["has_data"] is False and body["perf"]["ev_r"] is None
