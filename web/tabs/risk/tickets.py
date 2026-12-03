# -*- coding: utf-8 -*-
"""Summary > Tickets subtab.

One row per instrument of the executable (short-substitution) combined book:
the user types the current holding (MM) and, optionally, an open price; the
table shows the signed target, the trade needed to reach it, the latest close
and the P&L since the open. "Generate Tickets" turns holding -> target into
broker lines such as ``bid 2600006.IB 200MM @ 1.8300``.

Yield-quoted instruments only (cash bonds, FR007 swaps, curve labels): P&L is
holding x duration x (open yield - close yield), so a long gains when yield falls.

Execution model: the order is always To Trade = Target - Holding, recomputed from what is actually held, so an
unfilled remainder carries over by itself. The limit is a WORST price: a buy limit is a yield no lower than the
close (price no higher), a sell limit a yield no higher than the close. Max/day (MM, typed by judgement) caps
today's size for thin bonds; the rest shows as Left. Age / Filled % show how long and how far a trade has run.

Alpha packages (Phase 2c, user 2026-12-03): each Alpha spread trade is also listed as one package with all its
legs. Its ticket is sent as a package on T+1 at market, worked less-liquid leg first with the liquid leg hedged
on fill, and only while the spread has not crossed the do-not-cross level (signal back to half the entry z).
Exits are risk-reducing and go at market with no level. Typing the leg-1 MM done in "Held" adds every leg's
share to the bond holdings, so the bond table's To Trade shows only the Beta / netting remainder.
"""

from __future__ import annotations

from typing import Optional

import functools
import json
import math
import re

import dash
from dash import dash_table
from dash.dash_table.Format import Format, Scheme, Sign
from dash.dependencies import Input, Output, State
import numpy as np
import pandas as pd

from settings.paths import DIR_INPUT
from web.tabs.beta.data import THEME

_STATE_FILE = DIR_INPUT / 'ticket_book.json'   # {code: {holding, open_px, ticket_px, override}}
_HISTORY_FILE = DIR_INPUT / 'ticket_holdings_history.pkl'   # one snapshot per day, latest edit wins
_TOTAL = 'TOTAL'
_MIN_TRADE_MM = 0.05
_TOL_BP = 0.0   # slippage tolerance on the limit (bp of yield); 0 = no worse than the close
_FILL_LOG = DIR_INPUT / 'alpha_fill_log.csv'   # one row per package fill / missed entry (Phase 2c, J8)
_PKG_KEY = '__alpha_packages__'   # state entry: {package key: {'legs': {code: signed MM held}}}


def _fmt(precision: int, signed: bool = False) -> Format:
    f = Format(precision=precision, scheme=Scheme.fixed).group(True)
    return f.sign(Sign.positive) if signed else f


_COLUMNS = [
    {'name': 'Instrument', 'id': 'Instrument'},
    # Executable instrument the user actually trades, e.g. a more liquid bond; defaults to Instrument.
    {'name': 'Override', 'id': 'Override', 'type': 'text', 'editable': True},
    {'name': 'Holding (MM)', 'id': 'Holding', 'type': 'numeric', 'editable': True, 'format': _fmt(1, True)},
    {'name': 'Target (MM)', 'id': 'Target', 'type': 'numeric', 'format': _fmt(1, True)},
    {'name': 'To Trade (MM)', 'id': 'Trade', 'type': 'numeric', 'format': _fmt(1, True)},
    # Liquidity cap per day, typed by judgement; blank = no cap.
    {'name': 'Max/day (MM)', 'id': 'MaxDay', 'type': 'numeric', 'editable': True, 'format': _fmt(1)},
    {'name': 'Today (MM)', 'id': 'Today', 'type': 'numeric', 'format': _fmt(1, True)},
    {'name': 'Left (MM)', 'id': 'Left', 'type': 'numeric', 'format': _fmt(1, True)},
    {'name': 'Side', 'id': 'Side', 'type': 'text'},
    {'name': 'Limit, worst (%)', 'id': 'TicketPx', 'type': 'numeric', 'editable': True, 'format': _fmt(4)},
    {'name': 'Age (bd)', 'id': 'Age', 'type': 'numeric', 'format': _fmt(0)},
    {'name': 'Filled (%)', 'id': 'Filled', 'type': 'numeric', 'format': _fmt(0)},
    {'name': 'Open Px (%)', 'id': 'OpenPx', 'type': 'numeric', 'editable': True, 'format': _fmt(4)},
    {'name': 'Close Px (%)', 'id': 'Close', 'type': 'numeric', 'format': _fmt(4)},
    {'name': 'PnL (MM)', 'id': 'Pnl', 'type': 'numeric', 'format': _fmt(4, True)},
]


