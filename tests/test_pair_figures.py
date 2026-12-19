import numpy as np
import pandas as pd

from web.tabs.fixed_income.spreads import _pair_figures as pf


def _series(curve=True):
    idx = pd.bdate_range('2024-01-01', periods=300)
    rng = np.random.default_rng(0)
    s = {'ac': 'TBond', 'track': 'B', 'y1': pd.Series(2 + rng.normal(0, .01, 300), idx),
         'y2': pd.Series(2 + rng.normal(0, .01, 300), idx), 'sig': pd.Series(rng.normal(0, .01, 300), idx),
         'ids1': pd.Series('X.IB', idx), 'ids2': pd.Series('L.IB', idx), 'chg': idx[[100, 200]]}
    if curve:
        s['r1'] = pd.Series(rng.normal(0, .01, 300), idx)
        s['r2'] = pd.Series(rng.normal(0, .01, 300), idx)
    return s


def test_figure_panels_and_header(monkeypatch):
    monkeypatch.setattr(pf, 'pair_series', lambda st, t: _series(True))
    fig = pf.pair_figure('TBondCurve', '240018.IB-HDG', 'half-life 40d > 30d')
    assert len(fig.data) == 5                                   # 2 yields, signal, 2 residual legs
    assert 'long X.IB / short L.IB' in fig.layout.title.text
    assert 'NOT A CANDIDATE' in fig.layout.title.text
    fig30 = None
    monkeypatch.setattr(pf, 'pair_series', lambda st, t: _series(False))
    assert len(pf.pair_figure('TBondCurve', 'OFR1OTR-30Y').data) == 3   # no curve panel for 30Y


def test_is_pair_ticker():
    assert pf.is_pair_ticker('TBondCurve', 'OFR1OTR-5Y') and pf.is_pair_ticker('CBondCurve', '230402.IB-HDG')
    assert not pf.is_pair_ticker('TBondCurve', '240203.IB') and not pf.is_pair_ticker('TenorSpread', 'OFR1OTR-5Y')
