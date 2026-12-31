# -*- coding: utf-8 -*-
"""Open backtest positions for every spread type (the scanner only finds NEW entries).

The Candidates scan asks "would the backtest enter today?". A name entered a few days
ago whose signal has since faded below the entry gate (e.g. NCDRepo7d-1y: entered
2026-12-14 at z=-2.5, -0.85 today) drops off that list while the backtest still holds it.
This module runs the same single-instrument backtest the Individual panel uses over the
tradable universe and returns the names it is in today.

~0.25s per instrument, ~700 names, so the sweep runs in a background thread and results
are cached per (spread_type, ID), valid while the latest data date and the saved-params
file are unchanged. Core (TenorSpread seed) names are handled by core_positions.py.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Iterable, Optional

import pandas as pd

from .backtest_state import latest_position, run_instrument_backtest, short_allowed

logger = logging.getLogger(__name__)

# Spread types whose Candidates rows come from the backtest itself, not the scanner's own
# signal (user 2026-12-18, option B): the scanner's composite z differed from the engine's
# (TenorSpread: carry in annual not 3m units and no XsYs sign flip; SwapSpread: preset
# weights and the 80d lookback), so these rows are the names the backtest holds or is
# entering today and can still be entered.
BACKTEST_DRIVEN_TYPES = ('TenorSpread', 'SwapSpread')

_LOCK = threading.Lock()
# key (spread_type, ID) -> (signature, row dict | None)   None = checked, not held
_CACHE: dict = {}
_STATE = {'running': False, 'done': 0, 'total': 0}


def _signature(snap: dict) -> tuple:
    dates = []
    for v in snap.values():
        if isinstance(v, pd.DataFrame) and 'close_date' in v.columns:
            d = pd.to_datetime(v['close_date'], errors='coerce').max()
            if pd.notna(d):
                dates.append(d)
    try:
        from settings.paths import DIR_INPUT
        p = os.path.join(DIR_INPUT, 'alpha_params', 'saved_alpha_state.pkl')
        mt = os.path.getmtime(p) if os.path.exists(p) else 0.0
    except Exception:
        mt = 0.0
    return (str(max(dates)) if dates else '', mt)


def _universe(snap: dict, categories: Optional[Iterable[str]], skip: set) -> list[dict]:
    from curves.refreshers.alpha_candidates import is_swapspread_liquid
    from settings.liquidity import is_tradable
    allowed = set(categories) if categories else None
    out, seen = [], set()
    for frame in snap.values():
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            continue
        for inst, r in frame.iterrows():
            stype = str(r.get('spread_type', '') or '')
            cat = str(r.get('category', '') or '')
            inst = str(inst)
            key = (stype, inst)
            if not stype or key in seen or key in skip:
                continue
            if allowed is not None and cat not in allowed:
                continue
            try:
                if not is_tradable(stype, inst):
                    continue
                if stype == 'SwapSpread' and not is_swapspread_liquid(inst):
                    continue
            except Exception:
                continue
            seen.add(key)
            # Backtest-driven types first, so their Candidates rows are ready soonest.
            prio = 0 if stype in BACKTEST_DRIVEN_TYPES else 1
            row = {k: (None if pd.isna(v) else v) for k, v in r.to_dict().items()
                   if not isinstance(v, (list, dict, pd.Series, pd.DataFrame))}
            row.update({'ID': inst, 'instrument': inst, 'spread_type': stype, 'category': cat})
            out.append((prio, row))
    return [r for _, r in sorted(out, key=lambda x: x[0])]


def _check_one(row: dict) -> Optional[dict]:
    res = run_instrument_backtest(row['spread_type'], row['ID'])
    state = None if res is None else latest_position(res)
    if state not in ('BUY', 'SELL'):
        return None
    ot = res.get('open_trade') or {}
    style = str(ot.get('style', '')).lower()
    ed = ot.get('entry_date')
    # Do-not-cross rule (Phase 2c, user 2026-12-03): a late entry is only worth taking while the
    # carry-adjusted signal is still beyond HALF the entry threshold, on the trade's side
    # (LONG = negative signal). MR trades only; the trend router is disabled book-wide.
    sig_now, entry_z = None, None
    try:
        cs = res.get('composite_signal_ts')
        sig_now = float(cs.dropna().iloc[-1])
        entry_z = float(res.get('entry_z'))
    except Exception:
        pass
    side = 1.0 if state == 'SELL' else -1.0
    enterable = bool(style == 'mr' and sig_now is not None and entry_z
                     and side * sig_now >= 0.5 * entry_z)
    status = str(ot.get('status', '') or '').upper()
    z_eng = None
    try:
        z_eng = float(res.get('zscore_ts').dropna().iloc[-1])
    except Exception:
        pass
    # Engine frame: LONG (= BUY) on a negative signal. Scanner/card frame: BUY on a positive one.
    return {**row, 'direction': state, 'held': True, 'status': status,
            'new': status == 'ENTRY PENDING',
            'Zscore_bt': None if z_eng is None else -z_eng,
            'composite_bt': None if sig_now is None else -sig_now,
            'signal_now': sig_now, 'entry_z_thd': entry_z, 'enterable': enterable,
            'regime': 'momentum' if style == 'trend' else 'mean-reverting' if style == 'mr' else row.get('regime', ''),
            'entry_date': None if ed is None else str(pd.Timestamp(ed).date()),
            'days_held': ot.get('days_held'), 'open_pnl': ot.get('pnl_open'),
            'entry_z_bt': ot.get('entry_z')}


def _worker(todo: list, sig: tuple) -> None:
    try:
        for row in todo:
            try:
                held = _check_one(row)
            except Exception:
                logger.exception("held-position check failed for %s", row.get('ID'))
                held = None
            with _LOCK:
                _CACHE[(row['spread_type'], row['ID'])] = (sig, held)
                _STATE['done'] += 1
    finally:
        with _LOCK:
            _STATE['running'] = False


def get_sweep_status() -> dict:
    """{'running', 'done', 'total'} of the background sweep, without starting one."""
    with _LOCK:
        return dict(_STATE)


def get_open_backtest_positions(snap: dict, categories: Optional[Iterable[str]] = None,
                                skip: Optional[set] = None, wait: bool = False,
                                only_enterable: bool = True) -> tuple[list[dict], dict]:
    """Return ``(held_rows, status)`` for the tradable universe in ``categories``.

    ``skip``: {(spread_type, ID)} handled elsewhere (Core book). Names not yet checked
    are computed in a background thread (or inline when ``wait``); ``status`` carries
    ``{'running', 'done', 'total', 'pending'}`` so the UI can say the list is partial.
    """
    sig = _signature(snap)
    uni = _universe(snap, categories, skip or set())
    with _LOCK:
        todo = [r for r in uni
                if _CACHE.get((r['spread_type'], r['ID']), (None, None))[0] != sig]
        start = bool(todo) and not _STATE['running']
        if start:
            _STATE.update(running=True, done=0, total=len(todo))
    if start:
        if wait:
            _worker(todo, sig)
        else:
            threading.Thread(target=_worker, args=(todo, sig), daemon=True, name='alpha-held-sweep').start()
    with _LOCK:
        rows, pending = [], 0
        for r in uni:
            hit = _CACHE.get((r['spread_type'], r['ID']))
            if hit is None or hit[0] != sig:
                pending += 1
            elif hit[1] is not None:
                rows.append(dict(hit[1]))
        status = {'running': _STATE['running'], 'done': _STATE['done'],
                  'total': _STATE['total'], 'pending': pending}
    status['held_total'] = len(rows)
    rows = [r for r in rows
            if not (r['direction'] == 'SELL' and not short_allowed(r['ID']))
            and (r.get('enterable') or not only_enterable)]
    return rows, status
