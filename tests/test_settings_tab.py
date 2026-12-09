"""Plan 6.13: settings tab (MT5 and Forex Factory secrets, Forex Factory schedule), trade-setup audit rows, and the
write gate. Temp folders only. The sentinel must never appear in a response, an audit row or a plain .env."""
import base64
import json
import os

import pytest
from cryptography.fernet import Fernet

from algolab.dashboard import settings as SET
from algolab.dashboard import trade_setup as ts
from algolab.ops import secrets as S
from algolab.ops import state as st

SENTINEL = "SENTINEL-depth-key-9931"


@pytest.fixture
def keyfile(tmp_path, monkeypatch):
    key = tmp_path / "keys" / "algolab.key"
    key.parent.mkdir()
    key.write_bytes(Fernet.generate_key())
    os.chmod(key, 0o600)
    monkeypatch.setenv("ALGOLAB_KEY_FILE", str(key))
    return key


@pytest.fixture
def root(tmp_path, keyfile):
    cfg = tmp_path / "config"
    cfg.mkdir()
    from algolab.framework import prop as P
    prop = json.load(open(P.PROP_CONFIG))
    prop["news"]["scraper_enabled"] = False         # the schedule tests start from "off", whatever prop.json says
    (cfg / "prop.json").write_text(json.dumps(prop, indent=2) + "\n")
    from algolab.profile import ROOT as REPO
    (cfg / "risk.json").write_text((REPO / "config" / "risk.json").read_text())
    (tmp_path / ".env").write_text("")
    return tmp_path


def audit_rows(name):
    p = st.STATE_DIR / name
    return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


# ---- secrets ----------------------------------------------------------------------------------
def test_a_saved_secret_is_encrypted_and_shown_only_masked(root):
    out = SET.save_secret("DEPTH_FEED_KEY", SENTINEL, root=root, allow_writes=True)
    assert out == {"key": "DEPTH_FEED_KEY", "set": True, "masked": "****9931"}
    assert SENTINEL not in (root / ".env").read_text()
    assert SENTINEL not in json.dumps(SET.status(root))


def test_the_audit_row_holds_masked_values_only(root):
    SET.save_secret("DEPTH_FEED_KEY", SENTINEL, root=root, allow_writes=True)
    SET.save_secret("DEPTH_FEED_KEY", "NEW-" + SENTINEL, root=root, allow_writes=True)
    rows = audit_rows("settings_changes.jsonl")
    assert [r["field"] for r in rows] == ["DEPTH_FEED_KEY", "DEPTH_FEED_KEY"]
    assert rows[0]["old"] is None and rows[0]["new"] == "****9931"
    assert rows[1]["old"] == "****9931"
    assert SENTINEL not in (st.STATE_DIR / "settings_changes.jsonl").read_text()


def test_secrets_are_refused_when_writes_are_off(root):
    with pytest.raises(SET.SettingsError, match="DASH_ALLOW_WRITES"):
        SET.save_secret("DEPTH_FEED_KEY", SENTINEL, root=root, allow_writes=False)
    assert (root / ".env").read_text() == ""


def test_only_settings_fields_can_be_written(root):
    with pytest.raises(SET.SettingsError, match="not a settings field"):
        SET.save_secret("PATH", "x", root=root, allow_writes=True)
    with pytest.raises(SET.SettingsError, match="empty"):
        SET.save_secret("FF_PASSWORD", "   ", root=root, allow_writes=True)


def test_status_reports_unset_keys_as_not_set(root):
    s = SET.status(root)
    mt5 = {f["key"]: f for f in s["mt5"]}
    assert mt5["MT5_PASSWORD"]["set"] is False and mt5["MT5_PASSWORD"]["masked"] is None


def test_a_plain_text_secret_is_flagged_not_shown(root):
    (root / ".env").write_text(f"FF_PASSWORD={SENTINEL}\n")
    f = {x["key"]: x for x in SET.status(root)["forex_factory"]}["FF_PASSWORD"]
    assert f["set"] is True and "save it again" in f["masked"] and SENTINEL not in json.dumps(f)


