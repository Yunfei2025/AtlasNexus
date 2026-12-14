# -*- coding: utf-8 -*-
"""AtlasNexus Mobile: the home-screen web app for an iPhone at /m on the daily console (port 8080).

  GET  /m                   the app (web/mobile/index.html)
  GET  /m/api/snapshot      desk + positions + alerts as one JSON
  POST /m/api/start         {products: [...], minutes: 5|10|15}   ▶ Start live (the same loop as the Monitor tab)
  POST /m/api/stop                                                 ■ Stop
  POST /m/api/refresh                                              fetch now (running only)
  POST /m/api/done          {day, key, done, lots, px, dir}        tick a ticket Done
  POST /m/api/fill          {day, key, fill, px, dir}              your fill price

No access code by default (the user's choice 2026-12-14): anyone with the link can use /m. Put
"require_token": true in mobile.json to ask for the token again (header X-Token). The token and the optional Bark
key for phone alerts are kept on this computer only in ~/.atlasnexus/mobile.json (created with a fresh token on first start), never in
input/ (pushed to git) or the repo:
  {"token": "...", "bark_key": "", "bark_server": "https://api.day.app", "app_url": ""}
app_url is the link a push opens; empty means this computer's tunnel (PUBLIC_URLS: anmac on a Mac, anwin on
Windows). Token, Bark key and the phone's saved login are per computer.

Read-only besides those five actions: research, approvals, parameters and EOD stay on the desktop."""

from __future__ import annotations

import hmac
import json
import logging
import math
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

PROJECT_ROOT = Path(__file__).resolve().parents[2]
MOBILE_DIR = PROJECT_ROOT / 'web' / 'mobile'   # outside web/assets: Dash would load its JS into every page
CONFIG_PATH = Path(os.environ.get('FI_MOBILE_CONFIG', Path.home() / '.atlasnexus' / 'mobile.json'))
PUBLIC_URLS = {'darwin': 'https://anmac.mayunfei.org/m',   # the tunnel START_mac.command runs
               'win32': 'https://anwin.mayunfei.org/m'}    # the tunnel START_win.bat runs
STOPPED_CACHE_S = 60      # stopped: re-read the saved session at most this often
HEALTH_CACHE_S = 1800     # strategy health (forward statuses) changes slowly


# ── config ───────────────────────────────────────────────────────────────────────────────────────────────────
def load_config():
    """The machine-local config; a token is created on first use."""
    try:
        with open(CONFIG_PATH, encoding='utf-8-sig') as f:   # Notepad / PowerShell add a BOM
            cfg = json.load(f)
    except (FileNotFoundError, ValueError):
        cfg = {}
    if not cfg.get('token'):
        cfg = {'bark_key': '', 'bark_server': 'https://api.day.app', 'app_url': '', **cfg,
               'token': secrets.token_urlsafe(24)}
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with open(CONFIG_PATH, 'w', encoding='utf-8') as f:
            json.dump(cfg, f, indent=1)
        try:
            os.chmod(CONFIG_PATH, 0o600)
        except OSError:
            pass
    return cfg


def public_url(cfg):
    """This computer's iPhone link: app_url from the config, else the tunnel for this operating system."""
    return cfg.get('app_url') or PUBLIC_URLS.get(sys.platform)


def _authorised(req, cfg):
    if not cfg.get('require_token'):
        return True
    tok = req.headers.get('X-Token') or ''
    return bool(tok) and hmac.compare_digest(tok.strip().encode(), str(cfg['token']).strip().encode())


# ── JSON helpers ─────────────────────────────────────────────────────────────────────────────────────────────
def _j(v):
    """A value fit for JSON: timestamps as 'YYYY-MM-DD HH:MM', NaN / inf as None, numpy scalars as Python."""
    if v is None or isinstance(v, (str, bool)):
        return v
    if isinstance(v, (pd.Timestamp,)) or hasattr(v, 'strftime'):
        return v.strftime('%Y-%m-%d %H:%M')
    if hasattr(v, 'item') and not isinstance(v, (list, dict)):
        try:
            v = v.item()
        except Exception:
            return str(v)
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, int):
        return v
    if isinstance(v, dict):
        return {str(k): _j(x) for k, x in v.items()}
    if isinstance(v, (list, tuple, set)):
        return [_j(x) for x in v]
    return str(v)


