"""Seq select tab backend: selection and pass rule, saved results, find-or-stage, the per-symbol validation key, the
job request checks, and the live view. Temp config trees only; nothing touches the real state/ or config/."""
import json
import math

import pytest

from algolab.dashboard import seq_jobs, seq_view
from algolab.framework import scope
from algolab.framework import seq_select as S

ST = {"window": (0.6, 0.8), "combos": [("H4", "H1", "M15")], "top_symbols": 5, "min_trades": 30,
      "min_profit_factor": 1.2, "seed": 7}


def _write(p, obj):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(obj, indent=2) + "\n", encoding="utf-8")


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv("ALGOLAB_PROFILE", raising=False)
    cfg = tmp_path / "config"
    _write(cfg / "framework.json", {"enabled": False, "risk_per_trade": 0.005, "timeframe": "M15",
                                    "strategies": [], "symbols": []})
    _write(cfg / "ops.json", {"symbols": ["EURUSD", "GBPUSD"], "risk": {"max_daily_loss": 0.03}})
    _write(cfg / "autotune.json", {"seq_select": {
        "window": [0.6, 0.8], "combos": [["H4", "H1", "M15"], ["H1", "M15", "M5"]],
        "top_symbols": 5, "min_trades": 30, "min_profit_factor": 1.2, "seed": 7}})
    (tmp_path / "data").mkdir()
    (tmp_path / "state").mkdir()
    return tmp_path


def _res(trades=50, net=100.0, pf=1.5, checks_ok=True, error=None):
    r = {"trades": trades, "net": net, "pf": pf, "checks_ok": checks_ok}
    if error:
        r = {"error": error}
    return r


# ---------- timeframe triples ----------

def test_check_combos_accepts_ltf_lowest_and_normalises():
    assert S.check_combos([("h4", "h1", "m15")]) == [("H4", "H1", "M15")]


def test_check_combos_rejects_unknown_empty_and_ltf_not_lowest():
    with pytest.raises(S.SelectError, match="unknown timeframe"):
        S.check_combos([("H4", "H1", "W1")])
    with pytest.raises(S.SelectError, match="ltf must be the lowest"):
        S.check_combos([("H4", "H1", "H1")])
    with pytest.raises(S.SelectError, match="no timeframe triple"):
        S.check_combos([])


# ---------- the pass rule and selection ----------

def test_why_not_gives_one_reason_per_failure():
    assert S.why_not(_res(), ST) is None
    assert S.why_not(_res(trades=5), ST) == "5 trades < 30"
    assert S.why_not(_res(net=-1.0), ST) == "net <= 0"
    assert S.why_not(_res(pf=1.0), ST) == "pf 1.0 < 1.2"
    assert S.why_not(_res(checks_ok=False), ST) == "invariant checks failed"
    assert S.why_not(_res(pf=None), ST) == "profit factor undefined"
    assert S.why_not(_res(error="boom"), ST) == "replay failed: boom"
    assert S.why_not({}, ST) == "no result"


def test_passes_is_the_same_rule_as_why_not():
    for r in (_res(), _res(trades=1), _res(pf=None), _res(error="x")):
        assert S.passes(r, ST) == (S.why_not(r, ST) is None)


def test_select_keeps_each_symbols_best_triple_and_ranks_by_pf():
    c1, c2 = ("H4", "H1", "M15"), ("H1", "M15", "M5")
    results = {
        ("seq_ocl", "EURUSD", c1): _res(pf=1.3),
        ("seq_ocl", "EURUSD", c2): _res(pf=1.8),      # EURUSD's best triple is c2
        ("seq_ocl", "GBPUSD", c1): _res(pf=1.6),
        ("seq_ocl", "USDJPY", c1): _res(pf=1.1),      # below threshold: not chosen
    }
    chosen = S.select(results, ST)["seq_ocl"]
    assert [(r["symbol"], r["combo"], r["res"]["pf"]) for r in chosen] == [
        ("EURUSD", c2, 1.8), ("GBPUSD", c1, 1.6)]


def test_result_rows_mark_chosen_and_show_infinite_pf_as_flag():
    c1 = ("H4", "H1", "M15")
    results = {("seq_ocl", "EURUSD", c1): _res(pf=math.inf), ("seq_ocl", "GBPUSD", c1): _res(pf=0.9)}
    chosen = {"seq_ocl": [{"symbol": "EURUSD", "combo": c1, "res": results[("seq_ocl", "EURUSD", c1)]}]}
    rows = S.result_rows(results, chosen, ST)
    eur = next(r for r in rows if r["symbol"] == "EURUSD")
    gbp = next(r for r in rows if r["symbol"] == "GBPUSD")
    assert eur["pf"] is None and eur["pf_inf"] is True and eur["passed"] and eur["chosen"]
    assert gbp["passed"] is False and gbp["reason"] == "pf 0.9 < 1.2" and gbp["chosen"] is False


