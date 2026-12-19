import numpy as np
import pandas as pd

from web.tabs.alpha.backtest.engine_event import run_new_issue_backtest


def _df(spreads):
    idx = pd.bdate_range('2025-01-01', periods=len(spreads))
    return pd.DataFrame({'nib_id': 'N1', 'nib_start_date': idx[0], 'nib_age_days': np.arange(len(spreads)),
                         'spread_nib_otr': spreads, 'lag_exists': True}, index=idx)


def test_narrowing_spread_is_a_gain_for_long_nib_short_otr():
    sp = list(np.linspace(0.05, 0.02, 40))   # y_NIB - y_OTR narrows 3bp (in %)
    r = run_new_issue_backtest(_df(sp), use_value_gate=False, fill_lag=1, side_cost_bp=0.25)
    t = [x for x in r['trades'] if x['status'] == 'closed'][0]
    assert t['gross_bp'] > 0 and t['direction'] == 'BUY'
    assert np.isclose(t['pnl_bp'], t['gross_bp'] - 0.5)


def test_widening_spread_is_a_loss_and_fill_is_next_row():
    sp = list(np.linspace(0.02, 0.05, 40))
    r = run_new_issue_backtest(_df(sp), use_value_gate=False, fill_lag=1, side_cost_bp=0.0)
    t = [x for x in r['trades'] if x['status'] == 'closed'][0]
    assert t['gross_bp'] < 0
    assert t['entry_date'] > t['signal_date']
