# RETIRED (Phase 1): scalp-only config check; scalp retired.
"""Tests for the audit fixes that are not covered elsewhere:
  2. default-deny strategy switch, and every framework.json entry says "enabled" explicitly
  3. broker server-clock bar times are converted to UTC, and fail closed without a server time
  4. dashboard password and write gate
  6. lot sizing does not lose a whole volume step to float error
Fixes 1 and 7 live in test_guard_split.py. Fix 5 is a compose setting, checked here by reading the file."""
import asyncio
import json
import types
from pathlib import Path

import pandas as pd
import pytest

from algolab.dashboard import security
from algolab.framework.strategies import registry
from algolab.live import adapter as A
from algolab.live.sizing import lots_from_risk

ROOT = Path(__file__).resolve().parents[1]


# --- fix 2: default-deny -------------------------------------------------------------------------

def test_only_scalp_is_enabled_in_framework_config():
    # Behaviour preserved for scalp (it was on by default before); every other entry stays off until validated.
    fw = json.loads((ROOT / "config" / "framework.json").read_text())
    on = sorted(e["type"] for e in fw["strategies"] if registry.enabled(e))
    assert on == ["scalp"]


# --- fix 3: broker server time -> UTC -------------------------------------------------------------

