"""Drawdown and daily-loss limits. Shared by the live pipeline and the ops (alert-only) pipeline.

The limits measure TRADING results. Deposits and withdrawals are removed first (adjusted_equity), so moving
money into or out of the account cannot trigger the kill switch."""
from __future__ import annotations

from algolab.ops.state import now_utc, read_json, write_json


def adjusted_equity(equity: float, net_deposits: float, base_deposits: float = 0.0) -> float:
    """Equity with money moved in or out SINCE THE BASELINE removed: equity - (net_deposits - base_deposits).

    The baseline is the net deposits when the risk state was first recorded. The account's starting balance is a
    balance deal too, so with a zero baseline the whole starting capital would be removed: a 100000 demo account
    would show adjusted equity 0 and trip the drawdown kill at once."""
    return float(equity) - (float(net_deposits or 0.0) - float(base_deposits or 0.0))


def check_limits(equity: float, r: dict, net_deposits: float = 0.0) -> tuple[bool, str, bool]:
    """Returns (ok, reason, drawdown_breach). The drawdown breach is the caller's cue to engage the
    kill switch and alert. Updates risk.json (peak, the day's starting equity and the deposit baseline).
    `equity` is the raw account equity and `net_deposits` the broker's deposits minus withdrawals."""
    today = now_utc().date().isoformat()
    risk = read_json("risk.json", {}, strict=True)
    base = float(risk["deposits_base"]) if "deposits_base" in risk else float(net_deposits or 0.0)
    equity = adjusted_equity(equity, net_deposits, base)
    peak = max(float(risk.get("peak", equity)), equity)
    day_start = float(risk["day_start"]) if risk.get("day") == today else equity

    if equity <= peak * (1 - r["max_drawdown_kill"]):
        write_json("risk.json", {"peak": peak, "day": today, "day_start": day_start, "deposits_base": base})
        return False, f"max drawdown {r['max_drawdown_kill']:.0%} breached", True

    write_json("risk.json", {"peak": peak, "day": today, "day_start": day_start, "deposits_base": base})
    if equity <= day_start * (1 - r["max_daily_loss"]):
        return False, "daily loss limit reached (paused until next UTC day)", False
    return True, "ok", False