def build_tickets_table() -> dash_table.DataTable:
    """The (initially empty) table; filled by update_tickets."""
    return dash_table.DataTable(
        id='tickets-table', data=[], columns=_COLUMNS,
        style_cell={'textAlign': 'right', 'padding': '6px 10px', 'fontSize': '12px',
                    'backgroundColor': THEME['table_row_odd'], 'color': THEME['text_main'], 'border': 'none'},
        style_cell_conditional=[{'if': {'column_id': 'Instrument'}, 'textAlign': 'left', 'fontWeight': '600'},
                                {'if': {'column_id': 'Override'}, 'textAlign': 'left'}],
        style_header={'backgroundColor': THEME['table_header'], 'color': THEME['text_main'],
                      'fontWeight': 'bold', 'border': 'none'},
        style_data_conditional=[
            {'if': {'row_index': 'odd'}, 'backgroundColor': THEME['bg_card']},
            *[{'if': {'column_id': c}, 'backgroundColor': 'rgba(99,179,237,0.08)'}
              for c in ('Override', 'Holding', 'MaxDay', 'OpenPx', 'TicketPx')],
            *[c for col in ('Trade', 'Today') for c in (
                {'if': {'filter_query': f'{{{col}}} > 0', 'column_id': col}, 'color': THEME['success'], 'fontWeight': 'bold'},
                {'if': {'filter_query': f'{{{col}}} < 0', 'column_id': col}, 'color': THEME['danger'], 'fontWeight': 'bold'})],
            {'if': {'filter_query': '{Pnl} > 0', 'column_id': 'Pnl'}, 'color': THEME['success']},
            {'if': {'filter_query': '{Pnl} < 0', 'column_id': 'Pnl'}, 'color': THEME['danger']},
            {'if': {'filter_query': f'{{Instrument}} = "{_TOTAL}"'}, 'backgroundColor': THEME['table_header'],
             'fontWeight': 'bold', 'borderTop': f"1px solid {THEME['accent']}"},
        ],
        style_table={'overflowX': 'auto'},
        page_size=100,
    )


def _load_state() -> dict:
    try:
        return json.loads(_STATE_FILE.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _save_state(state: dict) -> None:
    _STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    _STATE_FILE.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding='utf-8')


def _save_history(rows: list[dict]) -> None:
    """Replace today's holdings snapshot in the history pickle (long format, one row per held instrument)."""
    today = pd.Timestamp.today().normalize()
    snap = pd.DataFrame([{
        'date': today, 'instrument': r['Instrument'], 'holding_mm': _num(r.get('Holding')) or 0.0,
        'target_mm': _num(r.get('Target')), 'open_px': _num(r.get('OpenPx')), 'close_px': _num(r.get('Close')),
    } for r in rows if r.get('Instrument') != _TOTAL
        and (_num(r.get('Holding')) is not None or abs(_num(r.get('Target')) or 0.0) >= _MIN_TRADE_MM)])
    try:
        hist = pd.read_pickle(_HISTORY_FILE)
        hist = hist[hist['date'] != today]
    except Exception:
        hist = pd.DataFrame()
    hist = pd.concat([hist, snap], ignore_index=True)
    _HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    hist.to_pickle(_HISTORY_FILE)


def _num(v):
    try:
        f = float(v)
        return f if pd.notna(f) else None
    except (TypeError, ValueError):
        return None


def _verb(code: str, trade: float) -> str:
    """Broker verb for a signed trade: swaps receive/pay fixed, everything else bid/offer."""
    if str(code).upper().endswith('.IR'):
        return 'receive' if trade > 0 else 'pay'        # swap: buy = receive fixed
    return 'bid' if trade > 0 else 'offer'


def _run_stats(code: str, hold: float, tgt: float, hist: pd.DataFrame) -> tuple:
    """(age in business days, filled %) of the trade now open on ``code``; (None, None) when nothing to trade.

    The open run is the unbroken stretch of snapshots (plus today's live state) with |target - holding| above
    the minimum. Age counts business days since the run's first snapshot. Filled is the move in holding since
    the run began, as a share of the distance the run had to cover: (hold - base) / (target - base), where base
    is the holding at the last snapshot before the run (the earliest known holding when the run is the whole history).
    """
    if abs(tgt - hold) < _MIN_TRADE_MM:
        return None, None
    today = pd.Timestamp.today().normalize()
    h = hist[(hist['instrument'] == code) & (hist['date'] < today)].sort_values('date') if len(hist) else hist
    pts = [(r.date, r.holding_mm, r.target_mm) for r in h.itertuples()]
    start = len(pts)
    while start > 0 and abs((pts[start - 1][2] or 0.0) - pts[start - 1][1]) >= _MIN_TRADE_MM:
        start -= 1
    if start < len(pts):
        first_date = pts[start][0]
        base = pts[start - 1][1] if start > 0 else pts[start][1]
    else:
        first_date, base = today, hold
    age = int(np.busday_count(first_date.date(), today.date()))
    span = tgt - base
    filled = max(0.0, min(100.0, 100.0 * (hold - base) / span)) if abs(span) >= _MIN_TRADE_MM else None
    return age, filled


