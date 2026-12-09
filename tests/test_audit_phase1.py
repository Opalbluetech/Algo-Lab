"""Audit phase 1 (replay audit A1, A2).

A1: the ladder breakeven floor used round_trip_cost_pct = 0.20 (percent of price), about 22 pips on EURUSD.
    The framework config now sets protect.round_trip_cost_pips, so the floor is about 2.5 pips.
A2: a corrupt framework_groups.json loaded as empty, so open groups lost their exit management and the next save
    overwrote the file. It now raises StateCorrupt (fail closed)."""
import json
from pathlib import Path

import pytest

from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import Child, PositionGroup
from algolab.framework.symbol import ForexSymbol
from algolab.live import groups as groupstore
from algolab.ops import state as S
from algolab.ops.state import StateCorrupt

ROOT = Path(__file__).resolve().parents[1]


def strict_read(name, default):
    return S.read_json(name, default, strict=True)


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "STATE_DIR", tmp_path)
    return tmp_path


def _framework_protection() -> Protection:
    cfg = json.loads((ROOT / "config" / "framework.json").read_text())
    return Protection.from_dict(cfg.get("protect", {}))


def test_a1_config_sets_forex_round_trip_cost_in_pips():
    p = _framework_protection()
    assert p.round_trip_cost_pips == 2.5
    assert p.round_trip_cost_pips is not None


def test_a1_breakeven_floor_is_about_2_5_pips_on_eurusd_not_22():
    sym = ForexSymbol("EURUSD")
    g = PositionGroup(group_id="s|EURUSD|1", symbol="EURUSD", htf_low=1.0950,
                      protection=_framework_protection(), pip=sym.pip, ltf="M1",
                      children=[Child(ticket=1, lots=0.1, price=1.1000)])
    floor = g._be_floor()
    assert abs(floor - (1.1000 + 2.5 * 0.0001)) < 1e-9
    assert floor - 1.1000 < 0.001  # the old 0.20 %-of-price setting gave +0.0022


def test_a2_corrupt_groups_file_raises_and_is_not_overwritten(state_dir):
    path = state_dir / groupstore.GROUPS_STATE
    corrupt = '{"strategy|EURUSD|1": {"symbol": "EUR'
    path.write_text(corrupt)
    with pytest.raises(StateCorrupt):
        groupstore.load(strict_read)
    assert path.read_text() == corrupt


def test_a2_missing_groups_file_loads_as_empty(state_dir):
    assert groupstore.load(strict_read) == {}
