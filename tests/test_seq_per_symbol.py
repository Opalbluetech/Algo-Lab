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
    _write(root, [seq("seq_ocl"), seq("seq_ocl")])
    with pytest.raises(IV.ScopeError, match="appears 2 times"):
        IV.precheck_strategy(0)


def test_symbol_less_entry_next_to_a_keyed_entry_of_the_same_type_is_refused(root):
    """A symbol-less entry trades the keyed symbol too, so the pair double-trades. Refused in either order,
    whether or not either entry is enabled."""
    _write(root, [seq("seq_ocl"), seq("seq_ocl", "EURUSD", enabled=False)])
    with pytest.raises(IV.ScopeError, match="both a symbol-less entry and a keyed"):
        IV.precheck_strategy(0)
    with pytest.raises(IV.ScopeError, match="both a symbol-less entry and a keyed"):
        IV.precheck_strategy(1)
    _write(root, [seq("seq_ocl", "EURUSD"), seq("seq_ocl")])
    with pytest.raises(IV.ScopeError, match="both a symbol-less entry and a keyed"):
        IV.precheck_strategy(1)


def test_symbol_less_and_keyed_of_different_types_are_allowed(root):
    _write(root, [seq("seq_ocl"), seq("seq_engulfing", "EURUSD")])
    assert IV.precheck_strategy(0) == 0 and IV.precheck_strategy(1) == 1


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


# ---- the duplicate guard as a pure helper, and the select --apply refusal -------------------------

def test_seq_clashes_only_names_types_with_both_a_bare_and_a_keyed_entry():
    assert M.seq_clashes([seq("seq_ocl"), seq("seq_ocl", "EURUSD")]) == {"seq_ocl"}
    assert M.seq_clashes([seq("seq_ocl", "EURUSD"), seq("seq_ocl", "GBPUSD")]) == set()
    assert M.seq_clashes([seq("seq_ocl"), seq("seq_engulfing", "EURUSD")]) == set()
    assert M.seq_clashes([seq("seq_ocl"), seq("seq_ocl", "EURUSD", enabled=False)]) == {"seq_ocl"}


def test_seq_clashes_enabled_only_ignores_a_disabled_side():
    strategies = [seq("seq_ocl"), seq("seq_ocl", "EURUSD", enabled=False)]
    assert M.seq_clashes(strategies, enabled_only=True) == set()
    strategies[1]["enabled"] = True
    assert M.seq_clashes(strategies, enabled_only=True) == {"seq_ocl"}


def test_select_apply_is_refused_while_keyed_seq_entries_exist(tmp_path, monkeypatch):
    from algolab.optimize import selection as SEL
    (tmp_path / "config").mkdir()
    fw_path = tmp_path / "config" / "framework.json"
    original = json.dumps({"enabled": False, "strategies": [seq("seq_ocl", "EURUSD"), seq("seq_engulfing")]})
    fw_path.write_text(original)
    monkeypatch.setattr(SEL, "ROOT", tmp_path)
    monkeypatch.setattr(SEL, "load_framework_config", lambda: json.loads(fw_path.read_text()))
    with pytest.raises(SEL.SelectRefused, match="seq_ocl"):
        SEL.apply_selection(dry_run=False, cfg={"top_n": 1})
    assert fw_path.read_text() == original                # refused before any write


def test_select_dry_run_still_reports_with_keyed_seq_entries(monkeypatch):
    from algolab.optimize import selection as SEL
    fw = {"strategies": [seq("seq_ocl", "EURUSD")]}
    monkeypatch.setattr(SEL, "load_framework_config", lambda: fw)
    monkeypatch.setattr(SEL, "rank_strategies", lambda cfg: {})
    monkeypatch.setattr(SEL, "now_utc", lambda: __import__("datetime").datetime(2026, 1, 1))
    res = SEL.apply_selection(dry_run=True, cfg={"top_n": 1})
    assert res["dry_run"] is True and res["changes"] == []


def test_runner_builds_neither_side_of_an_enabled_clash_and_alerts(monkeypatch):
    from algolab.live import framework_runner as FR
    sent = []
    monkeypatch.setattr(FR.alerts, "send", lambda msg, *a, **k: sent.append(msg))
    cfg = FR.load_config() | {"enabled": True, "timeframe": "M5",
                              "strategies": [seq("seq_ocl"), seq("seq_ocl", "EURUSD")]}
    bot, objs = FR.build_bot(object(), {"dry_run": True}, ["EURUSD"], 10000, cfg, "USD", {}, personal=None)
    assert objs == {} and sent and "seq_ocl" in sent[0]
