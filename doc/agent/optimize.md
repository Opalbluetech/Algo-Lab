# `src/algolab/optimize/`

Two modules. Neither places orders.

## Files
- `autotune.py`: tunes one ported strategy (the target named in `config/autotune.json` `strategy_type`).
  Trials are framework replays (`framework/e2e.py`). Settings: `config/autotune.json`.
- `selection.py`: ranks enabled framework strategies by live (broker-realised) performance and toggles `enabled` in `config/framework.json`. Report only unless `--apply`.
- `__main__.py`: entry point for `selection.py` (`python -m algolab.optimize.selection --apply`).

Run the tuner with `algolab optimize` (report only) or `algolab optimize --apply` (applies a candidate only if the gate passes). Check the last one-time sealed test with `algolab sealed` (`--force` runs it again, and weakens the seal). `scripts/run_optimize.py` calls `algolab optimize`.

## How the tuner works
1. History is split into three windows: search `[0, train_frac)`, holdout `[train_frac, 1 - sealed_frac)`, sealed `[1 - sealed_frac, 1)`. The optimizer never reads the sealed tail. Each window starts 300 bars early for warm-up, and trades that open before the window proper are dropped.
2. Each trial is a framework replay of the target strategy with the trial's params, on the search window, with prop rules off (the tuner ranks trade quality, not prop gating). A replay whose invariants fail is scored FAILED.
3. Optuna (TPE) searches `search_space` from `config/autotune.json`. `ml_threshold` is in the same space (0.0 = ML filter off). The ML model is fitted on the early part of a trial's trades and scored on the later part.
4. The best candidate and the current settings are both scored on the holdout. The candidate must pass the holdout gate (`min_holdout_trades`, positive expectancy, `min_profit_factor`) and beat the current settings by `min_improvement_pct`.
5. Apply (approved or `auto_apply`): `commit_candidate` writes the strategy block and `ml_threshold` into `config/framework.json` (backup in `state/param_history/`), saves the model that was scored on the holdout, and runs the formal validation. If validation fails, the old framework file and model are restored.
6. Without approval, a better candidate goes to `state/pending_candidate.json` and nothing changes. Results go to `reports/autotune_latest.json` (timestamped copies alongside). An alert is sent.

## Contracts
- Real history is required. With no CSV files in `data/`, the tuner refuses to run. `allow_synthetic` exists for tests only.
- Each selection on the same holdout window is counted in `state/holdout_ledger.json`. After `max_holdout_uses` the window is no longer out-of-sample and no candidate can be applied until a fresh window is used.
- The sealed test runs once per settings fingerprint. Repeating it needs `--force`.
- The tuner writes only the target strategy's block in `config/framework.json` and the model file. Other framework keys are kept. Nothing else in the live path is touched.
- `selection.py` and the tuner both write `config/framework.json`. Run them one at a time.
- The model deployed is the model that was scored on the holdout (fitted on the search window). It is not refitted on all data.
- Every change to a validated setting makes the old validation stale (`config_fingerprint`, see `backtest.md`).

## Tests
`tests/test_autotune.py` runs the tuner end to end on synthetic data, using a test strategy (`test_every`). It checks: window split and warm-up, parameter override, signal-time alignment, the gate, the apply rule, the ledger, the refusals, write and restore, rollback on failed validation, and the panel. No seq_* strategy is needed.

## Open audit items (not re-verified against the code)
- **H4 / M5**: concerns tied to the restored autotune. Re-check against this version before relying on it.

## Window dates (audit H4)
- `config/autotune.json` `window_dates` pins the search, holdout and sealed windows to calendar UTC times (`search_end`, `holdout_end`). The sealed window runs from `holdout_end` to the end of the data.
- Real history refuses to run until `window_dates` is set (`_check_pinned`). Fractions (`train_frac`, `sealed_frac`) are kept only for synthetic test data.
- The holdout ledger key is the configured holdout boundary, so it does not move as data grows. Keys from before this change no longer match: the holdout use counts restart once.