# ---------- saved results ----------

def test_save_results_writes_the_state_file_and_no_config(root):
    fw_before = (root / "config" / "framework.json").read_text()
    c1 = ("H4", "H1", "M15")
    out = {"symbols": ["EURUSD"], "strategies": ["seq_ocl"], "settings": ST,
           "results": {("seq_ocl", "EURUSD", c1): _res()}, "chosen": {"seq_ocl": []}}
    path = S.save_results(root, out)
    doc = json.loads(path.read_text())
    assert path == root / "state" / S.RESULTS_FILE
    assert doc["symbols"] == ["EURUSD"] and len(doc["rows"]) == 1
    assert doc["rows"][0]["htf"] == "H4" and doc["rows"][0]["passed"] is True
    assert (root / "config" / "framework.json").read_text() == fw_before     # a run never writes framework.json


# ---------- find or stage ----------

def test_find_or_stage_stages_once_and_returns_the_same_index(root):
    i1 = S.find_or_stage(root, "seq_ocl", "eurusd", "H4", "H1", "M15")
    i2 = S.find_or_stage(root, "seq_ocl", "EURUSD", "H4", "H1", "M15")
    assert i1 == i2 == 0
    fw = json.loads((root / "config" / "framework.json").read_text())
    assert fw["strategies"][0]["enabled"] is False and fw["strategies"][0]["symbol"] == "EURUSD"


def test_find_or_stage_refuses_a_second_triple_on_the_same_symbol(root):
    S.find_or_stage(root, "seq_ocl", "EURUSD", "H4", "H1", "M15")
    with pytest.raises(S.SelectError, match="another triple"):
        S.find_or_stage(root, "seq_ocl", "EURUSD", "H1", "M15", "M5")
    # a different symbol with the same triple is fine
    assert S.find_or_stage(root, "seq_ocl", "GBPUSD", "H4", "H1", "M15") == 1


def test_find_entry_is_read_only(root):
    before = (root / "config" / "framework.json").read_text()
    assert S.find_entry(root, "seq_ocl", "EURUSD", "H4", "H1", "M15") is None
    assert (root / "config" / "framework.json").read_text() == before


# ---------- the per-symbol validation key ----------

def _keyed_entry(symbol, htf="H4", mtf="H1", ltf="M15"):
    return {"type": "seq_ocl", "enabled": False, "symbol": symbol,
            "params": {"htf": htf, "mtf": mtf, "ltf": ltf, "atr_period": 14}}


def test_validation_key_differs_per_symbol_so_one_pass_cannot_cover_another(root):
    fw = json.loads((root / "config" / "framework.json").read_text())
    fw["strategies"] = [_keyed_entry("EURUSD"), _keyed_entry("GBPUSD")]
    _write(root / "config" / "framework.json", fw)
    k0, f0 = scope.strategy_fingerprint(root, 0, "base")
    k1, f1 = scope.strategy_fingerprint(root, 1, "base")
    assert k0 != k1 and f0 != f1


def test_validation_key_differs_per_triple(root):
    fw = json.loads((root / "config" / "framework.json").read_text())
    fw["strategies"] = [_keyed_entry("EURUSD"), _keyed_entry("EURUSD", htf="H1", mtf="M15", ltf="M5")]
    _write(root / "config" / "framework.json", fw)
    assert scope.strategy_fingerprint(root, 0, "base")[0] != scope.strategy_fingerprint(root, 1, "base")[0]


# ---------- job request checks ----------

def test_validate_selection_normalises_a_good_request():
    sel = seq_jobs.validate_selection({
        "symbols": [" eurusd ", "EURUSD", "gbp-usd"], "strategies": ["seq_ocl", "seq_engulfing"],
        "combos": ["h4/h1/m15", ["H1", "M15", "M5"]]})
    assert sel == {"symbols": ["EURUSD", "GBPUSD"], "strategies": ["seq_engulfing", "seq_ocl"],
                   "combos": ["H4/H1/M15", "H1/M15/M5"]}