def _hm(t):
    return t.strftime('%H:%M') if t is not None and hasattr(t, 'strftime') else None


# ── desk ─────────────────────────────────────────────────────────────────────────────────────────────────────
class _Cache:
    def __init__(self):
        self.lock = threading.Lock()
        self.stopped = (None, 0.0)     # (rows, fetch), monotonic time
        self.health = ({}, 0.0)


_cache = _Cache()


def _health():
    from web.tabs.futures_desk.monitor import monitor_rows
    h, at = _cache.health
    if time.monotonic() - at > HEALTH_CACHE_S or not at:
        try:
            h = {r['key']: r['assessment']['status'] for r in monitor_rows() if 'assessment' in r}
        except Exception as e:
            logger.warning("mobile: strategy health unavailable: %s", e)
            h = {}
        _cache.health = (h, time.monotonic())
    return h


def _rows(runner):
    """(rows, fetch, as_of) the phone shows: the running loop's last fetch, else the saved session (no Wind)."""
    from web.tabs.futures_desk.live_desk import collect_rows
    st = runner.state()
    if st.get('running'):
        rows, fetch, at = runner.latest()
        return rows, fetch, at
    (cached, at) = _cache.stopped
    if cached is None or time.monotonic() - at > STOPPED_CACHE_S:
        rows, fetch = collect_rows({'running': False, 'products': st.get('products') or []}, refetch=False)
        cached = (rows or [], fetch or {})
        _cache.stopped = (cached, time.monotonic())
    return cached[0], cached[1], None


def _closes(bars, n=90):
    """Today's closes for the sparkline (at most n points)."""
    try:
        c = bars['close'].dropna()
    except Exception:
        return []
    if len(c) > n:
        pos = list(range(0, len(c), int(math.ceil(len(c) / n))))
        if pos[-1] != len(c) - 1:
            pos.append(len(c) - 1)   # always end on the latest close
        c = c.iloc[pos]
    return [[t.strftime('%H:%M'), float(v)] for t, v in c.items()]


def _px(v, product):
    from web.tabs.futures_desk.contracts import price_fmt
    try:
        return price_fmt(None if v is None or (isinstance(v, float) and not math.isfinite(v)) else float(v), product)
    except Exception:
        return '—'


def _action(day, a):
    p = a['product']
    return {
        'signal_s': _px(a.get('signal_px'), p), 'stop_s': _px(a.get('stop'), p), 'target_s': _px(a.get('target'), p),
        'fill_s': _px(a.get('fill'), p) if a.get('fill') is not None else None,
        'day': day, 'key': a['key'], 'product': a['product'], 'contract': a['contract'], 'kind': a['kind'],
        'state': a['state'], 'daily': bool(a.get('daily')), 'direction': int(a['direction']), 'lots': int(a['lots']),
        'ticket': a['ticket'], 'time': _hm(a.get('time')), 'final_at': _hm(a.get('final_at')),
        'signal_px': _j(a.get('signal_px')), 'limit': _j(a.get('limit')), 'stop': _j(a.get('stop')),
        'target': _j(a.get('target')), 'fill': _j(a.get('fill')), 'done_at': a.get('done_at'),
        'warn': a.get('warn'), 'drift_ticks': _j(a.get('drift_ticks')), 'slip_ticks': _j(a.get('slip_ticks')),
    }


