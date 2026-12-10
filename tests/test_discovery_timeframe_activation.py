"""Timeframe activation end to end (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, 5c, Phase 8).

Validation under a PENDING set goes through the real framework_replay (only the replay's data and results are not
available here, so the real path is checked where it fails closed and the record path is checked with a fake).
"""
import copy
import json
import shutil
from pathlib import Path

import pytest

from algolab.backtest import item_validate as IV
from algolab.backtest import validate as V
from algolab.dashboard import api
from algolab.framework import scope
from algolab.framework.scope import ScopeError

REPO = Path(__file__).resolve().parents[1]
OPS = ["EURUSD", "GBPUSD"]
PENDING = {"ltf": "H1", "mtf": "D1", "htf": "H4"}


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(REPO / "config", tmp_path / "config")
    (tmp_path / "reports").mkdir()
    (tmp_path / "data").mkdir()
    fw = json.loads((tmp_path / "config" / "framework.json").read_text(encoding="utf-8"))
    fw.pop("symbols", None)
    fw.pop("symbols_seeded", None)
    fw.pop("timeframe_set", None)
    fw["timeframe"] = "M15"
    fw["strategies"] = [{"type": "seq_engulfing", "enabled": True,
                         "params": {"ltf": "M15", "mtf": "D1", "htf": "H4", "fib_pct": 0.886}}]
    (tmp_path / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    ops = json.loads((tmp_path / "config" / "ops.json").read_text(encoding="utf-8"))
    ops["symbols"] = OPS
    (tmp_path / "config" / "ops.json").write_text(json.dumps(ops), encoding="utf-8")
    scope.seed_once(tmp_path, OPS)
    monkeypatch.setattr(V, "ROOT", tmp_path)
    monkeypatch.setattr(api, "ROOT", tmp_path)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", tmp_path / "config" / "framework.json")
    monkeypatch.setenv("DASH_ALLOW_WRITES", "true")
    return tmp_path


class FakeReplay:
    def __init__(self, passed=True):
        self.passed, self.calls = passed, []

    def __call__(self, cfg, keep_fraction=1.0, symbols=None, only_strategy=None, timeframe=None, entry_only=False):
        self.calls.append({"symbols": symbols, "only_strategy": only_strategy, "timeframe": timeframe})
        return {"passed": self.passed, "reasons": ["replay gates passed" if self.passed else "net -1 not positive"],
                "types": [], "trades": 0, "net": 0.0, "profit_factor": None}


# ---- the set-application rule is one function ---------------------------------------------------------

def test_with_timeframe_set_applies_to_seq_entries_only_and_does_not_mutate(root):
    fw = json.loads((root / "config" / "framework.json").read_text())
    before = copy.deepcopy(fw)
    fw["strategies"].append({"type": "scalp", "enabled": True, "params": {"rsi_n": 14}})
    out = scope.with_timeframe_set(fw, PENDING)
    seq = out["strategies"][0]["params"]
    assert (seq["ltf"], seq["mtf"], seq["htf"], out["timeframe"]) == ("H1", "D1", "H4", "H1")
    assert seq["fib_pct"] == 0.886
    assert out["strategies"][1]["params"] == {"rsi_n": 14}              # non-seq untouched
    assert fw["timeframe"] == "M15" and fw["strategies"][0]["params"]["ltf"] == "M15"   # input not mutated
    assert scope.with_timeframe_set(before, PENDING) is not before


def test_set_must_have_mtf_htf_ltf_in_order(root):
    with pytest.raises(ScopeError, match="hierarchy"):
        scope.propose_timeframe(root, "H4", "D1", "H1")


# ---- the real replay path uses the pending set --------------------------------------------------------

def test_real_replay_under_a_pending_set_asks_for_that_sets_data(root):
    """No CSV history here, so the real replay fails closed. The reason must name the PENDING timeframes,
    not the active ones, which proves the set reaches the replay."""
    res = V.framework_replay(cfg={}, symbols=["EURUSD"], only_strategy=0, timeframe=PENDING)
    assert res["passed"] is False
    reason = " ".join(res["reasons"])
    assert "D1" in reason and "H4" in reason and "H1" in reason
    assert "M15" not in reason


# ---- validation records clear the blocker, activation succeeds, enabling needs nothing more --------------

def test_pending_validation_clears_the_blocker_and_activation_succeeds(root, monkeypatch):
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=True))
    scope.promote_symbol(root, "AUDUSD", OPS)
    scope.propose_timeframe(root, **PENDING)
    base = V.item_base_fingerprint()
    assert scope.timeframe_blockers(root, base)                          # nothing validated under it yet

    IV.validate_strategy(0, pending=True)
    for sym in ("EURUSD", "GBPUSD"):
        IV.validate_symbol(sym, pending=True)
    assert scope.timeframe_blockers(root, base) == []
    active = scope.activate_timeframe(root, base)
    assert active == PENDING
    fw = json.loads((root / "config" / "framework.json").read_text())
    assert fw["timeframe"] == "H1" and fw["cycle_interval_minutes"] == 60 and "timeframe_pending" not in fw


