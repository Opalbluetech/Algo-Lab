"""Trade setup for the dashboard header: HTF, LTF, risk per trade and symbols.

Pure functions over config files, standard library only, so they can be tested without the dashboard stack.

Where each value lives (the keys the live code already reads):
  mtf      config/framework.json  seq_* strategies params.mtf   (the setup timeframe: the highest of the three)
  htf      config/framework.json  seq_* strategies params.htf   (+ active profile scanner.htf for the alert scan)
  ltf      config/framework.json  seq_* strategies params.ltf   (+ framework timeframe and cycle_interval_minutes)
Order is enforced on save: MTF > HTF > LTF.
  risk     config/framework.json  risk_per_trade                (+ config/live.json risk_per_trade)
  symbols  config/ops.json        symbols

The aggressive / conservative split is not stored here: it is config/risk.json aggressive_share_pct, edited through
/api/personal (framework/personal.py checks its range). Conservative is 100 minus aggressive.

The LTF is also the cycle length: the scheduler refuses to run a cycle whose interval differs from the LTF (fail
closed), so save_setup sets framework timeframe and cycle_interval_minutes to the LTF. The scheduler's own
ALGOLAB_CYCLE_MINUTES must be changed to match (systemd unit or Windows task); the dashboard cannot do that.

Changing htf, mtf, ltf or risk changes the config fingerprint in backtest/validate.py, so the last validation goes
stale and trading stops until `algolab validate` runs again. save_setup reports this as needs_validate.

Writes need DASH_ALLOW_WRITES=true (the same gate as Promote). Every value is checked before any file is touched.
Each file is backed up to <name>.bak and replaced atomically. Nothing here places orders or touches DRY_RUN."""
from __future__ import annotations

import json
import math
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from algolab.ops import state as st
from algolab.profile import ROOT

# Every timeframe the framework supports (framework/timeframe.py TimeFrame). Each of MTF, HTF and LTF picks from all of them.
TF_CHOICES = ("M1", "M5", "M15", "M30", "H1", "H4", "D1")
TF_MINUTES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}
RISK_MIN_PCT = 0.1
RISK_ABS_MAX_PCT = 3.0          # never above 3% of equity per trade, whatever the config says
MAX_SYMBOLS = 20
SYM_RE = re.compile(r"^[A-Z0-9]{3,6}$")
SEQ_PREFIX = "seq_"              # the live sequence strategies whose htf/mtf/ltf the header controls


class SetupError(ValueError):
    """A setup that cannot be saved. The message is safe to show in the dashboard."""


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _profile_name() -> str:
    return os.getenv("ALGOLAB_PROFILE", "local")   # same default as algolab.profile.load_profile


def _seq_entries(fw: dict) -> list[dict]:
    return [e for e in fw.get("strategies", []) if str(e.get("type", "")).startswith(SEQ_PREFIX)]


def risk_cap_pct(ops: dict) -> float:
    """Per-trade risk may not exceed the daily loss limit in ops.json, or RISK_ABS_MAX_PCT."""
    dl = ((ops.get("risk") or {}).get("max_daily_loss"))
    cap = RISK_ABS_MAX_PCT if dl is None else min(RISK_ABS_MAX_PCT, float(dl) * 100)
    return round(cap, 4)


def normalize_symbol(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(raw or "").strip().upper())


def add_symbol(symbols: list[str], raw: str) -> tuple[list[str], str | None]:
    """Returns (new_list, error). The list is unchanged when there is an error."""
    sym = normalize_symbol(raw)
    if not sym:
        return list(symbols), "Enter a symbol, e.g. EURUSD"
    if not SYM_RE.match(sym):
        return list(symbols), "Use 3 to 6 letters or digits, e.g. EURUSD"
    if sym in symbols:
        return list(symbols), f"{sym} is already added"
    if len(symbols) >= MAX_SYMBOLS:
        return list(symbols), f"Maximum {MAX_SYMBOLS} symbols"
    return [*symbols, sym], None


