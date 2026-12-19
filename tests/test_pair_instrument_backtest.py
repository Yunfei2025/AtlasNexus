import numpy as np
import pandas as pd

from web.tabs.alpha.callbacks import backtest_state as bs


def test_is_pair_instrument():
    assert bs.is_pair_instrument('TBondCurve', 'OFR1OTR-5Y')
    assert bs.is_pair_instrument('CBondCurve', '230402.IB-HDG')
    assert not bs.is_pair_instrument('TBondCurve', '240203.IB')
    assert not bs.is_pair_instrument('TenorSpread', 'OFR1OTR-5Y')
    assert not bs.is_pair_instrument('TBondCurve', '260008.IB|260015.IB')


def test_pair_backtest_uses_pair_inputs_one_way_and_force_close(monkeypatch):
    rng = np.random.default_rng(3)
    idx = pd.bdate_range('2023-01-02', periods=600)
    e = pd.Series(np.zeros(600), index=idx)
    for i in range(1, 600):
        e.iloc[i] = 0.6 * e.iloc[i - 1] + rng.normal(0, 0.01)
    fc = pd.Series(False, index=idx)
    fc.iloc[300] = True
    inp = {'spread_ts': -e, 'pnl_ts': (-e).cumsum() * 0 + (-e), 'force_close': fc, 'duration': 4.0}
    monkeypatch.setattr(bs, 'pair_backtest_inputs', lambda st, i: inp)
    res = bs.run_instrument_backtest('TBondCurve', 'OFR1OTR-5Y')
    assert res is not None
    assert {t['direction'] for t in res['trades']} <= {'LONG'}          # one-way
    assert all(t['duration'] == 4.0 for t in res['trades'])


def test_pair_book_summary_pools_instruments(monkeypatch):
    idx = pd.bdate_range('2024-01-01', periods=400)
    rng = np.random.default_rng(5)

    def fake_run(st, i, *a, **k):
        return {'equity_ts': pd.Series(np.cumsum(rng.normal(0.05, 1, 400)), index=idx)}

    snap = pd.DataFrame({'gate_reason': ['', '', 'half-life 40d > 30d', ''], 'spread': [0.01, 0.02, 0.03, 0.04]},
                        index=['OFR1OTR-10Y', '240018.IB-HDG', '240020.IB-HDG', '230402.IB-HDG'])
    import web.tabs.alpha.data as data
    monkeypatch.setattr(data, 'load_spread_data', lambda st: snap)
    monkeypatch.setattr(bs, 'run_instrument_backtest', fake_run)
    bs._PAIR_BOOK_CACHE.clear()
    b = bs.pair_book_summary('TBondCurve')
    assert b['n'] == 3                                   # gated-out pair excluded
    assert np.isfinite(b['sharpe']) and b['sharpe_ho'] == b['sharpe_ho']
