"""Proportional risk scaling for the N x M matrix (live/sizing.py, config/risk.json matrix_risk_scaling).

Pure functions and in-memory dicts only. Reads config/risk.json (read-only); never writes config/ or state/."""
import copy
import json
import math

import pytest

from algolab.framework import matrix as M
from algolab.framework.personal import PersonalError, PersonalRules, coerce, TYPES
from algolab.live.sizing import matrix_risk_factor, scaled_lots
from algolab.profile import ROOT

INFO = {"volume_step": 0.01, "volume_min": 0.01, "volume_max": 100.0}
BASE = 0.01          # framework risk_per_trade used in these tests (1 % of equity)
EQUITY = 10_000.0
RISK_PER_LOT = 100.0  # account money lost per lot at the stop


def _matrix(rows: int, cols: int):
    """A fully enabled rows x cols matrix of discovered cells (rows differ by stop distance)."""
    base = {"fam": "hm_cross", "p": {"rsi_n": 6, "ema_n": 4, "inv": 1}, "flt": "none", "fp": {},
            "hold": 500, "dir": 1, "ltf": "M15", "mtf": "H4", "htf": "H1",
            "mflt": "none", "mfp": {}, "hflt": "none", "hfp": {}}
    strategies = []
    for r in range(rows):
        for c in range(cols):
            g = {**base, "sl": 1.0 + 0.1 * r, "tp": 2.0, "symbol": f"SYM{c}"}
            strategies.append({"type": "discovered", "enabled": True,
                               "params": {"timeframe": "M15", "mtf": "H4", "htf": "H1",
                                          "only_symbol": f"SYM{c}", "genome": g}})
    return {"strategies": strategies}


# ---- the factor: 0, 1, 4, 25 slots -----------------------------------------------------------------

@pytest.mark.parametrize("slots, expected", [(0, 1.0), (1, 1.0), (4, 0.5), (25, 0.2)])
def test_factor_is_inverse_sqrt_of_active_slots(slots, expected):
    assert matrix_risk_factor(slots) == pytest.approx(expected)


def test_factor_is_one_when_scaling_is_switched_off():
    assert matrix_risk_factor(25, enabled=False) == 1.0


def test_factor_for_real_matrix_counts_only_enabled_cells():
    fw = _matrix(5, 5)
    assert M.active_slots(fw) == 25
    assert matrix_risk_factor(M.active_slots(fw)) == pytest.approx(0.2)
    # Switch off one symbol across all 5 strategies: 5 x 4 = 20 live slots.
    M.set_col_enabled(fw, "SYM0", False)
    assert M.active_slots(fw) == 20
    assert matrix_risk_factor(M.active_slots(fw)) == pytest.approx(1 / math.sqrt(20))
    # Empty roster: zero slots, factor 1.0.
    empty = copy.deepcopy(fw)
    for c in ("SYM1", "SYM2", "SYM3", "SYM4"):
        M.set_col_enabled(empty, c, False)
    assert M.active_slots(empty) == 0 and matrix_risk_factor(0) == 1.0


def test_single_active_entry_keeps_the_unscaled_lots():
    """The current live setup (one enabled GBPUSD entry): sizing must be exactly what it was before scaling."""
    fw = _matrix(1, 1)
    factor = matrix_risk_factor(M.active_slots(fw))
    assert factor == 1.0
    lots, why = scaled_lots(EQUITY, BASE, RISK_PER_LOT, 50.0, INFO, factor)
    assert why is None and lots == pytest.approx(1.0)      # 10000 x 1 % / 100 = 1.0 lot


# ---- lots: scaling, snapping, flooring at the broker minimum ----------------------------------------

