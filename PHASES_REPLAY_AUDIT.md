# Replay audit and implementation phases

Last updated: 2026-12-09. Nothing here enables a strategy. `framework.enabled` stays `false` and `DRY_RUN` stays `true`.

## How the audit was run

- Baseline at commit `77e1aeb`: 1631 tests passed, 2 skipped (Python 3.13).
- Simulated replay (`framework/e2e.py`, five `seq_*` types, EURUSD and USDJPY) on SYNTHETIC bars.
- No market data is in the repo. These runs find bugs. They say nothing about edge or profit.

## Findings

| # | Severity | Finding | Evidence | Status |
|---|---|---|---|---|
| A1 | Critical | Ladder "breakeven" stop used `round_trip_cost_pct = 0.20` (percent of price): about 22 pips on EURUSD, 30 on USDJPY. The stop could sit above the market and force an exit. | Replay trace: R 11.5 pips, high +19.4, stop set to +22.0 | Fixed in phase 1 (config) |
| A2 | High | A corrupt `framework_groups.json` loaded as empty. Open groups lost their exit management and the file was then overwritten. | Repro: bad file loads as `{}` | Fixed in phase 1 |
| A3 | High | Ladder orders ignore `max_lots` from `framework.json`. | 3.6 lots accepted with `max_lots` 0.5 | Open, phase 2 |
| A4 | High | `per_symbol_cap_pct` and `max_open_lots_per_instrument` are validated but never enforced. | Only `framework/personal.py` reads them | Open, phase 2 |
| A5 | High | Journal `r` is money divided by price distance. It differs 100x between EURUSD and USDJPY and feeds `optimize/selection.py`. | A -1R loss records -20000 and -200 | Open, phase 2 |
| A6 | Medium | Planned open risk stops at the HTF low; the broker stop sits beyond it. Portfolio and prop exposure are understated. | 20.0 pips counted, 25.5 at the broker | Open, phase 2 |
| A7 | Medium | Personal buffer room is computed once per cycle, so several orders in one cycle can each use all of it. | Code reading (`build_bot`), not reproduced | Open, phase 2 |
| A8 | Medium | Replay is optimistic: no gap slippage on stops, stop triggers ignore spread. | Stop filled at 1.0980 when the bar opened at 1.0900 | Open, phase 3 |
| A9 | Medium | Replay converts only USD and JPY quote currencies, so USDCAD and USDCHF cannot be validated. | `SimBroker.rate` | Open, phase 3 |
| A10 | Low | Group `BROKER_CLOSE` events record the entry price as the exit price; other group exits record the bar close, not the fill. | Code reading (`live/groups.py`) | Open, phase 3 |
| A11 | Low | Pip size is 0.0001 for XAUUSD, so cost-in-pips settings are wrong for gold. | `framework/symbol.py` | Open, phase 2 |
| A12 | Low | Replay is slow: about 57 % of a profiled run is under `patterns._arrays`. | cProfile at `77e1aeb`, 1200 bars. Commits `dd9b60a` and `2164a90` since changed this code | Re-measure, phase 3 |
| A13 | High | Replay cannot generate M1 bars, which the current config needs. Present on `2164a90` before this change. | 5 tests in `test_seq_validation.py` fail | Open, next |
| A14 | High | The five `seq_*` entries are `enabled: true` (commit `40fd738`) and the test that expects them disabled fails. No real-data validation is recorded. The top-level `enabled` is still `false`. | `test_all_five_are_disabled_in_the_framework_config` | Owner decision |
| A15 | Low | Four `config/*.bak` files are committed. | `git ls-files '*.bak'` | Open |

## Phases

1. **Exit and state safety** (this change): A1, A2.
1b. **Dashboard safety (next, ahead of phase 2)**: D2 first, then D1, D3 to D6. A13 alongside.
2. **Risk limits and measurement**: A3, A4, A5, A6, A7, A11. Each with a test that fails first.
3. **Replay realism and speed**: A8, A9, A10, A12.
4. **Evidence on real data**: export MT5 history, run `algolab validate` with costs, out of sample, then demo forward test.
5. **Conviction sizing**: tiers that can only scale within the hard limits of phase 2. Off until phase 4 shows a positive out-of-sample expectancy.
6. **Discipline dashboard**: EV, profit factor, win rate, R multiple, risk use. Needs A5 first.

Phases 5 and 6 are not started.

## Phase 1 settings

`protect.round_trip_cost_pips = 2.5` comes from `config/backtest.json` costs (1.2 pip spread plus $3.50 per lot per side,
about 1.9 to 2.3 pips) with a small margin. It is a cost estimate, not an optimised value. Check it against the broker.

