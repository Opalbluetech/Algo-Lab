# `src/algolab/ml/`

Trade-quality model. It estimates P(win) for a signal from features known at the signal bar, and filters trades: a trade is taken only when P(win) reaches the strategy's `ml_threshold`.

## Files
- `features.py`: `build(df, rsi_n, atr_n)` returns features per closed bar (RSI, RSI slope, ATR%, EMA gap, body ratio, range, 5- and 20-bar returns, hour, weekday). `FEATURES` is the column list.
- `model.py`: `dataset(trades, feats)`, `fit`, `proba`, `save`, `load`. `MODEL_FILE` is `models/trade_filter.joblib`. `MIN_TRADES` is 60.

## Contracts
- Features use closed bars only. Each value at bar t must not change when later bars are added (`tests/test_autotune.py::test_features_have_no_lookahead`).
- The signal bar of a trade is the clock bar before its entry bar (`optimize/autotune.py::to_trades`).
- The threshold is a search-space value in `config/autotune.json` (or a strategy's `ml_threshold` in `config/framework.json`), not code.
- `fit` raises if there are fewer than `MIN_TRADES` trades or only one outcome. Callers treat that as "no candidate", never as a pass.
- The model file is written only by an approved, validated tuner commit (`commit_candidate`). It is removed when the ML filter is off.
- `save` writes `trade_filter.joblib.sha256` next to the model. `load` refuses a model with a missing or mismatched checksum (`ModelIntegrityError`), because joblib unpickles the file. Remove the model with `model.remove()` so the checksum goes too.
- The live pipeline does not read this model yet. Wiring it into the framework is a later phase.
