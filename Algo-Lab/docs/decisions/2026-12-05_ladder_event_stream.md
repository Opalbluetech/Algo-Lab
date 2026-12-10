# Decision: event stream and ladder feed for the seq_* strategies

**Date:** 2026-12-05
**Source:** Algo-Pro `cycle.py` `run_cycles` (commit 32442ef) for the events. Plan 6.5 and 6.6 for the ladder.

## What was built
- `framework/strategies/seq/cycle.py`: a port of the cycle event generator without its sizing. It replays the closed-bar history and emits the LTF events (aggressive, conservative, invalidated), the HTF and MTF tree events, and the timed tree events for `tree.plan`.
- `framework/strategies/seq/ladder_feed.py`: `newest_orders()`. It replays the cycle's decisions through one `LadderBook` per MTF setup and returns the orders whose touch is on the newest closed LTF bar. The replay is stateless: no book state is stored between bars, the same design as the cycle engine. Full fill is assumed during the replay, as in Algo-Pro's `ladder_plan`.
- `sizing_stop()` moved to a module function in `strategies.py`, shared by the strategies and the feed.

## How it was checked
- **Parity with Algo-Pro `run_cycles`** (scratch harness, not committed): 340 cases, 129 with cycles. Zero mismatches in cycle events, statuses, HTF low, or tree decisions.
- `tests/test_seq_cycle.py`: structure and invariants on seeded data (statuses, LTF events after the HTF key, time order, tree sort order, every touch planned, total budget ≤ allocation). The fixtures have a 4-bar HTF and produce no cycle, so the tests use generated series.
- `tests/test_seq_ladder_feed.py`: per-order cap and lot rules; fail closed without ATR, without buffer room, on flat data, on zero equity; determinism; placement on real touches (truncating the data at each touch so the touch is the newest bar); the small-account refusal.
- Seq suites: 836 passed.

## Finding: small accounts and wide HTF stops
On the seeded data, the HTF stop is often ~3.6 % from entry. A leaf budget of 0.06 % on 10 000 equity is about 6 USD, which gives 0.0017 lot, below the 0.01 minimum. The book refuses (`below_min_lot`) and does not round up. This is correct fail-closed behaviour, but it means a small account may take none of these trades. The seeded-data tests use 1 000 000 equity for the placement path.

## Choices (for the owner to confirm)
1. **Replay-based book (stateless)**, not stored state. *Recommendation: keep.* It avoids persistence (6.11) for the ladder. Live partial fills would not be reflected in the replay, so the bot must reconcile fills separately.
2. **Buffer room** is a fixed input to the feed. *Recommendation: compute it at bot time from the open positions with `personal_buffer_room()`.* It is not wired yet.
3. **Small accounts:** *Recommendation: keep the refusal and show the owner the minimum equity for each allocation.* Raising the allocation is a personal-config change, not a code change.

## Not in this change
- Wiring `newest_orders` into the strategy signals and the bot's sizer (the next step).
- Live fill reconciliation against the replay.
- Enabling any strategy. Every entry stays `enabled: false`.
