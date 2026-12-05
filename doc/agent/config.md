# `config/`

JSON settings. A change here can change live trading or invalidate validation.

## Files
- `framework.json`: Bot settings. `enabled` (off until validated), `timeframe`, `max_open`, `risk_per_trade`, `max_lots`, `magic`, `deviation_points`, `max_spread_atr`, `strategies`, `entry_gate`, `max_margin_use`.
- `prop.json`: prop rules. Example profiles only. Copy real numbers from the firm's terms.
- `live.json`: live sizing and limits.
- `ops.json`: ops settings, including the symbol list.
- `backtest.json`: spreads, commission, and cost model used by replay and validation.
- `validation.json`: validation thresholds and report age.
- `autotune.json`, `selection.json`, `strategy.json`, `llm.json`: autotune, strategy selection, strategy, and LLM settings.
- `strategies/`: strategy templates.
- `profiles/local.json`, `profiles/vps.json`: environment profiles. `dry_run` defaults to true.

## Contracts
- No secrets in config. Use environment variables (`.env`, never committed).
- Changing `framework.json` `magic` changes which positions the bot considers its own. Treat it as a breaking change.
- Any change that affects trading needs validation before it goes live.
- Only autotune writes strategy parameters, and only through `optimize/autotune.py`.
