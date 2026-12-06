"""The entry gate's warm-up counts setups, not orders. A ladder fills several children for one setup (same
group_id); those children must count once. Rows written before the setup key existed count one per ticket."""
import pytest

from algolab.ops import journal


@pytest.fixture
def jdir(tmp_path, monkeypatch):
    monkeypatch.setattr(journal, "STATE_DIR", tmp_path)
    return tmp_path


def _open(ticket, setup=None):
    journal.record_open(source="framework", strategy="seq_ocl", symbol="EURUSD", side="BUY", ticket=ticket,
                        lots=0.1, entry=1.10, sl=1.09, tp=None, setup=setup)


def test_ladder_children_of_one_setup_count_as_one_warm_up_entry(jdir):
    cfg = {"enabled": True, "min_trades": 30, "warmup_entries": 2, "window": 60, "min_lower_bound": 0.25}
    for t in (1, 2, 3):                                  # three children, one setup
        _open(t, setup="seq_ocl|EURUSD|g1")
    ok, why = journal.entry_gate(cfg)
    assert ok, why                                       # 1 setup < 2: still warming up
    assert "1/2" in why


def test_the_warm_up_closes_after_warmup_entries_distinct_setups(jdir):
    cfg = {"enabled": True, "min_trades": 30, "warmup_entries": 2, "window": 60, "min_lower_bound": 0.25}
    for t in (1, 2, 3):
        _open(t, setup="seq_ocl|EURUSD|g1")
    _open(4, setup="seq_ocl|EURUSD|g2")
    ok, why = journal.entry_gate(cfg)
    assert not ok, why                                   # 2 setups == warmup_entries: gate closes


def test_rows_without_a_setup_still_count_one_per_ticket(jdir):
    """Plain strategies and rows written by the older code: unchanged behaviour."""
    cfg = {"enabled": True, "min_trades": 30, "warmup_entries": 2, "window": 60, "min_lower_bound": 0.25}
    _open(1)
    _open(2)
    ok, why = journal.entry_gate(cfg)
    assert not ok, why


def test_the_setup_key_is_written_to_the_open_row(jdir):
    _open(5, setup="seq_ocl|EURUSD|g9")
    row = journal.read()[-1]
    assert row["setup"] == "seq_ocl|EURUSD|g9" and row["kind"] == "open"
