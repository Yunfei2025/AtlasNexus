# -*- coding: utf-8 -*-
"""The phone app's server side: the live loop (live_runner), the alerts and the /m API. No Wind, no market data."""

import json
import time
from datetime import datetime

import pandas as pd
import pytest

from web.services import mobile
from web.tabs.futures_desk import alerts as fd_alerts
from web.tabs.futures_desk.live_runner import LiveRunner


def _wait(cond, timeout=5.0):
    t = time.time()
    while time.time() - t < timeout:
        if cond():
            return True
        time.sleep(0.02)
    return False


def _row(product='AU'):
    return {'product': product, 'contract': 'AU2612', 'candidate': 'SAR@30min', 'last_px': 800.0, 'position': 1,
            'day': pd.Timestamp('2026-12-04'), 'closed': False, 'exited_at': None, 'day_return': 0.001}


def test_runner_is_manual_fetches_on_start_and_forgets_on_stop():
    calls = []

    def collect(state, refetch=True):
        calls.append((tuple(state['products']), refetch))
        return [_row()], {'products': {}}

    r = LiveRunner(collect=collect)
    assert not r.running and r.latest()[0] is None and calls == []          # never starts by itself
    ok, msg = r.start([], 10)
    assert not ok and 'at least one' in msg
    ok, _ = r.start(['AU'], 10, by='phone')
    assert ok and r.running and r.state()['by'] == 'phone'
    assert _wait(lambda: r.latest()[0] is not None)
    assert calls[0] == (('AU',), True) and r.status()['last_fetch']
    s0 = r.state()['stamp']
    r.touch()
    assert r.state()['stamp'] == s0 + 1
    r.stop(by='desktop')
    assert not r.running and _wait(lambda: r.latest()[0] is None)
    assert _wait(lambda: r._thread is None)


def test_runner_survives_a_failing_fetch():
    def collect(state, refetch=True):
        raise RuntimeError('wind down')

    r = LiveRunner(collect=collect)
    r.start(['AU'], 5)
    assert _wait(lambda: r.status()['error'])
    assert 'wind down' in r.status()['error'] and r.running
    r.stop()


class _FakeRunner:
    def __init__(self, running=True, rows=None, fetch=None, stamp=1, stale=False, error=None, by='desktop'):
        self.st = {'running': running, 'products': ['AU'], 'minutes': 10, 'stamp': stamp, 'stale': stale,
                   'error': error, 'by': by, 'last_fetch': '10:00:00'}
        self.rows, self.fetch = rows, fetch or {}

    def status(self):
        return dict(self.st)

    def latest(self):
        return self.rows, self.fetch, None


def _desk(actions=(), pnl=0.0, held=None):
    return {'sized': True, 'sizing': {}, 'actions_by_day': {'2026-12-04': list(actions)}, 'held': held or {},
            'pnl': pnl, 'limit_cny': 10000.0, 'stored': {}, 'clock': {}}


def _pending(key='AU|10:30|open'):
    return {'key': key, 'product': 'AU', 'kind': 'open', 'state': 'pending', 'ticket': 'AU2612 · BUY OPEN · 2 lots',
            'stop': 795.0, 'target': None}


def test_alerts_push_each_ticket_once_and_remember_it(tmp_path, monkeypatch):
    pushed = []
    now = datetime(2026, 12, 4, 10, 31)
    monkeypatch.setattr(fd_alerts, 'desk_data', lambda *a, **k: _desk([_pending()], pnl=-6000.0))
    al = fd_alerts.DeskAlerts(push=lambda t, b, lvl: pushed.append((t, b, lvl)), base_dir=tmp_path,
                              clock=lambda: now, settings=lambda: {'capital': 1e6, 'risk_pct': .25, 'stop_mult': .5, 'loss_limit': 1.},
                              approved=lambda: {})
    runner = _FakeRunner(rows=[_row()])
    al(runner)
    titles = [p[0] for p in pushed]
    assert 'OPEN AU' in titles and 'Loss limit 50% used' in titles and 'Loss limit 100% used' not in titles
    assert 'stop 795' in next(b for t, b, _ in pushed if t == 'OPEN AU')
    n = len(pushed)
    al(runner)
    assert len(pushed) == n                                                  # once per day
    al2 = fd_alerts.DeskAlerts(push=lambda t, b, lvl: pushed.append(t), base_dir=tmp_path, clock=lambda: now,
                               settings=al._settings, approved=lambda: {})
    al2(runner)
    assert len(pushed) == n                                                  # survives a restart
    assert 'OPEN AU' in [a['title'] for a in al2.recent()]                    # the Alerts tab reads the saved day


