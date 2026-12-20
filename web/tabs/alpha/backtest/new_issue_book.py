# -*- coding: utf-8 -*-
"""New-Issue Event book: the OTRNIB event backtest (long NIB / short OTR) over every (asset class, tenor bucket).

One trade per issue episode; ``run_new_issue_backtest`` already does T+1 fills, 0.25bp per side and the causal
cohort gate.  Units are yield bp of the NIB-OTR spread (not duration scaled), one unit of each leg per trade.
The book is the union of the buckets' trades; there is no daily mark-to-market, so the equity curve steps at
each trade's exit date.  Research finding (plan 8d): the premium is a first-day effect that the T+1 fill misses.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from settings.paths import DIR_INPUT
from .engine_event import run_new_issue_backtest

ASSET_CLASSES = ('TBond', 'CBond')

# Entry/exit rules.  The NIB's listing is a calendar event: the decision to trade does not depend on that day's
# close, so 'event_day' fills at the first quoted close and has no value/lag gate (the gates were anti-selective:
# they skipped the first days and entered after the premium, gross -12bp).  'event_t1' fills one close later,
# the conservative case when the first close is not executable.  Both hold 5 trading days (the gross gain is
# flat from day 5 to day 90).  'gated_t1' is the original rule set, kept for comparison.
MODES = {
    'event_day': dict(use_value_gate=False, require_lag_gate=False, fill_lag=0, entry_age_max_days=5),
    'event_t1': dict(use_value_gate=False, require_lag_gate=False, fill_lag=1, entry_age_max_days=5),
    'gated_t1': dict(),
}
MODE_LABELS = {'event_day': 'Event day: fill at the first quoted close, hold 5d',
               'event_t1': 'Event day, T+1 fill, hold 5d',
               'gated_t1': 'Original: percentile + lag gates, T+1, hold to day 90'}
DEFAULT_MODE = 'event_day'


def _load_universe(asset_class: str) -> Dict[str, pd.DataFrame]:
    from curves.utils.file import loadPKL
    p = os.path.join(DIR_INPUT, f'{asset_class}-newissue.pkl')
    if not os.path.exists(p):
        return {}
    d = loadPKL(p)
    return d if isinstance(d, dict) else {}


def new_issue_instrument_id(asset_class: str, bucket: str) -> str:
    return f'{asset_class} {bucket} OTRNIB'


def run_bucket(asset_class: str, bucket: str, mode: str = DEFAULT_MODE, **kw) -> Optional[Dict[str, Any]]:
    """Event backtest of one bucket; trades carry asset_class / bucket.  None when no data."""
    df = _load_universe(asset_class).get(bucket)
    if df is None or df.empty:
        return None
    r = run_new_issue_backtest(df, stage='nib_otr', **{**MODES[mode], **kw})
    if 'error' in r:
        return None
    for t in r['trades']:
        t['asset_class'], t['bucket'] = asset_class, bucket
    return r


def run_book(mode: str = DEFAULT_MODE, **kw) -> Dict[str, Any]:
    """All buckets.  Returns trades (closed + skipped), per-bucket stats, book equity and KPIs."""
    trades: List[dict] = []
    per: List[dict] = []
    for ac in ASSET_CLASSES:
        for b in sorted(_load_universe(ac)):
            r = run_bucket(ac, b, mode=mode, **kw)
            if r is None:
                continue
            trades += r['trades']
            cl = [t for t in r['trades'] if t.get('status') == 'closed']
            per.append({'Instrument': new_issue_instrument_id(ac, b), 'Episodes': r['n_episodes'], 'Trades': len(cl),
                        'Win rate': (100.0 * np.mean([t['pnl_bp'] > 0 for t in cl])) if cl else np.nan,
                        'Net bp': sum(t['pnl_bp'] for t in cl), 'Avg bp': np.mean([t['pnl_bp'] for t in cl]) if cl else np.nan})
    closed = sorted((t for t in trades if t.get('status') == 'closed'), key=lambda t: pd.Timestamp(t['exit_date']))
    run = 0.0
    pts = {}
    for t in closed:
        run += t['pnl_bp']
        pts[pd.Timestamp(t['exit_date'])] = run
    equity = pd.Series(pts, dtype=float).sort_index()
    pnl = np.array([t['pnl_bp'] for t in closed])
    k = {'n_trades': len(closed), 'n_episodes': sum(p['Episodes'] for p in per),
         'net_bp': float(pnl.sum()) if len(pnl) else 0.0,
         'avg_bp': float(pnl.mean()) if len(pnl) else float('nan'),
         'win_rate': float(100.0 * (pnl > 0).mean()) if len(pnl) else float('nan'),
         't_stat': float(pnl.mean() / (pnl.std(ddof=1) / np.sqrt(len(pnl)))) if len(pnl) > 2 and pnl.std(ddof=1) > 0 else float('nan'),
         'max_dd_bp': float((equity - equity.cummax()).min()) if len(equity) else 0.0}
    half = len(closed) // 2
    for nm, sub in (('first_half', closed[:half]), ('second_half', closed[half:])):
        x = np.array([t['pnl_bp'] for t in sub])
        k[nm] = {'n': len(x), 'avg_bp': float(x.mean()) if len(x) else float('nan'),
                 't_stat': float(x.mean() / (x.std(ddof=1) / np.sqrt(len(x)))) if len(x) > 2 and x.std(ddof=1) > 0 else float('nan'),
                 'from': pd.Timestamp(sub[0]['entry_date']) if sub else None, 'to': pd.Timestamp(sub[-1]['entry_date']) if sub else None}
    return {'mode': mode, 'trades': trades, 'closed': closed, 'per_bucket': per, 'equity': equity, 'kpi': k}


def book_records() -> List[dict]:
    """Preview records for the portfolio-source panel: one row per bucket."""
    out = []
    for ac in ASSET_CLASSES:
        for b in sorted(_load_universe(ac)):
            out.append({'ID': new_issue_instrument_id(ac, b), 'spread_type': 'BondNewIssue', 'direction': 'BUY',
                        'style': 'EventDriven', 'weight': 1.0})
    n = len(out)
    for r in out:
        r['weight'] = 1.0 / n if n else 0.0
    return out


EPISODE_SEP = '|'


def episode_key(asset_class: str, bucket: str, nib_id: str) -> str:
    return EPISODE_SEP.join((asset_class, bucket, str(nib_id)))


def list_episodes() -> List[dict]:
    """Every issue episode in the ladders (newest first): {key, label, asset_class, bucket, nib_id, start}."""
    out = []
    for ac in ASSET_CLASSES:
        for b, df in _load_universe(ac).items():
            if df is None or df.empty or 'nib_id' not in df.columns:
                continue
            g = df.dropna(subset=['nib_id']).groupby('nib_id')
            for nib, rows in g:
                start = pd.Timestamp(rows['nib_start_date'].iloc[0]) if 'nib_start_date' in rows else rows.index[0]
                otr = rows['otr_id'].dropna().iloc[0] if 'otr_id' in rows and rows['otr_id'].notna().any() else '?'
                out.append({'key': episode_key(ac, b, nib), 'asset_class': ac, 'bucket': b, 'nib_id': str(nib),
                            'otr_id': str(otr), 'start': start,
                            'label': f"{start:%Y-%m-%d}  {ac} {b}  NIB {nib} vs OTR {otr}"})
    return sorted(out, key=lambda e: e['start'], reverse=True)


def episode_detail(asset_class: str, bucket: str, nib_id: str) -> Optional[Dict[str, Any]]:
    """One episode: the NIB-OTR spread path by age (bp) and its trade under every entry rule."""
    df = _load_universe(asset_class).get(bucket)
    if df is None or df.empty:
        return None
    ep = df[df['nib_id'].astype(str) == str(nib_id)].sort_index()
    if ep.empty:
        return None
    path = pd.DataFrame({'age': pd.to_numeric(ep['nib_age_days'], errors='coerce'),
                         'spread_bp': pd.to_numeric(ep['spread_nib_otr'], errors='coerce') * 100.0,
                         'lag_exists': ep['lag_exists'].astype(bool) if 'lag_exists' in ep else True}, index=ep.index)
    trades = {}
    for m in MODES:
        r = run_bucket(asset_class, bucket, mode=m)
        t = next((x for x in (r or {}).get('trades', []) if str(x.get('episode_id')) == str(nib_id)), None)
        trades[m] = t
    return {'path': path, 'trades': trades, 'asset_class': asset_class, 'bucket': bucket, 'nib_id': str(nib_id),
            'otr_id': str(ep['otr_id'].dropna().iloc[0]) if 'otr_id' in ep and ep['otr_id'].notna().any() else '?'}
