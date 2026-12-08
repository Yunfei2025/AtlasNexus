# -*- coding: utf-8 -*-
"""Futures Desk alerts for when you are away from the desk: a live_runner listener that turns changes in the
live view into one-line alerts, logs them per day and pushes them to the phone (Bark, when a key is set).

What alerts (each once per day, remembered across restarts in database/futures_desk/live/alerts/<day>.json):
  ticket     a new ticket to place (pending: its signal bar is final)
  exit       a strategy's stop / target was hit
  loss       your logged P&L used 50% / 100% of the daily loss limit
  flatten    you hold an intraday position within FLATTEN_WARN_MIN minutes of its close
  stale      the feed has not fetched for over two intervals during the session
  error      a Wind / replay error for a product
  live       ▶ Start / ■ Stop (logged, pushed only when it came from another device than the phone)"""

from __future__ import annotations

import json
import logging
import os
import threading

from futures.backtest.live_bars import LIVE_DIR, china_now, in_day_session
from .actions import FLATTEN_WARN_MIN
from .contracts import day_close
from .live_desk import desk_data, load_settings, traded_approvals

logger = logging.getLogger(__name__)

DESK_REFRESH_S = 120   # recompute tickets / P&L at most this often between fetches (a Done from the phone changes them)


def _alerts_dir(base=None):
    return os.path.join(str(base or LIVE_DIR), 'alerts')


class DeskAlerts:
    def __init__(self, push=None, base_dir=None, clock=china_now, settings=load_settings, approved=traded_approvals):
        self._push = push          # fn(title, body, level) or None
        self._dir = base_dir
        self._clock = clock
        self._settings = settings
        self._approved = approved
        self._lock = threading.Lock()
        self._day = None
        self._seen, self._log = set(), []
        self._desk, self._desk_key, self._desk_at = None, None, 0.0
        self._running = None

    # ── storage ──────────────────────────────────────────────────────────────────────────────────────────────
    def _path(self, day):
        return os.path.join(_alerts_dir(self._dir), f'{day}.json')

    def _load_day(self, day):
        if self._day == day:
            return
        self._day = day
        try:
            with open(self._path(day), encoding='utf-8') as f:
                data = json.load(f)
            self._seen, self._log = set(data.get('seen', [])), list(data.get('log', []))
        except (FileNotFoundError, ValueError):
            self._seen, self._log = set(), []

    def _save(self):
        d = _alerts_dir(self._dir)
        os.makedirs(d, exist_ok=True)
        path = self._path(self._day)
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump({'seen': sorted(self._seen), 'log': self._log}, f, ensure_ascii=False, indent=1)
        os.replace(path + '.tmp', path)

    def recent(self, n=50):
        """Today's alerts, newest first."""
        with self._lock:
            self._load_day(self._clock().strftime('%Y-%m-%d'))
            return list(reversed(self._log[-n:]))

    def _emit(self, key, level, title, body, push=True):
        """Log (and push) once per key per day. Returns True when new."""
        if key in self._seen:
            return False
        self._seen.add(key)
        self._log.append({'t': self._clock().strftime('%H:%M:%S'), 'level': level, 'title': title, 'body': body})
        self._log = self._log[-300:]
        if push and self._push:
            try:
                self._push(title, body, level)
            except Exception:
                logger.exception("alert push failed")
        return True

    def notify(self, key, level, title, body):
        """Log and push an alert raised outside the live loop (e.g. the borrow deadline check); once per key per day."""
        with self._lock:
            self._load_day(self._clock().strftime('%Y-%m-%d'))
            new = self._emit(key, level, title, body)
            if new:
                self._save()
            return new

    # ── listener ─────────────────────────────────────────────────────────────────────────────────────────────
    def desk(self, rows, stamp):
        """desk_data for the runner's rows, recomputed when the fetch changed or every DESK_REFRESH_S."""
        import time
        key = stamp
        if self._desk is None or key != self._desk_key or time.monotonic() - self._desk_at > DESK_REFRESH_S:
            s = self._settings()
            self._desk = desk_data(rows, self._approved(), s['capital'], s['risk_pct'], s['stop_mult'],
                                   s['loss_limit'], now=self._clock())
            self._desk_key, self._desk_at = key, time.monotonic()
        return self._desk

    def __call__(self, runner):
        with self._lock:
            now = self._clock()
            self._load_day(now.strftime('%Y-%m-%d'))
            n0 = len(self._log)
            self._check(runner, now)
            if len(self._log) != n0:
                self._save()

    def _check(self, runner, now):
        st = runner.status()
        running = bool(st.get('running'))
        if self._running is not None and running != self._running:
            by = st.get('by') or 'desktop'
            what = (f"started from the {by}: {', '.join(st.get('products') or [])} every {st.get('minutes')} min"
                    if running else f"stopped from the {by}")
            self._emit(f"live|{st['stamp']}", 'info', "Live monitor " + ("started" if running else "stopped"),
                       f"Live monitor {what}.", push=by != 'phone')
        self._running = running
        if not running:
            self._desk = None
            return
        rows, fetch, _at = runner.latest()
        if st.get('stale'):
            self._emit(f"stale|{st.get('last_fetch')}", 'warn', "Live feed stalled",
                       f"No fetch since {st.get('last_fetch') or 'the start'} (every {st['minutes']} min). "
                       "Check the desk computer and Wind.")
        if st.get('error'):
            self._emit(f"err|runner|{st['error'][:80]}", 'warn', "Live fetch failed", st['error'])
        if rows is None:
            return
        for p, v in ((fetch or {}).get('products') or {}).items():
            if 'error' in v:
                self._emit(f"err|{p}|{str(v['error'])[:80]}", 'warn', f"{p}: data problem", str(v['error']))
        for r in rows:
            if r.get('exited_at') is not None and not r.get('night'):
                self._emit(f"exit|{r.get('key', r['product'])}|{r['exited_at']:%H:%M}", 'action',
                           f"{r['product']}: stop / target hit",
                           f"{r['product']} {r['candidate']}: stop / target hit at {r['exited_at']:%H:%M}; the strategy "
                           "is flat. Check your close ticket.")
        d = self.desk(rows, st['stamp'])
        for lst in d['actions_by_day'].values():
            for a in lst:
                if a['state'] != 'pending':
                    continue
                kind = 'OPEN' if a['kind'] == 'open' else 'CLOSE'
                extra = []
                if a.get('stop') is not None:
                    extra.append(f"stop {a['stop']:g}")
                if a.get('target') is not None:
                    extra.append(f"target {a['target']:g}")
                self._emit(f"ticket|{a['key']}", 'action', f"{kind} {a['product']}{' (daily)' if a.get('daily') else ''}",
                           a['ticket'] + (f" · {' · '.join(extra)}" if extra else ''))
        if d['limit_cny'] and d['pnl'] < 0:
            used = -d['pnl'] / d['limit_cny']
            for lvl in (0.5, 1.0):
                if used >= lvl:
                    self._emit(f"loss|{int(lvl * 100)}", 'action' if lvl >= 1 else 'warn',
                               f"Loss limit {int(lvl * 100)}% used",
                               f"Your logged P&L today is {d['pnl']:+,.0f} CNY of a {d['limit_cny']:,.0f} limit."
                               + (" Stop opening new positions today." if lvl >= 1 else ""))
        if in_day_session(now):
            mins = now.hour * 60 + now.minute
            for prod, h in d['held'].items():
                c = day_close(prod)
                left = int(c[:2]) * 60 + int(c[3:]) - mins
                if 0 <= left <= FLATTEN_WARN_MIN:
                    self._emit(f"flat|{prod}", 'action', f"Flatten {prod} before {c}",
                               f"You hold {prod} {'long' if h['direction'] > 0 else 'short'} {h['lots']} lots: close "
                               f"before {c} ({left} min).")


