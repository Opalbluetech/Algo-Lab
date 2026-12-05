# `src/algolab/framework/`

The Bot and its building blocks: symbols, timeframes, prop rules, stop and exit rules, the scanner, strategies, backtests, Monte Carlo, and replay.

## Key files
- `bot.py`: the `Bot` class. Adds strategies, runs them, and calls the adapter. Default entry gate (spread, session).
- `prop.py`: funded-account rules (plan 6.7) and `guard.check_entry(...)`. Flat `config/prop.json` (FundingPips values from the plan; `enabled: true`). Entries stay blocked until `drawdown_type`, `drawdown_basis` and `allowed_instruments` are set. `news_scraper` (ops) writes the news cache the gate reads.
- `protect.py`: stop and exit rules for an open OCL trade. Pure. Used by both backtest and live manager.
- `scanner.py`: `scan_frame` and `scan_all`. Reports `ARMED`, `entry_level`, `floor`.
- `replay.py`: runs the live framework code path over history with a simulated broker (`SimBroker`).
- `e2e.py`: `run_e2e()`.
- `ocl_backtest.py`: OCL and inverse (SELL) backtests, including `run_inverse_backtest()` and `run_sell_fail_pair()`.
- `montecarlo.py`: bootstrap check of a trade log and a win-rate gate.
- `symbol.py`, `timeframe.py`: symbol and timeframe helpers.
- `strategies/`: the strategy classes and `indicators/hm.py` (the Hilega-Milega math, one home for all users).

## Contracts (from `agent.md`)
- Signals use closed bars only. Never read the forming bar.
- `signal()` and `signal_frames()` are pure: no orders, no network, no file writes. State goes through `state()` and `restore()`.
- Inverse (SELL) blueprints mirror prices. Never use `x * 0.995` on a price. Use `x ± 0.005 * abs(x)`. Never clamp with `max(x, 0)` unless the value is known to be positive.
- SELL handoff state uses the `"SELL:"` prefix in `state/framework_handoff.json`.
- Prop mode and the Bot's default gate must both pass. Return the first failure.
- Replay and e2e must use the active prop profile and the costs from `config/backtest.json`.

## Open audit items (not re-verified against the code)
- **C3**: Prop FAILED flatten leaves untracked positions open (see `live.md`).
- **M1**: The replay runs with prop disabled and uses hard-coded spreads (0.0002 default) instead of the costs config.
- **M4**: `combined_gate()` may skip the Bot's default gate. Confirm in `framework/bot.py`.

## Account modes
| Mode | Config | Rules |
|---|---|---|
| Funded (prop) | `config/prop.json` `enabled: true` | Loss limits, lot caps, per-order cap, consistency, news blackout, FAILED flatten, weekend close |
| Personal | `config/prop.json` `enabled: false` | Risk budget only |

Validate each mode separately. A result for one does not cover the other.

- `strategies/ladder/`: risk budget tree (`tree.py`, ported from Algo-Pro risk_tree.py) and the per-MTF-cycle order book (`book.py`: order cap, HTF-stop loss ceiling, carry). Plan 6.5. Wired: the seq_* strategies emit ladder children when `ladder` is set by the runner (see `docs/decisions/2026-12-05_ladder_wiring.md`).
- `strategies/ladder/group.py` (plan 6.6): one position group per MTF cycle, shared HTF stop, breakeven and trail on the group average, fail-closed exit rule check. Wired into `bot.py` through `group_factory`, `groups` and `manage_group()`. Groups persist across cycles in `live/groups.py` (`framework_groups.json`). Sizing from the ladder book is wired; personal account only (prop rules, plan 6.7, refuse ladder orders).
