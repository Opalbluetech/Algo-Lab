"""Group children in the position tracker: tracked for reconcile and flatten, never managed per ticket."""
import asyncio

from algolab.live import positions


class FakeAd:
    def __init__(self, live):
        self.live = live
        self.manage_calls = 0

    def positions_by_magic(self, magic):
        return self.live

    def position_tickets(self, magic):
        return {int(p["ticket"]) for p in self.live}


def test_group_child_record_keeps_the_group_and_the_volume():
    rec = positions.new_group_record({"ticket": 101, "symbol": "EURUSD", "side": "BUY", "lots": 0.08,
                                      "group_id": "g1", "fill_price": 1.1000}, strategy="seq_ocl")
    assert rec["group_id"] == "g1" and rec["volume"] == 0.08 and rec["ticket"] == 101


def test_manage_skips_group_children_and_keeps_them_tracked():
    tracked = {"101": positions.new_group_record({"ticket": 101, "symbol": "EURUSD", "lots": 0.08,
                                                  "group_id": "g1", "fill_price": 1.1}, strategy="seq_ocl")}
    ad = FakeAd(live=[{"ticket": 101, "side": 1}])
    events = asyncio.run(positions.manage(ad, tracked, magic=7, deviation=20))
    assert events == [] and "101" in tracked
    assert positions.reconcile(ad, tracked, magic=7) == []     # the broker position is tracked: not an orphan
