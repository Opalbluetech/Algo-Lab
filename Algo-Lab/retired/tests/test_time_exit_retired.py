# RETIRED (Phase 1): engulfing_ocl retired.
"""Discovered-candidate time exit (parity with the discovery backtest), config-driven timeframes, and H4 replay.

Offline. The position manager is driven by a fake adapter, so no MT5 terminal is needed."""
import asyncio

import numpy as np
import pandas as pd
import pytest

from algolab.framework.e2e import build_data, required_timeframes, run_e2e
from algolab.framework.timeframe import normalize_tf
from algolab.live import positions

MAGIC, DEV = 20262002, 20


def test_engulfing_ocl_replays_on_h4_with_synthetic_data(tmp_path):
    rep = run_e2e(["EURUSD"], bars=4000, seed=7, prop_enabled=False, out_dir=tmp_path,
                  strategy_types=("engulfing_ocl",))
    assert rep["timeframes"] == ["M15", "H4"]
    assert rep["passed"], [c for c in rep["checks"] if not c["ok"]]
