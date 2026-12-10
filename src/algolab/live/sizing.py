"""Shared sizing helpers. Both the legacy pipeline and the framework size from a risk budget in the
account currency, so the quote-to-account conversion lives in one place."""
from __future__ import annotations

import math

from algolab.live.adapter import AdapterError


def quote_to_account_rate(ad, symbol: str, account: str) -> float | None:
    """Account currency per 1 unit of the pair's QUOTE currency. None if no conversion pair exists.
    EURUSD on a USD account -> 1.0. USDJPY on a USD account -> 1 / USDJPY mid (JPY quote).
    GBPJPY on a EUR account needs EURJPY; the function tries both directions of account/quote."""
    base, suffix = symbol[:6], symbol[6:]
    quote = base[3:6]
    if quote == account:
        return 1.0
    for pair, invert in ((account + quote, True), (quote + account, False)):
        try:
            t = ad.tick(pair + suffix)
        except AdapterError:
            continue
        mid = (t["bid"] + t["ask"]) / 2
        if mid > 0:
            return 1.0 / mid if invert else mid
    return None


def lots_from_risk(risk_money: float, sl_dist: float, contract_size: float, rate: float,
                   max_lots: float, volume_step: float = 0.01) -> float:
    """Lots so that a stop at sl_dist (price units) risks risk_money in account currency.
    sl_dist * contract_size is the loss per lot in the QUOTE currency; rate converts it to the account."""
    if sl_dist <= 0 or contract_size <= 0 or rate <= 0:
        return 0.0
    risk_per_lot = sl_dist * contract_size * rate
    # Floor with a small epsilon: float division can land just below a whole step (2.9999... for 3.0),
    # and int() would then drop a step. Same rule as framework_runner._snap_volume.
    steps = math.floor(risk_money / risk_per_lot / volume_step + 1e-9)
    return round(min(steps * volume_step, max_lots), 8)


def lots_for_stop(equity: float, risk_fraction: float, stop_distance: float, rate: float, contract_size: float,
                  lot_step: float, min_lot: float, max_lots: float | None = None) -> tuple[float, str | None]:
    """Plan 6.4 sizing for the seq_* strategies. Returns (lots, reason). reason is None when lots are valid.

    risk_account = equity x risk_fraction (account currency)
    units        = floor(risk_account / (stop_distance x rate))        (base units)
    lots         = floor(units / contract_size / lot_step) x lot_step  (round DOWN, never up)

    Refused (lots 0.0, a reason) when inputs are not positive, or when the result is below min_lot. The same
    function is used by the replay and the live bot, through make_sizer."""
    if not (equity > 0 and risk_fraction > 0 and stop_distance > 0 and rate > 0
            and contract_size > 0 and lot_step > 0):
        return 0.0, "invalid sizing inputs"
    risk_account = equity * risk_fraction
    units = math.floor(risk_account / (stop_distance * rate) + 1e-9)
    lots = math.floor(units / contract_size / lot_step + 1e-9) * lot_step
    if max_lots is not None:
        cap = math.floor(max_lots / lot_step + 1e-9) * lot_step
        lots = min(lots, cap)
    lots = round(lots, 8)
    if lots < min_lot - 1e-12:
        return 0.0, "below_min_lot"
    return lots, None


def matrix_risk_factor(active_slots: int, enabled: bool = True) -> float:
    """Per-trade risk multiplier for the N x M matrix (docs/DISCOVERY_MATRIX_PLAN.md section 6).

    base_risk / sqrt(active_matrix_slots) when more than one slot is live, so concurrent fills on correlated
    symbols stay inside the prop drawdown limits. One slot or none (for example the single live GBPUSD entry)
    keeps 1.0, so single-entry sizing is unchanged. enabled=False (risk.json matrix_risk_scaling) also gives 1.0."""
    if not enabled or active_slots <= 1:
        return 1.0
    return 1.0 / math.sqrt(active_slots)


def scaled_lots(equity: float, base_fraction: float, risk_per_lot: float, max_lots: float, info: dict,
                factor: float = 1.0) -> tuple[float, str | None]:
    """Lots for a discovered entry at risk = equity x base_fraction x factor. Returns (lots, skip_reason).

    Lots round DOWN to the broker's volume step and are capped at the broker's max. When the factor reduces the
    risk and the result is below the broker's minimum lot, the trade is skipped, not bumped up to the minimum:
    a minimum-lot order would exceed the scaled risk budget. With factor 1.0 this is the existing sizing exactly."""
    step = float(info.get("volume_step") or 0.01)
    vmin = float(info.get("volume_min") or step)
    vmax = float(info.get("volume_max") or max_lots)
    if not (equity > 0 and base_fraction > 0 and risk_per_lot > 0 and max_lots > 0 and factor > 0):
        return 0.0, "invalid sizing inputs"
    raw = min(equity * base_fraction * factor / risk_per_lot, max_lots)
    lots = round(min(math.floor(raw / step + 1e-9) * step, vmax), 8)
    if factor < 1.0 and lots < vmin:
        return 0.0, "below_min_lot after matrix risk scaling"
    return lots, None