def _derive(rows: list[dict]) -> list[dict]:
    """Fill Trade / Today / Left / Side / Limit / Age / Filled / Pnl and append the TOTAL row."""
    try:
        hist = pd.read_pickle(_HISTORY_FILE)
    except Exception:
        hist = pd.DataFrame()
    out, total = [], 0.0
    for r in rows:
        if r.get('Instrument') == _TOTAL:
            continue
        hold, tgt = _num(r.get('Holding')), _num(r.get('Target')) or 0.0
        op, close, dur = _num(r.get('OpenPx')), _num(r.get('Close')), _num(r.get('_dur'))
        # Alpha package legs still to trade are sent as packages, not as bond lines (_PKG_KEY).
        r['Trade'] = round(tgt - (hold or 0.0) - (_num(r.get('_pkg_pending')) or 0.0), 4)
        cap = _num(r.get('MaxDay'))
        trade = r['Trade']
        live = abs(trade) >= _MIN_TRADE_MM
        r['Today'] = round(math.copysign(min(abs(trade), cap), trade), 4) if live and cap and cap > 0 else trade
        r['Left'] = round(trade - r['Today'], 4)
        r['Side'] = _verb(r['Instrument'], trade).upper() if live else ''
        r['Age'], r['Filled'] = _run_stats(r['Instrument'], hold or 0.0, tgt, hist)
        r['Pnl'] = (round(hold * dur * (op - close) / 100.0, 4)
                    if None not in (hold, dur, op, close) else None)
        if r['Pnl'] is not None:
            total += r['Pnl']
        if _num(r.get('TicketPx')) is None and close is not None:
            # worst acceptable yield: a buyer accepts a lower yield, a seller a higher one, by _TOL_BP
            r['TicketPx'] = round(close - math.copysign(_TOL_BP / 100.0, trade), 6) if live else close
        elif _num(r.get('TicketPx')) is None:
            r['TicketPx'] = close
        r['Override'] = str(r.get('Override') or '').strip() or r['Instrument']   # blank -> back to default
        out.append(r)
    out.append({'Instrument': _TOTAL, 'Pnl': round(total, 4)})
    return out


def _tradable_codes(net_pos: dict, otr_cgb: dict) -> dict:
    """Re-key the Beta book's CGB-nY curve labels to the on-the-run bond for that tenor
    (the sticky most-liquid pick Beta Portfolio uses), merging with any Alpha position
    in the same bond. Labels with no bond (LGB3Y, ...) are left as they are."""
    out: dict = {}
    for code, e in net_pos.items():
        m = re.fullmatch(r'CGB-(\d+Y)', str(code), re.IGNORECASE)
        bond = otr_cgb.get(m.group(1).upper()) if m else None
        t = out.setdefault(bond if bond and bond != '—' else code,
                           {'Beta': 0.0, 'Alpha': 0.0, 'BetaDV01': 0.0, 'AlphaDV01': 0.0})
        for k in t:
            t[k] += e.get(k, 0.0)
    return out


def _build_rows() -> list[dict]:
    return _build_all()[0]


def _build_all() -> tuple[list[dict], list[dict]]:
    """(bond rows, Alpha package rows) from one positions build."""
    from .dashboard import build_risk_positions
    from .short_substitution import build_short_substitutions, executable_positions
    from .ticket_prices import latest_marks

    pos = build_risk_positions()
    net_pos = _tradable_codes(pos['net_pos'], pos['otr_cgb'])
    subs = build_short_substitutions(net_pos, pos['otr_cgb'])
    exe = executable_positions(net_pos, subs)
    state = _load_state()
    # Held instruments stay listed even once their target is 0, so they can be closed out.
    codes = [c for c, e in exe.items() if abs(e['net']) > 1e-6 or abs(e['strat']) > 1e-6
             or _num(state.get(c, {}).get('holding'))]
    marks = latest_marks({c: (abs(exe[c]['dv01']) / abs(exe[c]['net']) if c in exe and abs(exe[c]['net']) > 1e-6
                              else None) for c in codes})
    rows = []
    for c in sorted(codes, key=str.upper):
        st = state.get(c, {})
        rows.append({
            'Instrument': c,
            'Override': st.get('override') or c,
            'Holding': _num(st.get('holding')),
            'Target': round(exe[c]['net'], 4) if c in exe else 0.0,
            'MaxDay': _num(st.get('max_day')),
            'OpenPx': _num(st.get('open_px')),
            'Close': marks[c]['close'],
            'TicketPx': _num(st.get('ticket_px')),
            '_dur': marks[c]['dur'],
        })
    pkg_rows = _package_rows(pos, state, subs)
    pending = _package_pending(pkg_rows)
    for r in rows:
        r['_pkg_pending'] = round(pending.get(r['Instrument'], 0.0), 4)
    return _derive(rows), pkg_rows


def _public(pkg_rows: list[dict]) -> list[dict]:
    """Package rows without the private (underscore) fields, for the table."""
    return [{k: v for k, v in p.items() if not k.startswith('_')} | {'_key': p['_key']} for p in pkg_rows]


# ── Alpha packages ──────────────────────────────────────────────────────────────────────────────────

