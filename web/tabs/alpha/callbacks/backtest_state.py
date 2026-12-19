# -*- coding: utf-8 -*-
"""Latest backtest position state for a single TenorSpread instrument.

Runs the same monthly-style backtest the Backtest tab's "Run Individual
Backtest" button runs (same presets, saved per-instrument params, carry/OU
anchor and sign handling) so the Candidates tab's Open Positions card can
reflect what the backtest actually holds on the latest date instead of the
saved Risk-tab positions file.
"""
from __future__ import annotations

import re
from typing import Optional

import numpy as np
import pandas as pd

from ..data import (
    YIELD_BASED_SPREAD_TYPES,
    load_spread_data, load_spread_timeseries, load_carry_roll_timeseries,
    _get_duration_mult, _get_borrow_cost_annual_bp, load_instrument_params,
)

# Mirrors backtest_tab.preset_backtest_params / bt-period default (504 days).
_PERIOD = 504
_TENOR_PRESET = dict(entry_z=2.5, exit_z=0.25, stop_z=3.0, min_hold=10, theta=1.50,
                     mom_window=30, vol_window=90, trailing_mult=2.0,
                     carry_z_weight=0.5, mr_lookback=120)
_DEFAULT_PRESET = dict(entry_z=2.0, exit_z=0.5, stop_z=3.0, min_hold=7, theta=1.25,
                       mom_window=20, vol_window=60, trailing_mult=1.5,
                       carry_z_weight=0.5, mr_lookback=120)
# SwapSpread names lean harder on carry: with the swap carry gate and 20d-smoothed carry, the 65
# slope/basis-name book from 2023-03 scores Sharpe 4.06 / 4.35 / 4.19 / 3.82 at weight 1.5 / 2 / 3 / 5,
# 2 beating 1.5 in every year (2026-11-04). The +-1.5 carry clip in the engine caps what more weight buys.
# mr_lookback 80 (user choice 2026-12-03): on the 15-name swap book at T+1, 80d beat 120d in 2023/24/25 and
# tied in 2026 (2023-26: 0.60 vs 0.07). 80 was read off the full history, so it is not a forward-validated pick.
_SWAP_PRESET = {**_DEFAULT_PRESET, 'carry_z_weight': 2.0, 'mr_lookback': 80}


# Backtests carry raw carry+roll only. Financing is deducted at portfolio level
# and borrow cost is partly netted against the Beta book, so neither is charged
# per-instrument here (decided 2026-10-25). Flip to True to charge borrow cost.
BACKTEST_INCLUDE_BORROW_COST = False


# Execution cost (half bid-offer per side, by liquidity bucket, see settings/liquidity.py). Before
# 2026-12-02 the Alpha backtest charged none (the Backtest tab's Txn cost box was never wired), so every
# earlier Sharpe is gross. Set False to reproduce those gross numbers.
BACKTEST_INCLUDE_TXN_COST = True


# Point-in-time liquidity for CGB/CDB legs (web/tabs/alpha/data/turnover.py): date-varying cost and an entry block
# while a leg's benchmark turnover is below the medium threshold. False = static buckets only.
BACKTEST_POINT_IN_TIME_LIQUIDITY = True


# Capacity cap (user 2026-12-02): a package's leg DV01 may not exceed k x the DV01 traded daily in the leg's benchmark
# bond (CGB/CDB legs, from 2023-07; see turnover.capacity_scale). Book size comes from the Max Margin box (default 2000MM
# = the Alpha book). Capped weight is redistributed pro rata to uncapped names. False = uncapped.
BACKTEST_CAPACITY_CAP = True
CAPACITY_K = 0.30


# Execution timing (Phase 2c): 0 = fill at the signal-day close (old assumption); 1 = market order filled at the
# next day's close, the decided live rule (whole entry on T+1, 2026-12-01).
BACKTEST_FILL_LAG = 1   # user 2026-12-03: T+1 is the actual practice

# MR entry confirmation: the signal must hold on this many consecutive closes (1 = original rule).
BACKTEST_CONFIRM_DAYS = 1

# MR time stop in calendar days (engine_monthly max_hold). None = off. Re-tested 2026-12-03, see memory.
BACKTEST_MAX_HOLD_DAYS = None


