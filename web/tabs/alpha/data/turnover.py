# -*- coding: utf-8 -*-
"""Point-in-time liquidity for CGB / CDB legs from the database's daily bond volume (Phase 2 of
docs/plans/alpha_judgement_to_rules.md).

Rough rule, by design (user 2026-12-02: no extra data sourcing): the benchmark turnover of a tenor on a date is the
largest single-bond daily volume among bonds whose remaining maturity sits in that tenor's window, taken as a trailing
60-day median. Bucket: >= 50亿 liquid, >= 15亿 medium, below that thin (settings.liquidity thresholds).

Known bias: maturity dates exist for only ~77% of traded volume (bond pools snapshot 2023-03 onward; ~300 CGB and ~470
CDB bonds that trade today have no maturity metadata). A missing benchmark bond makes the measure read LOW, so a thin
reading can be a coverage artifact. Because of that the series only starts 2023-07; before that, and for tenors with no
window or no covered bond, the static bucket in settings.liquidity applies.

What the rule feeds: a date-indexed cost series and a date-indexed entry-allowed flag, both passed to the engines
(``txn_cost_bp`` as a Series, ``entry_allowed``). Entries are blocked while any leg reads thin.
"""
from __future__ import annotations

import functools
import glob
from typing import Optional, Tuple

import numpy as np
import pandas as pd

from settings.liquidity import (
    BID_OFFER_BP, TURNOVER_LIQUID_MIN, TURNOVER_MEDIUM_MIN,
    _parse, leg_buckets, leg_weights,
)

# remaining-maturity windows (years) of the benchmark tenors
_WINDOWS = {1: (0.6, 1.4), 2: (1.5, 2.5), 5: (4.0, 5.5), 10: (8.5, 10.5), 20: (17.0, 20.5), 30: (25.0, 30.5)}
_FIRST_DATE = pd.Timestamp('2023-07-01')
_ISSUER_FILE = {'CGB': 'TBond', 'CDB': 'CBond'}
_STATIC_START = pd.Timestamp('2000-01-01')
_RANK = {'liquid': 0, 'medium': 1, 'thin': 2, 'na': 3}


@functools.lru_cache(maxsize=4)
def _volume_and_maturity(issuer: str):
    from settings.paths import DIR_DATA, DIR_INPUT
    from curves.utils.file import loadPKL
    f = _ISSUER_FILE[issuer]
    vol = loadPKL(str(DIR_DATA / f'{f}-px.pkl'))['Volume'].copy()
    vol.index = pd.to_datetime(vol.index)
    frames = [loadPKL(p) for p in glob.glob(str(DIR_DATA / f'{f}-bondpool*.pkl'))]
    frames.append(loadPKL(str(DIR_INPUT / f'{f}-InstrumentInfo.pkl')))
    info = pd.concat([x for x in frames if isinstance(x, pd.DataFrame)])
    info = info[~info.index.duplicated()]
    mat = pd.to_datetime(info['到期日期'])
    cols = [c for c in vol.columns if c in mat.index]
    return vol.loc[vol.index >= _FIRST_DATE - pd.Timedelta(days=120), cols], mat.reindex(cols)


@functools.lru_cache(maxsize=32)
def benchmark_turnover(issuer: str, years: int) -> Optional[pd.Series]:
    """Trailing-60d median of the daily top-bond volume (亿 yuan) near ``years`` remaining maturity, or None."""
    if issuer not in _ISSUER_FILE or years not in _WINDOWS:
        return None
    try:
        vol, mat = _volume_and_maturity(issuer)
    except Exception:
        return None
    if not len(vol.columns):
        return None
    lo, hi = _WINDOWS[years]
    rem = pd.DataFrame({c: (mat[c] - vol.index).days / 365.25 for c in vol.columns}, index=vol.index)
    top = vol.where((rem > lo) & (rem <= hi)).max(axis=1) / 1e8
    out = top.rolling(60, min_periods=20).median()
    return out.loc[out.index >= _FIRST_DATE]


def _bucket_from_turnover(x: float) -> Optional[str]:
    if not np.isfinite(x):
        return None
    return 'liquid' if x >= TURNOVER_LIQUID_MIN else 'medium' if x >= TURNOVER_MEDIUM_MIN else 'thin'


def _leg_bucket_series(issuer: Optional[str], years: Optional[int], static: str, index: pd.DatetimeIndex) -> pd.Series:
    """Bucket per date for one leg: point-in-time from turnover where available, else the static bucket."""
    out = pd.Series(static, index=index, dtype=object)
    if issuer in _ISSUER_FILE and years in _WINDOWS and static != 'na':
        t = benchmark_turnover(issuer, years)
        if t is not None and t.notna().any():
            pit = t.reindex(index.union(t.index)).ffill().reindex(index).map(_bucket_from_turnover)
            pit[index < t.index[0]] = None
            out = pit.where(pit.notna(), out)
    return out


