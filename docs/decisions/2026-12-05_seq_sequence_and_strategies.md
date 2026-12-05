# Decision: sequence engine and the five seq_* strategies (plan 6.2 and 6.3, Phase 4)

**Date:** 2026-12-05
**Source:** `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md` sections 6.2 and 6.3. The owner's instruction: "Go straight to 6.2 and 6.3".
**Ported from:** Algo-Pro `owner_patterns.py` at commit `32442ef`, function `sequence()` and its helpers.

## What was built
- `src/algolab/framework/strategies/seq/sequence.py`: `evaluate(kind, mtf, htf, ltf, fresh=True)`. Steps: newest MTF setup, MTF touch (fail kinds only after the confirm candle), HTF sweep after the touch (not for `ocl_bottom`), then the LTF candidate that completes after the sweep and whose key is touched on the newest closed bar. Returns entry, times, `htf_low`, `conservative`, or None (fail closed).
- `src/algolab/framework/strategies/seq/strategies.py`: the base `SeqStrategy` and five classes, all BUY only. `signal_frames` is pure. It emits `side`, `entry`, `htf_low`, `conservative`, `atr` (LTF ATR(14) on the trigger bar), `sizing_stop`, `trigger_time`, `pattern`. `sizing_stop = max(atr_mult x ATR, (entry - htf_low) + buffer_pct/100 x entry)`, and None when the ATR or the HTF low is missing.
- Registry: `seq.strategies` added to the built-in plugin modules.
- `e2e.required_timeframes` now reads the `mtf` param too. Before this, a replay with an MTF strategy would miss its middle timeframe.
- `config/framework.json`: five entries, all `"enabled": false`, with `htf` H1, `mtf` M15, `ltf` M5 (provisional, see open questions).

## How it was checked
- `tests/test_seq_sequence.py` (14 tests): trigger per kind, conservative level per kind, sweep as the stop reference, and one test per failure reason.
- `tests/test_seq_strategies.py` (21 tests): registry, disabled by default, replay timeframes, trigger output and stop formula, no-trigger cases, no I/O, state hooks.
- Shared fixtures in `tests/seq_fixtures.py`.
- Parity against the Algo-Pro `sequence()` (scratch harness, not committed):
  - Random series, 400 seeds, all five kinds, `fresh` both ways: 8,000 comparisons, zero mismatches. Only `ocl_bottom` produced hits on random data, because the sweep-gated kinds rarely fire on random walks.
  - Scenario pass over the fixtures (sweep on/off, stale touch, LTF engulf on/off, `fresh` both ways): 80 comparisons, hits for all five kinds, zero mismatches.
- Full suite: 439 passed, 1 skipped.

## Decisions taken
- Stop reference: the plan (6.4) says the HTF swing low, which differs from the source's `sequence_signal`, which uses the LTF OCL low. This follows the plan.
- `seq_ocl_sell_fail_bottom` has no HTF sweep, so it has no HTF stop reference. It returns `sizing_stop: None`, so it cannot place an order (fail closed). This needs an owner decision.
- Only BUY sides are emitted. The source is long-only for these setups in the rules as ported. SELL mirrors are not built.
- The strategies carry counters only in `state()`/`restore()`. They hold no trade decision state, so a restart cannot change what is signalled.

## Open questions for the owner
- Timeframes for the five strategies (provisional H1/M15/M5). Recommendation: keep H1/M15/M5 until the e2e replay and backtest run on real data, then confirm.
- The no-sweep kind `seq_ocl_sell_fail_bottom`: it needs its own stop reference. Recommendation: keep it fail closed (no order) until the owner gives a rule.

## Not in this change
- Sizing and the ladder (6.4 onward). `sizing_stop` is emitted but nothing consumes it yet.
- Enabling any strategy. Every entry stays `enabled: false` until its backtest and e2e replay pass.
