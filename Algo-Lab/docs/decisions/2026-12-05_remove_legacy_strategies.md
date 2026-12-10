# Decision: remove legacy strategies and the legacy autotune path (Phase 1)

**Date:** 2026-12-05
**Source:** `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md`, section 3 (Phase 1)
**Approved by:** owner, in chat (legacy trading path: recommended; ocl_backtest and parity tests: recommended)

## Why

The plan replaces the legacy strategies with five `seq_*` strategies on a clean framework. Until then no strategy is enabled, so nothing can trade by accident.

## What moved (git mv, nothing deleted)

Strategy code (`retired/strategies/`):
- `framework/strategies/scalp.py` (ScalpTrader)
- `framework/strategies/ocl.py` (OclKeylevel, OclParams, SetupState)
- `framework/strategies/ocl_sell_fail.py` (OclSellFailTop, OclSellFailBottom)
- `framework/strategies/ocl_inverse.py` (all *_inv wrappers)
- `framework/strategies/engulfing_ocl.py` (EngulfingOcl)
- The legacy `Engulfing` class and its alias `EngulfingHmStrategy`, split out of `engulfing_strategy.py` into `engulfing_legacy.py`. The helpers `engulfing()`, `fib_entry_level()` and `DEFAULT_MIN_BODY_PCT` stay in place.

Backtest, legacy path, and optimizer:
- `framework/ocl_backtest.py` (run_ocl_backtest, run_inverse_backtest, run_sell_fail_pair)
- `strategy.py` (strategy.json parameters) → `retired/src/strategy.py`
- `optimize/autotune.py` and `optimize/__main__.py`
- `ml/` (features, model) → used only by scalp and autotune
- `scripts/run_optimize.py`
- `config/strategy.json` and `config/autotune.json`

Config archive:
- `config/framework.json` strategy entries (9 entries) → `retired/config/framework_strategies_legacy.json`. `config/framework.json` now has `"strategies": []`.

Tests (137 test functions, moved, not deleted). Full list in `retired/tests/`. Mixed files were split: the retired functions moved into `retired/tests/*_retired.py`, and the rest stayed.

## What changed in live code

- `live/pipeline.py`: no longer reads strategy.json. `LIVE` comes from `config/live.json` only.
- `backtest/validate.py`: the legacy fold rule and the sealed split are removed. The gate is the framework replay only. **With no enabled strategy it fails closed** (`passed: false`, exit code 2). Replay types: `("discovered",)`. The fingerprint no longer includes strategy.json or the ML threshold.
- `framework/e2e.py`: `run_e2e` with no strategy raises a clear `ValueError` instead of an IndexError.
- `cli.py`: `backtest`, `optimize` and `sealed` commands removed. `doctor` no longer checks strategy.json or the drift against framework.json. `validate` prints the replay summary.
- `profile.py`: no longer reads strategy.json.
- `dashboard/app.py`: the "Live parameters", "Last autotune", "Sealed test", "Holdout reuse" cards and the Autotune (3D) section are removed. `dashboard/api.py` loses `/api/autotune`. `panels.py` loses `autotune()`. `live.html` loses the Autotune tab.
- `framework/strategies/registry.py`: built-ins are `breakout_example`, `plain_template`, `discovered`.
- `framework/__init__.py` and `framework/strategies/__init__.py`: only `Bot`, `Strategy`, `MultiTimeframeStrategy`, `ForexSymbol`, `TimeFrame` are exported.
- `live/framework_runner.py`: removed the legacy alias map. Types load by name through the registry.

## New tests (Phase 1 requirement)

- `tests/test_phase1_retirement.py::test_bot_with_no_strategies_places_no_order`: live mode with no strategies places no order.
- `tests/test_phase1_retirement.py::test_validation_fails_closed_when_no_strategy_is_enabled`.
- `tests/test_strategy_registry.py::test_legacy_strategy_types_are_retired_and_do_not_load`.

## Test results

| | Passed | Skipped | XFailed | Collected |
|---|---|---|---|---|
| Before (after retiring test_operator_manual) | 439 | 3 | 1 | 443 |
| After | 308 | 1 | 0 | 309 |

The 137 retired tests account for the difference, net of the 3 new tests. `pytest` runs only `tests/`.

## Known leftovers (not in this phase)

- `dashboard/trade_setup.py` still targets `engulfing_ocl` for the HTF/LTF header. It fails closed (save refuses) until the seq_* strategies exist. Plan 6.13 rewrites it.
- Some tests use legacy names as plain fixture data (`test_trade_setup.py`, `test_selection.py`, `test_discovery_live_wiring.py`). They pass and do not load the retired classes.
- The discovery package (`src/algolab/discovery/`, `discovery_factory.py`) is kept, per plan 6.14. Its comments still mention the legacy names as references.
- Audit items that concern the retired autotune (H4 holdout windows, M5 apply rollback) have no live target now. They are removed with that code, not fixed. The audit list should be updated when the owner reviews it.
- `audit M1` (replay costs and prop profile) still applies, since the replay remains.
