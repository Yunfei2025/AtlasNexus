# -*- coding: utf-8 -*-
"""Monthly style-routed backtest: one continuous, stateful pass over the history.

The monthly review assigns each calendar month a style (``mr`` or ``trend``); the
style is then held fixed for the whole month.  This module walks the daily series
once, routing each day's entry/exit logic through the style its month owns, and
carries position state across month boundaries.

Why a single pass rather than one backtest per month: both engines need a long
warm-up (120-day rolling z-score for MR, ``mom_window``/``vol_window`` for trend),
so month-local runs leave only a handful of usable days per slice and can never
hold a position across a review date.  Signals here are computed once on the full
history and only *routing* is monthly.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ._carry import _carry_accrual
from ._direction import _direction_label
from ._metrics import annualized_sharpe, per_trade_sharpe
from .engine_trend import _z_momentum_state
from ._ou_mean import blended_mr_mean

MR_LOOKBACK = 120
MR_VOL_SPAN = 60

# Route 'trending' months to the trend engine?  Default False.
#
# Measured on the TenorSpread universe (2016-2026, unit positions, fixed
# preset parameters): momentum on these spreads is *negatively*
# autocorrelated at the horizon the trend engine trades -- corr(past 60d
# move, next 60d move) = -0.36 on CGB-10s30s, with a 43.9% directional hit
# rate at 60d.  The spreads do trend at 5-20 days (variance ratio ~1.2) and
# mean-revert beyond 60 days (VR ~0.54); the engine's ~16-day median hold
# with mom_window=30 sits in the crossover dead zone where neither effect is
# live.  Consequently the trend leg lost 509bp (Sharpe -0.37) on CGB-10s30s
# over 10y while the same book traded mean-reversion only returned +219bp,
# and across 14 instruments plain MR was positive on 13 with median Sharpe
# 0.49.  Routing 'trending' months to MR is therefore the default; set True
# to restore the previous behaviour.
ALLOW_TREND_STYLE_DEFAULT = False

_STYLE_ALIASES = {
    'mr': 'mr',
    'mean_reverting': 'mr',
    'mean-reverting': 'mr',
    'meanreversion': 'mr',
    'reversion': 'mr',
    'trend': 'trend',
    'trending': 'trend',
    'momentum': 'trend',
    'mom': 'trend',
}


def canonical_style(value: Any) -> str:
    """Resolve a style/regime alias to ``mr``, ``trend`` or ``skip``."""
    key = str(value or '').strip().lower().replace(' ', '_')
    return _STYLE_ALIASES.get(key, 'skip')


def _clean_series(series: pd.Series) -> pd.Series:
    s = pd.to_numeric(series, errors='coerce').dropna().copy()
    if not isinstance(s.index, pd.DatetimeIndex):
        parsed = pd.to_datetime(s.index, errors='coerce')
        s = s.loc[~parsed.isna()]
        s.index = parsed[~parsed.isna()]
    if getattr(s.index, 'tz', None) is not None:
        s.index = s.index.tz_localize(None)
    return s.sort_index()


def build_monthly_style_schedule(
    spread_ts: pd.Series,
    default_style: str = 'mr',
    *,
    uncertain_policy: str = 'carry_forward',
    allow_trend_style: bool = ALLOW_TREND_STYLE_DEFAULT,
) -> tuple[pd.DataFrame, Dict[pd.Period, str]]:
    """Classify each month's regime point-in-time and assign a fixed style.

    The review runs on the first available observation of each calendar month and
    sees only data up to and including that date.

    ``uncertain_policy``:
        ``carry_forward`` — hold the previous month's style; before any valid
        classification, fall back to ``default_style`` (the plan's rule 3).
        ``skip`` — assign no tradeable style, so the month opens no new position.

    ``allow_trend_style``: when False (the default, see
    ``ALLOW_TREND_STYLE_DEFAULT``), months classified 'trending' are routed to
    the MR engine instead of the trend engine.  The classification itself is
    unchanged and still recorded in the returned schedule (``regime``,
    ``regime_score``), so the audit trail and any regime display stay intact;
    only the *routing* decision changes.

    Returns the audit schedule and a ``{Period: style}`` routing map.
    """
    from curves.calibration.regime import DEFAULT_REGIME_WINDOW, compute_regime_features_dual

    s = _clean_series(spread_ts)
    if len(s) == 0:
        return pd.DataFrame(), {}

    default_style = canonical_style(default_style)
    if default_style == 'skip':
        default_style = 'mr'

    review_dates = s.index.to_series().groupby(s.index.to_period('M')).min()
    if review_dates is None or len(review_dates) == 0:
        return pd.DataFrame(), {}

    prev_style: Optional[str] = None
    rows: List[Dict[str, Any]] = []

    for review_date in review_dates.sort_values().tolist():
        hist = s.loc[:review_date]
        fallback_reason = ''
        score = np.nan

        if len(hist) >= DEFAULT_REGIME_WINDOW + 5:
            # A ~1yr long window is layered on top of the ~3mo short window
            # (compute_regime_features_dual) so a multi-quarter trend isn't
            # vetoed by a short-window consolidation pause inside it -- see
            # the combination rule in curves.calibration.regime. Falls back
            # to the short window alone until enough history accumulates.
            info = compute_regime_features_dual(hist)
            regime = str(info.get('regime', 'uncertain') or 'uncertain').strip().lower()
            score = float(info.get('regime_score', np.nan))
            regime_long = str(info.get('regime_long', 'uncertain') or 'uncertain').strip().lower()
            score_long = float(info.get('regime_score_long', np.nan))
        else:
            regime = 'insufficient_history'
            regime_long = 'insufficient_history'
            score_long = np.nan

        assigned_style = canonical_style(regime)
        if assigned_style == 'trend' and not allow_trend_style:
            # Trend routing is disabled: these spreads' momentum is negatively
            # autocorrelated at the horizon the trend engine trades, so a
            # 'trending' month is still traded mean-reversion. See
            # ALLOW_TREND_STYLE_DEFAULT for the measured rationale.
            assigned_style = 'mr'
            fallback_reason = 'trend->mr (trend routing disabled)'
        if assigned_style == 'skip':
            if uncertain_policy == 'skip':
                fallback_reason = f'{regime}->skip'
            elif prev_style is not None:
                assigned_style = prev_style
                fallback_reason = f'{regime}->previous_style'
            else:
                assigned_style = default_style
                fallback_reason = f'{regime}->default_style'

        rows.append({
            'review_date': pd.Timestamp(review_date),
            'regime': regime,
            'regime_score': score,
            'regime_long': regime_long,
            'regime_score_long': score_long,
            'assigned_style': assigned_style,
            'fallback_reason': fallback_reason,
        })
        if assigned_style in ('mr', 'trend'):
            prev_style = assigned_style

    schedule = pd.DataFrame(rows)
    month_to_style = {
        pd.Timestamp(r['review_date']).to_period('M'): r['assigned_style']
        for r in rows
        if r['assigned_style'] in ('mr', 'trend')
    }
    return schedule, month_to_style


def _align_to(ts: Optional[pd.Series], index: pd.Index) -> Optional[pd.Series]:
    """Forward-fill ``ts`` onto ``index`` (tz-naive datetimes); None passes through."""
    if ts is None:
        return None
    t = ts.copy()
    if not isinstance(t.index, pd.DatetimeIndex):
        t.index = pd.to_datetime(t.index, errors='coerce')
    if getattr(t.index, 'tz', None) is not None:
        t.index = t.index.tz_localize(None)
    return t.reindex(index, method='ffill')


def mr_signals(
    s: pd.Series,
    ou_mean: Optional[float],
    mr_lookback: int,
    mr_vol_span: int,
    cr_long: Optional[pd.Series],
    carry_z_weight: float,
    min_sigma: Optional[float] = None,
) -> tuple[pd.Series, pd.Series, pd.Series]:
    """(zscore, composite_z, ewm_std): the MR signals ``run_monthly_style_backtest`` trades on.

    The stop is checked on ``zscore``; entries and the target on ``composite_z``. Shared with
    Books (``backtest_state.mr_exit_levels_bp``) so its stop/target levels are the backtest's own.
    ``cr_long`` is the BUY carry already aligned to ``s.index`` (see ``_align_to``).
    """
    rolling_mean = blended_mr_mean(s, ou_mean, lookback=int(mr_lookback))
    ewm_std = s.ewm(span=max(int(mr_vol_span), 2), min_periods=max(int(mr_vol_span), 2)).std()
    if min_sigma is not None:
        # Floor on the scale (same units as ``s``): a quiet spread would otherwise turn
        # sub-noise moves into huge z-scores. Default None = unchanged behaviour.
        ewm_std = ewm_std.clip(lower=float(min_sigma))
    zscore = (s - rolling_mean) / ewm_std.replace(0, np.nan)
    zscore = zscore.replace([np.inf, -np.inf], np.nan)

    # Carry-adjusted composite z-score for MR entries/exits (opt-in via
    # carry_z_weight). Ported from the parked
    # engine_hybrid prototype: carry is scaled to the ~30d entry-decision
    # horizon, expressed in the same units as ewm_std, clipped to ±1.5 so a
    # single instrument's carry can shift but not dominate the price signal.
    # NOTE on units: carry is in % of reference notional, ewm_std is a spread level in % - they differ by
    # the duration (P&L is dspread x duration_mult), so this over-weights carry by about that factor.
    # Dividing by duration_mult is the dimensionally right form, but with the same weight it removes most of
    # the tilt and cuts the saved default book's Sharpe 2.91 -> 2.61 (2.56 with no tilt at all): the weight
    # and the +-1.5 clip are tuned against the current scale. Re-tune them together if this is ever changed.
    if carry_z_weight and cr_long is not None:
        carry_sigma = ((cr_long * 30.0 / 90.0) / ewm_std.replace(0, np.nan)).clip(-1.5, 1.5).fillna(0.0)
        composite_z = zscore - float(carry_z_weight) * carry_sigma
    else:
        composite_z = zscore
    return zscore, composite_z, ewm_std


def run_monthly_style_backtest(
    spread_ts: pd.Series,
    month_to_style: Dict[pd.Period, str],
    *,
    entry_z: float = 2.0,
    exit_z: float = 0.5,
    # 3.0, not 4.0: the MR stop only became functional once the same-direction
    # re-entry lockout was added (it previously churned one loss into many
    # 1-day records with total P&L unchanged). Measured on the 25-instrument
    # TenorSpread book at its own preset (entry 2.5 / exit 0.25 / min_hold 10):
    # maxDD 1699 -> 1076bp (-37%) and Sharpe 1.686 -> 1.706, for -15% P&L.
    stop_z: float = 3.0,
    min_hold: int = 7,
    theta_z: float = 1.25,
    mom_window: int = 20,
    vol_window: int = 60,
    trailing_mult: float = 3.0,
    allow_short: bool = True,
    reentry_cooldown: int = 3,
    # ~5 trading weeks. The monthly router only re-reviews once per calendar
    # month, so a trend_state flip that happens early in a month can already
    # be 2-4 weeks stale by the time that month's review grants 'trend'
    # permission -- 15 (3 weeks) was tight enough to silently block entry
    # into a still-fresh trend leg for a full review cycle.
    trend_max_flip_age: int = 25,
    max_hold: Optional[int] = None,
    fill_lag: int = 0,
    confirm_days: int = 1,
    carry_roll_ts: Optional[pd.Series] = None,
    carry_roll_bp: float = 0.0,
    duration_mult: float = 1.0,
    borrow_cost_long_bp: float = 0.0,
    borrow_cost_short_bp: float = 0.0,
    spread_type: Optional[str] = None,
    tenor_ratio: float = 1.0,
    carry_roll_sell_ts: Optional[pd.Series] = None,
    mr_vol_span: int = MR_VOL_SPAN,
    ou_mean: Optional[float] = None,
    carry_z_weight: float = 0.0,
    mr_lookback: int = MR_LOOKBACK,
    start_date: Optional[pd.Timestamp] = None,
    carry_gate: Optional[bool] = None,
    txn_cost_bp: Any = 0.0,
    entry_allowed: Optional[pd.Series] = None,
    pnl_ts: Optional[pd.Series] = None,
    force_close: Optional[pd.Series] = None,
    reopen_on_force_close: bool = True,
    min_sigma: Optional[float] = None,
) -> Dict[str, Any]:
    """Run a continuous backtest whose entry style is routed by month.

    ``pnl_ts``: optional LEVEL series that prices the position, in the same sign convention as
    ``spread_ts`` (position +1 gains when it rises). Signals (z-scores, trend state) always come from
    ``spread_ts``; entry/exit/mark-to-market use ``pnl_ts`` when given. This separates the signal from the
    tradable P&L, e.g. a regression residual as the signal and a cumulated DV01-weighted two-leg change on
    the SAME bonds as the P&L (role-based instruments whose legs change, see
    docs/dev/tbondcurve-cbondcurve-pair-signal-plan.md). Only differences of ``pnl_ts`` matter. Default None
    prices on ``spread_ts`` (unchanged).

    ``force_close``: optional date-indexed bool Series. On a True date an open position is closed at that
    bar's ``pnl_ts`` level with ``exit_reason='leg_change'`` (no fill lag: the instrument itself changed),
    paying the exit cost. With ``reopen_on_force_close`` it reopens the same direction on the same bar
    (paying the entry cost, restarting the hold clock) if the signal has not yet reached the exit band.
    Missing dates = False.

    ``min_sigma``: optional floor on the EWMA scale of the MR z-score, in the units of ``spread_ts``.
    One-way trading uses the existing ``allow_short=False`` on a sign-normalised series.

    ``txn_cost_bp``: execution cost charged on EACH side (entry and exit), in bp
    of spread yield already summed over the package's legs (half bid-offer x sum
    of absolute leg weights, see ``settings.liquidity.side_cost_bp``). It is
    converted to P&L units with ``duration_mult`` (cost = txn_cost_bp x
    duration_mult) and booked against price P&L when the trade opens and again
    when it closes, so equity/capital/trade tables are all net of it. Default 0
    keeps every older caller gross. May also be a date-indexed Series (point-in-time liquidity buckets): the value
    on the entry/exit date (last known) applies. ``entry_allowed``: optional date-indexed bool Series; a new
    position opens only on dates where it is True (missing dates = allowed). Exits are never blocked.

    ``month_to_style`` maps a monthly ``pd.Period`` to ``mr``/``trend``; months
    absent from the map (or mapped to anything else) open no new position, but an
    already-open position is *not* force-closed by the absence of a style — only a
    genuine change from one tradeable style to a different tradeable style closes
    it, with ``exit_reason='monthly_style_change'``, and only once the position
    has cleared ``min_hold`` (same holding-period protection as the other exits).

    ``ou_mean``: static OU long-run mean (``StatInfo['mean']``) used as the MR
    fair-value anchor in place of the plain rolling mean when the caller has
    established via ADF that the series is stationary — see the matching
    parameter/rationale in ``engine_mr.run_spread_backtest``. Note the monthly
    regime router (``compute_regime_features``) already independently decides
    *when* MR-style entries are allowed via its own trend/mean-reversion
    voting ensemble; ``ou_mean`` only changes *where* the MR anchor sits during
    those months, it does not change which months are eligible.

    ``fill_lag``: 0 fills every entry and exit at the signal-day close (the original
    assumption). 1 sends a market order filled at the NEXT day's close (Phase 2c of
    docs/plans/alpha_judgement_to_rules.md): the decision still uses day-t data only,
    the fill price, date and cost are day t+1's. Exits (target/stop/style change) are
    delayed the same way. 2 = filled two closes later (used to test lagging valuations).

    ``confirm_days``: an MR entry needs the carry-adjusted z beyond ``entry_z`` on this many
    consecutive closes (1 = today only, the original rule).

    ``max_hold``: optional time stop (calendar days) for MR trades. ``None``
    disables it (prior behaviour). Without it a losing MR position can sit open
    for many months waiting for ``exit_z`` -- measured on CGBRepo7d-5y, a single
    242-day short cost -62.6bp, more than the whole book's profit.

    Stop-loss re-entry: a stop fires at a z strictly beyond ``entry_z``, so the
    MR entry test is still satisfied on the very same bar. The engine therefore
    locks out further same-direction MR entries until the signal recovers back
    inside the entry band. Before this, ``stop_z`` was a silent no-op: lowering
    it only split one losing trade into many 1-day 'stop_loss' records while
    total P&L stayed bit-identical.

    ``carry_gate``: no new MR entry in a direction whose carry is negative (``position x carry < 0``,
    carry in the engine-LONG orientation of ``carry_roll_ts``). ``None`` follows
    ``settings.general.ALPHA_CARRY_GATE_ENABLED`` for TenorSpread (stored carry funded) and is always
    on for SwapSpread (swap net pay, funding inside). It gates entries only: open trades are never closed by it.

    ``carry_z_weight``: opt-in blend of carry into the MR entry/exit signal
    (0.0 = disabled, matches prior behaviour exactly). Carry is converted to
    z-units the same way as the parked ``engine_hybrid`` prototype (carry
    scaled to the entry horizon then divided by the same vol used for
    ``zscore``, clipped to ±1.5) and subtracted: ``composite_z = zscore -
    carry_z_weight * carry_sigma``. A spread paying positive BUY carry needs a
    smaller adverse price z to trigger a long (z <= -entry_z), and a spread
    with low/negative carry needs a smaller push to trigger a short (z >=
    entry_z) -- i.e. high carry biases toward long, low carry biases toward
    short, matching the desk convention. Only the MR branch's entry/exit
    comparisons use the composite; the trend branch and all P&L/accrual are
    unaffected.

    ``mr_lookback``: trailing window (trading days) for the plain rolling-mean
    fair-value anchor in ``blended_mr_mean`` (default ``MR_LOOKBACK``=120,
    matches prior behaviour). Measured across the 38-instrument TenorSpread
    book (10y each), 120 wins on median/mean Sharpe and total P&L versus a
    252-day window, but a handful of instruments that have drifted
    one-directionally over the past year (e.g. CGBRepo7d-5y) score
    meaningfully better with a longer window, since a short lookback keeps
    chasing a moving mean on those names. Exposed per-instrument via the
    Individual Spread backtest panel's "Lookback Window" dropdown rather than
    changed globally.

    ``start_date``: first date the backtest may trade (starts flat). Signals
    are still computed on the whole ``spread_ts`` so they are warmed up at the
    window start; returned series and the equity curve cover only
    ``>= start_date``. Callers should pass the FULL history plus this date
    rather than ``ts.tail(period)``: truncating first starves the 120d anchor
    and the regime router (``build_monthly_style_schedule`` returns
    'insufficient_history' -> default MR for the first months), which on
    CGB-10s30s at 2y routed 11/25 months to MR instead of trend and turned
    +321bp into -2bp over the same 504 days.
    """
    s = _clean_series(spread_ts)
    if s is None or len(s) < 60:
        return {'error': 'Insufficient data'}

    styles = {}
    for period, value in (month_to_style or {}).items():
        try:
            key = period if isinstance(period, pd.Period) else pd.Period(period, 'M')
        except Exception:
            continue
        styles[key] = canonical_style(value)

    # ---- Signals, computed once on the whole history -------------------------
    # Fair-value anchor: the OU long-run mean for the trailing STAT_WINDOW
    # months when the caller supplies one (ADF-confirmed stationary series,
    # see ``ou_mean`` docstring above), blended with a plain rolling(120) mean
    # for older history (``_ou_mean.blended_mr_mean`` — the OU mean is a
    # current-regime estimate and should not be projected back over years of
    # history it was never calibrated on). Either way the scale is an EWMA
    # volatility over the shorter mr_vol_span: a flat rolling(120) std blends
    # in whatever vol regime sits in the trailing year, so once the market
    # settles into a materially quieter range the same absolute price swing
    # can no longer clear a fixed entry_z threshold -- entries silently stop
    # even though the spread is still moving in relative terms. EWMA reacts
    # within its span instead of carrying stale high-vol history, which keeps
    # the z-score's entry rate roughly stable across vol regimes.
    # The carry-adjusted composite (see mr_signals) is built below once carry is aligned.
    cr_long = _align_to(carry_roll_ts, s.index)
    cr_sell = _align_to(carry_roll_sell_ts, s.index)
    cr_fallback = (carry_roll_bp or 0.0) / 100.0
    zscore, composite_z, ewm_std = mr_signals(s, ou_mean, int(mr_lookback), int(mr_vol_span),
                                              cr_long, carry_z_weight, min_sigma)

    trend_state, z_mom, _sigma_ewm = _z_momentum_state(
        s, theta_z=float(theta_z), mom_window=int(mom_window), vol_window=int(vol_window)
    )
    trend_state = trend_state.reindex(s.index).ffill().fillna(0.0)
    z_mom = z_mom.reindex(s.index)
    trend_vol = s.diff().rolling(int(vol_window)).std()

    # Bars since trend_state last flipped, and which flip "run" each bar
    # belongs to. The monthly router can grant 'trend' permission weeks after
    # the underlying flip actually happened (state changed mid-month but the
    # month wasn't reviewed/assigned trend until the next review date) --
    # entering fresh on a flip that is already stale, with no prior position
    # taken on it, risks buying a move that is largely over. flip_age gates
    # this *first* entry on a flip to a freshness window.
    #
    # It must NOT gate a *re*-entry on a flip we already traded: a position
    # opened promptly on a fresh flip and then stopped out on a pullback
    # (trailing stop) still has a live, correctly-directioned trend_state --
    # the "stale, already-over move" risk the age check exists for does not
    # apply, since we were already in the trade before it went stale. Without
    # this distinction, a signal that stays valid for months (as directional
    # curve trends often do) but gets trailing-stopped once early can lock
    # the strategy flat for the rest of the run: age keeps climbing past the
    # threshold and no re-entry is ever allowed until the state flips again,
    # even in the wrong direction.
    _flip = trend_state.ne(trend_state.shift()).to_numpy().copy()
    _flip[0] = True
    flip_age = np.zeros(len(trend_state), dtype=float)
    flip_run_id = np.zeros(len(trend_state), dtype=int)
    _since = 0
    _run = -1
    for _i in range(len(trend_state)):
        if _flip[_i]:
            _since = 0
            _run += 1
        flip_age[_i] = _since
        flip_run_id[_i] = _run
        _since += 1

    price_arr = s.to_numpy(dtype=float)
    if pnl_ts is not None:
        # Level used for fills and marks; forward-filled onto the signal index. A leading gap is
        # back-filled with the first value, which cannot change any P&L (only differences count).
        _pl = _align_to(pnl_ts, s.index)
        pnl_arr = _pl.ffill().bfill().to_numpy(dtype=float)
    else:
        pnl_arr = price_arr
    if force_close is not None:
        _fc = force_close.copy()
        if not isinstance(_fc.index, pd.DatetimeIndex):
            _fc.index = pd.to_datetime(_fc.index, errors='coerce')
        if getattr(_fc.index, 'tz', None) is not None:
            _fc.index = _fc.index.tz_localize(None)
        force_arr = _fc.reindex(s.index).fillna(False).to_numpy(dtype=bool)
    else:
        force_arr = None
    idx_arr = s.index
    z_arr = zscore.to_numpy(dtype=float)
    cz_arr = composite_z.to_numpy(dtype=float)
    if carry_gate is None:
        from settings.general import ALPHA_CARRY_GATE_ENABLED
        # SwapSpread carry is a swap net-pay figure (floating vs fixed, funding already in it),
        # so its gate is always on; TenorSpread's follows the settings switch.
        carry_gate = (bool(ALPHA_CARRY_GATE_ENABLED) and spread_type == 'TenorSpread') or spread_type == 'SwapSpread'
    cr_gate_arr = cr_long.to_numpy(dtype=float) if (carry_gate and cr_long is not None) else None

    def _carry_ok(i: int, direction: int) -> bool:
        """False when ``direction`` (+1 long / -1 short) would be entered against negative carry."""
        if cr_gate_arr is None or not np.isfinite(cr_gate_arr[i]):
            return True
        return direction * cr_gate_arr[i] >= 0.0

    st_arr = trend_state.to_numpy(dtype=float)
    vol_arr = trend_vol.to_numpy(dtype=float)
    periods = s.index.to_period('M')
    cr_long_arr = cr_long.to_numpy(dtype=float) if cr_long is not None else None
    cr_sell_arr = cr_sell.to_numpy(dtype=float) if cr_sell is not None else None

    def _cr_at(i: int, pos: int) -> float:
        arr = cr_sell_arr if (pos == -1 and cr_sell_arr is not None) else cr_long_arr
        if arr is None:
            return cr_fallback
        v = arr[i]
        return float(v) if np.isfinite(v) else 0.0

    # Warm-up: the first index at which *either* engine could act.  MR needs its
    # full rolling window (the caller's mr_lookback, not the module default --
    # see the matching fix at the MR entry gate below); trend needs momentum +
    # vol windows.
    trend_start = max(int(vol_window), int(mom_window)) + 1
    start_i = min(int(mr_lookback), trend_start)
    start_i = max(start_i, 1)
    if start_date is not None:
        start_i = max(start_i, int(s.index.searchsorted(pd.Timestamp(start_date))))
    if start_i >= len(s):
        return {'error': 'Insufficient data'}

    trades: List[Dict[str, Any]] = []
    position = 0
    entry_date = None
    entry_price = None
    entry_zscore = None
    entry_style = None
    best_fav = None
    cooldown = max(int(reentry_cooldown), 0)
    last_exit_index = -10 ** 9
    last_exit_dir = 0
    last_exit_flip_run = -1  # flip_run_id of the trend trade we last closed, if any
    # MR stop-loss lockout. A stop fires at a z MORE extreme than entry_z, so the
    # MR entry condition is still true on the same bar -- without this the engine
    # re-entered the identical position every bar, fragmenting one losing trade
    # into dozens of 1-day "stop_loss" records with the total P&L unchanged
    # (stop_z was effectively a no-op). Require z to recover back inside the
    # entry band before the same direction may be re-entered.
    mr_stop_lock_dir = 0
    realized_pnl = 0.0
    realized_capital = 0.0
    realized_carry = 0.0
    open_cr_sum = 0.0
    # Per-side execution cost in the engine's percent-of-price units (equity is x100 -> bp).
    _cost_ts = txn_cost_bp if isinstance(txn_cost_bp, pd.Series) else None
    _cost_scalar = 0.0 if _cost_ts is not None else float(txn_cost_bp or 0.0)
    _allow_ts = entry_allowed if isinstance(entry_allowed, pd.Series) else None
    entry_cost_pct = 0.0

    def _cost_at(date) -> float:
        bp = _cost_scalar
        if _cost_ts is not None:
            v = _cost_ts.asof(pd.Timestamp(date))
            bp = float(v) if pd.notna(v) else float(_cost_ts.dropna().iloc[0]) if _cost_ts.notna().any() else 0.0
        return bp / 100.0 * float(duration_mult)

    def _entry_ok(date) -> bool:
        if _allow_ts is None:
            return True
        v = _allow_ts.asof(pd.Timestamp(date))
        return True if pd.isna(v) else bool(v)

    _lag_n = max(0, int(fill_lag or 0))
    _lag = _lag_n > 0
    _confirm = max(1, int(confirm_days or 1))
    pending_entry = None   # (direction, style, signal z) to open at the next bar
    pending_exit = None    # (reason, signal z) to close at the next bar

    equity_dates: List[pd.Timestamp] = []
    equity_values: List[float] = []
    capital_values: List[float] = []
    carry_values: List[float] = []
    style_used: List[str] = []

    def _close(i: int, date, px: float, reason: str, exit_z_val: float) -> None:
        nonlocal position, entry_date, entry_price, entry_zscore, entry_style, best_fav
        nonlocal realized_pnl, realized_capital, realized_carry, open_cr_sum
        nonlocal last_exit_index, last_exit_dir, last_exit_flip_run
        nonlocal mr_stop_lock_dir, entry_cost_pct

        days_held = (date - entry_date).days if entry_date is not None else 0
        price_pnl = (px - entry_price) * position * duration_mult
        carry_income = _carry_accrual(
            position, entry_date, date, days_held,
            carry_roll_ts, carry_roll_bp,
            borrow_cost_long_bp, borrow_cost_short_bp,
            spread_type, tenor_ratio, carry_roll_sell_ts,
        )
        # The entry-side cost was booked when the trade opened; book the exit side now.
        exit_cost_pct = _cost_at(date)
        realized_pnl += price_pnl + carry_income - exit_cost_pct
        realized_capital += price_pnl * 100.0 - exit_cost_pct * 100.0
        realized_carry += carry_income * 100.0
        open_cr_sum = 0.0
        direction = _direction_label(position)
        trades.append({
            'txn_cost': (entry_cost_pct + exit_cost_pct) * 100.0,
            'entry_date': entry_date,
            'exit_date': date,
            'direction': direction,
            'entry_price': entry_price,
            'exit_price': px,
            'entry_z': entry_zscore,
            'exit_z': exit_z_val,
            'spd_chg': (px - entry_price) * position * 100.0,
            'cr_acc': carry_income * 100.0,
            'duration': duration_mult,
            'days_held': days_held,
            'exit_reason': reason,
            'style': entry_style,
        })
        entry_cost_pct = 0.0
        last_exit_index = i
        last_exit_dir = position
        last_exit_flip_run = int(flip_run_id[i]) if entry_style == 'trend' else -1
        # Arm the lockout only for MR stops; a 'target' exit already left the
        # entry band on its own and needs no lockout.
        if reason == 'stop_loss' and entry_style == 'mr':
            mr_stop_lock_dir = position
        position = 0
        entry_date = None
        entry_price = None
        entry_zscore = None
        entry_style = None
        best_fav = None

    def _request_close(i: int, date, px: float, reason: str, exit_z_val: float) -> None:
        nonlocal pending_exit
        if _lag:
            if pending_exit is None:
                pending_exit = (reason, exit_z_val, i + _lag_n)
        else:
            _close(i, date, px, reason, exit_z_val)

    prev_style = None
    for i in range(start_i, len(s)):
        date = idx_arr[i]
        px = float(pnl_arr[i])
        z = float(z_arr[i])
        cz = float(cz_arr[i])
        st = float(st_arr[i])
        vol = float(vol_arr[i])
        style = styles.get(periods[i], 'skip')

        # ---- Orders decided on the previous bar fill at this bar's close (fill_lag=1)
        if _lag and pending_exit is not None and i >= pending_exit[2]:
            if position != 0:
                _close(i, date, px, pending_exit[0], pending_exit[1])
            pending_exit = None
        if _lag and pending_entry is not None and i >= pending_entry[3]:
            if position == 0:
                position, entry_style, entry_zscore = pending_entry[:3]
                entry_date, entry_price = date, px
                best_fav = px if entry_style == 'trend' else None
                entry_cost_pct = _cost_at(date)
                realized_pnl -= entry_cost_pct
                realized_capital -= entry_cost_pct * 100.0
            pending_entry = None

        # ---- Leg change (role-based instruments): the packages' bonds changed today, so close the
        # old package at today's level and, if the thesis is still live, open the new one.
        if force_arr is not None and force_arr[i] and position != 0:
            _dir = position
            _close(i, date, px, 'leg_change', z)
            pending_exit = None
            if (reopen_on_force_close and np.isfinite(cz) and _entry_ok(date)
                    and ((_dir == -1 and allow_short and cz > exit_z) or (_dir == 1 and cz < -exit_z))):
                position = _dir
                entry_date, entry_price, entry_zscore, entry_style = date, px, z, 'mr'
                entry_cost_pct = _cost_at(date)
                realized_pnl -= entry_cost_pct
                realized_capital -= entry_cost_pct * 100.0

        # ---- Monthly style change: close an open position that no longer
        # matches its month's assigned style.  A month with no tradeable style
        # ('skip') does not force a close; it only blocks new entries. Gated by
        # min_hold like the other trend/MR exits below -- otherwise a single
        # review month where the 60d regime vote dips into 'mean_reverting' or
        # 'uncertain' during a pullback inside a persistent trend force-closes
        # the position days into the trade, regardless of holding period.
        if position != 0:
            days_held = (date - entry_date).days if entry_date is not None else 0
            if (style in ('mr', 'trend') and entry_style != style and style != prev_style
                    and days_held >= min_hold):
                _request_close(i, date, px, 'monthly_style_change', z)

        # ---- Exits, evaluated with the style that opened the trade -----------
        if position != 0 and pending_exit is None:
            days_held = (date - entry_date).days if entry_date is not None else 0

            if entry_style == 'trend':
                if best_fav is None:
                    best_fav = px
                best_fav = max(best_fav, px) if position == 1 else min(best_fav, px)

                trailing_stop = False
                if np.isfinite(vol) and vol > 0 and trailing_mult > 0:
                    move = (best_fav - px) if position == 1 else (px - best_fav)
                    # Gated by min_hold like the other trend exits: a trailing
                    # stop this tight (multiples of a 60d daily-change std)
                    # otherwise fires on ordinary pullbacks days into a trade
                    # that is part of a multi-year trend, well before the
                    # trend itself has actually turned.
                    trailing_stop = days_held >= min_hold and move >= trailing_mult * vol

                flip = (position == 1 and st < 0) or (position == -1 and st > 0)
                if trailing_stop:
                    _request_close(i, date, px, 'trailing', z)
                elif days_held >= min_hold and flip:
                    _request_close(i, date, px, 'flip', z)

            elif np.isfinite(z):
                exit_reason = None
                if days_held >= min_hold:
                    if position == 1 and cz >= -exit_z:
                        exit_reason = 'target'
                    elif position == -1 and cz <= exit_z:
                        exit_reason = 'target'
                if exit_reason is None:
                    # Stop-loss stays on the raw price z-score: carry should
                    # make entries/targets easier to reach, not soften the
                    # risk-control exit that protects against an adverse move.
                    if position == 1 and z < -stop_z:
                        exit_reason = 'stop_loss'
                    elif position == -1 and z > stop_z:
                        exit_reason = 'stop_loss'
                # Time stop: an MR thesis that has not converged within
                # max_hold days is stale (variance ratio keeps falling out to
                # 120d on these spreads, so waiting longer is not rewarded).
                # Checked last so a genuine target/stop keeps its own reason.
                if exit_reason is None and max_hold is not None and days_held >= int(max_hold):
                    exit_reason = 'max_hold'
                if exit_reason is not None:
                    _request_close(i, date, px, exit_reason, z)

        # ---- Entries, gated by the current month's style ---------------------
        if position == 0 and pending_entry is None and style in ('mr', 'trend'):
            if style == 'mr':
                # mr_lookback (the caller's param, e.g. a saved per-instrument
                # override), not the module default MR_LOOKBACK -- previously
                # hardcoded here, so a shortened mr_lookback correctly sped up
                # the fair-value anchor (rolling_mean above) but MR entries
                # stayed blocked until the module's 120-bar default anyway.
                if i >= int(mr_lookback) and np.isfinite(cz):
                    # Release the stop lockout once the signal has genuinely
                    # recovered back inside the entry band.
                    if mr_stop_lock_dir == 1 and cz > -entry_z:
                        mr_stop_lock_dir = 0
                    elif mr_stop_lock_dir == -1 and cz < entry_z:
                        mr_stop_lock_dir = 0

                    # allow_short gates the MR short entry too (it previously
                    # only gated trend entries, so BUY-only names -- LGB/MTN/NCD,
                    # whose credit bond can't be shorted -- still went SHORT).
                    _ok = _entry_ok(date)
                    _prev = cz_arr[max(0, i - _confirm + 1):i + 1]
                    _hi = _confirm == 1 or (len(_prev) == _confirm and bool(np.all(_prev >= entry_z)))
                    _lo = _confirm == 1 or (len(_prev) == _confirm and bool(np.all(_prev <= -entry_z)))
                    if cz >= entry_z and _hi and mr_stop_lock_dir != -1 and allow_short and _ok and _carry_ok(i, -1):
                        position = -1
                    elif cz <= -entry_z and _lo and mr_stop_lock_dir != 1 and _ok and _carry_ok(i, 1):
                        position = 1
                    if position != 0 and _lag:
                        pending_entry, position = (position, 'mr', z, i + _lag_n), 0
                    elif position != 0:
                        entry_date, entry_price, entry_zscore, entry_style = date, px, z, 'mr'
                        entry_cost_pct = _cost_at(date)
                        realized_pnl -= entry_cost_pct
                        realized_capital -= entry_cost_pct * 100.0
            else:
                # Freshness only gates the *first* entry taken on a given
                # trend_state flip. A re-entry on the same still-active flip
                # (e.g. after a trailing-stop pullback exit) is not "chasing
                # a stale move" -- we were already in that exact trade, so it
                # bypasses the age check and only waits out reentry_cooldown.
                same_flip_reentry = last_exit_flip_run == flip_run_id[i]
                fresh_enough = same_flip_reentry or flip_age[i] <= trend_max_flip_age
                if i >= trend_start and fresh_enough and _entry_ok(date):
                    can_long = not (last_exit_dir == 1 and (i - last_exit_index) <= cooldown)
                    can_short = not (last_exit_dir == -1 and (i - last_exit_index) <= cooldown)
                    if st > 0 and can_long:
                        position = 1
                    elif allow_short and st < 0 and can_short:
                        position = -1
                    if position != 0 and _lag:
                        pending_entry, position = (position, 'trend', z if np.isfinite(z) else np.nan, i + _lag_n), 0
                    elif position != 0:
                        entry_date, entry_price, entry_style = date, px, 'trend'
                        entry_zscore = z if np.isfinite(z) else np.nan
                        best_fav = px
                        entry_cost_pct = _cost_at(date)
                        realized_pnl -= entry_cost_pct
                        realized_capital -= entry_cost_pct * 100.0

        # ---- Daily mark-to-market -------------------------------------------
        if position != 0 and entry_price is not None:
            open_cr_sum += _cr_at(i, position)
            open_carry_pct = position * open_cr_sum / 90.0
            if spread_type not in ('TenorSpread', 'BondCurve', 'BondSwap',
                                   'TBondCurve', 'CBondCurve', 'TBondSwap', 'CBondSwap'):
                bc = borrow_cost_long_bp if position == 1 else borrow_cost_short_bp
                days_open = (date - entry_date).days if entry_date else 0
                open_carry_pct -= abs(bc) / 100.0 * days_open / 365.0
            open_cap_pct = (px - entry_price) * position * duration_mult
            mtm = realized_pnl + open_cap_pct + open_carry_pct
            cap_daily = realized_capital + open_cap_pct * 100.0
            cr_daily = realized_carry + open_carry_pct * 100.0
        else:
            mtm = realized_pnl
            cap_daily = realized_capital
            cr_daily = realized_carry

        equity_dates.append(pd.Timestamp(date))
        equity_values.append(float(mtm))
        capital_values.append(float(cap_daily))
        carry_values.append(float(cr_daily))
        style_used.append(style)
        if style in ('mr', 'trend'):
            prev_style = style

    equity_ts = pd.Series(equity_values, index=pd.DatetimeIndex(equity_dates), name='equity_bp')

    open_trade = None
    if position != 0 and entry_price is not None and equity_dates:
        last_date = equity_dates[-1]
        last_price = float(pnl_arr[-1])
        days_open = (last_date - entry_date).days if entry_date else 0
        # Net of the entry-side cost already booked in realized P&L (exit side is not paid yet).
        open_cap_bp = (last_price - entry_price) * position * duration_mult * 100.0 - entry_cost_pct * 100.0
        open_carry_bp = open_cr_sum * position / 90.0 * 100.0
        direction = _direction_label(position)
        open_trade = {
            'entry_date': entry_date,
            'direction': direction,
            'entry_price': entry_price,
            'entry_z': entry_zscore,
            'current_date': last_date,
            'current_price': last_price,
            'days_held': days_open,
            'capital_open': open_cap_bp,
            'carry_open': open_carry_bp,
            'pnl_open': open_cap_bp + open_carry_bp,
            'style': entry_style,
            'status': 'OPEN',
        }
        if _lag and pending_exit is not None:
            # Exit decided on the last close, to be sent at market next day: the live target is flat.
            open_trade['status'] = 'EXIT PENDING'
            open_trade['pending_exit_reason'] = pending_exit[0]
    elif _lag and pending_entry is not None and equity_dates:
        # Entry decided on the last close, to be sent at market next day. Reported as the open
        # trade (status ENTRY PENDING) so the live book's target matches the signal-day view.
        _dir, _sty, _z = pending_entry[:3]
        open_trade = {
            'entry_date': equity_dates[-1],
            'direction': _direction_label(_dir),
            'entry_price': float(pnl_arr[-1]),
            'entry_z': _z,
            'current_date': equity_dates[-1],
            'current_price': float(pnl_arr[-1]),
            'days_held': 0,
            'capital_open': 0.0,
            'carry_open': 0.0,
            'pnl_open': 0.0,
            'style': _sty,
            'status': 'ENTRY PENDING',
        }

    style_ts = pd.Series(style_used, index=pd.DatetimeIndex(equity_dates), dtype=object, name='style')

    base = {
        'spread_ts': s,
        'zscore_ts': zscore,
        'composite_signal_ts': composite_z,
        'trend_state_ts': trend_state,
        'norm_mom_ts': z_mom,
        'style_ts': style_ts,
        'carry_roll_ts': carry_roll_ts,
        'entry_z': entry_z,
        'exit_z': exit_z,
        'stop_z': stop_z,
        'mr_lookback': int(mr_lookback),
        'theta_z': float(theta_z),
        'trend_max_flip_age': int(trend_max_flip_age),
        'open_trade': open_trade,
    }
    if pnl_ts is not None:
        base['pnl_level_ts'] = pd.Series(pnl_arr, index=s.index, name='pnl_level')
    if start_date is not None:
        _t0 = idx_arr[start_i]
        for _k in ('spread_ts', 'zscore_ts', 'composite_signal_ts', 'trend_state_ts',
                   'norm_mom_ts', 'carry_roll_ts'):
            _v = base.get(_k)
            if isinstance(_v, pd.Series):
                base[_k] = _v.loc[_v.index >= _t0]

    if not trades:
        base.update({
            'trades': [],
            'trades_df': pd.DataFrame(),
            'n_trades': 0,
            'total_pnl': 0.0,
            'win_rate': 0.0,
            'avg_pnl': 0.0,
            'avg_hold': 0.0,
            'sharpe': 0.0,
            'max_drawdown': 0.0,
            'cum_pnl': np.array([]),
            'equity_ts': equity_ts * 100.0,
            'capital_ts': pd.Series(capital_values, index=pd.DatetimeIndex(equity_dates)),
            'carry_ts': pd.Series(carry_values, index=pd.DatetimeIndex(equity_dates)),
        })
        return base

    trades_df = pd.DataFrame(trades)
    trades_df['spd_chg'] = trades_df['spd_chg'].astype(float)
    trades_df['cr_acc'] = trades_df['cr_acc'].astype(float)
    trades_df['duration'] = trades_df['duration'].astype(float)
    trades_df['txn_cost'] = trades_df['txn_cost'].astype(float)
    trades_df['pnl_trade'] = trades_df['duration'] * trades_df['spd_chg'] + trades_df['cr_acc'] - trades_df['txn_cost']
    trades_df['capital_cum'] = (trades_df['duration'] * trades_df['spd_chg'] - trades_df['txn_cost']).cumsum()
    trades_df['carry_cum'] = trades_df['cr_acc'].cumsum()
    trades_df['pnl_cum'] = trades_df['pnl_trade'].cumsum()

    pnls = trades_df['pnl_trade'].to_numpy(dtype=float)
    n_trades = int(len(trades_df))
    equity_ts = equity_ts * 100.0
    eq_vals = equity_ts.dropna().to_numpy(dtype=float)
    max_dd = float((np.maximum.accumulate(eq_vals) - eq_vals).max()) if len(eq_vals) else 0.0
    std = float(np.nanstd(pnls))

    base.update({
        'trades': trades_df.to_dict('records'),
        'trades_df': trades_df,
        'n_trades': n_trades,
        'total_pnl': float(np.nansum(pnls)),
        'win_rate': float((pnls > 0).sum() / n_trades * 100.0),
        'avg_pnl': float(np.nanmean(pnls)),
        'avg_hold': float(trades_df['days_held'].mean()),
        'sharpe': annualized_sharpe(equity_ts),
        'sharpe_per_trade': per_trade_sharpe(pnls, n_trades),
        'max_drawdown': max_dd,
        'cum_pnl': np.nancumsum(pnls),
        'equity_ts': equity_ts,
        'capital_ts': pd.Series(capital_values, index=pd.DatetimeIndex(equity_dates)),
        'carry_ts': pd.Series(carry_values, index=pd.DatetimeIndex(equity_dates)),
    })
    return base