def _symbol_names(fw: dict, ops: dict) -> list[str]:
    """The symbols the editor shows: every entry in framework.json symbols (enabled or not). Before the first seed,
    the ops.json list. Enabled state is in `symbols_enabled` on read_setup."""
    if "symbols" in fw:
        return [str(e.get("symbol", "")).upper() for e in fw["symbols"] if isinstance(e, dict) and e.get("symbol")]
    return list(ops.get("symbols", []))


def read_setup(root: Path = ROOT) -> dict:
    """The current setup as the dashboard shows it. Missing optional files give None, not an error."""
    cfg = Path(root) / "config"
    fw = _load(cfg / "framework.json")
    ops = _load(cfg / "ops.json")
    seq = _seq_entries(fw)
    params = (seq[0].get("params") or {}) if seq else {}
    profile_path = cfg / "profiles" / f"{_profile_name()}.json"
    profile_htf = _load(profile_path).get("scanner", {}).get("htf") if profile_path.exists() else None
    return {
        "htf": params.get("htf") or profile_htf,
        "mtf": params.get("mtf"),
        "ltf": params.get("ltf"),
        "risk_pct": round(float(fw["risk_per_trade"]) * 100, 4),
        "symbols": _symbol_names(fw, ops),
        "risk_cap_pct": risk_cap_pct(ops),
    }


def validate_setup(s: dict, root: Path = ROOT) -> list[str]:
    """Every problem with the setup, as a list of messages. Empty means it can be saved."""
    errs: list[str] = []
    htf, mtf, ltf = s.get("htf"), s.get("mtf"), s.get("ltf")
    for name, val in (("MTF", mtf), ("HTF", htf), ("LTF", ltf)):
        if val not in TF_CHOICES:
            errs.append(f"Pick an {name} timeframe: {', '.join(TF_CHOICES)}")
    if all(x in TF_MINUTES for x in (htf, mtf, ltf)):
        if not (TF_MINUTES[mtf] > TF_MINUTES[htf] > TF_MINUTES[ltf]):
            errs.append("Timeframes must go MTF > HTF > LTF (e.g. D1, H4, M15)")

    risk = s.get("risk_pct")
    cap = risk_cap_pct(_load(Path(root) / "config" / "ops.json"))
    if isinstance(risk, bool) or not isinstance(risk, (int, float)) or not math.isfinite(risk):
        errs.append("Risk must be a number")
    elif not (RISK_MIN_PCT <= risk <= cap):
        errs.append(f"Risk must be between {RISK_MIN_PCT}% and {cap}%")

    syms = s.get("symbols") or []
    if not syms:
        errs.append("Add at least one symbol")
    if len(syms) > MAX_SYMBOLS:
        errs.append(f"Maximum {MAX_SYMBOLS} symbols")
    bad = [x for x in syms if not SYM_RE.match(str(x))]
    if bad:
        errs.append("Invalid symbol: " + ", ".join(map(str, bad)))
    if len(set(syms)) != len(syms):
        errs.append("Duplicate symbols")
    return errs


def _write_json(path: Path, obj: dict) -> None:
    """Back up the current file, then replace it atomically so a crash never leaves half a file."""
    if path.exists():
        shutil.copy2(path, path.with_name(path.name + ".bak"))
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _audit_setup(before: dict, after: dict) -> None:
    """Plan 6.13: one audit row per changed setup field (state/setup_changes.jsonl). Setup has no secrets."""
    rows = [(k, before.get(k), after.get(k)) for k in ("htf", "mtf", "ltf", "risk_pct", "symbols")
            if before.get(k) != after.get(k)]
    if not rows:
        return
    st.STATE_DIR.mkdir(parents=True, exist_ok=True)
    ts_now = datetime.now(timezone.utc).isoformat()
    with (st.STATE_DIR / "setup_changes.jsonl").open("a", encoding="utf-8") as f:
        for field, old, new in rows:
            f.write(json.dumps({"ts": ts_now, "field": field, "old": old, "new": new}) + "\n")