def _legs(spread_type: str, instrument: str):
    prefix, toks = _parse(instrument)
    static = leg_buckets(spread_type, instrument)
    w = (leg_weights(len(static)) + [1.0] * len(static))[:len(static)]
    p = (prefix or '').lower()
    years = [n if u == 'y' else None for n, u in toks]
    issuer = [None] * len(static)
    yrs = [None] * len(static)
    if p in ('cgb', 'cdb'):
        issuer = [p.upper()] * len(static)
        yrs = (years + [None] * len(static))[:len(static)]
    elif p == 'cdbcgb' and years:
        issuer, yrs = ['CDB', 'CGB'], [years[0], years[0]]
    elif p in ('lgbcgb', 'mtncgb') and years:
        issuer, yrs = [None, 'CGB'], [None, years[0]]
    elif p == 'cgbrepo7d' and years:
        issuer, yrs = ['CGB', None], [years[0], None]
    return static, w, issuer, yrs


def liquidity_inputs(spread_type: str, instrument: str, index: pd.DatetimeIndex) -> Tuple[pd.Series, pd.Series]:
    """(cost_side_bp series, entry_allowed bool series) over ``index`` for a package.

    Cost per side = sum over legs of weight x half bid-offer of the leg's bucket on that date. Entry is allowed only
    while no leg is thin (or not traded).
    """
    index = pd.DatetimeIndex(index)
    static, w, issuer, yrs = _legs(spread_type, instrument)
    cost = pd.Series(0.0, index=index)
    worst = pd.Series(0, index=index)
    for k, b in enumerate(static):
        bs = _leg_bucket_series(issuer[k], yrs[k], b, index)
        cost = cost + w[k] * 0.5 * bs.map(lambda x: BID_OFFER_BP.get(x, BID_OFFER_BP['thin'])).astype(float)
        worst = np.maximum(worst, bs.map(_RANK).astype(int))
    allowed = worst < 2
    static_cost = float(sum(wi * 0.5 * BID_OFFER_BP.get(b, BID_OFFER_BP['thin']) for wi, b in zip(w, static)))
    cost = pd.concat([pd.Series([static_cost], index=[_STATIC_START]), cost])
    allowed = pd.concat([pd.Series([bool(max(_RANK[b] for b in static) < 2)], index=[_STATIC_START]), allowed])
    return cost[~cost.index.duplicated()].sort_index(), allowed[~allowed.index.duplicated()].sort_index()


def _tenor_duration(years: int) -> float:
    """Rough modified duration of a benchmark bond of this tenor (years)."""
    return 0.9 * years if years <= 10 else 14.0 if years == 20 else 18.0


def capacity_scale(spread_type: str, instrument: str, trades, weight: float, gross_n_mm: float,
                   duration_mult: float, k: float, index: pd.DatetimeIndex) -> pd.Series:
    """Daily size factor in (0, 1] from the capacity cap (user 2026-12-02: k = 30%, book budget 2000MM).

    A package of book weight ``weight`` carries leg DV01 = weight x gross_n_mm x duration_mult / 1e4 x leg weight (MM per bp,
    outer legs = 1). The cap is ``leg DV01 <= k x`` the DV01 traded in the leg's benchmark bond that day (turnover 亿 x 100
    x tenor duration / 1e4). The factor is fixed at each trade's entry date and held to exit. Legs without a turnover
    series (swaps, LGB/NCD/MTN, dates before 2023-07) are not capped. The excess weight is NOT lost here; the caller
    redistributes it to uncapped names.
    """
    s = pd.Series(1.0, index=index)
    if not trades or not np.isfinite(gross_n_mm) or gross_n_mm <= 0:
        return s
    _static, lw, issuer, yrs = _legs(spread_type, instrument)
    lw = [x / max(lw) for x in lw]
    series = [(benchmark_turnover(issuer[j], yrs[j]) if issuer[j] and yrs[j] else None) for j in range(len(lw))]
    for t in trades:
        try:
            ed, xd = pd.Timestamp(t['entry_date']), pd.Timestamp(t['exit_date'])
        except Exception:
            continue
        f = 1.0
        for j, to in enumerate(series):
            if to is None or not len(to):
                continue
            v = to.loc[:ed]
            if not len(v) or not np.isfinite(v.iloc[-1]):
                continue
            market = float(v.iloc[-1]) * 100.0 * _tenor_duration(yrs[j]) / 1e4
            leg = weight * gross_n_mm * duration_mult / 1e4 * lw[j]
            if leg > 0:
                f = min(f, k * market / leg)
        s.loc[(s.index >= ed) & (s.index <= xd)] = min(1.0, f)
    return s