_PKG_COLUMNS = [
    {'name': 'Package', 'id': 'Package'},
    {'name': 'Side', 'id': 'Side', 'type': 'text'},
    {'name': 'Legs (target MM)', 'id': 'LegsText', 'type': 'text'},
    {'name': 'Target leg 1 (MM)', 'id': 'Target1', 'type': 'numeric', 'format': _fmt(1, True)},
    {'name': 'Held leg 1 (MM)', 'id': 'Held1', 'type': 'numeric', 'editable': True, 'format': _fmt(1, True)},
    {'name': 'To Trade leg 1 (MM)', 'id': 'Trade1', 'type': 'numeric', 'format': _fmt(1, True)},
    {'name': 'Order', 'id': 'Order', 'type': 'text'},
    {'name': 'Signal close (bp)', 'id': 'Last', 'type': 'numeric', 'format': _fmt(2)},
    {'name': 'Do not cross (bp)', 'id': 'NoCross', 'type': 'numeric', 'format': _fmt(2)},
    {'name': 'Room (bp)', 'id': 'Room', 'type': 'numeric', 'format': _fmt(2)},
    # Fill log (J8): how far the spread had moved toward the mean since the signal close when you filled
    # (positive = worse than the close), typed with the Held change; or mark an entry you skipped.
    {'name': 'Moved at fill (bp)', 'id': 'Moved', 'type': 'numeric', 'editable': True, 'format': _fmt(2)},
    {'name': 'Status', 'id': 'Status', 'presentation': 'dropdown', 'editable': True},
]


def build_packages_table() -> dash_table.DataTable:
    return dash_table.DataTable(
        id='tickets-packages-table', data=[], columns=_PKG_COLUMNS,
        style_cell={'textAlign': 'right', 'padding': '6px 10px', 'fontSize': '12px',
                    'backgroundColor': THEME['table_row_odd'], 'color': THEME['text_main'], 'border': 'none'},
        style_cell_conditional=[{'if': {'column_id': c}, 'textAlign': 'left'}
                                for c in ('Package', 'Side', 'LegsText', 'Order')]
        + [{'if': {'column_id': 'Package'}, 'fontWeight': '600'}],
        style_header={'backgroundColor': THEME['table_header'], 'color': THEME['text_main'],
                      'fontWeight': 'bold', 'border': 'none'},
        style_data_conditional=[
            {'if': {'row_index': 'odd'}, 'backgroundColor': THEME['bg_card']},
            {'if': {'column_id': 'Held1'}, 'backgroundColor': 'rgba(99,179,237,0.08)'},
            {'if': {'filter_query': '{Trade1} > 0', 'column_id': 'Trade1'}, 'color': THEME['success'], 'fontWeight': 'bold'},
            {'if': {'filter_query': '{Trade1} < 0', 'column_id': 'Trade1'}, 'color': THEME['danger'], 'fontWeight': 'bold'},
            {'if': {'filter_query': '{Room} <= 0', 'column_id': 'Room'}, 'color': THEME['danger'], 'fontWeight': 'bold'},
        ],
        dropdown={'Status': {'options': [{'label': '', 'value': ''},
                                         {'label': 'missed (skipped)', 'value': 'missed'}]}},
        style_table={'overflowX': 'auto'},
        page_size=100,
    )


def build_exec_report_table() -> dash_table.DataTable:
    cols = ['Month', 'Entries filled', 'Missed', 'Fill rate (%)', 'Avg moved at fill (bp)',
            'Avg backtest T+1 move (bp)', 'Avg shortfall vs backtest (bp)', 'Exits']
    return dash_table.DataTable(
        id='tickets-exec-table', data=[], columns=[{'name': c, 'id': c} for c in cols],
        style_cell={'textAlign': 'right', 'padding': '6px 10px', 'fontSize': '12px',
                    'backgroundColor': THEME['table_row_odd'], 'color': THEME['text_main'], 'border': 'none'},
        style_cell_conditional=[{'if': {'column_id': 'Month'}, 'textAlign': 'left', 'fontWeight': '600'}],
        style_header={'backgroundColor': THEME['table_header'], 'color': THEME['text_main'],
                      'fontWeight': 'bold', 'border': 'none'},
        style_table={'overflowX': 'auto'}, page_size=24,
    )


@functools.lru_cache(maxsize=1)
def _issuer_codes() -> tuple[frozenset, frozenset]:
    """(CGB codes, CDB codes) from the instrument-info files; empty sets if unavailable."""
    from curves.utils.file import loadPKL
    out = []
    for f in ('TBond', 'CBond'):
        try:
            out.append(frozenset(str(c) for c in loadPKL(str(DIR_INPUT / f'{f}-InstrumentInfo.pkl')).index))
        except Exception:
            out.append(frozenset())
    return out[0], out[1]


def _leg_liquidity_rank(code: str) -> tuple[int, str]:
    """Higher = more liquid = the hedge leg. Credit/label legs 0, CDB 1, CGB 2, swaps 3."""
    cgb, cdb = _issuer_codes()
    c = str(code)
    if c.upper().endswith('.IR'):
        return 3, 'IRS'
    if c in cgb:
        return 2, 'CGB'
    if c in cdb:
        return 1, 'CDB'
    return 0, 'credit'


