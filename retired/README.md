# retired/

Code and tests removed from the live path, kept for reference. Nothing here is imported by the app,
and pytest does not collect it (`testpaths = ["tests"]` in pyproject.toml).

Files are moved here with `git mv`, never deleted. To restore one, move it back and fix its imports.

| Folder | What is here | Why | Decision |
|---|---|---|---|
| `strategies/` | scalp, ocl, ocl_sell_fail, ocl_inverse, engulfing_ocl, engulfing_legacy | Legacy strategies. The plan replaces them with seq_* strategies. | `docs/decisions/2026-12-05_remove_legacy_strategies.md` |
| `framework/` | ocl_backtest.py | Backtest for the retired OCL strategies | same |
| `src/` | strategy.py | Legacy strategy.json parameter path | same |
| `optimize/` | autotune.py, __main__.py | Optimizer that tuned strategy.json | same |
| `ml/` | features.py, model.py, __init__.py | ML filter used only by the retired scalp path and autotune | same |
| `scripts/` | run_optimize.py | Runs the retired autotune | same |
| `config/` | strategy.json, autotune.json, framework_strategies_legacy.json | Legacy config and the legacy strategy entries | same |
| `tests/` | tests for the above, plus test_operator_manual.py | Tests of retired code, or of a deleted manual | same |
