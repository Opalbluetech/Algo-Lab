# Decision: ladder budget pool (plan 6.5 change)

**Date:** 2026-12-11
**Source:** owner instruction "impliment this plan" (ladder gate change). Plan doc: `docs/IMPLEMENTATION_PHASES_LADDER_POOL.md`.

## Owner decisions (confirmed, not reopened)
1. **Pooling is by budget** (percent of equity), not by slot count.
2. **Unused conservative budget is forfeited** at HTF invalidation (for the HTF level) and at the end of the MTF cycle (for the MTF level), as before.
3. **Pass-down happens only within a level.** Unused aggressive budget goes to the conservative stage of the same level. It never passes to the next level (MTF to HTF, or HTF to LTF).

**Open, not answered:** the aggressive share floor. The planner keeps its 0.30 floor (`SHARE_MIN` in `tree.py`). The config bounds (50 to 80, `config/risk.json`, enforced by `framework/personal.py`) are unchanged. The two differ and the owner has to decide.

## Rules now in the code
At each level (MTF over its HTF OCLs, HTF over its LTF OCLs), with parent = the budget that level's parent OCL drew:
- **Aggressive phase:** the first 3 OCLs take parent x share / 3 each.
- **Touch:** a conservative touch ends the aggressive phase. It is accepted after the level's first OCL, even before 3 aggressive OCLs. Before the first OCL it is refused (`not_waiting`).
- **Pool:** after a touch, pool = parent - aggressive drawn. Each OCL draws parent x (1 - share) / 2, capped at what is left. The last draw takes the remainder. Draws stop when the pool is empty (`htf_slots_used_or_not_armed`, the same reason as before).
- **Forfeit:** unused budget at HTF invalidation is forfeited. The MTF unused budget is forfeited at the end of the MTF cycle.
- **Second touch** at the same level: refused (`not_waiting`), no change.
- **Stateless:** `plan()` gives the same output for the same events.

## Worked numbers (2.5 % allocation, share 0.60; HTF OCL 0.50 %, LTF OCL 0.10 %)
- Touch after 3 aggressive: pool 0.20 %, two conservative draws of 0.10 %. Total 0.50 %.
- Touch after 1 aggressive: unused 0.20 %, pool 0.40 %, four conservative draws of 0.10 %. Total 0.50 %.
- No touch: three aggressive draws, 0.20 % forfeited.
- Share 0.80 (checked by the test, from the formula): aggressive slot = parent x 0.80 / 3 = 0.2667 of parent (the brief's 0.1333 was an arithmetic slip); conservative slot = 0.10 of parent. Touch after 1 aggressive: total draws equal the parent, and the last draw is the remainder.

## Planner output, cases 1 to 3 (LTF OCL draws, % of equity)
| Case | Events | Before | After |
|---|---|---|---|
| 1 | touch after the 1st OCL | a 0.10 agg; touch refused (`not_waiting`); b, c agg 0.10; d, e refused | a 0.10 agg; touch accepted; b, c, d, e cons 0.10 each. Total 0.50 |
| 2 | touch after the 3rd agg OCL | a, b, c agg; d cons 0.10; e refused | a, b, c agg; d, e cons 0.10 each. Total 0.50 |
| 3 | no touch | a, b, c agg; d, e refused | unchanged. 0.20 forfeited |

## Changes to behaviour (intended)
- After a touch, the level keeps drawing from its pool. Before, each touch armed exactly one draw. A case-7 regression note: the first conservative draw after a third-aggressive touch is the same as before (0.10 %). The second draw no longer needs a second touch. That follows owner rule d.
- A touch during the aggressive phase is accepted (before: refused).

## Tests
- `tests/test_ladder.py`: 88 pass. New: the three case studies with written-out expected values; cases 4 to 7; the touch-before-first-OCL refusal; pool total equals the parent for shares 0.50, 0.60 and 0.80; no budget created across 40 seeded random event sequences; statelessness; refusal reason names.
- The one test whose expectation the rule changes (`test_mtf_level_fires_three_aggressive_then_waits_then_one_conservative_per_arm`) is rewritten as `test_mtf_level_waits_then_the_pool_draws_conservative_until_empty`.
- Mutation check: removing the pool cap in `plan()` fails 23 tests.
- Labelled as the unused nominal table: the `tree_budgets().entry` assertions. `plan()` does not read them.
- Targeted run (`test_ladder`, `test_seq_cycle`, `test_seq_strategies`): 892 passed, 1 failed (pre-existing, below).
- Full suite: 2085 passed, 2 skipped, 2 failed. Both failures were present before this change (see below).

## Known failures (pre-existing, not caused by this change)
- `tests/test_seq_strategies.py::test_all_five_are_disabled_in_the_framework_config`: `config/framework.json` has `seq_engulfing` enabled (reason: GBPUSD, trial 9). This was not changed. Enabling and disabling strategies is an owner decision.
- `tests/test_replay_fixed_seed_output.py::test_fixed_seed_replay_output_is_unchanged`: the digest is not the pinned value at HEAD `780304d` either (checked on a clean worktree of that commit, before any edit). The digest is the same before and after this change, and the fixture has one order, so it does not exercise the new draw sizes. Not re-pinned.

## Files
- `framework/strategies/ladder/tree.py`: the pool gate (`SlotGate`), `plan()`, module header and docstrings.
- `seq/ladder_feed.py`: not changed. It reads only touch decisions and `context[0]`, whose shape is unchanged.
- `tests/test_ladder.py`: updated and extended as above.
- Docs: `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md` (6.5), `doc/agent/framework.md` (contracts), `docs/decisions/2026-12-05_ladder.md` (ceiling distance corrected), this note, and `docs/IMPLEMENTATION_PHASES_LADDER_POOL.md`.

## Not in this change
- No validation was run, and none was edited. Any change that affects trade decisions makes the old validation stale (`doc/agent/config.md`). A replay and a new validation are required before live use.
- No strategy was enabled or disabled. `DRY_RUN` is unchanged.
- `book.py` header still describes the ceiling as `price - HTF L`. The code uses the sizing stop. Left for a separate change.