def _order_text(legs: dict, exiting: bool) -> str:
    """Leg sequencing for one package trade (legs = {code: signed MM to trade})."""
    if exiting:
        return 'Exit: at market, all legs together (risk-reducing)'
    ranks = {c: _leg_liquidity_rank(c) for c in legs}
    hi = max(r[0] for r in ranks.values())
    lo = min(r[0] for r in ranks.values())
    if hi == lo:
        return 'Send as one package (legs equally liquid)'
    work = ', '.join(f'{c} ({ranks[c][1]})' for c in legs if ranks[c][0] < hi)
    hedge = ', '.join(f'{c} ({ranks[c][1]})' for c in legs if ranks[c][0] == hi)
    return f'Work {work} first; hedge {hedge} at market on each fill'


def _substitute_package_shorts(rows: dict, subs: list) -> None:
    """Move package short legs in bonds the book can't short net onto the same substitutes the bond table uses
    (user 2026-12-03). Only the net-short residual is moved, shared pro rata across the packages short that bond;
    the rest stays as a sale of the bond itself (it nets against longs held elsewhere)."""
    for r in subs or []:
        x, net_short = r.get('code'), float(r.get('net_mm') or 0.0)
        if not r.get('substitutes') or net_short >= 0:
            continue
        shorts = {k: p['target'][x] for k, p in rows.items() if p['target'].get(x, 0.0) < 0}
        total = -sum(shorts.values())
        if total <= 0:
            continue
        phi = min(1.0, -net_short / total)
        for k, v in shorts.items():
            moved = v * phi                               # negative MM taken off the bond
            tgt = rows[k]['target']
            tgt[x] = round(v - moved, 4)
            for sub in r['substitutes']:
                add = float(sub['notional_mm']) * (moved / net_short)
                tgt[sub['code']] = round(tgt.get(sub['code'], 0.0) + round(add / 10.0) * 10.0, 4)
            if abs(tgt[x]) < _MIN_TRADE_MM:
                tgt.pop(x)


def _package_rows(pos: dict, state: dict, subs: list | None = None) -> list[dict]:
    """One row per Alpha package: target legs from the latest Alpha snapshot, held legs from state."""
    from web.tabs.alpha.callbacks.backtest_state import mr_exit_levels_bp
    held_all = (state.get(_PKG_KEY) or {})
    rows: dict = {}
    for a in pos.get('alpha_rows', []):
        key = f"{a.get('SpreadType', '')}|{a.get('Name', '')}"
        rows[key] = {'key': key, 'name': a.get('Name', ''), 'stype': a.get('SpreadType', ''),
                     'dir': str(a.get('Direction', '')).upper(), 'target': {c: float(v) for c, v in a.get('LegMM', [])}}
    _substitute_package_shorts(rows, subs)
    for key, h in held_all.items():          # held packages that left the book: target 0 (exit)
        if key not in rows and any(abs(v) > 1e-9 for v in (h.get('legs') or {}).values()):
            stype, _, name = key.partition('|')
            rows[key] = {'key': key, 'name': name, 'stype': stype, 'dir': 'EXIT',
                         'target': {c: 0.0 for c in h['legs']}}
    out = []
    for key in sorted(rows, key=str.upper):
        r = rows[key]
        held = {c: float(v) for c, v in ((held_all.get(key) or {}).get('legs') or {}).items()}
        codes = list(r['target']) + [c for c in held if c not in r['target']]
        target = {c: r['target'].get(c, 0.0) for c in codes}
        trade = {c: round(target[c] - held.get(c, 0.0), 4) for c in codes}
        lead = codes[0] if codes else None
        exiting = bool(lead) and abs(target[lead]) < abs(held.get(lead, 0.0)) - _MIN_TRADE_MM
        live = bool(lead) and abs(trade[lead]) >= _MIN_TRADE_MM
        lv, sig_date = None, None
        if live and r['dir'] in ('BUY', 'SELL'):
            try:
                from web.tabs.alpha.data.loaders import load_spread_timeseries
                _ts = load_spread_timeseries(r['stype'])
                if _ts is not None and r['name'] in _ts.columns:
                    sig_date = str(pd.Timestamp(_ts[r['name']].dropna().index[-1]).date())
            except Exception:
                sig_date = None
        if live and not exiting and r['dir'] in ('BUY', 'SELL'):
            try:
                lv = mr_exit_levels_bp(r['stype'], r['name'], r['dir'])
            except Exception:
                lv = None
        last = lv.get('last') if lv else None
        nc = lv.get('no_cross') if lv else None
        # Room = how far the spread can still move toward the mean before the entry is skipped.
        room = (None if last is None or nc is None else round(abs(last - nc), 2))
        out.append({
            'Package': r['name'], 'Side': r['dir'] if r['dir'] != 'EXIT' else 'EXIT',
            'LegsText': ' / '.join(f"{c} {target[c]:+,.0f}" for c in codes),
            'Target1': round(target[lead], 4) if lead else None,
            'Held1': round(held.get(lead, 0.0), 4) if lead else None,
            'Trade1': round(trade[lead], 4) if lead else None,
            'Order': _order_text({c: trade[c] for c in codes if abs(trade[c]) >= _MIN_TRADE_MM}, exiting) if live else '',
            'Last': last, 'NoCross': nc, 'Room': room, 'Moved': None, 'Status': '',
            '_signal_date': sig_date,
            # +1 when the mean-ward move raises the spread (display bp), -1 when it lowers it
            '_toward': (None if last is None or nc is None or abs(nc - last) < 1e-9 else (1 if nc > last else -1)),
            '_key': key, '_target': target, '_held': held, '_trade': trade, '_exiting': exiting,
        })
    return out