def backtest_liquidity_inputs(spread_type: str, instrument: str, index):
    """(txn_cost_bp, entry_allowed) for the engines: Series when point-in-time applies, else (static scalar, None)."""
    if not BACKTEST_INCLUDE_TXN_COST:
        return 0.0, None
    if BACKTEST_POINT_IN_TIME_LIQUIDITY and spread_type == 'TenorSpread':
        try:
            from ..data.turnover import liquidity_inputs
            return liquidity_inputs(spread_type, instrument, pd.DatetimeIndex(pd.to_datetime(index)))
        except Exception:
            pass
    return backtest_txn_cost_bp(spread_type, instrument), None


def backtest_txn_cost_bp(spread_type: str, instrument: str) -> float:
    if not BACKTEST_INCLUDE_TXN_COST:
        return 0.0
    from settings.liquidity import side_cost_bp
    return side_cost_bp(spread_type, instrument)


def backtest_borrow_cost_bp(spread_type: str, instrument: str) -> tuple[float, float]:
    if not BACKTEST_INCLUDE_BORROW_COST:
        return 0.0, 0.0
    return _get_borrow_cost_annual_bp(spread_type, instrument)


# Spreads with a credit-bond leg that cannot be borrowed/shorted (LGB, MTN, NCD):
# the SELL side would short that bond, so these are BUY-only everywhere --
# backtests, the Core card and the candidate pool (user 2026-10-25).
NO_SHORT_PREFIXES = ('LGB', 'MTN', 'NCD')


def short_allowed(instrument: str) -> bool:
    return not str(instrument or '').strip().upper().startswith(NO_SHORT_PREFIXES)


def carry_needs_negate(spread_type: str, instrument: str) -> bool:
    """Whether stored carry must be flipped to the engine's LONG orientation.

    Yield-based spreads are backtested on the inverted series, so their stored
    carry is flipped -- except TenorSpread flies (NsMsLs) and cross-curve names
    (CDBCGB-*, *Repo7d-*), which are already stored as BUY = engine LONG. Also
    SwapSpread: IRS-pxspds.pkl stores CarryRoll3m as the negated pay-fixed
    carry, i.e. the receive-the-higher-yield-leg side, which profits when the
    series falls = engine LONG (negating it gave the steepener Repo7d-1y5y's
    flattener carry in 2024-25).
    """
    if spread_type == 'SwapSpread':
        return False
    if spread_type != 'TenorSpread':
        return spread_type in YIELD_BASED_SPREAD_TYPES
    if len(re.findall(r'\d+s', instrument, re.IGNORECASE)) >= 3:
        return False  # fly
    return bool(re.search(r'\d+s\d+', instrument, re.IGNORECASE))  # XsYs; cross-curve -> False


def mr_exit_stop_z(spread_type: str, instrument: str) -> tuple[float, float]:
    """(exit_z, stop_z) the backtest uses for this name: saved params over the spread-type preset.

    Cheap (no backtest run); lets Books place mean-reverting target/stop as z-levels around today's mean.
    """
    params = (_TENOR_PRESET if spread_type == 'TenorSpread'
              else _SWAP_PRESET if spread_type == 'SwapSpread' else _DEFAULT_PRESET)
    exit_z, stop_z = float(params['exit_z']), float(params['stop_z'])
    try:
        saved = load_instrument_params(spread_type, instrument) or {}
        if saved.get('exit_z') is not None:
            exit_z = float(saved['exit_z'])
        if saved.get('stop_z') is not None:
            stop_z = float(saved['stop_z'])
    except Exception:
        pass
    return exit_z, stop_z


