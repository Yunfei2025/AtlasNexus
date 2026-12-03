# -*- coding: utf-8 -*-
"""Mean-reversion backtest engine using z-score-only signal entries."""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import numpy as np
import pandas as pd

from ._carry import _carry_accrual
from ._metrics import annualized_sharpe, per_trade_sharpe
from ._direction import _direction_label
from ._ou_mean import blended_mr_mean

MR_VOL_SPAN = 60
ER_WINDOW = 20


def run_spread_backtest(
    spread_ts: pd.Series,
    entry_z: float = 2.0,
    exit_z: float = 0.5,
    stop_z: float = 3.0,
    min_hold: int = 7,
    trade_style: str = 'mr',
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
    er_max: Optional[float] = None,
    er_window: int = ER_WINDOW,
    txn_cost_bp: float = 0.0,
) -> Dict[str, Any]:
    """Run backtest on a single spread time series.

    ``txn_cost_bp``: execution cost per side (entry and exit) in spread-yield bp summed over legs; see
    ``run_monthly_style_backtest``. Default 0 = gross.

    ``ou_mean``: static OU long-run mean (``StatInfo['mean']`` from
    ``curves.calibration.stat.OU_calibrate``), used as the fair-value anchor
    for the trailing ``GeneralConfig.STAT_WINDOW`` months only — the same
    window OU_calibrate itself was fit over — when the caller has established
    via ADF that the series is stationary. Older history keeps the plain
    rolling(120) mean, since a stationary-series rolling mean over the recent
    window adds lag/noise without adding information (there is no drift for it
    to track there), but the OU mean is a current-regime estimate that should
    not be projected backward over years of history it was never fit on (see
    ``_ou_mean.blended_mr_mean``). The rolling mean is the sole anchor for
    callers that haven't run/passed a stationarity test (e.g. non-stationary
    spreads, where a fixed long-run mean would misread a level shift as an
    extreme reading).

    ``er_max``: optional efficiency-ratio entry gate. ER = |net move over
    ``er_window`` days| / |sum of daily moves| — near 1 when the spread is
    travelling one way (a trend, which a lagging rolling-mean anchor keeps
    reading as a fresh extreme, so the engine fades it repeatedly), near 0 when
    it is oscillating. Entries are skipped while ER >= ``er_max``. Off by
    default; exits are never gated.
    """
    if spread_ts is None or len(spread_ts) < 130:
        return {'error': 'Insufficient data'}

    spread_ts = spread_ts.dropna()

    if not isinstance(spread_ts.index, pd.DatetimeIndex):
        spread_ts = spread_ts.copy()
        spread_ts.index = pd.to_datetime(spread_ts.index)

    lookback = 120
    rolling_mean = blended_mr_mean(spread_ts, ou_mean, lookback=lookback)
    # EWMA volatility (short span) rather than a flat rolling(120) std: a fixed
    # long window blends in whatever vol regime sits in the trailing year, so
    # once the market settles into a materially quieter range the same
    # absolute swing can no longer clear a fixed entry_z threshold and entries
    # silently stop. EWMA tracks the current regime instead of stale history.
    ewm_std = spread_ts.ewm(span=max(int(mr_vol_span), 2), min_periods=max(int(mr_vol_span), 2)).std()
    zscore = (spread_ts - rolling_mean) / ewm_std

    composite_signal = zscore.copy()

    # Shifted so day i decides on data through i-1 only.
    if er_max is not None:
        _w = max(int(er_window), 2)
        _net = spread_ts.diff(_w).abs()
        _path = spread_ts.diff().abs().rolling(_w).sum()
        efficiency_ratio = (_net / _path.replace(0.0, np.nan)).shift(1)
    else:
        efficiency_ratio = None

    # Pre-align carry series to spread index once — avoids O(n²) re-slicing in the loop.
    _cr_fallback_val = (carry_roll_bp or 0.0) / 100.0  # convert bp scalar to %
    def _align_cr(ts):
        if ts is None:
            return None
        t = ts.copy()
        if hasattr(t.index, 'tz') and t.index.tz is not None:
            t.index = t.index.tz_localize(None)
        return t.reindex(spread_ts.index, method='ffill')

    _cr_long_aligned = _align_cr(carry_roll_ts)
    _cr_sell_aligned = _align_cr(carry_roll_sell_ts)

    # Numpy views of the per-day series used inside the trade loop — plain array
    # indexing avoids per-step pandas .iloc overhead over long histories.
    price_arr = spread_ts.to_numpy(dtype=float)
    idx_arr = spread_ts.index
    zscore_arr = zscore.to_numpy(dtype=float)
    composite_arr = composite_signal.to_numpy(dtype=float)
    er_arr = efficiency_ratio.to_numpy(dtype=float) if efficiency_ratio is not None else None
    _cr_long_arr = _cr_long_aligned.to_numpy(dtype=float) if _cr_long_aligned is not None else None
    _cr_sell_arr = _cr_sell_aligned.to_numpy(dtype=float) if _cr_sell_aligned is not None else None

    def _cr_val_at(i: int, pos: int) -> float:
        arr = _cr_sell_arr if (pos == -1 and _cr_sell_arr is not None) else _cr_long_arr
        if arr is None:
            return _cr_fallback_val
        v = arr[i]
        return float(v) if np.isfinite(v) else 0.0

    trades = []
    position = 0
    # MR stop-loss lockout. A stop fires at a z MORE extreme than entry_z, so the
    # entry test is still true on the same bar -- without this the engine
    # re-entered the identical position every bar, fragmenting one losing trade
    # into dozens of 1-day 'stop_loss' records with total P&L unchanged (stop_z
    # was effectively a no-op). Require z to recover back inside the entry band
    # before the same direction may be re-entered.
    stop_lock_dir = 0
    entry_date = None
    entry_price = None
    entry_zscore = None
    realized_pnl = 0.0
    realized_capital = 0.0
    realized_carry = 0.0
    open_cr_sum = 0.0
    cost_side_pct = float(txn_cost_bp or 0.0) / 100.0 * float(duration_mult)
    equity_dates: List[pd.Timestamp] = []
    equity_values: List[float] = []
    capital_values: List[float] = []
    carry_values: List[float] = []

    for i in range(lookback, len(spread_ts)):
        date = idx_arr[i]
        price = price_arr[i]
        z = zscore_arr[i]

        cs = z

        if np.isnan(z):
            continue

        if position != 0:
            days_held = (date - entry_date).days if entry_date else 0

            exit_signal = False
            exit_reason = None

            # Only allow signal-based exits after the minimum holding period.
            if days_held >= min_hold:
                if position == 1 and z >= -exit_z:
                    exit_signal = True
                    exit_reason = 'target'
                elif position == -1 and z <= exit_z:
                    exit_signal = True
                    exit_reason = 'target'

            # Stop-loss always fires regardless of min_hold.
            if not exit_signal:
                if position == 1 and z < -stop_z:
                    exit_signal = True
                    exit_reason = 'stop_loss'
                elif position == -1 and z > stop_z:
                    exit_signal = True
                    exit_reason = 'stop_loss'

            if exit_signal:
                price_pnl = (price - entry_price) * position * duration_mult
                carry_income = _carry_accrual(
                    position, entry_date, date, days_held,
                    carry_roll_ts, carry_roll_bp,
                    borrow_cost_long_bp, borrow_cost_short_bp,
                    spread_type, tenor_ratio,
                    carry_roll_sell_ts,
                )
                pnl = price_pnl + carry_income - cost_side_pct   # exit side; entry side booked at entry
                realized_pnl += pnl
                realized_capital += price_pnl * 100.0 - cost_side_pct * 100.0
                realized_carry += carry_income * 100.0
                open_cr_sum = 0.0
                trades.append({
                    'txn_cost': 2.0 * cost_side_pct * 100.0,
                    'entry_date': entry_date,
                    'exit_date': date,
                    'direction': _direction_label(position),
                    'entry_price': entry_price,
                    'exit_price': price,
                    'entry_z': entry_zscore,
                    'exit_z': z,
                    'spd_chg': (price - entry_price) * position * 100.0,
                    'cr_acc': carry_income * 100.0,
                    'duration': duration_mult,
                    'days_held': days_held,
                    'exit_reason': exit_reason,
                })
                if exit_reason == 'stop_loss':
                    stop_lock_dir = position
                position = 0
                entry_date = None
                entry_price = None
                entry_zscore = None

        trend_blocked = (
            er_arr is not None
            and np.isfinite(er_arr[i])
            and er_arr[i] >= er_max
        )

        if position == 0 and not trend_blocked:
            # Release the stop lockout once the signal recovers back inside the
            # entry band.
            if stop_lock_dir == 1 and z > -entry_z:
                stop_lock_dir = 0
            elif stop_lock_dir == -1 and z < entry_z:
                stop_lock_dir = 0

            if trade_style == 'mr':
                # BUY profits when the spread falls; SELL profits when it rises.
                if z >= entry_z and stop_lock_dir != -1:
                    position = -1
                    entry_date = date
                    entry_price = price
                    entry_zscore = z
                elif z <= -entry_z and stop_lock_dir != 1:
                    position = 1
                    entry_date = date
                    entry_price = price
                    entry_zscore = z
            else:
                if z <= -entry_z and stop_lock_dir != 1:
                    position = 1
                    entry_date = date
                    entry_price = price
                    entry_zscore = z
                elif z >= entry_z and stop_lock_dir != -1:
                    position = -1
                    entry_date = date
                    entry_price = price
                    entry_zscore = z

        if position != 0 and entry_date == date:     # opened on this bar: book the entry side
            realized_pnl -= cost_side_pct
            realized_capital -= cost_side_pct * 100.0

        # Incremental daily MTM — O(n) total, no per-day _carry_accrual call.
        if position != 0 and entry_price is not None:
            open_cr_sum += _cr_val_at(i, position)
            open_carry_pct = position * open_cr_sum / 90.0
            if spread_type not in ('TenorSpread', 'BondCurve', 'BondSwap', 'TBondCurve', 'CBondCurve', 'TBondSwap', 'CBondSwap'):
                bc = borrow_cost_long_bp if position == 1 else borrow_cost_short_bp
                days_open = (date - entry_date).days if entry_date else 0
                open_carry_pct -= abs(bc) / 100.0 * days_open / 365.0
            open_cap_pct = (price - entry_price) * position * duration_mult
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

    equity_ts = pd.Series(equity_values, index=pd.DatetimeIndex(equity_dates), name='equity_bp')

    open_trade = None
    if position != 0 and entry_price is not None and equity_dates:
        last_date = equity_dates[-1]
        last_price = float(price_arr[-1])
        days_open = (last_date - entry_date).days if entry_date else 0
        open_cap_bp = (last_price - entry_price) * position * duration_mult * 100.0 - cost_side_pct * 100.0
        open_carry_bp = open_cr_sum * position / 90.0 * 100.0
        open_trade = {
            'entry_date': entry_date,
            'direction': _direction_label(position),
            'entry_price': entry_price,
            'entry_z': entry_zscore,
            'current_date': last_date,
            'current_price': last_price,
            'days_held': days_open,
            'capital_open': open_cap_bp,
            'carry_open': open_carry_bp,
            'pnl_open': open_cap_bp + open_carry_bp,
            'status': 'OPEN',
        }

    if not trades and open_trade is None:
        return {
            'trades': [],
            'n_trades': 0,
            'total_pnl': 0,
            'win_rate': 0,
            'avg_pnl': 0,
            'avg_hold': 0,
            'sharpe': 0,
            'sharpe_per_trade': 0,
            'max_drawdown': 0,
            'spread_ts': spread_ts,
            'zscore_ts': zscore,
            'composite_signal_ts': composite_signal,
            'equity_ts': equity_ts,
            'carry_roll_ts': carry_roll_ts,
            'entry_z': entry_z,
            'exit_z': exit_z,
            'stop_z': stop_z,
        'er_max': er_max,
            'open_trade': None,
        }

    trades_df = pd.DataFrame(trades)
    if not trades_df.empty:
        trades_df['spd_chg'] = trades_df['spd_chg'].astype(float)
        trades_df['cr_acc'] = trades_df['cr_acc'].astype(float)
        trades_df['duration'] = trades_df['duration'].astype(float)
        # pnl_trade = duration * spd_chg + cr_acc  (all in bp)
        trades_df['txn_cost'] = trades_df['txn_cost'].astype(float)
        trades_df['pnl_trade'] = trades_df['duration'] * trades_df['spd_chg'] + trades_df['cr_acc'] - trades_df['txn_cost']
        trades_df['capital_cum'] = (trades_df['duration'] * trades_df['spd_chg'] - trades_df['txn_cost']).cumsum()
        trades_df['carry_cum'] = trades_df['cr_acc'].cumsum()
        trades_df['pnl_cum'] = trades_df['pnl_trade'].cumsum()
    pnls = trades_df['pnl_trade'].values if not trades_df.empty else np.array([])

    n_trades = len(trades)
    total_pnl = pnls.sum()
    win_rate = (pnls > 0).sum() / n_trades * 100 if n_trades > 0 else 0
    avg_pnl = pnls.mean() if n_trades > 0 else 0
    avg_hold = trades_df['days_held'].mean() if not trades_df.empty else 0

    sharpe_pt = per_trade_sharpe(pnls, n_trades)

    cum_pnl = np.cumsum(pnls)
    trades_out = trades_df.to_dict('records') if not trades_df.empty else []

    equity_ts = equity_ts * 100.0
    capital_ts = pd.Series(capital_values, index=pd.DatetimeIndex(equity_dates), name='capital_bp')
    carry_ts   = pd.Series(carry_values,   index=pd.DatetimeIndex(equity_dates), name='carry_bp')

    # Max drawdown from daily equity curve (captures intra-trade peaks/troughs)
    eq_vals = equity_ts.dropna().values
    if len(eq_vals) > 0:
        running_max = np.maximum.accumulate(eq_vals)
        max_drawdown = float((running_max - eq_vals).max())
    else:
        max_drawdown = 0.0

    return {
        'trades': trades_out,
        'trades_df': trades_df,
        'n_trades': n_trades,
        'total_pnl': total_pnl,
        'win_rate': win_rate,
        'avg_pnl': avg_pnl,
        'avg_hold': avg_hold,
        'sharpe': annualized_sharpe(equity_ts),
        'sharpe_per_trade': sharpe_pt,
        'max_drawdown': max_drawdown,
        'spread_ts': spread_ts,
        'zscore_ts': zscore,
        'composite_signal_ts': composite_signal,
        'cum_pnl': cum_pnl,
        'equity_ts': equity_ts,
        'capital_ts': capital_ts,
        'carry_ts': carry_ts,
        'carry_roll_ts': carry_roll_ts,
        'entry_z': entry_z,
        'exit_z': exit_z,
        'stop_z': stop_z,
        'er_max': er_max,
        'open_trade': open_trade,
    }
