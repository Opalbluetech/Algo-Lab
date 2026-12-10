"""Lean discovery search space (discovery_factory, config/autotune.json "discovery_lean").

Checks that NEW genomes, mutations and breeding stay inside the lean lists, that legacy genomes still validate,
and that a bad config fails loudly. In-memory only: nothing reads data/ or writes state/."""
import copy
import json

import numpy as np
import pytest

from algolab import discovery_factory as DF

FW_UNIFORM = np.ones(len(DF.FAM_NAMES)) / len(DF.FAM_NAMES)

LEGACY_GBP = {"fam": "stochastic", "p": {"n": 17, "lo": 19}, "flt": "session", "fp": {"start": 12, "len": 8},
              "sl": 3.92, "tp": 3.72, "hold": 500, "dir": 0, "ltf": "M15", "mtf": "H4", "htf": "H1",
              "symbol": "GBPUSD", "mflt": "adx_min", "mfp": {"n": 23, "thr": 18},
              "hflt": "trend_ema", "hfp": {"n": 97}}
LEGACY_EUR = {"fam": "hm_cross", "p": {"rsi_n": 6, "ema_n": 4, "inv": 1}, "flt": "session",
              "fp": {"start": 19, "len": 5}, "sl": 2.92, "tp": 5.31, "hold": 500, "dir": 1,
              "ltf": "M15", "mtf": "H4", "htf": "H1", "symbol": "EURUSD", "mflt": "adx_max",
              "mfp": {"n": 13, "thr": 30}, "hflt": "none", "hfp": {}}


def _is_lean(g):
    ok = g["fam"] in DF.LEAN_FAMILIES and g["flt"] in DF.LEAN_FILTERS
    if "mflt" in g:
        ok = ok and g["mflt"] in DF.LEAN_MTF_FILTERS
    if "hflt" in g:
        ok = ok and g["hflt"] in DF.LEAN_HTF_FILTERS
    return ok


def test_lean_config_loads_and_names_are_known():
    assert set(DF.LEAN_FAMILIES) <= set(DF.FAMILIES) and DF.LEAN_FAMILIES
    assert set(DF.LEAN_FILTERS) <= set(DF.FILTERS) and DF.LEAN_FILTERS
    assert set(DF.LEAN_MTF_FILTERS) <= set(DF.TF_ROLE_FILTERS["m"])
    assert set(DF.LEAN_HTF_FILTERS) <= set(DF.TF_ROLE_FILTERS["h"])
    # The owner-named core: Hilega Milega (hm_cross) must be in the lean families.
    assert "hm_cross" in DF.LEAN_FAMILIES
    # Minimalist rule: no entry or higher-timeframe filters at all; only "none" is drawn for new genomes.
    assert DF.LEAN_FILTERS == ["none"]
    assert DF.LEAN_MTF_FILTERS == ["none"] and DF.LEAN_HTF_FILTERS == ["none"]


def test_every_lean_family_is_live_compatible():
    """Live places market orders only: fib-limit families (engulfing_ocl) must not be in the lean space."""
    assert not set(DF.LEAN_FAMILIES) & DF.FIB_FAMILIES
    assert DF.LEAN_FAMILIES == ["hm_cross"]
    rng = np.random.default_rng(2)
    for fam in DF.LEAN_FAMILIES:
        g = DF.random_genome(rng, FW_UNIFORM)
        g.update(fam=fam, p=DF.rand_params(DF.FAMILIES[fam]["space"], rng))
        assert DF.live_compatible(DF.repair(g))[0]


def test_lean_fam_probabilities_are_zero_outside_lean_and_sum_to_one():
    p = DF._lean_fam_p(FW_UNIFORM)
    assert p.sum() == pytest.approx(1.0)
    for name, prob in zip(DF.FAM_NAMES, p):
        if name not in DF.LEAN_FAMILIES:
            assert prob == 0.0


