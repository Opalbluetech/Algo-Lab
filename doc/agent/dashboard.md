# `src/algolab/dashboard/`

Two pages: a FastAPI app (`api.py`, the live page, the discovery page, and a JSON API) and a Dash page (`app.py`). Both use the same owner login check.

## Files
- `api.py`: FastAPI app. Run with `python -m algolab.dashboard.api` (host and port from `DASH_HOST`/`DASH_PORT`). Also `scripts/run_dashboard.py`.
- `app.py`: Dash page.
- `security.py`: who gets in. A session cookie after sign-in, or HTTP Basic with the owner's username and password while 2FA is off. Needed because a reverse proxy makes requests arrive from 127.0.0.1, so localhost binding alone is not protection.
- `owner.py`: the owner account in `state/owner.json`: username, scrypt-hashed password (min 12 characters), optional TOTP 2FA (secret encrypted with `ops/secrets.py`). A forgotten password is reset with a 2FA code, so 2FA must be on for that.
- `sessions.py`: browser sessions, random tokens in memory, `session_hours` (config/dashboard.json). A restart signs everyone out.
- `templates/auth.html`: sign-up, sign-in and forgot-password page (`/signup`, `/login`, `/forgot`).
- `panels.py`: reads state for the panels. `DRY_RUN` from env, else from profile, default True.
- `control.py`: control actions. Does not change `DRY_RUN`, config, or place orders.
- `trade_setup.py`, `prop_edit.py`: edit config files. Each file is backed up to `<name>.bak` and replaced atomically. Nothing here places orders or touches `DRY_RUN`.
- `templates/`: HTML templates.

## Contracts
- The dashboard never places orders and never changes `DRY_RUN`.
- Config edits go through `trade_setup.py` and `prop_edit.py` only, with a `.bak`.
- Show the account mode (funded or personal) and validation status on every panel. Unvalidated settings are labelled.
- Every route needs a session (or Basic auth with the owner login). Only `/login`, `/signup`, `/forgot` and `/api/auth/*` are open. Before the owner exists, pages go to `/signup` and the API answers 503.
- The owner password is never stored in plain text and never logged. `algolab owner reset-password` sets a new one from the machine. Older `state/owner.json` files may still have a `recovery` list; it is ignored.
- `POST /api/auth/recover` takes `{code, new_password}`: a 6-digit 2FA code. 409 when 2FA is off, 401 on a wrong code. Success signs every session out.
- `POST /api/account/password` takes `{old_password, new_password, code}`: the current password always, and the 2FA code when 2FA is on (401 if missing or wrong).
- Routes: `GET /api/auth/state`, `POST /api/auth/signup|login|logout|recover`; account (session needed): `POST /api/account/password|totp/setup|totp/confirm|totp/disable`; Sign in check: `GET|POST /api/connect` (`live/connect.py`, MT5 and Forex Factory, checks only).

## Tests
- `tests/test_dashboard_control.py`, `tests/test_panels.py`, `tests/test_prop_edit.py`, `tests/test_owner_account.py`, `tests/test_dashboard_auth.py`, `tests/test_connect.py`.

## Settings tab (plan 6.13)

- `dashboard/settings.py`: MT5 password and depth feed key, Forex Factory login and password (encrypted in `.env`, `ops/secrets.py`), and the Forex Factory scraper toggle and fetch time (`news` block of `config/prop.json`, checked by `PropRules.from_dict` before the write).
- Secrets are shown masked (last four characters at most). No API returns a full secret. A plain-text value is flagged, not shown.
- Every save appends an audit row to `state/settings_changes.jsonl` (masked for secrets). Trade-setup saves append to `state/setup_changes.jsonl`.
- Writes need `DASH_ALLOW_WRITES=true` (403 otherwise). Routes: `GET /api/settings`, `PUT /api/settings/secret`, `PUT /api/settings/forex-factory`.
- Session window (`session_window_ist` in `config/prop.json`, IST, both times empty = no window) and peg top-up count (`peg_topup_attempts` in `config/risk.json`) are on the same tab. Routes: `PUT /api/settings/session-window`, `PUT /api/settings/peg-topup`. Each save is validated by the same checks the live cycle uses and is audited.

## Login protection
- Wrong sign-in details (password, 2FA code) and wrong Basic credentials are counted. A request with no credentials is not counted.
- After `max_failed_logins` wrong passwords within `failure_window_seconds`, every login gets 429 with `Retry-After` for `lockout_seconds`. Limits are in `config/dashboard.json`. The lockout is global, not per client, because a reverse proxy makes every request come from one address. It also locks out the owner; a restart clears it.
- The lockout also covers `/api/auth/login`, `/api/auth/recover` (2FA code) and the 2FA code, all through one limiter.
- Basic auth sends the password with every request. Run the dashboard behind TLS (the reverse proxy), never over plain HTTP.
- Tests: `tests/test_dashboard_login_limit.py`, `tests/test_dashboard_auth.py`.

## Discovery page (Phase 5)
- `GET /api/discovery/weights`: real family and symbol weights from `state/discovery_gene_bank.json` (read-only). Missing bank gives empty weights, an unreadable one gives `error`, never invented numbers.
- `GET /api/bank` always answers JSON: 500 with a `detail` on failure. A bad candidate becomes an `unreadable` row that cannot be promoted.
- `discovery.html` checks the HTTP status and reads the text before parsing (helper `getJSON`); 401 goes to `/login`; one request per panel at a time.
- Tests: `tests/test_discovery_dashboard.py`.

## Seq select tab and Trade setup (plan: doc/plans/discovery-seq-select-ui.md)
- `dashboard/seq_jobs.py`: runs `python -m algolab.framework.seq_select --save` in a child process, one at a time (`seq_select_job.json`). Checks every request first (`validate_selection`, `spec_from_body`). Results only; never writes `framework.json`.
- `dashboard/seq_view.py`: read-only. Annotates each saved row with its framework state (`not staged`, `staged (disabled)`, `enabled`), its validation result, and live journal P&L per strategy and symbol.
- Validate (`POST /api/seq/validate`) stages the entry disabled if missing (`seq_select.find_or_stage`, which refuses a second triple on the same symbol), then runs the item validation job.
- Live (`POST /api/seq/enable`) enables the staged entry only through `scope.enable_strategy`, and only when its symbol is enabled. It never changes `DRY_RUN`.
- Validation records for keyed `seq_*` entries include the symbol and triple. Entries staged before this change need validating again.
- Trade setup holds HTF, MTF, LTF and risk only. Symbols are added and enabled on the Discovery page (`POST /api/scope/symbol/{symbol}/add` adds disabled).
- Tests: `tests/test_seq_select_ui.py`, `tests/test_trade_setup.py`.