def test_alerts_flatten_stale_errors_and_phone_start_not_pushed(tmp_path, monkeypatch):
    pushed = []
    now = datetime(2026, 12, 4, 14, 52)
    monkeypatch.setattr(fd_alerts, 'desk_data', lambda *a, **k: _desk(held={'AU': {'direction': 1, 'lots': 2, 'contract': 'AU2612'}}))
    al = fd_alerts.DeskAlerts(push=lambda t, b, lvl: pushed.append(t), base_dir=tmp_path, clock=lambda: now,
                              settings=lambda: {'capital': 1e6, 'risk_pct': .25, 'stop_mult': .5, 'loss_limit': 1.},
                              approved=lambda: {})
    al(_FakeRunner(running=False))
    r = _FakeRunner(rows=[{**_row(), 'exited_at': pd.Timestamp('2026-12-04 14:40')}], stale=True, stamp=2, by='phone',
                    fetch={'products': {'AG': {'error': 'no bars'}}})
    al(r)
    assert 'Live monitor started' not in pushed                              # you pressed it yourself
    assert 'Live monitor started' in [a['title'] for a in al.recent()]
    assert {'Flatten AU before 15:00', 'Live feed stalled', 'AG: data problem', 'AU: stop / target hit'} <= set(pushed)


def test_settings_round_trip(tmp_path, monkeypatch):
    from web.tabs.futures_desk import approvals, live_desk
    monkeypatch.setattr(approvals, 'DESK_DIR', tmp_path)
    assert live_desk.load_settings() == live_desk.SIZING_DEFAULTS
    assert live_desk.save_settings(2e6, 0.3, 0.5, 1.5) is True
    assert live_desk.save_settings(2e6, 0.3, 0.5, 1.5) is False              # unchanged: no write
    assert live_desk.save_settings(None, 0.3, 0.5, 1.5) is False
    assert live_desk.load_settings() == {'capital': 2e6, 'risk_pct': 0.3, 'stop_mult': 0.5, 'loss_limit': 1.5}


@pytest.fixture
def client(tmp_path, monkeypatch):
    from flask import Flask
    from web.services import mobile
    from web.tabs.futures_desk import live_runner, manual_log, approvals
    monkeypatch.setattr(mobile, 'CONFIG_PATH', tmp_path / 'mobile.json')
    monkeypatch.setattr(fd_alerts, 'LIVE_DIR', tmp_path)
    monkeypatch.setattr(approvals, 'DESK_DIR', tmp_path)
    fake = LiveRunner(collect=lambda state, refetch=True: ([], {}))
    monkeypatch.setattr(live_runner, 'runner', fake)
    monkeypatch.setattr(mobile, 'desk_snapshot', lambda runner: {'status': runner.status()})
    monkeypatch.setattr(mobile, 'positions_snapshot', lambda: {'alpha': [], 'beta': [], 'tickets': []})
    app = Flask(__name__)
    mobile.register_mobile(app)
    cfg = mobile.load_config()
    tok = cfg['token']
    mobile.CONFIG_PATH.write_text(json.dumps({**cfg, 'require_token': True}), encoding='utf-8')
    yield app.test_client(), {'X-Token': tok}, fake, tmp_path
    fake.stop()


