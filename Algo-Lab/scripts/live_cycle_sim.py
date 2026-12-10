"""Dev tool (not a test, slow): live-cycle simulation of the peg entry path with a fake broker.

Runs the real live/framework_runner.run_framework with entry_mode="peg" over replayed bars. The fake broker adds
the calls the peg path needs (limit_order, order_fill, cancel_order, best_level_volume) to SimBroker.
State is written to a temp dir, never to the real state/. config/*.json is read, never written.

usage: PYTHONPATH=src python scripts/live_cycle_sim.py <scenario> [bars]
scenarios: default | never_fill | partial | partial_big | no_depth | retry_ladder
"""
import asyncio
import dataclasses
import json
import logging
import sys
import tempfile
from pathlib import Path

import pandas as pd

import algolab.framework.e2e as e2e
from algolab.backtest.validate import SEQ_TYPES
from algolab.framework.personal import load_personal
from algolab.framework.prop import PropRules, load_prop_config
from algolab.framework.replay import SimBroker
from algolab.live.adapter import AdapterError
from algolab.live.framework_runner import run_framework
from algolab.ops import alerts, state as ops_state

from algolab.profile import ROOT
EPS = 1e-9
_REAL_SLEEP = asyncio.sleep


async def _fast_sleep(delay, *a, **k):
    # The peg waits wait_seconds (5 s) per placement. The simulation has no real time to wait for.
    return await _REAL_SLEEP(0)


asyncio.sleep = _fast_sleep


class PegSim(SimBroker):
    def __init__(self, *a, depth=0.06, checks_before_fill=1, partial_frac=None, fail_first=0, **k):
        super().__init__(*a, **k)
        self.depth = depth                      # volume at the best level (None = depth unknown)
        self.checks_before_fill = checks_before_fill
        self.partial_frac = partial_frac        # fraction of a child filled, rest cancelled (None = full)
        self.fail_first = fail_first            # the first N placements never fill (tests top-ups that fill)
        self.pending: dict[int, dict] = {}
        self.hist: dict[int, dict] = {}
        self.placements: list[tuple] = []
        self.cancels = 0
        self._order = 5000

    # ---- fake broker surface for the peg path ----
    def best_level_volume(self, symbol: str, side: str):
        return self.depth

    def _touched(self, o: dict) -> bool:
        """The last closed bar traded through the limit (checked on the closed bar, so no future data)."""
        j = self.i - 1
        _, high, low, _ = self._ohlc(o["symbol"], self.ltf, j)
        return low <= o["price"] if o["side"] == "BUY" else high >= o["price"]

    def limit_order(self, symbol, side, lots, price, sl, tp, magic, deviation):
        if side not in ("BUY", "SELL"):
            raise AdapterError(f"unknown side {side!r}")
        if (side == "BUY" and not sl < price) or (side == "SELL" and not sl > price):
            raise AdapterError(f"invalid stop {sl} for {side} limit {price}")
        self._order += 1
        o = self._order
        self.pending[o] = {"order": o, "symbol": symbol, "side": side, "lots": float(lots), "price": float(price),
                           "sl": float(sl), "tp": float(tp) if tp and tp > 0 else None, "magic": int(magic),
                           "checks": 0}
        self.placements.append((self.now, symbol, side, float(lots), float(price)))
        self.pending[o]["never"] = len(self.placements) <= self.fail_first
        return {"order": o, "price": float(price)}

    def _open(self, o: dict, lots: float, fill: float) -> int:
        self._ticket += 1
        t = self._ticket
        sign = 1 if o["side"] == "BUY" else -1
        self.positions[t] = {"ticket": t, "symbol": o["symbol"], "side": sign, "price_open": fill,
                             "sl": o["sl"], "tp": o["tp"], "volume": float(lots), "magic": o["magic"],
                             "time": self.now}
        self.orders.append({"ticket": t, "symbol": o["symbol"], "side": o["side"], "lots": float(lots),
                            "fill": fill, "sl": o["sl"], "tp": o["tp"], "time": self.now,
                            "equity": self.equity_mark()})
        return t

    def order_fill(self, order):
        o = self.pending.get(int(order))
        if o is None:
            h = self.hist.get(int(order))
            if h is None:
                raise AdapterError(f"unknown order {order}")
            return dict(h)
        o["checks"] += 1
        if o["never"] or o["checks"] < self.checks_before_fill or not self._touched(o):
            return {"state": "PENDING", "filled": 0.0, "volume": o["lots"], "position": None, "price": None}
        vol = o["lots"]
        if self.partial_frac is not None:
            vol = round(int(vol * self.partial_frac / 0.01 + EPS) * 0.01, 8)
        if vol < 0.01 - EPS:                  # a fill below one volume step does not happen at a real broker
            return {"state": "PENDING", "filled": 0.0, "volume": o["lots"], "position": None, "price": None}
        del self.pending[int(order)]
        t = self._open(o, vol, o["price"])
        h = {"state": "FILLED", "filled": vol, "volume": o["lots"], "position": t, "price": o["price"]}
        self.hist[int(order)] = h
        return dict(h)

    def cancel_order(self, order):
        o = self.pending.pop(int(order), None)
        if o is None:
            raise AdapterError(f"cancel {order}: not pending (state unknown, check orders)")
        self.cancels += 1
        self.hist[int(order)] = {"state": "CANCELLED", "filled": 0.0, "volume": o["lots"], "position": None,
                                 "price": None}
        return True


