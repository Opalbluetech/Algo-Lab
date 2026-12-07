#!/usr/bin/env bash
# Codespaces setup, run once when the codespace is created. The system packages are in the image
# (.devcontainer/Dockerfile). This installs the Python packages, then Windows Python and MetaTrader 5 into the
# Wine prefix in /workspaces (it survives rebuilds). DRY_RUN stays true; this script does not touch .env.
set -euo pipefail

python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pip install -e .
python -m playwright install chromium   # browser for the Sign in check (Forex Factory)
python scripts/check_deps.py --dev

# Creates .env and the encryption key. The owner account is created in the browser at first visit.
python scripts/bootstrap.py --profile local

bash scripts/wine/setup_wine_mt5.sh
chromium --version
