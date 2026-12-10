# Plan: multi-account trading with terminal slots

**Revision:** 5
**Status:** Approved by owner. Phase A may start once this revision is committed.
**Extends:** `docs/AGENT_IMPLEMENTATION_PLAN_FOREX.md` (rev 1). Where the two differ, this document wins for account handling. Section 2 of rev 1 ("demo account only") is amended by section 8 below.

## Changelog: rev 4 to rev 5

1. Section 12 (Phase A), last refusal bullet reworded from "`terminal_id` that does not match the account's slot type" to "`terminal_id` that does not match `schedule.mode` (continuous requires `dedicated-*`; scheduled requires `shared`)".
2. No other content changed.

## Changelog: rev 3 to rev 4 (for reference)

1. Owner sign-off recorded for rev 3 decisions 6, 7 and 8 (section 9). Status changed from pending to approved.

## Changelog: rev 2 to rev 3 (for reference)

1. **Explicit `terminal_id` and `magic_number` in config** (sections 3, 5.1, 12).
2. **Window transition gap** (sections 5.2, 9, 12). At least 2 minutes between consecutive windows on the shared terminal.
3. **Pre-installed binaries and lightweight cloning** (sections 3, 11.2, 13).
4. **Account retirement workflow** (sections 1, 11, 12).
5. **Expanded checklist and tests** (section 12).

---

## 0. Read first

1. Read `agent.md` in full. Its rules apply to every change.
2. Read `CLAUDE.md`, `doc/agent/live.md`, `doc/agent/ops.md`, `doc/agent/framework.md`.
3. Do not guess file contents. If a file differs from this plan, stop and report it.

## 1. Non-negotiable rules

- Agents never place orders. Orders go only through `live/pipeline.py` and `live/adapter.py`.
- `DRY_RUN=true` is the master switch. No account, slot or schedule can override it.
- Framework stays `"enabled": false` until validation passes and the owner enables it by hand.
- Fail closed. Wrong login, unknown server, unknown terminal, duplicate magic, missing window, or stale data blocks the trade.
- Never delete repository files. Retired code moves to `retired/`.
- **Narrow exception for runtime data:** a retired account's terminal cache may be purged, under section 11.3 only. This applies to generated terminal data inside a cloned terminal folder. It never applies to the shared Wine base, to repo files, to config, or to audit history.
- Never commit `.env`, key files, decrypted secrets or real account numbers.

## 2. Account types

| Type | Prop rules | Money | Allowed modes |
|---|---|---|---|
| `demo` | Off, or on for practice | Simulated | `continuous` only |
| `challenge` | Yes, phased, with targets | Simulated by the firm | `continuous` only |
| `funded` | Yes, phased (funded phase has no target) | Real | `continuous` only (v1 and later) |
| `personal` | No. Risk budget only | Real or demo | `continuous` or `scheduled` |

- `scheduled` is allowed only for `personal` accounts. Any other type set to `scheduled` is refused at config load.
- `funded` accounts must be `continuous` once enabled. Scheduled funded accounts are disallowed in v1.
- Live use of `personal` and `funded` accounts is gated by section 8 (Phase E must pass first).

## 3. Terminal slots and identifiers

One MT5 terminal can be logged into one account at a time. The design uses slots, and every slot has an explicit identifier.

- **Dedicated slot:** one MT5 terminal per continuous account. Its `terminal_id` is unique, for example `"dedicated-1"`. Used by `demo`, `challenge`, `funded`, and continuous `personal` accounts.
- **Shared slot:** one MT5 terminal for scheduled personal accounts. Its `terminal_id` is always `"shared"`.

Identifier rules:
- Each account config has a `terminal_id`. Two accounts may not share a dedicated `terminal_id`.
- The registry maps each `terminal_id` to one exact MT5 directory (for example `terminals/dedicated-1/`). Nothing is inferred from the account name.
- Each account config has a `magic_number`, unique across all accounts. Orders, positions and orphan checks use it, so accounts never collide.
- Changing a `magic_number` on an account that has open positions is refused.

Per-terminal health file: `state/slots/<terminal_id>.json`. It records the assigned account id, the terminal PID, status (`stopped`, `starting`, `running`, `logged_out`, `flatten_failed`), login verified (yes or no, last check time), last cycle time, and RAM and disk use. The shared terminal also has `state/slots/shared.json`, which records the current holder account and window.