def trend_trailing_stop_bp(spread_type: str, instrument: str, direction: str, open_date) -> Optional[dict]:
    """Trailing-stop level (bp) the backtest would hold for an open TREND trade, else None.

    Mirrors engine_monthly's trend exit: the trade closes once the price retreats ``trailing_mult`` x vol
    from its best level since entry, vol = std of daily changes over ``vol_window``. Trend trades have no
    price target (they exit on a trend-state flip). LONG/BUY is the profit-when-spread-falls side for
    yield-based spreads (the engine negates their series), profit-when-it-rises for price-based ones.
    Returns {'level', 'extreme', 'vol', 'mult', 'days_held', 'min_hold'} (bp) or None if unavailable.
    """
    try:
        ts_df = load_spread_timeseries(spread_type)
        if ts_df is None or instrument not in ts_df.columns:
            return None
        ts = pd.to_numeric(ts_df[instrument], errors='coerce').dropna()
        ts.index = pd.to_datetime(ts.index)
        od = pd.to_datetime(open_date, errors='coerce')
        if pd.isna(od) or len(ts) < 30:
            return None
        params = dict(_TENOR_PRESET if spread_type == 'TenorSpread'
                      else _SWAP_PRESET if spread_type == 'SwapSpread' else _DEFAULT_PRESET)
        saved = load_instrument_params(spread_type, instrument) or {}
        for k in ('trailing_mult', 'vol_window', 'min_hold'):
            if saved.get(k) is not None:
                params[k] = saved[k]
        mult, vw = float(params['trailing_mult']), int(params['vol_window'])
        vol = ts.diff().rolling(vw).std().iloc[-1]
        if not np.isfinite(vol) or vol <= 0:
            return None
        since = ts.loc[od.normalize():]
        if since.empty:
            return None
        buy = str(direction).strip().upper() == 'BUY'
        falls_is_profit = buy if spread_type in YIELD_BASED_SPREAD_TYPES else not buy
        if falls_is_profit:
            extreme = float(since.min()); level = extreme + mult * float(vol)
        else:
            extreme = float(since.max()); level = extreme - mult * float(vol)
        scale = 100.0 if spread_type in {'TBondCurve', 'CBondCurve', 'SwapSpread', 'TenorSpread', 'TermBasis'} else 1.0
        return {'level': level * scale, 'extreme': extreme * scale, 'vol': float(vol) * scale, 'mult': mult,
                'days_held': int((ts.index[-1] - od.normalize()).days), 'min_hold': int(params['min_hold'])}
    except Exception:
        return None


def latest_position(results) -> str:
    """'BUY'/'SELL'/'FLAT' for a backtest result dict's open trade on the last date."""
    open_trade = results.get('open_trade') if isinstance(results, dict) else None
    if not open_trade:
        return 'FLAT'
    # fill_lag=1: an exit decided on the last close goes out tomorrow, so the target is already flat
    # (an ENTRY PENDING trade counts as held, for the same reason).
    if str(open_trade.get('status', '')).upper() == 'EXIT PENDING':
        return 'FLAT'
    # Engines see the sign-normalised series: LONG = BUY, SHORT = SELL.
    return 'BUY' if str(open_trade.get('direction', '')).upper() == 'LONG' else 'SELL'


def window_start(ts: pd.Series, period: Optional[int]) -> Optional[pd.Timestamp]:
    """First date of the trailing ``period``-row window of ``ts`` (None = whole
    series). Backtests take the full history plus this date rather than
    ``ts.tail(period)``, so the regime router and z-score anchor are warmed up
    at the window start -- truncating first left CGB-10s30s's 2y run on the
    'insufficient_history' -> MR default for its first months (see
    engine_monthly.run_monthly_style_backtest's ``start_date``)."""
    if not period or len(ts) <= int(period):
        return None
    return pd.Timestamp(ts.index[-int(period)])


def _instrument_inputs(spread_type: str, instrument: str):
    """(params, allow_short, carry_ts, carry_bp, ou_mean) for ``run_instrument_backtest``: saved params over
    the spread-type preset, and carry / OU anchor already in the engine's sign convention."""
    params = dict(_TENOR_PRESET if spread_type == 'TenorSpread'
                  else _SWAP_PRESET if spread_type == 'SwapSpread' else _DEFAULT_PRESET)
    saved = load_instrument_params(spread_type, instrument) or {}
    for k in params:
        if saved.get(k) is not None:
            params[k] = saved[k]
    allow_short = bool(saved['allow_short']) if saved.get('allow_short') is not None else True
    allow_short = allow_short and short_allowed(instrument)

    is_yield_based = spread_type in YIELD_BASED_SPREAD_TYPES
    carry_ts: Optional[pd.Series] = None
    carry_bp = 0.0
    ou_mean: Optional[float] = None
    cr_df = load_carry_roll_timeseries(spread_type)
    if isinstance(cr_df, pd.DataFrame) and not cr_df.empty and instrument in cr_df.columns:
        carry_ts = cr_df[instrument].dropna()
    snap = load_spread_data(spread_type)
    if isinstance(snap, pd.DataFrame) and instrument in snap.index:
        row = snap.loc[instrument]
        for c in ('carry_roll', 'carry', 'CarryRoll3m', 'CarryRoll', 'Carry', 'carry_roll_3m'):
            if c in row.index and row.get(c) is not None and np.isfinite(float(row.get(c))):
                carry_bp = float(row.get(c))
                break
        if str(row.get('stationary', '')).strip().upper() == 'YES' and 'mean' in row.index:
            m = row.get('mean')
            if m is not None and np.isfinite(float(m)):
                ou_mean = float(m)

    # Carry sign convention (see backtest_tab): XsYs names are stored flipped.
    if carry_needs_negate(spread_type, instrument):
        carry_ts = -carry_ts if carry_ts is not None else None
        carry_bp = -carry_bp
    if ou_mean is not None and is_yield_based:
        ou_mean = -ou_mean
    return params, allow_short, carry_ts, carry_bp, ou_mean


