# Decision: restore the autotuner for the ported strategies (Phase 7 / owner Q6)

**Date:** 2026-12-05
**Source:** owner, in chat: "restore auto tuner system. we use this to the ported strategies. Backtest, Optimizer, feedback loop only."
**Approved by:** owner (answer 6). Design choices below are the recommended defaults, taken without a further question.

## What came back
- `src/algolab/optimize/autotune.py`: rewritten for the framework (was `retired/optimize/autotune.py`).
- `src/algolab/optimize/__main__.py`: was retired in Phase 1 by mistake. It is the selection entry point, which is live.
- `src/algolab/ml/` (`features.py`, `model.py`, `__init__.py`): trade-quality model, unchanged apart from its import path.
- `config/autotune.json`: settings, now with `strategy_type`, `allow_synthetic` and a `search_space`.
- `scripts/run_optimize.py`: calls `algolab optimize`.
- CLI: `algolab optimize [--apply]` and `algolab sealed [--force]`.
- Dashboard: the Autotune tab and `/api/autotune`. It is read-only and also shows a pending candidate.

## Design choices (recommended defaults)
1. **Trial evaluation.** Each trial is a framework replay of the target strategy (`run_e2e` with `strategy_params` and `prebuilt` data). The legacy engine rule is not used.
2. **Parameters.** The strategy's `params` block in `config/framework.json` is the source. `strategy.json` is gone. The ML threshold is stored on the strategy entry as `ml_threshold`.
3. **Prop rules off during trials.** The tuner ranks trade quality, not prop gating. Prop rules still apply in the formal validation.
4. **Model deployed = model scored.** The model is fitted on the search window and deployed exactly as it was scored on the holdout. It is not refitted on all data. This keeps the validated model and the deployed model the same.
5. **Scope.** No live order role. Only `framework.json` (the target block) and the model file change, and only on an approved, validated commit.

## Fail-closed rules added
- No `strategy_type` set: refuse.
- Strategy missing from `framework.json`: refuse.
- No CSV history in `data/`: refuse (`allow_synthetic` is for tests only).
- A replay whose invariants fail is a FAILED trial, never a score.
- A failed formal validation after commit restores the previous framework file and model.

## Changes to other modules (needed for the restore)
- `framework/e2e.py`: `build_window` (window + warm-up), `run_e2e` gets `framework_cfg`, `strategy_params`, `prebuilt`. Selected entries replay as enabled. `build_data` is now a wrapper. Existing tests unchanged and passing.
- `dashboard/panels.py`, `dashboard/api.py`, `templates/live.html`: autotune panel back, with the pending candidate shown.
- `cli.py`: `optimize` and `sealed` commands.

## Not done / open
- No `seq_*` strategy exists yet (plan Phase 4+). The tuner has no strategy to tune in production until one is added and listed in `config/autotune.json` `strategy_type`. Tests use a test strategy.
- `search_space` for a real strategy is empty until its params are chosen (config owner decision).
- Runtime: each trial is a full replay. Real runs of `n_trials` = 120 will be slow. Not measured.
- The ML model is not yet used by the live framework.
- Audit items H4 and M5 concern the old autotune. They must be re-checked against this version.
- Legacy tests in `retired/tests/` (`test_autotune_parts.py`, `test_audit_fixes_autotune.py`) stay retired. Their behaviour is covered in `tests/test_autotune.py`.

## Test evidence
`tests/test_autotune.py` (22 tests) and the full suite (358 passed, 1 skipped).