def test_lean_fam_probabilities_fall_back_to_uniform_when_no_lean_weight():
    fw = np.zeros(len(DF.FAM_NAMES))
    fw[DF.FAM_NAMES.index("momentum")] = 1.0          # all weight on a family the lean space excludes
    p = DF._lean_fam_p(fw)
    assert p.sum() == pytest.approx(1.0)
    assert all(prob == 0.0 for name, prob in zip(DF.FAM_NAMES, p) if name not in DF.LEAN_FAMILIES)


def test_new_random_genomes_stay_inside_lean_space_with_fixed_exits():
    rng = np.random.default_rng(7)
    for _ in range(400):
        g = DF.random_genome(rng, FW_UNIFORM)
        assert _is_lean(g), g
        assert g["hold"] == DF.SLTP_HOLD                # constant hold, no time-exit gene
        assert DF.EXIT_SPACE["sl"][1] <= g["sl"] <= DF.EXIT_SPACE["sl"][2]
        assert DF.EXIT_SPACE["tp"][1] <= g["tp"] <= DF.EXIT_SPACE["tp"][2]
        assert not any("trail" in k for k in g)          # no trailing-stop genes anywhere in the genome


def test_tf_filter_draws_stay_inside_lean_lists():
    rng = np.random.default_rng(3)
    for _ in range(200):
        tf = DF._tf_filters(rng)
        assert tf["mflt"] in DF.LEAN_MTF_FILTERS and tf["hflt"] in DF.LEAN_HTF_FILTERS


def test_mutation_never_introduces_a_non_lean_gene():
    rng = np.random.default_rng(11)
    g = DF.random_genome(rng, FW_UNIFORM)
    for _ in range(300):
        g = DF.mutate(g, rng, 1.0, FW_UNIFORM)           # rate 1.0: every gene gets a chance to move
        assert _is_lean(g), g
        assert DF.valid_genome(g)


def test_legacy_promoted_genomes_still_validate_and_mutate():
    """GBPUSD and EURUSD in framework.json use filters the lean space no longer draws (adx, trend_ema). They must
    keep validating and replaying, and mutation must keep them valid."""
    for legacy in (LEGACY_GBP, LEGACY_EUR):
        assert DF.valid_genome(legacy)
        assert DF.repair(copy.deepcopy(legacy)) == legacy
    rng = np.random.default_rng(5)
    g = copy.deepcopy(LEGACY_GBP)
    for _ in range(50):
        g = DF.mutate(g, rng, 0.5, FW_UNIFORM)
        assert DF.valid_genome(g)


def test_bad_lean_config_fails_loudly(tmp_path):
    bad = tmp_path / "autotune.json"
    bad.write_text(json.dumps({"discovery_lean": {"families": ["not_a_family"], "filters": ["none"],
                                                  "mtf_filters": ["none"], "htf_filters": ["none"]}}))
    with pytest.raises(RuntimeError, match="bad"):
        DF._load_lean_space(bad)
    bad.write_text(json.dumps({"window_dates": None}))
    with pytest.raises(RuntimeError, match="no discovery_lean block"):
        DF._load_lean_space(bad)


def test_shipped_config_matches_module_constants():
    shipped = DF._load_lean_space()
    assert shipped["families"] == DF.LEAN_FAMILIES
    assert shipped["filters"] == DF.LEAN_FILTERS


def test_discovery_breeding_is_off_in_the_shipped_config():
    assert DF.DISCOVERY_BREEDING_ENABLED is False
    assert DF._load_lean_space()["breeding_enabled"] is False


def test_breed_refuses_to_run_while_breeding_is_off():
    with pytest.raises(SystemExit, match="breeding is off"):
        DF.breed(None, None, np.random.default_rng(0), {})


def test_missing_breeding_flag_means_off(tmp_path):
    cfg = json.loads(DF._LEAN_CFG_FILE.read_text(encoding="utf-8"))
    cfg["discovery_lean"].pop("breeding_enabled")
    p = tmp_path / "autotune.json"
    p.write_text(json.dumps(cfg))
    assert DF._load_lean_space(p)["breeding_enabled"] is False