def _entry_pending(stype: str, name: str) -> bool:
    """True when the backtest's trade on this name is ENTRY PENDING (signal on the last close, not yet traded)."""
    if stype not in ('TenorSpread', 'SwapSpread'):
        return False
    try:
        from web.tabs.alpha.callbacks.backtest_state import run_instrument_backtest
        res = run_instrument_backtest(stype, name)
        ot = (res or {}).get('open_trade') or {}
        return str(ot.get('status', '')).upper() == 'ENTRY PENDING'
    except Exception:
        return False


def _seed_packages(state: dict, pkg_rows: list[dict]) -> bool:
    """One-time (user 2026-12-03): mark every package in the current Alpha book as already held at its target and
    add its legs to the bond holdings (the holdings typed before packages existed did not include the Alpha legs).
    Packages whose backtest entry is still pending (today's signal) are left unheld, so they show as tickets.
    Correct a package you don't hold by lowering its Held."""
    if _PKG_KEY in state:
        return False
    seeded = {}
    for p in pkg_rows:
        if p.get('Side') not in ('BUY', 'SELL') or not p.get('_target'):
            continue
        stype, _, name = p['_key'].partition('|')
        if _entry_pending(stype, name):
            continue
        seeded[p['_key']] = {'legs': dict(p['_target'])}
        for c, v in p['_target'].items():
            entry = state.setdefault(c, {})
            entry['holding'] = round((_num(entry.get('holding')) or 0.0) + v, 4)
    state[_PKG_KEY] = seeded
    return True


_LOG_COLS = ['logged', 'signal_date', 'package', 'spread_type', 'side', 'kind', 'leg1_mm',
             'signal_close_bp', 'no_cross_bp', 'room_bp', 'toward', 'moved_bp']


def _log_event(pkg_row: dict, kind: str, leg1_mm: float, moved) -> None:
    """Append one fill / missed record to the fill log."""
    stype, _, name = pkg_row['_key'].partition('|')
    rec = {'logged': pd.Timestamp.today().normalize().date().isoformat(),
           'signal_date': pkg_row.get('_signal_date'), 'package': name, 'spread_type': stype,
           'side': pkg_row.get('Side'), 'kind': kind, 'leg1_mm': round(float(leg1_mm), 4),
           'signal_close_bp': pkg_row.get('Last'), 'no_cross_bp': pkg_row.get('NoCross'),
           'room_bp': pkg_row.get('Room'), 'toward': pkg_row.get('_toward'), 'moved_bp': moved}
    try:
        log = pd.read_csv(_FILL_LOG)
    except Exception:
        log = pd.DataFrame(columns=_LOG_COLS)
    if kind == 'missed':          # one missed record per package and signal date
        dup = (log.get('package') == name) & (log.get('kind') == 'missed') & (log.get('signal_date') == rec['signal_date'])
        if bool(getattr(dup, 'any', lambda: False)()):
            return
    log = pd.concat([log, pd.DataFrame([rec])], ignore_index=True)
    _FILL_LOG.parent.mkdir(parents=True, exist_ok=True)
    log.to_csv(_FILL_LOG, index=False)


def _backtest_move_bp(row) -> Optional[float]:
    """Mean-ward move of the model spread from the signal close to the next close (what the T+1 backtest fill
    gave up), positive = worse. None until the next close exists."""
    try:
        from web.tabs.alpha.data.loaders import load_spread_timeseries
        ts = load_spread_timeseries(row['spread_type'])
        s = ts[row['package']].dropna() * 100.0
        s.index = pd.to_datetime(s.index)
        after = s.loc[s.index > pd.Timestamp(row['signal_date'])]
        if after.empty or pd.isna(row.get('toward')) or pd.isna(row.get('signal_close_bp')):
            return None
        return float((after.iloc[0] - float(row['signal_close_bp'])) * float(row['toward']))
    except Exception:
        return None


