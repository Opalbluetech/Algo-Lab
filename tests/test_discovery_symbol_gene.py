"""Phase 1 acceptance: the symbol gene in the genome (docs/DISCOVERY_SYMBOL_GENE_PLAN.md, Phase 1).

Genomes without a symbol keep their old shape and random stream (legacy runs are unchanged).
"""
import numpy as np
import pytest

from algolab import discovery_factory as df

SYMS = ["EURUSD", "GBPUSD", "USDJPY"]
FW = np.ones(len(df.FAM_NAMES)) / len(df.FAM_NAMES)


def rng(seed):
    return np.random.default_rng(seed)


class _FakeEng:
    """Stands in for Engine: local_opt only calls fitness()."""

    def __init__(self, r):
        self.r = r

    def fitness(self, g):
        return float(self.r.random())


def test_legacy_genome_has_no_symbol_and_stays_valid():
    g = df.random_genome(rng(1), FW)
    assert "symbol" not in g
    assert df.valid_genome(g)


def test_population_of_1000_has_only_valid_symbols_and_uses_all():
    r = rng(2)
    pop = [df.random_genome(r, FW, SYMS) for _ in range(1000)]
    assert all(g["symbol"] in SYMS for g in pop)
    assert {g["symbol"] for g in pop} == set(SYMS)
    assert all(df.valid_genome(g, SYMS) for g in pop)


def test_symbol_weights_bias_the_draw():
    r = rng(3)
    draws = [df.random_genome(r, FW, SYMS, [0.9, 0.05, 0.05])["symbol"] for _ in range(1000)]
    assert draws.count("EURUSD") > 800


def test_pinned_genome_carries_a_valid_symbol():
    g = df._pinned_genome("donchian", rng(4), SYMS)
    assert g["fam"] == "donchian"
    assert g["symbol"] in SYMS and df.valid_genome(g, SYMS)


def test_valid_genome_rejects_bad_or_missing_symbol():
    g = df.random_genome(rng(5), FW, SYMS)
    assert not df.valid_genome({**g, "symbol": "NOPE"}, SYMS)
    assert not df.valid_genome({k: v for k, v in g.items() if k != "symbol"}, SYMS)
    assert not df.valid_genome({**g, "symbol": ""})


def test_repair_keeps_a_valid_symbol():
    g = df.random_genome(rng(6), FW, SYMS)
    s = g["symbol"]
    assert df.repair(dict(g))["symbol"] == s


def test_repair_fails_closed_on_non_string_symbol():
    g = df.random_genome(rng(7), FW)
    g["symbol"] = None
    with pytest.raises(ValueError):
        df.repair(g)


def test_mutate_moves_symbol_but_never_family_when_pinned():
    r = rng(8)
    g = df._pinned_genome("donchian", r, SYMS)
    seen = set()
    for _ in range(400):
        m = df.mutate(g, r, 1.0, FW, pinned_fam="donchian", symbols=SYMS)
        assert m["symbol"] in SYMS and m["fam"] == "donchian"
        seen.add(m["symbol"])
    assert len(seen) > 1


def test_mutate_without_symbols_adds_no_symbol():
    m = df.mutate(df.random_genome(rng(9), FW), rng(10), 0.5, FW)
    assert "symbol" not in m


def test_crossover_swaps_symbol_independently_of_params():
    r = rng(11)
    a = df.random_genome(r, FW, SYMS)
    b = df.random_genome(r, FW, SYMS)
    a["symbol"], b["symbol"] = "EURUSD", "GBPUSD"
    kids = [df.crossover(a, b, rng(s)) for s in range(300)]
    assert {k["symbol"] for k in kids} == {"EURUSD", "GBPUSD"}
    # a child that has b's symbol while keeping a's family and parameters
    assert any(k["symbol"] == "GBPUSD" and k["fam"] == a["fam"] and k["p"] == a["p"] for k in kids)


def test_pinned_crossover_also_mixes_symbols():
    r = rng(12)
    a = df._pinned_genome("donchian", r, SYMS)
    b = df._pinned_genome("donchian", r, SYMS)
    a["symbol"], b["symbol"] = "EURUSD", "USDJPY"
    kids = [df.crossover(a, b, rng(s), pinned_fam="donchian") for s in range(200)]
    assert {k["symbol"] for k in kids} == {"EURUSD", "USDJPY"}
    assert all(k["fam"] == "donchian" for k in kids)


def test_nudge_locks_symbol_family_and_filter():
    r = rng(13)
    g = df.random_genome(r, FW, SYMS)
    for _ in range(300):
        n = df.nudge(g, r)
        assert (n["symbol"], n["fam"], n["flt"]) == (g["symbol"], g["fam"], g["flt"])


def test_hill_climb_locks_symbol_family_and_filter():
    g = df.random_genome(rng(14), FW, SYMS)
    best = df.local_opt(_FakeEng(rng(15)), g, rounds=2)
    assert (best["symbol"], best["fam"], best["flt"]) == (g["symbol"], g["fam"], g["flt"])
