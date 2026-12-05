"""Strategy base classes and the plugin registry.

Legacy strategies (scalp, ocl, ocl_sell_fail, ocl_inverse, engulfing_ocl, engulfing) were retired in
Phase 1 and live in retired/. New strategies are added as seq_* modules (Phase 4 onward).

    base.py               Strategy (single-timeframe base)
    multi.py              MultiTimeframeStrategy (HTF + LTF base)
    engulfing_strategy.py engulfing(), fib_entry_level(), DEFAULT_MIN_BODY_PCT (helpers, no strategy class)
    indicators/           shared indicator math (hm.py: the ONE Hilega-Milega)
"""
from algolab.framework.strategies.base import Strategy
from algolab.framework.strategies.multi import MultiTimeframeStrategy

__all__ = ["Strategy", "MultiTimeframeStrategy"]
