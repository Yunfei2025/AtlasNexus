import json

import pandas as pd
import pytest

from web.tabs.risk import borrow, holdings_ledger as L, inventory_files as F, tickets as T, tickets_page as P

TARGETS = {'A.IB': 100.0, 'S.IB': -50.0}      # the book: A long 100, S short 50


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    for mod, name, f in ((T, '_STATE_FILE', 'book.json'), (T, '_HISTORY_FILE', 'hist.pkl'), (T, '_FILL_LOG', 'fills.csv'),
                         (L, 'LEDGER_FILE', 'ledger.csv'), (F, 'BORROW_FILE', 'borrow.json'),
                         (F, 'READ_STAMP', 'read.json'), (F, 'WORKBOOK', 'inv.xlsx'), (F, 'CONFIRM_TXT', 'conf.txt')):
        monkeypatch.setattr(mod, name, tmp_path / f)
    monkeypatch.setattr(borrow, 'bond_table', lambda: pd.DataFrame(
        {'maturity': pd.to_datetime(['2030-01-01'] * 3), 'full_px': [100.0] * 3}, index=['A.IB', 'S.IB', 'C.IB']))

    def fake_build_all():
        st = T._load_state()
        codes = set(TARGETS) | {c for c in st if not c.startswith('__') and c in TARGETS}
        rows = [{'Instrument': c, 'Override': (st.get(c) or {}).get('override') or c,
                 'Holding': T._num((st.get(c) or {}).get('holding')), 'Target': TARGETS.get(c, 0.0),
                 'MaxDay': T._num((st.get(c) or {}).get('max_day')), 'OpenPx': None, 'Close': 1.8,
                 'TicketPx': T._num((st.get(c) or {}).get('ticket_px')), '_dur': 5.0, '_pkg_pending': 0.0}
                for c in sorted(codes)]
        return T._derive(rows), []
    monkeypatch.setattr(T, '_build_all', fake_build_all)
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


def test_done_moves_holding_in_order_direction_and_logs():
    _state({'A.IB': {'holding': 40.0}})
    v = P.build_view()
    rows = [dict(t, Done=20) if t['Key'] == 'bond|A.IB' else dict(t, Done=10) if t['Key'] == 'bond|S.IB' else t
            for t in v['todo']]
    assert P.apply_todo_edits(rows)
    st = T._load_state()
    assert st['A.IB']['holding'] == 60.0 and st['S.IB']['holding'] == -10.0   # typed 10 on a sell -> -10
    led = L.load()
    assert set(led.loc[led['source'] == 'ticket_fill', 'code']) == {'A.IB', 'S.IB'}
    assert L.holdings()['A.IB'] == 60.0
    v2 = P.build_view()
    assert _todo(v2, 'bond|A.IB')['Qty'] == 40.0 and _todo(v2, 'bond|A.IB')['Done'] is None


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
    inv = [dict(r, Held=45.0, TradeAs='A2.IB', MaxDay=10) if r['Instrument'] == 'A.IB' else r for r in inv]
    assert P.apply_inventory_edits(inv)
    st = T._load_state()['A.IB']
    assert st == {'holding': 45.0, 'open_px': 1.9, 'override': 'A2.IB', 'max_day': 10.0}
    led = L.load()
    assert led.iloc[-1][['source', 'code', 'qty']].tolist() == ['manual_adj', 'A.IB', 5.0]
    a = _todo(P.build_view(), 'bond|A.IB')
    assert a['Qty'] == 10.0 and a['Left'] == 45.0 and 'trade as A2.IB' in a['Note']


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