def desk_snapshot(runner):
    from futures.backtest.live_bars import china_now
    from web.tabs.futures_desk.live_desk import (
        default_products, desk_data, live_choices, load_settings, traded_approvals,
    )
    from web.tabs.futures_desk.pool import CONTRACT_MULTIPLIER, MAX_BOOK
    now = china_now()
    status = runner.status()
    rows, fetch, _at = _rows(runner)
    s = load_settings()
    approved = traded_approvals()
    rows = rows or []
    d = desk_data(rows, approved, s['capital'], s['risk_pct'], s['stop_mult'], s['loss_limit'], now=now)
    health = _health()
    out_rows = []
    for r in rows:
        key = r.get('key', r['product'])
        sz = d['sizing'].get(key)
        lots = sz['lots'] if sz else None
        pnl_cny = (r['day_return'] * lots * r['last_px'] * CONTRACT_MULTIPLIER.get(r['product'], 0)
                   if lots and not r.get('night') else None)
        g = r.get('gap')
        out_rows.append({
            'key': key, 'product': r['product'], 'candidate': r['candidate'], 'contract': r['contract'],
            'night': bool(r.get('night')), 'daily': bool(r.get('daily')), 'paper': bool(r.get('paper')),
            'session': r.get('session'), 'held': _j(r.get('held')),
            'position': int(r['position']), 'since': _hm(r.get('since')), 'last': _j(r['last_px']),
            'entry': _j(r.get('entry_px')), 'stop': _j(r.get('stop_px')), 'target': _j(r.get('target_px')),
            'lots': lots, 'day_return': _j(r['day_return']), 'pnl_cny': _j(pnl_cny),
            'round_trips': _j(r.get('round_trips')), 'as_of': _hm(r.get('as_of')),
            'fetched_at': _j(r.get('fetched_at')), 'day': _j(r.get('day')), 'closed': bool(r.get('closed')),
            'exited_at': _hm(r.get('exited_at')),
            'gap': ({'last': _j(g['last']), 'missing': [_j(x) for x in g['missing']]} if g else None),
            'health': None if r.get('night') else (health.get(key) or d['stored'].get(key)),
            'closes': _closes(r.get('bars')),
            'last_s': _px(r['last_px'], r['product']), 'entry_s': _px(r.get('entry_px'), r['product']),
            'stop_s': _px(r.get('stop_px'), r['product']), 'target_s': _px(r.get('target_px'), r['product']),
        })
    acts = [(day, a) for day, lst in d['actions_by_day'].items() for a in lst]
    todo = sorted([x for x in acts if x[1]['state'] in ('pending', 'forming')], key=lambda x: x[1]['time'])
    rest = sorted([x for x in acts if x[1]['state'] in ('done', 'missed', 'unsized')], key=lambda x: x[1]['time'],
                  reverse=True)
    notes = []
    if fetch and fetch.get('skipped') and status.get('running'):
        notes.append({'level': 'warn', 'text': f"Not fetched: {fetch['skipped']}."})
    for p, v in ((fetch or {}).get('products') or {}).items():
        if 'error' in v:
            notes.append({'level': 'error', 'text': f"{p}: {v['error']}"})
    if not d['sized']:
        notes.append({'level': 'error', 'text': "Set capital, risk, stop and loss limit in Today to size tickets."})
    return {
        'now': now.strftime('%Y-%m-%d %H:%M:%S'),
        'status': _j(status),
        'settings': s,
        'choices': [{'value': p, 'label': lbl} for p, lbl in live_choices()],
        'default_products': default_products(MAX_BOOK), 'max_products': MAX_BOOK,
        'pnl': _j(d['pnl']), 'limit_cny': _j(d['limit_cny']),
        'held': [{'product': p, **_j(h)} for p, h in d['held'].items()],
        'flatten': _j(d['clock']['flatten']),
        'todo': [_action(day, a) for day, a in todo],
        'log': [_action(day, a) for day, a in rest],
        'rows': out_rows, 'notes': notes,
    }


# ── positions (saved books, as of their last save) ───────────────────────────────────────────────────────────
def _read_parquet(path, cols):
    try:
        df = pd.read_parquet(path)
    except Exception:
        return None, None
    ts = df['_timestamp'].dropna().astype(str).max() if '_timestamp' in df else None
    keep = [c for c in cols if c in df.columns]
    return [{c: _j(r[c]) for c in keep} for _, r in df[keep].iterrows()], (ts[:16].replace('T', ' ') if ts else None)


def positions_snapshot():
    from settings.paths import DIR_INPUT
    alpha, alpha_at = _read_parquet(DIR_INPUT / 'summary_alpha_display.parquet', [
        'ID', 'Spread Type', 'Style', 'Direction', 'Open date', 'Open price (bp)', 'Close Price (bp)', 'MTM spd (bp)',
        'Z-Score', 'Stop (bp)', 'Target (bp)', 'Progress', 'DV01 (k CNY/bp)', 'MtM Value (MM CNY)',
        'MtM Carry (MM CNY)', 'Capital (MM CNY)', 'Weight (%)'])
    beta, beta_at = _read_parquet(DIR_INPUT / 'summary_beta_portfolio.parquet', [
        'Asset Type', 'Universe', 'Asset Name', 'Instrument', 'Duration', 'Capital (CNY)', 'DV01 (MM CNY)',
        'Weight (%)'])
    tickets = []
    try:
        with open(DIR_INPUT / 'ticket_book.json', encoding='utf-8') as f:
            book = json.load(f)
        tickets = [{'code': c, 'holding': _j(v.get('holding')), 'override': v.get('override')}
                   for c, v in sorted(book.items()) if isinstance(v, dict) and v.get('holding')]
    except Exception:
        pass
    return {'alpha': alpha or [], 'alpha_at': alpha_at, 'beta': beta or [], 'beta_at': beta_at, 'tickets': tickets}


