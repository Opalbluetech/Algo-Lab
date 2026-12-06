"""Automatic tuning for the framework's ported strategies: Optuna search, holdout gate, and an approved commit.

Scope: backtest, optimizer and feedback loop. Nothing here places orders. The tuner changes only the strategy
block in config/framework.json (and the ML model file), and only when a candidate is approved.

  1. The history is split into three windows: search [0, train), holdout [train, 1 - sealed) and a SEALED tail
     [1 - sealed, 1). The optimizer never reads the sealed tail; `run_sealed_test` evaluates it once per
     parameter set. Each holdout selection is counted in state/holdout_ledger.json; past max_holdout_uses the
     window is no longer out-of-sample and the candidate cannot be applied.
  2. A trial is one framework replay (framework/e2e.py) of the target strategy with the trial's parameters,
     on the search window, with prop rules off (the tuner ranks trade quality, not prop gating). Trials whose
     replay fails its invariants are scored FAILED: an untrusted replay is never used.
  3. Optuna (TPE) proposes parameters from config/autotune.json "search_space". "ml_threshold" is part of the
     space too (0.0 = ML filter off). Inside a trial, the ML model is fitted on the early part of the trades
     and scored on the later part, so a trial never sees the data it is scored on.
  4. The best candidate and the current settings are both scored on the holdout. The candidate must pass the
     holdout gate and beat the current settings by min_improvement_pct.
  5. A candidate is applied only when it is approved (config "auto_apply": true, or `algolab optimize --apply`).
     Applying writes the strategy block (backup kept), saves the model the candidate was scored with, and runs
     the formal validation. If validation fails, the previous framework file and model are restored.
     Without approval a better candidate is saved to state/pending_candidate.json and nothing changes.
  6. Results go to reports/autotune_latest.json, and an alert is sent.

Real history is required: with no CSV files in data/ the tuner refuses to run, unless config sets
allow_synthetic (tests only).
"""
from __future__ import annotations

import json
import math
import shutil
from pathlib import Path
from typing import Any

import pandas as pd

from algolab.backtest.engine import trade_metrics
from algolab.backtest.validate import run_validation
from algolab.framework.e2e import WindowData, build_window, required_timeframes, run_e2e
from algolab.framework.timeframe import TimeFrame
from algolab.ml import features as F
from algolab.ml import model as M
from algolab.ops import alerts
from algolab.ops import state as ops_state
from algolab.ops.state import atomic_write_text, now_utc, read_json, write_json
from algolab.profile import ROOT

WARMUP = 300                        # clock bars before each window, so indicators are warm
REPORTS = ROOT / "reports"
DATA_DIR = ROOT / "data"
FW_CONFIG = ROOT / "config" / "framework.json"
CFG_FILE = ROOT / "config" / "autotune.json"
FAILED = -1e12
PENDING = "pending_candidate.json"
LEDGER = "holdout_ledger.json"


def SYMBOLS() -> list[str]:
    return list(ops_state.ops_config()["symbols"])


def _cfg() -> dict:
    return json.loads(CFG_FILE.read_text())


def _load_fw() -> dict:
    return json.loads(FW_CONFIG.read_text())


def _initial_balance() -> float:
    return float(json.loads((ROOT / "config" / "backtest.json").read_text())["costs"]["initial_balance"])


def _target(cfg: dict) -> str:
    t = cfg.get("strategy_type")
    if not t:
        raise ValueError("autotune strategy_type is not set in config/autotune.json")
    return t


def _entry(fw: dict, strategy_type: str) -> dict:
    for e in fw["strategies"]:
        if e["type"] == strategy_type:
            return e
    raise ValueError(f"strategy {strategy_type!r} is not in config/framework.json")


def windows(cfg: dict) -> dict[str, tuple]:
    """search, holdout and sealed windows. With window_dates (calendar UTC times) the cut points stay fixed as
    history grows, which keeps the holdout honest (audit H4). Without it, fractions of the history (synthetic
    test data only; run_autotune refuses real history without window_dates)."""
    wd = cfg.get("window_dates")
    if wd:
        s, h = pd.Timestamp(wd["search_end"]), pd.Timestamp(wd["holdout_end"])
        if not s < h:
            raise ValueError("window_dates: search_end must be before holdout_end")
        return {"search": (None, s), "holdout": (s, h), "sealed": (h, None)}
    train, sealed = float(cfg["train_frac"]), float(cfg["sealed_frac"])
    return {"search": (0.0, train), "holdout": (train, 1.0 - sealed), "sealed": (1.0 - sealed, 1.0)}