def mr_exit_levels_bp(spread_type: str, instrument: str, direction: str) -> Optional[dict]:
    """Spread levels (bp, display units) at which the backtest would exit an open MR trade on the next close.

    Solves the backtest's own exit tests for a hypothetical next-day close x, with the mean, EWMA sigma and
    carry tilt recomputed including x (engine_monthly.mr_signals): ``stop`` is the level where the raw z hits
    -stop_z (BUY) / +stop_z (SELL), ``target`` where the carry-adjusted z reaches -exit_z / +exit_z. So a
    Books 'stop hit' is a backtest stop-out. Either is None when the next close cannot reach it (z is bounded
    for a one-day move; e.g. stop_z above ~5.5 at span 60). The target only fires after ``min_hold`` days
    (returned too). ``direction`` is the book's BUY/SELL (= engine LONG/SHORT). None if it cannot be computed.
    """
    from ..backtest.engine_monthly import _clean_series, _align_to, mr_signals, MR_VOL_SPAN
    try:
        sign = -1.0 if spread_type in YIELD_BASED_SPREAD_TYPES else 1.0
        _pair = pair_backtest_inputs(spread_type, instrument) if is_pair_instrument(spread_type, instrument) else None
        if is_pair_instrument(spread_type, instrument) and _pair is None:
            return None
        if _pair is not None:
            # Pair instruments trade the hedge-aware series (already engine-signed), no carry, no mean anchor,
            # with the 1bp sigma floor -- the same inputs the pair backtest runs on.
            params, _short, carry_ts, _cbp, ou_mean = _instrument_inputs(spread_type, instrument)
            carry_ts, ou_mean = None, None
            s = _clean_series(_pair['spread_ts'])
        else:
            spread_ts = load_spread_timeseries(spread_type)
            if spread_ts is None or instrument not in spread_ts.columns:
                return None
            params, _short, carry_ts, _cbp, ou_mean = _instrument_inputs(spread_type, instrument)
            s = _clean_series(sign * spread_ts[instrument])
        if len(s) < 60:
            return None
        nxt = s.index[-1] + pd.offsets.BDay(1)
        s_ext = pd.concat([s, pd.Series([s.iloc[-1]], index=[nxt])])
        cr_long = _align_to(carry_ts, s_ext.index)
        last = s_ext.index[-1]
        cz_w = float(params['carry_z_weight'])

        def _z(x: float) -> tuple[float, float]:
            s_ext.iloc[-1] = x
            z, cz, _ = mr_signals(s_ext, ou_mean, int(params['mr_lookback']), MR_VOL_SPAN, cr_long, cz_w,
                                  min_sigma=0.01 if _pair is not None else None)
            return float(z.loc[last]), float(cz.loc[last])

        long_ = str(direction).strip().upper() == 'BUY'
        sd = float(s.ewm(span=MR_VOL_SPAN, min_periods=MR_VOL_SPAN).std().iloc[-1])
        if _pair is not None:
            sd = max(sd, 0.01)
        if not np.isfinite(sd) or sd <= 0:
            return None
        x0 = float(s.iloc[-1])

        def _solve(which: int, z_hit: float, step_sign: float) -> Optional[float]:
            # Exit test as a function of x: z_hit - f(x) for LONG stop (f <= z_hit means hit), etc.
            def _hit(x: float) -> bool:
                v = _z(x)[which]
                return v <= z_hit if step_sign < 0 else v >= z_hit
            if _hit(x0):
                return x0
            lo, hi = x0, None
            for k in range(1, 81):                       # walk out up to 40 sigma in half-sigma steps
                x = x0 + step_sign * 0.5 * k * sd
                if _hit(x):
                    hi = x
                    break
                lo = x
            if hi is None:
                return None
            for _ in range(40):
                mid = 0.5 * (lo + hi)
                if _hit(mid):
                    hi = mid
                else:
                    lo = mid
            return hi

        exit_z, stop_z = float(params['exit_z']), float(params['stop_z'])
        if long_:   # LONG loses as the engine series falls: stop on z <= -stop_z, target on cz >= -exit_z
            stop_x, target_x = _solve(0, -stop_z, -1.0), _solve(1, -exit_z, +1.0)
        else:
            stop_x, target_x = _solve(0, stop_z, +1.0), _solve(1, exit_z, -1.0)
        # Do-not-cross level for a NEW entry (Phase 2c, user 2026-12-03): the level where the carry-adjusted
        # signal has fallen back to half the entry threshold. An entry ticket goes out at market on T+1 only
        # while the spread is still beyond it (staging study 2026-12-01: gate on the signal, not the price).
        half = 0.5 * float(params['entry_z'])
        no_cross_x = _solve(1, -half, +1.0) if long_ else _solve(1, half, -1.0)
        to_bp = lambda x: None if x is None else round(sign * x * 100.0, 2)
        return {'stop': to_bp(stop_x), 'target': to_bp(target_x), 'no_cross': to_bp(no_cross_x),
                'last': to_bp(x0), 'entry_z': float(params['entry_z']),
                'stop_z': stop_z, 'exit_z': exit_z, 'min_hold': int(params['min_hold'])}
    except Exception:
        return None


