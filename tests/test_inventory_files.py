import pandas as pd
import pytest

from web.tabs.risk import borrow, holdings_ledger as L, inventory_files as F


@pytest.fixture(autouse=True)
def tmp_files(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'LEDGER_FILE', tmp_path / 'ledger.csv')
    monkeypatch.setattr(F, 'DIR_INPUT', tmp_path)
    monkeypatch.setattr(F, 'BORROW_FILE', tmp_path / 'borrow.json')
    monkeypatch.setattr(F, 'READ_STAMP', tmp_path / 'last_read.json')
    monkeypatch.setattr(F, 'WORKBOOK', tmp_path / 'default.xlsx')
    monkeypatch.setattr(F, 'CONFIRM_TXT', tmp_path / 'default.txt')
    return tmp_path


def T(s):
    return pd.Timestamp(s)


KNOWN = {'A.IB', 'B.IB', 'C.IB'}


def test_parse_confirmations_formats():
    txt = ('2026-12-06 S A.IB 50 @ 1.83 BrokerX\nbid B.IB 200MM @ 1.8300\n# c\n2026-12-06 14:30 buy C.IB 10\n'
           'sell Z.IB 5\nbuy A.IB\n')
    t, bad = F.parse_confirmations(txt, KNOWN, today=T('2026-12-06'))
    assert [(x['code'], x['qty']) for x in t] == [('A.IB', -50.0), ('B.IB', 200.0), ('C.IB', 10.0)]
    assert t[0]['price'] == 1.83 and t[2]['when'] == T('2026-12-06 14:30')
    assert len(bad) == 2


def test_template_roundtrip_and_no_overwrite(tmp_files):
    p = tmp_files / 'inv.xlsx'
    assert F.make_template(p) and not F.make_template(p)
    sheets = F._read_sheets(p)
    assert set(sheets) == set(F.SHEETS) and all(len(d) == 0 for d in sheets.values())


def _write_book(path, snap, trades, borrows, coll):
    with pd.ExcelWriter(path) as w:
        pd.DataFrame(snap, columns=F.SHEETS['Snapshot']).to_excel(w, sheet_name='Snapshot', index=False)
        pd.DataFrame(trades, columns=F.SHEETS['Trades']).to_excel(w, sheet_name='Trades', index=False)
        pd.DataFrame(borrows, columns=F.SHEETS['Borrows']).to_excel(w, sheet_name='Borrows', index=False)
        pd.DataFrame(coll, columns=F.SHEETS['Collateral']).to_excel(w, sheet_name='Collateral', index=False)


def test_import_is_idempotent_and_orders_snapshot_and_trades(tmp_files):
    wb, txt = tmp_files / 'inv.xlsx', tmp_files / 'conf.txt'
    _write_book(wb, [['2026-12-05', 'A.IB', 100]],
                [[None, '2026-12-06', None, 'S', 'A.IB', 30, 1.8, 'X', None]], [], [])
    txt.write_text('2026-12-06 B A.IB 10 @ 1.9\n2026-12-06 B A.IB 10 @ 1.9\n')
    state = {'A.IB': {'holding': 0.0}}
    r, state = F.import_files(state, wb, txt, today=T('2026-12-06'))
    assert r.new_trades == 3 and L.holdings()['A.IB'] == 100 - 30 + 20 == state['A.IB']['holding']
    r2, state2 = F.import_files(state, wb, txt, today=T('2026-12-06'))
    assert r2.new_trades == 0 and r2.skipped_trades == 3 and L.holdings()['A.IB'] == 90
    # appended line is the only new one
    txt.write_text(txt.read_text() + '2026-12-06 S A.IB 5\n')
    r3, _ = F.import_files(state2, wb, txt, today=T('2026-12-06'))
    assert r3.new_trades == 1 and L.holdings()['A.IB'] == 85


