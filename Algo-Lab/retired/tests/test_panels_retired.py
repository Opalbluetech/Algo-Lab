# RETIRED (Phase 1): autotune panel removed.
"""Monitor panels for the FastAPI dashboard: halts, stale validation, open positions, risk, equity, validate job.
Each test runs on the isolated state folder from conftest and a temporary config tree."""
import json
import sys

import pytest

from algolab.dashboard import panels
from algolab.ops import journal
from algolab.ops import state as st


def test_autotune_best_is_the_highest_score_and_is_read_only(root):
    _write(root / "reports" / "autotune_latest.json", {
        "applied": False, "trials": [{"score": 1.0, "trades": 40, "rsi_n": 9, "junk": "x"},
                                     {"score": 2.5, "trades": 55, "rsi_n": 14, "sl_mult": 1.5}]})
    a = panels.autotune(root)
    assert a["trials"] == 2 and a["best"]["score"] == 2.5 and a["best"]["rsi_n"] == 14
    assert "junk" not in a["best"] and a["applied"] is False


