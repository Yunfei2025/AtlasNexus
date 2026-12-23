"""Regression tests for the Market Pricer's live quote cadence and freshness."""

import datetime as dt
import threading

from web.tabs.market import pricer


def test_pricer_timestamp_uses_quote_file_mtime_and_marks_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(pricer, 'DIR_INPUT', tmp_path)
    quote_file = tmp_path / 'TBond-rtquo.pkl'
    quote_file.write_bytes(b'quotes')
    now = dt.datetime(2026, 12, 23, 10, 30)
    old = now - dt.timedelta(hours=2)
    import os
    os.utime(quote_file, (old.timestamp(), old.timestamp()))

    status = pricer._pricer_source_timestamp('TBond', now)
    assert 'quotes 12-23 08:30' in status
    assert 'STALE' in status


def test_pricer_timestamp_reports_fresh_file_and_missing_file(tmp_path, monkeypatch):
    monkeypatch.setattr(pricer, 'DIR_INPUT', tmp_path)
    now = dt.datetime(2026, 12, 23, 10, 30)
    quote_file = tmp_path / 'CBond-rtquo.pkl'
    quote_file.write_bytes(b'quotes')
    import os
    os.utime(quote_file, (now.timestamp(), now.timestamp()))

    assert 'quotes 12-23 10:30' in pricer._pricer_source_timestamp('CBond', now)
    assert 'STALE' not in pricer._pricer_source_timestamp('CBond', now)
    assert 'quote file missing' in pricer._pricer_source_timestamp('LBond', now)


def test_stale_macro_does_not_block_realtime_treasury_and_policy_quotes(monkeypatch):
    from web.core import scripts
    from curves.refreshers.rates import BondCurveRefresher

    today = dt.datetime(2026, 12, 23, 10, 30)

    class FrozenDateTime(dt.datetime):
        @classmethod
        def today(cls):
            return today

    called = []
    monkeypatch.setattr(scripts.datetime, 'datetime', FrozenDateTime)
    monkeypatch.setattr(scripts, '_wind_refresh_paused', lambda: False)
    monkeypatch.setattr(scripts, 'DIRECT_CALLS_AVAILABLE', True)
    monkeypatch.setattr(scripts.Utils, 'get_mtime_date', lambda _path: today.date() - dt.timedelta(days=1))
    monkeypatch.setattr(scripts.DateConfig, 'is_cn_workday', lambda _day: True)
    monkeypatch.setitem(scripts._locks, 'autoruns1', threading.Lock())
    monkeypatch.setattr(
        BondCurveRefresher,
        'main',
        classmethod(lambda cls, bond_type='TBond', **kwargs: called.append(bond_type)),
    )

    scripts._autoruns1_tick()

    assert called == ['TBond', 'CBond']
    assert 'Live TBond/CBond quotes refreshed' in scripts._status_state['autoruns1']