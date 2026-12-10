# `src/algolab/ops/`

Shared operations layer: state files, risk and drawdown, cycle lock, alerts, data freshness, health checks, and the trade journal.

## Files
- `state.py`: `read_json()`, `cycle_lock()`.
- `risk.py`: drawdown peak in `state/risk.json`, kill switch.
- `pipeline.py`: alert pipeline `run_cycle()`, `data_age_minutes()`, `guard()` (account freshness).
- `alerts.py`: `send()` to Telegram and webhook channels. Cooldowns in `state/seen_signals.json`.
- `notify.py`: called by systemd `OnFailure=` so a crashed timer still alerts.
- `health.py`: writes `state/health.json`, alerts on failing checks, exits 1 if anything is down.
- `journal.py`: trade journal. Feeds `optimize/selection.py`.

## Contracts
- Corrupt `risk.json`, positions file, or strategy state must fail closed. Never silently reset to defaults. Keep a `.bak` before each write.
- The cycle lock must check whether the owning PID is alive before stealing it. Never steal it from a running owner.
- Alerts are gated on validation. Unvalidated signals are labelled "unvalidated".
- Freshness is checked per symbol, not from the newest file.
- A negative account age (clock skew) counts as stale.

## Open audit items (not re-verified against the code)
- **C2** (fixed, verified by `tests/test_audit_c2_lock.py` and `tests/test_adapter_timeouts.py`): `cycle_lock()` takes a lock only when its owner's PID is gone or its start time differs. Age is never a reason. Every MT5 call has a timeout (`mt5_call_timeout_s`, `live/adapter.py`), and a timed-out call fails closed.
- **H3**: `read_json()` returns the default on decode error. A bad `risk.json` resets the drawdown peak. A bad positions file is overwritten with `{}`.
- **M2**: `data_age_minutes()` uses the newest `*_HTF.csv` mtime across all symbols.
- **M3**: `run_cycle()` sends ARMED alerts without checking validation.
- **L2**: `send()` marks delivery successful when only Telegram worked. Track channels separately.
- **L5**: The alert pipeline takes no lock. Take `cycle_lock("ops")`.
- **L6**: `guard()` treats a negative age as fresh.

## Tests to add
- Corrupt `risk.json` → halt and alert, no reset.
- Lock held by a live PID → second run exits without trading.
- Telegram OK, webhook fails → failure recorded and retried.

## Secrets (`ops/secrets.py`, Phase 3)
- Secret keys: `MT5_PASSWORD`, `FF_LOGIN`, `FF_PASSWORD`, `DEPTH_FEED_KEY`. They are stored in `.env` as `ENC:<Fernet token>`. Other keys stay plain.
- The Fernet key is in the file named by `ALGOLAB_KEY_FILE`. It must sit outside the repo and be owner-only (POSIX; refused otherwise).
- `profile.py` calls `unlock_env` at import. A value that cannot be decrypted stops startup. It is never silently skipped.
- Secrets are written only with `store_secret`, which logs the key name only. `write_plain` refuses secret keys.
- `.env` writes are atomic (temp file, `os.replace`), locked, keep CRLF, and replace duplicate assignments. A missing `.env` is never created.
- `.env` and `*.fernet.key` are git-ignored. `.env.example` stays tracked.
- `cryptography` is pinned in `requirements-live.txt`. It is imported only when a secret is used.

## Journal warm-up (entry gate)
- `warmup_entries` counts setups, not orders. Ladder children share a `setup` key (their group_id), so a ladder with three children counts once. Rows without a setup count one per ticket.
- Tests: `tests/test_journal_setups.py`.