def is_pair_instrument(spread_type: str, instrument: str) -> bool:
    """TBondCurve/CBondCurve role pairs (OFR{k}OTR-*) and fixed-bond-vs-hedge pairs (<bond>-HDG)."""
    if spread_type not in ('TBondCurve', 'CBondCurve'):
        return False
    from curves.refreshers.otr_ofr_rv import is_rv_instrument_id
    return '|' not in str(instrument) and is_rv_instrument_id(instrument)


def pair_backtest_inputs(spread_type: str, instrument: str) -> Optional[dict]:
    """Engine inputs for a pair instrument: signal = -e (engine LONG = long the first leg / short the hedge),
    pnl_ts and force_close on the SAME bonds as the previous close, long-leg duration. See
    curves/refreshers/otr_ofr_rv.py::ofrotr_backtest_inputs."""
    from curves.refreshers.otr_ofr_rv import ofrotr_backtest_inputs
    inp = ofrotr_backtest_inputs('TBond' if spread_type == 'TBondCurve' else 'CBond', str(instrument))
    if not inp or len(inp['spread_ts'].dropna()) < 60:
        return None
    return inp


def run_instrument_backtest(spread_type: str, instrument: str, period: int = _PERIOD,
                            start=None, end=None) -> Optional[dict]:
    """Run the Backtest tab's individual monthly-style backtest for one instrument
    with its saved params (preset fills gaps). Single source of truth shared by
    the Candidates reconcile and the Portfolio backtest, so both hold the same
    position for the same name. Returns the engine result dict, or None if it
    could not be run. ``start``/``end`` (optional dates) select a custom window
    instead of the trailing ``period`` rows; history before ``start`` still warms
    up the signals."""
    from .backtest_tab import _run_monthly_style_switch_backtest, _allow_trend_style_for
    try:
        if is_pair_instrument(spread_type, instrument):
            return _run_pair_instrument_backtest(spread_type, instrument, period, start, end)
        spread_ts = load_spread_timeseries(spread_type)
        if spread_ts is None or instrument not in spread_ts.columns:
            return None
        ts = spread_ts[instrument]
        custom = start is not None or end is not None
        if custom:
            ts = ts.copy()
            ts.index = pd.to_datetime(ts.index)
            if end is not None:
                ts = ts.loc[:pd.Timestamp(end)]
            win = ts.loc[pd.Timestamp(start):] if start is not None else ts
            if len(win.dropna()) < 60:
                return None
        elif len(ts.tail(period).dropna()) < 60:
            return None

        params, allow_short, carry_ts, carry_bp, ou_mean = _instrument_inputs(spread_type, instrument)
        is_yield_based = spread_type in YIELD_BASED_SPREAD_TYPES
        bc_long, bc_short = backtest_borrow_cost_bp(spread_type, instrument)
        _liq = backtest_liquidity_inputs(spread_type, instrument, ts.index)
        results = _run_monthly_style_switch_backtest(
            ts=-ts if is_yield_based else ts,
            spread_type=spread_type,
            entry_z=params['entry_z'], exit_z=params['exit_z'], stop_z=params['stop_z'],
            min_hold=int(params['min_hold']), theta=float(params['theta']),
            vol_window=int(params['vol_window']), trailing_mult=float(params['trailing_mult']),
            carry_roll_ts=carry_ts, carry_roll_bp=carry_bp,
            duration_mult=_get_duration_mult(instrument, spread_type),
            borrow_cost_long_bp=bc_long, borrow_cost_short_bp=bc_short,
            allow_short=allow_short, carry_roll_sell_ts=None,
            mom_window=int(params['mom_window']), ou_mean=ou_mean,
            carry_z_weight=float(params['carry_z_weight']),
            mr_lookback=int(params['mr_lookback']),
            allow_trend_style=_allow_trend_style_for(spread_type, instrument),
            start_date=pd.Timestamp(start) if (custom and start is not None) else (None if custom else window_start(ts, period)),
            txn_cost_bp=_liq[0], entry_allowed=_liq[1],
            max_hold=BACKTEST_MAX_HOLD_DAYS,
            fill_lag=BACKTEST_FILL_LAG,
            confirm_days=BACKTEST_CONFIRM_DAYS,
        )
        return results if isinstance(results, dict) and 'error' not in results else None
    except Exception:
        return None