Installation vs provisioning:
- **Installation** happens once per environment (`install_server.sh`, `install_windows.ps1`, or `.devcontainer/post-create.sh`). It installs MT5 and the base Wine system if needed.
- **Provisioning** happens when an account is added. It clones the portable MT5 folder for that terminal. It never re-downloads MT5.

## 4. Continuous accounts

- Cycle runs every LTF bar on the dedicated terminal. No shifting.
- Login verification runs before every order, close and position read. Mismatch refuses the action and sends an alert.
- Prop state is observed every cycle.
- An unassigned terminal stays stopped and uses 0 MB RAM.

## 5. Scheduled accounts (personal only)

### 5.1 Config

```json
{
  "id": "personal-1",
  "type": "personal",
  "terminal_id": "shared",
  "magic_number": 710002,
  "schedule": {
    "mode": "scheduled",
    "timezone": "Asia/Kolkata",
    "windows": [
      { "start": "09:00", "end": "12:30" },
      { "start": "18:00", "end": "21:00" }
    ],
    "window_end_action": "flatten",
    "no_new_entries_minutes_before_end": 15,
    "close_retry_attempts": 3,
    "close_retry_wait_seconds": 10
  }
}
```

A dedicated continuous account uses the same fields with its own `terminal_id` (for example `"dedicated-1"`) and a `schedule` of `{"mode": "continuous"}`.

- `timezone` is fixed to `Asia/Kolkata` in v1 (IST, no DST).
- `window_end_action` accepts only `"flatten"`. Any other value is refused.
- `no_new_entries_minutes_before_end` defaults to 15. It must be 0 or more, and less than the window length.

### 5.2 Window rules

- Windows are in IST and in order.
- **Transition gap:** consecutive windows on the same shared terminal, across all accounts, must leave at least **2 minutes** between one window's `end` and the next window's `start`. The gap gives logout, state flush and the next account's login time to finish. Overlap or a gap under 2 minutes is refused at config load.
- A window must be long enough for at least one full cycle, plus login and logout.
- Window opens: log in to the shared terminal, verify the login, read equity, then run cycles.
- No new entries in the last `no_new_entries_minutes_before_end` minutes of a window.
- Window end: flatten. Cancel every resting order with the account's magic. Close every tracked and orphan position with the account's magic. Then log out.

### 5.3 Retry at window end

If a close or cancel fails at window end:
1. Retry up to `close_retry_attempts` times, waiting `close_retry_wait_seconds` between tries.
2. Each attempt is audited.
3. If it still fails, the position stays open, a CRITICAL alert is sent, and the account is marked `flatten_failed` in `state/slots/shared.json`. The shared terminal is not released to the next account until the owner acknowledges, or the position is confirmed closed.
4. Remainders and pending children are kept so the next window resumes the close first. No new entries are allowed while `flatten_failed` is set.

### 5.4 Emergency flatten outside a window

A scheduled account may be switched in outside its window only to close a position or order that should not be open: prop FAILED, weekend close, or orphan. It never opens a new entry outside its window. The emergency switch is audited, and the 2-minute gap rule still applies to the next window.

### 5.5 Prop checks on personal accounts

Scheduled accounts are personal, so prop rules are off. Risk budget rules still apply.

## 6. Continuous funded and challenge accounts

- Full prop rules from `prop.py`, per account, with phases (section 7).
- Equity observed each cycle.
- Scheduled mode is refused by config.

## 7. Phases per account (prop types)

All phases use the same form. Phase 1, phase 2 and phase 3 are each configured separately.

Fields per phase: `profit_target_pct` (empty for the funded phase), `max_daily_loss_pct`, `max_loss_pct`, `max_loss_type` (`static` or `trailing`), `max_loss_basis` (`equity` or `balance`), `min_trading_days`, `min_profit_per_qualifying_day_pct`, `consistency_limit_pct`, `time_limit_days`, `daily_reset_time`, `weekend_hold_allowed`, `news_rule`, `allowed_instruments`, `max_lots_total`, `max_positions`, `automation_allowed`.

Required fields have no defaults. Missing values block entries (`prop_incomplete`).

Phases advance automatically when the target is met and minimum days are satisfied. Each transition is logged and alerted.

## 8. Live use of personal and funded accounts