async def loop(sim: PegSim, symbols, cfg, pcfg, warmup: int, personal=None) -> dict:
    events, results, curve = [], [], []
    for i in range(warmup, len(sim.index)):
        sim.set_index(i)
        sim.intrabar(i - 1)
        eq = sim.equity_mark()
        fw = await run_framework(sim, {"dry_run": False}, symbols, eq, now=sim.now, cfg=cfg, prop_cfg=pcfg,
                                 entry_mode="peg", personal=personal)
        status = None
        if fw is not None:
            events.extend(fw["events"])
            results.extend(fw["results"])
            status = fw["prop"]["status"] if fw["prop"] else None
        curve.append({"t": sim.now, "equity": eq, "status": status, "orders": len(sim.orders)})
    sim.set_index(len(sim.index) - 1)
    sim.close_all("EOD")
    return {"curve": curve, "events": events, "results": results}


def apply_drift(per: dict, drift_per_m5_bar: float) -> None:
    """Add a linear trend to every timeframe of every symbol (open, high, low and close shift together, so each
    bar stays valid). The offset depends on the bar's time, so all timeframes agree. Synthetic data only."""
    for sym in per:
        t0 = per[sym][next(iter(per[sym]))].index[0]
        for tf, df in per[sym].items():
            off = ((df.index - t0) / pd.Timedelta(minutes=5)) * drift_per_m5_bar
            out = df.copy()
            for col in ("open", "high", "low", "close"):
                out[col] = df[col].to_numpy() + off.to_numpy()
            per[sym][tf] = out


def profit_side_exits(sim: PegSim, events: list[dict]) -> dict[str, int]:
    """TP exits, and stop exits (SL/TRAIL) that closed in profit: breakeven or a trail that locked a gain."""
    pnl_by_ticket = {int(t["ticket"]): t["pnl"] for t in sim.trades}
    out = {"TP": 0, "stop_in_profit": 0}
    for e in events:
        if e.get("ticket") is None:
            continue
        if e["reason"] == "TP":
            out["TP"] += 1
        elif e["reason"] in ("SL", "TRAIL") and pnl_by_ticket.get(int(e["ticket"]), 0) > 0:
            out["stop_in_profit"] += 1
    return out


FRAMEWORK_CLOSE = {"SL", "TRAIL", "TP", "HTF", "TIME", "WEEKEND", "PROP", "EOD", "CLOSE"}


