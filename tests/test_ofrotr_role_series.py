"""Track A role series: past-only regression, role-change flags, package P&L."""
import numpy as np
import pandas as pd

from curves.refreshers.otr_ofr_rv import build_role_series, is_rv_instrument_id, _role_lookup


def _panel(n=200, seed=0):
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range('2024-01-01', periods=n)
    base = 2.0 + np.cumsum(rng.normal(0, 0.01, n))
    close = pd.DataFrame({'A': base, 'B': base + 0.02 + rng.normal(0, 0.003, n),
                          'C': base + 0.05 + rng.normal(0, 0.003, n)}, index=idx)
    lad = pd.DataFrame({'otr_id': 'A', 'ofr1_id': 'B'}, index=idx)
    return lad, close


def test_ids_recognised():
    assert is_rv_instrument_id('OFR1OTR-5Y') and is_rv_instrument_id('a|b')
    assert not is_rv_instrument_id('240203.IB')


def test_raw_and_curve_signal():
    lad, close = _panel()
    rs = build_role_series(lad, close, 1)                     # raw spread
    assert np.allclose(rs['e'], close['B'] - close['A'])
    assert np.allclose(rs['fit'], close['A'])                 # close - curve = e
    resid = close * 0 + np.arange(len(close))[:, None] * 0.001
    resid['B'] += 0.01
    rc = build_role_series(lad, close, 1, resid=resid)        # curve-adjusted r1 - r2
    assert np.allclose(rc['e'], 0.01)


def test_role_change_flag_and_package_pnl_uses_old_bonds():
    lad, close = _panel()
    lad.loc[lad.index[100]:, 'ofr1_id'] = 'C'
    rs = build_role_series(lad, close, 1)
    assert rs['leg_change'].sum() == 1 and rs['leg_change'].iloc[100]
    # on the change day the P&L is the OLD bond B's move, not B->C jump
    d = close['B'].iloc[100] - close['B'].iloc[99]
    dA = close['A'].iloc[100] - close['A'].iloc[99]
    assert np.isclose(rs['pnl_step'].iloc[100], -d + dA)


def test_role_lookup_missing_id_is_nan():
    _, close = _panel(5)
    out = _role_lookup(close, pd.Series(['A', 'ZZ', None, 'B', 'C'], index=close.index))
    assert out.isna().tolist() == [False, True, True, False, False]


def test_ofrotr_side_cost():
    from settings.liquidity import side_cost_bp
    assert side_cost_bp('TBondCurve', 'OFR1OTR-5Y') == 0.25
    assert side_cost_bp('CBondCurve', 'OFR2OTR-10Y') == 0.25
    assert side_cost_bp('TBondCurve', '240203.IB') == 0.0
    assert side_cost_bp('TBondCurve', '240203.IB-HDG') == 0.25


def test_pair_gate():
    from curves.refreshers.otr_ofr_rv import pair_gate_reason as g
    assert g('TBond', 'OFR1OTR-5Y', 'YES', 5.0)                # no-go bucket
    assert g('CBond', 'OFR2OTR-5Y', 'YES', 5.0)
    assert g('CBond', 'OFR1OTR-10Y', 'NO', np.nan) == ''       # Track A: bucket rule only
    assert g('TBond', '240018.IB-HDG', 'YES', 7.0) == ''
    assert g('TBond', '240018.IB-HDG', 'NO', np.nan)
    assert 'half-life' in g('TBond', '240018.IB-HDG', 'YES', 45.0)
    assert g('TBond', '240018.IB-HDG', 'YES', np.nan)
