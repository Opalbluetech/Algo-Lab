# `src/algolab/ml/`

Trade-quality model. Estimates P(win) for a signal from features known at the signal bar.

## Files
- `features.py`: builds features from the signal bar only.
- `model.py`: the model. Used as a filter: a trade is taken only when P(win) reaches the strategy's `ml_threshold`.

## Contracts
- Features must use closed bars only. A feature that reads the forming bar is look-ahead.
- Threshold lives in config, not code.
- `M.fit` runs inside autotune (see `optimize.md`). A failed fit must roll back.
