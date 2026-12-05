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


def test_injected_drawdown_fails_the_account_and_locks_out_new_orders(monkeypatch, tmp_path):
    monkeypatch.setattr(ops_state, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(alerts, "send", lambda *a, **k: True)
    base = json.loads(Path("config/framework.json").read_text())
    cfg = {**base, "enabled": True, "strategies": [s for s in base["strategies"] if s["type"] == "ocl"]}
    per, idx, _ = build_data(["EURUSD", "USDJPY"], 3200, 7, None)
    sim = SimBroker(per, idx, {s: SPREADS[s] for s in ("EURUSD", "USDJPY")}, 10000)
    # Explicit test rules: the real config has entries blocked until drawdown and instruments are set.
    pc = {**load_prop_config(), "enabled": True, "firm": "test-firm", "drawdown_type": "static",
          "max_drawdown_pct": 10.0, "drawdown_basis": "equity", "allowed_instruments": ["EURUSD", "USDJPY", "XAUUSD"]}

    def outside_loss(sim, i):
        if i == 1000:
            sim.balance -= 2000          # equity falls to about 8000, below the 9000 floor

    out = asyncio.run(run_replay(sim, ["EURUSD", "USDJPY"], cfg, pc, 130, on_bar=outside_loss))
    failed_at = next((p["t"] for p in out["curve"] if p["status"] == "FAILED"), None)
    assert failed_at is not None, "the injected loss must fail the account"
    assert [o for o in sim.orders if o["time"] >= failed_at] == []
    assert out["curve"][-1]["status"] == "FAILED"
    assert not sim.positions                       # everything flattened or closed by the end
    saved = json.loads((tmp_path / "state" / PROP_STATE).read_text())
    assert saved["status"] == "FAILED" and saved["profile"] == "test-firm"
