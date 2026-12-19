import numpy as np
import pandas as pd

from curves.refreshers.otr_ofr_rv import _pickup_ts


def test_pickup_is_quarter_of_yield_gap_and_drops_nan():
    idx = pd.date_range('2025-01-01', periods=4)
    y_long = pd.Series([2.0, 2.2, np.nan, 2.4], index=idx)
    y_hedge = pd.Series([1.9, 2.0, 2.1, 2.2], index=idx)
    out = _pickup_ts(y_long, y_hedge)
    assert list(out.index) == [idx[0], idx[1], idx[3]]
    assert np.allclose(out.values, [0.025, 0.05, 0.05])
