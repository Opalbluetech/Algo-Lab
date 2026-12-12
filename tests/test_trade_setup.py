"""Trade setup (HTF, MTF, LTF, risk): validation, the config map and the write gate. Runs on a temp config tree.
Symbols are not part of trade setup: they are chosen on the Discovery page."""
import json

import pytest

from algolab.dashboard import trade_setup as ts


def _write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv("ALGOLAB_PROFILE", raising=False)
    cfg = tmp_path / "config"
    _write(cfg / "framework.json", {
        "enabled": False, "risk_per_trade": 0.005, "timeframe": "M15",
        "strategies": [
            {"type": "scalp", "enabled": True, "params": {"rsi_n": 14}},
            {"type": "seq_engulfing", "enabled": False,
             "params": {"htf": "H4", "mtf": "D1", "ltf": "M15", "fib_pct": 0.886}},
            {"type": "seq_ocl", "enabled": False,
             "params": {"htf": "H4", "mtf": "D1", "ltf": "M15"}},
        ]})
    _write(cfg / "live.json", {"risk_per_trade": 0.005, "max_lots": 0.5})
    _write(cfg / "ops.json", {"symbols": ["EURUSD", "GBPUSD"], "risk": {"max_daily_loss": 0.03}})
    _write(cfg / "profiles" / "local.json", {"name": "local", "scanner": {"htf": "H4", "rsi_n": 9}})
    return tmp_path


def _setup(**over):
    base = {"htf": "H4", "mtf": "D1", "ltf": "M15", "risk_pct": 0.5}
    base.update(over)
    return base


# ---------- validation ----------

def test_valid_setup_has_no_errors(root):
    assert ts.validate_setup(_setup(), root) == []


def test_htf_must_be_higher_than_ltf(root):
    errs = ts.validate_setup(_setup(htf="M15", mtf="M15", ltf="M15"), root)
    assert any("MTF > HTF > LTF" in e for e in errs)


def test_unknown_timeframes_are_rejected(root):
    errs = ts.validate_setup(_setup(htf="W1", ltf=None), root)
    assert any(e.startswith("Pick an HTF timeframe") for e in errs)
    assert any(e.startswith("Pick an LTF timeframe") for e in errs)


def test_risk_cap_comes_from_daily_loss_limit(root):
    assert ts.risk_cap_pct({"risk": {"max_daily_loss": 0.01}}) == 1.0
    assert ts.risk_cap_pct({"risk": {"max_daily_loss": 0.03}}) == 3.0
    assert ts.risk_cap_pct({}) == ts.RISK_ABS_MAX_PCT
    assert ts.validate_setup(_setup(risk_pct=3.5), root) == ["Risk must be between 0.1% and 3.0%"]


def test_risk_below_minimum_and_non_numeric_are_rejected(root):
    assert ts.validate_setup(_setup(risk_pct=0.05), root)
    assert ts.validate_setup(_setup(risk_pct=None), root) == ["Risk must be a number"]
    assert ts.validate_setup(_setup(risk_pct=True), root) == ["Risk must be a number"]
    assert ts.validate_setup(_setup(risk_pct=float("nan")), root) == ["Risk must be a number"]


def test_mtf_choices_are_checked(root):
    assert "Pick an MTF timeframe" in " ".join(ts.validate_setup(_setup(mtf="H3"), root))


def test_symbols_are_not_validated_here(root):
    """Symbols moved to the Discovery page. A stray symbols key in the request is ignored, not an error."""
    assert ts.validate_setup({**_setup(), "symbols": []}, root) == []


# ---------- read and write ----------

def test_read_setup_maps_config_keys(root):
    s = ts.read_setup(root)
    assert s == {"htf": "H4", "mtf": "D1", "ltf": "M15", "risk_pct": 0.5, "risk_cap_pct": 3.0}
    assert "symbols" not in s


def test_save_is_refused_without_write_permission_and_touches_nothing(root):
    before = (root / "config" / "framework.json").read_text()
    with pytest.raises(ts.SetupError, match="DASH_ALLOW_WRITES"):
        ts.save_setup(_setup(htf="D1"), root, allow_writes=False)
    assert (root / "config" / "framework.json").read_text() == before
    assert not list((root / "config").rglob("*.bak"))


