# Decision: sizing for the seq_* strategies (plan 6.4, Phase 5)

**Date:** 2026-12-05
**Source:** `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md` section 6.4. Phase 5 is read as the next build item after 6.3.

## What was built
- `live/sizing.py` `lots_for_stop()`: risk = equity x risk_fraction; units = floor(risk / (stop x rate)); lots = floor(units / contract / lot_step) x lot_step. Refused with `below_min_lot` when under the minimum, and with `invalid sizing inputs` for non-positive values (fail closed).
- `live/framework_runner.py` `make_sizer`: a signal that carries `sizing_stop` is sized with `lots_for_stop`. A `None` sizing stop skips the order with a reason. Other strategies keep the old path. The replay runs through the same `make_sizer` (via `run_framework` -> `build_bot`), so replay and bot size the same way.
- `sizing_stop` (the seq strategies' formula, `max(1 x ATR, HTF stop + 0.05 %)`) stays in `seq/strategies.py`. `live/` is not imported from `framework/`, to keep the layers apart.

## How it was checked
- `tests/test_seq_sizing.py` (13 tests): hand-calculated EURUSD (0.10 lot), XAUUSD (0.20 lot) and USDJPY through the account rate (0.15 lot) cases; round-down to the lot step; below-minimum refusal; broker-max cap; invalid inputs; the runner sizer on a seq signal, on a null stop, and on the old path.
- Full suite: 452 passed, 1 skipped.
- E2E smoke: `seq_engulfing` on EURUSD synthetic data, 1 500 bars, prop off: 2 orders, invariants pass. Strategies stay disabled in config.

## Assumptions to confirm
- **Risk fraction:** `risk_fraction` is the framework's existing `risk_per_trade` (0.5 %). The plan's per-order cap (0.4 %) and the ladder (6.5) will lower it later. Nothing in 6.4 applies those yet.
- **Stop placement:** the order's stop is placed at `entry - sizing_stop`, so the risk on the order equals the sizing risk. Exits are set by the group and exit rules (6.6); the order's `tp` is 0.
- **Spec fields:** the formula uses `contract_size`, `volume_step`, `volume_min`, `volume_max` and the account rate. The plan also lists `pip_size`, `tick_size` and `pip_value_lot`, but the formula does not use them, so they are not read.
- **Max cap:** the sizer caps lots at `min(max_lots, broker volume_max)`.
