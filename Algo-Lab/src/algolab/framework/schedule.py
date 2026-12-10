"""Plan 6.11: the framework cycle runs at the LTF length. A mismatch refuses the cycle (`interval_ltf_mismatch`,
fail closed, nothing is traded).

The scheduler declares its interval through ALGOLAB_CYCLE_MINUTES (set in the systemd unit and the Windows task).
config/framework.json `cycle_interval_minutes` is the expected value. When both are set they must agree, and both
must equal the LTF of every enabled strategy and of `timeframe`. Nothing is checked while the framework is off.
"""
from __future__ import annotations

import os

from algolab.framework.timeframe import TimeFrame

ENV = "ALGOLAB_CYCLE_MINUTES"


class IntervalMismatch(RuntimeError):
    pass


def _ltf_minutes(cfg: dict) -> set[int]:
    names = {cfg["timeframe"]}
    for s in cfg.get("strategies", []):
        if s.get("enabled") and s.get("params", {}).get("ltf"):
            names.add(s["params"]["ltf"])
    return {TimeFrame(n).seconds // 60 for n in names}


def check_interval(cfg: dict, env: dict | None = None) -> None:
    """Raises IntervalMismatch when the cycle interval and the LTF length differ. Returns None when fine."""
    if not cfg.get("enabled"):
        return
    env = os.environ if env is None else env
    declared = env.get(ENV)
    expected = cfg.get("cycle_interval_minutes")
    if expected is None:
        raise IntervalMismatch("interval_ltf_mismatch: cycle_interval_minutes is not set (fail closed)")
    if declared is not None and str(declared).strip() != str(int(expected)):
        raise IntervalMismatch(f"interval_ltf_mismatch: scheduler runs every {declared} min, config expects "
                               f"{expected} min")
    ltfs = _ltf_minutes(cfg)
    if ltfs != {int(expected)}:
        raise IntervalMismatch(f"interval_ltf_mismatch: cycle interval {expected} min, LTF {sorted(ltfs)} min")
