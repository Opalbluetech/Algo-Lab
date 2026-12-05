# Decision: ladder wiring into the runner (plan 6.5 and 6.6, live path)

**Date:** 2026-12-05
**Source:** `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md` sections 6.5 and 6.6. Owner: "Wire to bot", then "Start".

## What was built
- `live/groups.py`: position groups persist across cycles in `framework_groups.json` (open groups only).
  Each cycle: `manage()` runs group exits on the last closed LTF bar before entries. Children the broker already
  closed are recorded as BROKER_CLOSE. `sync()` runs after flatten and drops children no longer tracked.
- `framework/strategies/seq/strategies.py`: with `ladder` set, a seq strategy emits one BUY signal per ladder
  order (`ladder: True`, `group_id`, `htf_low` as the broker stop). Otherwise the single-trigger path is unchanged.
- `framework/bot.py`: ladder signals always go through the sizer (`rec.get("ladder")`), so the margin share and
  volume floor are checked even though lots are already set.
- `live/framework_runner.py`:
  - `_ladder_plan`: volume floor and margin share only. Under prop rules it refuses (plan 6.7 not designed).
  - `make_group_factory`: one PositionGroup per `group_id`, reused across fills.
  - `open_planned_risk`: account-currency risk of open groups (lots x distance to HTF low x contract size x rate).
    Any unknown conversion makes it infinite, so the buffer room is zero (fail closed).
  - `_ladder_context`: LotSpec from the broker spec, personal settings, `symbol_allocation_pct(n_symbols)`.
  - Personal settings load from `config/personal.json`. If invalid, SeqStrategy is not built (fail closed),
    and other strategies still run.
  - A ladder fill is tracked with `new_group_record`, so reconcile sees it and flatten can close it, but
    `positions.manage` skips it because the group owns its exits.

## Decisions taken
- Ladder orders are refused under prop rules until plan 6.7 defines the funded buffer room.
- The ladder placement price is the planned entry. The market order fills at the live price, so the group
  average is the real fill, and the HTF stop does not move.
- `max_open` counts broker positions, so one ladder group with several children uses several slots.
- If a child fill cannot be recorded, `sync()` drops the child from its group. The broker position then shows
  as an orphan, which blocks entries and raises a CRITICAL alert. This is intended (fail closed), but the exit
  for that child is then manual until the orphan is resolved.

## Not in this change
- Enabling any strategy. Every seq entry stays `enabled: false` until its backtest and e2e replay pass on
  real data.
- Funded-account buffer room (plan 6.7).
- Live fill reconciliation against the replay.