def exit_checks(sim: PegSim, events: list[dict]) -> list[dict]:
    """The broker's trade log cannot say why a close happened: close_position always records CLOSE. So the
    framework's exit reason is checked against the ticket instead:
      - every framework exit closes a ticket that the broker closed, exactly once;
      - a close the broker made itself (BROKER_CLOSE) is a broker stop or target;
      - every peg-filled ticket is closed exactly once, by the framework or the broker."""
    closes: dict[int, list[str]] = {}
    for t in sim.trades:
        closes.setdefault(int(t["ticket"]), []).append(t["reason"])
    fw = [e for e in events if e.get("ticket") is not None]
    bad = []
    for e in fw:
        got = closes.get(int(e["ticket"]), [])
        if len(got) != 1:
            bad.append(f"ticket {e['ticket']} {e['reason']}: broker closed it {len(got)} times")
            continue
        if e["reason"] in FRAMEWORK_CLOSE and got[0] != "CLOSE":
            bad.append(f"ticket {e['ticket']} framework {e['reason']} but broker recorded {got[0]}")
        if e["reason"] == "BROKER_CLOSE" and got[0] not in ("DISASTER", "TP", "CLOSE"):
            bad.append(f"ticket {e['ticket']} BROKER_CLOSE but broker recorded {got[0]}")
    filled = [int(o["ticket"]) for o in sim.orders]
    for tk in filled:
        if len(closes.get(tk, [])) != 1:
            bad.append(f"peg fill ticket {tk} closed {len(closes.get(tk, []))} times")
    n_group = sum(1 for e in fw if e["reason"] in ("SL", "TRAIL", "TP"))
    return [{"name": "framework exits match the broker's close, once per ticket", "ok": not bad,
             "detail": "; ".join(bad[:3]) or f"{len(fw)} framework exits ({n_group} SL/TRAIL/TP) checked"}]


class _Collect(logging.Handler):
    def __init__(self):
        super().__init__(logging.INFO)
        self.lines: list[str] = []

    def emit(self, record):
        if record.name.startswith("algolab.peg") or record.name.startswith("algolab.framework.bot") \
                or record.name.startswith("algolab.live"):
            self.lines.append(f"{record.levelname} {record.name}: {record.getMessage()}")


