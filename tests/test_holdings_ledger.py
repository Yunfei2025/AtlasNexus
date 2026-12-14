import pandas as pd
import pytest

from web.tabs.risk import holdings_ledger as L


@pytest.fixture(autouse=True)
def tmp_ledger(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'LEDGER_FILE', tmp_path / 'ledger.csv')
    monkeypatch.setattr(L, 'NAME_MAP_FILE', tmp_path / 'bond_codes.xlsx')


def T(s):
    return pd.Timestamp(s)


def test_seed_and_replay():
    state = {'A': {'holding': 50.0}, 'B': {'holding': None}, '__alpha_packages__': {}}
    assert L.ensure_seeded(state) and not L.ensure_seeded(state)
    assert L.holdings() == {'A': 50.0}


def test_record_diff_delta_and_set():
    L.append([{'source': 'migration', 'kind': 'set', 'code': 'A', 'qty': 50, 'as_of': T('2026-12-01')}])
    n = L.record_diff({'A': 50.0}, {'A': 60.0, 'B': 5.0}, 'ticket_fill')
    assert n == 2 and L.holdings() == {'A': 60.0, 'B': 5.0}


def test_fill_before_snapshot_not_double_counted():
    L.append([{'source': 'migration', 'kind': 'set', 'code': 'A', 'qty': 50, 'as_of': T('2026-12-01 09:00')},
              {'source': 'ticket_fill', 'kind': 'delta', 'code': 'A', 'qty': 10, 'as_of': T('2026-12-05 10:00')}])
    # internal screen read at 15:00 already contains the 10 -> 60
    L.apply_snapshot({'A': 60.0}, T('2026-12-05 15:00'))
    assert L.holdings()['A'] == 60.0
    # a fill AFTER the snapshot adds on top
    L.append([{'source': 'ticket_fill', 'kind': 'delta', 'code': 'A', 'qty': 5, 'as_of': T('2026-12-05 16:00')}])
    assert L.holdings()['A'] == 65.0


def test_reconcile_compares_at_snapshot_time():
    L.append([{'source': 'migration', 'kind': 'set', 'code': 'A', 'qty': 50, 'as_of': T('2026-12-01')},
              {'source': 'ticket_fill', 'kind': 'delta', 'code': 'A', 'qty': 10, 'as_of': T('2026-12-05 16:00')}])
    # snapshot at 12:00 (before the 16:00 fill): internal 50 matches the app at that moment, B differs
    d = L.reconcile({'A': 50.0, 'B': 7.0}, T('2026-12-05 12:00'))
    assert list(d['code']) == ['B'] and d.iloc[0]['diff'] == 7.0


def test_parse_snapshot():
    snap, bad = L.parse_snapshot('a 10\nB,20.5\n# note\nX 1\nB 3\nC ten\nonlyone', {'A', 'B', 'C'})
    assert snap == {'A': 10.0, 'B': 20.5}
    assert len(bad) == 4
