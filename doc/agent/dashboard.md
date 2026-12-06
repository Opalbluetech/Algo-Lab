# `src/algolab/dashboard/`

Two pages: a FastAPI app (`api.py`, the live page, the discovery page, and a JSON API) and a Dash page (`app.py`). Both use the same password check.

## Files
- `api.py`: FastAPI app. Run with `DASH_PASSWORD=... uvicorn algolab.dashboard.api:app --host 127.0.0.1 --port 8050`. Also `scripts/run_dashboard.py` (Docker service).
- `app.py`: Dash page.
- `security.py`: password on every request. Needed because a reverse proxy makes requests arrive from 127.0.0.1, so localhost binding alone is not protection.
- `panels.py`: reads state for the panels. `DRY_RUN` from env, else from profile, default True.
- `control.py`: control actions. Does not change `DRY_RUN`, config, or place orders.
- `trade_setup.py`, `prop_edit.py`: edit config files. Each file is backed up to `<name>.bak` and replaced atomically. Nothing here places orders or touches `DRY_RUN`.
- `templates/`: HTML templates.

## Contracts
- The dashboard never places orders and never changes `DRY_RUN`.
- Config edits go through `trade_setup.py` and `prop_edit.py` only, with a `.bak`.
- Show the account mode (funded or personal) and validation status on every panel. Unvalidated settings are labelled.
- Every route requires the password. Never log it.
- `DASH_PASSWORD` comes from the environment. Never commit it.

## Tests
- `tests/test_dashboard_control.py`, `tests/test_panels.py`, `tests/test_prop_edit.py`.

## Settings tab (plan 6.13)

- `dashboard/settings.py`: MT5 password and depth feed key, Forex Factory login and password (encrypted in `.env`, `ops/secrets.py`), and the Forex Factory scraper toggle and fetch time (`news` block of `config/prop.json`, checked by `PropRules.from_dict` before the write).
- Secrets are shown masked (last four characters at most). No API returns a full secret. A plain-text value is flagged, not shown.
- Every save appends an audit row to `state/settings_changes.jsonl` (masked for secrets). Trade-setup saves append to `state/setup_changes.jsonl`.
- Writes need `DASH_ALLOW_WRITES=true` (403 otherwise). Routes: `GET /api/settings`, `PUT /api/settings/secret`, `PUT /api/settings/forex-factory`.
- Not in this tab yet: the session window and the peg top-up count (edit `config/prop.json` and `config/risk.json`).
