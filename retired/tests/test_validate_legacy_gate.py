# RETIRED (Phase 1): tested the legacy strategy.json validation rule, which was removed.
from algolab.backtest.engine import Costs, Params, run_backtest, trade_metrics
from algolab.backtest.validate import validate

def test_validation_gate_rejects_too_few_trades():
    cfg = {"folds": 4, "min_trades_total": 10_000, "min_profit_factor": 1.2,
           "min_positive_fold_ratio": 0.6, "max_age_days": 30}
    res = validate({"TEST": synthetic()}, Params(), Costs(), cfg)
    assert res["passed"] is False
    assert any("trades" in r for r in res["reasons"])


