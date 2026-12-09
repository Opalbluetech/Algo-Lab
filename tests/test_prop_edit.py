"""Dashboard prop-rule editor (flat config/prop.json): validated, backed up, audited, never silently wrong."""
import json
import shutil
from pathlib import Path

import pytest

from algolab.dashboard import prop_edit as pe
from algolab.framework.prop import PROP_STATE, PropError
from algolab.ops import state as st

REPO_PROP = Path(__file__).resolve().parents[1] / "config" / "prop.json"


@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    shutil.copy(REPO_PROP, tmp_path / "config" / "prop.json")
    monkeypatch.setattr(st, "STATE_DIR", tmp_path / "state")
    return tmp_path


def _cfg(root):
    return json.loads((root / "config" / "prop.json").read_text())


def test_get_active_lists_every_editable_rule(root):
    view = pe.get_active(root)
    assert view["profile"] == _cfg(root)["firm"]
    assert {f["name"] for f in view["fields"]} == set(pe.TYPES)
    assert set(view["rules"]) == set(pe.TYPES)
    assert view["enabled"] is _cfg(root)["enabled"] and view["saved_state"] is None


def test_valid_save_applies_backs_up_and_audits(root):
    firm = _cfg(root)["firm"]
    flip = not _cfg(root)["weekend_hold_allowed"]
    res = pe.save_rules(root, {"max_daily_loss_pct": "4.5", "weekend_hold_allowed": str(flip).lower(),
                               "max_lots_total": 2})
    assert res["changes"]["max_daily_loss_pct"]["to"] == 4.5
    assert res["changes"]["weekend_hold_allowed"]["to"] is flip
    r = _cfg(root)
    assert r["max_daily_loss_pct"] == 4.5 and r["weekend_hold_allowed"] is flip and r["max_lots_total"] == 2.0
    assert (root / "config" / "prop.json.bak").exists()
    audit = (root / "state" / "prop_changes.jsonl").read_text().strip().splitlines()
    assert len(audit) == 1 and json.loads(audit[0])["profile"] == firm


def test_no_change_writes_nothing(root):
    before = (root / "config" / "prop.json").read_text()
    assert pe.save_rules(root, {"account_size_usd": _cfg(root)["account_size_usd"]})["changes"] == {}
    assert (root / "config" / "prop.json").read_text() == before
    assert not (root / "state").exists()


@pytest.mark.parametrize("updates", [
    {"max_daily_loss_pct": 0},                       # must be > 0
    {"consistency_limit_pct": 150},                  # must be <= 100
    {"min_trading_days": 1.5},                       # whole number only
    {"automation_allowed": "maybe"},                 # not a boolean
    {"max_daily_loss_pct": "abc"},                   # not a number
    {"max_daily_loss_pct": "nan"},                   # not finite
    {"enabled": True},                               # not editable here
    {"firm": "Other"},                               # not editable here
    {"account_size_usd": -1},                        # must be > 0
])
def test_invalid_values_refused_and_file_unchanged(root, updates):
    before = (root / "config" / "prop.json").read_text()
    with pytest.raises(PropError):
        pe.save_rules(root, updates)
    assert (root / "config" / "prop.json").read_text() == before
    assert not (root / "config" / "prop.json.bak").exists()


def test_account_size_locked_while_state_saved(root):
    firm = _cfg(root)["firm"]
    st.write_json(PROP_STATE, {"profile": firm, "status": "ACTIVE"})
    with pytest.raises(PropError, match="account_size_usd"):
        pe.save_rules(root, {"account_size_usd": 20000})
    assert pe.save_rules(root, {"profit_target_pct": 8})["changes"]      # other rules still editable


def test_instrument_list_typed_in_the_dashboard_is_cleaned_and_saved(root):
    res = pe.save_rules(root, {"allowed_instruments": " eurusd, usdjpy ,XAUUSD,EURUSD,, "})
    assert _cfg(root)["allowed_instruments"] == ["EURUSD", "USDJPY", "XAUUSD"]
    assert res["changes"]["allowed_instruments"]["to"] == ["EURUSD", "USDJPY", "XAUUSD"]


def test_instrument_list_without_xauusd_is_refused(root):
    before = (root / "config" / "prop.json").read_text()
    with pytest.raises(PropError, match="XAUUSD"):
        pe.save_rules(root, {"allowed_instruments": "EURUSD, USDJPY"})
    assert (root / "config" / "prop.json").read_text() == before


def test_blank_instrument_list_means_not_set(root):
    pe.save_rules(root, {"allowed_instruments": "EURUSD, XAUUSD"})
    pe.save_rules(root, {"allowed_instruments": ""})
    assert _cfg(root)["allowed_instruments"] is None


def test_account_size_editable_with_no_state(root):
    assert pe.save_rules(root, {"account_size_usd": 20000})["changes"]["account_size_usd"]["to"] == 20000


def test_drawdown_type_is_a_choice_static_or_trailing(root):
    assert pe.save_rules(root, {"drawdown_type": "trailing"})["changes"]["drawdown_type"]["to"] == "trailing"
    with pytest.raises(PropError):
        pe.save_rules(root, {"drawdown_type": "dynamic"})
    assert _cfg(root)["drawdown_type"] == "trailing"


def test_firm_name_is_reference_only_and_does_not_change_the_profile(root):
    firm = _cfg(root)["firm"]
    res = pe.save_rules(root, {"firm_name": "  Acme Funding  "})
    assert res["changes"]["firm_name"]["to"] == "Acme Funding"
    assert res["profile"] == firm and _cfg(root)["firm"] == firm
    assert pe.save_rules(root, {"firm_name": ""})["changes"]["firm_name"]["to"] is None


# ---- news restriction: on/off and the minutes before and after each event ----

def test_news_restriction_fields_are_shown_and_saved_with_an_audit_row(root):
    assert pe.get_active(root)["news"]["blackout_before_min"] == 10
    out = pe.save_rules(root, {"news.scraper_enabled": "false", "news.blackout_before_min": "5",
                               "news.blackout_after_min": 12})
    assert out["changes"]["news.scraper_enabled"] == {"from": True, "to": False}
    news = _cfg(root)["news"]
    assert news["scraper_enabled"] is False and news["blackout_before_min"] == 5 and news["blackout_after_min"] == 12
    rows = [json.loads(x) for x in (st.STATE_DIR / "prop_changes.jsonl").read_text().splitlines()]
    assert "news.blackout_after_min" in rows[-1]["changes"]


@pytest.mark.parametrize("updates", [{"news.blackout_before_min": -1}, {"news.scraper_enabled": "maybe"},
                                     {"news.unknown_field": 1}])
def test_invalid_news_values_are_refused_and_nothing_is_saved(root, updates):
    before = (root / "config" / "prop.json").read_text()
    with pytest.raises(PropError):
        pe.save_rules(root, updates)
    assert (root / "config" / "prop.json").read_text() == before
