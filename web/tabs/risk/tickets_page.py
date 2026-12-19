# -*- coding: utf-8 -*-
"""Summary > Tickets: the orders and the whole inventory, on four switchable cards under the header and alerts.

Each number has one source and is shown once:

  Alerts     what needs a look but is not an order: collateral cover, maturities, pledged-but-not-held, idle borrow,
             file problems, possible double counts
  To do      every order: bond trades (OPEN / CLOSE / FLIP), Alpha packages, BORROW before a short, RETURN / ROLL
             of a borrow that is ending. Type the MM done in Done: the holding moves by that much. A buy may be a
             curve label (bid LGB10Y); an offer of a label is split into the bonds held (offer 176326.IB), or shows
             NAME BOND when no bond can be named.
  Inventory  one row per instrument held, targeted or in the borrow book: held, target, gap, pledged, borrowed,
             free, maturity, and the order settings (trade as, max/day). Held can be corrected here.
  Borrows    the open borrow book, one row per borrow (edit it in inventory.xlsx)
  Activity   recent holding changes by source, the ticket text, the Alpha execution report

Inputs come from the app (Done, Held, Limit, Trade as, Max/day, Moved, Skip) and from the inventory files
(inventory.xlsx, confirmations.txt via "Read files"); every holding change goes through the ledger with its source.

Instruments held but never in the book (e.g. inventory that is only collateral) get no ticket: an instrument is
"managed" when the book targets it now, an Alpha package holds it, or the ticket history ever targeted it.
Swaps are the exception: every held tenor is managed, against target 0 if the book has none.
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
SWAP_BAND = 0.10     # a swap tenor is ticketed only when its DV01 gap is above 10% of its target DV01 ...
SWAP_MIN_MM = 50.0   # ... and the trade is at least 50MM notional (day-to-day roll-down stays inside the band)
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
    # the real bond(s) behind a book label (LGB30Y, NCD1Y ...), from the Bonds sheet; one label can be many codes
    {'name': 'Code', 'id': 'Code'},
    {'name': 'Held', 'id': 'Held', 'type': 'numeric', 'editable': True, 'format': T._fmt(1, True)},
    {'name': 'Target', 'id': 'Target', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Gap', 'id': 'Gap', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'DV01 (k/bp)', 'id': 'DV01', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Gap DV01', 'id': 'GapDV01', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Pledged', 'id': 'Pledged', 'type': 'numeric', 'format': T._fmt(1)},
    {'name': 'Borrowed', 'id': 'Borrowed', 'type': 'numeric', 'format': T._fmt(1)},
    {'name': 'Free', 'id': 'Free', 'type': 'numeric', 'format': T._fmt(1, True)},
    {'name': 'Matures', 'id': 'Matures'},
    {'name': 'Open (%)', 'id': 'Open', 'type': 'numeric', 'editable': True, 'format': T._fmt(4)},
    {'name': 'Close (%)', 'id': 'Close', 'type': 'numeric', 'format': T._fmt(4)},
    {'name': 'P&L (MM)', 'id': 'Pnl', 'type': 'numeric', 'format': T._fmt(2, True)},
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
    inv = _table('tickets-inventory-table', INV_COLS, left=('Instrument', 'Code', 'Matures', 'TradeAs', 'LastChange'),
                 style_data={'whiteSpace': 'normal', 'height': 'auto'}, conditional=[
        {'if': {'filter_query': '{Code} contains "no code"', 'column_id': 'Code'}, 'color': _AMBER},
        *_signed('Gap'), *_signed('GapDV01'), *_signed('Pnl'),
        *[{'if': {'column_id': c}, 'backgroundColor': _EDIT_BG} for c in ('Held', 'Open', 'TradeAs', 'MaxDay')],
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
            _hint("Held, Open, Trade as and Max/day are editable · Code = the real bonds behind a book label (instrument column of the "
                  "Bonds sheet), with what is held in each · grey = held but not in the book (no ticket) · swaps: Held is the "
                  "notional of today's standard contract, DV01 from the Swaps sheet; a swap is ticketed only outside "
                  f"a {SWAP_BAND:.0%} / {SWAP_MIN_MM:g}MM band"),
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


# ── selling a curve label ────────────────────────────────────────────────────────────────────────────────
# A buy can be quoted as the label (bid LGB10Y); an offer has to name the bond you hold.

class SellBook:
    """Hands out the bonds to sell for a label, from what is held and not pledged, largest first. One instance is
    shared by all orders of a view, so two orders for the same label never sell the same face twice."""

    def __init__(self, phys: dict, inst_codes: dict, pledged_by_code: dict, held: dict):
        self.codes = inst_codes
        self.held = held
        self.free = {}
        for inst, codes in inst_codes.items():
            for c in codes:
                self.free[c] = max(0.0, phys.get(c, 0.0) - pledged_by_code.get(c, 0.0))
            if len(codes) == 1:        # one bond only: no doubt which one, even before a snapshot by code
                c = codes[0]
                self.free[c] = max(0.0, held.get(inst, 0.0) - pledged_by_code.get(c, 0.0))

    def take(self, inst: str, qty: float) -> tuple[list, float]:
        """([(code, qty)], quantity no bond could be named for)."""
        out, left = [], qty
        for c in sorted(self.codes.get(inst, []), key=lambda c: -self.free.get(c, 0.0)):
            q = round(min(left, self.free.get(c, 0.0)), 4)
            if q >= _MIN:
                out.append((c, q))
                self.free[c] -= q
                left = round(left - q, 4)
        return out, (left if left >= _MIN else 0.0)


def _sell_book(state: dict, led=None) -> SellBook:
    cmap = files.load_code_map()
    to_inst = files.code_to_instrument(cmap)
    pledged = {}
    for b in files.load_borrows():
        if b.get('status') == 'open':
            for c in b['collateral']:
                pledged[c['code']] = pledged.get(c['code'], 0.0) + c['face']
    return SellBook(ledger.holdings(led, mapping=to_inst), files.instrument_codes(cmap), pledged,
                    ledger.cache_holdings(state))


# ── view model ───────────────────────────────────────────────────────────────────────────────────────────

def _managed(rows, pkg_rows) -> set:
    # every swap tenor counts, with target 0 when the book has none (roll-down is hedged with new swaps)
    codes = {r['Instrument'] for r in rows if abs(T._num(r.get('Target')) or 0.0) >= _MIN or T._is_swap(r['Instrument'])}
    for p in pkg_rows:
        codes |= set(p.get('_target') or {}) | set(p.get('_held') or {})
    try:
        h = T._load_history()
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
    held = ledger.cache_holdings(state)                 # per book instrument (what the tickets compare)
    cmap = files.load_code_map()
    to_inst, inst_codes = files.code_to_instrument(cmap), files.instrument_codes(cmap)
    phys = ledger.holdings(led, mapping=to_inst)        # per real code (+ amounts not yet allocated to a code)
    borrows = files.load_borrows()
    bonds = borrow.bond_table()
    ev = borrow.evaluate(borrows, phys, bonds)          # borrows and collateral are real codes
    managed = _managed(rows, pkg_rows)
    open_b = [b for b in borrows if b.get('status') == 'open']
    pledged, borrowed, borrowed_c = {}, {}, {}          # pledged / borrowed per instrument; borrowed_c per code
    for b in open_b:
        i = to_inst.get(b['code'], b['code'])
        borrowed[i] = borrowed.get(i, 0.0) + b['face']
        borrowed_c[b['code']] = borrowed_c.get(b['code'], 0.0) + b['face']
        for c in b['collateral']:
            i = to_inst.get(c['code'], c['code'])
            pledged[i] = pledged.get(i, 0.0) + c['face']
    pending_moved = state.get(_PENDING_MOVED) or {}
    alerts = []   # (level, text)
    sells = _sell_book(state, led)

    def sell_as(inst, qty):        # for package sell legs
        if files.is_code(inst):
            return [(inst, qty)]
        named, left = sells.take(inst, qty)
        return named + ([(f'{inst} [name the bond]', left)] if left else [])

    # To do: Alpha packages
    todo = []
    for p in pkg_rows:
        if not p.get('Order'):
            continue
        trade = {c: v for c, v in (p.get('_trade') or {}).items() if abs(v) >= _MIN}
        legs, level, named = [], '', {}
        for c, v in trade.items():
            if v < 0 and not files.is_code(c):
                named[c] = sell_as(c, -v)
                legs.append(' + '.join(f"{code} {-q:+g}" for code, q in named[c]))
                if any('[name the bond]' in code for code, _ in named[c]):
                    level = 'amber'
            else:
                legs.append(f"{c} {v:+g}")
        p['_named'] = named
        note = ' / '.join(legs)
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
    from .ticket_prices import _bond_marks
    marks = _bond_marks()
    short_after = {}
    for r in rows:
        code, today = r['Instrument'], T._num(r.get('Today')) or 0.0
        hold = T._num(r.get('Holding')) or 0.0
        if code not in managed or abs(today) < _MIN:     # rows are only book instruments (and held ones in it)
            continue
        k = files.swap_dv01_k_per_mm(code)
        if k is not None:              # swaps: roll-down makes small daily gaps; ticket only outside the band
            full = T._num(r.get('Trade')) or today
            tgt_dv01 = abs((T._num(r.get('Target')) or 0.0) * k)
            if abs(full) < SWAP_MIN_MM or abs(full * k) <= SWAP_BAND * tgt_dv01:
                continue
        notes, level = [], ''
        ov = str(r.get('Override') or '').strip()
        if ov and ov != code:
            notes.append(f'trade as {ov}')
        label_sell = today < 0 and not files.is_code(code) and not files.is_code(ov if ov != code else '')
        left = T._num(r.get('Left')) or 0.0
        if abs(left) >= _MIN:
            notes.append(f"capped at {T._num(r.get('MaxDay')):g}/day")
        if r.get('Age'):
            notes.append(f"working {r['Age']}bd, {r.get('Filled') or 0:.0f}% done")
        if k is not None:
            notes.append(f"DV01 gap {(T._num(r.get('Trade')) or today) * k:+.1f}k/bp")
        if today < 0 and not code.upper().endswith('.IR'):
            free = hold - pledged.get(code, 0.0)
            if pledged.get(code) and -today > max(free, 0.0) + 1e-9 and hold > 0:
                notes.append(f"only {max(free, 0.0):g} free, {pledged[code]:g} pledged")
                level = 'red'
            if hold + today < -_MIN:
                short_after[code] = -(hold + today)
        action = _bond_action(hold, T._num(r.get('Trade')) or today)
        limit = T._num(r.get('TicketPx'))
        base = {'Kind': 'bond', 'Action': action, 'Instrument': code, 'Qty': today,
                'Left': left if abs(left) >= _MIN else None, 'Limit': limit, 'LimitShown': limit, 'Done': None,
                'Moved': None, 'Skip': '', 'Level': level, 'Trade': ov if ov and ov != code else code}
        if not label_sell:
            todo.append({**base, 'Key': f'bond|{code}', 'Note': ' · '.join(notes)})
            continue
        # selling a label: one order per bond
        named, unnamed = sells.take(code, -today)
        typed = T._num((state.get(code) or {}).get('ticket_px'))
        for i, (bond, q) in enumerate(named):
            own = marks.get(bond)
            lim = typed if typed is not None else (round(own[0], 6) if own else limit)
            extra = [f'{code} sell'] + ([] if own or typed is not None else ['limit is the curve level'])
            todo.append({**base, 'Key': f'bond|{code}|{bond}', 'Instrument': bond, 'Trade': bond, 'Qty': -q,
                         'Left': base['Left'] if i == 0 else None, 'Limit': lim, 'LimitShown': lim,
                         'Note': ' · '.join(extra + notes)})
        if unnamed:
            why = ('no bond mapped in the Bonds sheet' if not inst_codes.get(code)
                   else 'not enough free face by code - enter its bonds in the Bonds sheet')
            todo.append({**base, 'Kind': 'nocode', 'Key': f'nocode|{code}', 'Action': 'NAME BOND', 'Qty': -unnamed,
                         'Left': None, 'Limit': None, 'LimitShown': None, 'Level': 'amber',
                         'Note': ' · '.join([f'cannot offer {code} without a bond: {why}'] + notes)})

    # To do: borrow before a short (now or after today's sells), return / roll an ending borrow
    for code in sorted({c for c, h in held.items() if h < -_MIN} | set(short_after)):
        if code.upper().endswith('.IR') or not files.is_code(code):   # only a real bond can be borrowed
            continue
        need = max(short_after.get(code, 0.0), -held.get(code, 0.0))
        gap = need - borrowed_c.get(code, 0.0)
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
    try:                                                # whole-book short caps (Beta + Alpha netted per bond)
        from .short_caps import short_cap_alerts, latest_balances
        alerts += short_cap_alerts({c: v for c, v in phys.items() if files.is_code(c) and not c.upper().endswith('.IR')}, latest_balances(), _MIN)
    except Exception:
        pass
    rs = files.read_status()
    if rs['stale']:
        alerts.insert(0, ('amber', f"{', '.join(rs['stale'])} changed since the last read - press Read files."))

    # Inventory
    last = _last_changes(led)
    by_code = {r['Instrument']: r for r in rows}
    inv = []

    def code_cell(inst):
        if files.is_code(inst):
            return inst
        codes = inst_codes.get(inst)
        if not codes:
            return 'no code yet - add it in bond_codes.xlsx'
        parts = [f"{c} {phys[c]:g}" if abs(phys.get(c, 0.0)) >= _MIN else c for c in codes]
        if abs(phys.get(inst, 0.0)) >= _MIN:
            parts.append(f"not yet by code {phys[inst]:g}")
        return ' · '.join(parts)

    def maturity(inst):
        ms = [bonds['maturity'].get(c) for c in ([inst] if files.is_code(inst) else inst_codes.get(inst, []))
              if c in bonds.index]
        ms = [m for m in ms if m is not None and not pd.isna(m)]
        return f'{min(ms):%Y-%m-%d}' if ms else ''

    def open_and_pnl(inst, h, k, close):
        """(open yield %, P&L MM = notional x duration x (open - close)). A label with bonds carrying their own
        open yield is summed bond by bond, at each bond's close where known."""
        parts = [(c, phys.get(c, 0.0), T._num((state.get(c) or {}).get('open_px'))) for c in inst_codes.get(inst, [])]
        parts = [(c, q, o) for c, q, o in parts if o is not None and abs(q) >= _MIN]
        if parts:
            total, pnl = sum(q for _, q, _ in parts), 0.0
            for c, q, o in parts:
                y, dur = marks[c] if c in marks else (close, k * 10 if k else None)
                if y is not None and dur is not None:
                    pnl += q * dur * (o - y) / 100.0
            return (round(sum(q * o for _, q, o in parts) / total, 4) if abs(total) >= _MIN else None), round(pnl, 4)
        o = T._num((state.get(inst) or {}).get('open_px'))
        dur = marks[inst][1] if inst in marks else (k * 10 if k else None)
        if o is None or close is None or dur is None or abs(h) < _MIN:
            return o, None
        return o, round(h * dur * (o - close) / 100.0, 4)

    insts = (set(by_code) | set(pledged) | set(borrowed) | set(inst_codes)
             | {to_inst.get(c, c) for c, v in held.items() if abs(v) >= _MIN})
    for code in sorted(insts, key=str.upper):
        r = by_code.get(code, {})
        h = held.get(code, 0.0)
        if code not in by_code and abs(h) < _MIN and not pledged.get(code) and not borrowed.get(code):
            continue                                    # a mapped label with nothing held and no target
        is_m = code in managed and code in by_code       # held but outside the book: no target, no ticket
        tgt = T._num(r.get('Target')) if is_m else None
        k = files.swap_dv01_k_per_mm(code)
        if k is None and T._num(r.get('_dur')):
            k = T._num(r.get('_dur')) * 0.1
        close = T._num(r.get('Close'))
        if close is None and code in marks:
            close = marks[code][0]
        open_y, pnl = open_and_pnl(code, h, k, close)
        inv.append({'Open': open_y, 'OpenShown': open_y, 'Pnl': pnl, 'Instrument': code, 'Code': code_cell(code), 'Held': round(h, 4), 'Target': tgt,
                    'Gap': round(tgt - h, 4) if tgt is not None and abs(tgt - h) >= _MIN else None,
                    'DV01': round(h * k, 2) if k else None,
                    'GapDV01': round((tgt - h) * k, 2) if k and tgt is not None and abs(tgt - h) >= _MIN else None,
                    'Pledged': pledged.get(code), 'Borrowed': borrowed.get(code),
                    'Free': round(h - pledged.get(code, 0.0), 4) if pledged.get(code) else None,
                    'Matures': maturity(code),
                    'Close': close,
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

    # Ticket text: packages, bond orders (a label sell names its bonds), borrow actions
    text_sells = _sell_book(state, led)        # same allocation order as above, for the package lines

    def text_sell_as(inst, qty):
        if files.is_code(inst):
            return [(inst, qty)]
        named, left_ = text_sells.take(inst, qty)
        return named + ([(f'{inst} [name the bond]', left_)] if left_ else [])
    lines = T._package_lines(pkg_rows, text_sell_as)
    bond_lines = []
    for t in todo:
        if t['Kind'] == 'bond':
            px = f"{t['Limit']:.4f}" if t['Limit'] is not None else 'N/A'
            bond_lines.append(f"{T._verb(t['Trade'], t['Qty'])} {t['Trade']} {abs(t['Qty']):g}MM @ {px}")
        elif t['Kind'] == 'nocode':
            bond_lines.append(f"# NOT SENT: offer {t['Instrument']} {abs(t['Qty']):g}MM needs a bond code")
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
    total_pnl = sum(r['Pnl'] for r in inv if r['Pnl'] is not None)
    cards = {'todo': f"{len(todo)} orders" + (f" · {todo_red} red" if todo_red else ''),
             'inventory': f"{len(inv)} instruments" + (f" · P&L {total_pnl:+,.1f}MM" if any(r['Pnl'] is not None for r in inv) else ''),
             'borrows': f"{len(bor)} open" + (f" · {due} ending soon" if due else ''),
             'activity': f"{len(act)} change(s) in 5 days"}
    return {'cards': cards, 'todo': todo, 'inv': inv, 'bor': bor, 'act': act, 'alerts': alerts, 'text': text,
            'subtitle': subtitle, 'exec_rows': exec_rows, 'exec_txt': exec_txt, 'read_msgs': read_msgs or []}


# ── edits ────────────────────────────────────────────────────────────────────────────────────────────────

def _record_fills(before: dict, after: dict, sells: SellBook, source: str) -> None:
    """record_diff, except that a fall in a label's holding is booked on the bonds it was offered as."""
    events = []
    for inst in sorted(set(before) | set(after)):
        delta = round(after.get(inst, 0.0) - before.get(inst, 0.0), 4)
        if abs(delta) < 1e-9:
            continue
        left = delta
        if delta < 0 and not files.is_code(inst):
            named, _ = sells.take(inst, -delta)
            for bond, q in named:
                events.append({'source': source, 'kind': 'delta', 'code': bond, 'qty': -q, 'note': inst})
                left = round(left + q, 4)
        if abs(left) >= 1e-9:
            events.append({'source': source, 'kind': 'delta', 'code': inst, 'qty': left})
    ledger.append(events)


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
    # package legs sold from a label are booked on the bonds they were offered as
    _record_fills(before, ledger.cache_holdings(state), _sell_book({k: {'holding': v} for k, v in before.items()}),
                  'package_fill')
    before = ledger.cache_holdings(state)
    by_bond = []
    for d in data:
        kind, _, key = str(d.get('Key') or '').partition('|')
        code, _, bond = key.partition('|')
        r = by_code.get(code) if kind == 'bond' else None
        if r is None:
            continue
        entry = state.setdefault(code, {})
        done = T._num(d.get('Done'))
        if done:
            step = math.copysign(abs(done), T._num(d.get('Qty')) or T._num(r.get('Trade')) or 1.0)
            entry['holding'] = round((T._num(entry.get('holding')) or 0.0) + step, 4)
            if bond:                                   # a named sell: the bond's quantity falls
                by_bond.append({'source': 'ticket_fill', 'kind': 'delta', 'code': bond, 'qty': step,
                                'note': f'Done in To do ({code})'})
                before[code] = round(before.get(code, 0.0) + step, 4)
            changed = True
        lim, shown = T._num(d.get('Limit')), T._num(d.get('LimitShown'))
        if (lim is None) != (shown is None) or (lim is not None and abs(lim - shown) > 1e-9):
            close = T._num(r.get('Close'))
            entry['ticket_px'] = lim if lim is not None and (close is None or abs(lim - close) > 1e-9) else None
            changed = True
    ledger.append(by_bond)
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
            return (T._num(e.get('holding')) or 0.0, e.get('override') or None, T._num(e.get('max_day')),
                    T._num(e.get('open_px')))
        old = key(entry)
        held = T._num(d.get('Held'))
        if held is not None and abs(held - old[0]) > 1e-9:
            entry['holding'] = held
        ov = str(d.get('TradeAs') or '').strip()
        entry['override'] = ov if ov and ov != code else None
        entry['max_day'] = T._num(d.get('MaxDay'))
        typed_open = T._num(d.get('Open')) != T._num(d.get('OpenShown'))
        if typed_open:
            entry['open_px'] = T._num(d.get('Open'))
            for bond in files.instrument_codes().get(code, []):     # a typed label open replaces its bonds' opens
                if bond in state:
                    state[bond] = {**state[bond], 'open_px': None}
        if key(entry) != old or typed_open:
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
        # Reconcile external inventory/trade files before every panel rebuild.
        # This makes the panel track the latest snapshot plus all subsequent
        # confirmations, without relying on a user to press Read files.
        res, state = files.import_files(T._load_state())
        T._save_state(state)
        T._save_history(T._build_all()[0])
        msgs: list = []
        if trig == 'tickets-read-btn':
            msgs = [('', f"Read: {res.new_trades} new trade(s), {res.skipped_trades} already booked, "
                         f"{res.new_snapshot_lines} bond line(s), {res.swap_lines} swap DV01 line(s), {res.borrows} borrow(s), "
                         f"{res.codes} bond(s) mapped to labels, {res.futures} futures line(s).")]
            msgs += [('amber', w) for w in res.warnings[:40]]
        elif trig == 'tickets-template-btn':
            labels = sorted({r['Instrument'] for r in T._build_all()[0]
                             if r['Instrument'] != T._TOTAL and not files.is_code(r['Instrument'])}
                            | {c for c in T._load_state() if not c.startswith('__') and not files.is_code(c)})
            st = T._load_state()
            names = ({r['Instrument'] for r in T._build_all()[0] if r['Instrument'] != T._TOTAL}
                     | {c for c, v in ledger.cache_holdings(st).items() if abs(v) >= _MIN})
            if files.make_template(labels=labels, bonds=sorted(c for c in names if files.is_code(c) and not c.endswith('.IR')),
                                   swaps=sorted(c for c in names if T._is_swap(c))):
                msgs = [('', f"Created {files.WORKBOOK} (Bonds sheet lists {len(labels)} curve label(s) to give codes).")]
            else:
                added = files.add_missing_sheets(labels=labels)
                msgs = [('', f"Added sheet(s) {', '.join(added)} to {files.WORKBOOK.name} (backup: inventory.xlsx.bak)."
                         if added else f"{files.WORKBOOK} already exists and has every sheet; left untouched.")]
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