# ── risk (the desktop Risk subtab's charts) ──────────────────────────────────────────────────────────────────
RISK_BOOKS = ('mixed', 'beta', 'alpha')
RISK_VIEWS = ('net', 'gross', 'substitute')


def _fig(fig):
    """A Plotly figure as plain JSON for Plotly.js on the phone."""
    import plotly.io as pio
    return json.loads(pio.to_json(fig, validate=False))


def risk_snapshot(book='mixed', pos_view='net', dv01_view='net'):
    """KPIs, the position and DV01 charts for one book / view, the factor chart (stored Beta book) and the
    short substitutions: the same functions as the desktop Risk subtab (risk_figures, build_kpi_cards)."""
    from web.tabs.risk.beta_factor_risk import stored_beta_factor_risk
    from web.tabs.risk.charts import build_factor_risk_fig, build_kpi_cards
    from web.tabs.risk.dashboard import build_risk_positions, risk_figures
    book = book if book in RISK_BOOKS else 'mixed'
    pos_view = pos_view if pos_view in RISK_VIEWS else 'net'
    dv01_view = dv01_view if dv01_view in RISK_VIEWS else 'net'
    pos = build_risk_positions()
    out = {'book': book, 'pos_view': pos_view, 'dv01_view': dv01_view,
           'n_beta': len(pos['beta_rows']), 'n_alpha': len(pos['alpha_rows'])}
    if not pos['beta_rows'] and not pos['alpha_rows']:
        out['empty'] = "No positions found: run analysis (Beta) or optimization (Alpha) on the desk first."
        return out
    figs = risk_figures(pos, book, pos_view, book, dv01_view)
    try:
        factor_df = stored_beta_factor_risk()
    except Exception:
        factor_df = None
    out['kpis'] = _j(build_kpi_cards(pos['net_pos'], pos['kt_grid'], pos['tenor_order'], pos['kt_split'],
                                     alpha_margin=pos['alpha_margin']))
    out['netpos'] = _fig(figs['netpos'])
    out['dv01'] = _fig(figs['dv01'])
    out['factor'] = _fig(build_factor_risk_fig(factor_df))
    out['subs'] = [{'code': r['code'], 'bond': r.get('bond'), 'net_mm': _j(r['net_mm']), 'dv01': _j(r['dv01']),
                    'note': r.get('note'),
                    'substitutes': [{'code': x['code'], 'notional_mm': _j(x['notional_mm']), 'dv01': _j(x['dv01'])}
                                    for x in r['substitutes']]} for r in figs['subs']]
    return out


def plotly_js_path():
    import plotly
    return Path(plotly.__file__).parent / 'package_data' / 'plotly.min.js'


def plotly_js_name():
    import plotly
    return f'plotly-{plotly.__version__}.min.js'   # versioned: the phone may cache it for good


