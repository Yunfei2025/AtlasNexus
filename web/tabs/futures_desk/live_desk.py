# -*- coding: utf-8 -*-
"""Futures Desk live monitor, without Dash: which products to show, their live rows, and the tickets / P&L built
from them. The Monitor tab (live_ui) and the phone app (web/services/mobile) both render from here, so the two
always show the same tickets.

Sizing inputs (capital, risk, stop, loss limit) are typed in Today and also saved to
input/futures_desk/desk_settings.json, so the server-side live runner (live_runner) sizes tickets like the
desktop does even when no browser is open."""

from __future__ import annotations

import json
import os

from settings import account
from futures.backtest.live_bars import NIGHT_END, china_now, fetch_live_bars, fetch_lock, fetch_night_bars
from . import approvals, manual_log
from .actions import FLATTEN_WARN_MIN, daily_actions, flatten_items, held_positions, product_actions, tf_minutes, your_pnl_cny
from .daily import daily_state, fetch_tail
from .monitor import is_night_day, live_state, night_led_state, night_state
from .pool import MAX_BOOK, select_book, size_position

SIZING_DEFAULTS = {'capital': 1000000, 'risk_pct': 0.25, 'stop_mult': 0.5, 'loss_limit': 1.0}   # as in Today's inputs
INTERVAL_CHOICES_MIN = (5, 10, 15)


def start_state(products, minutes):
    """The live-monitor state for a Start request, or (None, message) when the request is not valid."""
    products = [p for p in (products or []) if p]
    if not products:
        return None, "Pick at least one product to monitor live."
    if len(products) > MAX_BOOK:
        return None, f"Pick at most {MAX_BOOK} products (live data is fetched for these only)."
    if minutes not in INTERVAL_CHOICES_MIN:
        return None, "Refresh every 5, 10 or 15 minutes."
    return {'running': True, 'products': list(products), 'minutes': int(minutes),
            'started': china_now().strftime('%H:%M:%S')}, ''


def _settings_path():
    return approvals.account_desk_dir() / 'desk_settings.json'


def load_settings():
    """{'capital', 'risk_pct', 'stop_mult', 'loss_limit'} as last typed in Today (defaults where never saved)."""
    out = dict(SIZING_DEFAULTS)
    try:
        with open(_settings_path(), encoding='utf-8') as f:
            saved = json.load(f)
        out.update({k: float(saved[k]) for k in SIZING_DEFAULTS if valid_number(saved.get(k))})
    except (FileNotFoundError, ValueError, TypeError):
        pass
    return out


def save_settings(capital, risk_pct, stop_mult, loss_limit):
    """Store Today's sizing inputs (only when all four are valid). Returns True when the file changed."""
    vals = {'capital': capital, 'risk_pct': risk_pct, 'stop_mult': stop_mult, 'loss_limit': loss_limit}
    if not all(valid_number(v) for v in vals.values()):
        return False
    vals = {k: float(v) for k, v in vals.items()}
    if load_settings() == vals and os.path.exists(_settings_path()):
        return False
    path = str(_settings_path())
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump({**vals, 'saved_at': china_now().strftime('%Y-%m-%d %H:%M')}, f, indent=1)
    os.replace(path + '.tmp', path)
    return True


def valid_number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and v > 0


def live_choices():
    """[(product, label)] that can be monitored live: traded intraday approvals, then daily ones not halted. One
    entry per product (one fetch serves both), naming its intraday and its daily strategy."""
    intraday = {p: a['candidate'] for p, a in approvals.load_approved().items() if approvals.is_traded(a)}
    daily = {p: f"{a['candidate']} (daily{', paper' if a.get('status') == 'paper' else ''})"
             for p, a in approvals.load_approved_daily().items() if a.get('status', 'approved') != 'halted'}
    return [(p, f"{p} · " + ' + '.join(s for s in (intraday.get(p), daily.get(p)) if s))
            for p in {**intraday, **daily}]


def default_products(max_n):
    """Today's book (the default pick for ▶ Start live), limited to products that can be monitored."""
    valid = {p for p, _ in live_choices()}
    try:
        return [p for p in select_book()['chosen'] if p in valid][:max_n]
    except Exception:
        return []


