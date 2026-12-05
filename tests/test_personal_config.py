"""Personal-account risk config: range checks, live blockers, fingerprint coverage, dashboard write gating.

Placeholder values in config/personal.json are the owner's to adjust in the dashboard. These tests check the
rules around them, not the numbers themselves."""
import json
import shutil
from pathlib import Path

import pytest

from algolab.backtest import validate
from algolab.dashboard import personal_edit as pe
from algolab.framework import personal as pr
from algolab.ops import state as st

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(REPO / "config", tmp_path / "config")
    monkeypatch.setattr(st, "STATE_DIR", tmp_path / "state")
    return tmp_path


def _base():
    return json.loads((REPO / "config" / "personal.json").read_text())["rules"]


# ---- loader and range checks ----

def test_shipped_personal_config_loads_and_has_every_field():
    rules = pr.PersonalRules.from_dict(_base())
    assert set(pr.TYPES) == set(pr.PersonalRules.__dataclass_fields__)
    assert rules.aggressive_share_pct == 60


@pytest.mark.parametrize("value", [49, 81, 0, 100.5])
def test_aggressive_share_outside_50_to_80_is_refused_not_clamped(value):
    d = _base()
    d["aggressive_share_pct"] = value
    with pytest.raises(pr.PersonalError, match="aggressive_share_pct"):
        pr.PersonalRules.from_dict(d)


@pytest.mark.parametrize("value", [50, 80])
def test_aggressive_share_at_bounds_is_accepted(value):
    d = _base()
    d["aggressive_share_pct"] = value
    assert pr.PersonalRules.from_dict(d).aggressive_share_pct == value


@pytest.mark.parametrize("field", ["per_cycle_loss_ceiling_pct", "per_order_max_loss_pct",
                                   "portfolio_cap_pct", "per_symbol_cap_pct", "internal_buffer_pct"])
def test_loss_and_cap_percentages_must_be_positive(field):
    for bad in (0, -1.0):
        d = _base()
        d[field] = bad
        with pytest.raises(pr.PersonalError, match=field):
            pr.PersonalRules.from_dict(d)


def test_bool_and_text_are_not_numbers():
    d = _base()
    d["portfolio_cap_pct"] = True
    with pytest.raises(pr.PersonalError):
        pr.PersonalRules.from_dict(d)
    d = _base()
    d["portfolio_cap_pct"] = "lots"
    with pytest.raises(pr.PersonalError):
        pr.PersonalRules.from_dict(d)


def test_unknown_field_is_refused():
    d = _base()
    d["secret_mode"] = True
    with pytest.raises(pr.PersonalError, match="unknown"):
        pr.PersonalRules.from_dict(d)


def test_missing_field_is_refused():
    d = _base()
    del d["portfolio_cap_pct"]
    with pytest.raises(pr.PersonalError, match="portfolio_cap_pct"):
        pr.PersonalRules.from_dict(d)


# ---- live blockers: fail closed ----

def test_null_target_rr_blocks_live():
    rules = pr.PersonalRules.from_dict(_base())
    assert rules.target_rr is None
    assert any("target_rr" in b for b in pr.live_blockers(rules))


def test_numeric_target_rr_clears_its_blocker():
    d = _base()
    d["target_rr"] = 2.0
    assert not any("target_rr" in b for b in pr.live_blockers(pr.PersonalRules.from_dict(d)))


def test_null_max_open_lots_per_instrument_means_calculated_and_does_not_block():
    rules = pr.PersonalRules.from_dict(_base())
    assert rules.max_open_lots_per_instrument is None
    assert not any("max_open_lots" in b for b in pr.live_blockers(rules))


# ---- editor ----

def test_editor_view_lists_every_field_and_saved_config_status(root):
    view = pe.get_active(root)
    assert {f["name"] for f in view["fields"]} == set(pr.TYPES)
    assert view["live_blockers"]                      # target_rr is still null