# ---- Forex Factory schedule -----------------------------------------------------------------------
def test_the_schedule_saves_with_a_backup_and_audit_rows(root):
    out = SET.save_forex_factory(scraper_enabled=True, fetch_time_ist="04:15", root=root, allow_writes=True)
    assert out == {"scraper_enabled": True, "fetch_time_ist": "04:15"}
    news = json.loads((root / "config" / "prop.json").read_text())["news"]
    assert news["scraper_enabled"] is True and news["fetch_time_ist"] == "04:15"
    assert (root / "config" / "prop.json.bak").exists()
    rows = audit_rows("settings_changes.jsonl")
    assert {r["field"] for r in rows} == {"news.scraper_enabled", "news.fetch_time_ist"}


def test_an_unchanged_schedule_writes_no_audit_row(root):
    SET.save_forex_factory(scraper_enabled=False, fetch_time_ist="03:00", root=root, allow_writes=True)
    assert audit_rows("settings_changes.jsonl") == []


@pytest.mark.parametrize("bad", ["25:00", "3:00", "03:0", "noon"])
def test_a_bad_fetch_time_is_refused(root, bad):
    with pytest.raises(SET.SettingsError, match="HH:MM"):
        SET.save_forex_factory(scraper_enabled=False, fetch_time_ist=bad, root=root, allow_writes=True)


def test_the_schedule_is_refused_when_writes_are_off(root):
    with pytest.raises(SET.SettingsError, match="DASH_ALLOW_WRITES"):
        SET.save_forex_factory(scraper_enabled=True, fetch_time_ist="04:00", root=root, allow_writes=False)
    assert json.loads((root / "config" / "prop.json").read_text())["news"]["scraper_enabled"] is False


# ---- trade setup audit rows and the stale-validation signal -----------------------------------------
@pytest.fixture
def setup_root(tmp_path, monkeypatch):
    monkeypatch.delenv("ALGOLAB_PROFILE", raising=False)
    cfg = tmp_path / "config"

    def w(p, obj):
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, indent=2) + "\n")
    w(cfg / "framework.json", {"enabled": False, "risk_per_trade": 0.005, "strategies": [
        {"type": "seq_engulfing", "enabled": False, "params": {"htf": "H4", "mtf": "D1", "ltf": "M15", "fib_pct": 0.886}}]})
    w(cfg / "live.json", {"risk_per_trade": 0.005, "max_lots": 0.5})
    w(cfg / "ops.json", {"symbols": ["EURUSD", "GBPUSD"], "risk": {"max_daily_loss": 0.03}})
    w(cfg / "profiles" / "local.json", {"name": "local", "scanner": {"htf": "H4"}})
    return tmp_path


def test_a_trade_setup_change_writes_one_audit_row_per_field_and_flags_validation(setup_root):
    out = ts.save_setup({"htf": "H1", "mtf": "D1", "ltf": "M15", "risk_pct": 0.5, "symbols": ["EURUSD", "GBPUSD"]},
                        setup_root, allow_writes=True)
    rows = audit_rows("setup_changes.jsonl")
    assert [r["field"] for r in rows] == ["htf"] and rows[0]["old"] == "H4" and rows[0]["new"] == "H1"
    assert out["needs_validate"] is True


def test_an_unchanged_trade_setup_writes_no_audit_row(setup_root):
    ts.save_setup({"htf": "H4", "mtf": "D1", "ltf": "M15", "risk_pct": 0.5, "symbols": ["EURUSD", "GBPUSD"]},
                  setup_root, allow_writes=True)
    assert audit_rows("setup_changes.jsonl") == []


# ---- the API: write gate and masking ----------------------------------------------------------------
def _basic(user="owner", pw="correct-horse"):
    return "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()


@pytest.fixture
def client(monkeypatch, root, owner_account):
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    from algolab.dashboard import api
    import base64
    monkeypatch.setattr(api, "ROOT", root)
    monkeypatch.setattr(SET, "ROOT", root)
    client = TestClient(api.app)
    client.headers.update({"Authorization": "Basic " + base64.b64encode(f"owner:{owner_account}".encode()).decode()})
    return client, root


def test_api_secret_write_is_blocked_without_the_flag(client, monkeypatch):
    c, root = client
    monkeypatch.delenv("DASH_ALLOW_WRITES", raising=False)
    res = c.put("/api/settings/secret", json={"key": "FF_PASSWORD", "value": SENTINEL},
                headers={"Authorization": _basic()})
    assert res.status_code == 403 and (root / ".env").read_text() == ""


