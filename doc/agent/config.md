# `config/`

JSON settings. A change here can change live trading or invalidate validation.

## Files
- `framework.json`: Bot settings. `enabled` (off until validated), `timeframe`, `max_open`, `risk_per_trade`, `max_lots`, `magic`, `deviation_points`, `max_spread_atr`, `strategies`, `entry_gate`, `max_margin_use`.
- `prop.json`: funded-account rules, flat (one firm). Added keys beyond the plan: `weekend_close_utc`, `buffer_of_daily_room_pct` (8), `per_order_max_pct` (0.4), and the `news` block (scraper on: calendar page first, then the weekly XML feed in `fallback_url`, once per ISO week; times in the feed are UTC; `stale_after_hours` 192 so a weekly cache is not stale; manual blackout list empty). Set the firm's real numbers from its terms. `session_window_ist` (null = no window) is an owner window in IST: `{"start": "HH:MM", "end": "HH:MM"}`; new entries are refused outside it, and a start after the end runs past midnight. Open positions are not closed by it.
- `risk.json`: personal-account risk settings (`framework/personal.py`). Placeholder values until the owner adjusts them in the dashboard. `target_rr` is null, which blocks live trading. `framework.json` `cycle_interval_minutes` (5) is the expected cycle interval and must equal the LTF of enabled strategies (plan 6.11). `peg_topup_attempts` (default 2) is how many cycles an unfilled entry remainder is re-sent before it is dropped. Aggressive share must stay between `aggressive_share_min_pct` and `aggressive_share_max_pct` (50–80 by default); out-of-range values are refused, not clamped.
- `live.json`: live sizing and limits.
- `ops.json`: ops settings, including the symbol list.
- `backtest.json`: spreads, commission, and cost model used by replay and validation.
- `validation.json`: validation thresholds and report age.
- `autotune.json`: optimizer settings. `strategy_type` (null until a ported strategy is chosen), `search_space` (params and `ml_threshold` ranges), split fractions, gate thresholds, `auto_apply` (false), `allow_synthetic` (false).
- `selection.json`, `llm.json`: strategy selection and LLM settings.
- `strategies/`: strategy templates.
- `profiles/local.json`, `profiles/vps.json`: environment profiles. `dry_run` defaults to true.

## Contracts
- Both `risk.json` and `prop.json` are in the validation fingerprint. Editing either makes an old validation stale.
- Dashboard edits (`risk.json`, `prop.json`) need `DASH_ALLOW_WRITES=true`. Each save writes a `.bak` and an audit line in `state/`.
- No secrets in config. Use environment variables (`.env`, never committed).
- Changing `framework.json` `magic` changes which positions the bot considers its own. Treat it as a breaking change.
- Any change that affects trading needs validation before it goes live.
- Only the autotune writes a strategy's params, and only through `optimize/autotune.py` (`commit_candidate`, after the gate and the formal validation pass).
