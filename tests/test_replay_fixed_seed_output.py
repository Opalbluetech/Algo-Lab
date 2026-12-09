"""Audit A12: the replay's speed work must not change its results. A fixed-seed synthetic run is pinned to the
digest of the report produced before the speed work (the same run, seed 7, 1200 M5 bars). If this digest moves,
a speed change altered a trade, a price or a close reason: find out why before re-pinning."""
import hashlib
import json

from algolab.backtest.validate import SEQ_TYPES
from algolab.framework.e2e import run_e2e
from algolab.profile import ROOT

PINNED_DIGEST = "f0f29c162a0c36bc62c2411923b31ebb5e1d27531e214f120c2148cc7a21acc8"


def test_fixed_seed_replay_output_is_unchanged():
    cfg = json.loads((ROOT / "config" / "framework.json").read_text())
    for s in cfg["strategies"]:
        s["params"]["htf"], s["params"]["mtf"], s["params"]["ltf"] = "H1", "M15", "M5"
    cfg["timeframe"] = "M5"
    rep = run_e2e(["EURUSD", "USDJPY"], bars=1200, seed=7, data_dir=None, prop_enabled=False,
                  strategy_types=tuple(SEQ_TYPES), framework_cfg=cfg)
    body = {k: v for k, v in rep.items() if k != "data"}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
    assert rep["passed"]
    assert digest == PINNED_DIGEST, f"replay output changed: {rep['orders']} orders, net {rep['net']}"
