# -*- coding: utf-8 -*-
"""Summary > Tickets: the orders and the whole inventory, on four switchable cards under the header and alerts.

Each number has one source and is shown once:

  Alerts     what needs a look but is not an order: collateral cover, maturities, pledged-but-not-held, idle borrow,
             file problems, possible double counts
  To do      every order: bond trades (OPEN / CLOSE / FLIP), Alpha packages, BORROW before a short, RETURN / ROLL
             of a borrow that is ending. Type the MM done in Done: the holding moves by that much.
  Inventory  one row per instrument held, targeted or in the borrow book: held, target, gap, pledged, borrowed,
             free, maturity, and the order settings (trade as, max/day). Held can be corrected here.
  Borrows    the open borrow book, one row per borrow (edit it in inventory.xlsx)
  Activity   recent holding changes by source, the ticket text, the Alpha execution report

Inputs come from the app (Done, Held, Limit, Trade as, Max/day, Moved, Skip) and from the inventory files
(inventory.xlsx, confirmations.txt via "Read files"); every holding change goes through the ledger with its source.

Instruments held but never in the book (e.g. inventory that is only collateral) get no ticket: an instrument is
"managed" when the book targets it now, an Alpha package holds it, or the ticket history ever targeted it.
"""

from __future__ import annotations

import math

import dash
import pandas as pd
from dash import dash_table, dcc, html
from dash.dependencies import Input, Output, State

from web.tabs.beta.data import THEME
from . import borrow, holdings_ledger as ledger, inventory_files as files
from . import tickets as T

_MIN = T._MIN_TRADE_MM
_PENDING_MOVED = '__pending_moved__'   # state entry: {package key: Moved (bp) typed before its Done}
_RED, _AMBER = '#e55353', '#d9a441'
_EDIT_BG = 'rgba(99,179,237,0.10)'
_SRC = {'internal_snapshot': 'snapshot', 'confirmation': 'confirm', 'ticket_fill': 'done', 'package_fill': 'pkg done',
        'manual_adj': 'typed', 'migration': 'opening', 'seed': 'seed', 'maturity': 'matured'}

