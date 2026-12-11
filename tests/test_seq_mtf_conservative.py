"""MTF conservative level for ocl_key (the MTF OCL). It was None, so the MTF gate never armed its conservative
slots. It is now the OCL's conservative level (lowest body bottom of the pattern), as on the HTF and LTF."""
import pandas as pd

from algolab.framework.strategies.seq import cycle as C
from algolab.framework.strategies.seq import sequence as Q
from seq_fixtures import T0, mtf_frame


def test_ocl_key_mtf_conservative_is_the_ocl_conservative_level():
    m = mtf_frame("ocl_key")
    end, _ = Q.newest_setup(m, "ocl_key")
    assert Q.mtf_conservative(m, "ocl_key", end) == 1.09


def test_ocl_key_mtf_conservative_touch_arms_the_gate():
    m = mtf_frame("ocl_key")
    touch_time, inval_time, _ = C.mtf_touch("ocl_key", m)
    assert C.mtf_cons_touch_time("ocl_key", m, touch_time, inval_time) is None   # no bar touches 1.09 yet

    # One later MTF bar whose range covers the conservative level 1.09.
    last_minutes = int((m.index[-1] - T0) / pd.Timedelta(minutes=1))
    new_time = T0 + pd.Timedelta(minutes=last_minutes + 15)
    m2 = pd.concat([m, pd.DataFrame([{"open": 1.0950, "high": 1.0960, "low": 1.0880, "close": 1.0920}],
                                    index=[new_time])])
    touch2, inval2, _ = C.mtf_touch("ocl_key", m2)
    assert C.mtf_cons_touch_time("ocl_key", m2, touch2, inval2) == new_time
