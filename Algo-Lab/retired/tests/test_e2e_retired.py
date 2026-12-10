# RETIRED (Phase 1): replays the retired OCL strategy; re-add with seq_* strategies in Phase 6.
"""End-to-end: the live framework code path over a simulated broker, with invariant checks.
Runs offline. Synthetic data: proves wiring and invariants, not edge."""
import asyncio
import json
from pathlib import Path

import pytest

from algolab.framework.e2e import run_e2e
from algolab.framework.prop import PROP_STATE, load_prop_config
from algolab.framework.replay import SimBroker, run_replay
from algolab.framework.e2e import build_data, SPREADS
from algolab.ops import alerts, state as ops_state


def test_e2e_run_passes_every_invariant(tmp_path):
    rep = run_e2e(["EURUSD", "USDJPY"], bars=1500, seed=7, out_dir=tmp_path)
    assert rep["passed"], [c for c in rep["checks"] if not c["ok"]]
    names = {c["name"] for c in rep["checks"]}
    assert "balance reconciles with trades" in names and "no position left open" in names
    assert (tmp_path / "e2e_report.json").exists()
    assert "SYNTHETIC" in rep["data"]


def test_e2e_without_prop_rules_still_passes(tmp_path):
    rep = run_e2e(["EURUSD"], bars=1200, seed=3, prop_enabled=False, out_dir=tmp_path)
    assert rep["passed"] and rep["profile"] is None and rep["prop_final"] is None