SCENARIOS = {
    "default": {},
    "never_fill": {"checks_before_fill": 2},          # every placement is cancelled: remainders run out
    "partial": {"partial_frac": 0.5},                  # half of each child fills, the rest is kept
    "no_depth": {"depth": None},                       # depth unknown: child = whole remainder, logged
    "retry_ladder": {"fail_first": 3},                 # first entry never fills in its cycle, top-up fills
    "partial_big": {"partial_frac": 0.5, "balance": 100000.0},   # larger lots so a half fill is a real split
    "trend_up": {"drift": 0.00002},                    # synthetic uptrend: pullback fills then TP/breakeven
    "trend_down": {"drift": -0.00002},                 # synthetic downtrend
    "trend_up_seed4": {"drift": 0.00002, "seed": 4},  # profit-side stop exits after peg fills (regression)
    "trend_strong": {"drift": 0.00006, "seed": 4},     # stronger trend: looking for TP after a peg fill
    "trend_strong7": {"drift": 0.00006},               # same, default seed
    "trend_mid4": {"drift": 0.00004, "seed": 4},       # intermediate drift, seed 4
    "trend_mid7": {"drift": 0.00004},                  # intermediate drift, default seed
    "tp_trend4": {"drift": 0.00002, "seed": 4, "target_rr": 1.0},  # sim-only target so TP can fire
    "trail_seed4": {"seed": 4},                        # peg fills then a TRAIL group exit (found by seed scan)
    "broker_stop_seed3": {"seed": 3},                  # peg fills then broker stops (BROKER_CLOSE)
}


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else "default"
    bars = int(sys.argv[2]) if len(sys.argv) > 2 else 1500
    opts = dict(SCENARIOS[name])
    balance = opts.pop("balance", 10000.0)
    symbols = ["EURUSD", "GBPUSD"]
    seed = opts.pop("seed", 7)                              # synthetic data seed (scenario or argv[3])
    drift = opts.pop("drift", 0.0)                          # price drift per M5 bar (synthetic only)
    target_rr = opts.pop("target_rr", None)                # sim-only: TP needs a target; null in risk.json
    if len(sys.argv) > 3:
        seed = int(sys.argv[3])

    base = json.loads((ROOT / "config" / "framework.json").read_text())
    entries = []
    for s in base["strategies"]:
        if s["type"] in SEQ_TYPES:
            entries.append({**s, "enabled": True, "params": dict(s.get("params", {}))})
    cfg = {**base, "enabled": True, "strategies": entries}
    cfg["max_spread_atr"] = cfg.get("max_spread_atr", 0.25)
    pcfg = {**load_prop_config(), "enabled": True}
    rules = PropRules.from_dict(pcfg)
    tfs = e2e.required_timeframes(cfg["strategies"], cfg.get("timeframe", "M5"))
    per, index, source = e2e.build_data(symbols, bars, seed, None, 1.0, tuple(tfs))
    if drift:
        apply_drift(per, drift)
    spreads, commission = e2e.cost_model(symbols)

    tmp = Path(tempfile.mkdtemp(prefix="algolab-livesim-"))
    old_state, old_send = ops_state.STATE_DIR, alerts.send
    sent: list[str] = []
    collect = _Collect()
    logging.getLogger().addHandler(collect)
    logging.getLogger().setLevel(logging.INFO)
    ops_state.STATE_DIR = tmp / "state"
    alerts.send = lambda text, *a, **k: sent.append(text) or True
    try:
        sim = PegSim(per, index, spreads, balance, ltf=tfs[0], commission_per_lot=commission, **opts)
        personal = None
        if target_rr is not None:
            from algolab.live.framework_runner import PERSONAL_CONFIG
            personal = dataclasses.replace(load_personal(PERSONAL_CONFIG), target_rr=float(target_rr))
        out = asyncio.run(loop(sim, symbols, cfg, pcfg, 130, personal=personal))
        checks = e2e.check_invariants(sim, out["curve"], rules, cfg)
        remainders_file = ops_state.STATE_DIR / "peg_remainders.json"
        remainders = json.loads(remainders_file.read_text()) if remainders_file.exists() else []
    finally:
        ops_state.STATE_DIR, alerts.send = old_state, old_send
        logging.getLogger().removeHandler(collect)

    checks = checks + exit_checks(sim, out["events"])
    why = {}
    for r in out["results"]:
        if not r.get("executed", True):
            key = str(r.get("why", "?"))[:90]
            why[key] = why.get(key, 0) + 1
    pnl = [t["pnl"] for t in sim.trades]
    fw_reasons: dict[str, int] = {}
    for e in out["events"]:
        fw_reasons[e["reason"]] = fw_reasons.get(e["reason"], 0) + 1
    closed_by = {}
    for t in sim.trades:
        closed_by[t["reason"]] = closed_by.get(t["reason"], 0) + 1
    print(f"scenario={name} source={source} bars={len(index)} opts={opts}")
    print(f"placements={len(sim.placements)} cancels={sim.cancels} fills={len(sim.orders)} trades={len(sim.trades)}"
          f" net={round(sum(pnl), 2) if pnl else 0}")
    print("sizes placed:", sorted({p[3] for p in sim.placements})[:10])
    print("refusals / not executed:")
    for k, v in sorted(why.items(), key=lambda kv: -kv[1])[:12]:
        print(f"  {v:4d}  {k}")
    print("remainders left:", remainders)
    print("checks:", [(c["name"], c["ok"]) for c in checks] if checks and "name" in checks[0] else checks)
    print("framework events:", fw_reasons)
    print("profit-side exits:", profit_side_exits(sim, out["events"]))
    print("trade close reasons:", closed_by)
    print("alerts:", len(sent))
    log_counts: dict[str, int] = {}
    for line in collect.lines:
        head = " ".join(line.split(": ", 1)[1].split()[:3]) if ": " in line else line
        log_counts[line.split(" ")[0] + " " + head] = log_counts.get(line.split(" ")[0] + " " + head, 0) + 1
    print("log lines (top):")
    for k, v in sorted(log_counts.items(), key=lambda kv: -kv[1])[:15]:
        print(f"  {v:4d}  {k}")
    print("state dir (temp):", tmp)


if __name__ == "__main__":
    main()