def window_data(symbols: list[str], tfs: tuple[str, ...], window: tuple[float, float], warm: int,
                data_dir: Path | None, allow_synthetic: bool, synthetic_bars: int, seed: int) -> WindowData:
    w = build_window(symbols, synthetic_bars, seed, data_dir, tfs=tuple(tfs), window=window, warm=warm)
    if w.source.startswith("SYNTHETIC") and not allow_synthetic:
        raise ValueError("autotune needs real history: no CSV files for these symbols in data/ "
                         "(allow_synthetic is for tests only)")
    return w


def to_trades(trade_log: list[dict], clock_seconds: int) -> pd.DataFrame:
    """Replay trade records to the table the ML dataset reads. The signal bar is the clock bar before the
    entry: features at the signal bar use only closed bars, so the model sees nothing from the entry bar."""
    rows = []
    for t in trade_log:
        entry = pd.Timestamp(t["entry_time"])
        rows.append({"symbol": t["symbol"], "entry_time": entry,
                     "signal_time": entry - pd.Timedelta(clock_seconds, unit="s"),
                     "pnl": float(t["pnl"]), "reason": t.get("reason")})
    return pd.DataFrame(rows, columns=["symbol", "entry_time", "signal_time", "pnl", "reason"])


def run_trades(params: dict, fw: dict, strategy_type: str, data: WindowData,
               start: pd.Timestamp | None = None):
    """Replay the target strategy with `params` on `data`. Returns (trades, features by symbol), or None when
    the replay is not trustworthy (its invariants failed). Trades that open before `start` are dropped."""
    res = run_e2e(list(data.per), bars=0, seed=0, data_dir=None, prop_enabled=False,
                  framework_cfg=fw, strategy_types=(strategy_type,),
                  strategy_params={strategy_type: params}, prebuilt=data)
    if not res.get("passed"):
        return None
    tr = to_trades(res["trade_log"], TimeFrame(data.tfs[0]).seconds)
    if start is not None and not tr.empty:
        tr = tr[tr["entry_time"] >= start].reset_index(drop=True)
    clock = data.tfs[0]
    feats = {s: F.build(per[clock], rsi_n=params.get("rsi_n", 14), atr_n=params.get("atr_n", 14))
             for s, per in data.per.items()}
    return tr, feats


def _suggest(trial, space: dict) -> dict:
    out: dict[str, Any] = {}
    for name, spec in space.items():
        kind = spec["type"]
        if kind == "int":
            out[name] = trial.suggest_int(name, spec["low"], spec["high"])
        elif kind == "float":
            out[name] = trial.suggest_float(name, spec["low"], spec["high"])
        elif kind == "categorical":
            out[name] = trial.suggest_categorical(name, spec["choices"])
        else:
            raise ValueError(f"search_space {name}: unknown type {kind!r}")
    return out


def _inner_score(tr: pd.DataFrame, feats, thr: float, cfg: dict):
    """Score = expectancy * sqrt(trades) on the later part of the search trades. The ML model is fitted
    only on the earlier part."""
    if tr.empty:
        return None, 0
    tr = tr.sort_values("entry_time")
    cut = int(len(tr) * cfg["inner_fit_frac"])
    fit_part, eval_part = tr.iloc[:cut], tr.iloc[cut:]
    if thr > 0:
        X, y = M.dataset(fit_part, feats)
        if len(X) < M.MIN_TRADES or y.nunique() < 2:
            return None, 0
        model = M.fit(X, y)
        Xe, _ = M.dataset(eval_part, feats)
        if Xe.empty:
            return None, 0
        accepted = eval_part.loc[Xe.index][M.proba(model, Xe) >= thr]
    else:
        accepted = eval_part
    n = len(accepted)
    if n < cfg["min_eval_trades"]:
        return None, n
    return float(accepted["pnl"].mean()) * math.sqrt(n), n


