import json

import pandas as pd
import pytest

from web.tabs.risk import borrow, holdings_ledger as L, inventory_files as F, tickets as T, tickets_page as P

TARGETS = {'A.IB': 100.0, 'S.IB': -50.0, 'NCD1Y': 80.0, 'LGB30Y': 10.0}   # bonds + two book labels


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    for mod, name, f in ((T, '_STATE_FILE', 'book.json'), (T, '_HISTORY_FILE', 'hist.pkl'),
                         (L, 'LEDGER_FILE', 'ledger.csv'), (L, 'NAME_MAP_FILE', 'bond_codes.xlsx'), (F, 'BORROW_FILE', 'borrow.json'),
                         (F, 'READ_STAMP', 'read.json'), (F, 'CODE_MAP_FILE', 'codes.json'), (F, 'WORKBOOK', 'inv.xlsx'), (F, 'CONFIRM_TXT', 'conf.txt'),
                         (F, 'FUTURES_FILE', 'fut.json'), (F, 'TRADE_DIR', 'trade')):
        monkeypatch.setattr(mod, name, tmp_path / f)
    monkeypatch.setattr(borrow, 'bond_table', lambda: pd.DataFrame(
        {'maturity': pd.to_datetime(['2030-01-01'] * 3), 'full_px': [100.0] * 3}, index=['A.IB', 'S.IB', 'C.IB']))

    def fake_build_rows():
        st = T._load_state()
        codes = set(TARGETS) | {c for c in st if not c.startswith('__') and c in TARGETS}
        rows = [{'Instrument': c, 'Override': (st.get(c) or {}).get('override') or c,
                 'Holding': T._num((st.get(c) or {}).get('holding')), 'Target': TARGETS.get(c, 0.0),
                 'OpenPx': None, 'Close': 1.8,
                 'TicketPx': T._num((st.get(c) or {}).get('ticket_px')), '_dur': 5.0}
                for c in sorted(codes)]
        return T._derive(rows)
    monkeypatch.setattr(T, '_build_rows', fake_build_rows)
    return tmp_path


def _state(d):
    T._save_state(d)


def _todo(v, key):
    return next(t for t in v['todo'] if t['Key'] == key)


def test_todo_rows_and_borrow_before_short():
    _state({'A.IB': {'holding': 40.0}})
    v = P.build_view()
    a = _todo(v, 'bond|A.IB')
    assert a['Action'] == 'OPEN' and a['Qty'] == 60.0 and a['Limit'] == 1.8
    s = _todo(v, 'bond|S.IB')
    assert s['Action'] == 'OPEN' and s['Qty'] == -50.0
    b = _todo(v, 'borrow|S.IB')                  # the sell would leave S short with nothing borrowed
    assert b['Action'] == 'BORROW' and b['Qty'] == 50.0 and 'before the sell' in b['Note'] and b['Level'] == 'red'


def test_limit_edit_and_reset():
    _state({'A.IB': {'holding': 40.0}})
    rows = [dict(t, Limit=1.85) if t['Key'] == 'bond|A.IB' else t for t in P.build_view()['todo']]
    assert P.apply_todo_edits(rows) and T._load_state()['A.IB']['ticket_px'] == 1.85
    rows = [dict(t, Limit=None) if t['Key'] == 'bond|A.IB' else t for t in P.build_view()['todo']]
    assert P.apply_todo_edits(rows) and T._load_state()['A.IB'].get('ticket_px') is None
    assert not P.apply_todo_edits(P.build_view()['todo'])          # nothing typed: nothing written


def test_inventory_edits():
    _state({'A.IB': {'holding': 40.0, 'open_px': 1.9}})
    inv = P.build_view()['inv']
    assert not P.apply_inventory_edits(inv)
    inv = [dict(r, Held=45.0, TradeAs='A2.IB') if r['Instrument'] == 'A.IB' else r for r in inv]
    assert P.apply_inventory_edits(inv)
    st = T._load_state()['A.IB']
    assert st == {'holding': 45.0, 'open_px': 1.9, 'override': 'A2.IB'}
    led = L.load()
    assert led.iloc[-1][['source', 'code', 'qty']].tolist() == ['manual_adj', 'A.IB', 5.0]
    a = _todo(P.build_view(), 'bond|A.IB')
    assert a['Qty'] == 55.0 and 'trade as A2.IB' in a['Note']


