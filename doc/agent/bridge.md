# `src/algolab/bridge/`

Windows-only sync (`windows_sync.py`). Runs every 15 minutes through Task Scheduler and fetches data from the remote side.

## Contracts
- Windows only. Do not run on the Linux VPS.
- The sync moves data. It places no orders and changes no `DRY_RUN`.
- Environment files are uploaded with `scripts/windows/upload_env.bat`. Never commit `.env`.