def test_records_under_the_active_set_do_not_clear_a_pending_blocker(root, monkeypatch):
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=True))
    IV.validate_strategy(0)                                              # validated under the ACTIVE set
    scope.propose_timeframe(root, **PENDING)
    assert any("stale" in b for b in scope.timeframe_blockers(root, V.item_base_fingerprint()))


def test_a_failing_pending_validation_blocks_activation(root, monkeypatch):
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=False))
    scope.propose_timeframe(root, **PENDING)
    IV.validate_strategy(0, pending=True)
    with pytest.raises(ScopeError, match="cannot activate"):
        scope.activate_timeframe(root, V.item_base_fingerprint())


def test_activation_keeps_the_item_base_and_records_current(root, monkeypatch):
    """The item base has no top-level timeframe, so activation does not stale the records made under the pending set."""
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=True))
    scope.promote_symbol(root, "AUDUSD", OPS)
    scope.propose_timeframe(root, **PENDING)
    base_before = V.item_base_fingerprint()
    IV.validate_strategy(0, pending=True)
    for sym in ("EURUSD", "GBPUSD", "AUDUSD"):
        IV.validate_symbol(sym, pending=True)
    scope.activate_timeframe(root, base_before)
    assert V.item_base_fingerprint() == base_before
    key, fp = scope.symbol_fingerprint(root, "AUDUSD", V.item_base_fingerprint())
    assert scope.check_enable(root, key, fp)[0] is True                  # enabling needs no second run
    scope.enable_symbol(root, "AUDUSD", OPS, V.item_base_fingerprint())
    assert "AUDUSD" in scope.enabled_symbols(root, OPS)


def test_activation_makes_the_whole_framework_report_stale(root, monkeypatch):
    """The whole-framework gate keeps the full timeframe set, so activation sends everything back to validation."""
    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=True))
    before = V.config_fingerprint()
    scope.propose_timeframe(root, **PENDING)
    for sym in ("EURUSD", "GBPUSD"):
        IV.validate_symbol(sym, pending=True)
    IV.validate_strategy(0, pending=True)
    scope.activate_timeframe(root, V.item_base_fingerprint())
    assert V.config_fingerprint() != before


def test_pending_validation_without_a_pending_set_is_refused(root, monkeypatch):
    fake = FakeReplay()
    monkeypatch.setattr(V, "framework_replay", fake)
    with pytest.raises(ScopeError, match="no pending"):
        IV.validate_strategy(0, pending=True)
    assert fake.calls == []


def test_the_endpoint_passes_pending_through(root):
    """The job runs the real replay in a child process (no fake reaches it). With no CSV history it fails closed,
    the reason names the PENDING timeframes, and the record is written under the pending fingerprint."""
    import time
    from algolab.dashboard import item_jobs
    scope.propose_timeframe(root, **PENDING)
    job = api.scope_validate_strategy(0, pending=True)
    assert job["pending"] is True
    end = time.time() + 240
    while item_jobs.current()["state"] == "running" and time.time() < end:
        time.sleep(0.5)
    done = item_jobs.current()
    assert done["state"] == "failed"
    reason = " ".join(done["result"]["reasons"])
    assert "D1" in reason and "H4" in reason and "H1" in reason and "M15" not in reason
    key, fp = scope.strategy_fingerprint(root, 0, V.item_base_fingerprint(), PENDING)
    rec = scope.read_records(root)[key]
    assert rec["fingerprint"] == fp and rec["passed"] is False


def test_discovery_entries_keep_their_own_genome_timeframes_through_activation(root, monkeypatch):
    """Discovered parameters and filters were evolved for their own bred timeframes. A global set never rewrites them:
    the overlay and the activation both leave discovered entries exactly as they were."""
    fw = json.loads((root / "config" / "framework.json").read_text())
    genome = {"fam": "donchian", "flt": "none", "ltf": "M5", "mtf": "H1", "htf": "M15"}
    fw["strategies"].append({"type": "discovered", "enabled": False,
                             "params": {"timeframe": "M5", "genome": genome, "only_symbol": "EURUSD"}})
    (root / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    disc_before = copy.deepcopy(json.loads((root / "config" / "framework.json").read_text())["strategies"][1])

    overlay = scope.with_timeframe_set(json.loads((root / "config" / "framework.json").read_text()), PENDING)
    assert overlay["strategies"][1] == disc_before                       # overlay leaves it alone
    assert overlay["strategies"][0]["params"]["ltf"] == "H1"             # the seq_ entry does follow the set

    monkeypatch.setattr(V, "framework_replay", FakeReplay(passed=True))
    scope.propose_timeframe(root, **PENDING)
    for sym in ("EURUSD", "GBPUSD"):
        IV.validate_symbol(sym, pending=True)
    IV.validate_strategy(0, pending=True)
    scope.activate_timeframe(root, V.item_base_fingerprint())
    after = json.loads((root / "config" / "framework.json").read_text())
    assert after["strategies"][1] == disc_before                         # activation leaves it alone
    assert after["strategies"][1]["params"]["genome"]["ltf"] == "M5"
    assert after["strategies"][0]["params"]["ltf"] == "H1"
