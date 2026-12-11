

# Agent implementation plan: forex on AlgoLab

**Revision:** 1 (2026-12-05)
**For:** the implementation agent working in the AlgoLab repo
**Owner:** approves every phase marked OWNER GATE
**Source specification:** rev 10 of the forex plan (the owner's rules and the risk numbers in this document are final unless marked OPEN)

---

## 0. Read first

1. Read `agent.md` in full. Its rules apply to every change.
2. Read `README.md`, `config/framework.json`, `config/prop.json` (if present), and `config/risk.json` (if present).
3. Read `src/algolab/live/sizing.py`, `live/adapter.py`, `live/pipeline.py`, `framework/bot.py`, `framework/prop.py`, `framework/timeframe.py`, `framework/strategies/` and `backtest/validate.py`. Note every public function you will change.
4. Do not guess file contents. If a file is missing or differs from this plan, stop and report it (section 9).

## 1. Non-negotiable rules

From `agent.md` (restated so they cannot be missed):

- Agents never place orders. Orders go only through `live/pipeline.py` and `live/adapter.py`, and only when `DRY_RUN=false`.
- `DRY_RUN` stays `true`. Do not change it in code, config or tests.
- New strategies stay `"enabled": false` until `algolab validate` passes and the owner enables them by hand.
- Signals use closed bars only. Use `closed()` or `iloc[-2]`. Never read the forming bar.
- Signal functions are pure. No orders, no network, no file writes inside `signal()` or `signal_frames()`.
- Numbers belong in `config/*.json`, not in code.
- Fail closed. Unknown position, unknown margin, missing ATR, missing spec, stale data, or missing secret all block the trade.
- Never delete files. Move retired code to `retired/` (section 3).
- Never commit `.env`, the key file, decrypted secrets, or real account numbers.
- Never log secrets or put them in audit rows or error messages.

## 2. Owner decisions (fixed, do not change)

| Topic | Decision |
|---|---|
| Market | Forex on MT5, demo account only |
| Strategies | Five `seq_*` sequence strategies (section 6.1) |
| Ladder | Ported from Algo-Pro (section 6.5) |
| Exit model | AlgoLab's existing `target_rr`, `breakeven_rr`, `atr_trail_enabled`, `atr_multiplier`, `disaster_stop_atr`. The averaged N = 2.1 target is dropped. |
| Secrets | Fernet-encrypted values in `.env` as `ENC:<token>`. Key file outside the repo, path from `ALGOLAB_KEY_FILE`. |
| Risk limits | In the repo: `config/prop.json` and `config/risk.json` |
| Dashboard | Writes allowed only when `DASH_ALLOW_WRITES=true`. Every write audited. |
| Cycle | Runs every LTF bar length (1 min for 1m LTF, 5 min for 5m LTF) |
| Warm-up | New strategies count toward the existing `entry_gate` warm-up (30 entries) |
| Timeframes | `1m`, `5m`, `15m`, `1h`, `4h` only |

## 3. Phase 1: remove the existing strategies

Purpose: leave one clean framework with no active strategies, so the new ones start from a known state.

**Steps**

1. Create `retired/strategies/` at the repo root.
2. Move these strategy modules into it, using `git mv` (not delete):
   - Scalp (`ScalpTrader`)
   - `engulfing_ocl` and `engulfing_ocl_inv`
   - `ocl`, `ocl_inv`, `ocl_sell_fail_top`, `ocl_sell_fail_top_inv`, `ocl_sell_fail_bottom`, `ocl_sell_fail_bottom_inv`
   - Legacy `engulfing` (`EngulfingHmStrategy`) and its alias
   - Any `ocl_inverse.py` wrapper that only serves the moved classes
3. Move their tests into `retired/tests/`. Do not delete them.
4. In `config/framework.json`:
   - Set `"strategies": []`.
   - Keep the top-level settings: `enabled: false`, `timeframe`, `max_open`, `risk_per_trade`, `max_lots`, `magic`, `deviation_points`, `max_spread_atr`, `entry_gate`, `max_margin_use`.
   - Keep `enabled: false` at the top level.
5. **Keep** these, because other code uses them:
   - `framework/strategies/indicators/hm.py` (the one Hilega-Milega and ATR home)
   - The base classes `Strategy` and `MultiTimeframeStrategy`, and the strategy loader
   - `framework/scanner.py` and `signals/` shim, unless an import breaks. If it breaks, move the broken file to `retired/` and report it.
   - `backtest/engine.py`, `backtest/validate.py`, `framework/e2e.py`, `framework/replay.py`, `framework/bot.py`, `framework/prop.py`, `ops/*`, `dashboard/app.py`
6. Update every reference to a removed type in:
   - `README.md` (strategy list and `algolab validate` text)
   - `agent.md` (current strategies table and engulfing rules; keep the indicator rule)
   - `dashboard/app.py` (strategy names in the UI)
   - `framework/doctor` checks, if any
7. Add a decision note: `docs/decisions/YYYY-MM-DD_remove_legacy_strategies.md`. List every moved file and the reason.

**Tests**

- `PYTHONPATH=src python -m pytest -q` passes. The count will drop by the number of moved tests. Record the before and after counts.
- `algolab doctor` runs. It may warn "no strategies enabled". That is expected.
- `algolab validate` with no strategies must **fail closed** with a clear message, not pass.
- Add a test: with `strategies: []`, the bot does not place any order.

**Commit:** `Retire legacy strategies (moved to retired/)`. Update `agent.md` in the same commit.

**Exit check:** no active strategy, no live path reachable, shared indicators still import, suite green.

## 4. Phase 2: config

**Create `config/risk.json`**

```json
{
  "per_cycle_loss_ceiling_pct": 0.5,
  "per_order_max_loss_pct": 0.4,
  "portfolio_cap_pct": 8.0,
  "per_symbol_cap_pct": 2.5,
  "aggressive_share_pct": 60,
  "aggressive_share_min_pct": 50,
  "aggressive_share_max_pct": 80,
  "internal_buffer_pct": 8.0,
  "sizing_stop_atr_mult": 1.0,
  "sizing_stop_buffer_pct": 0.05,
  "spread_window_bars": 100,
  "spread_limit_mult": 1.5,
  "peg_tick_size_ticks": 1,
  "peg_bid_fraction": 0.5,
  "peg_max_attempts": 3,
  "peg_wait_seconds": 5,
  "target_rr": "OPEN - take from strategy params",
  "max_open_lots_per_instrument": "calculated"
}
```

Rules:
- Validate ranges at load. `aggressive_share_pct` outside 50–80 is refused, not clamped.
- Fields marked OPEN or null block live use. Demo may run with them set.

**Create `config/prop.json`**

```json
{
  "firm": "FundingPips",
  "phase": "funded",
  "account_size_usd": 10000,
  "max_daily_loss_pct": 5.0,
  "daily_reset_ist": "03:00",
  "drawdown_type": null,
  "max_drawdown_pct": null,
  "drawdown_basis": null,
  "profit_target_pct": 10.0,
  "min_trading_days": 3,
  "consistency_limit_pct": 30.0,
  "weekend_hold_allowed": false,
  "automation_allowed": true,
  "allowed_instruments": null,
  "max_lots_total": null,
  "max_positions": null,
  "news": {
    "scraper_enabled": false,
    "fetch_time_ist": "03:00",
    "stale_after_hours": 24,
    "request_gap_seconds": 5
  }
}
```

Rules:

- `drawdown_type` accepts only `"static"` or `"trailing"`. Null blocks the drawdown check (fail closed).
- `profit_target_pct` and `min_trading_days` are inactive while `phase` is `funded`. Keep them stored.
- `allowed_instruments` null blocks live. XAUUSD must be on it when set.

**Fingerprint:** add `risk.json`, `prop.json`, and the new `framework.json` entries to the `validate` fingerprint. A changed value must make the validation report stale.

**Tests**
- Range checks (aggressive share 49 and 81 refused).
- Null drawdown type blocks the drawdown check.
- A change to either file makes the validation stale.

**Commit:** `Add risk.json and prop.json with validation`.

## 5. Phase 3: encrypted secrets

**Create `src/algolab/ops/secrets.py`**

- Key file path from `ALGOLAB_KEY_FILE`. Refuse to start if the variable is missing or the file is inside the repo (check with `Path.resolve()`).
- Fernet key. Refuse to load a key file with permissions wider than owner-only (on Windows, report a warning; on Linux, refuse).
- Functions: `encrypt(value) -> "ENC:..."`, `decrypt(token) -> str`, `mask(value) -> "****xxxx"`.
- Write `.env` atomically: temp file, then `os.replace`. Keep line endings. Replace duplicate keys. Hold a lock. (Mirror Algo-Pro's `core/env_write.py` behaviour. Do not import it.)

**Secrets handled:** `MT5_PASSWORD`, `FF_LOGIN`, `FF_PASSWORD`, `DEPTH_FEED_KEY`. Non-secret keys (`MT5_SERVER`, `MT5_LOGIN`, `MT5_ACCOUNT_TYPE`, `DEPTH_FEED_NAME`) stay plain.

**Add dependency** `cryptography` to `requirements-live.txt` only.

**Tests**
- Round-trip encrypt/decrypt.
- Wrong key: refused with a clear error, no traceback containing the value.
- Key file inside the repo: refused.
- Secret never appears in logs, audit rows, or exception text (use a sentinel value and assert it is absent).
- Atomic write survives a simulated crash between temp write and replace.

**Commit:** `Add encrypted secrets store`.

## 6. Phase 4 onward: the build

Each phase: write the failing test first, implement, pass, run the full suite, commit.

### 6.1 Pattern rules (`framework/strategies/seq/patterns.py`)

Port from Algo-Pro's https://github.com/Ravindhu/Algo-Pro  `owner_patterns.py` (locate it first; if absent, stop and report). Rules:

- **Egpattern:** candle 1 red, body over 50 %. Candle 2 green, body over 50 %. Candle 2 closes above candle 1's high. Confirmed on candle 2's close.
- **OCL (RRG):** C1 red, C2 red, C3 green.
  - 3-candle break: C3 closes above C2 open. Key = C2 open.
  - 4-candle break: C3 does not break, C4 closes above C2 open. Key = C3 close.
  - 5-candle break (LTF only): C3 and C4 do not break, C5 closes above C2 open. Key = C4 close.
  - First break wins.
- **Body rule for fail patterns:** every candle has a body over 50 %.
- **Confirm candle:** the first close above the pattern's highest high must be a green candle with a body over 50 %. A different first close voids the pattern. Until confirm, the pattern is pending and its level cannot be touched.
- **HTF swing:** any candle of a break pattern; level = that candle's low (3-candle: lowest low C1–C3; 4-candle: lowest low C1–C4). The sweep counts only after the break candle closes.
- **Freshness:** a trigger counts only on the newest closed LTF bar.

Tests: one fixture per rule, including the void case and the pending case.

### 6.2 Entry candidates on the LTF

- OCL (3, 4 or 5-candle break).
- Engulfing LTF: red then green, both bodies over 50 %, green closes above the red high. Key = open of the red candle.
- Sell-fail top LTF: OCL with C1–C3 bodies over 50 %, confirm rule applies.
- **First touch wins.** The first candidate whose key is touched becomes the entry. Other untouched candidates are cancelled.

### 6.3 The five strategies (`framework/strategies/seq/`)

| `type` | MTF setup | Aggressive level | Conservative level |
|---|---|---|---|
| `seq_engulfing` | egpattern | open of candle 1 | lowest body bottom of the two candles |
| `seq_engulfing_fail` | egpattern (sell-fail) | highest body top of the two candles | lowest body bottom of the two candles |
| `seq_ocl` | OCL | OCL key level | LTF OCL conservative level |
| `seq_ocl_sell_fail_top` | OCL | highest body top of the OCL pattern | open of the candle before the trigger |
| `seq_ocl_sell_fail_bottom` | OCL | lowest body bottom of the OCL pattern (no HTF sweep) | none |

- Sequence: MTF setup confirmed → later MTF bar touches the level → HTF swing swept (skipped for `seq_ocl_sell_fail_bottom`) → LTF candidate forms → LTF touch of its key = trigger.
- Each strategy is a `MultiTimeframeStrategy`: `signal_frames()`, `state()`, `restore()`, `on_entry()`, `on_exit()`.
- Each has `"enabled": false` in `framework.json`.
- Lowest body means body bottom (min of open and close), not the low.

Tests per strategy: a fixture that triggers, a fixture that does not trigger for each failure reason, and a test that `signal()` does no I/O (patch `open` and the network and assert they are not called).

### 6.4 Sizing (`live/sizing.py` extension)

Extend the existing module. Do not create a second sizer.

```
risk_account  = equity x risk_fraction                      (USD)
stop_distance = sizing_stop (price)
pip_value_lot = pip_size x contract_size x quote_to_account_rate
units         = floor(risk_account / (stop_distance x quote_to_account_rate))
lots          = floor(units / contract_size / lot_step) x lot_step
```

- `sizing_stop = max(1 x ATR(14) on the touch bar, (entry - HTF_L) + 0.05 % x entry)`. No ATR on the bar: no order.
- Round down. Below `min_lot`: refuse with `below_min_lot`.
- Pip size, contract size, `min_lot`, `lot_step`, `tick_size`, quote currency come from the MT5 spec.
- Replay and bot call the same function.

**Acceptance:** a hand-calculated XAUUSD case and a EURUSD case, with values written in the test, match the function output.

### 6.5 Ladder (port from Algo-Pro)

Locate Algo-Pro's `risk_ladder.py` and `risk_tree.py` (or equivalent). Port into `framework/strategies/ladder/`. Record the source commit hash in the module docstring and in the decision note.

Numbers to match (test against these):
- Symbol allocation: `min(2.5 %, 8 % / n)`. Table: 1–3 instruments 2.5 %; 4 → 2.0 %; 5 → 1.6 %; 6 → 1.33 %; 7 → 1.14 %; 8 → 1.0 %; 9 → 0.89 %.
- Nominal slot budgets at allocation A: HTF OCL 0.20 × A; LTF OCL 0.04 × A. A conservative draw can be smaller than its nominal slot (the pool's last draw takes the remainder).
- At A = 2.5 %: HTF 0.50 %, LTF 0.10 %. Leaves: aggressive touch 0.06 % and conservative touch 0.04 % (LTF OCL splits 60/40).
- Structure (budget pool, owner decisions 2026-12-11), applied per level (MTF over its HTF OCLs; HTF over its LTF OCLs):
  - Aggressive phase: the first 3 OCLs at the level each take an aggressive slot = parent × share / 3.
  - Touch: a conservative touch at the level ends the aggressive phase. It is accepted after the level's first OCL, before or after 3 aggressive OCLs. Without a touch the level waits (no timer).
  - After a touch, the conservative pool = parent − aggressive drawn (= parent × (1 − share) plus the unused aggressive budget). Each OCL draws parent × (1 − share) / 2 from the pool, capped at what is left. Draws stop when the pool is empty.
  - Forfeit: an HTF OCL's unused budget is forfeited at HTF invalidation. The MTF level's unused budget is forfeited at the end of the MTF cycle. Nothing passes to the next level.
  - A second touch at the same level does nothing. Pass-down is within a level only.
- Carry (order level): unfilled lots carry to the next accepted order in the same MTF cycle (`ladder/book.py`). The conviction entry is not in the tree (see the 2026-12-05 decision note). A refused carry stays in the pool. Budget pass-down (above) is separate from lot carry.
- Ceiling: 0.5 % of equity planned loss at HTF stop per HTF cycle.
- Effective order cap: `min(per-order max loss (0.4 %), remaining internal buffer room)`.

Tests: pool total equals the parent when a touch happens (shares 0.50, 0.60, 0.80); the pass-down case studies; forfeit at HTF invalidation and MTF cycle end; no budget created; carry across two HTF OCLs; ceiling never exceeded; refused carry kept; numbers above.

### 6.6 Group and exit (`framework/bot.py` extension)

- One position group per MTF cycle. Child orders are added to the group. Average entry is the quantity-weighted mean of filled children.
- Stop: HTF L, shared by the group. Conservative touches do not move it.
- Target, breakeven, trail: AlgoLab's existing parameters (`target_rr`, `breakeven_rr`, `atr_trail_enabled`, `atr_multiplier`, `disaster_stop_atr`), applied to the group average.
- Stop-out closes the whole group, and unfilled children are cancelled.

Tests: stop-out closes all; trail moves only after breakeven; breakeven at `breakeven_rr`; target closes the group; no exit rule means no position (fail closed).

### 6.7 Funded-account checks (`framework/prop.py` extension)

Checks in order. Each refusal is audited with its rule name:

1. Fields present (`prop.json`). Missing or null required field: `prop_incomplete`. Trading off.
2. Automation allowed is `true`.
3. Instrument in `allowed_instruments` (when set).
4. Session open per MT5 spec. Weekend: no new entries.
5. Daily room: 5 % of equity minus losses since the last 03:00 IST reset. Reset converted to server time.
6. Worst case: order loss at stop plus open positions at their stops must fit inside daily room × 8 % buffer.
7. Per-order cap: min(0.4 % equity, buffer room).
8. Consistency: refuse if one day's profit would exceed 30 % of total profit.
9. Drawdown: refuse if `drawdown_type` is null (`drawdown_not_set`). Otherwise apply the static or trailing rule.
10. News blackout: manual list, then scraper result if enabled.
11. Max lots and max positions, when set.

Tests: one refusal per rule; reset at 03:00 IST across DST (use a fixed clock); floating equity used; null drawdown refuses.

### 6.8 News

- Manual blackout list in `config/prop.json` (`news.blackout`), empty allowed, shows the alert `News rule inactive: no blackout events` in the dashboard and the audit log once per day.
- Forex Factory scraper: `ops/news_scraper.py`. Off unless `scraper_enabled` is true. Fetch once a day at `fetch_time_ist`. 5-second minimum gap. Login only when the stored session is expired or rejected. Data older than 24 hours is a failure. On failure, use the manual list and alert.
- The scraper is called from the ops path only, never from `signal()`.
- Tests: stale data treated as failure; gap enforced; failure falls back and alerts; no entry is placed or skipped by the scraper alone.

### 6.9 MT5 adapter (`live/adapter.py` extension)

Add, on the demo account only:
- Symbol spec read: point, digits, contract size, volume min and step, tick size, currency profit, trade sessions.
- Quotes: bid, ask, last, spread.
- Depth: best-level volume (feed from `.env`). Missing depth returns `None`, not zero.
- Bars: closed bars, converted to UTC.
- Orders: LIMIT, MARKET, cancel, status, positions, fills.
- Order states: mapped from MT5 (placed, partial, filled, canceled). The mapping is confirmed on the demo account in this phase, and the test uses recorded responses.

Tests use recorded fixtures, not a live connection. A separate, owner-run demo smoke test is marked `@pytest.mark.demo` and skipped by default.

### 6.10 Entry execution (bounded peg)

- BUY: `best_bid + 1 tick`. If that reaches the ask, stay at the bid. Never above `last close + spread limit`.
- SELL: `best_ask - 1 tick`. Mirror rule. Never below `last close - spread limit`.
- Child takes at most 50 % of volume at the best price on its side.
- At most 3 LIMIT placements per child. Reprice only after a clean cancel. A partial fill or failed cancel stops at once.
- Wait 5 seconds before the status check.
- Unfilled after all attempts: parent stays open for the next cycle.
- Missing depth: child at planned size, logged `depth_missing`.
- Exits: MARKET.

Tests: placement, reprice after clean cancel, partial fill stops, attempt bound, mirror SELL, depth missing, entry cap refusal.

### 6.11 Cycle and scheduling

- Bot refuses to start if interval and LTF length differ (`interval_ltf_mismatch`).
- Scheduler: Windows Task Scheduler (PC) and systemd timer (VPS) run the framework cycle at the LTF length.
- Existing cycle lock stays. An overlapping run is skipped and logged.
- Restart: traded signal keys persist, so a restart cannot trade the same bar twice (test it).

### 6.12 Entry gate and warm-up

- New `seq_*` strategies use the existing `entry_gate` (30 entries warm-up).
- Test: the gate blocks after warm-up when the lower bound is below `min_lower_bound`.

### 6.13 Dashboard writes

- Writes only when `DASH_ALLOW_WRITES=true`.
- Settings tabs: Account profile (`prop.json`), MT5 (encrypted fields), Forex Factory (encrypted fields, scraper toggle, fetch time).
- Trade setup header: timeframes, aggressive share, per-order max loss, internal buffer, depth feed, news list, pair list (read-only), spread and slippage limits (read-only).
- Every save writes an audit row: field, old value (masked if secret), new value (masked if secret), time.
- Any trading setting change makes the last `validate` stale.
- Secrets are masked after save (last 4 characters).

Tests: writes refused when the flag is off; audit row written; stale validation after change; secret not returned in full by any API.

### 6.14 Validation and demo

- `algolab validate` must pass for every enabled `seq_*` strategy, using M1 history for 1m LTF.
- Discovery (`algolab promote`) is not used for group strategies, because discovery does not model the group exit.
- Enable one strategy at a time, by hand, after its validation passes.
- Demo: `DRY_RUN=true` first, then `DRY_RUN=false` only with the owner's written go-ahead, on the MT5 demo account.

## 7. Test and commit rules

- Run `PYTHONPATH=src python -m pytest -q` after every phase. Record the count.
- Never skip or delete a failing test to pass a phase. Fix it or stop.
- One concern per commit. Commit message names the phase.
- Update `README.md`, `agent.md` (strategy table and rules), and add a decision note for any change to flow order or 