def execution_report() -> tuple[list[dict], str]:
    """(monthly rows, summary text) from the fill log: fill rate on entries, your slippage vs the signal close,
    the backtest's own T+1 move, and the shortfall vs the backtest (slippage - T+1 move; positive = worse)."""
    try:
        log = pd.read_csv(_FILL_LOG)
    except Exception:
        return [], 'No fills logged yet.'
    if log.empty:
        return [], 'No fills logged yet.'
    log['month'] = log['logged'].astype(str).str[:7]
    ent = log[log['kind'].isin(['entry', 'missed'])].copy()
    ent['bt_move'] = [(_backtest_move_bp(r) if r['kind'] == 'entry' else None) for _, r in ent.iterrows()]
    ent['moved_bp'] = pd.to_numeric(ent['moved_bp'], errors='coerce')
    ent['shortfall'] = ent['moved_bp'] - pd.to_numeric(ent['bt_move'], errors='coerce')
    out = []
    for m, g in ent.groupby('month'):
        f = g[g['kind'] == 'entry']
        out.append({'Month': m, 'Entries filled': int(len(f)), 'Missed': int((g['kind'] == 'missed').sum()),
                    'Fill rate (%)': round(100.0 * len(f) / len(g), 0) if len(g) else None,
                    'Avg moved at fill (bp)': round(f['moved_bp'].mean(), 2) if f['moved_bp'].notna().any() else None,
                    'Avg backtest T+1 move (bp)': round(pd.to_numeric(f['bt_move'], errors='coerce').mean(), 2)
                    if pd.to_numeric(f['bt_move'], errors='coerce').notna().any() else None,
                    'Avg shortfall vs backtest (bp)': round(f['shortfall'].mean(), 2) if f['shortfall'].notna().any() else None,
                    'Exits': int(((log['month'] == m) & (log['kind'] == 'exit')).sum())})
    n_f, n_m = int((ent['kind'] == 'entry').sum()), int((ent['kind'] == 'missed').sum())
    sf = ent.loc[ent['kind'] == 'entry', 'shortfall']
    txt = (f"{n_f} entries filled, {n_m} missed"
           + (f" · fill rate {100.0 * n_f / (n_f + n_m):.0f}%" if n_f + n_m else '')
           + (f" · avg shortfall vs backtest {sf.mean():+.2f}bp (positive = worse than the T+1 close)" if sf.notna().any() else ''))
    return out, txt


def _package_pending(pkg_rows: list[dict]) -> dict:
    """Signed MM per bond still to trade inside Alpha packages."""
    out: dict = {}
    for p in pkg_rows:
        for c, v in (p.get('_trade') or {}).items():
            out[c] = out.get(c, 0.0) + v
    return out


def _apply_package_fill(state: dict, pkg_row: dict, new_held1: float) -> None:
    """Move a package from its held legs toward its target legs by the share the leg-1 edit implies, and
    add each leg's change to that bond's holding."""
    target, held = pkg_row['_target'], dict(pkg_row['_held'])
    codes = list(target)
    if not codes:
        return
    lead = codes[0]
    span = target[lead] - held.get(lead, 0.0)
    if abs(span) < 1e-9:
        return
    f = max(0.0, min(1.0, (new_held1 - held.get(lead, 0.0)) / span))
    for c in codes:
        delta = (target[c] - held.get(c, 0.0)) * f
        held[c] = round(held.get(c, 0.0) + delta, 4)
        entry = state.setdefault(c, {})
        entry['holding'] = round((_num(entry.get('holding')) or 0.0) + delta, 4)
    pk = state.setdefault(_PKG_KEY, {})
    if all(abs(v) < _MIN_TRADE_MM for v in held.values()):
        pk.pop(pkg_row['_key'], None)
    else:
        pk[pkg_row['_key']] = {'legs': held}


def _package_lines(pkg_rows: list[dict]) -> list[str]:
    lines = []
    for p in pkg_rows:
        trade = {c: v for c, v in (p.get('_trade') or {}).items() if abs(v) >= _MIN_TRADE_MM}
        if not trade:
            continue
        legs = ' / '.join(f"{_verb(c, v)} {c} {abs(v):g}MM" for c, v in trade.items())
        head = f"PACKAGE {p['Package']} {'CLOSE' if p['_exiting'] else p['Side']}: {legs}"
        if p['_exiting']:
            lines.append(f"{head} | at market, all legs together")
            continue
        tail = f" | {p['Order']}" if p.get('Order') else ''
        if p.get('NoCross') is not None and p.get('Room') is not None:
            tail += (f" | do not cross {p['NoCross']:.2f}bp (signal close {p['Last']:.2f}bp; "
                     f"skip if the spread has moved more than {p['Room']:.2f}bp toward the mean)")
            if p['Room'] <= 0:
                tail += ' | NO ROOM: skip and log as missed'
        lines.append(head + tail)
    return lines


def _trade_lines(rows: list[dict]) -> list[str]:
    lines = []
    for r in rows:
        code = r.get('Instrument')
        trade = _num(r.get('Today'))     # today's slice: the delta capped by Max/day
        if code == _TOTAL or trade is None or abs(trade) < _MIN_TRADE_MM:
            continue
        code = str(r.get('Override') or '').strip() or code   # trade the override when the user set one
        px = _num(r.get('TicketPx'))
        verb = _verb(code, trade)
        lines.append(f"{verb} {code} {abs(trade):g}MM @ {f'{px:.4f}' if px is not None else 'N/A'}")
    return lines


