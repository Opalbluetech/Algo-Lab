"""Out-of-sample validation gate.

Required before the live pipeline may trade:

  Framework replay: every ENABLED framework strategy that the replay supports is run through the same
  run_framework() code path the live cycle uses, on REAL data for the timeframes the config names (never
  synthetic data), with the broker simulated. It must pass the invariant checks and clear trade-count and
  profit-factor thresholds. An enabled strategy the replay cannot test fails the gate, and so does a run
  with no enabled strategy at all, so nothing untested can trade.

The legacy strategy.json rule was retired in Phase 1 (see retired/).

The result goes to reports/validation.json and is bound to a fingerprint of every setting that affects trading
(framework config, enabled strategies, costs, thresholds). Changing any of those makes the report stale
until `algolab validate` runs again. Passing does not guarantee future profit."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

from algolab.ops.state import now_utc
from algolab.profile import ROOT

REPORT = ROOT / "reports" / "validation.json"
# The five plan 6.3 sequence strategies. They replay through the same run_framework path live uses (groups,
# ladder, prop checks), so the replay tests them as they will trade (plan 6.14).
SEQ_TYPES: tuple[str, ...] = ("seq_engulfing", "seq_engulfing_fail", "seq_ocl", "seq_ocl_sell_fail_top",
                              "seq_ocl_sell_fail_bottom")
REPLAY_TYPES: tuple[str, ...] = ("discovered",) + SEQ_TYPES   # strategy types the replay can test
FRAMEWORK_CONFIG = ROOT / "config" / "framework.json"
REPLAY_DEFAULTS = {"framework_min_trades": 30, "framework_min_profit_factor": 1.2,
                   "framework_replay_bars": 6000, "framework_replay_seed": 7}


def _enabled(entry: dict) -> bool:
    """The same switch the live cycle uses (default off). Imported here to keep this module light."""
    from algolab.framework.strategies import registry
    return registry.enabled(entry)

def _enabled_symbols() -> list[str]:
    """The traded symbols: ENABLED framework.json symbols, falling back to ops.json (plan Phase 8)."""
    from algolab.framework import scope
    ops = json.loads((ROOT / "config" / "ops.json").read_text(encoding="utf-8"))["symbols"]
    fw = json.loads(FRAMEWORK_CONFIG.read_text(encoding="utf-8"))   # the same file the gate fingerprints
    return scope.enabled_symbols_from(fw, ops)


def _fingerprint_payload(item: bool) -> dict:
    """Every setting that affects what trades. item=False is the whole-framework gate (validation.json): it keeps the
    strategies' enabled flags and the enabled symbols. item=True is the base for PER-ITEM records: it drops the
    enabled flags and the symbols list, so promoting one item does not re-validate the others (owner decision a).
    Trading parameters, costs and shared settings are in both."""
    fw = json.loads(FRAMEWORK_CONFIG.read_text())
    fw_top = {k: fw.get(k) for k in ("enabled", "timeframe", "max_open", "risk_per_trade",
                                     "max_lots", "max_spread_atr", "max_margin_use", "magic")}
    if item:
        # The timeframe set is fingerprinted once, per item, in scope.item_fingerprint. Keeping the top-level timeframe
        # here would make every record stale the moment a set is activated.
        fw_top.pop("enabled")
        fw_top.pop("timeframe")
    else:
        from algolab.framework import scope
        fw_top["timeframe_set"] = scope.active_timeframe_set(fw)
    strategies = []
    for e in fw["strategies"]:
        params = {k: v for k, v in (e.get("params") or {}).items() if k not in ("htf", "mtf", "ltf", "timeframe")}
        strategies.append([e["type"], _enabled(e), params] if not item else [e["type"], params])
    payload = {
        "framework": fw_top,
        "framework_strategies": strategies,
        "costs": json.loads((ROOT / "config" / "backtest.json").read_text())["costs"],
        "validation": json.loads((ROOT / "config" / "validation.json").read_text()),
        "personal": json.loads((ROOT / "config" / "risk.json").read_text()),
        "prop": json.loads((ROOT / "config" / "prop.json").read_text()),
        "ops": json.loads((ROOT / "config" / "ops.json").read_text()),
        "live": json.loads((ROOT / "config" / "live.json").read_text()),
    }
    if not item:
        payload["symbols"] = _enabled_symbols()
    return payload


def _hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def config_fingerprint() -> str:
    """Whole-framework fingerprint. Any change makes the validation.json report stale."""
    return _hash(_fingerprint_payload(item=False))


def item_base_fingerprint() -> str:
    """Base fingerprint for per-item records (see _fingerprint_payload)."""
    return _hash(_fingerprint_payload(item=True))


def framework_replay(cfg: dict, keep_fraction: float = 1.0, symbols=None, only_strategy=None, timeframe=None,
                     entry_only: bool = False) -> dict:
    """Replay the enabled framework strategies on real data. Returns passed=False with reasons when anything
    enabled cannot be tested, when data is missing, or when results miss the thresholds.

    Per-item validation (plan Phase 8) narrows the replay with two optional arguments:
      symbols        - replay these symbols only (default: the profile's symbol list, as before);
      only_strategy  - replay this framework.json strategies[index] alone, whatever its enabled flag says.
    With both left as None the behaviour is unchanged."""
    from algolab.framework.e2e import run_e2e
    from algolab.framework.prop import load_prop_config
    from algolab.framework import scope

    fw = json.loads(FRAMEWORK_CONFIG.read_text())
    if timeframe is not None:                 # validate against a set (e.g. a PENDING one), in memory only
        fw = scope.with_timeframe_set(fw, timeframe)
    # The exact framework.json positions to replay. Selection is by index, never by type: two entries can share a
    # type (two "discovered" candidates on different symbols), and a type match would replay both.
    if only_strategy is not None:
        selected = [only_strategy]
    elif entry_only:
        # Per-item symbol runs: the entries' own enabled flags decide, not the framework's top-level switch (which
        # stays off until the whole framework is validated). Otherwise a symbol could never pass on its own.
        selected = [i for i, e in enumerate(fw["strategies"]) if _enabled(e)]
    else:
        selected = [i for i, e in enumerate(fw["strategies"]) if fw.get("enabled") and _enabled(e)]
    enabled = [fw["strategies"][i]["type"] for i in selected]
    if not enabled:
        # Fail closed: a validation with nothing to test must not pass (plan Phase 1).
        return {"passed": False, "types": [], "trades": 0, "net": 0.0, "profit_factor": None,
                "reasons": ["no framework strategies enabled: nothing to validate (enable a seq_* strategy)"]}
    untested = sorted(set(enabled) - set(REPLAY_TYPES))
    if untested:
        return {"passed": False, "types": enabled, "trades": 0, "net": 0.0, "profit_factor": None,
                "reasons": [f"no replay validation for enabled strategy {t}: disable it or add replay support"
                            for t in untested]}

    # The replay loads exactly the timeframes the replayed entries name in their config (htf, ltf, timeframe),
    # the same selection run_e2e makes by type. A strategy on H4 therefore needs {SYMBOL}_H4.csv.
    from algolab.framework.e2e import required_timeframes
    replayed = [fw["strategies"][i] for i in selected]
    tfs = required_timeframes(replayed, fw.get("timeframe", "M5"))
    symbols = list(symbols) if symbols is not None else load_profile_symbols()
    if not symbols:
        return {"passed": False, "types": enabled, "trades": 0, "net": 0.0, "profit_factor": None,
                "reasons": ["no symbols to replay: fail closed"]}
    data = ROOT / "data"
    missing = [s for s in symbols for tf in tfs if not (data / f"{s}_{tf}.csv").exists()]
    if missing:
        return {"passed": False, "types": enabled, "trades": 0, "net": 0.0, "profit_factor": None,
                "reasons": [f"real {'/'.join(tfs)} data missing for replay: {sorted(set(missing))[:5]}"]}

    defaults = {**REPLAY_DEFAULTS, **{k: cfg[k] for k in REPLAY_DEFAULTS if k in cfg}}
    from algolab.framework.strategies.seq import funnel as F
    try:
        with F.collect() as gate_counts:          # seq_* gate funnel for the report; counting changes no decision
            rep = run_e2e(symbols, bars=int(defaults["framework_replay_bars"]),
                          seed=int(defaults["framework_replay_seed"]), data_dir=data,
                          prop_enabled=bool(load_prop_config().get("enabled")),   # the same prop setting live uses (M1)
                          strategy_types=tuple(enabled), keep_fraction=keep_fraction,
                          framework_cfg=fw,   # always this root's framework file, never the profile's default
                          strategy_indexes=tuple(selected))
    except ValueError as e:
        # Audit A9: the replay cannot convert a symbol's P&L to USD from the data it has. Not validatable.
        return {"passed": False, "types": enabled, "trades": 0, "net": 0.0, "profit_factor": None,
                "reasons": [f"replay cannot run: {e}"]}
    pnls = [float(t["pnl"]) for t in rep["trade_log"]]
    gains, losses = sum(x for x in pnls if x > 0), -sum(x for x in pnls if x <= 0)
    pf = round(gains / losses, 3) if losses > 0 else None
    net = round(sum(pnls), 2)

    reasons = []
    if not str(rep["data"]).startswith("CSV"):
        reasons.append("replay did not use real data (synthetic data cannot validate a strategy)")
    failed = [c["name"] for c in rep["checks"] if not c["ok"]]
    if failed:
        reasons.append("replay invariant checks failed: " + ", ".join(failed))
    if len(pnls) < int(defaults["framework_min_trades"]):
        reasons.append(f"replay produced {len(pnls)} trades (need {defaults['framework_min_trades']})")
    if net <= 0:
        reasons.append(f"replay net {net} not positive")
    if pf is not None and pf < float(defaults["framework_min_profit_factor"]):
        reasons.append(f"replay profit factor {pf} below {defaults['framework_min_profit_factor']}")
    return {"passed": not reasons, "reasons": reasons or ["replay gates passed"], "types": enabled,
            "trades": len(pnls), "net": net, "profit_factor": pf, "data": rep["data"],
            "funnel": gate_counts.as_dict()}

def load_profile_symbols() -> list[str]:
    """Symbols the validation replays: the ENABLED framework symbols, fallback ops.json (plan Phase 8).
    config/symbols.json is the broker's offer list, not a trading list, so it is not read."""
    return _enabled_symbols()

def run_validation() -> dict:
    cfg = json.loads((ROOT / "config" / "validation.json").read_text())
    framework = framework_replay(cfg, keep_fraction=1.0)
    reasons = [f"framework replay: {r}" for r in framework["reasons"] if "passed" not in r]
    result = {"passed": framework["passed"], "reasons": reasons or ["all gates passed"],
              "framework": framework, "fingerprint": config_fingerprint(), "ts": now_utc().isoformat()}
    REPORT.parent.mkdir(exist_ok=True)
    REPORT.write_text(json.dumps(result, indent=2, default=str))
    return result

def validation_gate() -> tuple[bool, str]:
    """Used by the live pipeline. Fail closed when the report is missing, failed, old, or for other settings."""
    max_age = json.loads((ROOT / "config" / "validation.json").read_text())["max_age_days"]
    if not REPORT.exists():
        return False, "strategy not validated (run: algolab validate)"
    res = json.loads(REPORT.read_text())
    age = (now_utc() - datetime.fromisoformat(res["ts"])).days
    if age > max_age:
        return False, f"validation is {age} days old (run: algolab validate)"
    if res.get("fingerprint") != config_fingerprint():
        return False, "settings changed since validation (run: algolab validate)"
    if not res["passed"]:
        return False, "validation failed: " + "; ".join(res["reasons"])
    return True, "validated"
