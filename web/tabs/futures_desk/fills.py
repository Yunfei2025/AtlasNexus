# -*- coding: utf-8 -*-
"""Futures Desk > Monitor: your fills against the paper strategy.

Reads every day of the manual log (input/futures_desk/manual/<day>.json). A ticket marked done stores the
signal price and order direction it was shown with (since 2026-12-01), so each fill gives a slippage against
the signal: positive = you paid worse than the price the backtest trades at. The backtest charges
half_spread_bp per side on top of the signal price, so a mean slippage above that eats the edge the
walk-forward measured. Round trips pair each product's opens and closes in order and compare your P&L
(fill to fill) with the paper P&L (signal to signal)."""

from __future__ import annotations

import json
import os

from . import approvals, manual_log
from .contracts import TICK_SIZE


def _strategy_of(key):
    """('AG', False) for an intraday ticket key 'AG|10:30|open', ('IM', True) for a daily one 'IM1D|15:00|open'."""
    prefix = key.split('|')[0]
    return (prefix[:-2], True) if prefix.endswith('1D') else (prefix, False)


def fill_rows(log_dir=None):
    """One row per ticket marked done with a fill and the signal it was shown with, oldest first."""
    d = manual_log._dir(log_dir)
    out = []
    for name in sorted(os.listdir(d)):
        if not name.endswith('.json'):
            continue
        day = name[:-5]
        try:
            with open(os.path.join(d, name), encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):
            continue
        for key, rec in (data or {}).items():
            px, fill, dr = rec.get('signal_px'), rec.get('fill'), rec.get('direction')
            if not rec.get('done') or not px or fill is None or dr not in (1, -1):
                continue
            prod, daily = _strategy_of(key)
            tick = TICK_SIZE.get(prod)
            out.append({'day': day, 'key': key, 'product': prod, 'daily': daily,
                        'strategy': f'{prod}|1D' if daily else prod, 'kind': key.rsplit('|', 1)[-1],
                        'time': key.split('|')[1] if key.count('|') >= 2 else '', 'direction': dr,
                        'lots': rec.get('lots'), 'signal_px': float(px), 'fill': float(fill),
                        'slip_ticks': dr * (fill - px) / tick if tick else None,
                        'slip_bp': dr * (fill - px) / px * 1e4})
    out.sort(key=lambda r: (r['day'], r['time']))
    return out


def round_trips(rows):
    """Pair each strategy's opens and closes in order: [{'strategy', 'real_bp', 'paper_bp'}] on the entry price."""
    open_, out = {}, []
    for r in rows:
        s = r['strategy']
        if r['kind'] == 'open':
            open_[s] = r
        elif r['kind'] == 'close' and s in open_:
            o = open_.pop(s)
            d = o['direction']
            out.append({'strategy': s, 'day': r['day'],
                        'real_bp': d * (r['fill'] - o['fill']) / o['fill'] * 1e4,
                        'paper_bp': d * (r['signal_px'] - o['signal_px']) / o['signal_px'] * 1e4})
    return out


def assumed_half_spread(strategy, approved=None, approved_daily=None):
    """The half-spread (bp per side) the strategy's walk-forward charged on top of the signal price, or None."""
    from futures.backtest.walkforward import load_walkforward
    from .monitor import is_night_day
    if strategy.endswith('|1D'):
        rec = (approved_daily if approved_daily is not None else approvals.load_approved_daily()).get(strategy[:-3])
        return (rec or {}).get('half_spread_bp')
    rec = (approved if approved is not None else approvals.load_approved()).get(strategy)
    if rec is None:
        return None
    if rec.get('half_spread_bp') is not None:
        return rec['half_spread_bp']
    try:
        wf = load_walkforward(strategy, approvals.DESK_DIR, night=is_night_day(rec)) or {}
    except Exception:
        wf = {}
    return wf.get('half_spread_bp')


def summary(rows, approved=None, approved_daily=None):
    """Per strategy: fills, mean slippage (ticks, bp), the assumed half-spread, round trips and real vs paper P&L."""
    trips = round_trips(rows)
    out = []
    for s in sorted({r['strategy'] for r in rows}):
        mine = [r for r in rows if r['strategy'] == s]
        rt = [t for t in trips if t['strategy'] == s]
        ticks = [r['slip_ticks'] for r in mine if r['slip_ticks'] is not None]
        bp = [r['slip_bp'] for r in mine]
        assumed = assumed_half_spread(s, approved, approved_daily)
        mean_bp = sum(bp) / len(bp)
        out.append({'strategy': s, 'fills': len(mine), 'mean_ticks': sum(ticks) / len(ticks) if ticks else None,
                    'mean_bp': mean_bp, 'worst_bp': max(bp), 'assumed_bp': assumed,
                    'over': None if assumed is None else mean_bp > assumed,
                    'trips': len(rt), 'real_bp': sum(t['real_bp'] for t in rt),
                    'paper_bp': sum(t['paper_bp'] for t in rt)})
    return out
