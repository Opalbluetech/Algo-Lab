# Decision: port the sequence pattern rules (plan 6.1, Phase 4)

**Date:** 2026-12-05
**Source:** `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md` section 6.1, and the owner's rules of 2026-11-19 and 2026-11-22.
**Ported from:** Algo-Pro `src/quant/engines/alpha/strategies/owner_patterns.py` at commit `32442ef`.

## What was ported
- Detection and confirm rules only, in `src/algolab/framework/strategies/seq/patterns.py`: egpattern, OCL (3/4/5-candle, first break wins), body rule, confirm candle (void and pending), HTF swing level and sweep, freshness helper.
- Not ported in this phase: ATR and sizing (6.4), the sequence engine and the five strategies (6.2, 6.3).

## How it was checked
- `tests/test_seq_patterns.py` (22 tests): one fixture per rule, the void and pending cases, and a check that detection does no I/O.
- Parity: the port and the Algo-Pro source were run on 12 random series of 400 bars (about 38,000 comparisons across every detection function). Zero mismatches. Every rule path produced hits, including fail patterns (about 20 hits each).

## Notes
- The source's `sequence` and `sequence_signal` are not part of this port. They include ATR and freshness logic that belong in the strategies.
- The sell-fail top level and the 4-candle key are the source's current interpretations. The owner has not reviewed them in this repo.
