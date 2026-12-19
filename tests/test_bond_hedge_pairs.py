import numpy as np
import pandas as pd

from curves.refreshers.bond_hedge_pairs import pick_hedge, build_pair


def _panels():
    idx = pd.bdate_range('2025-01-01', periods=60)
    cols = ['X', 'L1', 'L2', 'FAR']
    rng = np.random.default_rng(1)
    resid = pd.DataFrame(rng.normal(0, 0.01, (60, 4)), index=idx, columns=cols)
    yld = pd.DataFrame(2.0 + rng.normal(0, 0.01, (60, 4)), index=idx, columns=cols)
    turn = pd.DataFrame({'X': 0.01, 'L1': 0.05, 'L2': 0.04, 'FAR': 0.2}, index=idx)
    mat = pd.DataFrame({'X': 5.0, 'L1': 5.4, 'L2': 4.8, 'FAR': 9.0}, index=idx)
    return {'resid': resid, 'yld': yld, 'turnover': turn, 'mat': mat}


def test_hedge_is_liquid_neighbour_within_one_year_and_nearest():
    p = _panels()
    L = pick_hedge('X', p)
    assert L.iloc[-1] == 'L2'          # FAR excluded by maturity; L2 nearer than L1


def test_hedge_is_sticky_and_change_forces_close():
    p = _panels()
    p['mat'].loc[p['mat'].index[30]:, 'L1'] = 5.05   # L1 becomes the nearest -> sticky keeps L2
    assert (pick_hedge('X', p).iloc[10:] == 'L2').all()
    p['mat'].loc[p['mat'].index[40]:, 'L2'] = 7.0    # L2 leaves the window -> switch
    d = build_pair('X', p)
    assert d['leg_change'].sum() == 1 and d['L'].iloc[-1] == 'L1'
    assert d['e'].iloc[10:].notna().all()


def test_no_liquid_neighbour_means_not_traded():
    p = _panels()
    p['turnover']['X'] = 1.0
    assert pick_hedge('X', p).isna().all()
