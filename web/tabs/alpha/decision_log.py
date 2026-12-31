# -*- coding: utf-8 -*-
"""Alpha decision log (Phase 5 of docs/plans/alpha_judgement_to_rules.md).

One CSV row per logged decision: a manual trade added outside the scan (with the user's reason), a scan or an
individual backtest run with settings away from the frozen defaults. The point is to make judgement visible later,
not to block it.
"""
from __future__ import annotations

from typing import Optional

import pandas as pd

from settings.paths import account_path

LOG_FILE = account_path('alpha_decision_log.csv')
_COLS = ['time', 'kind', 'item', 'detail', 'reason']

# Frozen Candidates-card settings: control id -> (label, default). Changing one shows a "non-default" badge and
# a scan run with it is logged.
SCAN_DEFAULTS = {
    'alpha-zscore-threshold': ('Z threshold', 2.0),
    'alpha-direction-filter': ('Direction', 'all'),
    'alpha-trend-score-min': ('Momentum z min', 1.0),
    'alpha-carry-min-bp': ('Carry min (bp)', 5.0),
    'seasonal-prefilter-toggle': ('Seasonal gate', []),
    'alpha-corr-lookback': ('Corr lookback', 252),
    'alpha-max-corr': ('Max |corr|', 0.5),
    'alpha-corr-candidate-count': ('Candidates', 10),
}

# Individual-backtest parameters compared with the instrument's own preset/saved set.
BT_PARAM_IDS = [('bt-entry-z', 'Entry z'), ('bt-exit-z', 'Exit z'), ('bt-stop-z', 'Stop z'),
                ('bt-min-hold', 'Min hold'), ('bt-carry-z-weight', 'Carry weight'), ('bt-mr-lookback', 'MR lookback')]


def _same(a, b) -> bool:
    if isinstance(b, list) or isinstance(a, list):
        return sorted(a or []) == sorted(b or [])
    try:
        return abs(float(a) - float(b)) < 1e-9
    except (TypeError, ValueError):
        return str(a) == str(b)


def non_defaults(values: dict, defaults: dict) -> list[tuple[str, object, object]]:
    """[(label, value, default)] for every setting that differs from its default; defaults = {id: (label, default)}."""
    out = []
    for cid, (label, dflt) in defaults.items():
        if cid in values and not _same(values[cid], dflt):
            out.append((label, values[cid], dflt))
    return out


def describe(diffs) -> str:
    return '; '.join(f"{lab} {_fmt(v)} (default {_fmt(d)})" for lab, v, d in diffs)


def _fmt(v) -> str:
    if isinstance(v, list):
        return 'on' if v else 'off'
    return f'{v:g}' if isinstance(v, (int, float)) else str(v)


def log_decision(kind: str, item: str, detail: str = '', reason: str = '') -> None:
    rec = {'time': pd.Timestamp.now().strftime('%Y-%m-%d %H:%M:%S'), 'kind': kind, 'item': item,
           'detail': detail, 'reason': reason}
    try:
        log = pd.read_csv(LOG_FILE)
    except Exception:
        log = pd.DataFrame(columns=_COLS)
    log = pd.concat([log, pd.DataFrame([rec])], ignore_index=True)
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    log.to_csv(LOG_FILE, index=False)


def load_log(n: Optional[int] = None) -> pd.DataFrame:
    try:
        log = pd.read_csv(LOG_FILE)
    except Exception:
        return pd.DataFrame(columns=_COLS)
    return log.tail(n) if n else log
