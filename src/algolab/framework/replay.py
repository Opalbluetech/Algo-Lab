"""Replay: runs the LIVE framework code path over historical bars with a simulated broker.

SimBroker implements the adapter methods the framework calls (tick, symbol_info, account_currency,
positions_by_magic, market_order, close_position, open_positions, candles). It is NOT MT5: fills, spread
and commission are simplified. What it exercises for real is run_framework(): the sizer, the prop gate,
Bot dedupe, the position manager and state persistence.

Bar ordering per LTF bar i (decision at its open), the same as the backtest and the live cycle:
  1. broker-side exits during bar i-1 (disaster stop, target), from bar i-1's high and low;
  2. run_framework at the open of bar i: manage closed bars through i-1, prop rules, entries.
"""
from __future__ import annotations

import pandas as pd

from algolab.live.adapter import AdapterError
from algolab.framework.prop import PropGuard  # noqa: F401  (re-exported type for callers)

CONTRACT = 100000.0


class SimBroker:
    def __init__(self, data: dict[str, dict[str, pd.DataFrame]], index: pd.DatetimeIndex,
                 spreads: dict[str, float], balance: float, ltf: str = "M5",
                 commission_per_lot: float = 3.5):
        self.data = data                  # symbol -> {"M5": df, "M15": df}, all on the same LTF index
        self.index = index
        self.spreads = spreads
        self.ltf = ltf
        self.start_balance = float(balance)
        self.balance = float(balance)
        self.commission = commission_per_lot
        self.i = 0
        self.now = index[0]
        self.positions: dict[int, dict] = {}
        self.trades: list[dict] = []
        self.orders: list[dict] = []
        self._ticket = 1000
        for sym in self.data:                         # fail closed: refuse a run that cannot convert P&L
            try:
                self._conversion_pair(sym)
            except AdapterError as e:
                raise ValueError(f"replay has no conversion to USD for {sym}: {e}") from e

    # ---- time ----
    def set_index(self, i: int) -> None:
        self.i = i
        self.now = self.index[i]

    def _ohlc(self, sym: str, tf: str, j: int) -> tuple[float, float, float, float]:
        r = self.data[sym][tf].iloc[j]
        return float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"])

    def _mid(self, sym: str) -> float:
        return self._ohlc(sym, self.ltf, self.i)[0]

    def _conversion_pair(self, sym: str) -> tuple[str, bool] | None:
        """The bar series that converts the quote currency of sym to USD, and whether it is quoted USD-first
        (USDCAD: invert). None for a USD quote. Only the pairs in the replay data are used (audit A9)."""
        quote = sym[3:6]
        if quote == "USD":
            return None
        for pair, invert in ((f"USD{quote}", True), (f"{quote}USD", False)):
            if pair in self.data and self.ltf in self.data[pair]:
                return pair, invert
        raise AdapterError(f"no USD conversion for quote {quote}: add USD{quote} or {quote}USD to the replay symbols")

    def rate(self, sym: str) -> float:
        """Account currency (USD) per unit of the pair's quote currency, at the current bar."""
        conv = self._conversion_pair(sym)
        if conv is None:
            return 1.0
        pair, invert = conv
        mid = self._mid(pair)
        return 1.0 / mid if invert else mid

    # ---- adapter surface used by the framework ----
    def pending_orders_by_magic(self, magic: int) -> list[dict]:
        """The simulated broker has no pending orders: the replay enters at market only (audit C3)."""
        return []

    def tick(self, symbol: str) -> dict:
        mid = self._mid(symbol)
        half = self.spreads[symbol] / 2
        return {"bid": mid - half, "ask": mid + half}

    def symbol_info(self, symbol: str) -> dict:
        # The replay models an open session on every symbol (4 = full trading). Weekend cut-offs are in prop.py.
        return {"contract_size": CONTRACT, "volume_min": 0.01, "volume_step": 0.01, "volume_max": 100.0,
                "digits": 3 if symbol[3:6] == "JPY" else 5, "trade_mode": 4}

    def account_currency(self) -> str:
        return "USD"

    async def open_positions(self) -> int:
        return len(self.positions)

    def positions_by_magic(self, magic: int) -> list[dict]:
        return [dict(p) for p in self.positions.values() if p["magic"] == int(magic)]

    async def candles(self, symbol: str, tf_name: str, count: int) -> pd.DataFrame:
        """Closed bars plus a forming row. The forming row carries only its OPEN, so no future data leaks."""
        df = self.data[symbol][tf_name]
        pos = self.i if tf_name == self.ltf else df.index.searchsorted(self.now, side="right") - 1
        if pos < 0:
            raise AdapterError(f"no {tf_name} bar for {symbol} at {self.now}")
        # Copy only the window the caller reads, not the whole history (audit A12: this copy was the replay's
        # largest cost). Same frame as before: the last `count` closed-or-forming bars up to pos.
        rows = df.iloc[max(pos + 1 - count, 0): pos + 1].copy()
        o = float(df["open"].iloc[pos])
        hlc = [rows.columns.get_loc(c) for c in ("high", "low", "close")]
        rows.iloc[-1, hlc] = o                        # the forming bar: its open is the only known price
        return rows

    def market_order(self, symbol: str, side: str, lots: float, sl: float, tp: float,
                     magic: int, deviation: int) -> dict:
        # Same convention as the live adapter: BUY fills at the ask with the stop below,
        # SELL fills at the bid with the stop above. Position side is +1 (BUY) or -1 (SELL).
        if side == "BUY":
            sign, fill = 1, self.tick(symbol)["ask"]
            if not sl < fill:
                raise AdapterError(f"invalid stop {sl} for BUY fill {fill}")
        elif side == "SELL":
            sign, fill = -1, self.tick(symbol)["bid"]
            if not sl > fill:
                raise AdapterError(f"invalid stop {sl} for SELL fill {fill}")
        else:
            raise AdapterError(f"unknown side {side!r}")
        self._ticket += 1
        t = self._ticket
        self.positions[t] = {"ticket": t, "symbol": symbol, "side": sign, "price_open": fill,
                             "sl": float(sl), "tp": float(tp) if tp and tp > 0 else None,
                             "volume": float(lots), "magic": int(magic), "time": self.now}
        self.orders.append({"ticket": t, "symbol": symbol, "side": side, "lots": float(lots),
                            "fill": fill, "sl": float(sl), "tp": tp, "time": self.now,
                            "equity": self.equity_mark()})
        return {"ticket": t, "fill_price": fill}

    def close_position(self, ticket: int, symbol: str, side: int, volume: float,
                       magic: int, deviation: int) -> dict:
        if int(ticket) not in self.positions:
            raise AdapterError(f"close_position: ticket {ticket} not open")
        px = self.tick(symbol)["bid"] if side > 0 else self.tick(symbol)["ask"]
        self._close(int(ticket), px, "CLOSE")
        return {"ticket": int(ticket), "fill_price": px}

    # ---- broker-side fills and accounting ----
    def _close(self, ticket: int, px: float, reason: str) -> None:
        pos = self.positions.pop(ticket)
        gross = (px - pos["price_open"]) * pos["side"] * pos["volume"] * CONTRACT * self.rate(pos["symbol"])
        net = gross - 2 * self.commission * pos["volume"]
        self.balance += net
        self.trades.append({"ticket": ticket, "symbol": pos["symbol"], "side": pos["side"], "lots": pos["volume"],
                            "entry_time": str(pos["time"]), "exit_time": str(self.now),
                            "entry": pos["price_open"], "exit": px, "pnl": net, "reason": reason})

    def intrabar(self, j: int) -> None:
        """Broker stops and targets that fired inside bar j. A long closes on the bid (mid minus half the
        spread), a short on the ask (mid plus half), so a stop triggers when that price reaches it (audit A8).
        A stop that the bar opened through fills at the open (a gap), not at the stop. A target fills at its
        price: no price improvement is credited on a gap, which is the conservative choice."""
        for t in list(self.positions):
            pos = self.positions.get(t)
            if pos is None:
                continue
            o, high, low, _ = self._ohlc(pos["symbol"], self.ltf, j)
            half = self.spreads[pos["symbol"]] / 2
            if pos["side"] > 0:                       # long: stop below, target above, on the bid
                stop_hit = low - half <= pos["sl"]
                tp_hit = pos["tp"] is not None and high - half >= pos["tp"]
                stop_px = min(o - half, pos["sl"])    # gapped through: the bid at the open
            else:                                     # short: stop above, target below, on the ask
                stop_hit = high + half >= pos["sl"]
                tp_hit = pos["tp"] is not None and low + half <= pos["tp"]
                stop_px = max(o + half, pos["sl"])
            if stop_hit:
                self._close(t, stop_px, "DISASTER")
            elif tp_hit:
                self._close(t, pos["tp"], "TP")

    def equity_mark(self) -> float:
        floating = 0.0
        for pos in self.positions.values():
            floating += (self._mid(pos["symbol"]) - pos["price_open"]) * pos["side"] * pos["volume"] \
                * CONTRACT * self.rate(pos["symbol"])
        return self.balance + floating

    # ---- adapter methods added for the live safety checks ----
    def margin_for(self, symbol: str, side: str, lots: float) -> float:
        """Margin at 1:100 leverage in account currency (approximation for the simulation)."""
        mid = self._mid(symbol)
        return float(lots) * CONTRACT * mid * self.rate(symbol) / 100.0

    def free_margin(self) -> float:
        used = sum(self.margin_for(p["symbol"], "BUY", p["volume"]) for p in self.positions.values())
        return max(self.balance - used, 0.0)

    def position_tickets(self, magic: int) -> set[int]:
        return {t for t, p in self.positions.items() if p["magic"] == int(magic)}

    def realized_pnl(self, ticket: int) -> float | None:
        for t in reversed(self.trades):
            if t["ticket"] == int(ticket):
                return float(t["pnl"])
        return None

    def closed_price(self, ticket: int) -> float | None:
        """Exit price of a closed position (the fill the sim recorded), None while it is open."""
        for t in reversed(self.trades):
            if t["ticket"] == int(ticket):
                return float(t["exit"])
        return None

    def close_all(self, reason: str) -> None:
        for t in list(self.positions):
            pos = self.positions[t]
            self._close(t, self._mid(pos["symbol"]), reason)


