# Funded-account checks (plan 6.7) and news (plan 6.8)

Date: 2026-12-06

## Decided by the owner
- Use the FundingPips values from the plan in `config/prop.json`.
- Build the news scraper in full (the agent had advised against it; the owner chose to build it).
- Depth comes from the MT5 market book.

## What shipped
- `framework/prop.py`: plan rules 1 to 11 in order. `check_entry` takes `symbol`, `open_risk`, `open_lots` and `news_windows`. `max_lots_for` takes the open exposure too.
- `live/framework_runner.py`: exposure of open positions (`open_exposure`), the flat check for every entry (plain, OCL, ladder child) and the entry gate. Ladder orders are now allowed under prop, and checked by the flat rules.
- `ops/news_scraper.py`: the calendar fetch, once a day after `fetch_time_ist`, one attempt per day, 5 s request gap, login only when the stored session is rejected. A cache older than 24 h is treated as failure. The framework only reads the cache; it never calls the network.
- `ops/pipeline.py`: `news_hooks()` runs the daily fetch and the stale and inactive alerts. It never raises.
- `framework/e2e.py`: always passes its own prop config to the replay. It never reads the real `config/prop.json` by accident.
- `dashboard/prop_edit.py`: edits the flat file. Editable: numeric and yes/no limits only.

## Interpretations (to confirm with the owner)
- Daily loss base: equity at the 03:00 IST reset (21:30 UTC).
- Worst case: open stop risk plus the new order's stop risk must stay within 8 % of the daily room.
- Trailing drawdown floor: peak equity minus the drawdown limit.
- Consistency: today's profit against total profit (both measured from the account size).
- Only `drawdown_basis: "equity"` is accepted.
- `allowed_instruments`, when set, must include `XAUUSD` (validator rule from plan 6.7).

## Known limits
- The scraper's HTML parser matches class names and is UNVERIFIED against the live page. Check it once before enabling. Confirm the site's terms allow automated reading and stored credentials are acceptable. The scraper is off by default.
- The FundingPips config blocks entries until `drawdown_type`, `drawdown_basis` and `allowed_instruments` are set.
- Replay and e2e tests use explicit prop settings, never the real file.

## Later the same day
- Funded config: static total drawdown 8 % (`max_drawdown_pct`), `drawdown_basis` equity, and an instrument list of the eight most-traded pairs (EURUSD, USDJPY, GBPUSD, AUDUSD, USDCAD, USDCHF, NZDUSD, EURJPY) plus XAUUSD. The pairs come from published turnover rankings, not from the terminal: confirm the broker's symbol names.
- Audit M4: entry checks run in order; a prop pass never skips the others.
- Audit H5: malformed LLM verdicts are skipped and never cached.
- Audit H4: autotune windows are calendar dates (`window_dates`). Real history refuses to run until the owner pins them.
- Audit C2: every synchronous MT5 call has a timeout (`mt5_call_timeout_s`). A timed-out order is reported as unknown state.

## Still open
- Scraper parser: not checked against the live markup (the calendar URL is not reachable from this environment). Send one calendar row's HTML to check it.
- Plan 6.9 demo run, min-equity table (needs exported history), and broker symbol names: need the terminal.
- Windows PID check for the cycle lock: needs a VPS run.
- Owner to decide: `window_dates`, the drawdown interpretations listed above.

## Audit items fixed the same day (status: claude/Algo-Lab-audit-status.md)
- M1: validation replays with the live prop setting; costs from config/backtest.json. M2: per-symbol staleness. M3: unvalidated alerts are labelled. M5: a failed apply restores the old files.
- L1: status reads the live cycle file. L2: an alert is sent only when every channel delivered. L3: kill wording. L4: deposits cached per ticket. L5: ops lock. L6: future timestamps stale. L7: fingerprint covers ops, live and symbols.
- Operator action: run `algolab validate` (the fingerprint changed) and pin `window_dates` before any autotune run.