def test_valid_save_applies_backs_up_and_audits(root):
    res = pe.save_settings(root, {"portfolio_cap_pct": "7.5", "aggressive_share_pct": 70})
    assert res["changes"]["portfolio_cap_pct"] == {"from": 8.0, "to": 7.5}
    saved = json.loads((root / "config" / "personal.json").read_text())["rules"]
    assert saved["portfolio_cap_pct"] == 7.5 and saved["aggressive_share_pct"] == 70
    assert (root / "config" / "personal.json.bak").exists()
    line = json.loads((root / "state" / "personal_changes.jsonl").read_text().splitlines()[-1])
    assert line["changes"]["aggressive_share_pct"]["to"] == 70


def test_refused_save_changes_nothing_and_writes_no_audit(root):
    before = (root / "config" / "personal.json").read_text()
    with pytest.raises(pr.PersonalError):
        pe.save_settings(root, {"portfolio_cap_pct": 7.0, "aggressive_share_pct": 81})
    assert (root / "config" / "personal.json").read_text() == before
    assert not (root / "state" / "personal_changes.jsonl").exists()


def test_editor_refuses_fields_it_does_not_own(root):
    with pytest.raises(pr.PersonalError, match="not editable"):
        pe.save_settings(root, {"secret_mode": True})


def test_unchanged_save_is_a_no_op(root):
    res = pe.save_settings(root, {"portfolio_cap_pct": 8.0})
    assert res["changes"] == {}
    assert not (root / "state" / "personal_changes.jsonl").exists()


# ---- fingerprint covers both account configs ----

def _fingerprint_with(root, monkeypatch):
    monkeypatch.setattr(validate, "ROOT", root)
    monkeypatch.setattr(validate, "FRAMEWORK_CONFIG", root / "config" / "framework.json")
    return validate.config_fingerprint()


@pytest.mark.parametrize("name,key,value", [
    ("personal.json", "portfolio_cap_pct", 7.0),
    ("prop.json", "max_daily_loss_pct", 3.0),
])
def test_fingerprint_changes_when_an_account_config_changes(root, monkeypatch, name, key, value):
    before = _fingerprint_with(root, monkeypatch)
    path = root / "config" / name
    data = json.loads(path.read_text())
    if name == "personal.json":
        data["rules"][key] = value
    else:
        data["profiles"][data["active_profile"]]["rules"][key] = value
    path.write_text(json.dumps(data))
    assert _fingerprint_with(root, monkeypatch) != before


# ---- dashboard write gating ----

def test_writes_are_off_unless_dash_allow_writes_is_true(monkeypatch):
    from algolab.dashboard import security
    monkeypatch.delenv("DASH_ALLOW_WRITES", raising=False)
    assert security.writes_enabled() is False
    monkeypatch.setenv("DASH_ALLOW_WRITES", "true")
    assert security.writes_enabled() is True


# ---- HTTP: the write route is refused without DASH_ALLOW_WRITES, and accepted with it ----

def _client(monkeypatch, root, writes: str):
    from fastapi.testclient import TestClient
    from algolab.dashboard import api
    monkeypatch.setattr(api, "ROOT", root)
    monkeypatch.setenv("DASH_PASSWORD", "pw")
    monkeypatch.setenv("DASH_ALLOW_WRITES", writes)
    import base64
    auth = {"Authorization": "Basic " + base64.b64encode(b"user:pw").decode()}
    return TestClient(api.app), auth


def test_put_personal_is_refused_when_writes_are_off(root, monkeypatch):
    client, auth = _client(monkeypatch, root, "false")
    before = (root / "config" / "personal.json").read_text()
    r = client.put("/api/personal", json={"rules": {"portfolio_cap_pct": 7}}, headers=auth)
    assert r.status_code == 403
    assert (root / "config" / "personal.json").read_text() == before


def test_put_personal_saves_when_writes_are_on_and_refuses_bad_values(root, monkeypatch):
    client, auth = _client(monkeypatch, root, "true")
    ok = client.put("/api/personal", json={"rules": {"portfolio_cap_pct": 7}}, headers=auth)
    assert ok.status_code == 200 and ok.json()["changes"]["portfolio_cap_pct"]["to"] == 7
    bad = client.put("/api/personal", json={"rules": {"aggressive_share_pct": 81}}, headers=auth)
    assert bad.status_code == 409
    assert json.loads((root / "config" / "personal.json").read_text())["rules"]["aggressive_share_pct"] == 60
