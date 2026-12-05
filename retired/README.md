# retired/

Code and tests removed from the live path, kept for reference. Nothing here is imported by the app,
and pytest does not collect it (`testpaths = ["tests"]` in pyproject.toml).

Files are moved here with `git mv`, never deleted. To restore one, move it back and fix its imports.

| Folder | What is here | Why | Decision |
|---|---|---|---|
| `strategies/` | scalp, ocl, ocl_sell_fail, ocl_inverse, engulfing_ocl, engulfing_legacy | Legacy strategies. The plan replaces them with seq_* strategies. | `docs/decisions/2026-12-05_remove_legacy_strategies.md` |
| `framework/` | ocl_backtest.py | Backtest for the retired OCL strategies | same |
| `src/` | strategy.py | Legacy strategy.json parameter path | same |
| `config/` | strategy.json, framework_strategies_legacy.json | Legacy config and the legacy strategy entries | same |
| `tests/` | tests for the above, plus test_operator_manual.py | Tests of retired code, or of a deleted manual. The restored autotune is tested in `tests/test_autotune.py` | same |

## Restored
- Phase 7 (owner's Q6): the autotune, the ML package, `config/autotune.json`, `scripts/run_optimize.py` and `optimize/__main__.py` are back in the live tree, retargeted to the ported strategies (see `docs/decisions/2026-12-05_restore_autotune.md`). `optimize/__main__.py` was also the selection entry point, so it was retired by mistake in Phase 1.
