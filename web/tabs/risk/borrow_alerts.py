# -*- coding: utf-8 -*-
"""Phone alerts for borrows and collateral: a daily check, independent of the futures live monitor.

Every few minutes (on weekdays, China time) the open issues from ``borrow.evaluate`` are sent through the same
``DeskAlerts`` log and Bark push as the desk alerts:

  red    (borrow ends within 2 business days / overdue, a maturity before the end date, undercovered collateral,
          pledged more than held, uncovered short)  pushed from 08:45 and again from 14:00 while still open
  amber  (borrow ends within 5 business days, thin cushion, missing price)  pushed once from 08:45

Each (issue, slot, day) is sent once and remembered across restarts by DeskAlerts, so a borrow that ends in 4 days
reminds you every morning until it is returned or rolled in the Borrows sheet and the file is read again.
Weekdays only: Chinese public holidays are not in the calendar, so the business-day count can be a day short.
"""

from __future__ import annotations

import logging
import threading

import pandas as pd

from . import borrow, holdings_ledger as ledger, inventory_files as files

logger = logging.getLogger(__name__)

AM_MIN, PM_MIN = 8 * 60 + 45, 14 * 60
CHECK_EVERY_S = 300
_started = False


def check_once(alerts, now: pd.Timestamp | None = None) -> int:
    """Raise today's borrow alerts on ``alerts`` (a DeskAlerts). Returns how many were new."""
    now = pd.Timestamp(now or alerts._clock())
    mins = now.hour * 60 + now.minute
    if now.weekday() >= 5 or mins < AM_MIN:
        return 0
    slot = 'pm' if mins >= PM_MIN else 'am'
    result = borrow.evaluate(files.load_borrows(), ledger.holdings(mapping=files.code_to_instrument()),
                             today=now.normalize())
    sent = 0
    for level, text, _kind in result['issues']:
        if level == 'info':
            continue
        key = f"borrow|{slot if level == 'red' else 'am'}|{text}"
        title = 'Borrow / collateral' + (' - ACT TODAY' if level == 'red' else '')
        sent += bool(alerts.notify(key, 'action' if level == 'red' else 'warn', title, text))
    return sent


def start(alerts) -> bool:
    """Start the daily check on a daemon thread (once per process)."""
    global _started
    if _started:
        return False
    _started = True
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                check_once(alerts)
            except Exception:
                logger.exception('borrow alert check failed')
            stop.wait(CHECK_EVERY_S)

    threading.Thread(target=loop, name='borrow-alerts', daemon=True).start()
    return True