@pytest.mark.parametrize("body,msg", [
    ({"symbols": [], "strategies": ["seq_ocl"], "combos": ["H4/H1/M15"]}, "at least one symbol"),
    ({"symbols": ["EU"], "strategies": ["seq_ocl"], "combos": ["H4/H1/M15"]}, "invalid symbol"),
    ({"symbols": ["EURUSD"], "strategies": ["scalp"], "combos": ["H4/H1/M15"]}, "unknown strategy"),
    ({"symbols": ["EURUSD"], "strategies": ["seq_ocl"], "combos": ["H4/H1/W1"]}, "unknown timeframe"),
    ({"symbols": ["EURUSD"], "strategies": ["seq_ocl"], "combos": ["H4/H1"]}, "must be HTF, MTF, LTF"),
    ({"symbols": ["EURUSD"], "strategies": ["seq_ocl"], "combos": []}, "at least one timeframe"),
    ({"symbols": ["X" + str(i) + "AB" for i in range(21)], "strategies": ["seq_ocl"],
      "combos": ["H4/H1/M15"]}, "at most 20"),
])
def test_validate_selection_refuses_bad_requests(body, msg):
    with pytest.raises(seq_jobs.SelectionError, match=msg):
        seq_jobs.validate_selection(body)


def test_spec_from_body_checks_one_item():
    assert seq_jobs.spec_from_body({"strategy": "seq_ocl", "symbol": "eurusd",
                                    "htf": "h4", "mtf": "h1", "ltf": "m15"}) == \
        {"strategy": "seq_ocl", "symbol": "EURUSD", "htf": "H4", "mtf": "H1", "ltf": "M15"}
    with pytest.raises(seq_jobs.SelectionError, match="unknown strategy"):
        seq_jobs.spec_from_body({"strategy": "scalp", "symbol": "EURUSD", "htf": "H4", "mtf": "H1", "ltf": "M15"})
    with pytest.raises(seq_jobs.SelectionError, match="ltf must be the lowest"):
        seq_jobs.spec_from_body({"strategy": "seq_ocl", "symbol": "EURUSD", "htf": "H4", "mtf": "H1", "ltf": "H1"})


def test_start_refuses_while_a_run_is_going(root, monkeypatch):
    monkeypatch.setattr(seq_jobs, "current", lambda: {"state": "running", "started": "2026-12-11T10:00:00+00:00"})
    monkeypatch.setattr(seq_jobs.st, "minutes_since", lambda ts: 1.0)
    with pytest.raises(seq_jobs.JobBusy):
        seq_jobs.start(root, {"symbols": ["EURUSD"], "strategies": ["seq_ocl"], "combos": ["H4/H1/M15"]})


# ---------- the live view ----------

def test_live_stats_counts_closed_trades_per_strategy_and_symbol():
    rows = [{"kind": "open", "strategy": "seq_ocl", "symbol": "EURUSD"},
            {"kind": "close", "strategy": "seq_ocl", "symbol": "EURUSD", "pnl": 12.5},
            {"kind": "close", "strategy": "seq_ocl", "symbol": "eurusd", "pnl": -2.5},
            {"kind": "close", "strategy": "seq_ocl", "symbol": "EURUSD", "pnl": None},
            {"kind": "close", "strategy": "seq_ocl", "symbol": "EURUSD", "pnl": True}]
    assert seq_view.live_stats(rows) == {("seq_ocl", "EURUSD"): {"n": 2, "net": 10.0}}


def test_annotate_shows_not_staged_and_staged_states(root, monkeypatch):
    monkeypatch.setattr(seq_view.journal, "read", lambda *a, **k: [])
    fw = json.loads((root / "config" / "framework.json").read_text())
    fw["symbols"] = [{"symbol": "EURUSD", "enabled": True}]
    fw["strategies"] = [_keyed_entry("EURUSD")]
    _write(root / "config" / "framework.json", fw)
    doc = {"rows": [
        {"strategy": "seq_ocl", "symbol": "EURUSD", "htf": "H4", "mtf": "H1", "ltf": "M15", "trades": 50, "pf": 1.5,
         "net": 10.0, "passed": True, "reason": None, "chosen": True, "pf_inf": False, "checks_ok": True},
        {"strategy": "seq_ocl", "symbol": "GBPUSD", "htf": "H4", "mtf": "H1", "ltf": "M15", "trades": 50, "pf": 1.5,
         "net": 10.0, "passed": True, "reason": None, "chosen": True, "pf_inf": False, "checks_ok": True},
    ]}
    rows = {r["symbol"]: r for r in seq_view.annotate(root, doc, "base")}
    assert rows["EURUSD"]["framework"] == "staged (disabled)"
    assert rows["EURUSD"]["validation"] not in ("passed", "", None)                          # a reason is shown
    assert rows["EURUSD"]["can_enable"] is False                                            # not validated yet
    assert rows["GBPUSD"]["framework"] == "not staged" and rows["GBPUSD"]["can_enable"] is False
    assert rows["EURUSD"]["live_trades"] == 0
