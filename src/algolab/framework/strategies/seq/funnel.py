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

_ACTIVE: Optional["Funnel"] = None


class Funnel:
    def __init__(self) -> None:
        self.gates: Counter = Counter()
        self.blocks: Counter = Counter()

    def as_dict(self) -> dict:
        """Plain ints, so the result can be saved as JSON. Every gate is present, zero when never reached."""
        return {"gates": {g: int(self.gates.get(g, 0)) for g in GATES}, "blocks": dict(sorted(self.blocks.items()))}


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
