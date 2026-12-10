"""Phase 8 remaining items: separate promotable items per candidate, timeframe promotion gate and activation,
and option (a): item records stay valid when only enabled flags change.
Docs: docs/DISCOVERY_SYMBOL_GENE_PLAN.md, 5c."""
import json
import shutil
from pathlib import Path

import pytest

from algolab.backtest import validate as V
from algolab.discovery_promote import PromoteError, promotable_items, promote_symbol_item, propose_timeframe_item
from algolab.framework import scope
from algolab.framework.scope import ScopeError

REPO = Path(__file__).resolve().parents[1]
OPS = ["EURUSD", "GBPUSD"]


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(REPO / "config", tmp_path / "config")
    (tmp_path / "reports").mkdir()
    fw = json.loads((tmp_path / "config" / "framework.json").read_text(encoding="utf-8"))
    fw.pop("symbols", None)
    fw.pop("symbols_seeded", None)
    fw["timeframe"] = "M15"
    fw["strategies"] = [{"type": "seq_engulfing", "enabled": True,
                         "params": {"ltf": "M15", "mtf": "H4", "htf": "H1", "x": 1}}]
    (tmp_path / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    ops = json.loads((tmp_path / "config" / "ops.json").read_text(encoding="utf-8"))
    ops["symbols"] = OPS
    (tmp_path / "config" / "ops.json").write_text(json.dumps(ops), encoding="utf-8")
    scope.seed_once(tmp_path, OPS)
    monkeypatch.setattr(V, "ROOT", tmp_path)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", tmp_path / "config" / "framework.json")
    return tmp_path


def _candidates(root, cands):
    rep = root / "reports"
    rep.mkdir(exist_ok=True)
    (rep / "discovery.json").write_text(json.dumps({"candidates": cands}), encoding="utf-8")


def _cand(symbol="AUDUSD", tf="M15", mtf=None, htf=None):
    g = {"fam": "donchian", "flt": "none", "ltf": tf}
    if mtf:
        g.update(mtf=mtf, htf=htf)
    return {"symbol": symbol, "tf": tf, "score": 1.0, "genome": g}


# ---- separate promotable items -------------------------------------------------------------------------

def test_candidate_lists_strategy_symbol_and_timeframe_as_separate_items(root):
    _candidates(root, [_cand("AUDUSD", "M15", "H4", "H1")])
    items = promotable_items(root, 1)
    assert items["symbol"] == "AUDUSD"
    assert items["strategy"]["type"] == "discovered"
    assert items["timeframe"] == {"ltf": "M15", "mtf": "H4", "htf": "H1"}


def test_promote_symbol_item_adds_a_disabled_symbol(root):
    _candidates(root, [_cand("AUDUSD")])
    entry = promote_symbol_item(root, 1)
    assert entry["enabled"] is False
    assert "AUDUSD" not in scope.enabled_symbols(root, OPS)


def test_unknown_candidate_rank_is_refused(root):
    _candidates(root, [_cand()])
    with pytest.raises(PromoteError):
        promotable_items(root, 5)


# ---- timeframe promotion: pending, hierarchy, gate, atomic activation ----------------------------------

def test_hierarchy_and_pairing_are_checked_when_proposing(root):
    with pytest.raises(ScopeError, match="hierarchy"):
        scope.propose_timeframe(root, "M15", "H1", "H4")
    with pytest.raises(ScopeError, match="needs MTF, HTF and LTF"):
        scope.propose_timeframe(root, "M15", "H4", None)
    with pytest.raises(ScopeError, match="already active"):
        scope.propose_timeframe(root, "M15", "H4", "H1")          # the exact active triple (fixture params)


def test_activation_blocked_until_every_enabled_item_has_a_current_pass_under_the_pending_set(root):
    base = V.item_base_fingerprint()
    scope.propose_timeframe(root, "H1", "D1", "H4")
    blockers = scope.timeframe_blockers(root, base)
    assert any("strategy #0" in b and "no validation record" in b for b in blockers)
    with pytest.raises(ScopeError, match="cannot activate"):
        scope.activate_timeframe(root, base)
    assert json.loads((root / "config" / "framework.json").read_text())["timeframe"] == "M15"   # unchanged


def test_records_under_the_old_set_do_not_satisfy_the_pending_set(root):
    base = V.item_base_fingerprint()
    key, fp_active = scope.strategy_fingerprint(root, 0, base)
    scope.record_result(root, key, fp_active, True, ["ok"])            # passed under the ACTIVE set
    scope.propose_timeframe(root, "H1", "D1", "H4")
    assert any("stale" in b for b in scope.timeframe_blockers(root, base))


def test_activation_succeeds_with_current_passes_and_writes_everything_atomically(root):
    base = V.item_base_fingerprint()
    scope.promote_symbol(root, "AUDUSD", OPS)
    scope.propose_timeframe(root, "H1", "D1", "H4")
    pend_tf = {"ltf": "H1", "mtf": "D1", "htf": "H4"}
    k, fp = scope.strategy_fingerprint(root, 0, base, pend_tf)
    scope.record_result(root, k, fp, True, ["ok"])
    k2, fp2 = scope.symbol_fingerprint(root, "EURUSD", base, pend_tf)
    scope.record_result(root, k2, fp2, True, ["ok"])
    k3, fp3 = scope.symbol_fingerprint(root, "GBPUSD", base, pend_tf)
    scope.record_result(root, k3, fp3, True, ["ok"])
    assert scope.timeframe_blockers(root, base) == []
    active = scope.activate_timeframe(root, base)
    assert active == {"ltf": "H1", "mtf": "D1", "htf": "H4"}
    fw = json.loads((root / "config" / "framework.json").read_text())
    assert fw["timeframe"] == "H1" and fw["cycle_interval_minutes"] == 60
    assert fw["strategies"][0]["params"]["htf"] == "H4" and fw["strategies"][0]["params"]["x"] == 1
    assert "timeframe_pending" not in fw
    assert not (root / "config" / "framework.json.tmp").exists()


def test_hand_editing_a_live_timeframe_param_makes_the_record_stale(root):
    """The active set is read from the live params, so a hand edit to htf changes the set and fails closed.
    Activation keeps records current: it writes the same params the pending records were made under."""
    base = V.item_base_fingerprint()
    _, before = scope.strategy_fingerprint(root, 0, base)
    fw = json.loads((root / "config" / "framework.json").read_text())
    fw["strategies"][0]["params"]["htf"] = "D1"
    (root / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    _, after = scope.strategy_fingerprint(root, 0, base)
    assert before != after


def test_enabling_one_strategy_does_not_stale_another_items_record(root):
    fw = json.loads((root / "config" / "framework.json").read_text())
    fw["strategies"].append({"type": "seq_ocl", "enabled": False, "params": {"ltf": "M15", "mtf": "H4", "htf": "H1"}})
    (root / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    base = V.item_base_fingerprint()
    k, fp = scope.strategy_fingerprint(root, 0, base)
    scope.record_result(root, k, fp, True, ["ok"])
    fw = json.loads((root / "config" / "framework.json").read_text())
    fw["strategies"][1]["enabled"] = True                              # the owner enables the other strategy
    (root / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    assert V.item_base_fingerprint() == base                           # item base ignores enabled flags
    _, fp_now = scope.strategy_fingerprint(root, 0, V.item_base_fingerprint())
    assert fp_now == fp                                                # strategy 0 stays current


def test_global_gate_still_sees_enabled_flags(root):
    before = V.config_fingerprint()
    fw = json.loads((root / "config" / "framework.json").read_text())
    fw["strategies"][0]["enabled"] = False
    (root / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    assert V.config_fingerprint() != before                            # whole-framework report goes stale