def test_invalid_setup_writes_nothing(root):
    snapshot = {p: p.read_text() for p in (root / "config").rglob("*.json")}
    with pytest.raises(ts.SetupError):
        ts.save_setup(_setup(htf="M5", ltf="M15"), root, allow_writes=True)
    assert {p: p.read_text() for p in (root / "config").rglob("*.json")} == snapshot


def test_save_writes_risk_and_pending_pair_and_keeps_symbols(root):
    """Risk is written now; the timeframe pair is PENDING until activated; the symbols list is never touched."""
    fw_before = json.loads((root / "config" / "framework.json").read_text())
    out = ts.save_setup(_setup(htf="H1", ltf="M30", risk_pct=1.0, symbols=["USDJPY", "AUDUSD"]),
                        root, allow_writes=True)
    cfg = root / "config"
    fw = json.loads((cfg / "framework.json").read_text())
    eng = next(e for e in fw["strategies"] if e["type"] == "seq_engulfing")
    assert eng["params"] == {"htf": "H4", "mtf": "D1", "ltf": "M15", "fib_pct": 0.886}   # live params untouched
    assert fw["timeframe"] == "M15"                                                     # active set unchanged
    assert fw["timeframe_pending"] == {"ltf": "M30", "mtf": "D1", "htf": "H1"}
    assert fw["risk_per_trade"] == 0.01
    assert next(e for e in fw["strategies"] if e["type"] == "scalp")["params"] == {"rsi_n": 14}
    assert fw.get("symbols") == fw_before.get("symbols")                               # no symbol written
    assert json.loads((cfg / "live.json").read_text())["risk_per_trade"] == 0.01
    assert json.loads((cfg / "ops.json").read_text())["symbols"] == ["EURUSD", "GBPUSD"]
    assert out["needs_validate"] is True
    assert out["timeframe_pending"] == {"ltf": "M30", "mtf": "D1", "htf": "H1"}
    assert "symbols_added_disabled" not in out


def test_save_makes_backups_before_replacing(root):
    cfg = root / "config"
    original = (cfg / "framework.json").read_text()
    ts.save_setup(_setup(htf="H1"), root, allow_writes=True)
    assert (cfg / "framework.json.bak").read_text() == original
    assert not (cfg / "framework.json.tmp").exists()


def test_needs_validate_is_false_when_only_the_pair_is_unchanged(root):
    out = ts.save_setup(_setup(), root, allow_writes=True)
    assert out["needs_validate"] is False
    assert out["timeframe_pending"] is None


def test_save_round_trips_through_read(root):
    """The editor shows the ACTIVE timeframe until a pending set is activated."""
    ts.save_setup(_setup(htf="H4", mtf="D1", ltf="M5", risk_pct=2.0), root, allow_writes=True)
    s = ts.read_setup(root)
    assert (s["risk_pct"], s["ltf"]) == (2.0, "M15")
    fw = json.loads((root / "config" / "framework.json").read_text())
    assert fw["timeframe_pending"] == {"ltf": "M5", "mtf": "D1", "htf": "H4"}


def test_save_fails_cleanly_when_framework_has_no_seq_entry(root):
    fw_path = root / "config" / "framework.json"
    fw = json.loads(fw_path.read_text())
    fw["strategies"] = [s for s in fw["strategies"] if not s["type"].startswith("seq_")]
    fw_path.write_text(json.dumps(fw))
    before = {p: p.read_text() for p in (root / "config").rglob("*.json")}
    with pytest.raises(ts.SetupError, match="no seq_"):
        ts.save_setup(_setup(), root, allow_writes=True)
    assert {p: p.read_text() for p in (root / "config").rglob("*.json")} == before


def test_order_is_mtf_then_htf_then_ltf(root):
    with pytest.raises(ts.SetupError, match="MTF > HTF > LTF"):
        ts.save_setup(_setup(htf="H4", mtf="H1", ltf="M5"), root, allow_writes=True)
    with pytest.raises(ts.SetupError, match="MTF > HTF > LTF"):
        ts.save_setup(_setup(htf="H4", mtf="M15", ltf="M15"), root, allow_writes=True)
