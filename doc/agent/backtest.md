# `src/algolab/backtest/`

Validation. Decides whether a configuration is allowed to trade live.

## Files
- `engine.py`: backtest with the same rule the live scanner uses. Higher-timeframe engulfing confirmed by Hilega-Milega RSI/EMA. ATR stop and target, spread and commission. Entry at the next bar's open. One position at a time.
- `validate.py`: `framework_replay()`, `config_fingerprint()`. Writes the report the live gates read. Thresholds in `config/validation.json` (folds, minimum trades, minimum profit factor, minimum positive-fold ratio, max report age 30 days).

## Contracts
- The fingerprint must cover every setting that changes results (see config.md).
- A report older than `max_age_days` or with a different fingerprint is not valid.
- Replay uses the same profile as live.

## Open audit items (not re-verified against the code)
- **M1**: `framework_replay()` runs with prop disabled and uses a hard-coded `SPREADS` dict instead of `config/backtest.json`.
- **L7**: `config_fingerprint()` omits some config files that can change results.

## Tests to add
- Change a symbol or `max_open_trades` → fingerprint changes → old report rejected.
- Replay with the prop profile reproduces the lot caps.

## Replay gate for seq strategies (plan 6.14)
- `REPLAY_TYPES` = `discovered` plus the five `seq_*` types (`SEQ_TYPES`). An enabled type outside this list still fails validation.
- Seq types replay through `run_framework`, the same path live uses (groups, ladder and prop checks).
- Real data is still required: `framework_replay` refuses with "data missing" when the M5, M15 and H1 CSVs for the profile symbols are absent. The plan asks for 1-minute history for the 1m LTF; `config/framework.json` is on M5 for the seq strategies, which is an owner decision.
