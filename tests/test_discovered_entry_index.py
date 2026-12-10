"""Two framework.json entries of the same type ("discovered" on EURUSD and on GBPUSD) must stay apart:
the replay selects each by its index, and the live runner keys each strategy object by its index.

Fake data and fake replay only: nothing here writes to the real state/ folder or reads the real data/ folder."""
import json

import pytest

from algolab.backtest import validate as V
from algolab.framework import e2e
from algolab.live import framework_runner as FR

GENOME_EUR = {"fam": "hm_cross", "p": {"rsi_n": 6, "ema_n": 4, "inv": 1}, "flt": "session",
              "fp": {"start": 19, "len": 5}, "sl": 2.92, "tp": 5.31, "hold": 500, "dir": 1,
              "ltf": "M15", "mtf": "H4", "htf": "H1",
              "symbol": "EURUSD", "mflt": "adx_max", "mfp": {"n": 13, "thr": 30}, "hflt": "none", "hfp": {}}
GENOME_GBP = {"fam": "stochastic", "p": {"n": 17, "lo": 19}, "flt": "session", "fp": {"start": 12, "len": 8},
              "sl": 3.92, "tp": 3.72, "hold": 500, "dir": 0, "ltf": "M15", "mtf": "H4", "htf": "H1",
              "symbol": "GBPUSD", "mflt": "adx_min", "mfp": {"n": 23, "thr": 18}, "hflt": "trend_ema", "hfp": {"n": 97}}


REAL_FRAMEWORK = V.ROOT / "config" / "framework.json"


def _discovered(genome, only_symbol, enabled):
    return {"type": "discovered", "enabled": enabled,
            "params": {"timeframe": "M15", "count": 400, "only_symbol": only_symbol, "mtf": "H4", "htf": "H1",
                       "genome": genome}}


def _framework(two_entries_enabled=True):
    """The real framework.json's top-level settings (the runner needs magic, risk and so on), with a fixed list of
    three entries: one seq entry (index 0, disabled) and the two discovered candidates (indexes 1 and 2)."""
    base = json.loads(REAL_FRAMEWORK.read_text())
    seq = {"type": "seq_engulfing", "enabled": False,
           "params": {"htf": "M5", "mtf": "M15", "ltf": "M1", "atr_period": 14}}
    base["enabled"] = True
    base["strategies"] = [
        seq,
        _discovered(GENOME_EUR, "EURUSD", two_entries_enabled),
        _discovered(GENOME_GBP, "GBPUSD", two_entries_enabled),
    ]
    return base


@pytest.fixture
def fake_root(tmp_path, monkeypatch):
    """A throwaway root: its own framework.json and empty CSVs for every timeframe the discovered entries read."""
    (tmp_path / "config").mkdir()
    (tmp_path / "data").mkdir()
    for sym in ("EURUSD", "GBPUSD"):
        for tf in ("M15", "H1", "H4"):
            (tmp_path / "data" / f"{sym}_{tf}.csv").write_text("x")
    monkeypatch.setattr(V, "ROOT", tmp_path)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", tmp_path / "config" / "framework.json")
    return tmp_path


def _write_fw(root, fw):
    (root / "config" / "framework.json").write_text(json.dumps(fw))


class _RecordingReplay:
    """Stands in for run_e2e: records what the replay was asked to run and returns a minimal passing report."""

    def __init__(self):
        self.calls = []

    def __call__(self, symbols, **kw):
        self.calls.append({"symbols": list(symbols), **kw})
        return {"data": "CSV fake", "checks": [], "trade_log": [], "trades": 0, "net": 0.0}


def test_only_strategy_replays_exactly_that_index(fake_root, monkeypatch):
    _write_fw(fake_root, _framework())
    fake = _RecordingReplay()
    monkeypatch.setattr(e2e, "run_e2e", fake)

    V.framework_replay(cfg={}, symbols=["EURUSD"], only_strategy=1)
    V.framework_replay(cfg={}, symbols=["GBPUSD"], only_strategy=2)

    assert fake.calls[0]["strategy_indexes"] == (1,)
    assert fake.calls[0]["strategy_types"] == ("discovered",)
    assert fake.calls[1]["strategy_indexes"] == (2,)