def _objective(search: WindowData, fw: dict, strategy_type: str, cfg: dict):
    space = cfg["search_space"]

    def objective(trial) -> float:
        raw = _suggest(trial, space)
        thr = float(raw.pop("ml_threshold", 0.0))
        res = run_trades(raw, fw, strategy_type, search)
        if res is None:
            trial.set_user_attr("trades", 0)
            return FAILED
        tr, feats = res
        score, n = _inner_score(tr, feats, thr, cfg)
        trial.set_user_attr("trades", n)
        return FAILED if score is None else score
    return objective


def _evaluate(params: dict, thr: float, search: WindowData, hold: WindowData, hold_start: pd.Timestamp,
              fw: dict, strategy_type: str, cfg: dict):
    """Fit on the search window, then score on the holdout. Returns (metrics or None, model or None)."""
    model = None
    if thr > 0:
        res = run_trades(params, fw, strategy_type, search)
        if res is None:
            return None, None
        tr_s, feats_s = res
        X, y = M.dataset(tr_s, feats_s)
        try:
            model = M.fit(X, y)
        except ValueError:
            return None, None
    res = run_trades(params, fw, strategy_type, hold, start=hold_start)
    if res is None:
        return None, None
    tr_h, feats_h = res
    accepted = tr_h
    if thr > 0 and not tr_h.empty:
        Xh, _ = M.dataset(tr_h, feats_h)
        accepted = tr_h.loc[Xh.index][M.proba(model, Xh) >= thr]
    return trade_metrics(accepted, _initial_balance()), model


def _gate(m: dict, cfg: dict) -> tuple[bool, list[str]]:
    reasons = []
    if m["trades"] < cfg["min_holdout_trades"]:
        reasons.append(f"holdout trades {m['trades']} below {cfg['min_holdout_trades']}")
    if m["expectancy"] <= 0:
        reasons.append("holdout expectancy not positive")
    pf = m["profit_factor"]
    if pf is not None and pf < cfg["min_profit_factor"]:
        reasons.append(f"holdout profit factor {pf} below {cfg['min_profit_factor']}")
    return not reasons, reasons


def _better(new: dict, cur: dict, cfg: dict) -> bool:
    ne, ce = new["expectancy"], cur["expectancy"]
    if ce <= 0:
        return ne > ce
    return ne >= ce * (1 + cfg["min_improvement_pct"] / 100)


def _trials(study) -> list[dict]:
    out = []
    for t in study.trials:
        if t.state.name == "COMPLETE" and t.value > FAILED:
            out.append({"number": t.number, "score": round(t.value, 4),
                        "trades": t.user_attrs.get("trades"), **t.params})
    return out


def _window_key(hold_start) -> str:
    """The ledger key is the holdout's configured boundary, not the first bar found: it does not move with data."""
    if isinstance(hold_start, (pd.Timestamp, str)):
        return f"hold={pd.Timestamp(hold_start).isoformat()}"
    return f"hold={hold_start}"


def _check_pinned(cfg: dict) -> None:
    """Real history needs calendar window dates (audit H4). Synthetic test data may use fractions."""
    if not cfg.get("window_dates") and not cfg.get("allow_synthetic"):
        raise ValueError("pin window_dates in config/autotune.json: real-history windows must be calendar dates "
                         "(a fraction of the history moves as data grows, audit H4)")


def _ledger_uses(key: str) -> int:
    return int(read_json(LEDGER, {}).get(key, 0))


def _ledger_bump(key: str) -> int:
    led = read_json(LEDGER, {})
    led[key] = int(led.get(key, 0)) + 1
    write_json(LEDGER, led)
    return led[key]


def decide_apply(better: bool, exhausted: bool, auto_apply: bool, approve: bool) -> bool:
    """A candidate changes live settings only when it is better, the holdout is still fresh, and a person
    approved it (approve=True) or the config explicitly allows automatic application."""
    return bool(better and not exhausted and (auto_apply or approve))


def write_strategy(strategy_type: str, params: dict, ml_threshold: float, reason: str) -> Path:
    """Back up config/framework.json, then write the strategy's params and ML threshold atomically.
    Returns the backup path. Other framework keys are kept as they are."""
    hist = ops_state.STATE_DIR / "param_history"
    hist.mkdir(parents=True, exist_ok=True)
    backup = hist / f"framework_{now_utc().strftime('%Y%m%dT%H%M%S%fZ')}.json"
    shutil.copy(FW_CONFIG, backup)
    fw = _load_fw()
    entry = _entry(fw, strategy_type)
    entry["params"] = {**entry.get("params", {}), **params}
    entry["ml_threshold"] = float(ml_threshold)
    entry["tuned"] = {"ts": now_utc().isoformat(), "reason": reason}
    atomic_write_text(FW_CONFIG, json.dumps(fw, indent=2) + "\n")
    return backup


