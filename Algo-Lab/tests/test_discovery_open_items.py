"""Open items from the Phase 6 handover (plan section 'Final status'):
  2. discovery never reads at or after the autotune holdout_end (its sealed tail);
  6. a corrupt gene bank stops the run instead of resetting silently;
  1. the benchmark harness runs (real numbers need real CSVs).
Decisions 4 and 5 of the plan are NOT touched here: the hold-out window and symbol-weight keying stay open.
"""
import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from algolab import discovery_factory as df_mod
from algolab.discovery_factory import GeneBankError, autotune_cap, load_bank, load_csv_datasets, load_cfg


def _csv(path, n, start, seed=1):
    raw = df_mod.synth(n, seed)
    raw.index = pd.date_range(start, periods=n, freq="h")
    out = raw.reset_index().rename(columns={"index": "time"})
    out["time"] = out["time"].dt.strftime("%Y-%m-%d %H:%M:%S")
    path.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(path, index=False)


def _root(tmp_path, autotune=None):
    root = tmp_path / "repo"
    (root / "config").mkdir(parents=True)
    if autotune is not None:
        (root / "config" / "autotune.json").write_text(json.dumps(autotune), encoding="utf-8")
    _csv(root / "data" / "EURUSD_H1.csv", 6000, "2021-01-01")
    return root


# ---- item 2: autotune boundary -------------------------------------------------------------

def test_without_autotune_pin_the_seal_is_the_per_file_ninety_percent(tmp_path):
    root = _root(tmp_path)
    args = SimpleNamespace(symbols=["EURUSD"], timeframes=["H1"])
    (d,) = load_csv_datasets(args, load_cfg(root), root)
    assert d.seal_at == pd.Timestamp("2021-01-01") + pd.Timedelta(hours=int(6000 * 0.9))
    assert d.df.index.max() < d.seal_at


def test_autotune_holdout_end_caps_what_discovery_reads(tmp_path):
    cap = "2021-06-01T00:00:00"
    root = _root(tmp_path, {"window_dates": {"search_end": "2021-03-01T00:00:00", "holdout_end": cap}})
    args = SimpleNamespace(symbols=["EURUSD"], timeframes=["H1"])
    (d,) = load_csv_datasets(args, load_cfg(root), root)
    assert d.seal_at == pd.Timestamp(cap)                  # earlier than the file's own 90 % mark
    assert d.df.index.max() < pd.Timestamp(cap)            # no bar at or after autotune's sealed tail


def test_bad_autotune_window_dates_fail_closed(tmp_path):
    root = _root(tmp_path, {"window_dates": {"search_end": "2021-03-01"}})   # no holdout_end
    with pytest.raises(ValueError, match="holdout_end"):
        autotune_cap(root)


# ---- item 6: fail closed on a corrupt gene bank ----------------------------------------------------

def test_missing_gene_bank_is_a_first_run(tmp_path):
    assert load_bank(tmp_path / "nope.json") == {"weights": {}, "elite": {}}


def test_corrupt_gene_bank_stops_and_is_not_overwritten(tmp_path):
    p = tmp_path / "bank.json"
    p.write_text("{broken", encoding="utf-8")
    with pytest.raises(GeneBankError):
        load_bank(p)
    assert p.read_text(encoding="utf-8") == "{broken"      # untouched


def test_gene_bank_of_the_wrong_shape_stops(tmp_path):
    p = tmp_path / "bank.json"
    p.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(GeneBankError, match="not a JSON object"):
        load_bank(p)


def test_old_gene_bank_without_new_keys_loads(tmp_path):
    p = tmp_path / "bank.json"
    p.write_text(json.dumps({"weights": {"donchian": 0.1}}), encoding="utf-8")
    bank = load_bank(p)
    assert bank["weights"] == {"donchian": 0.1} and bank["elite"] == {}


# ---- item 1: benchmark harness runs ------------------------------------------------------------

def test_benchmark_harness_smoke(monkeypatch):
    spec = importlib.util.spec_from_file_location(
        "bench_discovery", Path(__file__).resolve().parents[1] / "scripts" / "bench_discovery.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    res = mod.bench([mod._synthetic("EURUSD", "2021-01-01", 4000, 1, "H1"),
                     mod._synthetic("GBPUSD", "2021-02-01", 4000, 2, "H1")], n_genomes=8)
    assert res["symbols"] == ["EURUSD", "GBPUSD"] and res["genomes"] == 8 and res["evals_per_sec"] > 0
