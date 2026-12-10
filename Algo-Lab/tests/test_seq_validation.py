"""Plan 6.14: the replay validation accepts the seq_* strategies, and refuses them cleanly when data is missing."""
import json
from pathlib import Path

import pytest

from algolab.backtest import validate as V
from algolab.framework.e2e import run_e2e

REPO = Path(__file__).resolve().parents[1]
SEQ = ("seq_engulfing", "seq_engulfing_fail", "seq_ocl", "seq_ocl_sell_fail_top", "seq_ocl_sell_fail_bottom")


def test_the_replay_gate_accepts_every_seq_type_and_nothing_else_new():
    assert set(V.SEQ_TYPES) == set(SEQ)
    assert set(V.REPLAY_TYPES) == {"discovered", *SEQ}


def _enabled_copy(tmp_path, monkeypatch, types):
    fw = json.loads((REPO / "config" / "framework.json").read_text())
    fw["enabled"] = True
    for e in fw["strategies"]:
        e["enabled"] = e["type"] in types
    path = tmp_path / "framework.json"
    path.write_text(json.dumps(fw))
    monkeypatch.setattr(V, "FRAMEWORK_CONFIG", path)
    monkeypatch.setattr(V, "ROOT", tmp_path / "root")          # no data here: the gate must say so
    (tmp_path / "root" / "data").mkdir(parents=True)
    (tmp_path / "root" / "config").mkdir()
    for name in ("backtest.json", "validation.json", "risk.json", "prop.json"):
        (tmp_path / "root" / "config" / name).write_text((REPO / "config" / name).read_text())
    monkeypatch.setattr("algolab.backtest.validate.load_profile_symbols", lambda: ["EURUSD"])


def test_an_enabled_seq_strategy_is_not_refused_as_untested(tmp_path, monkeypatch):
    _enabled_copy(tmp_path, monkeypatch, ["seq_ocl"])
    res = V.framework_replay({})
    assert res["passed"] is False
    assert not any("no replay validation" in r for r in res["reasons"])
    assert any("data missing" in r for r in res["reasons"])     # the honest reason: no M5/M15/H1 history yet


@pytest.mark.parametrize("name", SEQ)
def test_each_seq_strategy_replays_end_to_end_with_invariants_holding(name):
    """Synthetic data, so no pass/fail here: it shows the replay runs the strategy and the checks hold."""
    rep = run_e2e(["EURUSD"], bars=400, seed=7, strategy_types=(name,), prop_enabled=False)
    assert [c["name"] for c in rep["checks"] if not c["ok"]] == []
    assert rep["strategy_types"] == [name]
