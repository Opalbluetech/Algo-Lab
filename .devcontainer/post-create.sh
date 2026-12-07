#!/usr/bin/env bash
# Codespaces setup, run once when the codespace is created. The system packages are in the image
# (.devcontainer/Dockerfile). This installs the Python packages, then Windows Python and MetaTrader 5 into the
# Wine prefix in /workspaces (it survives rebuilds). DRY_RUN stays true; this script does not touch .env.
set -euo pipefail

python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pip install -e .
python scripts/check_deps.py --dev

# Uses the DASH_PASSWORD Codespaces secret (the owner password). Without it, set the secret and rebuild.
if ! python scripts/bootstrap.py --profile local; then
  echo "Setup needs the DASH_PASSWORD secret (owner dashboard password, at least 12 characters)."
  echo "Add it under Codespaces secrets, then run: python scripts/bootstrap.py --profile local"
fi

bash scripts/wine/setup_wine_mt5.sh
chromium --version
