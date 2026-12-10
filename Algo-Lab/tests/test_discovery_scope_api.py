"""Phase 8 dashboard endpoints (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, 5c). Route functions are called directly; the
login middleware has its own tests. Every refusal of the scope gate must come back as HTTP 409, and every write
must need DASH_ALLOW_WRITES=true."""
import json
import shutil
from pathlib import Path

import pytest
from fastapi import HTTPException

from algolab.backtest import validate as V
from algolab.dashboard import api
from algolab.framework import scope

REPO = Path(__file__).resolve().parents[1]
OPS = ["EURUSD", "GBPUSD"]


@pytest.fixture
def root(tmp_path, monkeypatch):
    shutil.copytree(REPO / "config", tmp_path / "config")
    (tmp_path / "reports").mkdir()
    fw = json.loads((tmp_path / "config" / "framework.json").read_text(encoding="utf-8"))
    fw.pop("symbols", None)
    fw.pop("symbols_seeded", None)
    fw["timeframe"] = "M15"
    fw["strategies"] = [{"type": "seq_engulfing", "enabled": True,
                         "params": {"ltf": "M15", "mtf": "D1", "htf": "H4", "fib_pct": 0.886}}]
    (tmp_path / "config" / "framework.json").write_text(json.dumps(fw), encoding="utf-8")
    ops = json.loads((tmp_path / "config" / "ops.json").read_text(encoding="utf-8"))
    ops["symbols"] = OPS
    (tmp_path / "config" / "ops.json").write_text(json.dumps(ops), encoding="utf-8")
    scope.seed_once(tmp_path, OPS)
    monkeypatch.setattr(api, "ROOT", tmp_path)
    monkeypatch.setattr(V, "ROOT", tmp_path)
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", tmp_path / "config" / "framework.json")
    monkeypatch.setenv("DASH_ALLOW_WRITES", "true")
    return tmp_path


def _status(fn, *a):
    try:
        return 200, fn(*a)
    except HTTPException as e:
        return e.status_code, e.detail


def test_scope_read_shows_flags_and_why_each_item_can_or_cannot_enable(root):
    scope.promote_symbol(root, "AUDUSD", OPS)
    out = api.scope_get()
    sym = {s["symbol"]: s for s in out["symbols"]}
    assert sym["AUDUSD"]["enabled"] is False and sym["AUDUSD"]["can_enable"] is False
    assert "no validation record" in sym["AUDUSD"]["validation"]
    assert out["strategies"][0]["type"] == "seq_engulfing"
    assert out["timeframe"] == {"ltf": "M15", "mtf": "D1", "htf": "H4"}


def test_enable_is_refused_with_409_until_the_item_passes(root):
    scope.promote_symbol(root, "AUDUSD", OPS)
    code, detail = _status(api.scope_enable_symbol, "AUDUSD")
    assert code == 409 and "no validation record" in detail
    key, fp = scope.symbol_fingerprint(root, "AUDUSD", V.item_base_fingerprint())
    scope.record_result(root, key, fp, True, ["ok"])
    assert _status(api.scope_enable_symbol, "AUDUSD")[0] == 200
    assert "AUDUSD" in scope.enabled_symbols(root, OPS)


def test_disable_is_always_allowed(root):
    assert _status(api.scope_disable_symbol, "GBPUSD")[0] == 200
    assert "GBPUSD" not in scope.enabled_symbols(root, OPS)


def test_writes_are_refused_without_dash_allow_writes(root, monkeypatch):
    monkeypatch.setenv("DASH_ALLOW_WRITES", "false")
    code, detail = _status(api.scope_disable_symbol, "GBPUSD")
    assert code == 403 and "DASH_ALLOW_WRITES" in detail
    assert "GBPUSD" in scope.enabled_symbols(root, OPS)                # nothing changed


def test_activation_without_a_pending_set_is_refused(root):
    code, detail = _status(api.scope_activate_timeframe)
    assert code == 409 and "no pending" in detail


