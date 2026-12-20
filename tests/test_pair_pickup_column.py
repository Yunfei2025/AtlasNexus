import numpy as np
import pandas as pd

from curves.refreshers.otr_ofr_rv import _latest_pickup_bp, _pickup_ts


def test_latest_pickup_bp_matches_backtest_series():
    idx = pd.date_range('2026-01-01', periods=5)
    y1 = pd.Series([2.0, 2.1, 2.2, 2.3, 2.4], index=idx)
    y2 = pd.Series([1.9, 1.9, 1.9, 1.9, 1.9], index=idx)
    # backtest accrues (y1-y2)*90/360 in %, the scanner shows the same number in bp
    assert np.isclose(_latest_pickup_bp(y1, y2), _pickup_ts(y1, y2).iloc[-1] * 100.0)
    assert np.isclose(_latest_pickup_bp(y1, y2), 0.5 * 0.25 * 100.0)


def test_latest_pickup_bp_empty_is_nan():
    assert np.isnan(_latest_pickup_bp(pd.Series(dtype=float), pd.Series(dtype=float)))
