# Decision: position group and bot wiring (plan 6.6)

**Date:** 2026-12-05
**Source:** `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md` section 6.6. Owner asked to "wire to bot".

## What was built
- `framework/strategies/ladder/group.py` `PositionGroup` (pure): one group per MTF cycle. Children are the filled entries. Average entry is quantity-weighted. The stop is the HTF L and does not move on conservative touches. Breakeven arms at `breakeven_rr` x R (R = average - HTF L). The trail runs only after breakeven. Target = average + `target_rr` x R. A stop-out closes the whole group and cancels pending children. A group with no exit rule raises (fail closed). `reopen()` keeps the group open after a failed broker close.
- `framework/bot.py`: optional `group_factory` and `groups`. After a real fill, the child joins its group. `manage_group()` runs the group's exit on the latest bar and closes each child at the broker. If a close fails, the group reopens. Children that closed are removed from the group.
- Without `group_factory` the bot's order path is unchanged.

## How it was checked
- `tests/test_ladder_group.py` (9): weighted average, HTF stop held until breakeven, breakeven at `breakeven_rr`, trail only after breakeven, trail never moves down, target intrabar, stop-out closes all and cancels pending, no exit rule refused, null target uses the trail.
- `tests/test_bot_groups.py` (5), fake adapter: fills join the group, stop-out closes every child, a failed close keeps the group open with the closed child removed, target closes intrabar, no group means no change.
- Full suite: 499 passed, 1 skipped.

## Decisions
1. **Trail gated on breakeven for groups.** Plan 6.6 says "trail moves only after breakeven". `protect.Trade` computes its trail before breakeven. The group follows the plan. This is a deliberate difference from the single-trade rule.
2. **Partial close:** a child is removed from the group only after its broker close succeeds. A failed child stays open, so the bot never thinks a closed position is still live.

## Not wired yet (next steps)
- Sizing through `LadderBook` and the tree. The bot still sizes from `make_sizer` (6.4), not from the ladder budget. Wiring this needs the tree event stream (HTF OCL formed, touches) from the strategies. The seq strategies emit one signal per trigger today.
- Group persistence across restarts (6.11).
- Who creates the group: the `group_factory` policy (one group per MTF cycle id) is not yet defined in the runner.
- Pending broker orders: market orders fill at once, so only in-memory pending lots exist.
- The buffer room for funded accounts (6.7).

## Not in this change
- Enabling any strategy. Every entry stays `enabled: false`.
