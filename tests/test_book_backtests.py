import numpy as np
import pandas as pd

from web.tabs.alpha.backtest import new_issue_book as nb
from web.tabs.alpha.callbacks.backtest_tab import _new_issue_display


def _ladder(n=60, drift=-0.005, start='2025-01-01'):
    idx = pd.bdate_range(start, periods=n)
    return pd.DataFrame({'nib_id': 'N1', 'nib_start_date': idx[0], 'nib_age_days': np.arange(n),
                         'spread_nib_otr': 0.3 + drift * np.arange(n), 'lag_exists': True}, index=idx)


def test_run_book_collects_trades_and_kpis(monkeypatch):
    monkeypatch.setattr(nb, '_load_universe', lambda ac: {'10Y': _ladder()} if ac == 'TBond' else {})
    b = nb.run_book()
    assert b['kpi']['n_trades'] == 1 and b['kpi']['net_bp'] > 0 and b['mode'] == 'event_day'
    assert b['per_bucket'][0]['Instrument'] == 'TBond 10Y OTRNIB'
    assert list(b['equity'].values) == [b['kpi']['net_bp']]
    _new_issue_display(b, compare={m: nb.run_book(m) for m in nb.MODES})   # renders
    _new_issue_display(b, only='TBond 10Y OTRNIB')


def test_book_records_one_per_bucket(monkeypatch):
    monkeypatch.setattr(nb, '_load_universe', lambda ac: {'5Y': _ladder(), '10Y': _ladder()})
    r = nb.book_records()
    assert len(r) == 4 and abs(sum(x['weight'] for x in r) - 1) < 1e-9


def test_episode_list_and_detail(monkeypatch):
    monkeypatch.setattr(nb, '_load_universe', lambda ac: {'10Y': _ladder()} if ac == 'TBond' else {})
    eps = nb.list_episodes()
    assert len(eps) == 1 and eps[0]['key'] == 'TBond|10Y|N1'
    d = nb.episode_detail('TBond', '10Y', 'N1')
    assert set(d['trades']) == set(nb.MODES) and d['trades']['event_day']['status'] == 'closed'
    from web.tabs.alpha.callbacks.backtest_tab import _new_issue_episode_display
    _new_issue_episode_display(d)