# ── routes ───────────────────────────────────────────────────────────────────────────────────────────────────
def register_mobile(server):
    """Add the /m routes to the daily console's Flask server and hook the alerts onto the live loop."""
    from flask import abort, jsonify, request, send_from_directory

    from web.tabs.futures_desk import manual_log
    from web.tabs.futures_desk.alerts import DeskAlerts, bark_push
    from web.tabs.futures_desk.live_runner import runner

    if getattr(server, '_atlasnexus_mobile', False):
        return
    server._atlasnexus_mobile = True
    cfg = load_config()
    push = bark_push(cfg['bark_key'], cfg.get('bark_server') or 'https://api.day.app', public_url(cfg)) \
        if cfg.get('bark_key') else None
    alerts = DeskAlerts(push=push)
    runner.listeners.append(alerts)
    try:
        from web.tabs.risk import borrow_alerts
        borrow_alerts.start(alerts)
    except Exception:
        logger.exception("borrow alerts not started")
    logger.info("Mobile app at %s (access code %s; config %s; Bark alerts %s)", public_url(cfg) or '/m',
                'required' if cfg.get('require_token') else 'off', CONFIG_PATH,
                'on' if push else 'off')

    def guard():
        if not _authorised(request, load_config()):
            abort(401)

    @server.route('/m')
    @server.route('/m/')
    def _m_index():
        return send_from_directory(str(MOBILE_DIR), 'index.html')

    @server.route('/m/vendor/<name>')
    def _m_vendor(name):
        if name != plotly_js_name():
            abort(404)
        resp = send_from_directory(str(plotly_js_path().parent), 'plotly.min.js', mimetype='application/javascript')
        resp.headers['X-AN-Cache'] = 'immutable'   # the console's no-cache hook keeps this cacheable
        return resp

    @server.route('/m/api/risk')
    def _m_risk():
        guard()
        try:
            out = risk_snapshot(request.args.get('book', 'mixed'), request.args.get('pos', 'net'),
                                request.args.get('dv01', 'net'))
        except Exception as e:
            logger.exception("mobile risk snapshot failed")
            return jsonify({'error': str(e)}), 500
        out['plotly'] = f'/m/vendor/{plotly_js_name()}'
        return jsonify(out)

    @server.route('/m/<path:name>')
    def _m_static(name):
        if name.startswith('api/') or name not in {'manifest.json', 'icon-180.png', 'icon-512.png'}:
            abort(404)
        return send_from_directory(str(MOBILE_DIR), name)

    @server.route('/m/api/snapshot')
    def _m_snapshot():
        guard()
        out = {'alerts': alerts.recent(60), 'bark': bool(push)}
        try:
            out['desk'] = desk_snapshot(runner)
        except Exception as e:
            logger.exception("mobile desk snapshot failed")
            out['desk_error'] = str(e)
        try:
            out['positions'] = positions_snapshot()
        except Exception as e:
            out['positions_error'] = str(e)
        return jsonify(_j(out))

    @server.route('/m/api/start', methods=['POST'])
    def _m_start():
        guard()
        body = request.get_json(silent=True) or {}
        try:
            minutes = int(body.get('minutes'))
        except (TypeError, ValueError):
            minutes = None
        ok, msg = runner.start(body.get('products') or [], minutes, by='phone')
        return jsonify({'ok': ok, 'message': msg}), (200 if ok else 400)

    @server.route('/m/api/stop', methods=['POST'])
    def _m_stop():
        guard()
        return jsonify({'ok': True, 'message': runner.stop(by='phone')})

    @server.route('/m/api/refresh', methods=['POST'])
    def _m_refresh():
        guard()
        runner.refresh_now()
        _cache.stopped = (None, 0.0)
        return jsonify({'ok': True})

    def _ticket_args(body):
        day, key = str(body.get('day') or ''), str(body.get('key') or '')
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day) or not key or len(key) > 80:
            abort(400)
        px = body.get('px')
        direction = body.get('dir')
        return day, key, (float(px) if isinstance(px, (int, float)) and px > 0 else None), \
            (int(direction) if direction in (1, -1) else None)

    @server.route('/m/api/done', methods=['POST'])
    def _m_done():
        guard()
        body = request.get_json(silent=True) or {}
        day, key, px, direction = _ticket_args(body)
        lots = body.get('lots')
        manual_log.set_done(day, key, bool(body.get('done')), lots=int(lots) if isinstance(lots, int) else None,
                            signal_px=px, direction=direction)
        runner.touch()
        return jsonify({'ok': True})

    @server.route('/m/api/fill', methods=['POST'])
    def _m_fill():
        guard()
        body = request.get_json(silent=True) or {}
        day, key, px, direction = _ticket_args(body)
        val = body.get('fill')
        fill = float(val) if isinstance(val, (int, float)) and not isinstance(val, bool) and val > 0 else None
        manual_log.set_fill(day, key, fill, signal_px=px, direction=direction)
        runner.touch()
        return jsonify({'ok': True})


if __name__ == '__main__':      # python -m web.services.mobile: this computer's access code
    _cfg = load_config()
    print(f"Access code : {_cfg['token']}")
    print(f"iPhone link : {public_url(_cfg) or '/m'}?t={_cfg['token']}")
    print(f"Saved in    : {CONFIG_PATH}")
