"""Plan 6.9: owner-run smoke test on the MT5 DEMO account. Reads only: no order is placed. Skipped by default.
Run on the Windows machine with the demo terminal logged in:  ALGOLAB_DEMO=1 pytest -m demo"""
import asyncio
import os

import pytest

pytestmark = pytest.mark.demo


@pytest.mark.skipif(os.environ.get("ALGOLAB_DEMO") != "1", reason="owner-run demo smoke test (set ALGOLAB_DEMO=1)")
def test_demo_account_reads_spec_tick_and_bars():
    from algolab.live.adapter import Mt5Adapter

    async def go():
        async with Mt5Adapter() as ad:
            spec = ad.symbol_info("EURUSD")
            assert spec["trade_mode"] is not None, "symbol trade_mode missing (fail closed)"
            assert spec["volume_min"] > 0 and spec["volume_step"] > 0
            tick = ad.tick("EURUSD")
            assert 0 < tick["bid"] < tick["ask"]
            bars = await ad.candles("EURUSD", "M5", 50)
            assert len(bars) > 0
            assert ad.free_margin() is not None
    asyncio.run(go())
