"""Pattern rules for the seq_* strategies (plan 6.1), ported from Algo-Pro owner_patterns.py.

Detection only: closed bars in, a pattern dict or None out. One fixture per rule, plus the void and pending
cases for the confirm rule. Bars are (open, high, low, close), oldest first."""
import builtins

import pandas as pd
import pytest

from algolab.framework.strategies.seq import patterns as P


def frame(rows):
    idx = pd.date_range("2026-01-05 00:00", periods=len(rows), freq="15min")
    return pd.DataFrame([{"open": o, "high": h, "low": l, "close": c} for o, h, l, c in rows], index=idx)


# Bars used in the fixtures. Red: close < open. Green: close > open. Body over 50 % of the range.
RED_A = (1.1000, 1.1050, 1.0890, 1.0900)     # body 0.0100 / range 0.0160 = 0.63
GREEN_B = (1.0890, 1.1080, 1.0880, 1.1060)   # body 0.0170 / range 0.0200 = 0.85, closes above RED_A high
GREEN_SMALL_BODY = (1.1040, 1.1070, 1.1035, 1.1055)  # body 0.0015 / range 0.0035 = 0.43


# ---- Egpattern (engulfing) ----

def test_egpattern_is_confirmed_on_the_second_candle_close():
    df = frame([RED_A, GREEN_B])
    assert P.is_red_green_engulf(df, 1) is True


def test_egpattern_void_when_the_green_body_is_not_over_half():
    df = frame([RED_A, GREEN_SMALL_BODY])
    assert P.is_red_green_engulf(df, 1) is False


def test_egpattern_void_when_green_does_not_close_above_the_red_high():
    closes_inside = (1.0890, 1.1040, 1.0880, 1.1030)           # body big, but 1.1030 < RED_A high 1.1050
    df = frame([RED_A, closes_inside])
    assert P.is_red_green_engulf(df, 1) is False


# ---- OCL (RRG) breaks ----

C1 = (1.1000, 1.1010, 1.0940, 1.0950)   # red
C2 = (1.0950, 1.0960, 1.0890, 1.0900)   # red, open 1.0950
C3_BREAK = (1.0900, 1.0990, 1.0895, 1.0970)   # green, closes above C2 open 1.0950


def test_ocl_3_candle_break_key_is_c2_open():
    df = frame([C1, C2, C3_BREAK])
    got = P.ocl_rrg(df, 2)
    assert got["break"] == "3-candle"
    assert got["key_level"] == pytest.approx(1.0950)
    assert got["trigger_index"] == 2


def test_ocl_3_candle_no_break_when_c3_stays_under_c2_open():
    c3 = (1.0900, 1.0940, 1.0895, 1.0920)     # green but closes under 1.0950
    assert P.ocl_rrg(frame([C1, C2, c3]), 2) is None


C3_NO_BREAK = (1.0900, 1.0940, 1.0895, 1.0920)   # green, closes under C2 open
C4_BREAK = (1.0920, 1.0990, 1.0915, 1.0970)      # closes above C2 open 1.0950


def test_ocl_4_candle_break_key_is_c3_close():
    df = frame([C1, C2, C3_NO_BREAK, C4_BREAK])
    got = P.ocl_rrg(df, 3)
    assert got["break"] == "4-candle"
    assert got["key_level"] == pytest.approx(1.0920)          # C3 close


def test_first_break_wins_a_spent_break_is_not_reused_by_a_later_candle():
    # C3 closes above C2 open (3-candle break). On the next candle the pattern is spent: the 4-candle break
    # needs C3 NOT to break, so nothing fires again.
    df = frame([C1, C2, C3_BREAK, (1.0970, 1.1000, 1.0960, 1.0995)])
    assert P.ocl_rrg(df, 2)["break"] == "3-candle"
    assert P.ocl_rrg(df, 3) is None


C5_BREAK = (1.0970, 1.0980, 1.0950, 1.0960)   # C5 handled below


def test_ocl_5_candle_break_only_on_ltf():
    c4 = (1.0920, 1.0940, 1.0915, 1.0930)      # does not close above 1.0950
    c5 = (1.0930, 1.1000, 1.0925, 1.0985)      # closes above 1.0950
    df = frame([C1, C2, C3_NO_BREAK, c4, c5])
    assert P.ocl_rrg(df, 4, ltf=False) is None
    got = P.ocl_rrg(df, 4, ltf=True)
    assert got["break"] == "5-candle"
    assert got["key_level"] == pytest.approx(1.0930)          # C4 close


# ---- body rule and confirm rule for the fail patterns ----

def test_fail_top_level_is_highest_body_top_of_the_pattern():
    df = frame([C1, C2, C3_BREAK])
    got = P.ocl_fail_top(df, 2)
    assert got is not None
    assert got["level"] == pytest.approx(max(max(o, c) for o, _, _, c in [C1, C2, C3_BREAK]))
    assert got["conservative"] == pytest.approx(C2[0])        # open of the candle before the trigger


