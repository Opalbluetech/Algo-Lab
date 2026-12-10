"""Multi-timeframe discovered genomes (mtf/htf) in the LIVE runtime.

The live signal must equal the discovery backtest's signal on the same bars (Engine.signal), must not look at
a higher bar that had not closed by the LTF bar's open, and must fail closed when a higher bar is missing or stale.
"""
import argparse
import asyncio

import numpy as np
import pandas as pd
import pytest

from algolab import discovery_factory as df_mod
from algolab import discovery_promote as dp
from algolab.framework.bot import Bot
from algolab.framework.e2e import required_timeframes
from algolab.framework.strategies.discovered import DiscoveredStrategy

N = 3000          # M15 bars: about 31 days
WARM = 400        # live LTF frame length, the same count the promoted entries use


def _m15(n=N, seed=11):
    rng = np.random.default_rng(seed)
    close = 1.10 + np.cumsum(rng.normal(0, 0.0008, n))
    o = np.empty(n)
    o[0] = close[0]
    o[1:] = close[:-1] + rng.normal(0, 0.0003, n - 1)
    c = o + rng.normal(0, 0.0016, n) * rng.uniform(0.2, 1.8, n)
    h = np.maximum(o, c) + np.abs(rng.normal(0, 0.0006, n))
    lo = np.minimum(o, c) - np.abs(rng.normal(0, 0.0006, n))
    idx = pd.date_range("2024-01-01 00:00", periods=n, freq="15min")
    return pd.DataFrame({"open": o, "high": h, "low": lo, "close": c}, index=idx)


def _resample(m15, rule):
    out = m15.resample(rule, label="left", closed="left").agg(
        {"open": "first", "high": "max", "low": "min", "close": "last"})
    return out.dropna()


@pytest.fixture(scope="module")
def frames():
    m15 = _m15()
    return {"M15": m15, "H1": _resample(m15, "1h"), "H4": _resample(m15, "4h")}


def _genome(fam="hm_cross", mflt="trend_ema", hflt="adx_min", dir_=1, sl=1.5, tp=3.0):
    rng = np.random.default_rng(3)
    g = df_mod.random_genome(rng, np.ones(len(df_mod.FAM_NAMES)) / len(df_mod.FAM_NAMES))
    g.update(fam=fam, p=df_mod.rand_params(df_mod.FAMILIES[fam]["space"], rng),
             flt="none", fp=df_mod.rand_params(df_mod.FILTERS["none"]["space"], rng),
             sl=sl, tp=tp, hold=df_mod.SLTP_HOLD, dir=dir_, symbol="EURUSD",
             ltf="M15", mtf="H4", htf="H1",
             mflt=mflt, mfp=df_mod.rand_params(df_mod.TF_ROLE_FILTERS["m"][mflt]["space"], rng),
             hflt=hflt, hfp=df_mod.rand_params(df_mod.TF_ROLE_FILTERS["h"][hflt]["space"], rng))
    return df_mod.repair(g)


def _engine_signal(frames, g):
    """The discovery backtest's own signal for genome g (Engine.signal), on the full history."""
    datas = []
    for tf in ("M15", "H1", "H4"):
        df = frames[tf]
        datas.append(df_mod.Data("EURUSD", tf, df, 0.00012, seal_at=frames["M15"].index[-1] + pd.Timedelta(minutes=15)))
    args = argparse.Namespace(risk=1.0, pop=10, gens=1, finalists=5, top=3, max_per_family=3, min_train_trades=1,
                              min_val_trades=1, min_test_trades=1, min_pf=0.0, min_beat_random=0.0,
                              min_nudge=0.0, max_dd=100.0, seed=1, force=True, pin=None, demo=True,
                              symbols=["EURUSD"], timeframes=["M15", "H1", "H4"])
    eng = df_mod.Engine(datas, args, ltf="M15", pool=["M15", "H1", "H4"])
    return eng.signal(g)


def _live_frames(frames, k):
    """The frames the Bot would hand over at closed LTF bar k: the LTF frame ends with the forming bar k+1,
    and each higher frame holds every bar that has opened by then (its last row is the one still forming)."""
    t_next = frames["M15"].index[k + 1]
    ltf = frames["M15"].iloc[max(0, k + 2 - WARM): k + 2]
    out = {"M15": ltf}
    for tf in ("H1", "H4"):
        h = frames[tf]
        out[tf] = h[h.index <= t_next].iloc[-WARM:]
    return out


def _side_sign(res):
    return {"BUY": 1, "SELL": -1}.get(res["side"], 0) if res else 0


# ---- parity with the discovery backtest --------------------------------------------------------------

