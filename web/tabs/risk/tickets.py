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
close (price no higher), a sell limit a yield no higher than the close. Age / Filled % show how long and how far
a trade has run.
"""

from __future__ import annotations

import json
import math
import re

from dash.dash_table.Format import Format, Scheme, Sign
import numpy as np
import pandas as pd

from settings.paths import account_path
from .holdings_ledger import canon

_STATE_FILE = account_path('ticket_book.json')   # {code: {holding, open_px, ticket_px, override}}
_HISTORY_FILE = account_path('ticket_holdings_history.pkl')   # one snapshot per day, latest edit wins
_TOTAL = 'TOTAL'
_MIN_TRADE_MM = 0.05
_TOL_BP = 0.0   # slippage tolerance on the limit (bp of yield); 0 = no worse than the close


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
    """Fill Trade / Today / Side / Limit / Age / Filled / Pnl and append the TOTAL row."""
    hist = _load_history()
    out, total = [], 0.0
    for r in rows:
        if r.get('Instrument') == _TOTAL:
            continue
        hold, tgt = _num(r.get('Holding')), _num(r.get('Target')) or 0.0
        op, close, dur = _num(r.get('OpenPx')), _num(r.get('Close')), _num(r.get('_dur'))
        r['Trade'] = r['Today'] = trade = round(tgt - (hold or 0.0), 4)
        live = abs(trade) >= _MIN_TRADE_MM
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
    """One row per instrument of the executable (Beta + Alpha netted, shorts substituted) book."""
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
            'OpenPx': _num(st.get('open_px')),
            'Close': marks[c]['close'],
            'TicketPx': _num(st.get('ticket_px')),
            '_dur': marks[c]['dur'],
        })
    return _derive(rows)
