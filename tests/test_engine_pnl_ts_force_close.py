# -*- coding: utf-8 -*-
"""Signal/P&L split and leg-change handling in run_monthly_style_backtest
(docs/dev/tbondcurve-cbondcurve-pair-signal-plan.md, Phase 4)."""
from __future__ import annotations

import numpy as np
import pandas as pd

from web.tabs.alpha.backtest.engine_monthly import run_monthly_style_backtest


def _series(n=700, seed=3):
    rng = np.random.default_rng(seed)
    x = np.zeros(n)
    for i in range(1, n):
        x[i] = 0.93 * x[i - 1] + rng.normal(0, 0.02)
    idx = pd.bdate_range('2020-01-01', periods=n)
    return pd.Series(x, index=idx)


def _run(s, **kw):
    styles = {p: 'mr' for p in s.index.to_period('M').unique()}
    kw.setdefault('entry_z', 1.5)
    kw.setdefault('exit_z', 0.3)
    kw.setdefault('min_hold', 0)
    kw.setdefault('stop_z', 99.0)
    return run_monthly_style_backtest(s, styles, **kw)


def test_defaults_unchanged_when_pnl_ts_is_the_signal():
    s = _series()
    a = _run(s)
    b = _run(s, pnl_ts=s.copy())
    assert a['n_trades'] == b['n_trades'] > 0
    assert round(float(a['total_pnl']), 9) == round(float(b['total_pnl']), 9)


def test_pnl_ts_prices_the_trade_signal_still_from_spread():
    s = _series()
    base = _run(s)
    half = _run(s, pnl_ts=0.5 * s)
    # same signal -> same entries and exits; P&L scales with the pnl level
    assert [t['entry_date'] for t in base['trades']] == [t['entry_date'] for t in half['trades']]
    assert [t['exit_date'] for t in base['trades']] == [t['exit_date'] for t in half['trades']]
    for tb, th in zip(base['trades'], half['trades']):
        assert abs(th['spd_chg'] - 0.5 * tb['spd_chg']) < 1e-9


def test_pnl_ts_level_offset_does_not_change_pnl():
    s = _series()
    a = _run(s, pnl_ts=s)
    b = _run(s, pnl_ts=s + 7.0)   # only differences count
    assert round(float(a['total_pnl']), 9) == round(float(b['total_pnl']), 9)


def test_force_close_splits_trade_at_leg_change_without_changing_pnl():
    s = _series()
    base = _run(s)
    long_trades = [t for t in base['trades'] if (t['exit_date'] - t['entry_date']).days >= 20]
    assert long_trades, 'need a multi-week trade to split'
    t = long_trades[0]
    mid = s.index[(s.index > t['entry_date']) & (s.index < t['exit_date'])][3]
    force = pd.Series(False, index=s.index)
    force.loc[mid] = True
    res = _run(s, force_close=force)
    reasons = [x['exit_reason'] for x in res['trades']]
    assert 'leg_change' in reasons
    cut = [x for x in res['trades'] if x['exit_reason'] == 'leg_change'][0]
    assert cut['exit_date'] == mid
    # the new package opens on the same bar and runs to the original exit
    nxt = [x for x in res['trades'] if x['entry_date'] == mid]
    assert nxt and nxt[0]['exit_date'] == t['exit_date']
    # zero cost and a continuous level: splitting a trade does not change total P&L
    assert round(float(res['total_pnl']), 9) == round(float(base['total_pnl']), 9)


def test_force_close_pays_cost_on_both_sides_of_the_roll():
    s = _series()
    base = _run(s, txn_cost_bp=1.0)
    long_t = [t for t in base['trades'] if (t['exit_date'] - t['entry_date']).days >= 20][0]
    mid = s.index[(s.index > long_t['entry_date']) & (s.index < long_t['exit_date'])][3]
    force = pd.Series(False, index=s.index)
    force.loc[mid] = True
    res = _run(s, txn_cost_bp=1.0, force_close=force)
    # one extra close and one extra open: two more sides of 1bp each
    assert abs((float(base['total_pnl']) - float(res['total_pnl'])) - 2.0) < 1e-6


def test_force_close_does_not_reopen_after_signal_has_reverted():
    s = _series()
    base = _run(s)
    t = [t for t in base['trades'] if (t['exit_date'] - t['entry_date']).days >= 5][0]
    # force on the exit date itself: the position is already being closed by the target
    force = pd.Series(False, index=s.index)
    force.loc[t['exit_date']] = True
    res = _run(s, force_close=force)
    assert not any(x['entry_date'] == t['exit_date'] for x in res['trades'])


def test_min_sigma_floor_blocks_entries_on_a_quiet_series():
    s = _series()
    assert _run(s)['n_trades'] > 0
    assert _run(s, min_sigma=10.0)['n_trades'] == 0


def test_one_way_with_allow_short_false_only_goes_long():
    s = _series()
    res = _run(s, allow_short=False)
    assert res['n_trades'] > 0
    assert {t['direction'] for t in res['trades']} == {'LONG'}