@pytest.mark.parametrize("fam,mflt,hflt,dir_", [
    ("hm_cross", "trend_ema", "adx_min", 1),
    ("donchian", "adx_min", "trend_ema", 1),
    ("stochastic", "none", "none", -1),
])
def test_live_signal_equals_discovery_backtest_bar_for_bar(frames, fam, mflt, hflt, dir_):
    g = _genome(fam=fam, mflt=mflt, hflt=hflt, dir_=dir_)
    ref = _engine_signal(frames, g)
    strat = DiscoveredStrategy("EURUSD", "M15", genome=g)
    assert strat.uses_frames and strat.timeframes == ("H4", "H1", "M15")
    fired = 0
    # The last hours are excluded: the backtest drops higher bars that close after the seal, the live feed has them.
    for k in range(WARM, N - 40):
        res = strat.signal_frames(_live_frames(frames, k))
        assert _side_sign(res) == int(ref[k]), f"bar {k} {frames['M15'].index[k]}"
        if res:
            fired += 1
            assert res["sl_dist"] == pytest.approx(g["sl"] * res["atr"])
            assert res["tp_dist"] == pytest.approx(g["tp"] * res["atr"])
    assert fired >= 1, "guard: the parity check must cover real signals"


# ---- no lookahead ------------------------------------------------------------------------------------

def test_forming_higher_bar_never_changes_the_signal(frames):
    g = _genome()
    strat = DiscoveredStrategy("EURUSD", "M15", genome=g)
    for k in range(WARM, N - 2, 7):
        base = _live_frames(frames, k)
        before = _side_sign(strat.signal_frames(base))
        tampered = {tf: df.copy() for tf, df in base.items()}
        forming = tampered["H4"].index[-1]
        tampered["H4"].loc[forming, ["open", "high", "low", "close"]] = [9.0, 9.0, 0.1, 9.0]   # forming bar garbage
        tampered["H1"].iloc[-1, tampered["H1"].columns.get_loc("close")] = 9.0
        assert _side_sign(strat.signal_frames(tampered)) == before, f"bar {k} read a forming higher bar"


def test_a_higher_bar_that_closes_after_the_ltf_open_is_not_used(frames):
    """The H4 bar that opens before the LTF bar but closes after it must not be used; only bars closed by the
    LTF bar's open are. Checked through the context builder: the aligned position never points at such a bar."""
    g = _genome()
    k = 1000
    ltf = frames["M15"].iloc[: k + 1]
    h4 = frames["H4"][frames["H4"].index <= ltf.index[-1]].iloc[:-1]      # closed H4 bars only
    h1 = frames["H1"][frames["H1"].index <= ltf.index[-1]].iloc[:-1]
    ctx = df_mod.higher_tf_ctx(g, ltf, {"H4": h4, "H1": h1})
    pos = ctx["mtf"]._pos
    assert (pos[pos >= 0] < len(h4)).all()
    last_used_close = h4.index[pos[-1]] + pd.Timedelta(hours=4)
    assert last_used_close <= ltf.index[-1]


# ---- fail closed -------------------------------------------------------------------------------------