def test_fail_pattern_void_when_a_candle_body_is_small():
    small_c1 = (1.1000, 1.1010, 1.0940, 1.0985)               # body 0.0015 / range 0.0070: not over half
    assert P.ocl_fail_top(frame([small_c1, C2, C3_BREAK]), 2) is None


def test_confirm_rule_green_confirm_candle_is_the_entry_point():
    # pattern ends at index 2, pattern high = 1.1000 (C1 high). Index 3 closes above it, green, body over half
    rows = [C1, C2, C3_BREAK, (1.1000, 1.1100, 1.0995, 1.1080)]
    assert P.fail_touch_from(frame(rows), end=2, start=0) == 4


def test_confirm_rule_void_when_the_first_close_above_the_high_is_red():
    # pattern high = 1.1010. The first close above it (1.1040) is on a red candle (open 1.1080 > close): void
    rows = [C1, C2, C3_BREAK, (1.1080, 1.1100, 1.0990, 1.1040)]
    assert P.fail_touch_from(frame(rows), end=2, start=0) is None


def test_confirm_rule_pending_until_a_close_goes_above_the_high():
    rows = [C1, C2, C3_BREAK, (1.0960, 1.0980, 1.0950, 1.0970)]   # nothing closes above the pattern high
    tf = P.fail_touch_from(frame(rows), end=2, start=0)
    assert tf == len(rows) + 1                                     # beyond the data: cannot touch yet


# ---- HTF swing: level = lowest low of the pattern, sweep only after the break candle closes ----

def test_swing_engulf_level_is_the_low_of_the_candle_and_completes_on_green():
    df = frame([RED_A, GREEN_B])
    got = P.swing_pattern(df, 0)
    assert got == (1, pytest.approx(RED_A[2]))


def test_swing_3_candle_level_is_lowest_low_of_c1_to_c3():
    df = frame([C1, C2, C3_BREAK])
    completion, level = P.swing_pattern(df, 1)
    assert completion == 2
    assert level == pytest.approx(min(C1[2], C2[2], C3_BREAK[2]))


def test_swing_4_candle_level_is_lowest_low_of_c1_to_c4():
    df = frame([C1, C2, C3_NO_BREAK, C4_BREAK])
    completion, level = P.swing_pattern(df, 2)
    assert completion == 3
    assert level == pytest.approx(min(C1[2], C2[2], C3_NO_BREAK[2], C4_BREAK[2]))


def test_sweep_counts_only_after_the_break_candle_closes():
    # the engulf swing completes at index 2 (C2 red, C3 green engulf). A low below its level on bar 2 itself
    # is not a sweep: the break candle has not closed before it.
    swept_on_break_candle = (1.0900, 1.0990, 1.0880, 1.0970)
    df = frame([C1, C2, swept_on_break_candle])
    assert P.swing_low_sweep(df, 2) is None
    df2 = frame([C1, C2, C3_BREAK, (1.0970, 1.0975, 1.0870, 1.0900)])   # bar 3 wicks below the level
    got = P.swing_low_sweep(df2, 3)
    assert got is not None and got["sweep_index"] == 3


# ---- LTF candidates and freshness ----

def test_ltf_candidates_include_the_engulf_with_open_of_the_red_candle_as_key():
    df = frame([RED_A, GREEN_B])
    cands = P.ltf_patterns(df, 1)
    eng = next(c for c in cands if c["break"] == "engulf")
    assert eng["key_level"] == pytest.approx(RED_A[0])
    assert eng["touch_from"] == 2


def test_pending_fail_candidate_cannot_touch_until_its_confirm_candle():
    rows = [C1, C2, C3_BREAK]                                      # no confirm candle yet
    cands = P.ltf_patterns(frame(rows), 2)
    fail = [c for c in cands if "level" in c]                      # the sell-fail top candidate
    assert len(fail) == 1
    assert fail[0]["touch_from"] == len(rows) + 1                  # beyond the data: cannot touch yet


def test_fail_bottom_level_is_lowest_body_bottom_from_c1_to_the_breakout():
    df = frame([C1, C2, C3_BREAK])
    got = P.ocl_fail_bottom_level(df, 2)
    assert got is not None
    assert got["level"] == pytest.approx(min(min(o, c) for o, _, _, c in [C1, C2, C3_BREAK]))


def test_freshness_counts_a_touch_only_on_the_newest_closed_bar():
    assert P.is_fresh_touch(touch_index=9, last_index=9) is True
    assert P.is_fresh_touch(touch_index=8, last_index=9) is False


# ---- purity: detection does no I/O ----

def test_detection_does_no_file_or_network_io(monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("pattern detection must not do I/O")
    monkeypatch.setattr(builtins, "open", forbidden)
    df = frame([C1, C2, C3_BREAK, (1.1000, 1.1100, 1.0995, 1.1080)])
    P.ocl_rrg(df, 2)
    P.ocl_fail_top(df, 2)
    P.swing_pattern(df, 1)
    P.ltf_patterns(df, 3)