def collect_rows(state, refetch=True):
    """(rows, fetch) for the live state. Running: the chosen products, with an incremental Wind fetch when
    `refetch`. Stopped: the book's products from the saved session (the finished day is fetched once when it is
    not on file yet). refetch=False only re-reads the files on disk. rows is None when a fetch is already going."""
    running = bool(state and state.get('running'))
    daily_members = []
    try:
        sel = select_book()
        daily_members = sel['daily'] + sel['paper_daily']   # paper ones: shown for monitoring, no tickets
    except Exception:
        sel = None
    if state and state.get('products'):
        products = list(state['products'])
    else:
        products = ((sel['chosen'] if sel else []) + [p for p in daily_members if sel and p not in sel['chosen']])
    if not products:
        return [], {}
    night_products = [p for p in products if p in NIGHT_END]
    if refetch and account.does_shared_work():   # otherwise show the bars the onshore server saved
        if not fetch_lock.acquire(blocking=False):   # a previous fetch is still going: skip this tick
            return None, None
        fetch_lock.release()
        fetch = fetch_live_bars(products, closed_only=not running)
        night_fetch = fetch_night_bars(night_products, closed_only=not running) if night_products else None
        for p in daily_members:   # the continuous series' tail (days the file lacks + today's forming bar)
            if p in approvals.load_approved_daily():
                tl = fetch_tail(p, closed_only=not running)
                if 'error' in tl:
                    fetch.setdefault('products', {})[f'{p} daily'] = {'error': tl['error']}
                elif tl.get('skipped') and running:
                    fetch['skipped'] = fetch.get('skipped') or f"{p} daily: {tl['skipped']}"
    else:
        fetch, night_fetch = {}, None
    if night_fetch:
        for p, v in (night_fetch.get('products') or {}).items():
            if 'error' in v:
                fetch.setdefault('products', {})[f'{p} night'] = v
        if night_fetch.get('skipped') and running:
            fetch['skipped'] = fetch.get('skipped') or f"night: {night_fetch['skipped']}"
    approved = traded_approvals()
    approved_daily = approvals.load_approved_daily()
    rows = []
    for p in products:
        if p in daily_members and p in approved_daily:
            try:
                rows.append({**daily_state(p, approved_daily[p]), 'paper': approved_daily[p].get('status') == 'paper'})
            except Exception as e:
                fetch.setdefault('products', {})[f'{p} daily'] = {'error': f'daily position failed: {e}'}
        try:
            r = ((night_led_state(p, approved[p]) if is_night_day(approved[p]) else None)
                 or live_state(p, approved[p])) if p in approved else None
        except Exception as e:
            fetch.setdefault('products', {})[p] = {'error': f'live position failed: {e}'}
            r = None
        if r:
            rows.append(r)
        if p in night_products and p in approved and not is_night_day(approved[p]):   # integrated ones trade the night
            try:
                n = night_state(p, approved[p])
            except Exception as e:
                fetch.setdefault('products', {})[f'{p} night'] = {'error': f'night position failed: {e}'}
                n = None
            if n:
                rows.append(n)
    return rows, fetch


def traded_approvals():
    return {p: a for p, a in approvals.load_approved().items() if approvals.is_traded(a)}   # paper: no tickets


def desk_data(rows, approved, capital, risk_pct, stop_mult, loss_limit, now=None):
    """Tickets, positions and P&L for the rendered rows:
    {'sized', 'sizing', 'actions_by_day', 'held', 'pnl', 'limit_cny', 'stored', 'clock'}."""
    now = now or china_now()
    sized = all(valid_number(v) for v in (capital, risk_pct, stop_mult, loss_limit))
    sizing, actions_by_day, last_px, bars = {}, {}, {}, set()
    for r in rows:
        if r.get('night') or r.get('paper'):   # night rows are display only; paper rows get no size and no tickets
            continue
        p = r['product']
        key = r.get('key', p)   # a product can have an intraday and a daily row: they are sized separately
        rec = {} if r.get('daily') else approved.get(p, {})
        if sized:
            try:
                sizing[key] = size_position(p, rec.get('exits'), r['last_px'], capital, risk_pct, stop_mult)
            except Exception:
                sizing[key] = None
        day = f"{r['day']:%Y-%m-%d}"
        log = manual_log.load_log(day)
        naive_now = now.replace(tzinfo=None) if hasattr(now, 'tzinfo') else now
        actions_by_day.setdefault(day, []).extend(
            (daily_actions(r, sizing.get(key), log, now=naive_now) if r.get('fresh', True) else []) if r.get('daily')
            else product_actions(r, sizing.get(key), log, now=naive_now))
        if not r.get('daily'):
            last_px[p] = r['last_px']
            if not r.get('closed'):
                bars.add(tf_minutes(r['candidate']))
    all_acts = [a for lst in actions_by_day.values() for a in lst]
    intraday = [a for a in all_acts if not a.get('daily')]   # daily positions are held overnight: no flatten, no day P&L
    held = held_positions(intraday)
    pnl = your_pnl_cny(intraday, last_px)
    stored = {p: a.get('status') for p, a in approved.items()}
    stored.update({f'{p}|1D': a.get('status') for p, a in approvals.load_approved_daily().items()})
    clock = {
        'flatten': flatten_items(held), 'warn_min': FLATTEN_WARN_MIN, 'bars': sorted(bars),
        'night_ends': sorted({NIGHT_END[r['product']] for r in rows if r.get('session') == 'night+day' and r['product'] in NIGHT_END}),
        'pending': [{'key': a['key'], 'text': a['ticket']} for a in all_acts if a['state'] == 'pending'],
    }
    return {'sized': sized, 'sizing': sizing, 'actions_by_day': actions_by_day, 'held': held, 'pnl': pnl,
            'limit_cny': capital * loss_limit / 100 if sized else 0.0, 'stored': stored, 'clock': clock}
