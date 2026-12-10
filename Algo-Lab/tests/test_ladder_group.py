"""One position group per MTF cycle (plan 6.6): weighted average, shared HTF stop, breakeven and trail on the
group average, target closes the group, stop-out closes all and cancels unfilled children, no exit rule means
no group (fail closed)."""
import pytest

from algolab.framework.protect import Protection
from algolab.framework.strategies.ladder.group import PositionGroup


def group(target_rr=2.0, htf_low=1.0950, p=None):
    return PositionGroup(group_id="g1", symbol="EURUSD", htf_low=htf_low,
                         protection=p or Protection(breakeven_rr=1.5, atr_multiplier=2.0, atr_trail_enabled=True),
                         target_rr=target_rr, pip=0.0001)


def test_average_entry_is_the_quantity_weighted_mean_of_filled_children():
    g = group()
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    g.add_fill(ticket=2, lots=0.30, price=1.1040)
    assert g.open_lots == pytest.approx(0.40)
    assert g.average_entry == pytest.approx(1.1030)               # (0.10 x 1.1000 + 0.30 x 1.1040) / 0.40


def test_stop_is_the_htf_low_until_breakeven_and_conservative_touches_do_not_move_it():
    g = group()
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    assert g.stop == pytest.approx(1.0950)
    g.on_closed_bar(high=1.1010, close=1.1005, atr=0.0020)        # below breakeven
    assert g.stop == pytest.approx(1.0950)


def test_breakeven_arms_at_breakeven_rr_of_the_group_average():
    g = group()
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    # R = average - HTF L = 0.0050; breakeven at 1.5 R = 1.1075
    assert g.be_trigger == pytest.approx(1.1075)
    g.on_closed_bar(high=1.1074, close=1.1070, atr=0.0020)
    assert g.be_armed is False
    g.on_closed_bar(high=1.1075, close=1.1072, atr=0.0020)
    assert g.be_armed is True and g.stop >= g.average_entry


def test_trail_moves_only_after_breakeven():
    g = group()
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    g.on_closed_bar(high=1.1060, close=1.1058, atr=0.0020)        # not armed: no trail
    assert g.trail is None
    g.on_closed_bar(high=1.1080, close=1.1078, atr=0.0020)        # arms breakeven
    g.on_closed_bar(high=1.1090, close=1.1085, atr=0.0020)        # now the trail runs on the group
    assert g.trail is not None and g.trail == pytest.approx(1.1085 - 2.0 * 0.0020)


def test_trail_never_moves_down():
    g = group()
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    g.on_closed_bar(high=1.1080, close=1.1078, atr=0.0020)
    g.on_closed_bar(high=1.1100, close=1.1095, atr=0.0020)
    high_trail = g.trail
    g.on_closed_bar(high=1.1085, close=1.1083, atr=0.0040)        # wider ATR would lower the trail
    assert g.trail == pytest.approx(high_trail)


def test_target_closes_the_group_intrabar():
    g = group(target_rr=2.0)
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    assert g.target == pytest.approx(1.1000 + 2.0 * 0.0050)       # 1.1100
    assert g.intrabar_exit(high=1.1099, low=1.0990) is None
    assert g.intrabar_exit(high=1.1100, low=1.0990) == "TP"


def test_stop_out_closes_all_children_and_cancels_unfilled():
    g = group()
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    g.add_fill(ticket=2, lots=0.05, price=1.1010)
    g.request(0.20)                                               # two children still pending
    result = g.on_closed_bar(high=1.0960, close=1.0949, atr=0.0020)
    assert result == "SL"
    assert g.closed_lots == pytest.approx(0.15)
    assert g.cancelled_lots == pytest.approx(0.20)


def test_no_exit_rule_means_no_group_fail_closed():
    with pytest.raises(ValueError):
        PositionGroup(group_id="g2", symbol="EURUSD", htf_low=1.0950,
                      protection=Protection(atr_trail_enabled=False), target_rr=None)


def test_null_target_rr_uses_the_trail_as_the_exit():
    g = PositionGroup(group_id="g3", symbol="EURUSD", htf_low=1.0950,
                      protection=Protection(atr_trail_enabled=True), target_rr=None)
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    assert g.target is None                                       # trail is the exit when target_rr is null


def test_group_round_trips_through_its_dict_with_the_exit_state_intact():
    g = group()
    g.add_fill(ticket=1, lots=0.10, price=1.1000)
    g.add_fill(ticket=2, lots=0.30, price=1.1040)
    # average 1.1030, R = 0.0080, breakeven at 1.1150
    g.on_closed_bar(high=1.1160, close=1.1158, atr=0.0020)     # arms breakeven
    g.on_closed_bar(high=1.1170, close=1.1165, atr=0.0020)     # trail runs
    back = PositionGroup.from_dict(g.to_dict())
    assert back.open_lots == pytest.approx(g.open_lots)
    assert back.average_entry == pytest.approx(g.average_entry)
    assert back.be_armed is True and back.stop == pytest.approx(g.stop)
    assert back.trail == pytest.approx(g.trail)
    assert [c.ticket for c in back.children] == [1, 2]
    assert back.to_dict() == g.to_dict()
