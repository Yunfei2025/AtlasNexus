# -*- coding: utf-8 -*-
"""What you actually did: one JSON file per trading day of the order tickets you marked done in the Monitor,
with your fill price and lots, in input/futures_desk/manual/<YYYY-MM-DD>.json.

{key: {'done': bool, 'at': 'HH:MM:SS' Beijing, 'lots': int, 'fill': float | None, 'ticket': str,
       'signal_px': float, 'direction': +1 buy / -1 sell,
       'skipped': reason | None, 'note': str, 'manual': True (a trade you made without a ticket), 'contract': str}}
(signal_px / direction: the ticket as shown, for the fills-vs-paper report; logs before 2026-12-01 lack them)
key = '<PRODUCT>|<entry HH:MM>|open' or '...|close' (see actions.action_key); a manual trade is
'<PRODUCT>|M<HH:MM:SS>|open' or '...|close'."""

from __future__ import annotations

import csv
import io
import json
import os

from futures.backtest.live_bars import china_now

from . import approvals


def _dir(log_dir=None):
    d = log_dir or (approvals.account_desk_dir() / 'manual')
    os.makedirs(d, exist_ok=True)
    return d


def _path(day, log_dir=None):
    return os.path.join(_dir(log_dir), f"{day:%Y-%m-%d}.json" if hasattr(day, 'strftime') else f"{day}.json")


def load_log(day, log_dir=None):
    try:
        with open(_path(day, log_dir), encoding='utf-8') as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError):
        return {}


def _write(day, data, log_dir=None):
    path = _path(day, log_dir)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _signal(rec, signal_px, direction):
    """Store the ticket's signal price and order direction (kept from the first time it was logged)."""
    if signal_px and direction in (1, -1) and rec.get('signal_px') is None:
        rec['signal_px'], rec['direction'] = float(signal_px), int(direction)


def set_done(day, key, done, lots=None, ticket=None, log_dir=None, signal_px=None, direction=None):
    """Mark a ticket done (keeps any fill already typed) or not done."""
    data = load_log(day, log_dir)
    rec = data.get(key, {})
    rec['done'] = bool(done)
    _signal(rec, signal_px, direction)
    if done:
        rec['at'] = china_now().strftime('%H:%M:%S')
        if lots is not None:
            rec['lots'] = int(lots)
        if ticket:
            rec['ticket'] = ticket
    data[key] = rec
    _write(day, data, log_dir)
    return rec


def set_fill(day, key, fill, log_dir=None, signal_px=None, direction=None):
    """Record the fill price you got (None clears it). Does not change the done flag."""
    data = load_log(day, log_dir)
    rec = data.get(key, {'done': False})
    rec['fill'] = None if fill is None else float(fill)
    _signal(rec, signal_px, direction)
    data[key] = rec
    _write(day, data, log_dir)
    return rec


SKIP_REASONS = ['price ran away', 'busy / missed it', 'chose not to', 'no margin / risk limit', 'other']


def set_skip(day, key, reason, log_dir=None, signal_px=None, direction=None):
    """Mark a ticket skipped with a reason (None clears it). A skipped ticket leaves the to-do list; the paper
    replay still trades it, so the fills report shows what skipping cost."""
    data = load_log(day, log_dir)
    rec = data.get(key, {'done': False})
    rec['skipped'] = reason or None
    if reason:
        rec['done'] = False
        rec['at'] = china_now().strftime('%H:%M:%S')
    _signal(rec, signal_px, direction)
    data[key] = rec
    _write(day, data, log_dir)
    return rec


def set_note(day, key, note, log_dir=None):
    """Free-text note on a ticket or manual trade (empty clears it)."""
    data = load_log(day, log_dir)
    rec = data.get(key, {'done': False})
    rec['note'] = (note or '').strip()
    data[key] = rec
    _write(day, data, log_dir)
    return rec