def test_api_needs_the_token_and_drives_the_same_loop(client):
    c, h, fake, tmp = client
    assert c.get('/m/api/snapshot').status_code == 401
    assert c.get('/m/api/snapshot', headers={'X-Token': 'wrong'}).status_code == 401
    assert c.get('/m').status_code == 200 and c.get('/m/secret.py').status_code == 404
    assert c.post('/m/api/start', json={'products': ['AU'], 'minutes': 7}, headers=h).status_code == 400
    r = c.post('/m/api/start', json={'products': ['AU'], 'minutes': 10}, headers=h)
    assert r.status_code == 200 and fake.running and fake.state()['by'] == 'phone'
    snap = c.get('/m/api/snapshot', headers=h).get_json()
    assert snap['desk']['status']['running'] is True and snap['bark'] is False
    assert c.post('/m/api/stop', headers=h).get_json()['ok'] and not fake.running


def test_api_done_and_fill_write_the_manual_log(client):
    c, h, fake, tmp = client
    from web.tabs.futures_desk import manual_log
    body = {'day': '2026-12-04', 'key': 'AU|10:30|open', 'done': True, 'lots': 2, 'px': 800.0, 'dir': 1}
    assert c.post('/m/api/done', json=body, headers=h).status_code == 200
    assert c.post('/m/api/fill', json={**body, 'fill': 800.4}, headers=h).status_code == 200
    rec = manual_log.load_log('2026-12-04')['AU|10:30|open']
    assert rec['done'] and rec['lots'] == 2 and rec['fill'] == 800.4 and rec['signal_px'] == 800.0
    assert c.post('/m/api/done', json={**body, 'day': '../../x'}, headers=h).status_code == 400
    with open(tmp / 'mobile.json') as f:
        assert len(json.load(f)['token']) >= 24


def test_api_risk_uses_the_desktop_risk_functions_and_serves_plotly(client, monkeypatch):
    import plotly.graph_objects as go
    from web.services import mobile
    from web.tabs.risk import beta_factor_risk, charts, dashboard
    c, h, fake, tmp = client
    pos = {'beta_rows': [{}], 'alpha_rows': [], 'net_pos': {}, 'kt_grid': {}, 'tenor_order': [], 'kt_split': {},
           'alpha_margin': {}}
    seen = {}

    def figs(p, nb, nv, db, dv):
        seen.update(nb=nb, nv=nv, db=db, dv=dv)
        return {'netpos': go.Figure(go.Bar(x=[1], y=['A'])), 'dv01': go.Figure(), 'subs': [
            {'code': '240215.IB', 'bond': 'CDB', 'net_mm': -10.0, 'dv01': -0.01, 'note': '',
             'substitutes': [{'code': 'CGB5Y', 'notional_mm': -9.0, 'dv01': -0.01, 'tenor': 5, 'kind': 'Bond'}]}]}
    monkeypatch.setattr(dashboard, 'build_risk_positions', lambda: pos)
    monkeypatch.setattr(dashboard, 'risk_figures', figs)
    monkeypatch.setattr(beta_factor_risk, 'stored_beta_factor_risk', lambda: None)
    monkeypatch.setattr(charts, 'build_kpi_cards', lambda *a, **k: {'long': 1.0, 'short': 2.0, 'net': -1.0, 'dv01': 0.5})
    assert c.get('/m/api/risk').status_code == 401
    j = c.get('/m/api/risk?book=alpha&pos=substitute&dv01=bogus', headers=h).get_json()
    assert seen == {'nb': 'alpha', 'nv': 'substitute', 'db': 'alpha', 'dv': 'net'}      # unknown view -> net
    assert j['netpos']['data'][0]['type'] == 'bar' and j['kpis']['dv01'] == 0.5
    assert j['subs'][0]['substitutes'][0]['code'] == 'CGB5Y'
    assert j['plotly'] == f"/m/vendor/{mobile.plotly_js_name()}"
    r = c.get(j['plotly'])
    assert r.status_code == 200 and len(r.data) > 1_000_000 and r.headers['X-AN-Cache'] == 'immutable'
    assert c.get('/m/vendor/evil.js').status_code == 404


def test_api_is_open_unless_a_token_is_required(client):
    c, _, _, _ = client
    cfg = mobile.load_config()
    mobile.CONFIG_PATH.write_text(json.dumps({**cfg, 'require_token': False}), encoding='utf-8')
    assert c.get('/m/api/snapshot').status_code == 200
