"""Audit H4: holdout and sealed windows are calendar dates, so they do not move as history grows."""
import pandas as pd
import pytest

from algolab.framework.e2e import build_window
from algolab.optimize import autotune as AT


def test_dated_windows_are_fixed_calendar_times_and_disjoint():
    w = AT.windows({"window_dates": {"search_end": "2025-06-30", "holdout_end": "2025-09-30"}})
    assert w["search"] == (None, pd.Timestamp("2025-06-30"))
    assert w["holdout"] == (pd.Timestamp("2025-06-30"), pd.Timestamp("2025-09-30"))
    assert w["sealed"] == (pd.Timestamp("2025-09-30"), None)


def test_dates_must_be_ordered():
    with pytest.raises(ValueError, match="search_end"):
        AT.windows({"window_dates": {"search_end": "2025-09-30", "holdout_end": "2025-06-30"}})


def test_ledger_key_is_the_configured_boundary_not_the_first_bar():
    k1 = AT._window_key(pd.Timestamp("2025-06-30"))
    assert k1 == "hold=2025-06-30T00:00:00"
    # The same boundary gives the same key whatever the data length (the old key used the first bar found).
    assert AT._window_key(pd.Timestamp("2025-06-30")) == k1


def test_build_window_cuts_at_calendar_bounds_on_synthetic_data():
    full = build_window(["EURUSD"], 1500, 7, None, tfs=("M5",))
    idx = full.index
    cut_a, cut_b = idx[400], idx[900]
    part = build_window(["EURUSD"], 1500, 7, None, tfs=("M5",), window=(cut_a, cut_b), warm=0)
    assert part.start == cut_a
    assert part.index[0] == cut_a and part.index[-1] < cut_b
    assert len(part.index) == 500


def test_real_history_without_pinned_dates_is_refused():
    with pytest.raises(ValueError, match="pin window_dates"):
        AT._check_pinned({"allow_synthetic": False})
    AT._check_pinned({"allow_synthetic": False, "window_dates": {"search_end": "2025-06-30",
                                                                 "holdout_end": "2025-09-30"}})
    AT._check_pinned({"allow_synthetic": True})            # test data may use fractions