def test_missing_higher_bar_inside_a_traded_period_fails_closed(frames):
    g = _genome()
    strat = DiscoveredStrategy("EURUSD", "M15", genome=g)
    h1 = frames["H1"]
    hole = h1.index[len(h1) // 2]                                   # drop one whole H1 bar
    h1_holed = h1.drop(hole)
    # Bars inside [hole+1h, hole+2h) are the first ones whose "next H1 bar" should already be in the feed.
    k = frames["M15"].index.searchsorted(hole + pd.Timedelta(hours=1))
    live = _live_frames(frames, k)
    live["H1"] = h1_holed[h1_holed.index <= frames["M15"].index[k + 1]].iloc[-WARM:]
    with pytest.raises(ValueError, match="stale htf H1"):
        strat.signal_frames(live)


def test_a_weekend_gap_with_no_ltf_bars_does_not_fail_closed(frames):
    g = _genome()
    strat = DiscoveredStrategy("EURUSD", "M15", genome=g)
    m15 = frames["M15"]
    gap_start = next(t for t in m15.index[len(m15) // 2:] if t.hour % 4 == 0 and t.minute == 0)   # H4 boundary
    gap_end = gap_start + pd.Timedelta(hours=4)
    m15_gap = m15[(m15.index < gap_start) | (m15.index >= gap_end)]
    h1_gap = frames["H1"][(frames["H1"].index < gap_start) | (frames["H1"].index >= gap_end)]
    h4_gap = frames["H4"][(frames["H4"].index < gap_start) | (frames["H4"].index >= gap_end)]
    k = m15_gap.index.searchsorted(gap_end + pd.Timedelta(minutes=30))   # first bars after the gap
    ltf = m15_gap.iloc[max(0, k + 2 - WARM): k + 2]
    live = {"M15": ltf,
            "H1": h1_gap[h1_gap.index <= m15_gap.index[k + 1]].iloc[-WARM:],
            "H4": h4_gap[h4_gap.index <= m15_gap.index[k + 1]].iloc[-WARM:]}
    strat.signal_frames(live)                         # must not raise


def test_missing_or_empty_higher_frame_fails_closed(frames):
    g = _genome()
    strat = DiscoveredStrategy("EURUSD", "M15", genome=g)
    live = _live_frames(frames, 1000)
    live["H4"] = live["H4"].iloc[:0]
    with pytest.raises(ValueError, match="no closed mtf H4"):
        strat.signal_frames(live)
    live2 = _live_frames(frames, 1000)
    del live2["H1"]
    with pytest.raises(KeyError):
        strat.signal_frames(live2)


# ---- acceptance rules --------------------------------------------------------------------------------

def test_live_compatible_accepts_a_valid_multi_timeframe_genome():
    g = _genome()
    assert df_mod.live_compatible(g, ltf="M15") == (True, "ok")


def test_live_compatible_refuses_bad_multi_timeframe_genomes():
    g = _genome()
    assert not df_mod.live_compatible(g, ltf="H4")[0]                       # htf must be above the LTF
    bad_h = dict(g, mtf="H1", htf="H4")
    assert not df_mod.live_compatible(bad_h, ltf="M15")[0]                  # mtf must be above htf
    assert not df_mod.live_compatible(dict(g, hflt="session"), ltf="M15")[0]  # no session on a higher bar
    no_tf = {k: v for k, v in g.items() if k not in ("mtf", "htf")}
    assert not df_mod.live_compatible(dict(no_tf, mflt="trend_ema"), ltf="M15")[0]
    assert not df_mod.live_compatible(dict(g, htf=None), ltf="M15")[0]


def test_single_timeframe_genome_keeps_the_plain_path():
    rng = np.random.default_rng(3)
    g = df_mod.random_genome(rng, np.ones(len(df_mod.FAM_NAMES)) / len(df_mod.FAM_NAMES))
    # Pin a live-compatible family: the lean search space may draw engulfing_ocl (fib limit), which is not live.
    g.update(fam="hm_cross", p=df_mod.rand_params(df_mod.FAMILIES["hm_cross"]["space"], rng))
    g = df_mod.repair(dict(g, hold=df_mod.SLTP_HOLD, dir=1, symbol="EURUSD"))
    g.pop("mtf", None), g.pop("htf", None)
    strat = DiscoveredStrategy("EURUSD", "M15", genome=g)
    assert not strat.uses_frames
    with pytest.raises(TypeError):
        strat.signal_frames({"M15": pd.DataFrame()})


def test_multi_timeframe_strategy_refuses_the_single_frame_call(frames):
    strat = DiscoveredStrategy("EURUSD", "M15", genome=_genome())
    with pytest.raises(TypeError):
        strat.signal(frames["M15"].iloc[:600])


# ---- routing and the data the Bot fetches ------------------------------------------------------------

def test_bot_fetches_every_frame_and_calls_signal_frames(frames):
    class Sym:
        name = "EURUSD"

        def __init__(self):
            self.fetched = []

        async def candles(self, adapter, tf, count):
            self.fetched.append(tf)
            return _live_frames(frames, 1000)[tf]

    class Spy(DiscoveredStrategy):
        def signal_frames(self, fr):
            self.seen = sorted(fr)
            return None

    sym = Sym()
    spy = Spy("EURUSD", "M15", count=WARM, genome=_genome())
    spy.symbol = sym
    bot = Bot(adapter=object(), dry_run=True, max_open=10, magic=7)
    bot.add(spy)
    asyncio.run(bot.run_once())
    assert sorted(sym.fetched) == ["H1", "H4", "M15"]
    assert spy.seen == ["H1", "H4", "M15"]


def test_required_timeframes_includes_the_promoted_higher_frames():
    entry = {"type": "discovered", "params": {"timeframe": "M15", "mtf": "H4", "htf": "H1", "genome": _genome()}}
    assert required_timeframes([entry]) == ["M15", "H1", "H4"]


def test_promotion_records_higher_frames_and_ltf(tmp_path, monkeypatch):
    """promote() passes the entry timeframe to the live check and writes mtf/htf into the disabled entry."""
    import json
    rep = {"generated_at": "2026-12-10T00:00:00", "applied": False,
           "candidates": [{"symbol": "EURUSD", "tf": "M15", "score": 1.0, "trades": 40,
                           "test": {"pf": 1.5}, "desc": "x", "genome": _genome()}]}
    (tmp_path / "reports").mkdir()
    (tmp_path / "config").mkdir()
    (tmp_path / "reports" / "discovery.json").write_text(json.dumps(rep))
    (tmp_path / "config" / "framework.json").write_text(json.dumps({"strategies": []}))
    entry = dp.promote(tmp_path, 1)
    assert entry["enabled"] is False
    assert entry["params"]["mtf"] == "H4" and entry["params"]["htf"] == "H1"
    assert entry["params"]["timeframe"] == "M15"


@pytest.fixture(autouse=True)
def _gate_passes(monkeypatch):
    """These tests cover promote's file writing. The replay gate has its own tests (tests/test_discovery_matrix_gates.py),
    so here the gate is stubbed to pass; no CSV data or autotune config is needed."""
    from algolab import discovery_promote as dp_mod
    monkeypatch.setattr(dp_mod, "gate_settings", lambda root: {"min_share": 1.0, "symbol_min_share": 1.0,
                                                               "min_trades": 1, "min_pf": 0.0})
    monkeypatch.setattr(dp_mod, "eval_on_symbol", lambda root, g, ltf, sym: {"n": 100, "exp": 0.1, "pf": 1.5})