def save_setup(s: dict, root: Path = ROOT, *, allow_writes: bool) -> dict:
    """Validate, then apply under the Phase 8 rules (plan 5c):
      - symbols: an added symbol becomes a DISABLED framework entry; a removed one is disabled. Nothing trades
        until its own validation passes and it is enabled.
      - timeframe pair (htf, mtf, ltf): a change becomes a PENDING set. The live params and the cycle interval
        change only when activate_timeframe() passes for every enabled item.
      - risk: written as before and flagged for re-validation.
    Returns {"written": [...], "needs_validate": bool, "timeframe_pending": dict|None, ...}."""
    from algolab.framework import scope
    snapshot = (Path(root) / "config" / "framework.json").read_bytes() \
        if (Path(root) / "config" / "framework.json").exists() else None
    if not allow_writes:
        raise SetupError("Saving is disabled. Set DASH_ALLOW_WRITES=true to allow it.")
    clean = {
        "htf": s.get("htf"),
        "mtf": s.get("mtf"),
        "ltf": s.get("ltf"),
        "risk_pct": s.get("risk_pct"),
        "symbols": [normalize_symbol(x) for x in (s.get("symbols") or [])],
    }
    errs = validate_setup(clean, root)
    if errs:
        raise SetupError("; ".join(errs))

    root = Path(root)
    cfg = root / "config"
    fw_path, live_path, ops_path = cfg / "framework.json", cfg / "live.json", cfg / "ops.json"
    ops = _load(ops_path)
    seq = _seq_entries(_load(fw_path))
    if not seq:
        raise SetupError(f"framework.json has no {SEQ_PREFIX}* strategy to set HTF, MTF and LTF on")
    before = read_setup(root)

    scope.seed_once(root, ops.get("symbols", []))
    fw = _load(fw_path)
    listed = [str(e.get("symbol", "")).upper() for e in fw["symbols"]]
    added = [x for x in clean["symbols"] if x not in listed]
    removed = [x for x in listed if x not in clean["symbols"]]
    for sym in added:
        scope.promote_symbol(root, sym, ops.get("symbols", []), source="trade_setup")
    for sym in removed:
        scope.disable_symbol(root, sym, ops.get("symbols", []))

    pending = None
    active = scope.active_timeframe_set(_load(fw_path))
    new_pair = {"ltf": clean["ltf"], "mtf": clean["mtf"], "htf": clean["htf"]}
    if new_pair != active:
        pending = scope.propose_timeframe(root, clean["ltf"], clean["mtf"], clean["htf"])

    risk_frac = round(clean["risk_pct"] / 100, 6)
    fw = _load(fw_path)
    fw["risk_per_trade"] = risk_frac
    live = _load(live_path)
    live["risk_per_trade"] = risk_frac

    written = [fw_path, live_path]
    _write_json(fw_path, fw)
    _write_json(live_path, live)

    if snapshot is not None:                 # .bak = the file as it was before this save, not an intermediate step
        fw_bak = fw_path.with_name(fw_path.name + ".bak")
        fw_bak.write_bytes(snapshot)

    after = read_setup(root)
    _audit_setup(before, after)
    if pending is not None:                  # the request is audited against the set it would replace
        _audit_setup({k: active[k] for k in ("htf", "mtf", "ltf")}, {k: pending[k] for k in ("htf", "mtf", "ltf")})
    risk_changed = before["risk_pct"] != after["risk_pct"]
    return {"written": [p.relative_to(root).as_posix() for p in written],
            "needs_validate": bool(risk_changed or pending or added),
            "timeframe_pending": pending,
            "symbols_added_disabled": added,
            "symbols_disabled": removed}
