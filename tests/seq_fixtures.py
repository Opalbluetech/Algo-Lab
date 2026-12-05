"""Shared multi-timeframe fixtures for the seq_* tests (see test_seq_sequence.py for the timeline)."""
import pandas as pd

T0 = pd.Timestamp("2026-01-05 00:00")

RED_A = (1.1000, 1.1050, 1.0890, 1.0900)
GREEN_B = (1.0890, 1.1080, 1.0880, 1.1060)
FILL_M = (1.1100, 1.1120, 1.1090, 1.1110)
C1 = (1.1000, 1.1010, 1.0940, 1.0950)
C2 = (1.0950, 1.0960, 1.0890, 1.0900)
C3 = (1.0900, 1.0990, 1.0895, 1.0970)


def frame(rows, minutes):
    idx = [T0 + pd.Timedelta(minutes=m) for m in minutes]
    return pd.DataFrame([{"open": o, "high": h, "low": l, "close": c} for o, h, l, c in rows], index=idx)


def mtf_frame(kind, touch_low_override=None):
    rows = [FILL_M] * 12
    if kind == "egpattern_open":
        rows[3], rows[4], rows[6] = RED_A, GREEN_B, (1.1010, 1.1020, 1.0995, 1.1015)
    elif kind == "egpattern_body":
        rows[3], rows[4] = RED_A, GREEN_B
        rows[5] = (1.1070, 1.1100, 1.1065, 1.1095)                 # confirm: green, closes above 1.1080
        rows[6] = (1.1090, 1.1095, 1.1050, 1.1055)                 # touches 1.1060
    elif kind == "ocl_key":
        rows[3], rows[4], rows[5] = C1, C2, C3
        rows[6] = (1.0960, 1.0970, 1.0940, 1.0955)                 # touches 1.0950 (C2 open)
    elif kind == "ocl_top":
        rows[3], rows[4], rows[5] = C1, C2, C3
        rows[6] = (1.1070, 1.1100, 1.1065, 1.1095)                 # confirm above pattern high 1.1010
        rows[7] = (1.1020, 1.1030, 1.0995, 1.1010)                 # touches 1.1000 (highest body top)
    elif kind == "ocl_bottom":
        rows[3], rows[4], rows[5] = C1, C2, C3
        rows[6] = (1.1070, 1.1100, 1.1065, 1.1095)
        rows[7] = (1.0950, 1.0960, 1.0890, 1.0920)                 # touches 1.0900 (lowest body bottom)
    if touch_low_override is not None:
        idx, row = touch_low_override
        rows[idx] = row
    return frame(rows, [15 * k for k in range(12)])


def htf_frame(sweep=True):
    rows = [RED_A, GREEN_B, (1.0930, 1.0940, 1.0850, 1.0880) if sweep else (1.0930, 1.0940, 1.0885, 1.0900),
            (1.0880, 1.0900, 1.0870, 1.0890)]
    return frame(rows, [60 * k for k in range(4)])


def ltf_frame(stale=False, no_engulf=False):
    rows = [(1.0990, 1.1000, 1.0980, 1.0995)] * 30
    if not no_engulf:
        rows[26] = (1.0960, 1.0975, 1.0930, 1.0935)                # red, key = open 1.0960
        rows[27] = (1.0930, 1.0990, 1.0925, 1.0985)                # green engulf closes above 1.0975
    rows[28] = (1.0985, 1.1000, 1.0980, 1.0995) if not stale else (1.0985, 1.1000, 1.0950, 1.0995)
    rows[29] = (1.0990, 1.1000, 1.0950, 1.0970) if not stale else (1.0990, 1.1000, 1.0980, 1.0995)
    return frame(rows, [5 * k for k in range(30)])


KIND_CASES = [("egpattern_open", 1.0960), ("egpattern_body", 1.0960), ("ocl_key", 1.0960),
              ("ocl_top", 1.0960), ("ocl_bottom", 1.0960)]
