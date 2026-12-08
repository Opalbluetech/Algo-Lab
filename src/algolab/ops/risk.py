"""Drawdown and daily-loss limits. Shared by the live pipeline and the ops (alert-only) pipeline.

The limits measure TRADING results. Deposits and withdrawals are removed first (adjusted_equity), so moving
money into or out of the account cannot trigger the kill switch."""
from __future__ import annotations

from algolab.ops.state import now_utc, read_json, write_json


def adjusted_equity(equity: float, net_deposits: float) -> float:
    """Equity with money moved in or out removed: equity - (deposits - withdrawals)."""
    return float(equity) - float(net_deposits or 0.0)


def check_limits(equity: float, r: dict, funded: float | None = None) -> tuple[bool, str, bool]:
    """Returns (ok, reason, drawdown_breach). The drawdown breach is the caller's cue to engage the
    kill switch and alert. Updates risk.json (peak and the day's starting equity) in both cases.
    `equity` must already be adjusted with adjusted_equity().

    With `funded` (net deposits above 0), both limits are a percentage of the funded capital: a drop from the
    peak (or from the day's start) of `max_drawdown_kill` (or `max_daily_loss`) times `funded`. The peak of
    trading P&L starts at 0, so an account that has not traded yet is never in breach. Without `funded`, or
    when it is 0 or less, the limits are percentages of the peak and of the day's start (the older rule)."""
    today = now_utc().date().isoformat()
    risk = read_json("risk.json", {}, strict=True)
    peak = max(float(risk.get("peak", equity)), equity)
    day_start = float(risk["day_start"]) if risk.get("day") == today else equity
    use_funded = funded is not None and float(funded) > 0
    base_dd = float(funded) if use_funded else peak
    base_day = float(funded) if use_funded else day_start

    if peak - equity >= r["max_drawdown_kill"] * base_dd:
        return False, f"max drawdown {r['max_drawdown_kill']:.0%} breached", True

    write_json("risk.json", {"peak": peak, "day": today, "day_start": day_start})
    if day_start - equity >= r["max_daily_loss"] * base_day:
        return False, "daily loss limit reached (paused until next UTC day)", False
    return True, "ok", False