- Section 2 of rev 1 ("demo account only") is amended: personal and funded live accounts are supported in the architecture.
- Live trading on any personal or funded account stays off until **all** of these hold:
  1. Phase E (section 12) has passed on demo.
  2. The owner has given written go-ahead for that specific account.
  3. The account's Start checklist passes.
  4. `DRY_RUN=false` is set by the owner, not by code or tests.
- The architecture changes in this plan do not switch any account to live on their own.

## 9. Owner decisions (recorded)

| # | Topic | Decision |
|---|---|---|
| 1 | Terminals | Approved: one dedicated terminal per continuous account, one shared terminal for scheduled accounts |
| 2 | Timezone | IST, `Asia/Kolkata` |
| 3 | Window end | `flatten` only in v1. Buffer `no_new_entries_minutes_before_end` (default 15). Retry on close failure (section 5.3) |
| 4 | Scheduled funded | Disallowed in v1. Scheduled mode only for personal accounts |
| 5 | Live accounts | Personal and funded live added to the architecture, gated by Phase E (section 8) |
| 6 | Window gap | **Approved (rev 3, signed off in rev 4):** at least 2 minutes between consecutive windows on the shared terminal |
| 7 | Identifiers | **Approved (rev 3, signed off in rev 4):** explicit `terminal_id` and unique `magic_number` per account |
| 8 | Retirement | **Approved (rev 3, signed off in rev 4):** flat-check, archive to `retired/accounts/<id>/`, and cache purge per section 11.3 |

## 10. Global controls

- `DRY_RUN` is global and is the master switch.
- Kill switch: one global, plus one per account. Either one blocks entries.
- Automation switch: per account and global.
- Validation: one report per account profile (prop and personal results differ). Changing any account's rules, schedule, slot, `terminal_id` or `magic_number` makes its validation stale (fingerprint).

## 11. State layout, retirement and cleanup

### 11.1 State

- Per account: `state/accounts/<id>/` holds positions, groups, peg remainders, prop state, risk peak, last cycle report, journal and alerts.
- Per terminal: `state/slots/<terminal_id>.json` (health, PID, assigned account, RAM and disk use). Shared: `state/slots/shared.json`.
- Migration: the existing single account moves to `state/accounts/default/`. Each moved file is backed up first. Behaviour is unchanged.

### 11.2 Lightweight terminal cloning (Linux and Codespaces)

- The Wine base system (about 1.5 GB) is installed once and shared, read-only, by all terminals.
- Each terminal gets its own portable MT5 folder cloned from a template (about 300 to 800 MB). That folder holds its config, logs and cache.
- Caps applied to every terminal's config: `MaxBars=5000`, MT5 news feed disabled. Caps are set in code from config, not by hand.

### 11.3 Retirement workflow

`retire-account <id>` is a CLI command and a dashboard action. It runs in this order, and stops at the first failed check:

1. **Flat check.** Refused if the account has any open position, pending order, peg remainder, group, or a `flatten_failed` flag. The check reads the live broker state and the account's state files.
2. **Stop the terminal.** The terminal for `terminal_id` is stopped and its PID is confirmed gone. For the shared terminal, the account must be logged out and no other account may hold the slot.
3. **Archive.** `config/accounts/<id>.json` and `state/accounts/<id>/` are moved to `retired/accounts/<id>/`. Audit history, journal and alerts are kept in full.
4. **Purge the cloned cache.** The cloned terminal folder's generated cache is deleted (about 300 to 800 MB). The shared Wine base is never touched. A dedicated terminal's folder may be removed only after its cache is purged.
5. **Free the slot.** `state/slots/<terminal_id>.json` is set to `stopped` and marked retired. Its `terminal_id` is not reused for 30 days, so its history stays unambiguous.
6. **Log.** Every step is written to the audit log with the time and the result.

A retired account is never re-activated. To trade the same firm account again, create a new account id and magic number.

## 12. Phases of work

**Phase 0 (this document).** Rev 5 approved and committed. Decisions 6 to 8 signed off.

**Phase A: registry, identifiers and namespaced state.**
- Account registry (`config/accounts/<id>.json`) with schema validation.
- Config refusals, each with a test:
  - duplicate `terminal_id` on dedicated accounts
  - duplicate `magic_number` across accounts
  - consecutive shared-terminal windows with a gap under 2 minutes, or overlapping
  - scheduled on a non-personal account
  - scheduled funded account
  - unknown `window_end_action`
  - `terminal_id` that does not match `schedule.mode` (continuous requires `dedicated-*`; scheduled requires `shared`)
