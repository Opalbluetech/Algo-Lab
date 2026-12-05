# `src/algolab/optimize/`

Parameter tuning, and automatic choice of which strategies run.

## Files
- `autotune.py`: `_split()`, `_window_key()`, `run_sealed_test()`, and the apply block (`S.write`, `_sync_framework`, `M.fit`). Settings in `config/autotune.json`. Run with `scripts/run_optimize.py`.
- `selection.py`: ranks enabled strategies by live performance from the trade journal (not backtests) and keeps the top N running. Runs periodically.
- `__main__.py`: module entry point.

## Contracts
- Holdout and sealed windows are fixed calendar dates in config, never fractions of series length.
- The holdout ledger is keyed on those dates, so the "used N times" limit works.
- Apply is all-or-nothing. If any step fails after files are written, restore strategy, model, and framework files.
- Selection must not change a strategy's parameters. It only enables or disables.

## Open audit items (not re-verified against the code)
- **H4**: Split points move as data grows, so the holdout ledger key resets and the limit never triggers.
- **M5**: No rollback when `M.fit` raises after files are written.

## Tests to add
- Append bars → `hold_start` stays the same.
- Force an exception in `M.fit` → all three files restored.
