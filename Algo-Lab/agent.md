# agent.md: working rules for AI agents in this repo

Read this before changing anything. It states what the repo does, how to check your work, and the limits you must not cross.

## What this repo is

AlgoLab is a forex trading system on MetaTrader 5. It has four layers:

1. **Signals and strategies** (pure rules, no broker calls): `src/algolab/framework/strategies/` (no strategy enabled; see the strategy section)
2. **Backtest and validation** (same rules as live): `src/algolab/backtest/`, `src/algolab/framework/e2e.py`, `src/algolab/framework/replay.py`
3. **Live execution** (orders behind `DRY_RUN`): `src/algolab/framework/bot.py`, `src/algolab/live/`
4. **Advisory agents and tools** (recommend only): `src/algolab/agent/`, `src/algolab/mcp/`, `skills/multi-agent-frontline/`

## Hard rules

1. **Agents recommend. They never place orders.** Orders go only through `live/pipeline.py` and `live/adapter.py`, and only when `DRY_RUN=false`. Do not add an order tool to the MCP server.
2. **Keep `DRY_RUN=true` by default.** Never change it in code, config or tests.
3. **The framework is OFF until validated.** `config/framework.json` has `"enabled": false`. Turn a strategy on only after its backtest and replay pass, and say so in the change.
4. **Signals use closed bars only.** The last row of any frame is still forming. Use `closed()` or `iloc[-2]`. Never read a forming bar.
5. **Signal functions are pure.** No orders, no network, no file writes inside `signal()` or `signal_frames()`. State goes through `state()` and `restore()`.
6. **Thresholds belong in config.** Put new numbers in `config/*.json` or `config/profiles/*.json`, not in code.
7. **Do not weaken fail-closed behaviour.** Unknown open positions, unknown margin, and unpersisted signal keys all block the trade. Keep it that way.
8. **MCP tools stay read-only and advisory:** `scan_forex`, `run_agents`, `ask_llm`.

## Strategy model

Every strategy is a class with a `name`, exported in a module as `STRATEGY`. It is loaded by name from `config/framework.json`.

- `Strategy` (single timeframe): implement `signal(df)`.
- `MultiTimeframeStrategy` (HTF plus LTF): implement `signal_frames(frames)`. Also `state()`, `restore()`, `on_entry()`, `on_exit(reason, price)`.
- A signal dict must have `side` ("BUY" or "SELL"). A live order also needs `lots`, `sl`, `tp`, which the sizer fills in.

### Current strategies

**None is enabled.** Phase 1 retired the legacy strategies (scalp, engulfing, OCL, their inverses and sell-fail variants) to `retired/`. The decision note is `docs/decisions/2026-12-05_remove_legacy_strategies.md`. The framework runs with `strategies: []` and fails closed.

The autotuner (`optimize/autotune.py`) is restored for the ported strategies. It runs backtests and the optimizer only. It changes a strategy's params only through an approved, validated commit, and it never places orders.

New strategies come from `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md` (the `seq_*` family). Each one must follow the rules in this file, and must stay `"enabled": false` until `algolab validate` passes and the owner enables it.

### Helpers still in use

- `framework/strategies/indicators/hm.py`: the ONE Hilega-Milega RSI/EMA and ATR implementation. Every user imports it from there.
- `framework/strategies/engulfing_strategy.py`: `engulfing()`, `fib_entry_level()` and `DEFAULT_MIN_BODY_PCT`. These are helpers, not a strategy class. The scanner, the backtest and the signals shim import them.
- `framework/scanner.py`: `scan_frame` reports `status: ARMED`, `entry_level` and `floor`. It does not check the LTF touch.

### Price-math rules (apply to any SELL or mirrored logic)

- Never use a multiplicative tolerance on a price (`x * 0.995`). It breaks for negative prices. Use `x ± 0.005 * abs(x)`.
- Never clamp a price with `max(x, 0)` unless it is known to be positive.

## How to check your work

```bash
cd algo-lab
PYTHONPATH=src python -m pytest -q          # full suite (testpaths = tests), currently 308 passed, 1 skipped
```

`tests/conftest.py` gives each test its own state folder. Do not write to the real `state/` from tests.

Before reporting a strategy change as done:

- The full test suite passes.
- New logic has a test that would fail without the change.
- For a new or changed strategy, the backtest and the e2e replay (`framework/e2e.py`) run with the same settings.
- Config changes keep `"enabled": false` for anything not yet validated.

## Working conventions

- Make small, reviewable changes. One concern per commit.
- Run the protection and position tests after any change to `protect.py` or `positions.py`.
- Keep prompts and MCP output compact. Send candidates as JSON, not raw candles.
- Do not add dependencies without a reason. `requirements.txt` is the core set. `requirements-live.txt` holds the Windows MT5 packages.

## Ops pointers

- Framework cycle: `python -m algolab.live.pipeline --framework` (every 5 minutes)
- Alert-only scan: `python -m algolab.ops.pipeline` (every 15 minutes)
- Multi-agent pipeline details: `skills/multi-agent-frontline/SKILL.md`

## Limits to state honestly

No strategy here guarantees accuracy or profit. The validation gate reduces the chance of trading parameters that only fit past data. It does not predict the future. Any strategy change should be run on a demo account for several weeks before `DRY_RUN=false`.