def restore_strategy(backup: Path) -> None:
    shutil.copy(backup, FW_CONFIG)


def commit_candidate(strategy_type: str, params: dict, ml_threshold: float, model) -> dict:
    """Apply an approved candidate: write the strategy block, save the model it was scored with (or remove
    the model file when the ML filter is off), then run the formal validation. If validation fails, the
    previous framework file and model are put back."""
    model_file = M.MODEL_FILE
    sums_file = M.checksum_file()
    old_model = model_file.read_bytes() if model_file.exists() else None
    old_sums = sums_file.read_bytes() if sums_file.exists() else None
    old_fw = FW_CONFIG.read_bytes()

    def restore() -> None:
        FW_CONFIG.write_bytes(old_fw)
        if old_model is not None:
            model_file.write_bytes(old_model)
            if old_sums is not None:
                sums_file.write_bytes(old_sums)
            else:
                sums_file.unlink(missing_ok=True)
        else:
            M.remove()

    try:
        backup = write_strategy(strategy_type, params, ml_threshold,
                                reason=f"autotune {now_utc().date().isoformat()}")
        if model is not None:
            M.save(model)
        else:
            M.remove()
        formal = run_validation()
    except Exception as e:
        # Any failure after the first write puts the old framework file and model back (audit M5).
        restore()
        return {"applied": False, "rolled_back": True, "backup": None,
                "reasons": [f"apply failed ({type(e).__name__}); previous settings restored"]}

    if formal["passed"]:
        return {"applied": True, "rolled_back": False, "backup": str(backup),
                "reasons": ["candidate applied; formal validation passed"]}

    restore()
    return {"applied": False, "rolled_back": True, "backup": str(backup),
            "reasons": ["formal validation failed after update: " + "; ".join(formal["reasons"])]}


def run_sealed_test(force: bool = False) -> dict:
    """One-time evaluation of the CURRENT settings on the sealed tail. The optimizer never reads this data.
    Refuses to run twice for the same settings unless force=True (each extra look weakens the seal)."""
    cfg = _cfg()
    fw = _load_fw()
    t = _target(cfg)
    entry = _entry(fw, t)
    fingerprint = json.dumps(entry, sort_keys=True, default=str)
    prev = read_json("sealed_result.json", None)
    if prev and prev.get("fingerprint") == fingerprint and not force:
        return {**prev, "already_run": True}

    tfs = required_timeframes([entry], fw.get("timeframe", "M5"))
    W = windows(cfg)
    search = window_data(SYMBOLS(), tfs, W["search"], WARMUP, DATA_DIR, cfg["allow_synthetic"],
                         cfg["synthetic_bars"], cfg["seed"])
    sealed = window_data(SYMBOLS(), tfs, W["sealed"], WARMUP, DATA_DIR, cfg["allow_synthetic"],
                         cfg["synthetic_bars"], cfg["seed"])
    _check_pinned(cfg)
    m, _ = _evaluate(entry.get("params", {}), float(entry.get("ml_threshold", 0.0)),
                     search, sealed, sealed.start, fw, t, cfg)
    ok, reasons = (False, ["ML model could not be fitted"]) if m is None else _gate(m, cfg)
    result = {"ts": now_utc().isoformat(), "fingerprint": fingerprint, "strategy_type": t,
              "params": entry.get("params", {}), "ml_threshold": entry.get("ml_threshold", 0.0),
              "metrics": m, "passed": ok, "reasons": reasons or ["sealed test passed"], "already_run": False}
    write_json("sealed_result.json", result)
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "sealed.json").write_text(json.dumps(result, indent=2, default=str))
    return result