## Phase 1 results

Tests: 1634 passed, 2 skipped. All e2e invariants passed in the replays below.

| Synthetic replay | Before | After |
|---|---|---|
| Seed 11, 2000 bars | 2 trades, 2 wins, net +7.25, exits SL 2 | 3 trades, 2 wins, net +2.53, exits TRAIL 2, broker stop 1 |
| Seed 7, 1200 bars | 3 trades, 0 wins, net -12.16 | unchanged (breakeven never armed in the traced group) |

The fix makes exits follow the stated rule. These samples are far too small and synthetic to show better or worse
profit. The broker stop in seed 11 was recorded as `BROKER_CLOSE`, which matches A10.
A 4000-bar replay did not finish within 290 seconds (A12).

## Re-check on the current head (`2164a90`)

Seven commits arrived during the audit (M1 timeframes, `max_spread_atr` 0.25 to 1.0). The seed 7 and 11 results above
are for the older M5 config. A3, A5, A6, A8 and the A1 and A2 fixes were re-run on the new head.

- Tests: untouched head 1653 passed, 6 failed. With phase 1: 1656 passed, the same 6 failed, 2 skipped.
- Replay of the current M1 config on generated random-walk CSVs (6000 M1 bars): 31 trades, 9 wins, net -23.92,
  all invariants passed. Estimated spread plus commission is about 24.5, so gross is near zero, as expected on noise.

## Dashboard simulated audit

### Method

Run on 2026-12-09 against local commit `c9e8fa8` (head `2164a90` plus phase 1), in a throwaway copy of the repo.
The real FastAPI server ran with seeded state files. Pages were rendered in headless Chromium at 390 px and 1366 px.
MT5 sign-in was faked in the browser. Start was never pressed. No dashboard code was changed.

### Findings (all open)

| # | Severity | Finding | Evidence |
|---|---|---|---|
| D1 | Critical | The home page is a random-number demo. Trades, P&L and stats are generated in the browser. "Validation PASSED, 2d old" and "DRY_RUN = true" are fixed text. Limits are fixed at 2 % and 6 % (`ops.json` has 3 % and 15 %). The "SIMULATED FEED" tag is hidden after MT5 sign-in. | Seeded equity 9,900; page showed 100,000. Tag hidden after faked sign-in. `templates/live.html` |
| D2 | Critical | Stop turns automation off, so no cycle runs and open positions are no longer managed: trailing and close-based stops, prop flatten, weekend close. Only the broker stop remains. In the Start loop, an automatic drawdown kill also ends the loop. | After Stop: 0 scheduled and 0 loop cycles. After a kill inside the loop: it ended after 1 cycle. `ops/automation.py`, `live/pipeline.py` |
| D3 | High | Monitor risk panel ignores the deposit baseline the kill switch uses. | Withdraw 2,000: bot ok, panel 20 % breach. Deposit 5,000 after an 800 loss: bot paused on daily loss, panel 0 % ok |
| D4 | High | A corrupt `risk.json` shows 0 % used and "ok" instead of unknown. | Equity 7,000 with a bad file |
| D5 | High | Status reports `can_trade: true` with the framework and automation both off. | Validation seeded as passed: no halts listed |
| D6 | High | On a phone, Start, Stop and Reset are off screen. | 390 px wide: Stop starts at x = 447; page overflows sideways by 370 px |
| D7 | Medium | The Trades panel shows the wrong R from A5. | A -1R loss shows -20000 |
| D8 | Medium | The home page leads with today's P&L. The design goal is consistency, EV, profit factor and risk use first. | Screenshot at 390 px |

### Checks that passed

- API answers 503 before an owner exists and 401 without sign-in, including Stop.
- 21 read endpoints returned 200 on empty state.
- Start, kill reset and validate return 403 while writes are off.
- Planted HTML showed as plain text in the Monitor tabs checked (Status, Positions, Signals, Trades, Alerts) and did not run.
- The demo's own "drawdown kill" stays in the browser and does not touch the real kill switch.

### Not tested

The Dash page (`app.py`), saving settings with writes on, Start (it launches processes), 2FA, login lockout
(unit tests exist) and a real MT5 connection.

### Proposed fixes

- D2: separate "stop new entries" (kill switch) from "stop managing". Stop should keep cycles running while any position is open.
- D1: feed the home page from the API; show "no data" when there is none. Never hide the tag while any value is simulated.
- D3 and D4: reuse `ops/risk.py` figures and show "unknown" when state cannot be read.

Until D2 is fixed, do not press Stop with positions open unless you will manage or close them in MT5.
Until D1 is fixed, read balances and trades in MT5, not on the home page.
