#!/usr/bin/env bash
# Codespaces setup, run once when the codespace is created: Chromium, the Python packages, a dependency check.
# No MetaTrader 5 here (Windows only). DRY_RUN stays true; this script does not touch .env.
set -euo pipefail

sudo apt-get update
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y chromium

python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt
python -m pip install -e .
python scripts/check_deps.py --dev
chromium --version