async def run_replay(sim: SimBroker, symbols: list[str], cfg: dict, prop_cfg: dict | None,
                     warmup: int, on_bar=None) -> dict:
    """Run run_framework() bar by bar over the simulated broker. Returns the equity curve and events.
    on_bar(sim, i), if given, runs before each cycle. Tests use it to inject losses at a known bar."""
    from algolab.live.framework_runner import run_framework

    events: list[dict] = []
    results: list[dict] = []
    curve: list[dict] = []
    for i in range(warmup, len(sim.index)):
        sim.set_index(i)
        sim.intrabar(i - 1)
        if on_bar is not None:
            on_bar(sim, i)
        eq = sim.equity_mark()
        # Market fills: the simulated broker has no pending orders. Peg entries are checked on the demo account.
        fw = await run_framework(sim, {"dry_run": False}, symbols, eq, now=sim.now,
                                 cfg=cfg, prop_cfg=prop_cfg, entry_mode="market")
        status = None
        if fw is not None:
            events.extend(fw["events"])
            results.extend(fw["results"])
            status = fw["prop"]["status"] if fw["prop"] else None
        curve.append({"t": sim.now, "equity": eq, "status": status, "orders": len(sim.orders)})
    sim.set_index(len(sim.index) - 1)
    sim.close_all("EOD")
    return {"curve": curve, "events": events, "results": results}
