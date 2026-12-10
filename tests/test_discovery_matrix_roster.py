"""N x M roster helpers (framework/matrix.py): expansion, row and column disable, slot count.

Pure in-memory dicts only. Nothing here reads or writes config/, data/ or state/."""
import copy

import pytest

from algolab.framework import matrix as M

BASE_GENOME = {"fam": "stochastic", "p": {"n": 17, "lo": 19}, "flt": "session", "fp": {"start": 12, "len": 8},
               "sl": 3.92, "tp": 3.72, "hold": 500, "dir": 0, "ltf": "M15", "mtf": "H4", "htf": "H1",
               "mflt": "adx_min", "mfp": {"n": 23, "thr": 18}, "hflt": "trend_ema", "hfp": {"n": 97}}
OTHER_GENOME = {"fam": "hm_cross", "p": {"rsi_n": 6, "ema_n": 4, "inv": 1}, "flt": "session",
                "fp": {"start": 19, "len": 5}, "sl": 2.92, "tp": 5.31, "hold": 500, "dir": 1,
                "ltf": "M15", "mtf": "H4", "htf": "H1", "mflt": "adx_max", "mfp": {"n": 13, "thr": 30},
                "hflt": "none", "hfp": {}}


def cell(genome, symbol, enabled=True):
    return {"type": "discovered", "enabled": enabled,
            "params": {"timeframe": "M15", "count": 400, "only_symbol": symbol, "mtf": "H4", "htf": "H1",
                       "genome": {**genome, "symbol": symbol}}}


def fw_with(*entries):
    return {"enabled": True, "strategies": list(entries)}


@pytest.fixture
def matrix_2x2():
    """Rows: STOCH, HM. Columns: GBPUSD, EURUSD. All four cells enabled, plus a non-matrix seq entry."""
    seq = {"type": "seq_engulfing", "enabled": True, "params": {"htf": "M5", "mtf": "M15", "ltf": "M1"}}
    return fw_with(
        seq,
        cell(BASE_GENOME, "GBPUSD"),
        cell(BASE_GENOME, "EURUSD"),
        cell(OTHER_GENOME, "GBPUSD"),
        cell(OTHER_GENOME, "EURUSD"),
    )


def test_row_and_col_keys_are_stable_and_symbol_free():
    a = cell(BASE_GENOME, "GBPUSD")
    b = cell(BASE_GENOME, "EURUSD")
    assert M.row_key(a) == M.row_key(b)               # same strategy on two symbols shares a row
    assert M.row_key(a) != M.row_key(cell(OTHER_GENOME, "GBPUSD"))
    assert M.col_key(a) == "GBPUSD" and M.col_key(b) == "EURUSD"


def test_counts_and_slots_for_full_matrix(matrix_2x2):
    assert len(M.cells(matrix_2x2)) == 4              # seq entry is not a matrix cell
    assert len(M.active_rows(matrix_2x2)) == 2
    assert len(M.active_cols(matrix_2x2)) == 2
    assert M.active_slots(matrix_2x2) == 4