_PAIR_BOOK_CACHE: dict = {}


def pair_book_summary(spread_type: str, holdout_months: int = 12) -> Optional[dict]:
    """Pooled book of every candidate-gated pair instrument of ``spread_type`` (Track A + Track B).

    One instrument is ~10% of days in a position (about 3 trades in 3 years), so its own Sharpe is a noisy,
    low number by construction; the book is what the strategy is judged on.  Daily P&L is the sum of the
    instruments' duration-scaled equity changes (equal risk per name, no capital or margin limit).
    Current gate-passing universe, so survivor-biased; the point-in-time check is in the plan, Phase 5.
    """
    from ..data import load_spread_data
    snap = load_spread_data(spread_type)
    if not isinstance(snap, pd.DataFrame) or snap.empty or 'gate_reason' not in snap.columns:
        return None
    ids = [i for i in snap.index if is_pair_instrument(spread_type, i) and not str(snap.at[i, 'gate_reason'] or '')]
    key = (spread_type, tuple(ids), len(ids) and float(snap.loc[ids, 'spread'].astype(float).sum()))
    if key in _PAIR_BOOK_CACHE:
        return _PAIR_BOOK_CACHE[key]
    cols = {}
    for i in ids:
        r = run_instrument_backtest(spread_type, i)
        eq = r.get('equity_ts') if isinstance(r, dict) else None
        if isinstance(eq, pd.Series) and len(eq):
            eq = eq.copy()
            eq.index = pd.to_datetime(eq.index)
            cols[i] = eq.diff().fillna(0.0)
    if len(cols) < 2:
        return None
    D = pd.DataFrame(cols).fillna(0.0)
    book = D.sum(axis=1)
    book = book.loc[book.ne(0).idxmax():] if book.ne(0).any() else book

    def _sh(x):
        return float(x.mean() / x.std() * np.sqrt(252)) if len(x) > 20 and x.std() > 0 else float('nan')

    cut = book.index[-1] - pd.DateOffset(months=holdout_months)
    act = D.loc[:, (D != 0).any()]
    c = act.corr().values
    out = {'n': len(cols), 'sharpe': _sh(book), 'sharpe_is': _sh(book[book.index < cut]), 'sharpe_ho': _sh(book[book.index >= cut]),
           'pnl': float(book.sum()), 'avg_corr': float(np.nanmean(c[np.triu_indices_from(c, 1)])) if act.shape[1] > 2 else float('nan'),
           'from': book.index[0], 'to': book.index[-1], 'cut': cut,
           'in_market': float((D != 0).mean().mean()), 'equity': book.cumsum()}
    _PAIR_BOOK_CACHE.clear()
    _PAIR_BOOK_CACHE[key] = out
    return out


