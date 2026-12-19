# -*- coding: utf-8 -*-
"""Summary > Tickets: order and holdings logic (the page itself is tickets_page.py).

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

from dash import dash_table
from dash.dash_table.Format import Format, Scheme, Sign
import numpy as np
import pandas as pd

from settings.paths import DIR_INPUT
from web.tabs.beta.data import THEME
from . import holdings_ledger as ledger
from .holdings_ledger import canon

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


def _canon_state(state: dict) -> dict:
    """Merge entries saved under the hyphenated labels (LGB-5Y) into the one spelling (LGB5Y)."""
    out: dict = {}
    for code, e in state.items():
        if code.startswith('__') or not isinstance(e, dict):
            out[code] = e
            continue
        key = canon(code)
        if key not in out:
            out[key] = dict(e)
            continue
        t = out[key]
        a, b = _num(t.get('holding')), _num(e.get('holding'))
        for k, v in e.items():
            if t.get(k) is None:
                t[k] = v
        if a is not None or b is not None:
            t['holding'] = round((a or 0.0) + (b or 0.0), 4)
    for p in (out.get(_PKG_KEY) or {}).values():
        legs: dict = {}
        for c, v in (p.get('legs') or {}).items():
            legs[canon(c)] = round(legs.get(canon(c), 0.0) + v, 4)
        p['legs'] = legs
    return out


def _load_state() -> dict:
    try:
        return _canon_state(json.loads(_STATE_FILE.read_text(encoding='utf-8')))
    except Exception:
        return {}


def _load_history() -> pd.DataFrame:
    try:
        hist = pd.read_pickle(_HISTORY_FILE)
    except Exception:
        return pd.DataFrame()
    if len(hist):
        hist['instrument'] = hist['instrument'].map(canon)
    return hist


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
    hist = _load_history()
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


def _is_swap(code) -> bool:
    c = str(code).upper()
    return c.startswith(('FR007S', 'SHI3MS')) and c.endswith('.IR')


def _held_only_swaps(state: dict, exe: dict) -> list[str]:
    """Swap tenors held but not in the book. They are part of the book with target 0 (user 2026-12-07): DV01 that
    rolled into an untargeted tenor is hedged with a new swap, so it needs a row and a ticket."""
    return [c for c, e in state.items()
            if c not in exe and _is_swap(c) and abs(_num((e or {}).get('holding')) or 0.0) >= _MIN_TRADE_MM]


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
    codes += _held_only_swaps(state, exe)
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


# ── Alpha packages ──────────────────────────────────────────────────────────────────────────────────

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
        # Hedge change (pair instruments): the held hedge leg is no longer in the target. The generic leg
        # diff already buys it back and sells the new one; say so in the order text.
        _gone = [c for c in held if c not in r['target'] and abs(held[c]) >= _MIN_TRADE_MM and r['dir'] in ('BUY', 'SELL')]
        _new = [c for c in r['target'] if c not in held and abs(r['target'][c]) >= _MIN_TRADE_MM and c != lead]
        _order = _order_text({c: trade[c] for c in codes if abs(trade[c]) >= _MIN_TRADE_MM}, exiting) if live else ''
        if _gone and _new and any(abs(held.get(lead, 0.0)) >= _MIN_TRADE_MM for _ in (0,)):
            _order = (f"Hedge change: close {', '.join(_gone)} and open {', '.join(_new)} together; "
                      f"{lead} stays. " + _order).strip()
        out.append({
            'Package': r['name'], 'Side': r['dir'] if r['dir'] != 'EXIT' else 'EXIT',
            'LegsText': ' / '.join(f"{c} {target[c]:+,.0f}" for c in codes),
            'Target1': round(target[lead], 4) if lead else None,
            'Held1': round(held.get(lead, 0.0), 4) if lead else None,
            'Trade1': round(trade[lead], 4) if lead else None,
            'Order': _order,
            'Last': last, 'NoCross': nc, 'Room': room, 'Moved': None, 'Status': '',
            '_signal_date': sig_date,
            # +1 when the mean-ward move raises the spread (display bp), -1 when it lowers it
            '_toward': (None if last is None or nc is None or abs(nc - last) < 1e-9 else (1 if nc > last else -1)),
            '_key': key, '_target': target, '_held': held, '_trade': trade, '_exiting': exiting,
        })
    return out


def _entry_pending(stype: str, name: str) -> bool:
    """True when the backtest's trade on this name is ENTRY PENDING (signal on the last close, not yet traded)."""
    from web.tabs.alpha.callbacks.backtest_state import is_pair_instrument
    if stype not in ('TenorSpread', 'SwapSpread') and not is_pair_instrument(stype, name):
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


def _package_lines(pkg_rows: list[dict], sell_as=None) -> list[str]:
    """``sell_as(label, qty)`` -> [(code, qty)] names the bond(s) for the sell legs (buys can stay a label)."""
    lines = []
    for p in pkg_rows:
        trade = {c: v for c, v in (p.get('_trade') or {}).items() if abs(v) >= _MIN_TRADE_MM}
        if not trade:
            continue
        parts = []
        for c, v in trade.items():
            named = sell_as(c, -v) if v < 0 and sell_as else [(c, abs(v))]
            parts += [f"{_verb(code, v)} {code} {q:g}MM" for code, q in named]
        legs = ' / '.join(parts)
        held_back = '# NOT SENT (a sell leg needs a bond code): ' if '[name the bond]' in legs else ''
        head = f"{held_back}PACKAGE {p['Package']} {'CLOSE' if p['_exiting'] else p['Side']}: {legs}"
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