def test_whole_gate_skips_a_disabled_entry_of_the_same_type(fake_root, monkeypatch):
    fw = _framework(two_entries_enabled=False)
    fw["strategies"][2]["enabled"] = True          # only the GBPUSD candidate is enabled
    _write_fw(fake_root, fw)
    fake = _RecordingReplay()
    monkeypatch.setattr(e2e, "run_e2e", fake)

    V.framework_replay(cfg={}, symbols=["GBPUSD"])

    assert fake.calls[0]["strategy_indexes"] == (2,)


def test_run_e2e_selects_by_index_and_each_entry_trades_only_its_symbol(monkeypatch):
    """Real replay path (synthetic data, no CSVs): index 1 trades EURUSD only, index 2 trades GBPUSD only.
    The entry index must also reach the tracked position record on fill, which is what the runner keys on."""
    from algolab.live import positions
    fw = _framework()
    fw["strategies"][1]["enabled"] = fw["strategies"][2]["enabled"] = True
    tracked_idx = []
    real_new_plain = positions.new_plain_record

    def spy(rec, **kw):
        tracked_idx.append(rec.get("entry_index"))
        return real_new_plain(rec, **kw)

    monkeypatch.setattr(positions, "new_plain_record", spy)
    eur = e2e.run_e2e(["EURUSD", "GBPUSD"], bars=4000, seed=7, prop_enabled=False, framework_cfg=fw,
                      strategy_indexes=(1,))
    eur_idx, tracked_idx[:] = set(tracked_idx), []
    gbp = e2e.run_e2e(["EURUSD", "GBPUSD"], bars=4000, seed=7, prop_enabled=False, framework_cfg=fw,
                      strategy_indexes=(2,))
    gbp_idx = set(tracked_idx)

    assert eur["strategy_indexes"] == [1] and gbp["strategy_indexes"] == [2]
    assert eur["trades"] > 0 and gbp["trades"] > 0, "the parity test needs trades on both entries"
    assert {t["symbol"] for t in eur["trade_log"]} == {"EURUSD"}
    assert {t["symbol"] for t in gbp["trade_log"]} == {"GBPUSD"}
    assert eur_idx == {1} and gbp_idx == {2}
    assert (eur["trades"], eur["net"]) != (gbp["trades"], gbp["net"])


def test_runner_keeps_two_same_name_entries_apart_on_one_symbol():
    """Two "discovered" objects on the SAME symbol must not overwrite each other, and each close event must reach
    the object it belongs to."""
    class Probe:
        name = "discovered"

        def __init__(self, idx):
            self.entry_index = idx
            self.exits = []

        def on_exit(self, reason, price):
            self.exits.append(reason)

    first, second = Probe(1), Probe(2)
    objs = {(1, "discovered", "EURUSD"): first, (2, "discovered", "EURUSD"): second}

    assert FR._strategy_obj(objs, "discovered", "EURUSD", 1) is first
    assert FR._strategy_obj(objs, "discovered", "EURUSD", 2) is second

    FR._apply_events(objs, [{"strategy": "discovered", "symbol": "EURUSD", "entry_index": 2,
                             "reason": "TP", "price": 1.1, "ticket": 9, "pnl": 3.0}])
    assert second.exits == ["TP"] and first.exits == []


def test_runner_old_record_without_index_is_used_only_when_unambiguous():
    """Records written before indexes were stored carry none. They resolve only if (name, symbol) is unique."""
    class Probe:
        name = "seq_engulfing"

    solo = Probe()
    assert FR._strategy_obj({(0, "seq_engulfing", "GBPUSD"): solo}, "seq_engulfing", "GBPUSD", None) is solo

    dup = {(1, "discovered", "EURUSD"): Probe(), (2, "discovered", "EURUSD"): Probe()}
    assert FR._strategy_obj(dup, "discovered", "EURUSD", None) is None   # ambiguous: do not guess