def _run_pair_instrument_backtest(spread_type, instrument, period, start, end) -> Optional[dict]:
    """Pair instruments: one-way (long first leg / short hedge), no tuning, past-only signal, hedge changes
    force-close the package, P&L on yesterday's bonds, T+1, 0.25bp per side, long-leg duration."""
    from .backtest_tab import _run_monthly_style_switch_backtest
    inp = pair_backtest_inputs(spread_type, instrument)
    if inp is None:
        return None
    ts = inp['spread_ts'].copy()                      # already the engine series (-e)
    ts.index = pd.to_datetime(ts.index)
    custom = start is not None or end is not None
    if custom:
        if end is not None:
            ts = ts.loc[:pd.Timestamp(end)]
        win = ts.loc[pd.Timestamp(start):] if start is not None else ts
        if len(win.dropna()) < 60:
            return None
    params = dict(_DEFAULT_PRESET)
    saved = load_instrument_params(spread_type, instrument) or {}
    for k in params:
        if saved.get(k) is not None:
            params[k] = saved[k]
    results = _run_monthly_style_switch_backtest(
        ts=ts, spread_type=spread_type,
        entry_z=params['entry_z'], exit_z=params['exit_z'], stop_z=params['stop_z'],
        min_hold=int(params['min_hold']), theta=float(params['theta']),
        vol_window=int(params['vol_window']), trailing_mult=float(params['trailing_mult']),
        carry_roll_ts=inp.get('carry_roll_ts'), carry_roll_bp=0.0,
        duration_mult=float(inp.get('duration') or 1.0),
        borrow_cost_long_bp=0.0, borrow_cost_short_bp=0.0,       # borrow is handled at portfolio level (plan 9)
        allow_short=False, carry_roll_sell_ts=None,
        mom_window=int(params['mom_window']), ou_mean=None,      # full-sample mean would look ahead
        carry_z_weight=0.0, mr_lookback=int(params['mr_lookback']),
        allow_trend_style=False,
        start_date=pd.Timestamp(start) if (custom and start is not None) else (None if custom else window_start(ts, period)),
        txn_cost_bp=backtest_txn_cost_bp(spread_type, instrument), entry_allowed=None,
        max_hold=BACKTEST_MAX_HOLD_DAYS, fill_lag=BACKTEST_FILL_LAG, confirm_days=BACKTEST_CONFIRM_DAYS,
        pnl_ts=inp['pnl_ts'], force_close=inp['force_close'], min_sigma=0.01,
    )
    return results if isinstance(results, dict) and 'error' not in results else None


def backtest_open_direction(spread_type: str, instrument: str) -> Optional[str]:
    """Return 'BUY'/'SELL' if the backtest is in a position on the latest date,
    'FLAT' if it is not, or None if the backtest could not be run."""
    results = run_instrument_backtest(spread_type, instrument)
    return None if results is None else latest_position(results)


def build_bond_curve_book() -> list:
    """Default Bond-Curve book: every candidate-gated pair instrument (Track A + Track B) of TBondCurve and
    CBondCurve, equal weight, long the first leg (the pair backtest is one-way).  Same universe as
    ``pair_book_summary``.  IDs are ``<spread_type>|<instrument>`` because the same role name exists in both."""
    from ..data import load_spread_data
    recs = []
    for st in ('TBondCurve', 'CBondCurve'):
        snap = load_spread_data(st)
        if not isinstance(snap, pd.DataFrame) or snap.empty or 'gate_reason' not in snap.columns:
            continue
        for i in snap.index:
            if is_pair_instrument(st, i) and not str(snap.at[i, 'gate_reason'] or ''):
                z = pd.to_numeric(pd.Series([snap.at[i, 'Zscore']]), errors='coerce').iloc[0] if 'Zscore' in snap.columns else np.nan
                recs.append({'ID': f'{st}|{i}', 'spread_type': st, 'direction': 'BUY', 'style': 'meanreversion',
                             'Zscore': None if pd.isna(z) else float(z), 'family': snap.at[i, 'family'] if 'family' in snap.columns else ''})
    n = len(recs)
    for r in recs:
        r['weight'] = 1.0 / n
        r['score'] = 1.0
    return recs
