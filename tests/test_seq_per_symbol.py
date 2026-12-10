"""Per-symbol seq_* entries: an optional top-level "symbol" key, symbol-aware validation, and risk-scaling slot counts.

Pure dicts and a temporary root only. Nothing here reads or writes the real config/, data/ or state/ folders."""
import json

import pytest

from algolab.backtest import item_validate as IV
from algolab.backtest import validate as V
from algolab.framework import matrix as M


def seq(kind, symbol=None, enabled=True):
    e = {"type": kind, "enabled": enabled, "params": {"htf": "M5", "mtf": "M15", "ltf": "M1", "atr_period": 14}}
    if symbol is not None:
        e["symbol"] = symbol
    return e


def discovered(symbol, enabled=True):
    return {"type": "discovered", "enabled": enabled,
            "params": {"timeframe": "M15", "only_symbol": symbol, "genome": {"fam": "hm_cross", "symbol": symbol}}}


# ---- which symbols an entry runs on ---------------------------------------------------------------

def test_a_keyed_entry_runs_only_on_its_own_enabled_symbol():
    e = seq("seq_ocl", "EURUSD")
    assert M.entry_symbols(e, ["GBPUSD", "EURUSD"]) == ["EURUSD"]
    assert M.entry_symbols(e, ["GBPUSD"]) == []          # its symbol is not enabled: it does not run


def test_a_symbol_less_entry_keeps_running_on_every_enabled_symbol():
    assert M.entry_symbols(seq("seq_engulfing"), ["GBPUSD", "EURUSD"]) == ["GBPUSD", "EURUSD"]


def test_discovered_entries_are_not_keyed_by_this_helper():
    """Discovered entries keep their own behaviour in the live runner: they are not filtered here."""
    assert M.entry_symbol(discovered("GBPUSD")) == ""


# ---- risk-scaling slot count: every enabled entry ----------------------------------------------------

def test_current_live_setup_counts_the_seq_entry_and_the_gbpusd_entry():
    fw = {"strategies": [seq("seq_engulfing"), discovered("GBPUSD"), discovered("EURUSD", enabled=False)]}
    assert M.live_slots(fw, ["GBPUSD"]) == 2            # seq (one symbol) + GBPUSD; EURUSD is disabled


def test_a_symbol_less_seq_entry_counts_once_per_enabled_symbol():
    fw = {"strategies": [seq("seq_engulfing")]}
    assert M.live_slots(fw, ["AUDUSD", "EURUSD", "GBPUSD", "USDJPY"]) == 4


def test_keyed_entries_count_only_when_their_symbol_is_enabled_and_entry_is_on():
    fw = {"strategies": [seq("seq_ocl", "EURUSD"), seq("seq_ocl", "USDJPY"), seq("seq_ocl", "AUDUSD", enabled=False)]}
    assert M.live_slots(fw, ["EURUSD"]) == 1             # USDJPY is not enabled; AUDUSD entry is off


def test_no_enabled_entries_means_zero_slots():
    assert M.live_slots({"strategies": [seq("seq_ocl", "EURUSD", enabled=False)]}, ["EURUSD"]) == 0


# ---- item_validate: uniqueness by (type, symbol) and the keyed replay symbol ------------------------

@pytest.fixture
def root(tmp_path, monkeypatch):
    (tmp_path / "config").mkdir()
    (tmp_path / "reports").mkdir()
    (tmp_path / "config" / "ops.json").write_text(json.dumps({"symbols": ["GBPUSD"]}))
    monkeypatch.setattr(V, "ROOT", tmp_path)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", tmp_path / "config" / "framework.json")
    monkeypatch.setattr(V, "REPORT", tmp_path / "reports" / "validation.json")
    monkeypatch.setattr(V, "item_base_fingerprint", lambda: "test-base")
    return tmp_path


def _write(root, strategies):
    (root / "config" / "framework.json").write_text(json.dumps({"enabled": False, "timeframe": "M1",
                                                               "strategies": strategies}))


def test_same_seq_type_on_two_symbols_is_allowed(root):
    _write(root, [seq("seq_ocl", "EURUSD"), seq("seq_ocl", "GBPUSD")])
    assert IV.precheck_strategy(0) == 0 and IV.precheck_strategy(1) == 1


def test_same_seq_type_on_the_same_symbol_is_refused(root):
    _write(root, [seq("seq_ocl", "EURUSD"), seq("seq_ocl", "EURUSD")])
    with pytest.raises(IV.ScopeError, match="appears 2 times"):
        IV.precheck_strategy(0)


def test_legacy_symbol_less_duplicates_are_still_refused(root):
    _write(root, [seq("seq_ocl"), seq("seq_ocl", "EURUSD")])
    assert IV.precheck_strategy(1) == 1                  # keyed entry: the symbol-less one is not its duplicate
    _write(root, [seq("seq_ocl"), seq("seq_ocl")])
    with pytest.raises(IV.ScopeError, match="appears 2 times"):
        IV.precheck_strategy(0)


def test_a_keyed_entry_is_replayed_on_its_own_symbol_only(root, monkeypatch):
    _write(root, [seq("seq_ocl", "EURUSD")])
    calls = {}

    def fake_replay(cfg, symbols=None, only_strategy=None, timeframe=None, **kw):
        calls.update(symbols=symbols, only_strategy=only_strategy)
        return {"passed": True, "reasons": ["ok"]}
    monkeypatch.setattr(V, "framework_replay", fake_replay)
    IV.validate_strategy(0)
    assert calls == {"symbols": ["EURUSD"], "only_strategy": 0}


def test_a_symbol_less_entry_still_uses_the_enabled_symbols(root, monkeypatch):
    _write(root, [seq("seq_engulfing")])
    calls = {}

    def fake_replay(cfg, symbols=None, only_strategy=None, timeframe=None, **kw):
        calls.update(symbols=symbols)
        return {"passed": True, "reasons": ["ok"]}
    monkeypatch.setattr(V, "framework_replay", fake_replay)
    IV.validate_strategy(0)
    assert calls["symbols"] == ["GBPUSD"]               # from ops.json, as before
