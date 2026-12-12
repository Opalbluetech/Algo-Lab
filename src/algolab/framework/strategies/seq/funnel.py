"""Gate-funnel counters for the seq_* evaluation path.

Counts how many closed bars pass each gate, in the order the code evaluates them, and why candidates are blocked.
Counting is a side effect only: it never changes a decision.

Off by default: hit() and block() do nothing unless a replay wraps its run in collect(). The live path never does,
so it pays one None check per gate. Each process has its own active collector, so a process pool gives each
replay its own counts."""
from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from typing import Iterator, Optional

# Gates in the order the code evaluates them for one closed bar (MTF setup and HM run before the HTF sweep check).
GATES = ("bars_evaluated", "mtf_setup_ok", "mtf_hm_ok", "htf_sweep_ok", "ltf_trigger_ok", "risk_rr_ok",
         "orders_emitted")

# Sub-stage counters: each counts the bars (or closed group exits) where that condition held. They are not a
# chain, so they are reported on their own and never feed the "dropped" arithmetic of GATES.
#   MTF / HTF: the conservative MTF touch, and the conservative touch that also has the HTF sweep.
#   LTF: the pattern formed on the newest bar, the aggressive trigger, any level touch on the newest bar.
#   Exits: how each group closed (aggressive target, conservative trail in profit, HTF stop-out).
SUBSTAGES = ("htf_swing_found", "mtf_conservative_touch", "mtf_conservative_touch_htf_ocl", "ltf_window_checked",
             "ltf_pattern_found", "ltf_duplicate_or_cooldown_blocked", "ltf_aggressive_trigger", "ltf_level_touched",
             "mtf_aggressive_ocl_1", "mtf_aggressive_ocl_2", "mtf_aggressive_ocl_3",
             "mtf_conservative_ocl_1", "mtf_conservative_ocl_2",
             "aggressive_target_hit", "conservative_trailed_target_hit", "stopout_htf_ocl")

_ACTIVE: Optional["Funnel"] = None


class Funnel:
    def __init__(self) -> None:
        self.gates: Counter = Counter()
        self.blocks: Counter = Counter()

    def as_dict(self) -> dict:
        """Plain ints, so the result can be saved as JSON. Every gate and sub-stage is present, zero when never reached."""
        return {"gates": {g: int(self.gates.get(g, 0)) for g in GATES},
                "substages": {s: int(self.gates.get(s, 0)) for s in SUBSTAGES},
                "blocks": dict(sorted(self.blocks.items()))}


def active() -> bool:
    """True inside collect(). Lets a caller skip building a count's inputs when nothing is collecting."""
    return _ACTIVE is not None


def hit(gate: str, n: int = 1) -> None:
    if _ACTIVE is not None:
        _ACTIVE.gates[gate] += n


def block(reason: str) -> None:
    if _ACTIVE is not None:
        _ACTIVE.blocks[reason] += 1


@contextmanager
def collect() -> Iterator[Funnel]:
    """Count every gate and block inside the block. Nesting restores the outer collector on exit."""
    global _ACTIVE
    prev, _ACTIVE = _ACTIVE, Funnel()
    try:
        yield _ACTIVE
    finally:
        _ACTIVE = prev