def add_manual(day, product, direction, kind, lots, fill, contract=None, note='', log_dir=None, at=None):
    """Log a trade you made without a ticket (so the log matches your broker statement). It has no signal price,
    so it is left out of the slippage report but kept in the export. Returns its key."""
    if direction not in (1, -1) or kind not in ('open', 'close'):
        raise ValueError("direction must be buy (+1) or sell (-1) and kind open or close")
    if not product or not lots or int(lots) <= 0 or fill is None or float(fill) <= 0:
        raise ValueError("product, lots > 0 and a fill price are needed")
    at = at or china_now().strftime('%H:%M:%S')
    key = f"{product}|M{at}|{kind}"
    data = load_log(day, log_dir)
    data[key] = {'done': True, 'manual': True, 'at': at, 'lots': int(lots), 'fill': float(fill),
                 'direction': int(direction), 'contract': contract or product, 'note': (note or '').strip()}
    _write(day, data, log_dir)
    return key


def all_entries(log_dir=None):
    """Every logged ticket and manual trade, oldest first, as flat rows for review."""
    from .fills import _strategy_of
    from .contracts import TICK_SIZE
    d = _dir(log_dir)
    out = []
    for name in sorted(os.listdir(d)):
        if not name.endswith('.json') or name.endswith('.tmp'):
            continue
        day = name[:-5]
        data = load_log(day, log_dir)
        for key, rec in data.items():
            parts = key.split('|')
            prod, daily = _strategy_of(key)
            px, fill, dr = rec.get('signal_px'), rec.get('fill'), rec.get('direction')
            tick = TICK_SIZE.get(prod)
            slip = dr * (fill - px) if (px and fill is not None and dr in (1, -1)) else None
            status = 'skipped' if rec.get('skipped') else ('done' if rec.get('done') else 'not done')
            out.append({
                'day': day, 'time': parts[1][1:] if rec.get('manual') else (parts[1] if len(parts) > 2 else ''),
                'logged_at': rec.get('at', ''), 'key': key, 'product': prod,
                'strategy': 'manual' if rec.get('manual') else (f'{prod}|1D' if daily else prod),
                'source': 'manual' if rec.get('manual') else 'ticket', 'kind': parts[-1],
                'side': {1: 'buy', -1: 'sell'}.get(dr, ''), 'lots': rec.get('lots'), 'contract': rec.get('contract', ''),
                'signal_px': px, 'fill': fill, 'slip_ticks': None if slip is None or not tick else round(slip / tick, 2),
                'slip_bp': None if slip is None else round(slip / px * 1e4, 3), 'status': status,
                'skip_reason': rec.get('skipped') or '', 'note': rec.get('note', ''), 'ticket': rec.get('ticket', '')})
    out.sort(key=lambda r: (r['day'], r['time'] or r['logged_at']))
    _round_trips(out)
    return out


def _round_trips(rows):
    """On each close row, the round trip's P&L in bp of the entry price: yours (fills; the signal price where no
    fill was typed) and paper's (signal prices). Opens and closes pair in order per strategy (manual per product)."""
    open_ = {}
    for r in rows:
        r['rt_real_bp'] = r['rt_paper_bp'] = None
        if r['status'] != 'done' or r['side'] == '':
            continue
        s = r['strategy'] if r['source'] == 'ticket' else f"manual:{r['product']}"
        px = r['fill'] if r['fill'] is not None else r['signal_px']
        if r['kind'] == 'open':
            open_[s] = (r, px)
        elif s in open_ and px:
            o, opx = open_.pop(s)
            d = 1 if o['side'] == 'buy' else -1
            if opx:
                r['rt_real_bp'] = round(d * (px - opx) / opx * 1e4, 2)
            if o['signal_px'] and r['signal_px']:
                r['rt_paper_bp'] = round(d * (r['signal_px'] - o['signal_px']) / o['signal_px'] * 1e4, 2)


EXPORT_COLUMNS = ['day', 'time', 'logged_at', 'product', 'strategy', 'source', 'kind', 'side', 'lots', 'contract',
                  'signal_px', 'fill', 'slip_ticks', 'slip_bp', 'status', 'skip_reason', 'rt_real_bp', 'rt_paper_bp',
                  'note', 'ticket', 'key']


def export_csv(log_dir=None):
    """The whole trade log as CSV text (UTF-8 with BOM so Excel shows Chinese ticket text)."""
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EXPORT_COLUMNS, extrasaction='ignore')
    w.writeheader()
    for r in all_entries(log_dir):
        w.writerow(r)
    return '\ufeff' + buf.getvalue()
