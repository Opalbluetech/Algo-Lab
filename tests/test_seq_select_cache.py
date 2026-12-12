"""seq_select replay cache and process pool: the results must be identical to the plain path.

Runs two real replays on one symbol and one combo (the repo's data/ CSVs, read-only). save=False and stage=False, so
nothing is written to config/, state/ or data/. Skipped when the CSVs are not present."""
from pathlib import Path

import pytest

from algolab.framework import seq_select as S

ROOT = Path(__file__).resolve().parents[1]
COMBO = ("H1", "M15", "M5")
NEEDED = [ROOT / "data" / f"EURUSD_{tf}.csv" for tf in ("H1", "M15", "M5")]
pytestmark = pytest.mark.skipif(not all(p.exists() for p in NEEDED), reason="real EURUSD CSVs not present")


def _st():
    return S.settings(ROOT)


def _base():
    import json
    return json.loads((ROOT / "config" / "framework.json").read_text(encoding="utf-8"))


def test_cached_score_matches_uncached_and_reuses_window():
    st, base = _st(), _base()
    plain = S.score(ROOT, base, "seq_ocl", "EURUSD", COMBO, st)
    cache: dict = {}
    first = S.score(ROOT, base, "seq_ocl", "EURUSD", COMBO, st, windows=cache)
    second = S.score(ROOT, base, "seq_engulfing", "EURUSD", COMBO, st, windows=cache)
    assert first == plain
    assert len(cache) == 1                    # the second strategy on the same symbol and timeframes hit the cache
    assert "error" not in second and "win_pct" in second


def test_pool_run_matches_inline_run():
    kw = dict(symbols=["EURUSD"], strategies=["seq_ocl", "seq_engulfing"], combos=[COMBO])
    inline = S.run(ROOT, workers=1, **kw)
    pooled = S.run(ROOT, workers=2, **kw)
    assert list(inline["results"]) == list(pooled["results"])      # same key order
    assert inline["results"] == pooled["results"]
    assert inline["entries"] == pooled["entries"]
