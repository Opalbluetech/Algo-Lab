"""MTF entry-tier exit rule. Aggressive MTF entries close only at the fixed RR target (no breakeven, no trail).
Conservative MTF entries use the bot-managed trail. The soft stop (HTF low) applies to both. Missing exit inputs
refuse the order before any broker action (fail closed)."""
import dataclasses

import pytest

from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import (EXIT_FIXED_RR, EXIT_LEGACY, EXIT_TRAIL, PositionGroup)
from algolab.framework.strategies.seq import ladder_feed as LF
from algolab.framework.strategies.seq.strategies import SeqStrategy


def group(mode, target_rr, trail=True, htf_low=1.09, avg=1.10):
    g = PositionGroup(group_id="g", symbol="EURUSD", htf_low=htf_low,
                      protection=Protection(atr_trail_enabled=trail, atr_multiplier=2.0, breakeven_rr=1.0,
                                            round_trip_cost_pips=None, round_trip_cost_pct=0.0),
                      target_rr=target_rr, pip=0.0001, ltf="M1", exit_mode=mode)
    g.add_fill(ticket=1, lots=0.1, price=avg, stop=htf_low)
    return g


# ---- exit behaviour of the group ----

def test_fixed_rr_closes_at_the_target_and_never_trails():
    g = group(EXIT_FIXED_RR, target_rr=2.0)                 # R = 0.01, target = 1.12
    assert g.target == pytest.approx(1.12)
    # a bar that rises past the breakeven level (1.11) must NOT arm breakeven or set a trail
    assert g.on_closed_bar(high=1.115, close=1.114, atr=0.001) is None
    assert g.be_armed is False and g.trail is None and g.stop == pytest.approx(1.09)
    assert g.intrabar_exit(high=1.121, low=1.11) == "TP"


def test_fixed_rr_still_stops_out_at_the_soft_stop():
    g = group(EXIT_FIXED_RR, target_rr=2.0)
    assert g.on_closed_bar(high=1.10, close=1.085, atr=0.001) == "SL"


def test_trail_group_has_no_fixed_target_and_trails_after_breakeven():
    g = group(EXIT_TRAIL, target_rr=None)
    assert g.target is None
    assert g.intrabar_exit(high=1.5, low=1.1) is None         # no target: a high never closes it
    assert g.on_closed_bar(high=1.112, close=1.111, atr=0.001) is None   # arms breakeven (trigger 1.11)
    assert g.be_armed is True
    g.on_closed_bar(high=1.113, close=1.112, atr=0.001)
    assert g.trail is not None and g.trail > g.stop
    assert g.on_closed_bar(high=1.112, close=g.trail - 1e-6, atr=0.001) == "TRAIL"


def test_fixed_rr_without_a_target_is_refused_at_construction():
    with pytest.raises(ValueError, match="fixed-RR"):
        group(EXIT_FIXED_RR, target_rr=None)


def test_trail_without_the_trail_enabled_is_refused_at_construction():
    with pytest.raises(ValueError, match="trail"):
        group(EXIT_TRAIL, target_rr=None, trail=False)


def test_exit_mode_survives_persistence_and_old_records_are_legacy():
    g = group(EXIT_FIXED_RR, target_rr=2.0)
    back = PositionGroup.from_dict(g.to_dict())
    assert back.exit_mode == EXIT_FIXED_RR
    old = g.to_dict()
    old.pop("exit_mode")
    assert PositionGroup.from_dict(old).exit_mode == EXIT_LEGACY


# ---- the tier and its exit check in the ladder feed ----

class _Ctx:
    def __init__(self, stage):
        self.context = ((stage, 1, 0.1), None, "leaf_aggressive")


def test_the_tier_is_the_mtf_stage_of_the_touch():
    assert LF._mtf_tier(_Ctx("aggressive")) == "aggressive"
    assert LF._mtf_tier(_Ctx("conservative")) == "conservative"
    assert LF._mtf_tier(type("D", (), {"context": ()})()) is None


def test_exit_rule_check_is_fail_closed():
    assert LF._exit_rule_configured("aggressive", 2.0, True) is True
    assert LF._exit_rule_configured("aggressive", None, True) is False     # no target: refused
    assert LF._exit_rule_configured("conservative", None, True) is True
    assert LF._exit_rule_configured("conservative", None, False) is False  # no trail: refused


# ---- the seq ladder path: an aggressive entry needs a target ----

def test_aggressive_entries_are_not_placed_without_a_target(monkeypatch):
    import test_seq_strategies as T                                  # the seeded ladder case
    monkeypatch.setattr(SeqStrategy, "hm_confirms", lambda self, side, mtf: True)
    frames_, _ = T.ladder_case("egpattern_open")
    if frames_ is None:
        pytest.skip("no seeded touch")
    s = T.ladder_strat("seq_engulfing")
    s.ladder = dataclasses.replace(s.ladder, target_rr=2.0)
    placed = s.signal_frames(frames_)
    assert placed and all(o["tier"] == "aggressive" and o["group_id"].endswith("|aggressive") for o in placed)
    s.ladder = dataclasses.replace(s.ladder, target_rr=None)
    assert s.signal_frames(frames_) == []                            # refused before any broker action
