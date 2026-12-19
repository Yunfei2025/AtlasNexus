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


def test_signal_has_no_lookahead():
    """e(t), the hedge and the P&L step for every date up to t are unchanged when data after t is altered."""
    p = _panels()
    base = build_pair('X', p)
    k = 40
    q = {n: f.copy() for n, f in p.items()}
    for n in ('resid', 'yld', 'turnover', 'mat'):
        q[n].iloc[k + 1:] = q[n].iloc[k + 1:] * 1.7 + 0.3
    alt = build_pair('X', q)
    a, b = base.iloc[:k + 1], alt.iloc[:k + 1]
    assert (a['L'].fillna('') == b['L'].fillna('')).all()
    assert np.allclose(a['e'].to_numpy(float), b['e'].to_numpy(float), equal_nan=True)
    assert np.allclose(a['pnl_step'].to_numpy(float), b['pnl_step'].to_numpy(float), equal_nan=True)


def test_pnl_after_hedge_change_uses_old_hedge():
    p = _panels()
    p['mat'].loc[p['mat'].index[40]:, 'L2'] = 7.0                 # L2 leaves the window on day 40
    d = build_pair('X', p)
    t = 40
    old = p['yld']['L2']
    expected = -(p['yld']['X'].iloc[t] - p['yld']['X'].iloc[t - 1]) + (old.iloc[t] - old.iloc[t - 1])
    assert d['leg_change'].iloc[t]
    assert np.isclose(d['pnl_step'].iloc[t], expected)


def test_universe_excludes_roles_and_legacy_ids_are_recognised(monkeypatch):
    import curves.refreshers.otr_ofr_rv as m
    data = {'5Y': pd.DataFrame({'nib_id': ['N.IB'], 'otr_id': ['O.IB'], 'ofr1_id': ['F1.IB'], 'ofr2_id': ['F2.IB']},
                               index=[pd.Timestamp('2026-12-18')]),
            '30Y': pd.DataFrame({'nib_id': [np.nan], 'otr_id': [np.nan]}, index=[pd.Timestamp('2026-12-18')])}
    assert m._role_ids(data) == {'N.IB', 'O.IB', 'F1.IB', 'F2.IB'}
    assert m.is_rv_instrument_id('240203.IB-HDG') and m.is_rv_instrument_id('240203.IB-L') and m.is_rv_instrument_id('a|b')
    assert not m.is_rv_instrument_id('240203.IB')


def test_empty_bucket_gives_no_rows(monkeypatch):
    """CBond 30Y has no candidates: an empty ladder frame yields no Track A instrument and no error."""
    import curves.refreshers.otr_ofr_rv as m
    monkeypatch.setattr(m, 'loadPKL', lambda *_a, **_k: {'30Y': pd.DataFrame()})
    monkeypatch.setattr(m, '_cached_panels', lambda ac: {})
    monkeypatch.setattr(m, '_build_hedge_rows', lambda ac, data: {})
    monkeypatch.setattr(m.NewIssueConfig, 'active_tenor_buckets', staticmethod(lambda ac: ['30Y']))
    assert m._build_otr_ofr_rv_rows('CBond') == {}
