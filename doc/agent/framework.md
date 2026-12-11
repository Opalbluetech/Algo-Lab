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
- Ladder gate (plan 6.5, owner 2026-12-11): each level is a budget pool. The first 3 OCLs take aggressive slots (parent x share / 3). A conservative touch ends the aggressive phase. After a touch each OCL draws parent x (1 - share) / 2 from what is left in the pool. Unused budget passes down only within a level, and is forfeited at HTF invalidation and at the end of the MTF cycle. The planner (`ladder/tree.py` `plan()`) must never create budget and must stay stateless.
- Replay and e2e must use the active prop profile and the costs from `config/backtest.json`.

## Replay speed contract (audit A12)
The replay and the live cycle share one code path, so these caches must never change a decision. Each one is exact:
- **Pattern memo** (`seq/patterns.py`): `ocl_rrg` and `swing_pattern` are cached by the content of the closed bars they read. `ocl_rrg(df, last)` reads bars `last-4..last`. `swing_pattern(df, i)` reads `i-4..i+3` and is cached only when `i+4 <= len(df)`, so a bar still forming never fills the cache. Stored answers are relative to the index and rebuilt for the caller. Keys are bar bytes, so symbols and timeframes never collide.
- **Scan memo** (`seq/cycle.py`): `mtf_touch`, `first_sweep_after` and `htf_stage` read one frame each. Their results are kept per frame content (exact arrays, compared bar by bar, never by identity or timestamp alone) for the last 32 frames. A new bar is new content and is scanned again. The raw scans are `_mtf_touch_raw`, `_first_sweep_after_raw` and `_htf_stage_raw`. `htf_stage` starts at the first bar at or after its start time (binary search), and its forward scans are vectorised.
- **Unchanged state writes** (`ops/state.py`): `skip_unchanged_writes()` is entered only by `run_e2e`. Inside it, a `write_json` whose text equals the last text this run wrote to that file is skipped. The replay's state folder is private to the run. Live code never enters that block, so every live write still happens.
- **Not incremental yet:** `ltf_loop`, `newest_setup` and the ATR tail still run per cycle. Measured cost is about 4.5 ms per bar, flat from 15k to 20k bars on EURUSD M1 (single strategy, prop on).
- **Parity:** `tests/test_seq_cycle_parity.py`, `tests/test_seq_pattern_memo.py`, `tests/test_replay_state_writes.py` and `tests/test_replay_fixed_seed_output.py` pin these caches against the original loops. Any change to these paths must keep the replay trade log byte-identical.

## Open audit items (not re-verified against the code)
- **C3** (fixed; see `live.md`): prop FAILED and weekend flatten cancel resting orders, clear peg remainders on FAILED, and close orphans.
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