def test_api_secret_write_returns_masked_and_never_the_full_value(client, monkeypatch):
    c, root = client
    monkeypatch.setenv("DASH_ALLOW_WRITES", "true")
    res = c.put("/api/settings/secret", json={"key": "FF_PASSWORD", "value": SENTINEL},
                headers={"Authorization": _basic()})
    assert res.status_code == 200 and res.json()["masked"] == "****9931"
    got = c.get("/api/settings", headers={"Authorization": _basic()})
    assert got.status_code == 200 and SENTINEL not in got.text


def test_api_schedule_write_with_bad_time_is_400(client, monkeypatch):
    c, _ = client
    monkeypatch.setenv("DASH_ALLOW_WRITES", "true")
    res = c.put("/api/settings/forex-factory", json={"scraper_enabled": True, "fetch_time_ist": "99:99"},
                headers={"Authorization": _basic()})
    assert res.status_code == 400


# ---- session window and peg top-up count ----------------------------------------------------------
def test_the_session_window_saves_and_is_audited(root):
    out = SET.save_session_window(start="13:30", end="20:00", root=root, allow_writes=True)
    assert out == {"start": "13:30", "end": "20:00"}
    assert json.loads((root / "config" / "prop.json").read_text())["session_window_ist"] == {
        "start": "13:30", "end": "20:00"}
    assert audit_rows("settings_changes.jsonl")[-1] == {
        **audit_rows("settings_changes.jsonl")[-1], "field": "session_window_ist", "old": None,
        "new": {"start": "13:30", "end": "20:00"}}


def test_clearing_the_session_window_sets_it_back_to_none(root):
    SET.save_session_window(start="13:30", end="20:00", root=root, allow_writes=True)
    assert SET.save_session_window(start=None, end=None, root=root, allow_writes=True) is None
    assert json.loads((root / "config" / "prop.json").read_text())["session_window_ist"] is None


def test_a_half_filled_or_bad_session_window_is_refused(root):
    with pytest.raises(SET.SettingsError, match="both be HH:MM"):
        SET.save_session_window(start="13:30", end=None, root=root, allow_writes=True)
    with pytest.raises(SET.SettingsError, match="both be HH:MM"):
        SET.save_session_window(start="25:00", end="20:00", root=root, allow_writes=True)
    assert json.loads((root / "config" / "prop.json").read_text())["session_window_ist"] is None


def test_the_session_window_is_refused_when_writes_are_off(root):
    with pytest.raises(SET.SettingsError, match="DASH_ALLOW_WRITES"):
        SET.save_session_window(start="13:30", end="20:00", root=root, allow_writes=False)


def test_the_peg_top_up_count_saves_and_is_audited(root):
    (root / "config" / "risk.json").write_text(json.dumps(
        {"per_cycle_loss_ceiling_pct": 0.5, "per_order_max_loss_pct": 0.4, "portfolio_cap_pct": 8.0,
         "per_symbol_cap_pct": 2.5, "aggressive_share_pct": 60, "aggressive_share_min_pct": 50,
         "aggressive_share_max_pct": 80, "internal_buffer_pct": 8.0, "sizing_stop_atr_mult": 1.0,
         "sizing_stop_buffer_pct": 0.05, "spread_window_bars": 100, "spread_limit_mult": 1.5,
         "peg_tick_size_ticks": 1, "peg_bid_fraction": 0.5, "peg_max_attempts": 3, "peg_wait_seconds": 5,
         "peg_topup_attempts": 2, "target_rr": None, "max_open_lots_per_instrument": None}))
    assert SET.save_peg_topup(attempts=4, root=root, allow_writes=True) == 4
    assert json.loads((root / "config" / "risk.json").read_text())["peg_topup_attempts"] == 4
    assert audit_rows("settings_changes.jsonl")[-1]["field"] == "peg_topup_attempts"


@pytest.mark.parametrize("bad", [0, -1, 1.5, "3", True, None])
def test_a_bad_top_up_count_is_refused(root, bad):
    with pytest.raises(SET.SettingsError, match="whole number"):
        SET.save_peg_topup(attempts=bad, root=root, allow_writes=True)


def test_the_status_shows_the_window_and_the_top_up_count(root):
    s = SET.status(root)
    assert s["session_window"] is None
    assert s["peg_topup_attempts"] == 2                     # the shipped value
