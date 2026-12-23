import pandas as pd
import pytest

from web.tabs.risk import borrow, holdings_ledger as L, inventory_files as F


@pytest.fixture(autouse=True)
def tmp_files(tmp_path, monkeypatch):
    monkeypatch.setattr(L, 'LEDGER_FILE', tmp_path / 'ledger.csv')
    monkeypatch.setattr(L, 'NAME_MAP_FILE', tmp_path / 'bond_codes.xlsx')
    monkeypatch.setattr(F, 'DIR_INPUT', tmp_path)
    monkeypatch.setattr(F, 'BORROW_FILE', tmp_path / 'borrow.json')
    monkeypatch.setattr(F, 'READ_STAMP', tmp_path / 'last_read.json')
    monkeypatch.setattr(F, 'CODE_MAP_FILE', tmp_path / 'code_map.json')
    monkeypatch.setattr(F, 'FUTURES_FILE', tmp_path / 'futures.json')
    monkeypatch.setattr(F, 'TRADE_DIR', tmp_path / 'trade')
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
        pd.DataFrame([([r[0], None] + r[1:] + [None] * 4)[:5] for r in snap], columns=F.SHEETS['Bonds']).to_excel(w, sheet_name='Bonds', index=False)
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


def test_codes_roll_up_and_reset_unallocated(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    # app booked NCD1Y on the label: opening 100, then +20 typed at 10:00
    L.ensure_seeded({'NCD1Y': {'holding': 100.0}})
    L.append([{'source': 'ticket_fill', 'kind': 'delta', 'code': 'NCD1Y', 'qty': 20, 'as_of': T('2026-12-06 10:00')}])
    _book(wb, Bonds=[['2026-12-06 16:00', 'NCD-1Y', '112604058.IB', 70, 1.6], [None, 'NCD1Y', '112604055.IB', 50, None],
                     [None, 'LGB30Y', None, None, None], [None, 'CDB10Y', 'A.IB', 5, None]],
          Trades=[[None, '2026-12-07', None, 'B', '112604055.IB', 10, None, None, None]])
    r, state = F.import_files({'NCD1Y': {'holding': 120.0}, 'A.IB': {'holding': 0.0}}, wb, tmp_files / 'none.txt')
    assert r.codes == 2 and not any('unknown code' in w for w in r.warnings)   # NCD codes accepted via instrument
    m = F.code_to_instrument()
    assert m == {'112604058.IB': 'NCD1Y', '112604055.IB': 'NCD1Y'}             # CDB10Y is not a roll-up label
    phys = L.holdings(mapping=m)
    assert phys['NCD1Y'] == 0.0 and phys['112604055.IB'] == 60.0 and phys['A.IB'] == 5.0
    assert L.instrument_totals(phys, m)['NCD1Y'] == 130.0 == state['NCD1Y']['holding']   # 70 + 50 + 10
    assert state['112604058.IB']['open_px'] == 1.6 and state['112604058.IB'].get('holding') is None
    assert not any('NCD1Y: internal' in x for x in r.messages)
    # deleting a row keeps the mapping; blanking its instrument removes it
    _book(wb, Bonds=[[None, 'NCD1Y', '112604058.IB', None, None]])
    F.import_files(state, wb, tmp_files / 'none.txt')
    assert len(F.code_to_instrument()) == 2
    _book(wb, Bonds=[[None, None, '112604055.IB', None, None]])
    F.import_files(state, wb, tmp_files / 'none.txt')
    assert F.code_to_instrument() == {'112604058.IB': 'NCD1Y'}


def test_label_total_without_codes(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    _book(wb, Bonds=[[20261207, 'LGB10Y', None, 980, 1.9]])
    r, state = F.import_files({}, wb, tmp_files / 'none.txt')
    assert not r.warnings and state['LGB10Y'] == {'holding': 980.0, 'open_px': 1.9}


def test_template_codes_sheet_and_upgrade(tmp_files):
    p = tmp_files / 'inv.xlsx'
    assert F.make_template(p, labels=['LGB30Y', 'NCD1Y'], bonds=['A.IB'])
    b = F._read_sheets(p)['Bonds']
    assert list(b['instrument'].dropna()) == ['LGB30Y', 'NCD1Y'] and list(b['code'].dropna()) == ['A.IB']
    old = tmp_files / 'old.xlsx'                       # a workbook without the Swaps sheet
    with pd.ExcelWriter(old) as w:
        pd.DataFrame([[20261205, None, 'A.IB', 1, None]], columns=F.SHEETS['Bonds']).to_excel(w, sheet_name='Bonds', index=False)
    assert 'Swaps' in F.add_missing_sheets(old) and F.add_missing_sheets(old) == []
    assert (tmp_files / 'old.xlsx.bak').exists() and len(F._read_sheets(old)['Bonds']) == 1


def _swap_book(path, rows):
    with pd.ExcelWriter(path) as w:
        for name in F.SHEETS:
            data = [[r[0], {'FR007': 'FR007S', 'SHIBOR3M': 'SHI3MS'}.get(r[1], r[1]) + r[2].upper() + '.IR', r[3]] for r in rows] if name == 'Swaps' else []
            pd.DataFrame(data, columns=F.SHEETS[name]).to_excel(w, sheet_name=name, index=False)


def test_swap_dv01_table_sets_the_index_and_fills_add_on_top(tmp_files):
    k5, k1 = F.swap_dv01_k_per_mm('FR007S5Y.IR'), F.swap_dv01_k_per_mm('FR007S1Y.IR')
    assert 0.4 < k5 < 0.5 and 0.09 < k1 < 0.1 and F.swap_dv01_k_per_mm('240203.IB') is None
    # app: FR007 3M and SHIBOR 5Y typed in notional before
    L.ensure_seeded({'FR007S3M.IR': {'holding': 500.0}, 'SHI3MS5Y.IR': {'holding': 100.0}})
    wb = tmp_files / 'inv.xlsx'
    _swap_book(wb, [['2026-12-06 18:00', 'FR007', '5Y', 46.0], ['2026-12-06 18:00', 'FR007', '1y', -10.0],
                    ['2026-12-06 18:00', 'XYZ', '1Y', 1.0]])
    r, state = F.import_files({'FR007S3M.IR': {'holding': 500.0}, 'SHI3MS5Y.IR': {'holding': 100.0}}, wb,
                              tmp_files / 'none.txt')
    h = L.holdings()
    assert h['FR007S5Y.IR'] * k5 == pytest.approx(46.0, abs=1e-3) and h['FR007S1Y.IR'] * k1 == pytest.approx(-10.0, abs=1e-3)
    assert h['FR007S3M.IR'] == 0.0                     # FR007 3M missing from the FR007 table -> 0
    assert h['SHI3MS5Y.IR'] == 100.0                   # SHIBOR not in this table: untouched
    assert r.swap_lines == 3 and any('XYZ' not in w and 'Swaps row 4' in w for w in r.warnings)
    assert any('FR007S3M.IR: internal +0.0k' in m for m in r.messages)
    # a 5Y swap received the next day (notional) adds on top; reading the same table again changes nothing
    L.append([{'source': 'ticket_fill', 'kind': 'delta', 'code': 'FR007S5Y.IR', 'qty': 100.0,
               'as_of': T('2026-12-07 10:00')}])
    r2, _ = F.import_files(state, wb, tmp_files / 'none.txt')
    assert r2.swap_lines == 0 and round(L.holdings()['FR007S5Y.IR'] * k5, 4) == round(46.0 + 100 * k5, 4)
    # the next table already holds that trade: it replaces both
    _swap_book(wb, [['2026-12-07 18:00', 'FR007', '5Y', 90.0]])
    F.import_files(state, wb, tmp_files / 'none.txt')
    h = L.holdings()
    assert h['FR007S5Y.IR'] * k5 == pytest.approx(90.0, abs=1e-3) and h['FR007S1Y.IR'] == 0.0


def _book(path, **sheets):
    with pd.ExcelWriter(path) as w:
        for name, cols in F.SHEETS.items():
            pd.DataFrame(sheets.get(name, []), columns=cols).to_excel(w, sheet_name=name, index=False)


def test_number_dates_filldown_open_ytm_and_correction(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    k5 = F.swap_dv01_k_per_mm('FR007S5Y.IR')
    _book(wb, Bonds=[[20261207, None, 'A.IB', 400, 1.85], [None, None, 'B.IB', -50, None], [None, None, 'C.IB', None, None]],
          Swaps=[[20261207, 'FR007S5Y.IR', 100], [None, 'fr007s1y.ir', None]])
    assert F._date(20261207) == T('2026-12-07')
    r, state = F.import_files({c: {'holding': 0.0} for c in ('A.IB', 'B.IB', 'C.IB')}, wb, tmp_files / 'none.txt')
    h = L.holdings()
    assert r.new_snapshot_lines == 2 and h['A.IB'] == 400 and h['B.IB'] == -50 and not r.warnings
    assert state['A.IB']['open_px'] == 1.85 and h['FR007S5Y.IR'] * k5 == pytest.approx(100.0, abs=1e-3)
    # correcting a figure under the same date is read again; an unchanged one is not
    _book(wb, Bonds=[[20261207, None, 'A.IB', 450, 1.85], [None, None, 'B.IB', -50, None]])
    r2, state = F.import_files(state, wb, tmp_files / 'none.txt')
    assert r2.new_snapshot_lines == 1 and L.holdings()['A.IB'] == 450 == state['A.IB']['holding']


def test_borrows_without_ref_pool_the_collateral(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    _book(wb, Borrows=[[None, 'A.IB', 500, 20261202, 20270131, 10, None, None, None, None],
                       [None, 'B.IB', 200, 20261202, 20270131, 11, None, None, None, None],
                       [None, 'C.IB', 100, 20261202, 20260131, 11, None, None, None, None]],
          Collateral=[[None, 'D.IB', 700, None]])
    r, _ = F.import_files({c: {'holding': 0.0} for c in ('A.IB', 'B.IB', 'C.IB', 'D.IB')}, wb, tmp_files / 'none.txt')
    b = F.load_borrows()
    assert [x['code'] for x in b] == ['A.IB', 'B.IB']
    assert [x['collateral'][0]['face'] for x in b] == [500.0, 200.0]          # pro rata by borrowed face
    assert any('wrong year' in w for w in r.warnings)


def _internal_book(path, bonds, swaps, borrows):
    """The internal system's layout (user's workbook, 2026-12-08)."""
    with pd.ExcelWriter(path) as w:
        pd.DataFrame(bonds, columns=['as_of', 'code', 'open_ytm', 'instrument', 'Bond', 'notional']).to_excel(w, sheet_name='Bonds', index=False)
        pd.DataFrame(swaps, columns=['as_of', 'code', 'dv01_1e4']).to_excel(w, sheet_name='Swaps', index=False)
        pd.DataFrame(borrows, columns=['ref', 'borrowed_code', 'face_mm', 'start', 'end', 'fee_bp', 'counterparty',
                                       'collateral', 'face_mm_co', 'note']).to_excel(w, sheet_name='Borrows', index=False)


def _export(path, rows):
    cols = ['经纪商', '经纪单号', '成交日', '债券信息', '方向', '成交价', '成交量(万)', '对手方机构', '状态']
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path) as w:
        pd.DataFrame([['说明']], columns=['成交台账']).to_excel(w, sheet_name='模版说明', index=False)
        pd.DataFrame(rows, columns=cols).to_excel(w, sheet_name='Sheet1', index=False)


def test_internal_layout_and_broker_export(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    _internal_book(wb,
                   bonds=[[20261207, None, None, 'NCD1Y', '26交通银行CD194(112606194)', 100_000_000],
                          [None, None, None, 'LGB30Y', '26江苏债33(2605897)', 20_000_000],
                          [None, None, None, 'CDB10Y', '26国开10(260210)', 310_000_000],
                          [None, None, None, 'CGB5Y', '26附息国债08(260008)', -1_470_000_000]],
                   swaps=[[None, 'CNR007_IRS 1D', 0], [None, 'CNR007_IRS 7D', -2.0], [None, 'CNR007_IRS 1M', -14.0],
                          [None, 'CNR007_IRS 5Y', -28.83], [None, 'SHIB3M_IRS 1Y', 9.23], [None, 'Sum', -6.43]],
                   borrows=[[None, 260008, 220, 20261202, 20261230, 10, None, 260206, 240, None]])
    _export(tmp_files / 'trade' / 'trade_1208.xlsx', [
        ['中诚', '41', '2026-12-08 10:41:00', '26交通银行CD194', '买入', 1.3775, 60000, '平安银行', None],
        ['国利', '93520', '2026-12-08 16:22:33', '26江苏债33', '卖出', 2.12, 2000, '招商银行', None],
        ['平安', '1', '2026-12-08 15:10:58', '260210.IB', '买入', 1.666, 4000, '浙商银行', None],
        ['平安', '2', '2026-12-08 14:43:16', '260008.IB', '卖出', 1.267, 2000, '江海证券', None],
        ['中诚', '60', '2026-12-08 11:34:02', '26农业银行CD180', '买入', 1.385, 10000, '中金公司', None],
        ['中诚', '52', '2026-12-08 11:05:57', '26兴业银行CD225', '买入', 1.3675, 20000, '国联民生证券', None],
        ['中诚', '99', '2026-12-08 11:00:00', '26某某债01', '买入', 2.0, 1000, 'X', None],
        ['中诚', '98', '2026-12-08 11:00:00', '260210.IB', '买入', 1.666, 9000, 'X', '已撤销']])
    known = {'260210.IB', '260008.IB', '260206.IB'}
    F_known = F._known_codes
    try:
        F._known_codes = lambda extra=(): set(extra) | known
        r, state = F.import_files({}, wb, tmp_files / 'none.txt')
    finally:
        F._known_codes = F_known
    m = F.code_to_instrument()
    assert m['112603180.IB'] == m['112610225.IB'] == 'NCD1Y'          # new NCDs from the bank number, assumed 1Y
    h = L.holdings(mapping=m)
    assert h['112606194.IB'] == 100 + 600 and h['2605897.IB'] == 0      # 万 -> MM; names resolved via the Bonds sheet
    assert h['260210.IB'] == 310 + 40 and h['260008.IB'] == -1470 - 20  # cancelled trade skipped
    assert h['112603180.IB'] == 100 and h['112610225.IB'] == 200
    assert h['26某某债01'] == 10 and any('26某某债01' in w for w in r.warnings)
    k1m, k5 = F.swap_dv01_k_per_mm('FR007S1M.IR'), F.swap_dv01_k_per_mm('FR007S5Y.IR')
    assert h['FR007S1M.IR'] * k1m == pytest.approx(160.0, abs=1e-2)    # (7D -2.0 + 1M -14.0) x -10
    assert h['FR007S5Y.IR'] * k5 == pytest.approx(288.3, abs=1e-2)
    assert 'SHI3MS1Y.IR' in h and not any('Sum' in w or '1D' in w for w in r.warnings)
    b = F.load_borrows()
    assert b[0]['code'] == '260008.IB' and b[0]['collateral'] == [{'code': '260206.IB', 'face': 240.0, 'haircut_pct': 0.0}]
    # reading again books nothing new
    F._known_codes = lambda extra=(): set(extra) | known
    try:
        r2, _ = F.import_files(state, wb, tmp_files / 'none.txt')
    finally:
        F._known_codes = F_known
    assert r2.new_trades == 0 and r2.new_snapshot_lines == 0 and r2.swap_lines == 0


def test_internal_bond_plain_name_uses_explicit_code_for_broker_export(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    _internal_book(
        wb,
        bonds=[[20261222, '112606194', 1.37, 'NCD1Y', '26交通银行CD194', 100_000_000]],
        swaps=[], borrows=[],
    )
    _export(tmp_files / 'trade' / 'trade_1223.xlsx', [
        ['中诚', '2001', '2026-12-23 10:00:00', '26交通银行CD194', '买入', 1.38, 10000, 'X', None],
    ])

    known_fn = F._known_codes
    F._known_codes = lambda extra=(): set(extra) | {'112606194.IB'}
    try:
        result, state = F.import_files({}, wb, tmp_files / 'none.txt')
    finally:
        F._known_codes = known_fn

    assert result.new_trades == 1
    assert not any('no code for "26交通银行CD194"' in w for w in result.warnings)
    assert L.holdings()['112606194.IB'] == 200.0
    assert state['NCD1Y']['holding'] == 200.0
    # Keep the older internal ``Bond (code)`` layout compatible as an alias.
    legacy = F._read_sheets(wb)['Bonds']
    legacy.loc[0, 'Bond'] = '26交通银行CD194(112606194)'
    normalized = F._normalize({'Bonds': legacy, 'Swaps': pd.DataFrame(columns=F.SHEETS['Swaps']),
                               'Trades': pd.DataFrame(columns=F.SHEETS['Trades']),
                               'Borrows': pd.DataFrame(columns=F.SHEETS['Borrows']),
                               'Collateral': pd.DataFrame(columns=F.SHEETS['Collateral'])})
    assert normalized['Bonds'].loc[0, 'name'] == '26交通银行CD194'


def test_snapshot_date_alone_is_opening_of_that_day(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    _book(wb, Bonds=[[20261207, None, 'A.IB', 400, None]],
          Trades=[[None, 20261207, '10:00', 'S', 'A.IB', 50, None, None, None],
                  [None, 20261208, '10:00', 'B', 'A.IB', 30, None, None, None]])
    F.import_files({'A.IB': {'holding': 0.0}}, wb, tmp_files / 'none.txt')
    assert L.holdings()['A.IB'] == 380


def test_bonds_sheet_is_the_whole_book(tmp_files):
    wb = tmp_files / 'inv.xlsx'
    L.ensure_seeded({'A.IB': {'holding': 100.0}, 'OLD.IB': {'holding': -500.0}, 'LGB3Y': {'holding': 50.0},
                     'FR007S5Y.IR': {'holding': 30.0}})
    _book(wb, Bonds=[[20261207, None, 'A.IB', 400, None]])
    r, state = F.import_files({}, wb, tmp_files / 'none.txt')
    h = L.holdings()
    assert h['A.IB'] == 400 and h['OLD.IB'] == 0 and h['LGB3Y'] == 0     # not listed -> 0
    assert h['FR007S5Y.IR'] == 30                                       # swaps follow the Swaps sheet only
    assert state['OLD.IB']['holding'] == 0 and r.new_snapshot_lines == 3
    r2, _ = F.import_files(state, wb, tmp_files / 'none.txt')
    assert r2.new_snapshot_lines == 0


def test_bond_codes_file_recodes_a_position_booked_by_name(tmp_files):
    L.append([{'source': 'confirmation', 'kind': 'delta', 'code': '26X09', 'qty': 50, 'as_of': T('2026-12-09')},
              {'source': 'internal_snapshot', 'kind': 'set', 'code': '26X09', 'qty': 0, 'as_of': T('2026-12-10')}])
    assert L.holdings(upto=T('2026-12-09')) == {'26X09': 50}
    pd.DataFrame([['26X09', '2605001', ''], ['', 'B.IB', 'lgb-5y'], ['nocode', '', '']],
                 columns=['name', 'code', 'instrument']).to_excel(L.NAME_MAP_FILE, index=False)
    assert L.holdings() == {'2605001.IB': 50}
    assert F.load_code_map() == [{'instrument': 'LGB5Y', 'code': 'B.IB'}]
    res, state = F.import_files({'26X09': {'holding': 50, 'open_px': 1.9}},
                                workbook=tmp_files / 'missing.xlsx', confirm=tmp_files / 'missing.txt')
    assert '26X09' not in state and state['2605001.IB'] == {'open_px': 1.9}


def test_overlapping_broker_exports_deduplicate_same_trade(tmp_files):
    trade_dir = tmp_files / 'trade'
    trade_dir.mkdir()
    _export(trade_dir / 'trade_1217.xlsx', [
        ['中诚', '10119', '2026-12-17 17:42:24', '260208.IB', '买入', 1.36, 1000, 'X', None],
    ])
    _export(trade_dir / 'trade_1218.xlsx', [
        ['中诚', '10119', '2026-12-17 17:42:24', '260208.IB', '买入', 1.36, 1000, 'X', None],
    ])
    problems = []
    trades, _ = F._trades_from_exports(F.trade_files(trade_dir), {}, F._NCD_BANKS, problems)
    assert len(trades) == 1 and not problems
