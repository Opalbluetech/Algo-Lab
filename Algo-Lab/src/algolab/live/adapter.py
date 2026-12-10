"""The ONLY module that talks to the MetaTrader 5 terminal.

Uses the official `MetaTrader5` package directly (Windows only). No third-party MT5 wrapper.

Design rules:
  - The MetaTrader5 package is imported lazily, so the rest of the project (backtests, tests,
    dashboard, VPS code) runs on Linux without it.
  - Its calls are blocking. They run in a worker thread via asyncio.to_thread, so the async
    pipeline never freezes while the terminal responds.
  - Every call that can fail checks for None and raises AdapterError with mt5.last_error().
    Callers treat an AdapterError as "do not trade" (fail closed).
  - self_test() checks that every function and constant the project uses exists in the installed
    package. The pipeline refuses to trade if anything is missing.

Check the connection:  python -m algolab.live.adapter
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import importlib
import importlib.metadata as md
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from types import ModuleType

import pandas as pd

from algolab.ops.state import read_json, write_json
from algolab.profile import ROOT

# Functions the project calls on the MetaTrader5 module.
REQUIRED_FUNCTIONS = (
    "initialize", "shutdown", "last_error", "account_info", "symbols_get", "symbol_select",
    "symbol_info", "symbol_info_tick", "copy_rates_from_pos", "positions_get", "order_send",
    "order_calc_margin", "history_deals_get", "terminal_info",
)
# Constants the project reads from the module.
REQUIRED_CONSTANTS = (
    "TRADE_ACTION_DEAL", "TRADE_RETCODE_DONE", "ORDER_TYPE_BUY", "ORDER_TYPE_SELL",
    "ORDER_FILLING_IOC", "ORDER_TIME_GTC",
)
TIMEFRAMES = ("M1", "M5", "M15", "M30", "H1", "H4", "D1")
# Broker-side filling modes come as a bit mask on symbol_info().filling_mode (MT5 SYMBOL_FILLING_*).
SYMBOL_FILLING_FOK = 1
SYMBOL_FILLING_IOC = 2
# Retcodes that mean the order (or part of it) was executed.
FILLED_RETCODES_NAME = ("TRADE_RETCODE_DONE", "TRADE_RETCODE_DONE_PARTIAL")
# Deal entry values for closing deals (MT5 DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT).
CLOSING_ENTRIES = (1, 2, 3)
DEPOSITS_STATE = "net_deposits.json"
DEAL_TYPE_BALANCE = 2     # deposits, withdrawals and credits: not trading results


# Worker threads for synchronous MT5 calls (see Adapter._sync). A hung call holds one thread, not the others.
_SYNC_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=8, thread_name_prefix="mt5-call")


class AdapterError(RuntimeError):
    pass


class PartialClose(AdapterError):
    """The broker closed only part of a position. The position is still open with less volume."""

    def __init__(self, msg: str, remaining: float):
        super().__init__(msg)
        self.remaining = remaining


@dataclass
class AccountState:
    equity: float
    balance: float
    open_positions: int | None      # None = unknown -> pipeline fails closed
    net_deposits: float = 0.0       # deposits minus withdrawals to date (not trading results)


def missing_api(mod: ModuleType) -> list[str]:
    """Names the project needs that the installed MetaTrader5 module does not have."""
    names = [n for n in REQUIRED_FUNCTIONS if not callable(getattr(mod, n, None))]
    names += [n for n in REQUIRED_CONSTANTS if not hasattr(mod, n)]
    names += [f"TIMEFRAME_{t}" for t in TIMEFRAMES if not hasattr(mod, f"TIMEFRAME_{t}")]
    return names


def _field(obj, *names, default=None):
    for n in names:
        if isinstance(obj, dict):
            if n in obj:
                return obj[n]
        elif hasattr(obj, n):
            return getattr(obj, n)
    return default


def _limits() -> dict:
    """Stale-tick and offset limits (config/live.json). A missing key raises: fail closed."""
    cfg = json.loads((ROOT / "config" / "live.json").read_text())
    return {"max_tick_age_s": float(cfg["max_tick_age_s"]),
            "max_server_offset_s": float(cfg["max_server_offset_h"]) * 3600.0,
            "mt5_call_timeout_s": float(cfg["mt5_call_timeout_s"])}


OFFSET_STEP_S = 900   # the broker offset is rounded to this step; absorbs local clock skew of up to 7.5 minutes


def server_utc_offset(server_epoch: float, utc_epoch: float) -> int:
    """Seconds the broker's server clock runs ahead of UTC, rounded to the nearest 15 minutes.
    server_epoch is a broker tick time (MT5 has no server-time call here), utc_epoch is this machine's clock.
    Epoch seconds are the same everywhere, so the difference is the broker offset plus local clock skew."""
    return int(round((server_epoch - utc_epoch) / OFFSET_STEP_S)) * OFFSET_STEP_S


def time_settings() -> dict:
    """Server-time settings (config/live.json). A missing key raises: fail closed."""
    cfg = json.loads((ROOT / "config" / "live.json").read_text())
    return {"reference_symbol": str(cfg["time_reference_symbol"]),
            "fallback_offset_s": float(cfg["server_utc_offset_hours"]) * 3600.0}


def _installed_version() -> str:
    try:
        return md.version("MetaTrader5")
    except md.PackageNotFoundError:
        return "not installed"


class Mt5Adapter:
    """Async context manager. Logs in with MT5_LOGIN / MT5_PASSWORD / MT5_SERVER (optional
    MT5_PATH to the terminal exe). With no login set, it uses the terminal's current session."""

    def __init__(self):
        self.version = _installed_version()
        self.mt5: ModuleType | None = None
        self._server_offset: int | None = None     # cached broker offset from UTC, seconds
        self._offset_source = ""

    # --- lifecycle -----------------------------------------------------------------------
    async def __aenter__(self):
        try:
            self.mt5 = importlib.import_module("MetaTrader5")
        except ImportError as e:
            raise AdapterError("MetaTrader5 package not installed (Windows only): "
                               "pip install MetaTrader5") from e
        kwargs = {}
        if os.getenv("MT5_PATH"):
            kwargs["path"] = os.getenv("MT5_PATH")
        if os.getenv("MT5_LOGIN"):
            kwargs.update(login=int(os.environ["MT5_LOGIN"]),
                          password=os.getenv("MT5_PASSWORD", ""),
                          server=os.getenv("MT5_SERVER", ""))
        ok = await self._run(self.mt5.initialize, **kwargs)
        if not ok:
            raise AdapterError(f"MT5 initialize failed: {self.mt5.last_error()}. "
                               "Open the MT5 terminal and check the login in .env.")
        return self

    async def __aexit__(self, *exc):
        if self.mt5 is not None:
            await self._run(self.mt5.shutdown)

    @staticmethod
    async def _run(fn, *args, **kwargs):
        """Runs one blocking MT5 call off the event loop, with a timeout (audit C2). On timeout the call is
        abandoned, not cancelled: the thread may still finish, so the caller must treat the result as unknown."""
        timeout = _limits()["mt5_call_timeout_s"]
        try:
            return await asyncio.wait_for(asyncio.to_thread(fn, *args, **kwargs), timeout)
        except asyncio.TimeoutError as e:
            name = getattr(fn, "__name__", str(fn))
            raise AdapterError(f"MT5 call {name} timed out after {timeout:g} s: failing closed") from e

    def _sync(self, fn, *args, **kwargs):
        """One synchronous MT5 call with the same timeout as _run (audit C2). The call runs on a worker thread and
        is abandoned on timeout, not cancelled. For an order the result is unknown: check positions and orders."""
        timeout = _limits()["mt5_call_timeout_s"]
        future = _SYNC_POOL.submit(fn, *args, **kwargs)
        try:
            return future.result(timeout=timeout)
        except concurrent.futures.TimeoutError as e:
            name = getattr(fn, "__name__", str(fn))
            raise AdapterError(f"MT5 call {name} timed out after {timeout:g} s: failing closed; an order may still "
                               "have been sent, so check positions and orders") from e

    def _err(self, what: str) -> AdapterError:
        return AdapterError(f"{what} failed: {self.mt5.last_error()}")

    # --- contract ------------------------------------------------------------------------
    async def self_test(self) -> tuple[list[str], list[str]]:
        """Returns (problems, warnings). Any problem means: do not trade."""
        if self.mt5 is None:
            return ["MT5 not initialised"], []
        problems = [f"MetaTrader5 missing {n}" for n in missing_api(self.mt5)]
        warnings = []
        if self.version == "not installed":
            warnings.append("MetaTrader5 package version unknown")
        return problems, warnings

    # --- reads ---------------------------------------------------------------------------
    async def symbols(self) -> list[dict]:
        raw = await self._run(self.mt5.symbols_get)
        if raw is None:
            raise self._err("symbols_get")
        return [{"name": _field(s, "name", default=""),
                 "path": _field(s, "path", default=""),
                 "trade_mode": _field(s, "trade_mode", default=None)} for s in raw]

    async def account(self) -> AccountState:
        info = await self._run(self.mt5.account_info)
        if info is None:
            raise self._err("account_info")
        flows = await self._run(self.net_deposits)
        return AccountState(float(info.equity), float(info.balance), await self.open_positions(),
                            net_deposits=flows)

    async def open_positions(self) -> int | None:
        """Number of open positions, or None if the terminal could not answer."""
        positions = await self._run(self.mt5.positions_get)
        if positions is None:          # None = error. An empty tuple means "no positions".
            return None
        return len(positions)

    async def candles(self, symbol: str, tf_name: str, count: int) -> pd.DataFrame:
        """Closed and forming bars, oldest first. Index = bar time in UTC (naive).
        MT5 bar times are on the broker's server clock, so they are converted with the offset from a live tick.
        A tick with no server time fails closed: the bars cannot be placed in UTC."""
        if tf_name not in TIMEFRAMES:
            raise AdapterError(f"unknown timeframe {tf_name}")
        if not await self._run(self.mt5.symbol_select, symbol, True):
            raise self._err(f"symbol_select({symbol})")
        offset = await self.ensure_server_offset()
        tick = await self._run(self.mt5.symbol_info_tick, symbol)
        server_time = float(_field(tick, "time", default=0) or 0) if tick is not None else 0.0
        if server_time <= 0:
            raise AdapterError(f"{symbol}: no server time from tick; bar times cannot be checked, failing closed")
        age = self.server_now() - server_time
        if abs(age) > _limits()["max_tick_age_s"]:
            raise AdapterError(f"{symbol}: tick is {age:+.0f} s from server time (limit "
                               f"{_limits()['max_tick_age_s']:.0f} s; offset from {self._offset_source}): "
                               "stale feed or wrong offset, failing closed")
        rates = await self._run(self.mt5.copy_rates_from_pos, symbol,
                                getattr(self.mt5, f"TIMEFRAME_{tf_name}"), 0, count)
        if rates is None or len(rates) == 0:
            raise self._err(f"copy_rates_from_pos({symbol})")
        df = pd.DataFrame(rates)
        need = {"time", "open", "high", "low", "close"}
        if not need <= set(df.columns):
            raise AdapterError(f"{symbol}: candle columns missing {need - set(df.columns)}")
        df["time"] = pd.to_datetime(df["time"] - offset, unit="s")
        return df.set_index("time")[["open", "high", "low", "close"]].sort_index()

    # --- server time (MT5 has no server clock call: time_current is not used) ---
    async def ensure_server_offset(self) -> int:
        """The broker's offset from UTC, computed once per adapter and cached.
        The reference symbol's tick gives a candidate offset. The candidate is used only when it equals the
        configured server_utc_offset_hours. Otherwise (no tick, a stale or frozen tick, or a DST change not yet in
        the config) the configured value is used, and the per-symbol tick check in candles() decides whether that
        value fits the live feed. A single tick cannot prove its own age, so the configured value is the check."""
        if self._server_offset is not None:
            return self._server_offset
        if self.mt5 is None:
            raise AdapterError("MT5 not initialised: no server time")
        info = await self._run(self.mt5.terminal_info)
        if not _field(info, "connected", default=False):
            raise AdapterError("MT5 terminal is not connected: no server time, failing closed")
        ts = time_settings()
        await self._run(self.mt5.symbol_select, ts["reference_symbol"], True)
        tick = await self._run(self.mt5.symbol_info_tick, ts["reference_symbol"])
        tick_time = float(_field(tick, "time", default=0) or 0) if tick is not None else 0.0
        expected = int(ts["fallback_offset_s"])
        candidate = server_utc_offset(tick_time, time.time()) if tick_time > 0 else None
        if candidate is not None and candidate == expected:
            self._server_offset = candidate
            self._offset_source = f"reference {ts['reference_symbol']} (matches config)"
        else:
            self._server_offset = expected
            why = "no reference tick" if candidate is None else f"reference implies {candidate / 3600:+.2f} h"
            self._offset_source = f"configured server_utc_offset_hours ({why})"
        return self._server_offset

    def server_now(self) -> float:
        """Current broker time, zero latency: local epoch seconds plus the cached offset."""
        if self._server_offset is None:
            raise AdapterError("server offset not computed yet: call ensure_server_offset() first")
        return float(int(time.time()) + self._server_offset)

    async def feed_health(self, symbols: list[str]) -> list[str]:
        """Feed problems as messages, empty when healthy. Checks the terminal connection and each symbol's tick
        against the derived server time. No sleeps: a frozen feed shows as a tick that is far from server time."""
        problems: list[str] = []
        info = await self._run(self.mt5.terminal_info)
        if not _field(info, "connected", default=False):
            problems.append("terminal not connected")
        await self.ensure_server_offset()
        now = self.server_now()
        limit = _limits()["max_tick_age_s"]
        for sym in symbols:
            tick = await self._run(self.mt5.symbol_info_tick, sym)
            t = float(_field(tick, "time", default=0) or 0) if tick is not None else 0.0
            if t <= 0:
                problems.append(f"{sym}: no tick")
                continue
            age = now - t
            if abs(age) > limit:
                problems.append(f"{sym}: tick {age:+.0f} s from server time (limit {limit:.0f} s)")
        return problems

    # --- instrument data and orders (synchronous: the pipeline calls them one at a time) ---
    def symbol_info(self, symbol: str) -> dict:
        info = self._sync(self.mt5.symbol_info, symbol)
        if info is None:
            raise self._err(f"symbol_info({symbol})")
        return {"contract_size": info.trade_contract_size, "volume_min": info.volume_min,
                "volume_step": info.volume_step,
                "volume_max": float(getattr(info, "volume_max", 100.0)),
                "digits": info.digits,
                "filling_mode": int(getattr(info, "filling_mode", 0) or 0),
                "trade_mode": _field(info, "trade_mode", default=None)}

    def filling_type(self, symbol: str) -> int:
        """The order filling mode the symbol accepts. Brokers differ; a hard-coded mode is rejected by some."""
        mode = self.symbol_info(symbol)["filling_mode"]
        if mode & SYMBOL_FILLING_IOC:
            return int(getattr(self.mt5, "ORDER_FILLING_IOC", 1))
        if mode & SYMBOL_FILLING_FOK:
            return int(getattr(self.mt5, "ORDER_FILLING_FOK", 0))
        return int(getattr(self.mt5, "ORDER_FILLING_RETURN", 2))

    def free_margin(self) -> float:
        info = self._sync(self.mt5.account_info)
        if info is None:
            raise self._err("account_info")
        return float(info.margin_free)

    def margin_for(self, symbol: str, side: str, lots: float) -> float:
        """Margin the broker would require for this order (account currency)."""
        t = self.tick(symbol)
        mt5 = self.mt5
        action = mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL
        price = t["ask"] if side == "BUY" else t["bid"]
        m = mt5.order_calc_margin(action, symbol, float(lots), float(price))
        if m is None:
            raise self._err(f"order_calc_margin({symbol})")
        return float(m)

    def net_deposits(self) -> float:
        """Deposits minus withdrawals, from the broker's balance deals. Used so the kill switch measures
        trading results, not money moved in or out of the account.

        Balance deals are kept per ticket in state/net_deposits.json. Each call fetches only deals from one day
        before the last call (to catch late postings), not the whole account history (audit L4)."""
        now = int(datetime.now(timezone.utc).timestamp())
        cache = read_json(DEPOSITS_STATE, None, strict=True) or {}
        known = {str(k): float(v) for k, v in (cache.get("deals") or {}).items()}
        since = max(int(cache.get("through", 0)) - 86400, 0)
        deals = self._sync(self.mt5.history_deals_get, since, now + 86400)
        if deals is None:
            raise self._err("history_deals_get")
        for d in deals:
            if int(getattr(d, "type", -1)) == DEAL_TYPE_BALANCE:
                known[str(getattr(d, "ticket"))] = float(getattr(d, "profit", 0.0))
        write_json(DEPOSITS_STATE, {"through": now, "deals": known})
        return float(sum(known.values()))

    def realized_pnl(self, ticket: int) -> float | None:
        """Realised profit of a closed position from the broker's deal history (profit + commission +
        swap + fee). None when the history has no closing deal yet. The journal then records P&L as unknown
        instead of guessing it."""
        deals = self._sync(self.mt5.history_deals_get, position=int(ticket))
        if deals is None:
            raise self._err(f"history_deals_get(position={ticket})")
        if not any(int(getattr(d, "entry", -1)) in CLOSING_ENTRIES for d in deals):
            return None
        return float(sum(float(getattr(d, "profit", 0.0)) + float(getattr(d, "commission", 0.0))
                         + float(getattr(d, "swap", 0.0)) + float(getattr(d, "fee", 0.0))
                         for d in deals))

    def closed_price(self, ticket: int) -> float | None:
        """Exit price of a closed position: the volume-weighted price of its closing deals in the broker's
        history. None when there is no closing deal yet (audit A10: the caller then says it has no fill)."""
        deals = self._sync(self.mt5.history_deals_get, position=int(ticket))
        if deals is None:
            raise self._err(f"history_deals_get(position={ticket})")
        closing = [d for d in deals if int(getattr(d, "entry", -1)) in CLOSING_ENTRIES]
        vol = sum(float(getattr(d, "volume", 0.0)) for d in closing)
        if not closing or vol <= 0:
            return None
        return float(sum(float(d.price) * float(d.volume) for d in closing) / vol)

    def tick(self, symbol: str) -> dict:
        """Current bid and ask. Fails closed (audit C1) when the tick is older than max_tick_age_s on the server
        clock, or when the server offset is not known yet. Every price used for sizing, margin and orders goes
        through here, so none of them can use a frozen feed."""
        if self._server_offset is None:
            raise AdapterError(f"tick({symbol}): server offset not computed; failing closed")
        t = self._raw_tick(symbol)
        server_time = float(_field(t, "time", default=0) or 0)
        if server_time <= 0:
            raise AdapterError(f"{symbol}: tick has no server time, failing closed")
        age = self.server_now() - server_time
        limit = _limits()["max_tick_age_s"]
        if abs(age) > limit:
            raise AdapterError(f"{symbol}: tick is {age:+.0f} s from server time (limit {limit:.0f} s; "
                               f"offset from {self._offset_source}): stale feed, failing closed")
        return {"bid": t.bid, "ask": t.ask}

    def _quote_for_exit(self, symbol: str) -> dict:
        t = self._raw_tick(symbol)
        return {"bid": t.bid, "ask": t.ask}

    def _raw_tick(self, symbol: str):
        """The broker's last tick with no freshness check. Used only by close_position: a flatten must still
        close positions on a stale feed (audit C3). The broker's deviation limit guards that fill."""
        t = self._sync(self.mt5.symbol_info_tick, symbol)
        if t is None:
            raise self._err(f"tick({symbol})")
        return t

    def _require_demo(self) -> None:
        """Plan 6.9: this project trades only on a demo account. Checked once per adapter, then cached.
        Any order-sending call refuses on a real account (fail closed)."""
        if getattr(self, "_demo_ok", False):
            return
        info = self._sync(self.mt5.account_info)
        if info is None:
            raise self._err("account_info")
        if int(getattr(info, "trade_mode", -1)) != int(self.mt5.ACCOUNT_TRADE_MODE_DEMO):
            raise AdapterError("account is not a demo account: orders refused (plan 6.9: demo only)")
        self._demo_ok = True

    def market_order(self, symbol: str, side: str, lots: float, sl: float, tp: float,
                     magic: int, deviation: int) -> dict:
        self._require_demo()
        t = self.tick(symbol)
        mt5 = self.mt5
        req = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": lots,
            "type": mt5.ORDER_TYPE_BUY if side == "BUY" else mt5.ORDER_TYPE_SELL,
            "price": t["ask"] if side == "BUY" else t["bid"],
            "sl": sl,
            "tp": tp,
            "deviation": deviation,
            "magic": magic,
            "comment": "algolab",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self.filling_type(symbol),
        }
        res = self._sync(mt5.order_send, req)
        if res is None:
            # The request may or may not have reached the broker. Do not assume either way: the next
            # cycle's reconciliation looks at real positions before anything else is decided.
            raise AdapterError(f"order_send({symbol}) returned no result: state unknown, check positions")
        if res.retcode not in self._filled_codes():
            raise AdapterError(f"order_send failed: retcode {res.retcode} {getattr(res, 'comment', '')}")
        volume = float(getattr(res, "volume", 0.0) or lots)
        return {"ticket": res.order, "fill_price": res.price, "volume": volume,
                "partial": res.retcode != mt5.TRADE_RETCODE_DONE}

    def _filled_codes(self) -> set:
        codes = {int(getattr(self.mt5, "TRADE_RETCODE_DONE", 10009))}
        codes.add(int(getattr(self.mt5, "TRADE_RETCODE_DONE_PARTIAL", 10010)))
        return codes

    # --- plan 6.9: limit orders, cancel, order status, depth ---------------------------------
    def limit_order(self, symbol: str, side: str, lots: float, price: float, sl: float, tp: float,
                    magic: int, deviation: int) -> dict:
        """A pending limit order at `price`. Returns {"order", "price"}. A missing result is state unknown."""
        self._require_demo()
        mt5 = self.mt5
        req = {
            "action": mt5.TRADE_ACTION_PENDING,
            "symbol": symbol,
            "volume": lots,
            "type": mt5.ORDER_TYPE_BUY_LIMIT if side == "BUY" else mt5.ORDER_TYPE_SELL_LIMIT,
            "price": price,
            "sl": sl,
            "tp": tp,
            "deviation": deviation,
            "magic": magic,
            "comment": "algolab",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": self.filling_type(symbol),
        }
        res = self._sync(mt5.order_send, req)
        if res is None:
            raise AdapterError(f"limit order_send({symbol}) returned no result: state unknown, check orders")
        placed = {int(getattr(mt5, "TRADE_RETCODE_PLACED", 10008)), int(mt5.TRADE_RETCODE_DONE)}
        if res.retcode not in placed:
            raise AdapterError(f"limit order failed: retcode {res.retcode} {getattr(res, 'comment', '')}")
        return {"order": int(res.order), "price": float(getattr(res, "price", price))}

    def cancel_order(self, order_ticket: int) -> bool:
        """Remove a pending order. True when the broker confirms; anything else raises (state unknown)."""
        self._require_demo()
        mt5 = self.mt5
        res = self._sync(mt5.order_send, {"action": mt5.TRADE_ACTION_REMOVE, "order": int(order_ticket)})
        if res is None:
            raise AdapterError(f"cancel order {order_ticket}: no result, state unknown")
        if res.retcode != mt5.TRADE_RETCODE_DONE:
            raise AdapterError(f"cancel order {order_ticket} failed: retcode {res.retcode} "
                               f"{getattr(res, 'comment', '')}")
        return True

    def order_status(self, order_ticket: int) -> str:
        """PENDING while the broker lists the order, else its history state (FILLED, CANCELED, EXPIRED,
        REJECTED). UNKNOWN when neither lists it. A failed query raises."""
        mt5 = self.mt5
        live = self._sync(mt5.orders_get, ticket=int(order_ticket))
        if live is None:
            raise self._err("orders_get")
        if live:
            return "PENDING"
        hist = self._sync(mt5.history_orders_get, ticket=int(order_ticket))
        if hist is None:
            raise self._err("history_orders_get")
        if hist:
            state = int(hist[0].state)
            for name in ("PLACED", "FILLED", "CANCELED", "EXPIRED", "REJECTED"):
                if state == int(getattr(mt5, f"ORDER_STATE_{name}", -999)):
                    return name
        return "UNKNOWN"

    def order_fill(self, order_ticket: int) -> dict:
        """Fill of one order (plan 6.9/6.10): {"state", "filled", "volume", "position", "price"}. `filled` is the
        volume done so far (zero while nothing filled), `position` the position id once filled (None before),
        `price` the average entry deal price. A failed query raises."""
        mt5 = self.mt5
        live = self._sync(mt5.orders_get, ticket=int(order_ticket))
        if live is None:
            raise self._err("orders_get")
        if live:
            o = live[0]
            vi, vc = float(o.volume_initial), float(o.volume_current)
            return {"state": "PENDING", "filled": vi - vc, "volume": vi, "position": None, "price": None}
        hist = self._sync(mt5.history_orders_get, ticket=int(order_ticket))
        if hist is None:
            raise self._err("history_orders_get")
        if not hist:
            return {"state": "UNKNOWN", "filled": 0.0, "volume": 0.0, "position": None, "price": None}
        h = hist[0]
        state = "UNKNOWN"
        for name in ("PLACED", "FILLED", "CANCELED", "EXPIRED", "REJECTED"):
            if int(h.state) == int(getattr(mt5, f"ORDER_STATE_{name}", -999)):
                state = name
                break
        vi, vc = float(h.volume_initial), float(h.volume_current)
        filled = vi - vc
        position = int(getattr(h, "position_id", 0) or 0) or None
        price = None
        if filled > 0 and position is not None:
            deals = self._sync(mt5.history_deals_get, position=position)
            if deals is None:
                raise self._err("history_deals_get")
            entries = [d for d in deals if int(getattr(d, "entry", 0)) == int(getattr(mt5, "DEAL_ENTRY_IN", 0))]
            vol = sum(float(d.volume) for d in entries)
            if vol > 0:
                price = sum(float(d.price) * float(d.volume) for d in entries) / vol
        return {"state": state, "filled": filled, "volume": vi, "position": position, "price": price}

    def best_level_volume(self, symbol: str, side: str) -> float | None:
        """Volume at the best level on the side we trade against: the ask for BUY, the bid for SELL.
        None when depth is unavailable or the level is empty. Never zero (plan 6.9: missing is not zero)."""
        mt5 = self.mt5
        if not self._sync(mt5.market_book_add, symbol):
            return None
        try:
            book = self._sync(mt5.market_book_get, symbol)
        finally:
            self._sync(mt5.market_book_release, symbol)
        if not book:
            return None
        sell_t = int(getattr(mt5, "BOOK_TYPE_SELL", 1))      # sell offers = the ask side
        buy_t = int(getattr(mt5, "BOOK_TYPE_BUY", 2))        # buy bids = the bid side
        if side == "BUY":
            levels = [e for e in book if int(e.type) == sell_t]
            best = min(levels, key=lambda e: float(e.price)) if levels else None
        else:
            levels = [e for e in book if int(e.type) == buy_t]
            best = max(levels, key=lambda e: float(e.price)) if levels else None
        if best is None or float(best.volume) <= 0:
            return None
        return float(best.volume)


    # --- account and framework position management (synchronous, like the other order calls) ---
    def account_currency(self) -> str:
        info = self._sync(self.mt5.account_info)
        if info is None:
            raise self._err("account_info")
        return str(info.currency)

    def positions_by_magic(self, magic: int) -> list[dict]:
        """Open positions opened by this project (matching magic). Raises on a terminal error so the
        caller fails closed. An error is never reported as an empty list."""
        raw = self._sync(self.mt5.positions_get)
        if raw is None:
            raise self._err("positions_get")
        out = []
        for pos in raw:
            if int(getattr(pos, "magic", 0)) != int(magic):
                continue
            out.append({"ticket": int(pos.ticket), "symbol": str(pos.symbol),
                        "side": 1 if pos.type == self.mt5.ORDER_TYPE_BUY else -1,
                        "price_open": float(pos.price_open), "sl": float(pos.sl),
                        "tp": float(pos.tp), "volume": float(pos.volume)})
        return out

    def pending_orders_by_magic(self, magic: int) -> list[dict]:
        """Resting (pending) orders opened by this project (matching magic), e.g. peg LIMIT children (audit C3).
        Raises on a terminal error: an unknown order list must not read as "none to cancel"."""
        raw = self._sync(self.mt5.orders_get)
        if raw is None:
            raise self._err("orders_get")
        return [{"ticket": int(o.ticket), "symbol": str(o.symbol)}
                for o in raw if int(getattr(o, "magic", 0)) == int(magic)]

    def position_tickets(self, magic: int) -> set[int]:
        return {p["ticket"] for p in self.positions_by_magic(magic)}

    def close_position(self, ticket: int, symbol: str, side: int, volume: float,
                       magic: int, deviation: int) -> dict:
        """Close an open position at market. A partial close raises PartialClose with the volume still open."""
        self._require_demo()
        t = self._quote_for_exit(symbol)
        mt5 = self.mt5
        req = {
            "action": mt5.TRADE_ACTION_DEAL, "position": int(ticket), "symbol": symbol,
            "volume": float(volume),
            "type": mt5.ORDER_TYPE_SELL if side > 0 else mt5.ORDER_TYPE_BUY,
            "price": t["bid"] if side > 0 else t["ask"],
            "deviation": deviation, "magic": magic, "comment": "algolab-close",
            "type_time": mt5.ORDER_TIME_GTC, "type_filling": self.filling_type(symbol),
        }
        res = self._sync(mt5.order_send, req)
        if res is None:
            raise AdapterError(f"close_position({ticket}) returned no result: check positions")
        if res.retcode not in self._filled_codes():
            raise AdapterError(f"close_position failed for ticket {ticket}: retcode {res.retcode}")
        closed = float(getattr(res, "volume", 0.0) or volume)
        if closed + 1e-9 < float(volume):
            raise PartialClose(f"partial close of ticket {ticket}: {closed} of {volume}",
                               remaining=round(float(volume) - closed, 8))
        return {"ticket": int(ticket), "fill_price": float(res.price), "volume": closed}

async def _main() -> int:
    async with Mt5Adapter() as ad:
        problems, warnings = await ad.self_test()
        print(json.dumps({"metatrader5": ad.version, "problems": problems,
                          "warnings": warnings}, indent=2))
        return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