- Per-account state folder. Migration of the existing account to `state/accounts/default/`, with backups. Migration keeps the same state contents.

**Phase B: terminal slots and login verification.**
- Slot model: dedicated and shared, keyed by `terminal_id`. Health files in `state/slots/`.
- Login, server and currency verification before every order, close and position read.
- Tests with recorded fixtures: wrong login refused, wrong server refused, shared terminal not taken twice, dedicated terminal not reused, a magic mismatch refused.
- Measure RAM and disk per terminal on the target machine, and update the caps in section 13.

**Phase C: scheduler.**
- Continuous timers per dedicated terminal, one per LTF length.
- Scheduled windows on the shared terminal: open, no-new-entry buffer, window-end flatten, retry, `flatten_failed` state, emergency flatten, 2-minute gap enforced between windows.
- Overrun rule: if a window's work runs past its end, flatten starts at the end and the overrun is alerted.
- Tests: buffer blocks entries; flatten closes all and cancels all; retry on failure; `flatten_failed` blocks new entries and holds the slot; emergency flatten never opens an entry; the gap holds across accounts.

**Phase D: dashboard.**
- Accounts tab: type badge, mode (locked for challenge and demo), `terminal_id`, `magic_number`, login masked.
- Slot overview: each terminal's account, PID, login state, `flatten_failed` flags.
- **Slot resource display:** RAM and disk use per terminal, free RAM and disk, and the cap for each. Unassigned terminals show 0 MB RAM.
- **Retire Account action:** runs section 11.3. Disabled until the flat check passes, and shows the reason when it does not.
- Schedule editor for personal accounts: windows, buffer, retry settings, and the 2-minute gap check. Validated by the same checks as the scheduler. Audited.
- Start checklist per account (rev 1 section 3, plus schedule, slot and identifier checks).
- Writes only with `DASH_ALLOW_WRITES=true`.
- Tests: retire refused with an open position; retire refused while the slot holds another account; the shared base is never purged; the RAM and disk display matches the health files.

**Phase E: demo run (gate for live use).**
- One continuous demo account on a dedicated terminal.
- One scheduled personal account on the shared terminal, on demo, to test windows, buffer, the 2-minute gap, flatten and retry.
- One retirement of a demo account, end to end, to test section 11.3 steps 1 to 6.
- Check prop limits shown by the bot against the firm's own dashboard for any prop demo account.
- Pass criteria written in the run log before the run starts. Any failed check blocks section 8.

## 13. Risks and open items

- **Cycle time.** Several terminals and logins may not fit inside a 1-minute LTF. The scheduler measures each account's cycle time. If the total exceeds the LTF, the owner chooses: 5-minute LTF, fewer accounts, or a longer slot cycle. Decide after Phase C timing.
- **Resource caps.** Each terminal costs RAM and disk. Before a terminal is added, the installer checks free RAM and disk against the cap and refuses if there is not enough. The 300 to 800 MB and 1.5 GB figures are estimates; Phase B measures them on the target machine and updates the caps.
- **MaxBars=5000 and disabled news feed** reduce live history and news context. They do not affect replay, which uses CSV history. Confirm the strategies need no more than 5000 live bars before enabling.
- **Broker and firm rules on multiple accounts.** Some firms restrict running the same strategy on several accounts or running EAs at all. Confirm each firm's terms before enabling any prop account. Until confirmed, `automation_allowed` stays false.
- **Window-end flatten** on a personal account closes positions the strategy may still want. This is the agreed v1 behaviour.
- **MT5 login switching** cannot be fully proven by recorded fixtures. Phase E covers it on demo.
- **Retirement is final for the account.** The archive keeps history, but the cache purge cannot be undone. The owner confirms each retirement in the dashboard.

## 14. Test and commit rules

- Run `PYTHONPATH=src python -m pytest -q` after each phase. Record the count.
- Never skip or delete a failing test to pass a phase.
- One phase per commit. The commit message names the phase.
- Update `doc/agent/*.md` for each folder touched, and `CLAUDE.md` if the rules change.
- Changing any trading setting makes the last validation stale.