def bark_push(key, server='https://api.day.app', app_url=None, group='FuturesDesk'):
    """A push function for the Bark iOS app (https://github.com/Finb/Bark): one GET per alert, sent on a thread
    so a slow network never holds the live loop. Action alerts are time-sensitive (they break through Focus).
    Sent directly first, then through the environment / system proxy: a HTTP(S)_PROXY left pointing at a closed
    port would otherwise refuse every push although the Bark server is reachable."""
    import urllib.error
    import urllib.parse
    import urllib.request

    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def push(title, body, level):
        q = {'group': group, 'level': 'timeSensitive' if level == 'action' else 'active'}
        if level == 'action':
            q['sound'] = 'alarm'
        if app_url:
            q['url'] = app_url
        url = (f"{server.rstrip('/')}/{urllib.parse.quote(key, safe='')}/{urllib.parse.quote(title, safe='')}/"
               f"{urllib.parse.quote(body, safe='')}?{urllib.parse.urlencode(q)}")

        def send():
            try:
                try:
                    direct.open(url, timeout=8).read()
                except urllib.error.HTTPError:
                    raise   # the server answered (e.g. a wrong key): a proxy would not change that
                except urllib.error.URLError:   # not reachable directly
                    urllib.request.urlopen(url, timeout=8).read()
            except Exception as e:
                logger.warning("Bark push failed: %s", e)
        threading.Thread(target=send, name='bark-push', daemon=True).start()
    return push