def test_scaled_lots_follow_the_factor():
    base_lots, _ = scaled_lots(EQUITY, BASE, RISK_PER_LOT, 50.0, INFO, 1.0)
    four, why4 = scaled_lots(EQUITY, BASE, RISK_PER_LOT, 50.0, INFO, matrix_risk_factor(4))
    twenty_five, why25 = scaled_lots(EQUITY, BASE, RISK_PER_LOT, 50.0, INFO, matrix_risk_factor(25))
    assert why4 is None and why25 is None
    assert four == pytest.approx(base_lots * 0.5)           # 0.5 lots
    assert twenty_five == pytest.approx(base_lots * 0.2)    # 0.2 lots


def test_scaled_lots_round_down_to_the_volume_step():
    info = {"volume_step": 0.1, "volume_min": 0.1, "volume_max": 100.0}
    lots, why = scaled_lots(EQUITY, BASE, RISK_PER_LOT, 50.0, info, 1.0)
    assert why is None and lots == pytest.approx(1.0)
    odd = {"volume_step": 0.1, "volume_min": 0.1, "volume_max": 100.0}
    lots, _ = scaled_lots(2700.0, BASE, RISK_PER_LOT, 50.0, odd, matrix_risk_factor(4))   # raw 0.135
    assert lots == pytest.approx(0.1)                       # never rounds up past the risk budget


def test_scaled_lots_below_the_broker_minimum_are_skipped_not_bumped_up():
    """25 slots on a small account: 0.02 lots after scaling, minimum lot 0.05. Skip, do not order 0.05."""
    info = {"volume_step": 0.01, "volume_min": 0.05, "volume_max": 100.0}
    lots, why = scaled_lots(1000.0, BASE, RISK_PER_LOT, 50.0, info, matrix_risk_factor(25))
    assert lots == 0.0 and why is not None and "below_min_lot" in why


def test_unscaled_lots_below_minimum_keep_the_existing_behaviour():
    """Factor 1.0 must not add a new skip: the sizing is exactly the old _snap_volume result."""
    info = {"volume_step": 0.01, "volume_min": 0.05, "volume_max": 100.0}
    lots, why = scaled_lots(1000.0, BASE, RISK_PER_LOT, 50.0, info, 1.0)
    assert why is None and lots == pytest.approx(0.1)


def test_broker_max_and_framework_max_lots_still_cap():
    lots, _ = scaled_lots(EQUITY, BASE, RISK_PER_LOT, 50.0, {"volume_step": 0.01, "volume_max": 0.3}, 1.0)
    assert lots == pytest.approx(0.3)
    lots, _ = scaled_lots(EQUITY * 10, BASE, RISK_PER_LOT, 0.5, INFO, 1.0)
    assert lots == pytest.approx(0.5)


def test_invalid_inputs_refuse_with_a_reason():
    assert scaled_lots(0.0, BASE, RISK_PER_LOT, 50.0, INFO, 1.0) == (0.0, "invalid sizing inputs")
    assert scaled_lots(EQUITY, BASE, RISK_PER_LOT, 50.0, INFO, 0.0)[1] == "invalid sizing inputs"


# ---- config/risk.json flag ---------------------------------------------------------------------------

def test_shipped_risk_json_has_the_flag_on_and_loads():
    raw = json.loads((ROOT / "config" / "risk.json").read_text(encoding="utf-8"))
    assert raw["matrix_risk_scaling"] is True
    rules = PersonalRules.from_dict(raw)
    assert rules.matrix_risk_scaling is True


def test_flag_is_a_boolean_in_the_personal_editor():
    assert TYPES["matrix_risk_scaling"] is bool
    assert coerce("matrix_risk_scaling", "false") is False
    assert coerce("matrix_risk_scaling", True) is True
    with pytest.raises(PersonalError, match="true or false"):
        coerce("matrix_risk_scaling", "maybe")
    with pytest.raises(PersonalError, match="true or false"):
        coerce("matrix_risk_scaling", 1)


def test_older_risk_json_without_the_flag_defaults_to_scaling_on():
    raw = json.loads((ROOT / "config" / "risk.json").read_text(encoding="utf-8"))
    raw.pop("matrix_risk_scaling")
    assert PersonalRules.from_dict(raw).matrix_risk_scaling is True    # the conservative default
