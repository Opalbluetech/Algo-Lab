"""Sequence engine for the seq_* strategies (plan 6.2): MTF setup -> MTF touch -> HTF sweep -> LTF candidate
-> LTF touch on the newest closed bar (trigger). Fixtures in seq_fixtures.py; one test per failure reason."""
import pandas as pd
import pytest

from algolab.framework.strategies.seq import sequence as Q
from seq_fixtures import (C2, FILL_M, KIND_CASES, RED_A, GREEN_B, T0, frame, htf_frame, ltf_frame, mtf_frame)


@pytest.mark.parametrize("kind,entry", KIND_CASES)
def test_trigger_per_setup_kind(kind, entry):
    got = Q.evaluate(kind, mtf_frame(kind), htf_frame(), ltf_frame(), fresh=True)
    assert got is not None, f"{kind} should trigger"
    assert got["entry"] == pytest.approx(entry)
    assert got["trigger_time"] == T0 + pd.Timedelta(minutes=145)


def test_conservative_level_follows_the_setup_kind():
    eng = Q.evaluate("egpattern_open", mtf_frame("egpattern_open"), htf_frame(), ltf_frame())
    assert eng["conservative"] == pytest.approx(min(1.1000, 1.0900, 1.0890, 1.1060))  # lowest body bottom
    top = Q.evaluate("ocl_top", mtf_frame("ocl_top"), htf_frame(), ltf_frame())
    assert top["conservative"] == pytest.approx(C2[0])                                 # open before the trigger
    bottom = Q.evaluate("ocl_bottom", mtf_frame("ocl_bottom"), htf_frame(), ltf_frame())
    assert bottom["conservative"] is None                                             # single level


def test_sweep_is_the_htf_low_used_for_the_stop():
    got = Q.evaluate("egpattern_open", mtf_frame("egpattern_open"), htf_frame(), ltf_frame())
    assert got["htf_low"] == pytest.approx(1.0880)


# ---- one test per failure reason ----

def test_no_setup_means_no_trigger():
    rows = [FILL_M] * 12
    assert Q.evaluate("egpattern_open", frame(rows, [15 * k for k in range(12)]),
                      htf_frame(), ltf_frame()) is None


def test_mtf_level_never_touched_means_no_trigger():
    m = mtf_frame("egpattern_open", touch_low_override=(6, (1.1030, 1.1040, 1.1020, 1.1035)))
    assert Q.evaluate("egpattern_open", m, htf_frame(), ltf_frame()) is None


def test_no_htf_sweep_means_no_trigger():
    assert Q.evaluate("egpattern_open", mtf_frame("egpattern_open"), htf_frame(sweep=False), ltf_frame()) is None


def test_sell_fail_pattern_pending_until_its_confirm_candle_means_no_trigger():
    rows = [FILL_M] * 12
    rows[3], rows[4] = RED_A, GREEN_B                              # setup forms, nothing closes above 1.1080
    rows[6] = (1.1090, 1.1095, 1.1050, 1.1055)                     # touches 1.1060, but no confirm first
    assert Q.evaluate("egpattern_body", frame(rows, [15 * k for k in range(12)]),
                      htf_frame(), ltf_frame()) is None


def test_sell_fail_pattern_voided_by_a_red_first_close_means_no_trigger():
    rows = [FILL_M] * 12
    rows[3], rows[4] = RED_A, GREEN_B
    rows[5] = (1.1100, 1.1105, 1.1040, 1.1050)                     # first close above 1.1080 is red: void
    rows[6] = (1.1090, 1.1095, 1.1050, 1.1055)
    assert Q.evaluate("egpattern_body", frame(rows, [15 * k for k in range(12)]),
                      htf_frame(), ltf_frame()) is None


def test_no_ltf_candidate_after_the_sweep_means_no_trigger():
    assert Q.evaluate("egpattern_open", mtf_frame("egpattern_open"), htf_frame(),
                      ltf_frame(no_engulf=True)) is None


def test_stale_touch_is_refused_when_fresh_is_required():
    stale = ltf_frame(stale=True)                                  # the key is touched on bar 28, not 29
    assert Q.evaluate("egpattern_open", mtf_frame("egpattern_open"), htf_frame(), stale, fresh=True) is None
    got = Q.evaluate("egpattern_open", mtf_frame("egpattern_open"), htf_frame(), stale, fresh=False)
    assert got is not None and got["trigger_time"] == T0 + pd.Timedelta(minutes=140)