def test_row_disable_keeps_other_strategy_live_on_all_symbols(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    row_stoch = M.row_key(fw["strategies"][1])
    changed = M.set_row_enabled(fw, row_stoch, False)
    assert changed == [1, 2]                          # both STOCH cells, nothing else
    assert fw["strategies"][3]["enabled"] is True and fw["strategies"][4]["enabled"] is True
    assert M.active_rows(fw) == [M.row_key(fw["strategies"][3])]
    assert sorted(M.active_cols(fw)) == ["EURUSD", "GBPUSD"]   # both symbols still live on the other row
    assert M.active_slots(fw) == 2


def test_column_disable_keeps_other_symbol_live_on_all_strategies(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    changed = M.set_col_enabled(fw, "eurusd", False)  # case-insensitive
    assert changed == [2, 4]
    assert [fw["strategies"][i]["enabled"] for i in (1, 3)] == [True, True]
    assert sorted(M.active_rows(fw)) == sorted(M.active_rows(matrix_2x2))  # both strategies still live
    assert M.active_cols(fw) == ["GBPUSD"]
    assert M.active_slots(fw) == 2


def test_disable_then_enable_round_trips(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    M.set_col_enabled(fw, "GBPUSD", False)
    M.set_col_enabled(fw, "GBPUSD", True)
    assert fw == matrix_2x2


def test_unknown_row_or_column_is_refused(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    with pytest.raises(M.MatrixError):
        M.set_row_enabled(fw, "row|nope", False)
    with pytest.raises(M.MatrixError):
        M.set_col_enabled(fw, "XAUUSD", False)
    assert fw == matrix_2x2                           # refusal leaves the roster unchanged


def test_expand_col_stages_new_symbol_disabled_on_every_row(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    added = M.expand_col(fw, "usdjpy")
    assert len(added) == 2                            # one per strategy row
    new = [fw["strategies"][i] for i in added]
    assert all(e["enabled"] is False for e in new)
    assert all(M.col_key(e) == "USDJPY" and e["params"]["genome"]["symbol"] == "USDJPY" for e in new)
    assert M.active_cols(fw) == ["GBPUSD", "EURUSD"]  # staged, not active
    assert M.expand_col(fw, "USDJPY") == []           # idempotent


def test_expand_row_stages_new_strategy_disabled_on_every_column(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    template = cell(BASE_GENOME, "GBPUSD", enabled=True)
    template["params"]["genome"]["sl"] = 1.5          # a genuinely new strategy row
    added = M.expand_row(fw, template)
    assert len(added) == 2                            # one per existing column
    assert all(fw["strategies"][i]["enabled"] is False for i in added)
    assert M.active_rows(fw) == M.active_rows(matrix_2x2)   # no new live row until enabled
    assert M.expand_row(fw, template) == []           # idempotent


def test_expand_refuses_bad_input(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    with pytest.raises(M.MatrixError):
        M.expand_col(fw, "  ")
    with pytest.raises(M.MatrixError):
        M.expand_row(fw, {"type": "seq_engulfing"})
    with pytest.raises(M.MatrixError):
        M.expand_col(fw_with(), "EURUSD")             # no rows to copy from


def test_non_matrix_entries_and_existing_live_entry_are_untouched(matrix_2x2):
    """Mirrors the GBPUSD rule: an enabled entry stays exactly as it was through every helper call."""
    fw = copy.deepcopy(matrix_2x2)
    before_seq = copy.deepcopy(fw["strategies"][0])
    before_gbp_live = copy.deepcopy(fw["strategies"][1])
    M.set_row_enabled(fw, M.row_key(fw["strategies"][1]), False)   # the BASE row, incl. the GBPUSD cell
    M.expand_col(fw, "USDJPY")
    assert fw["strategies"][0] == before_seq
    assert fw["strategies"][1]["enabled"] is False     # only the explicit row switch changed it
    assert {k: v for k, v in fw["strategies"][1].items() if k != "enabled"} == \
        {k: v for k, v in before_gbp_live.items() if k != "enabled"}


def test_expand_col_can_be_limited_to_tested_rows(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    first_row = M.row_key(fw["strategies"][1])
    added = M.expand_col(fw, "usdjpy", rows=[first_row])
    assert len(added) == 1                                   # only the tested strategy gets the new symbol
    assert M.col_key(fw["strategies"][added[0]]) == "USDJPY"
    assert M.row_key(fw["strategies"][added[0]]) == first_row


def test_cloned_cells_keep_the_original_promotion_reason(matrix_2x2):
    fw = copy.deepcopy(matrix_2x2)
    for e in fw["strategies"]:
        e["reason"] = "promoted from discovery run X, rank 1."
    added = M.expand_col(fw, "USDJPY")
    assert len(added) == 2
    assert all(fw["strategies"][i]["reason"] == "promoted from discovery run X, rank 1." for i in added)
    assert all(fw["strategies"][i]["enabled"] is False for i in added)
