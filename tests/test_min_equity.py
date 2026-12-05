import pytest

from algolab.live.min_equity import min_equity, stop_percentile, table


def test_min_equity_is_lot_times_contract_times_rate_times_stop_over_risk():
    # the worked example: 0.01 lot x 100,000 x 1.0 x 0.0050 stop = 5 USD at risk; 5 / 0.004 = 1,250
    assert min_equity(0.01, 100_000, 1.0, 0.0050, 0.004) == pytest.approx(1250.0)


def test_wider_stop_needs_more_equity():
    assert min_equity(0.01, 100_000, 1.0, 0.0100, 0.004) == pytest.approx(2500.0)


@pytest.mark.parametrize("bad", [None, 0, -1, float("nan"), float("inf")])
def test_any_missing_or_bad_input_gives_no_figure(bad):
    assert min_equity(bad, 100_000, 1.0, 0.005, 0.004) is None
    assert min_equity(0.01, 100_000, 1.0, bad, 0.004) is None


def test_percentile_of_no_valid_stops_is_none():
    assert stop_percentile([]) is None
    assert stop_percentile([None, 0.0, -0.1, float("nan")]) is None


def test_percentile_uses_the_upper_tail_so_wide_stops_count():
    stops = [0.0010] * 90 + [0.0100] * 10        # 10 % of stops are wide
    # linear interpolation: rank 0.9 x 99 = 89.1, between 0.0010 (index 89) and 0.0100 (index 90)
    assert stop_percentile(stops, 90) == pytest.approx(0.0019)
    assert stop_percentile(stops, 95) > stop_percentile(stops, 90)


def test_table_sorts_by_equity_and_marks_rows_it_cannot_fill():
    specs = {"EURUSD": {"min_lot": 0.01, "contract_size": 100_000, "rate": 1.0},
             "GBPUSD": {"min_lot": 0.01, "contract_size": 100_000, "rate": 1.0},
             "USDJPY": {"min_lot": 0.01, "contract_size": 100_000, "rate": None}}
    stops = {"EURUSD": [0.0050] * 10, "GBPUSD": [0.0100] * 10, "USDJPY": [0.5] * 10}
    rows = table(specs, stops, 0.004)
    assert [r["symbol"] for r in rows] == ["EURUSD", "GBPUSD", "USDJPY"]
    assert rows[0]["min_equity"] == pytest.approx(1250.0)
    assert rows[2]["min_equity"] is None and rows[2]["reason"].startswith("missing broker spec")


def test_table_marks_a_symbol_without_history():
    specs = {"EURUSD": {"min_lot": 0.01, "contract_size": 100_000, "rate": 1.0}}
    rows = table(specs, {}, 0.004)
    assert rows[0]["min_equity"] is None and rows[0]["reason"] == "no historical stops"
