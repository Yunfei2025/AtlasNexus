# -*- coding: utf-8 -*-
"""The live monitor's fetch loop, on a background thread of the web server.

▶ Start / ■ Stop (Monitor tab or the phone app) only switch this loop on and off; it never starts by itself, and
a server restart leaves it stopped (the state lives in memory only, as the old browser-side loop did). While
running it fetches the chosen products from Wind every N minutes (collect_rows), keeps the latest rows for the
Monitor tab and the phone, and every 30 s calls the listeners with the latest view so time-based alerts (flatten
before the close, a stalled feed) fire even between fetches. Wind runs in a child process
(data.providers.retrieve), so a fault there does not touch this thread."""

from __future__ import annotations

import logging
import threading
import time

from futures.backtest.live_bars import china_now, in_day_session
from .live_desk import collect_rows, start_state
from settings import account

logger = logging.getLogger(__name__)

TICK_S = 30   # how often listeners run between fetches (time-based alerts)


class LiveRunner:
    def __init__(self, collect=collect_rows, clock=china_now):
        self._collect = collect
        self._clock = clock
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._thread = None
        self._state = {'running': False, 'products': [], 'minutes': 15}
        self._rows, self._fetch = None, None
        self._last_ok = None       # Beijing time of the last finished fetch
        self._last_try = None
        self._error = None
        self._stamp = 0
        self._by = None
        self.listeners = []        # fn(runner) after each fetch and every TICK_S

    # ── control ──────────────────────────────────────────────────────────────────────────────────────────────
    def start(self, products, minutes, by='desktop'):
        """Start (or re-point) the loop. Returns (ok, message)."""
        if not account.does_shared_work():   # one Wind fetch loop writes the shared bars
            return False, account.SHARED_WORK_MESSAGE
        st, msg = start_state(products, minutes)
        if st is None:
            return False, msg
        with self._lock:
            self._state = {**st, 'by': by}
            self._by = by
            self._error = None
            self._stamp += 1
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name='fd-live-runner', daemon=True)
                self._thread.start()
        self._wake.set()   # fetch now
        logger.info("Futures Desk live started by %s: %s every %s min", by, st['products'], st['minutes'])
        return True, f"Running: {', '.join(st['products'])} every {st['minutes']} min."

    def stop(self, by='desktop'):
        with self._lock:
            was = self._state.get('running')
            self._state = {**self._state, 'running': False, 'stopped': self._clock().strftime('%H:%M:%S'), 'by': by}
            self._stamp += 1
        self._wake.set()
        if was:
            logger.info("Futures Desk live stopped by %s", by)
        return "Stopped. No more Wind requests."

    def touch(self):
        """Something on disk changed (a Done / fill from the phone): bump the stamp so views re-render."""
        with self._lock:
            self._stamp += 1

    def refresh_now(self):
        """Fetch at once instead of waiting for the next interval (running only)."""
        if self.running:
            self._wake.set()

    # ── read ─────────────────────────────────────────────────────────────────────────────────────────────────
    @property
    def running(self):
        return bool(self._state.get('running'))

    def state(self):
        """The Monitor tab's live state: running, products, minutes, started, by, plus a stamp that changes on
        every fetch or start / stop (the tab re-renders when it changes)."""
        with self._lock:
            return {**self._state, 'stamp': self._stamp}

    def latest(self):
        """(rows, fetch, fetched_at) of the last fetch while running, else (None, None, None)."""
        with self._lock:
            return self._rows, self._fetch, self._last_ok

    def status(self):
        """For the phone: the state plus fetch timing and staleness."""
        now = self._clock()
        with self._lock:
            st = dict(self._state)
            nxt = None
            if st.get('running') and self._last_try is not None:
                nxt = self._last_try.timestamp() + st['minutes'] * 60
            age = (now - self._last_ok).total_seconds() / 60 if self._last_ok else None
            return {**st, 'stamp': self._stamp, 'error': self._error,
                    'last_fetch': self._last_ok.strftime('%H:%M:%S') if self._last_ok else None,
                    'age_min': age, 'next_fetch_in_s': max(0, int(nxt - now.timestamp())) if nxt else None,
                    'stale': bool(st.get('running') and in_day_session(now) and
                                  (age is None or age > 2 * st['minutes'] + 1))}

    # ── loop ─────────────────────────────────────────────────────────────────────────────────────────────────
    def tick(self):
        """One fetch of the chosen products (also used by tests)."""
        with self._lock:
            state = dict(self._state)
        if not state.get('running'):
            return
        if not account.does_shared_work():   # the onshore server has started since
            self.stop(by='onshore server')
            return
        self._last_try = self._clock()
        try:
            rows, fetch = self._collect(state, refetch=True)
        except Exception as e:   # keep the loop alive; the phone and the tab show the error
            logger.exception("Futures Desk live fetch failed")
            with self._lock:
                self._error = f"fetch failed: {e}"
                self._stamp += 1
            return
        if rows is None:   # a fetch from somewhere else is still going
            return
        with self._lock:
            if not self._state.get('running'):   # stopped while fetching: keep nothing
                return
            self._rows, self._fetch, self._last_ok, self._error = rows, fetch, self._clock(), None
            self._stamp += 1

    def _notify(self):
        for fn in list(self.listeners):
            try:
                fn(self)
            except Exception:
                logger.exception("Futures Desk live listener failed")

    def _loop(self):
        next_fetch = 0.0
        while True:
            with self._lock:
                running, minutes = self.running, self._state.get('minutes', 15)
            if not running:
                with self._lock:
                    self._rows, self._fetch = None, None
                self._notify()   # listeners see the stop
                with self._lock:
                    if not self.running:
                        self._thread = None
                        return
                continue
            woke = self._wake.is_set()
            self._wake.clear()
            if woke or time.monotonic() >= next_fetch:
                self.tick()
                next_fetch = time.monotonic() + minutes * 60
            self._notify()
            self._wake.wait(min(TICK_S, max(1.0, next_fetch - time.monotonic())))


runner = LiveRunner()   # one per server process
