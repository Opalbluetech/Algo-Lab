"""Phase 8 acceptance: traded scope in framework.json (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, 5c).

Rules tested:
- framework.json holds the symbols with an `enabled` boolean, like strategy entries.
- One-time seed from ops.json when the key is missing; never again after that.
- Only enabled symbols are traded and health-checked. Fallback to ops.json only when the key is missing.
- Enabling a symbol needs its own CURRENT PASSING validation record. Disabling is always allowed.
- Every change is one atomic write.
"""
import json
import shutil
from pathlib import Path

import pytest

from algolab.framework import scope
from algolab.framework.scope import ScopeError

REPO = Path(__file__).resolve().parents[1]
OPS = ["EURUSD", "GBPUSD", "USDJPY"]
BASE = "base-v1"


@pytest.fixture
def root(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "reports").mkdir()
    shutil.copy(REPO / "config" / "validation.json", tmp_path / "config" / "validation.json")
    fw = json.loads((REPO / "config" / "framework.json").read_text(encoding="utf-8"))
    fw.pop("symbols", None)
    fw.pop("symbols_seeded", None)
    (tmp_path / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    return tmp_path


def _fw(root):
    return json.loads((root / "config" / "framework.json").read_text(encoding="utf-8"))


def _pass(root, symbol, base=BASE):
    key, fp = scope.symbol_fingerprint(root, symbol, base)
    scope.record_result(root, key, fp, True, ["all gates passed"])


# ---- migration -------------------------------------------------------------------------------------

def test_seed_once_writes_enabled_symbols_and_marker(root):
    assert scope.seed_once(root, OPS) is True
    fw = _fw(root)
    assert fw["symbols_seeded"] is True
    assert [e["symbol"] for e in fw["symbols"]] == OPS
    assert all(e["enabled"] is True and e["source"] == "ops_seed" for e in fw["symbols"])


def test_second_load_changes_nothing_and_never_reseeds(root):
    scope.seed_once(root, OPS)
    before = (root / "config" / "framework.json").read_bytes()
    assert scope.seed_once(root, ["AUDUSD"]) is False          # ops.json edits are ignored after seeding
    assert (root / "config" / "framework.json").read_bytes() == before


def test_missing_key_falls_back_to_ops_without_writing(root):
    before = (root / "config" / "framework.json").read_bytes()
    assert scope.enabled_symbols(root, OPS) == OPS
    assert (root / "config" / "framework.json").read_bytes() == before   # the read path never writes


# ---- enabled-only reads ------------------------------------------------------------------------------

def test_only_enabled_symbols_are_returned(root):
    scope.seed_once(root, OPS)
    scope.disable_symbol(root, "GBPUSD", OPS)
    assert scope.enabled_symbols(root, OPS) == ["EURUSD", "USDJPY"]


def test_empty_enabled_list_is_empty_not_a_fallback(root):
    scope.seed_once(root, OPS)
    for s in OPS:
        scope.disable_symbol(root, s, OPS)
    assert scope.enabled_symbols(root, OPS) == []             # fail closed: nothing trades


# ---- promotion -----------------------------------------------------------------------------------------

def test_promote_adds_a_disabled_entry_and_refuses_duplicates(root):
    scope.seed_once(root, OPS)
    entry = scope.promote_symbol(root, "audusd", OPS)
    assert entry == {"symbol": "AUDUSD", "enabled": False, "source": "discovery"}
    assert "AUDUSD" not in scope.enabled_symbols(root, OPS)
    with pytest.raises(ScopeError, match="already"):
        scope.promote_symbol(root, "AUDUSD", OPS)


def test_atomic_write_leaves_no_temp_file(root):
    scope.seed_once(root, OPS)
    scope.promote_symbol(root, "AUDUSD", OPS)
    assert not (root / "config" / "framework.json.tmp").exists()


# ---- enable gate -----------------------------------------------------------------------------------------

def test_enable_refused_without_a_validation_record(root):
    scope.seed_once(root, OPS)
    scope.promote_symbol(root, "AUDUSD", OPS)
    with pytest.raises(ScopeError, match="no validation record"):
        scope.enable_symbol(root, "AUDUSD", OPS, BASE)
    assert "AUDUSD" not in scope.enabled_symbols(root, OPS)


def test_enable_refused_when_validation_failed(root):
    scope.seed_once(root, OPS)
    scope.promote_symbol(root, "AUDUSD", OPS)
    key, fp = scope.symbol_fingerprint(root, "AUDUSD", BASE)
    scope.record_result(root, key, fp, False, ["profit factor too low"])
    with pytest.raises(ScopeError, match="did not pass"):
        scope.enable_symbol(root, "AUDUSD", OPS, BASE)


def test_enable_refused_when_validation_is_stale(root):
    scope.seed_once(root, OPS)
    scope.promote_symbol(root, "AUDUSD", OPS)
    _pass(root, "AUDUSD")
    with pytest.raises(ScopeError, match="stale"):
        scope.enable_symbol(root, "AUDUSD", OPS, "base-v2")      # a trading setting changed: base differs


def test_enable_allowed_with_current_passing_record_and_disable_always(root):
    scope.seed_once(root, OPS)
    scope.promote_symbol(root, "AUDUSD", OPS)
    _pass(root, "AUDUSD")
    scope.enable_symbol(root, "AUDUSD", OPS, BASE)
    assert "AUDUSD" in scope.enabled_symbols(root, OPS)
    scope.disable_symbol(root, "AUDUSD", OPS)
    assert "AUDUSD" not in scope.enabled_symbols(root, OPS)


def test_one_symbols_pass_does_not_enable_another(root):
    scope.seed_once(root, OPS)
    scope.promote_symbol(root, "AUDUSD", OPS)
    scope.promote_symbol(root, "NZDUSD", OPS)
    _pass(root, "AUDUSD")
    with pytest.raises(ScopeError):
        scope.enable_symbol(root, "NZDUSD", OPS, BASE)


def test_corrupt_records_fail_closed(root):
    scope.seed_once(root, OPS)
    scope.promote_symbol(root, "AUDUSD", OPS)
    (root / "reports" / scope.RECORDS_NAME).write_text("{broken", encoding="utf-8")
    with pytest.raises(ScopeError, match="unreadable"):
        scope.enable_symbol(root, "AUDUSD", OPS, BASE)


# ---- live and health readers use the framework list --------------------------------------------------

def test_live_load_symbols_reads_enabled_framework_symbols(root, monkeypatch):
    from algolab.live import pipeline as live
    scope.seed_once(root, OPS)
    scope.disable_symbol(root, "USDJPY", OPS)
    monkeypatch.setattr(live, "ROOT", root)
    assert live.load_symbols({"symbols": OPS}) == ["EURUSD", "GBPUSD"]


def test_health_symbols_read_enabled_framework_symbols(root, monkeypatch):
    from algolab.ops import pipeline as ops_pipe
    scope.seed_once(root, OPS)
    scope.disable_symbol(root, "GBPUSD", OPS)
    scope.promote_symbol(root, "AUDUSD", OPS)                   # promoted, disabled: must not be checked
    monkeypatch.setattr(ops_pipe, "ROOT", root)
    assert ops_pipe._symbols({"symbols": OPS}) == ["EURUSD", "USDJPY"]


def test_health_falls_back_to_ops_when_key_missing(root, monkeypatch):
    from algolab.ops import pipeline as ops_pipe
    monkeypatch.setattr(ops_pipe, "ROOT", root)
    assert ops_pipe._symbols({"symbols": OPS}) == OPS