def test_pending_timeframe_is_visible_with_its_blockers_and_can_activate_after_passes(root):
    scope.propose_timeframe(root, "H1", "D1", "H4")
    out = api.scope_get()
    assert out["timeframe_pending"] == {"ltf": "H1", "mtf": "D1", "htf": "H4"}
    assert out["timeframe_blockers"]                                   # nothing validated under it yet
    base = V.item_base_fingerprint()
    pend = {"ltf": "H1", "mtf": "D1", "htf": "H4"}
    k, fp = scope.strategy_fingerprint(root, 0, base, pend)
    scope.record_result(root, k, fp, True, ["ok"])
    for sym in OPS:
        k, fp = scope.symbol_fingerprint(root, sym, base, pend)
        scope.record_result(root, k, fp, True, ["ok"])
    assert _status(api.scope_activate_timeframe)[0] == 200
    assert scope.active_timeframe_set(scope.read_framework(root))["ltf"] == "H1"


def test_promote_symbol_and_timeframe_from_a_candidate_are_separate_actions(root):
    (root / "reports" / "discovery.json").write_text(json.dumps({"candidates": [
        {"symbol": "NZDUSD", "tf": "M15", "score": 1.0,
         "genome": {"fam": "donchian", "flt": "none", "ltf": "M15", "mtf": "D1", "htf": "H4"}}]}))
    code, body = _status(api.promote_symbol_route, 1)
    assert code == 200 and body["entry"]["enabled"] is False
    # the candidate's set equals the active set: proposing it is refused, nothing becomes pending
    code, detail = _status(api.promote_timeframe_route, 1)
    assert code == 409 and "already active" in detail
    assert scope.read_framework(root).get("timeframe_pending") is None
    assert "NZDUSD" not in scope.enabled_symbols(root, OPS)


def _wait(timeout=240):
    import time
    from algolab.dashboard import item_jobs
    end = time.time() + timeout
    while time.time() < end:
        j = item_jobs.current()
        if j["state"] != "running":
            return j
        time.sleep(0.5)
    raise AssertionError("the item validation job did not finish")


def test_validate_runs_in_the_background_with_the_real_replay_and_fails_closed_without_data(root):
    """No fake: the child process runs the real replay on this root. With no CSV history it fails closed, the
    failing record is written, and enabling is refused with the same reason."""
    scope.promote_symbol(root, "AUDUSD", OPS)
    job = api.scope_validate_symbol("AUDUSD")                          # returns at once
    assert job["state"] == "running" and job["kind"] == "symbol"
    done = _wait()
    assert done["state"] == "failed" and done["returncode"] == 1
    assert any("data missing" in r for r in done["result"]["reasons"])
    code, detail = _status(api.scope_enable_symbol, "AUDUSD")
    assert code == 409 and "data missing" in detail


def test_a_second_validation_is_refused_while_one_runs(root, monkeypatch):
    import sys
    from algolab.dashboard import item_jobs
    item_jobs.start("symbol", "EURUSD", False, root,
                    command=[sys.executable, "-c", "import time; time.sleep(2)"])
    with pytest.raises(item_jobs.JobBusy):
        item_jobs.start("symbol", "GBPUSD", False, root, command=[sys.executable, "-c", "pass"])
    code, detail = _status(api.scope_validate_strategy, 0)
    assert code == 409 and "already running" in detail
    _wait()


def test_a_stale_running_job_does_not_block_a_new_one(root):
    import sys
    from algolab.dashboard import item_jobs
    from algolab.ops import state as st
    from datetime import datetime, timedelta, timezone
    old = (datetime.now(timezone.utc) - timedelta(hours=10)).isoformat()
    st.write_json(item_jobs.JOB_FILE, {"state": "running", "started": old})
    job = item_jobs.start("symbol", "EURUSD", False, root, command=[sys.executable, "-c", "pass"])
    assert job["state"] == "running"
    _wait()


def test_refusals_are_409_and_start_no_job(root):
    from algolab.dashboard import item_jobs
    code, detail = _status(api.scope_validate_symbol, "NOPE")
    assert code == 409 and "listed exactly once" in detail
    code, detail = _status(api.scope_validate_symbol, "EURUSD", True)
    assert code == 409 and "no pending" in detail
    assert item_jobs.current()["state"] == "idle"


def test_job_status_route_reports_idle_by_default(root):
    assert api.scope_job()["state"] == "idle"


def test_page_offers_the_scope_actions_and_never_parses_a_raw_fetch():
    html = (REPO / "src/algolab/dashboard/templates/discovery.html").read_text(encoding="utf-8")
    for url in ("api/scope", "api/discovery/promote-symbol", "api/discovery/promote-timeframe", "api/scope/timeframe/activate"):
        assert url in html
    assert 'id="scope"' in html and "Add to bot" in html and "Promote symbol" in html and "Promote timeframe" in html
    assert ".json()" not in html