TODO_COLS = [
    {'name': 'Action', 'id': 'Action'},
    {'name': 'Instrument', 'id': 'Instrument'},
    {'name': 'Qty (MM)', 'id': 'Qty', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Left', 'id': 'Left', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Limit (%)', 'id': 'Limit', 'type': 'numeric', 'editable': True, 'format': T._fmt(4)},
    {'name': 'Done (MM)', 'id': 'Done', 'type': 'numeric', 'editable': True, 'format': T._fmt(1)},
    {'name': 'Moved (bp)', 'id': 'Moved', 'type': 'numeric', 'editable': True, 'format': T._fmt(2)},
    {'name': 'Skip', 'id': 'Skip', 'presentation': 'dropdown', 'editable': True},
    {'name': 'Note', 'id': 'Note'},
]
INV_COLS = [
    {'name': 'Instrument', 'id': 'Instrument'},
    {'name': 'Held', 'id': 'Held', 'type': 'numeric', 'editable': True, 'format': T._fmt(1, True)},
    {'name': 'Target', 'id': 'Target', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Gap', 'id': 'Gap', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Pledged', 'id': 'Pledged', 'type': 'numeric', 'format': T._fmt(1)},
    {'name': 'Borrowed', 'id': 'Borrowed', 'type': 'numeric', 'format': T._fmt(1)},
    {'name': 'Free', 'id': 'Free', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Matures', 'id': 'Matures'},
    {'name': 'Close (%)', 'id': 'Close', 'type': 'numeric', 'format': T._fmt(4)},
    {'name': 'Trade as', 'id': 'TradeAs', 'editable': True},
    {'name': 'Max/day', 'id': 'MaxDay', 'type': 'numeric', 'editable': True, 'format': T._fmt(1)},
    {'name': 'Last change', 'id': 'LastChange'},
]
BORROW_COLS = ['Ref', 'Bond', 'Face', 'End', 'Days', 'Collateral', 'Cover', 'Cpty', 'Fee bp']
ACT_COLS = ['When', 'Source', 'Instrument', 'Change', 'Note']


# ── layout ───────────────────────────────────────────────────────────────────────────────────────────────

def _btn(label, btn_id, primary=False):
    return html.Button(label, id=btn_id, n_clicks=0, style={
        'fontSize': '12px', 'padding': '6px 14px', 'cursor': 'pointer', 'borderRadius': '4px',
        'fontWeight': 'bold' if primary else 'normal',
        'backgroundColor': THEME['accent'] if primary else THEME['bg_input'],
        'color': THEME['bg_card'] if primary else THEME['text_main'], 'border': f'1px solid {THEME["accent"]}'})


def _section(title):
    return html.Div(title, style={'color': THEME['text_main'], 'fontWeight': '600', 'fontSize': '13px',
                                  'margin': '14px 0 6px'})


def _table(table_id, columns, conditional=(), left=(), **kw):
    return dash_table.DataTable(
        id=table_id, data=[], columns=columns, page_size=kw.pop('page_size', 200),
        style_table={'overflowX': 'auto'},
        style_cell={'textAlign': 'right', 'padding': '5px 9px', 'fontSize': '12px', 'border': 'none',
                    'backgroundColor': THEME['table_row_odd'], 'color': THEME['text_main']},
        style_cell_conditional=[{'if': {'column_id': c}, 'textAlign': 'left'} for c in left],
        style_header={'backgroundColor': THEME['table_header'], 'color': THEME['text_main'], 'fontWeight': 'bold',
                      'border': 'none', 'fontSize': '11px'},
        style_data_conditional=[{'if': {'row_index': 'odd'}, 'backgroundColor': THEME['bg_card']}, *conditional],
        **kw)


def _signed(col):
    return [{'if': {'filter_query': f'{{{col}}} > 0', 'column_id': col}, 'color': THEME['success'], 'fontWeight': 'bold'},
            {'if': {'filter_query': f'{{{col}}} < 0', 'column_id': col}, 'color': THEME['danger'], 'fontWeight': 'bold'}]


CARDS = (('todo', 'To do'), ('inventory', 'Inventory'), ('borrows', 'Borrows'), ('activity', 'Activity'))


def _card_style(active: bool) -> dict:
    return {'flex': '1 1 150px', 'maxWidth': '240px', 'textAlign': 'left', 'cursor': 'pointer', 'padding': '9px 14px',
            'borderRadius': '6px', 'color': THEME['text_main'],
            'backgroundColor': THEME['table_header'] if active else THEME['bg_card'],
            'border': f"1px solid {THEME['accent'] if active else THEME['table_header']}",
            'borderBottom': f"3px solid {THEME['accent'] if active else 'transparent'}"}


def _card(key: str, title: str) -> html.Button:
    return html.Button([
        html.Div(title, style={'fontWeight': '600', 'fontSize': '13px'}),
        html.Div(id=f'tickets-card-{key}-sub', style={'fontSize': '11px', 'color': THEME['text_sub'], 'marginTop': '2px'}),
    ], id=f'tickets-card-{key}', n_clicks=0, className='an-ticket-card',   # a class exempts it from the neutral
       style=_card_style(key == 'todo'))                                  # button rule in design.css


def _pane(key: str, children: list) -> html.Div:
    # every pane stays mounted (only hidden), so the data callback can always fill all the tables
    return html.Div(children, id=f'tickets-pane-{key}', style={'display': 'block' if key == 'todo' else 'none'})


def _hint(text: str) -> html.Div:
    return html.Div(text, style={'color': THEME['text_sub'], 'fontSize': '11px', 'margin': '0 0 6px'})


def build_tickets_page() -> html.Div:
    todo = _table('tickets-todo-table', TODO_COLS, left=('Action', 'Instrument', 'Note', 'Skip'), conditional=[
        *_signed('Qty'),
        # editable cells are tinted only on the rows where they apply
        {'if': {'filter_query': '{Kind} = "bond"', 'column_id': 'Limit'}, 'backgroundColor': _EDIT_BG},
        {'if': {'filter_query': '{Kind} = "bond" || {Kind} = "pkg"', 'column_id': 'Done'}, 'backgroundColor': _EDIT_BG},
        {'if': {'filter_query': '{Kind} = "pkg" && {Action} = "OPEN"', 'column_id': 'Moved'}, 'backgroundColor': _EDIT_BG},
        {'if': {'filter_query': '{Kind} = "pkg" && {Action} = "OPEN"', 'column_id': 'Skip'}, 'backgroundColor': _EDIT_BG},
        {'if': {'filter_query': '{Level} = "red"', 'column_id': ['Action', 'Note']}, 'color': _RED, 'fontWeight': 'bold'},
        {'if': {'filter_query': '{Level} = "amber"', 'column_id': ['Action', 'Note']}, 'color': _AMBER},
        {'if': {'column_id': 'Action'}, 'fontWeight': '600'},
    ], dropdown={'Skip': {'options': [{'label': '', 'value': ''}, {'label': 'missed', 'value': 'missed'}]}},
        style_data={'whiteSpace': 'normal', 'height': 'auto'})
    inv = _table('tickets-inventory-table', INV_COLS, left=('Instrument', 'Matures', 'TradeAs', 'LastChange'), conditional=[
        *_signed('Gap'),
        *[{'if': {'column_id': c}, 'backgroundColor': _EDIT_BG} for c in ('Held', 'TradeAs', 'MaxDay')],
        {'if': {'filter_query': '{Free} < 0', 'column_id': 'Free'}, 'color': _RED, 'fontWeight': 'bold'},
        {'if': {'filter_query': '{Managed} = "no"'}, 'color': THEME['text_sub']},
        {'if': {'column_id': 'Instrument'}, 'fontWeight': '600'},
    ])
    bor = _table('tickets-borrow-table', [{'name': c, 'id': c} for c in BORROW_COLS],
                 left=('Ref', 'Bond', 'End', 'Collateral', 'Cpty'), conditional=[
        {'if': {'filter_query': '{Level} = "red"'}, 'color': _RED},
        {'if': {'filter_query': '{Level} = "amber"'}, 'color': _AMBER}])
    act = _table('tickets-activity-table', [{'name': c, 'id': c} for c in ACT_COLS],
                 left=('When', 'Source', 'Instrument', 'Note'), conditional=_signed('Change'), page_size=50)
    return html.Div(id='summary-tab-tickets', children=[
        html.Div([
            html.Div([
                html.Div("Tickets & Inventory", style={'color': THEME['text_main'], 'fontWeight': '600', 'fontSize': '16px'}),
                html.Div(id='tickets-subtitle', style={'fontSize': '11px', 'color': THEME['text_sub'], 'marginTop': '3px'}),
            ]),
            html.Div([
                _btn("Read files", 'tickets-read-btn', primary=True),
                _btn("Excel template", 'tickets-template-btn'),
                html.Div([html.Span("Copy tickets", style={'fontSize': '12px', 'color': THEME['text_main']}),
                          dcc.Clipboard(id='tickets-copy', content='', title='Copy the To do list as broker lines',
                                        style={'fontSize': '16px', 'color': THEME['accent'], 'cursor': 'pointer'})],
                         style={'display': 'flex', 'alignItems': 'center', 'gap': '6px', 'padding': '5px 12px',
                                'border': f'1px solid {THEME["accent"]}', 'borderRadius': '4px'}),
            ], style={'display': 'flex', 'alignItems': 'center', 'gap': '8px'}),
        ], style={'display': 'flex', 'alignItems': 'center', 'justifyContent': 'space-between', 'flexWrap': 'wrap',
                  'gap': '10px'}),
        html.Div(id='tickets-read-status', style={'fontSize': '12px', 'marginTop': '8px'}),
        html.Div(id='tickets-alerts', style={'marginTop': '10px'}),

        html.Div([_card(k, t) for k, t in CARDS],
                 style={'display': 'flex', 'gap': '10px', 'flexWrap': 'wrap', 'margin': '12px 0 10px'}),
        _pane('todo', [
            _hint("Type the MM done in Done; the holding moves by that much · packages: Moved (bp) and Skip "
                  "feed the execution report"),
            html.Div(todo, className='risk-panel-flush-tbl'),
        ]),
        _pane('inventory', [
            _hint("Held, Trade as and Max/day are editable · grey = held but not in the book (no ticket)"),
            html.Div(inv, className='risk-panel-flush-tbl'),
        ]),
        _pane('borrows', [
            _hint("Open borrows · edit them in inventory.xlsx, then Read files"),
            html.Div(bor, className='risk-panel-flush-tbl'),
        ]),
        _pane('activity', [
            _hint("Holding changes, last 5 days"),
            html.Div(act, className='risk-panel-flush-tbl'),
            _section("Ticket text"),
            dcc.Textarea(id='tickets-output', value='', readOnly=True, spellCheck=False, style={
                'width': '100%', 'height': '140px', 'fontFamily': 'var(--font-mono)', 'fontSize': '12px',
                'backgroundColor': THEME['bg_input'], 'color': THEME['text_main'],
                'border': f'1px solid {THEME["table_header"]}', 'borderRadius': '4px', 'padding': '8px'}),
            _section("Alpha package execution"),
            html.Div(id='tickets-exec-summary', style={'fontSize': '12px', 'color': THEME['text_main'], 'marginBottom': '6px'}),
            html.Div(T.build_exec_report_table(), className='risk-panel-flush-tbl'),
        ]),
    ])


# ── view model ───────────────────────────────────────────────────────────────────────────────────────────

def _managed(rows, pkg_rows) -> set:
    codes = {r['Instrument'] for r in rows if abs(T._num(r.get('Target')) or 0.0) >= _MIN}
    for p in pkg_rows:
        codes |= set(p.get('_target') or {}) | set(p.get('_held') or {})
    try:
        h = pd.read_pickle(T._HISTORY_FILE)
        codes |= set(h.loc[pd.to_numeric(h['target_mm'], errors='coerce').abs() >= _MIN, 'instrument'])
    except Exception:
        pass
    return codes


def _bond_action(hold, trade):
    after = hold + trade
    if abs(hold) < _MIN or (abs(after) > abs(hold) and hold * after >= 0):
        return 'OPEN'
    return 'CLOSE' if hold * after >= 0 else 'FLIP'


def _last_changes(df) -> dict:
    if df.empty:
        return {}
    last = df.sort_values(['as_of', 'logged']).groupby('code').tail(1)
    return {r.code: ('opening' if pd.Timestamp(r.as_of) <= ledger.OPENING else
                     f"{_SRC.get(r.source, r.source)} {pd.Timestamp(r.as_of):%m-%d %H:%M}") for r in last.itertuples()}


def build_view(read_msgs=None) -> dict:
    rows, pkg_rows = T._build_all()
    state = T._load_state()
    ledger.ensure_seeded(state)
    before = ledger.cache_holdings(state)
    if T._seed_packages(state, pkg_rows):          # one-time (user 2026-12-03): current packages count as held
        ledger.record_diff(before, ledger.cache_holdings(state), 'seed', note='one-time package seed')
        T._save_state(state)
        rows, pkg_rows = T._build_all()
    rows = [r for r in rows if r.get('Instrument') != T._TOTAL]
    led = ledger.load()
    held = ledger.cache_holdings(state)
    borrows = files.load_borrows()
    bonds = borrow.bond_table()
    ev = borrow.evaluate(borrows, held, bonds)
    managed = _managed(rows, pkg_rows)
    open_b = [b for b in borrows if b.get('status') == 'open']
    pledged, borrowed = {}, {}
    for b in open_b:
        borrowed[b['code']] = borrowed.get(b['code'], 0.0) + b['face']
        for c in b['collateral']:
            pledged[c['code']] = pledged.get(c['code'], 0.0) + c['face']
    pending_moved = state.get(_PENDING_MOVED) or {}
    alerts = []   # (level, text)

    # To do: Alpha packages
    todo = []
    for p in pkg_rows:
        if not p.get('Order'):
            continue
        trade = {c: v for c, v in (p.get('_trade') or {}).items() if abs(v) >= _MIN}
        note = ' / '.join(f"{c} {v:+g}" for c, v in trade.items())
        level = ''
        if p['_exiting']:
            note += ' · at market'
        elif p.get('Room') is not None:
            note += f" · room {p['Room']:.2f}bp to do-not-cross {p['NoCross']:.2f}bp"
            if p['Room'] <= 0:
                note, level = note + ' · NO ROOM: skip it', 'amber'
        todo.append({'Kind': 'pkg', 'Key': f"pkg|{p['_key']}", 'Action': 'CLOSE' if p['_exiting'] else 'OPEN',
                     'Instrument': f"{p['Package']} (package, leg 1)", 'Qty': p.get('Trade1'), 'Left': None,
                     'Limit': None, 'Done': None, 'Moved': pending_moved.get(p['_key']), 'Skip': '', 'Note': note,
                     'Level': level})

    # To do: bonds
    short_after = {}
    for r in rows:
        code, today = r['Instrument'], T._num(r.get('Today')) or 0.0
        hold = T._num(r.get('Holding')) or 0.0
        if code not in managed or abs(today) < _MIN:     # rows are only book instruments (and held ones in it)
            continue
        notes, level = [], ''
        ov = str(r.get('Override') or '').strip()
        if ov and ov != code:
            notes.append(f'trade as {ov}')
        left = T._num(r.get('Left')) or 0.0
        if abs(left) >= _MIN:
            notes.append(f"capped at {T._num(r.get('MaxDay')):g}/day")
        if r.get('Age'):
            notes.append(f"working {r['Age']}bd, {r.get('Filled') or 0:.0f}% done")
        if today < 0 and not code.upper().endswith('.IR'):
            free = hold - pledged.get(code, 0.0)
            if pledged.get(code) and -today > max(free, 0.0) + 1e-9 and hold > 0:
                notes.append(f"only {max(free, 0.0):g} free, {pledged[code]:g} pledged")
                level = 'red'
            if hold + today < -_MIN:
                short_after[code] = -(hold + today)
        todo.append({'Kind': 'bond', 'Key': f'bond|{code}', 'Action': _bond_action(hold, T._num(r.get('Trade')) or today),
                     'Instrument': code, 'Qty': today, 'Left': left if abs(left) >= _MIN else None,
                     'Limit': T._num(r.get('TicketPx')), 'Done': None, 'Moved': None, 'Skip': '',
                     'Note': ' · '.join(notes), 'Level': level})

    # To do: borrow before a short (now or after today's sells), return / roll an ending borrow
    for code in sorted({c for c, h in held.items() if h < -_MIN} | set(short_after)):
        if code.upper().endswith('.IR'):
            continue
        need = max(short_after.get(code, 0.0), -held.get(code, 0.0))
        gap = need - borrowed.get(code, 0.0)
        if gap >= _MIN:
            when = 'already short' if -held.get(code, 0.0) - borrowed.get(code, 0.0) >= _MIN else 'before the sell'
            todo.insert(0, {'Kind': 'borrow', 'Key': f'borrow|{code}', 'Action': 'BORROW', 'Instrument': code,
                            'Qty': round(gap, 4), 'Left': None, 'Limit': None, 'Done': None, 'Moved': None, 'Skip': '',
                            'Note': f"{when}: short {need:g}, borrowed {borrowed.get(code, 0.0):g} · add it to Borrows",
                            'Level': 'red'})
    for b in ev['rows']:
        if b['Days'] > borrow.AMBER_DAYS:
            continue
        short = max(0.0, -held.get(b['Borrowed'], 0.0))
        act = 'RETURN' if short < _MIN else 'ROLL'
        todo.insert(0, {'Kind': 'borrow', 'Key': f"ret|{b['Ref']}", 'Action': act, 'Instrument': f"{b['Borrowed']} ({b['Ref']})",
                        'Qty': b['Face'], 'Left': None, 'Limit': None, 'Done': None, 'Moved': None, 'Skip': '',
                        'Note': (f"ends {b['End']} ({b['Days']}bd) · short now {short:g} · cpty {b['Cpty'] or '-'} · "
                                 "update Borrows when done"), 'Level': b['Level'] if b['Level'] != 'ok' else 'amber'})

    # Alerts: borrow-book issues that are not To do rows, plus file and package warnings
    alerts += [(lv, t) for lv, t, k in ev['issues'] if k not in ('deadline', 'uncovered')]
    missing = sorted(set(T._package_pending(pkg_rows)) - {r['Instrument'] for r in rows})
    if missing:
        alerts.append(('amber', f"package legs not in the bond table: {', '.join(missing)}"))
    rs = files.read_status()
    if rs['stale']:
        alerts.insert(0, ('amber', f"{', '.join(rs['stale'])} changed since the last read - press Read files."))

    # Inventory
    last = _last_changes(led)
    by_code = {r['Instrument']: r for r in rows}
    inv = []
    for code in sorted(set(by_code) | set(pledged) | set(borrowed) | {c for c, v in held.items() if abs(v) >= _MIN},
                       key=str.upper):
        r = by_code.get(code, {})
        h = held.get(code, 0.0)
        is_m = code in managed and code in by_code       # held but outside the book: no target, no ticket
        tgt = T._num(r.get('Target')) if is_m else None
        mat = bonds['maturity'].get(code) if code in bonds.index else None
        inv.append({'Instrument': code, 'Held': round(h, 4), 'Target': tgt,
                    'Gap': round(tgt - h, 4) if tgt is not None and abs(tgt - h) >= _MIN else None,
                    'Pledged': pledged.get(code), 'Borrowed': borrowed.get(code),
                    'Free': round(h - pledged.get(code, 0.0), 4) if pledged.get(code) else None,
                    'Matures': f'{mat:%Y-%m-%d}' if mat is not None and not pd.isna(mat) else '',
                    'Close': T._num(r.get('Close')),
                    'TradeAs': (r.get('Override') if r.get('Override') not in (None, code) else ''),
                    'MaxDay': T._num(r.get('MaxDay')), 'LastChange': last.get(code, ''),
                    'Managed': 'yes' if is_m else 'no'})

    # Borrows
    bor = [{'Ref': b['Ref'], 'Bond': b['Borrowed'], 'Face': b['Face'], 'End': b['End'], 'Days': b['Days'],
            'Collateral': b['Collateral'], 'Cover': f"{b['Coverage']:.0%}" if b['Coverage'] is not None else '-',
            'Cpty': b['Cpty'], 'Fee bp': b['Fee bp'], 'Level': b['Level']} for b in ev['rows']]

    # Activity: last 5 days of holding changes
    act = []
    if not led.empty:
        recent = led[led['as_of'] >= pd.Timestamp.today().normalize() - pd.Timedelta(days=5)]
        for e in recent.sort_values(['as_of', 'logged'], ascending=False).head(300).itertuples():
            act.append({'When': f'{pd.Timestamp(e.as_of):%m-%d %H:%M}', 'Source': _SRC.get(e.source, e.source),
                        'Instrument': e.code, 'Change': e.qty if e.kind == 'delta' else None,
                        'Note': (f'set to {e.qty:g}' + (f' · {e.note}' if e.note else '')) if e.kind == 'set' else e.note})

    # Ticket text: packages, managed bonds, borrow actions
    lines = T._package_lines(pkg_rows)
    bond_lines = T._trade_lines([r for r in rows if r['Instrument'] in managed])
    bor_lines = [f"{t['Action'].lower()} {t['Instrument']} {t['Qty']:g}MM | {t['Note']}" for t in todo if t['Kind'] == 'borrow']
    text = '\n'.join((['# Alpha packages (T+1 at market, within the do-not-cross level)'] + lines + [''] if lines else [])
                     + (['# Bonds'] + bond_lines + [''] if bond_lines else [])
                     + (['# Borrows'] + bor_lines if bor_lines else [])).strip()

    n_red = sum(1 for t in todo if t['Level'] == 'red') + sum(1 for lv, _ in alerts if lv == 'red')
    subtitle = (f"{len(todo)} to do · {len(inv)} instruments · {len(bor)} open borrows · files read "
                f"{rs['at'] or 'never'}" + (f" · {n_red} red" if n_red else '')
                + f" · files in {files.WORKBOOK.parent}")
    exec_rows, exec_txt = T.execution_report()
    todo_red = sum(1 for t in todo if t['Level'] == 'red')
    due = sum(1 for b in ev['rows'] if b['Days'] <= borrow.AMBER_DAYS)
    cards = {'todo': f"{len(todo)} orders" + (f" · {todo_red} red" if todo_red else ''),
             'inventory': f"{len(inv)} instruments",
             'borrows': f"{len(bor)} open" + (f" · {due} ending soon" if due else ''),
             'activity': f"{len(act)} change(s) in 5 days"}
    return {'cards': cards, 'todo': todo, 'inv': inv, 'bor': bor, 'act': act, 'alerts': alerts, 'text': text,
            'subtitle': subtitle, 'exec_rows': exec_rows, 'exec_txt': exec_txt, 'read_msgs': read_msgs or []}


# ── edits ────────────────────────────────────────────────────────────────────────────────────────────────

def apply_todo_edits(data: list[dict]) -> bool:
    """Done on a bond moves its holding by that MM (in the order's direction); Done on a package fills that share
    of every leg; Moved / Skip log the package execution; Limit changes the bond's worst price."""
    rows, pkg_rows = T._build_all()
    by_code = {r['Instrument']: r for r in rows}
    by_pkg = {p['_key']: p for p in pkg_rows}
    state = T._load_state()
    ledger.ensure_seeded(state)
    pend = dict(state.get(_PENDING_MOVED) or {})
    changed = False
    before = ledger.cache_holdings(state)
    for d in data:                                     # packages first: their legs move the bond holdings
        kind, _, key = str(d.get('Key') or '').partition('|')
        p = by_pkg.get(key) if kind == 'pkg' else None
        if p is None:
            continue
        moved, done = T._num(d.get('Moved')), T._num(d.get('Done'))
        if moved is not None and moved != pend.get(key):
            pend[key] = moved
            changed = True
        if d.get('Skip') == 'missed' and p.get('Order') and not p['_exiting']:
            T._log_event(p, 'missed', p.get('Trade1') or 0.0, None)
            pend.pop(key, None)
            changed = True
        if done:
            step = math.copysign(abs(done), p.get('Trade1') or 1.0)
            T._log_event(p, 'exit' if p['_exiting'] else 'entry', step, pend.pop(key, moved))
            T._apply_package_fill(state, p, (p.get('Held1') or 0.0) + step)
            changed = True
    ledger.record_diff(before, ledger.cache_holdings(state), 'package_fill')
    before = ledger.cache_holdings(state)
    for d in data:
        kind, _, code = str(d.get('Key') or '').partition('|')
        r = by_code.get(code) if kind == 'bond' else None
        if r is None:
            continue
        entry = state.setdefault(code, {})
        done = T._num(d.get('Done'))
        if done:
            step = math.copysign(abs(done), T._num(r.get('Today')) or T._num(r.get('Trade')) or 1.0)
            entry['holding'] = round((T._num(entry.get('holding')) or 0.0) + step, 4)
            changed = True
        lim, cur = T._num(d.get('Limit')), T._num(r.get('TicketPx'))
        if (lim is None) != (cur is None) or (lim is not None and abs(lim - cur) > 1e-9):
            close = T._num(r.get('Close'))
            entry['ticket_px'] = lim if lim is not None and (close is None or abs(lim - close) > 1e-9) else None
            changed = True
    ledger.record_diff(before, ledger.cache_holdings(state), 'ticket_fill', note='Done in To do')
    if not changed:
        return False
    if pend:
        state[_PENDING_MOVED] = pend
    else:
        state.pop(_PENDING_MOVED, None)
    T._save_state(state)
    T._save_history(T._build_all()[0])
    return True


def apply_inventory_edits(data: list[dict]) -> bool:
    """Held is a correction of the position (logged as 'typed'); Trade as / Max/day are order settings."""
    state = T._load_state()
    ledger.ensure_seeded(state)
    before = ledger.cache_holdings(state)
    changed = False
    for d in data:
        code = d.get('Instrument')
        if not code:
            continue
        entry = dict(state.get(code) or {})

        def key(e):
            return (T._num(e.get('holding')) or 0.0, e.get('override') or None, T._num(e.get('max_day')))
        old = key(entry)
        held = T._num(d.get('Held'))
        if held is not None and abs(held - old[0]) > 1e-9:
            entry['holding'] = held
        ov = str(d.get('TradeAs') or '').strip()
        entry['override'] = ov if ov and ov != code else None
        entry['max_day'] = T._num(d.get('MaxDay'))
        if key(entry) != old:
            changed = True
        else:
            continue
        if any(entry.get(k) is not None for k in ('holding', 'open_px', 'override', 'max_day', 'ticket_px')):
            state[code] = entry
        else:
            state.pop(code, None)
    if not changed:
        return False
    ledger.record_diff(before, ledger.cache_holdings(state), 'manual_adj', note='typed in Inventory')
    T._save_state(state)
    T._save_history(T._build_all()[0])
    return True


# ── callback ─────────────────────────────────────────────────────────────────────────────────────────────

def _alert_divs(alerts):
    return [html.Div(f"● {t}", style={'color': {'red': _RED, 'amber': _AMBER}.get(lv, THEME['text_sub']),
                                      'fontSize': '12px', 'marginBottom': '2px'}) for lv, t in alerts]


def register_tickets_page_callbacks(app):
    @app.callback(
        [Output('tickets-subtitle', 'children'), Output('tickets-read-status', 'children'),
         Output('tickets-alerts', 'children'), Output('tickets-todo-table', 'data'),
         Output('tickets-inventory-table', 'data'), Output('tickets-borrow-table', 'data'),
         Output('tickets-activity-table', 'data'), Output('tickets-copy', 'content'),
         Output('tickets-output', 'value'), Output('tickets-exec-table', 'data'),
         Output('tickets-exec-summary', 'children')]
        + [Output(f'tickets-card-{k}-sub', 'children') for k, _ in CARDS],
        [Input('an-summary-subtabs', 'value'), Input('summary-refresh-btn', 'n_clicks'),
         Input('tickets-read-btn', 'n_clicks'), Input('tickets-template-btn', 'n_clicks'),
         Input('tickets-todo-table', 'data_timestamp'), Input('tickets-inventory-table', 'data_timestamp')],
        [State('tickets-todo-table', 'data'), State('tickets-inventory-table', 'data')],
        prevent_initial_call=False,
    )
    def update(tab, _refresh, _read, _tpl, _ts_todo, _ts_inv, todo_data, inv_data):
        trig = dash.ctx.triggered_id
        if trig in ('an-summary-subtabs', 'summary-refresh-btn', None) and tab != 'tickets':
            raise dash.exceptions.PreventUpdate
        msgs: list = []
        if trig == 'tickets-read-btn':
            res, state = files.import_files(T._load_state())
            T._save_state(state)
            T._save_history(T._build_all()[0])
            msgs = [('', f"Read: {res.new_trades} new trade(s), {res.skipped_trades} already booked, "
                         f"{res.new_snapshot_lines} snapshot line(s), {res.borrows} borrow(s).")]
            msgs += [('', m) for m in res.holdings_changed[:30] + res.messages[:30]]
            msgs += [('amber', w) for w in res.warnings[:40]]
        elif trig == 'tickets-template-btn':
            made = files.make_template()
            msgs = [('', f"Created {files.WORKBOOK}" if made else f"{files.WORKBOOK} already exists, left untouched.")]
        elif trig == 'tickets-todo-table':
            apply_todo_edits(todo_data or [])
        elif trig == 'tickets-inventory-table':
            apply_inventory_edits(inv_data or [])
        v = build_view()
        status = [html.Div(t, style={'color': {'amber': _AMBER}.get(lv, THEME['text_sub'])}) for lv, t in msgs]
        alerts = _alert_divs(v['alerts'])
        return (v['subtitle'], status, alerts, v['todo'], v['inv'], v['bor'], v['act'], v['text'], v['text'],
                v['exec_rows'], v['exec_txt'], *[v['cards'][k] for k, _ in CARDS])

    @app.callback(
        [Output(f'tickets-pane-{k}', 'style') for k, _ in CARDS]
        + [Output(f'tickets-card-{k}', 'style') for k, _ in CARDS],
        [Input(f'tickets-card-{k}', 'n_clicks') for k, _ in CARDS],
        prevent_initial_call=True,
    )
    def switch_card(*_clicks):
        picked = str(dash.ctx.triggered_id).replace('tickets-card-', '')
        return ([{'display': 'block' if k == picked else 'none'} for k, _ in CARDS]
                + [_card_style(k == picked) for k, _ in CARDS])