def run_autotune(approve: bool = False) -> dict:
    """Search, gate and (only when approved) commit. approve=True is the explicit human sign-off."""
    import optuna

    optuna.logging.set_verbosity(optuna.logging.WARNING)
    cfg = _cfg()
    fw = _load_fw()
    t = _target(cfg)
    entry = _entry(fw, t)
    tfs = required_timeframes([entry], fw.get("timeframe", "M5"))
    W = windows(cfg)
    search = window_data(SYMBOLS(), tfs, W["search"], WARMUP, DATA_DIR, cfg["allow_synthetic"],
                         cfg["synthetic_bars"], cfg["seed"])
    hold = window_data(SYMBOLS(), tfs, W["holdout"], WARMUP, DATA_DIR, cfg["allow_synthetic"],
                       cfg["synthetic_bars"], cfg["seed"])
    _check_pinned(cfg)

    study = optuna.create_study(direction="maximize",
                                sampler=optuna.samplers.TPESampler(seed=cfg["seed"]))
    study.optimize(_objective(search, fw, t, cfg), n_trials=cfg["n_trials"], show_progress_bar=False)
    if study.best_value <= FAILED / 2:
        raise ValueError("no trial produced enough trades; check data and search ranges")
    best = study.best_trial
    bparams = {k: v for k, v in best.params.items() if k != "ml_threshold"}
    bthr = float(best.params.get("ml_threshold", 0.0))

    cur_params, cur_thr = entry.get("params", {}), float(entry.get("ml_threshold", 0.0))
    cur_m, _ = _evaluate(cur_params, cur_thr, search, hold, hold.start, fw, t, cfg)
    new_m, new_model = _evaluate(bparams, bthr, search, hold, hold.start, fw, t, cfg)

    # Every selection on this holdout window is counted. Past the limit it is no longer out-of-sample.
    key = _window_key(W["holdout"][0])
    uses = _ledger_bump(key)
    exhausted = uses > int(cfg["max_holdout_uses"])

    cur_ok = cur_m is not None and _gate(cur_m, cfg)[0]
    auto = bool(cfg.get("auto_apply", False)) or approve
    if new_m is None:
        new_ok, gate_reasons = False, ["ML model could not be fitted on search data"]
    else:
        new_ok, gate_reasons = _gate(new_m, cfg)
    better = new_ok and (not cur_ok or _better(new_m, cur_m, cfg))
    apply = decide_apply(better, exhausted, bool(cfg.get("auto_apply", False)), approve)

    if not new_ok:
        reasons = gate_reasons
    elif exhausted:
        reasons = [f"holdout window already used {uses - 1} times (limit {cfg['max_holdout_uses']}); "
                   "it is no longer out-of-sample. Run `algolab sealed` before trusting a new candidate"]
    elif not better:
        reasons = ["candidate passed the holdout gate but does not beat current settings by "
                   f"{cfg['min_improvement_pct']}%"]
    elif not auto:
        reasons = ["candidate beats current settings on holdout; awaiting approval "
                   "(review reports/autotune_latest.json, then run: algolab optimize --apply)"]
    else:
        reasons = ["candidate beats current settings on holdout"]

    candidate = {"strategy_type": t, "params": bparams, "ml_threshold": bthr}
    result = {"ts": now_utc().isoformat(), "applied": False, "rolled_back": False,
              "reasons": reasons, "holdout_uses": uses,
              "current": {"params": cur_params, "ml_threshold": cur_thr, "holdout": cur_m},
              "candidate": {**candidate, "holdout": new_m},
              "trials": _trials(study), "trials_total": len(study.trials)}

    if better and not auto:
        write_json(PENDING, {"ts": now_utc().isoformat(), **candidate,
                             "holdout": new_m, "current_holdout": cur_m})

    if apply:
        (ops_state.STATE_DIR / PENDING).unlink(missing_ok=True)   # applied: the pending candidate is consumed
        res = commit_candidate(t, bparams, bthr, new_model)
        result["applied"] = res["applied"]
        result["rolled_back"] = res["rolled_back"]
        result["reasons"] = res["reasons"]
        if res["applied"]:
            alerts.send(f"autotune applied to {t}: holdout expectancy {new_m['expectancy']} over "
                        f"{new_m['trades']} trades, threshold {bthr}. Backup {Path(res['backup']).name}",
                        "WARNING")
        else:
            alerts.send("autotune rolled back: " + res["reasons"][0], "WARNING")

    REPORTS.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, indent=2, default=str)
    (REPORTS / "autotune_latest.json").write_text(text)
    (REPORTS / f"autotune_{now_utc().strftime('%Y%m%dT%H%M%S%fZ')}.json").write_text(text)
    return result
