# Implementation phases: ladder budget pool (plan 6.5 change)

Last updated: 2026-12-11. Nothing here enables a strategy. `framework.enabled` and every seq entry stay as they are, and `DRY_RUN` stays `true`. Any change that affects trade decisions makes the old validation stale (`doc/agent/config.md`). A replay and a new validation are required before live use.

## Goal

Unused aggressive budget at a level passes to the conservative stage of the same level. A conservative touch ends that level's aggressive phase. Owner decisions 1 to 3 (2026-12-11) are in `docs/decisions/2026-12-11_ladder_pool.md`.

## Phases

| Phase | Work | Files | Status |
|---|---|---|---|
| 0 | Sync repo, baseline tests, read the planner, feed and docs | none | Done. Baseline: 837 passed, 1 failed (pre-existing, see below) |
| 1 | This plan doc | `docs/IMPLEMENTATION_PHASES_LADDER_POOL.md` | Done |
| 2 | Pool gate in the planner: `SlotGate` tracks the parent budget, the aggressive phase, the touch flag and the pool. `plan()` draws from the pool. Refusal reasons unchanged. | `framework/strategies/ladder/tree.py` | Done |
| 3 | Tests: the seven case studies, pool conservation for shares 0.50, 0.60, 0.80, statelessness, the updated tests that the new rule changes | `tests/test_ladder.py` | Done (88 pass; mutation check fails 23) |
| 4 | Docs: tree.py header, plan 6.5, framework contracts, the 2026-12-05 decision note correction, the new 2026-12-11 decision note | the doc files | Done |
| 5 | Targeted tests, then full suite, then commit and push, then verify the push on the remote | all | In progress |

## Pre-existing failure (not caused by this change)

`tests/test_seq_strategies.py::test_all_five_are_disabled_in_the_framework_config` fails before any edit. `config/framework.json` has `seq_engulfing` enabled (reason: "trial 9, GBPUSD only"), while the test and decision note A14 expect every seq entry disabled. The task forbids changing strategy enablement, so this is left as is and reported.

## Known differences and open items

- Share floor: `tree.py` `SHARE_MIN = 0.30`, config bounds are 50 to 80 (`config/risk.json`). Kept as is, per the task. Reported.
- Full suite: 2 failures, both present before this change (see above and `docs/decisions/2026-12-11_ladder_pool.md`).
- `ladder/book.py` header says the ceiling uses "price - HTF L". The code uses the sizing stop. Out of scope for this change. Reported.
- `ladder_feed.py` is not changed. It reads only touch decisions and `context[0]`, and both keep their shape.