def test_unmanaged_inventory_pledge_and_return():
    _state({'A.IB': {'holding': 100.0}, 'S.IB': {'holding': -50.0}, 'C.IB': {'holding': 80.0}})
    F.BORROW_FILE.write_text(json.dumps([{'ref': 'B1', 'code': 'S.IB', 'face': 50, 'start': '2026-12-01',
                                          'end': f"{pd.Timestamp.today() + pd.offsets.BDay(1):%Y-%m-%d}", 'fee_bp': 30,
                                          'cpty': 'X', 'margin_pct': 100, 'status': 'open', 'note': '',
                                          'collateral': [{'code': 'C.IB', 'face': 60, 'haircut_pct': 0}]}]))
    v = P.build_view()
    inv = {r['Instrument']: r for r in v['inv']}
    assert inv['C.IB']['Managed'] == 'no' and inv['C.IB']['Target'] is None      # collateral only: no ticket
    assert inv['C.IB']['Pledged'] == 60 and inv['C.IB']['Free'] == 20.0 and inv['S.IB']['Borrowed'] == 50
    assert not any(t['Key'] == 'bond|C.IB' for t in v['todo'])
    ret = _todo(v, 'ret|B1')
    assert ret['Action'] == 'ROLL' and ret['Level'] == 'red'                       # still short, ends tomorrow
    assert not any(t['Action'] == 'BORROW' for t in v['todo'])                     # short is covered
    assert v['bor'][0]['Cover'] == '120%' and '# Borrows' in v['text']


def test_code_column_and_pledged_mapped_bond():
    _state({'A.IB': {'holding': 100.0}, 'S.IB': {'holding': -50.0}, 'NCD1Y': {'holding': 80.0}})
    L.ensure_seeded(T._load_state())
    F.CODE_MAP_FILE.write_text(json.dumps([{'instrument': 'NCD1Y', 'code': 'N1.IB', 'note': ''},
                                           {'instrument': 'NCD1Y', 'code': 'N2.IB', 'note': ''}]))
    L.apply_snapshot({'N1.IB': 50.0, 'N2.IB': 30.0}, pd.Timestamp('2026-12-06 16:00'))
    F.BORROW_FILE.write_text(json.dumps([{'ref': 'B1', 'code': 'S.IB', 'face': 50, 'start': '2026-12-01', 'end': '2030-01-01',
                                          'fee_bp': 30, 'cpty': 'X', 'margin_pct': 100, 'status': 'open', 'note': '',
                                          'collateral': [{'code': 'N1.IB', 'face': 50, 'haircut_pct': 0}]}]))
    v = P.build_view()
    inv = {r['Instrument']: r for r in v['inv']}
    assert inv['NCD1Y']['Code'] == 'N1.IB 50 · N2.IB 30' and inv['NCD1Y']['Pledged'] == 50
    assert inv['A.IB']['Code'] == 'A.IB' and 'no code' in inv['LGB30Y']['Code']
    assert 'N1.IB' not in inv                                                   # rolled into NCD1Y
    assert not any('pledged but only' in t for _, t in v['alerts'])             # N1 held 50 by code: backed
    assert 'LGB30Y' == _todo(v, 'bond|LGB30Y')['Instrument'] and not any(t['Key'] == 'borrow|LGB30Y' for t in v['todo'])


def _map(*pairs):
    F.CODE_MAP_FILE.write_text(json.dumps([{'instrument': i, 'code': c, 'note': ''} for i, c in pairs]))


def test_buy_a_label_sell_names_the_bonds(monkeypatch):
    # book: NCD1Y target 80, LGB30Y target 10
    _state({'A.IB': {'holding': 100.0}, 'S.IB': {'holding': -50.0}, 'NCD1Y': {'holding': 200.0}})
    L.ensure_seeded(T._load_state())
    _map(('NCD1Y', 'N1.IB'), ('NCD1Y', 'N2.IB'))
    L.apply_snapshot({'N1.IB': 150.0, 'N2.IB': 50.0}, pd.Timestamp('2026-12-06 16:00'))
    F.BORROW_FILE.write_text(json.dumps([{'ref': 'B1', 'code': 'S.IB', 'face': 50, 'start': '2026-12-01', 'end': '2030-01-01',
                                          'fee_bp': 30, 'cpty': 'X', 'margin_pct': 100, 'status': 'open', 'note': '',
                                          'collateral': [{'code': 'N1.IB', 'face': 90, 'haircut_pct': 0}]}]))
    v = P.build_view()
    buy = _todo(v, 'bond|LGB30Y')                                  # a buy stays the label
    assert buy['Instrument'] == 'LGB30Y' and buy['Qty'] == 10.0
    sells = {t['Instrument']: t['Qty'] for t in v['todo'] if t['Key'].startswith('bond|NCD1Y|')}
    assert sells == {'N1.IB': -60.0, 'N2.IB': -50.0}               # sell 120; N1 only 60 free (90 pledged)
    assert 'bid LGB30Y 10MM' in v['text'] and 'offer N1.IB 60MM' in v['text'] and 'offer N2.IB 50MM' in v['text']
    assert not any(ln.startswith('offer NCD1Y') for ln in v['text'].splitlines())   # only the '#' note
    left = [t for t in v['todo'] if t['Kind'] == 'nocode']
    assert left and left[0]['Qty'] == -10.0 and 'NOT SENT: offer NCD1Y 10MM' in v['text']