def test_trade_before_snapshot_time_is_inside_snapshot(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    _write_book(wb, [['2026-12-06 16:00', 'A.IB', 70]], [[None, '2026-12-06', None, 'S', 'A.IB', 30, None, None, None]], [], [])
    F.import_files({'A.IB': {'holding': 100.0}}, wb, tmp_files / 'none.txt')
    assert L.holdings()['A.IB'] == 70      # the 30 sold at midday is already in the 16:00 snapshot


def test_double_count_warning_and_dup_between_sources(tmp_files):
    wb, txt = tmp_files / 'inv.xlsx', tmp_files / 'conf.txt'
    L.ensure_seeded({'A.IB': {'holding': 100.0}})
    L.append([{'source': 'package_fill', 'kind': 'delta', 'code': 'A.IB', 'qty': -30, 'as_of': T('2026-12-06 10:00')}])
    _write_book(wb, [], [[None, '2026-12-06', None, 'S', 'A.IB', 30, None, None, None]], [], [])
    txt.write_text('2026-12-06 S A.IB 30\n')
    r, _ = F.import_files({'A.IB': {'holding': 70.0}}, wb, txt, today=T('2026-12-06'))
    assert any('counted twice' in w for w in r.warnings) and any('both the Excel and the text' in w for w in r.warnings)


def test_borrow_checks(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    _write_book(wb, [], [],
                [['B1', 'A.IB', 100, '2026-12-01', '2026-12-08', 35, 'X', 100, 'open', None],
                 ['B2', 'B.IB', 50, '2026-11-01', '2026-11-20', 35, 'X', 100, 'returned', None]],
                [['B1', 'C.IB', 100, 2]])
    F.import_files({'A.IB': {'holding': -60.0}, 'C.IB': {'holding': 80.0}}, wb, tmp_files / 'none.txt')
    bonds = pd.DataFrame({'maturity': pd.to_datetime(['2030-01-01', '2026-12-07', '2031-01-01']),
                          'full_px': [100.0, 100.0, 100.0]}, index=['A.IB', 'C.IB', 'B.IB'])
    out = borrow.evaluate(F.load_borrows(), L.holdings(), bonds, today=T('2026-12-04'))
    row = out['rows'][0]
    assert len(out['rows']) == 1 and row['Days'] == 2 and 'COLL C.IB MATURES' in row['Flag'] and row['Level'] == 'red'
    assert row['Coverage'] == 0.98 and 'UNDERCOVERED' in row['Flag']
    text = ' | '.join(t for _, t, _k in out['issues'])
    assert 'pledged but only 80' in text and 'idle' in text      # short 60 < borrowed 100; locked 100 > held 80


def test_uncovered_short():
    out = borrow.evaluate([], {'A.IB': -40.0, 'X.IR': -10.0}, pd.DataFrame(columns=['maturity', 'full_px']),
                          today=T('2026-12-04'))
    assert [t for _, t, _k in out['issues']] == ['A.IB: short 40MM but only 0MM borrowed - 40MM uncovered.']


def test_borrow_alerts_once_per_slot(tmp_files, monkeypatch):
    from web.tabs.futures_desk.alerts import DeskAlerts
    from web.tabs.risk import borrow_alerts as BA
    sent = []
    clock = {'t': T('2026-12-07 08:00')}          # Monday
    al = DeskAlerts(push=lambda title, body, level: sent.append((level, body)), base_dir=tmp_files, clock=lambda: clock['t'])
    wb = tmp_files / 'inv.xlsx'
    _write_book(wb, [], [], [['B1', 'A.IB', 100, '2026-12-01', '2026-12-08', 35, 'X', 100, 'open', None],
                             ['B2', 'B.IB', 100, '2026-12-01', '2026-12-11', 35, 'X', 100, 'open', None]],
                [['B1', 'C.IB', 100, 0], ['B2', 'C.IB', 100, 0]])
    F.import_files({c: {'holding': 0.0} for c in ('A.IB', 'B.IB', 'C.IB')}, wb, tmp_files / 'none.txt')
    monkeypatch.setattr(borrow, 'bond_table', lambda: pd.DataFrame({'maturity': pd.to_datetime(['2030-01-01'] * 3),
                                                                  'full_px': [100.0] * 3}, index=['A.IB', 'B.IB', 'C.IB']))
    assert BA.check_once(al) == 0                  # before 08:45
    clock['t'] = T('2026-12-07 09:00')
    n = BA.check_once(al)
    assert n >= 2 and BA.check_once(al) == 0       # B1 red (1 day left), B2 amber (4 days); not repeated in the slot
    assert any(l == 'action' and 'B1' in b for l, b in sent) and any(l == 'warn' and 'B2' in b for l, b in sent)
    amber_before = sum(l == 'warn' for l, _ in sent)
    clock['t'] = T('2026-12-07 14:05')
    assert BA.check_once(al) >= 1                  # red repeats in the afternoon slot, amber does not
    assert sum(l == 'warn' for l, _ in sent) == amber_before
    clock['t'] = T('2026-12-12 10:00')             # Saturday
    assert BA.check_once(al) == 0
