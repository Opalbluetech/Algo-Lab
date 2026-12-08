# `src/algolab/live/`

The only code path that can place broker orders. Everything here is gated by `DRY_RUN`.

## Files
- `adapter.py`: MT5 wrapper. `candles()`, `server_utc_offset()`, `net_deposits()`, order calls.
- `positions.py`: `manage()` (trail and HTF exits) and `flatten()`. Tracked positions are in `state/framework_positions.json`.
- `framework_runner.py`: `run_framework()`. Entry gate (`combined_gate()`) and the prop FAILED and weekend flatten. Runs only after `ops` `guard()` passes.
- `pipeline.py`: live cycle entry point. `python -m algolab.live.pipeline --framework`.
- `sizing.py`: risk-budget sizing in account currency. Shared by the legacy pipeline and the framework. `lots_for_stop` (plan 6.4) sizes seq_* signals from `sizing_stop`: floor to the lot step, refuse below min lot, fail closed on bad inputs. `make_sizer` uses it when a signal carries `sizing_stop`, so the replay and the bot size the same way.

## Contracts
- Agents never call these functions. Order placement stays here (see `agent.md` rule 1).
- Bar times are server time. MT5 has no usable server clock call (`time_current` is not used). The offset is computed once per adapter (`ensure_server_offset()`): the reference symbol's tick (`time_reference_symbol`, default BTCUSD) gives a candidate, rounded to 15 minutes. The candidate is used only if it equals `server_utc_offset_hours`; otherwise the configured value is used. `candles()` and `feed_health()` check each tick against `server_now()` (local epoch plus the cached offset), with no sleeps. A single tick cannot prove its own age, so a frozen feed that matches the configured offset is not detected from the tick alone.
- `manage()` handles each position on its own. One bad record must not stop the others.
- Prop entry blocks and flatten decisions come from `framework/prop.py`.
- Entries are bounded pegs (plan 6.10, `live/peg.py`): a LIMIT child at the best price on its side, one tick inside the spread, capped at reference ± spread limit, at most `peg_max_attempts` placements, cancel before reprice, stop at a partial fill. Exits stay MARKET. `run_framework(entry_mode=...)` defaults to `"peg"`; replay passes `"market"` because the simulated broker has no pending orders.
- Top-ups: anything of an entry not filled is kept in `state/peg_remainders.json` (survives a restart). Each cycle, before new signals, `peg.run_topups` uses one attempt per remainder (`peg_topup_attempts`, default 2, written before sending) and sends it through the Bot's gates and the peg (`Bot.place_remainder`, no re-sizing). A ladder remainder joins only its own group. If the group is open it joins it; if the group closed, or a child had filled and the group is gone, the top-up is refused. If no child ever filled, the group does not exist yet: the top-up's first fill creates it from the context stored with the remainder (`ladder`, `htf_low`, `ltf`), and a remainder without that context is refused (fail closed).
- Framework schedule (plan 6.11, `framework/schedule.py`): the cycle refuses with `interval_ltf_mismatch` when the declared interval (`ALGOLAB_CYCLE_MINUTES`) or `cycle_interval_minutes` differs from the LTF of any enabled strategy or `timeframe`. Scheduler: `deploy/systemd/algolab-framework.timer` (every 5 min, 30 s after the bar) and `deploy/windows/register_framework_task.ps1`. Neither is enabled by default; enable after the framework is validated. Overlapping runs are skipped by the `framework` cycle lock.
- Peg child size (owner confirmed): the whole remaining lots, capped at `peg_bid_fraction` (50 %) of the volume at the best level on our side (plan 6.10). Missing depth gives a child of the remaining lots and logs `depth_missing`.
- Peg is validated on the demo account only (`limit_order`, `cancel_order`, `order_fill` need a demo run).
- `DRY_RUN=true` must mean no broker order for entries and exits.

## Open audit items (not re-verified against the code)
- **C1**: partly addressed. The offset no longer comes from the traded symbol's tick alone (see Contracts). A feed frozen in step with the configured offset still passes; an independent wall-clock or persisted last-tick check would close that.
- **C3**: `flatten()` closes only tracked positions. Untracked positions with the project magic (`config/framework.json` `magic`) stay open through a prop breach.
- **H1**: `manage()` and `flatten()` take no `dry_run` argument, so existing positions can be closed in dry-run mode.
- **H2**: `manage()` catches only `AdapterError`. Any other exception stops management for all positions.
- **M4**: When a prop guard exists, `combined_gate()` returns the prop check without calling `prev_gate`.
- **L4**: `net_deposits()` requests deals from epoch 0 every cycle. Cache the total and fetch only newer deals.

## Tests to add
- Tick 2 h old → cycle refuses to trade.
- Untracked position with the project magic → closed on prop FAILED.
- `DRY_RUN=true` → zero broker order calls on entry and exit.
- One malformed position record → other positions still managed.