def register_risk_tickets_callbacks(app):
    """Register Summary > Tickets subtab callbacks."""

    def _subtitle(rows, pkg_rows):
        n = len(rows) - 1
        n_pkg = sum(1 for p in pkg_rows if p.get('Order'))
        missing = sorted(set(_package_pending(pkg_rows)) - {r.get('Instrument') for r in rows})
        txt = (f"{n} instruments · {len(pkg_rows)} Alpha packages ({n_pkg} to trade) · "
               "bond To Trade excludes Alpha package legs · yields in %, P&L = holding x duration x (open - close)")
        if missing:
            txt += f" · ⚠ package legs not in the bond table: {', '.join(missing)}"
        return txt

    @app.callback(
        [Output('tickets-table', 'data'),
         Output('tickets-packages-table', 'data'),
         Output('tickets-subtitle', 'children'),
         Output('tickets-exec-table', 'data'),
         Output('tickets-exec-summary', 'children')],
        [Input('an-summary-subtabs', 'value'),
         Input('summary-refresh-btn', 'n_clicks')],
        prevent_initial_call=False,
    )
    def update_tickets(tab_value, _n_refresh):
        if tab_value != 'tickets':
            raise dash.exceptions.PreventUpdate
        rows, pkg_rows = _build_all()
        state = _load_state()
        if _seed_packages(state, pkg_rows):
            _save_state(state)
            rows, pkg_rows = _build_all()
        return (rows, _public(pkg_rows), _subtitle(rows, pkg_rows)) + execution_report()

    @app.callback(
        [Output('tickets-table', 'data', allow_duplicate=True),
         Output('tickets-packages-table', 'data', allow_duplicate=True),
         Output('tickets-subtitle', 'children', allow_duplicate=True),
         Output('tickets-exec-table', 'data', allow_duplicate=True),
         Output('tickets-exec-summary', 'children', allow_duplicate=True)],
        Input('tickets-packages-table', 'data_timestamp'),
        State('tickets-packages-table', 'data'),
        prevent_initial_call=True,
    )
    def save_package_fills(_ts, data):
        """A changed 'Held leg 1' fills (or unwinds) that share of every leg and updates the bond holdings."""
        if not data:
            raise dash.exceptions.PreventUpdate
        _rows, pkg_rows = _build_all()
        by_key = {p['_key']: p for p in pkg_rows}
        state = _load_state()
        changed = False
        for d in data:
            p = by_key.get(d.get('_key'))
            if p is None:
                continue
            if str(d.get('Status') or '') == 'missed' and p.get('Order') and not p.get('_exiting'):
                _log_event(p, 'missed', p.get('Trade1') or 0.0, None)
                changed = True
            new = _num(d.get('Held1'))
            if new is None or abs(new - (p.get('Held1') or 0.0)) < 1e-9:
                continue
            _log_event(p, 'exit' if p.get('_exiting') else 'entry', new - (p.get('Held1') or 0.0), _num(d.get('Moved')))
            _apply_package_fill(state, p, new)
            changed = True
        if not changed:
            raise dash.exceptions.PreventUpdate
        _save_state(state)
        rows, pkg_rows = _build_all()
        _save_history(rows)
        return (rows, _public(pkg_rows), _subtitle(rows, pkg_rows)) + execution_report()

    @app.callback(
        Output('tickets-table', 'data', allow_duplicate=True),
        Input('tickets-table', 'data_timestamp'),
        State('tickets-table', 'data'),
        prevent_initial_call=True,
    )
    def save_edits(_ts, rows):
        if not rows:
            raise dash.exceptions.PreventUpdate
        state = _load_state()
        for r in rows:
            code = r.get('Instrument')
            if code in (None, _TOTAL):
                continue
            close, tpx = _num(r.get('Close')), _num(r.get('TicketPx'))
            ov = str(r.get('Override') or '').strip()
            entry = {'holding': _num(r.get('Holding')), 'open_px': _num(r.get('OpenPx')),
                     'override': ov if ov and ov != code else None,   # only a real override is kept
                     'max_day': _num(r.get('MaxDay')),
                     # only a price the user changed is kept; otherwise it follows the latest close
                     'ticket_px': tpx if tpx is not None and (close is None or abs(tpx - close) > 1e-9) else None}
            if any(v is not None for v in entry.values()):
                state[code] = entry
            else:
                state.pop(code, None)
        _save_state(state)
        _save_history(rows)
        return _derive(rows)

    @app.callback(
        [Output('tickets-output', 'value'),
         Output('tickets-gen-status', 'children')],
        Input('tickets-generate-btn', 'n_clicks'),
        State('tickets-table', 'data'),
        prevent_initial_call=True,
    )
    def generate_tickets(n_clicks, rows):
        if not n_clicks:
            raise dash.exceptions.PreventUpdate
        _r, pkg_rows = _build_all()
        pkg_lines = _package_lines(pkg_rows)
        lines = _trade_lines(rows or [])
        if not lines and not pkg_lines:
            return '', 'Nothing to trade: holdings already match targets.'
        left = sum(1 for r in rows if (_num(r.get('Left')) or 0.0) and abs(_num(r.get('Left'))) >= _MIN_TRADE_MM)
        out = (['# Alpha packages (T+1 at market, within the do-not-cross level)'] + pkg_lines + [''] if pkg_lines else [])
        out += (['# Bonds (Beta and netting remainder)'] + lines if lines else [])
        return '\n'.join(out), (f"{len(pkg_lines)} package(s), {len(lines)} bond ticket(s)"
                                + (f" · {left} capped by Max/day, remainder carries over" if left else ""))
