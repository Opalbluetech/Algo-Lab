# RETIRED (Phase 1): autotune tests. The autotuner and strategy.json were retired.
import json

import numpy as np
import pandas as pd
import pytest

from algolab.optimize import autotune as AT
from algolab.ops import journal, risk

def test_sealed_slice_is_disjoint_from_search_and_holdout():
    df = synth()
    search, hold, hold_start, sealed, sealed_start = AT._split({"EURUSD": df}, 0.7, 0.1)
    assert search["EURUSD"].index[-1] < hold_start["EURUSD"]
    assert sealed_start["EURUSD"] > hold_start["EURUSD"]
    assert sealed["EURUSD"].index[-1] == df.index[-1]
    assert sealed["EURUSD"].index[0] < sealed_start["EURUSD"]     # warm-up bars only, before the cut


def test_holdout_ledger_counts_per_window(state):
    key = "EURUSD=2024-06-01T00:00:00"
    assert AT._ledger_uses(key) == 0
    assert AT._ledger_bump(key) == 1
    assert AT._ledger_bump(key) == 2
    assert AT._ledger_uses(key) == 2


# 6. framework drift and sync (on a temp copy of framework.json)
def test_sync_writes_shared_keys_and_drift_clears(tmp_path, monkeypatch):
    fw = tmp_path / "framework.json"
    fw.write_text(json.dumps({"strategies": [
        {"type": "scalp", "params": {"rsi_n": 9, "atr_n": 9, "sl_mult": 1.0, "tp_mult": 1.5, "ema_fast": 8}},
        {"type": "ocl", "params": {"oversold": 30.0}}]}))
    monkeypatch.setattr(AT, "FW_CONFIG", fw)
    monkeypatch.setattr(AT.S, "load", lambda: {"rsi_n": 14, "atr_n": 14, "sl_mult": 1.5, "tp_mult": 3.0,
                                              "oversold": 30.0, "overbought": 70.0, "ml_threshold": 0.0})
    assert AT.framework_drift()                                  # differs before sync
    old = AT._sync_framework({"rsi_n": 14, "atr_n": 14, "sl_mult": 1.5, "tp_mult": 3.0})
    assert json.loads(fw.read_text())["strategies"][0]["params"]["sl_mult"] == 1.5
    assert json.loads(fw.read_text())["strategies"][0]["params"]["ema_fast"] == 8   # other keys kept
    assert b"rsi_n" in old
    assert AT.framework_drift() == []