def test_sell_without_any_code_is_not_sent():
    _state({'A.IB': {'holding': 100.0}, 'S.IB': {'holding': -50.0}, 'NCD1Y': {'holding': 200.0}})
    v = P.build_view()
    t = _todo(v, 'nocode|NCD1Y')
    assert t['Action'] == 'NAME BOND' and t['Qty'] == -120.0
    assert 'offer NCD1Y' not in v['text'].replace('# NOT SENT: offer NCD1Y', '')


def test_single_code_needs_no_snapshot():
    _state({'NCD1Y': {'holding': 200.0}})
    _map(('NCD1Y', 'N1.IB'))
    assert _todo(P.build_view(), 'bond|NCD1Y|N1.IB')['Qty'] == -120.0


def test_hyphenated_names_merge():
    T._STATE_FILE.write_text(json.dumps({'LGB-5Y': {'holding': 40.0}, 'LGB5Y': {'holding': 2.0}}))
    st = T._load_state()
    assert st['LGB5Y'] == {'holding': 42.0} and 'LGB-5Y' not in st
    from web.tabs.risk.helpers import normalize_risk_ticker as n
    assert [n(x) for x in ('LGB-5Y', 'NCD-1Y', 'MTN-3Y', 'CGB-10Y', '260205.IB')] == \
        ['LGB5Y', 'NCD1Y', 'MTN3Y', 'CGB-10Y', '260205.IB']


def test_swap_band_and_dv01_columns(monkeypatch):
    monkeypatch.setitem(TARGETS, 'FR007S5Y.IR', 1000.0)     # target 1000MM -> ~465k DV01
    k = F.swap_dv01_k_per_mm('FR007S5Y.IR')
    for held, ticketed in ((990.0, False), (920.0, False), (800.0, True)):   # 10MM < 50MM; 8% <= 10%; 20%
        _state({'FR007S5Y.IR': {'holding': held}})
        v = P.build_view()
        assert any(t['Key'] == 'bond|FR007S5Y.IR' for t in v['todo']) == ticketed, held
        row = next(r for r in v['inv'] if r['Instrument'] == 'FR007S5Y.IR')
        assert row['DV01'] == round(held * k, 2) and row['GapDV01'] == round((1000 - held) * k, 2)
    t = _todo(v, 'bond|FR007S5Y.IR')
    assert t['Qty'] == 200.0 and 'DV01 gap +' in t['Note'] and 'receive FR007S5Y.IR 200MM' in v['text']


def test_untargeted_swap_tenor_is_hedged(monkeypatch):
    state = {'FR007S2Y.IR': {'holding': -2000.0}, 'FR007S4Y.IR': {'holding': 20.0}, 'X.IB': {'holding': 500.0},
             'SHI3MS1Y.IR': {'holding': 0.0}, '__alpha_packages__': {}}
    assert sorted(T._held_only_swaps(state, {'FR007S1Y.IR': {}})) == ['FR007S2Y.IR', 'FR007S4Y.IR']   # no bonds, no zeros
    monkeypatch.setitem(TARGETS, 'FR007S2Y.IR', 0.0)     # as _build_rows now lists it: target 0
    monkeypatch.setitem(TARGETS, 'FR007S4Y.IR', 0.0)
    _state(state)
    v = P.build_view()
    t = _todo(v, 'bond|FR007S2Y.IR')
    assert t['Qty'] == 2000.0 and t['Action'] == 'CLOSE' and 'receive FR007S2Y.IR 2000MM' in v['text']
    assert not any(x['Key'] == 'bond|FR007S4Y.IR' for x in v['todo'])      # 20MM is inside the 50MM minimum
    row = next(r for r in v['inv'] if r['Instrument'] == 'FR007S2Y.IR')
    assert row['Target'] == 0.0 and row['Managed'] == 'yes'


def test_open_yield_and_pnl():
    _state({'A.IB': {'holding': 100.0, 'open_px': 2.0}})        # close 1.8, duration 5
    v = P.build_view()
    row = next(r for r in v['inv'] if r['Instrument'] == 'A.IB')
    assert row['Open'] == 2.0 and row['Pnl'] == pytest.approx(100 * 5 * 0.2 / 100) and 'P&L +1.0MM' in v['cards']['inventory']
    inv = [dict(r, Open=1.7) if r['Instrument'] == 'A.IB' else r for r in v['inv']]
    assert P.apply_inventory_edits(inv) and T._load_state()['A.IB']['open_px'] == 1.7
    assert not P.apply_inventory_edits(P.build_view()['inv'])
