# -*- coding: utf-8 -*-
"""Backtest subtab callbacks: mode selector, instrument dropdown, regime auto-detect,
parameter panel toggle, individual backtest, portfolio data preview, portfolio backtest."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

import io

import numpy as np
import pandas as pd

from dash import dcc, html, dash_table, no_update
from dash.dependencies import Input, Output, State
import plotly.graph_objects as go

from ..data import (
    THEME, SPREAD_CATEGORIES, MACRO_PREFIX, YIELD_BASED_SPREAD_TYPES,
    TREND_ROUTED_INSTRUMENTS,
    load_spread_data, load_spread_timeseries, load_carry_roll_timeseries,
    load_macro_series, _get_duration_mult, _get_borrow_cost_annual_bp,
    save_instrument_state, save_instrument_params, load_instrument_params, load_monthly_regime,
    has_saved_state, save_portfolio_backtest_result, estimate_margin_mm,
)
from .portfolio import _SUMMARY_ALPHA_PARQUET
from .backtest_state import build_bond_curve_book, is_pair_instrument, pair_backtest_inputs, pair_book_summary, BACKTEST_CAPACITY_CAP, CAPACITY_K, backtest_borrow_cost_bp, backtest_txn_cost_bp, carry_needs_negate, latest_position, run_instrument_backtest, short_allowed, window_start
from ..layouts import build_individual_backtest_panel, build_portfolio_backtest_panel
from ..backtest import (
    run_spread_backtest, run_trend_backtest_dc,
    build_backtest_results_display,
    build_monthly_style_schedule, canonical_style, run_monthly_style_backtest,
)
from ..scoring import build_default_category_portfolio, build_default_pooled_portfolio
from web.tabs.ui.styles import GRID
from web.tabs.ui.components import status as ui_status
from web.tabs.ui.components import kpi_row
from web.tabs.alpha.backtest.display import chart_card

# Portfolio-source dropdown value -> spread_type passed to
# build_default_category_portfolio. Keyed by dropdown value, not label, so a
# label wording change doesn't silently break routing.
_DEFAULT_PORTFOLIO_SPREAD_TYPE = {
    'default_tenor_spread': 'TenorSpread',
    'default_swap_spread': 'SwapSpread',
}

# Core + Swap in one risk-parity pool (the live Candidates allocation, 20% swap risk budget).
_POOLED_SOURCE = 'default_alpha_pooled'

# Sources built by their own record builders (not build_default_category_portfolio).
_BOND_CURVE_SOURCE = 'default_bond_curve'     # gated TBondCurve/CBondCurve pair instruments, equal weight
_NEW_ISSUE_SOURCE = 'default_new_issue'       # OTRNIB event book, one instrument per (asset class, bucket)
_BOOK_SOURCES = (_BOND_CURVE_SOURCE, _NEW_ISSUE_SOURCE, _POOLED_SOURCE)

# SwapSpread history starts 2022-02 (~1150 rows), so the 1200-row default would drop every name.
_DEFAULT_PORTFOLIO_MIN_HISTORY = {'SwapSpread': 700}


def _default_style_for_spread(spread_type: str) -> str:
    """Return category default style in canonical form: mr or trend."""
    for _, info in SPREAD_CATEGORIES.items():
        if spread_type in info.get('types', []):
            return 'trend' if info.get('style', 'MeanReversion') == 'Trend' else 'mr'
    return 'mr'


def _allow_trend_style_for(spread_type: str, instrument: str) -> bool:
    """Whether the monthly regime router may assign 'trend' for this instrument.

    ``build_monthly_style_schedule``'s own default (``ALLOW_TREND_STYLE_DEFAULT
    = False``) routes every month to MR book-wide -- see that flag's docstring:
    a prior monthly regime router mislabeled trend broadly and hurt Sharpe, so
    trend-style months fall back to MR everywhere by default. The individual
    backtest panel (and its Save Parameters action) is the one place that
    should override that default, and only for instruments already reviewed
    and confirmed structurally MR-broken via ``TREND_ROUTED_INSTRUMENTS`` (see
    ``curves/calibration/trend_scan.py``) -- everything else keeps the
    book-wide MR-only behaviour unchanged.
    """
    return (spread_type, instrument) in TREND_ROUTED_INSTRUMENTS


def _build_monthly_style_schedule(
    spread_ts: pd.Series,
    spread_type: str,
    uncertain_policy: str = 'carry_forward',
) -> tuple[pd.DataFrame, pd.Series]:
    """Compute point-in-time monthly style assignment and a daily style strip."""
    schedule, month_to_style = build_monthly_style_schedule(
        spread_ts,
        _default_style_for_spread(spread_type),
        uncertain_policy=uncertain_policy,
    )
    if schedule.empty:
        return schedule, pd.Series(dtype=object)

    s = pd.to_numeric(spread_ts, errors='coerce').dropna()
    if not isinstance(s.index, pd.DatetimeIndex):
        s.index = pd.to_datetime(s.index, errors='coerce')
    if getattr(s.index, 'tz', None) is not None:
        s.index = s.index.tz_localize(None)
    s = s[~s.index.isna()].sort_index()

    styles = [month_to_style.get(p, 'skip') for p in s.index.to_period('M')]
    regime_strip = pd.Series(styles, index=s.index, dtype=object).map(
        {'trend': 'trending', 'mr': 'mean_reverting'}
    ).fillna('uncertain')

    return schedule, regime_strip


def _apply_monthly_style_schedule(monthly_schedule, default_style: str = 'mr',
                                  uncertain_style: str = 'manual'):
    """Return the tradeable ``{Period: style}`` map from an audit schedule.

    ``uncertain_style`` controls what a month with no tradeable classification
    becomes: a canonical style name (``mr``/``trend``/``trending``/``momentum``…)
    overrides it, ``manual`` keeps whatever the schedule already assigned, and
    ``skip`` leaves the month untradeable.
    """
    if not isinstance(monthly_schedule, pd.DataFrame) or monthly_schedule.empty:
        return {}, pd.DataFrame()

    schedule = monthly_schedule.copy()
    if 'assigned_style' not in schedule.columns:
        schedule['assigned_style'] = default_style
    schedule['regime_key'] = schedule.get('regime', '').astype(str).str.lower()

    override = canonical_style(uncertain_style)
    resolved = []
    for _, row in schedule.iterrows():
        style = canonical_style(row.get('assigned_style'))
        regime = canonical_style(row.get('regime'))
        if regime == 'skip' and override != 'skip':
            # Regime was uncertain/insufficient: apply the caller's override.
            style = override
        if style == 'skip' and str(uncertain_style).strip().lower() == 'manual':
            style = canonical_style(default_style)
        resolved.append(style)

    schedule['assigned_style'] = resolved

    month_to_style = {
        pd.Timestamp(row['review_date']).to_period('M'): row['assigned_style']
        for _, row in schedule.iterrows()
        if row['assigned_style'] in ('mr', 'trend')
    }
    return month_to_style, schedule


def _allow_short_enabled(value) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value == 'allow'
    if isinstance(value, (list, tuple, set)):
        return 'allow' in value
    return False


def _run_monthly_style_switch_backtest(
    ts: pd.Series,
    spread_type: str,
    entry_z: float,
    exit_z: float,
    stop_z: float,
    min_hold: int,
    theta: float,
    vol_window: int,
    trailing_mult: float,
    carry_roll_ts: Optional[pd.Series],
    carry_roll_bp: float,
    duration_mult: float,
    borrow_cost_long_bp: float,
    borrow_cost_short_bp: float,
    allow_short: bool,
    carry_roll_sell_ts: Optional[pd.Series],
    mom_window: int = 20,
    uncertain_policy: str = 'carry_forward',
    ou_mean: Optional[float] = None,
    carry_z_weight: float = 0.0,
    max_hold: Optional[int] = None,
    month_to_style_override: Optional[dict] = None,
    mr_lookback: int = 120,
    allow_trend_style: bool = False,
    start_date: Optional[pd.Timestamp] = None,
    txn_cost_bp=0.0,
    entry_allowed: Optional[pd.Series] = None,
    fill_lag: int = 0,
    confirm_days: int = 1,
    pnl_ts: Optional[pd.Series] = None,
    force_close: Optional[pd.Series] = None,
    min_sigma: Optional[float] = None,
):
    """Run one continuous backtest whose entry style is routed by the monthly review.

    The monthly regime classification decides *which* engine may open a trade in a
    given month; the position itself is carried across month boundaries by
    :func:`run_monthly_style_backtest`, so signals keep their full warm-up and a
    trade opened in one month can run until its own exit fires.

    ``ou_mean``: static ADF/OU-calibrated long-run mean for this instrument
    (``StatInfo['mean']``, only passed when ``StatInfo['stationary']=='YES'``),
    forwarded as the MR fair-value anchor so the backtest's mean-reversion
    signal uses the same mean the live Scan screener's ADF test already
    validated, instead of an independently-computed rolling(120) mean.

    ``month_to_style_override``: a previously-saved ``{Period('M'): style}`` map
    (see ``web/tabs/alpha/data/saved_state.py``) to use in place of a freshly
    computed monthly schedule -- lets a reviewed instrument's portfolio-level
    backtest reuse exactly the regime schedule it was reviewed and saved under,
    instead of recomputing it (and potentially drifting from what was reviewed
    as new data arrives).

    ``mr_lookback``: trailing window (trading days) for the MR fair-value
    anchor, forwarded to ``run_monthly_style_backtest`` -- see that function's
    docstring for the per-instrument rationale.

    ``allow_trend_style``: forwarded to ``build_monthly_style_schedule``. False
    (the book-wide default) keeps every month routed to MR even when the
    regime classifier votes 'trending' -- see ``ALLOW_TREND_STYLE_DEFAULT``'s
    rationale. Pass True only for an instrument confirmed structurally
    MR-broken and trend-routed (``TREND_ROUTED_INSTRUMENTS`` -- see
    ``_allow_trend_style_for``); ignored when ``month_to_style_override`` is
    given, since a saved schedule already encodes whatever routing decision
    was in effect when it was reviewed and saved.

    ``start_date``: pass the FULL ``ts`` and the window start here instead of
    ``ts.tail(period)`` -- the schedule and signals then warm up on the whole
    history and only trading is restricted to the window (see
    ``run_monthly_style_backtest``'s ``start_date``).
    """
    if month_to_style_override is not None:
        month_to_style = month_to_style_override
        schedule = pd.DataFrame(
            [{'review_date': pd.Timestamp(p.to_timestamp()), 'assigned_style': v}
             for p, v in month_to_style.items()]
        ).sort_values('review_date') if month_to_style else pd.DataFrame()
    else:
        schedule, month_to_style = build_monthly_style_schedule(
            ts, _default_style_for_spread(spread_type), uncertain_policy=uncertain_policy,
            allow_trend_style=allow_trend_style,
        )
    if not month_to_style:
        return {'error': 'No valid datetime observations for monthly style backtest.'}

    results = run_monthly_style_backtest(
        ts,
        month_to_style,
        entry_z=entry_z if entry_z is not None else 2.0,
        exit_z=exit_z if exit_z is not None else 0.5,
        stop_z=stop_z if stop_z is not None else 3.0,
        min_hold=int(min_hold) if min_hold is not None else 7,
        theta_z=float(theta) if theta is not None else 1.25,
        mom_window=int(mom_window) if mom_window is not None else 20,
        vol_window=int(vol_window) if vol_window is not None else 60,
        trailing_mult=float(trailing_mult) if trailing_mult is not None else 3.0,
        allow_short=_allow_short_enabled(allow_short),
        carry_roll_ts=carry_roll_ts,
        carry_roll_bp=carry_roll_bp,
        duration_mult=duration_mult,
        borrow_cost_long_bp=borrow_cost_long_bp,
        borrow_cost_short_bp=borrow_cost_short_bp,
        spread_type=spread_type,
        carry_roll_sell_ts=carry_roll_sell_ts,
        ou_mean=ou_mean,
        carry_z_weight=carry_z_weight,
        max_hold=max_hold,
        mr_lookback=mr_lookback,
        start_date=start_date,
        txn_cost_bp=txn_cost_bp,
        entry_allowed=entry_allowed,
        fill_lag=fill_lag,
        confirm_days=confirm_days,
        pnl_ts=pnl_ts,
        force_close=force_close,
        min_sigma=min_sigma,
    )

    if isinstance(results, dict) and 'error' not in results:
        if start_date is not None and not schedule.empty:
            _p0 = pd.Timestamp(start_date).to_period('M')
            schedule = schedule.loc[
                pd.to_datetime(schedule['review_date']).dt.to_period('M') >= _p0
            ].reset_index(drop=True)
        results['monthly_style_schedule'] = schedule
        style_ts = results.get('style_ts')
        if isinstance(style_ts, pd.Series) and not style_ts.empty:
            results['monthly_regime_ts'] = style_ts.map(
                {'trend': 'trending', 'mr': 'mean_reverting'}
            ).fillna('uncertain')
        else:
            results['monthly_regime_ts'] = pd.Series(dtype=object)
        results['style_mode'] = 'auto_monthly'
        results['style_effective'] = 'auto_monthly'
        results['uncertain_policy'] = uncertain_policy
    return results


def _signed_position(res: dict, index: pd.DatetimeIndex, weight: float) -> pd.Series:
    """Daily signed book weight (+ = BUY/LONG, - = SELL/SHORT) of one instrument's backtest,
    rebuilt from its closed trades plus any open trade. Held from entry_date up to (not
    including) exit_date; flat otherwise."""
    pos = pd.Series(0.0, index=index)
    trades = list(res.get('trades') or [])
    if res.get('open_trade'):
        trades.append({**res['open_trade'], 'exit_date': None})
    for t in trades:
        entry = pd.Timestamp(t['entry_date'])
        exit_ = pd.Timestamp(t['exit_date']) if t.get('exit_date') is not None else None
        sign = 1.0 if str(t.get('direction', '')).upper() == 'LONG' else -1.0
        mask = index >= entry
        if exit_ is not None:
            mask &= index < exit_
        pos[mask] = sign * weight
    return pos


_PARAM_KEYS = ('entry_z', 'exit_z', 'stop_z', 'min_hold', 'theta', 'mom_window', 'vol_window',
               'trailing_mult', 'carry_z_weight', 'mr_lookback')


def _instrument_param_preset(spread_type, instrument) -> dict:
    """The parameters the book actually trades for this name: saved set over the spread-type preset.
    Shared by the panel's preset callback and the Phase 5 'non-default' badge."""
    if spread_type == 'TenorSpread':
        preset = (2.5, 0.25, 3.0, 10, 1.50, 30, 90, 2.0, 0.5, 120)
    elif spread_type == 'SwapSpread':
        from .backtest_state import _SWAP_PRESET as _sp
        preset = tuple(_sp[k] for k in _PARAM_KEYS)
    else:
        preset = (2.0, 0.5, 3.0, 7, 1.25, 20, 60, 1.5, 0.5, 120)
    out = dict(zip(_PARAM_KEYS, preset))
    out['allow_short'] = False if is_pair_instrument(spread_type, instrument) else None   # pairs are one-way
    if instrument and not (isinstance(instrument, str) and instrument.startswith(MACRO_PREFIX)):
        saved = load_instrument_params(spread_type, instrument)
        if saved:
            for k in _PARAM_KEYS:
                if saved.get(k) is not None:
                    out[k] = saved[k]
            if not is_pair_instrument(spread_type, instrument):
                out['allow_short'] = saved.get('allow_short')
    return out


_STD_WINDOWS = (('Full history', None), ('Last 5Y', 1260), ('Last 3Y', 756), ('Last 1Y', 252), ('Year to date', 'ytd'))


def _new_issue_episode_display(det: dict):
    """One issue episode: NIB-OTR spread by age with each rule's entry/exit marked, and the trade under every rule."""
    from web.tabs.alpha.backtest.new_issue_book import MODE_LABELS
    path = det['path']
    fig = go.Figure(go.Scatter(x=path['age'], y=path['spread_bp'], mode='lines+markers', name='NIB - OTR (bp)',
                               line={'color': THEME['accent']}))
    colors = {'event_day': THEME['success'], 'event_t1': THEME['warning'], 'gated_t1': THEME['danger']}
    rows = []
    for m, t in det['trades'].items():
        if t and t.get('status') == 'closed':
            fig.add_trace(go.Scatter(x=[t['entry_age_days'], t['exit_age_days']], y=[t['entry_spread'] * 100, t['exit_spread'] * 100],
                                     mode='markers', name=MODE_LABELS[m].split(':')[0],
                                     marker={'size': 11, 'symbol': ['triangle-up', 'square'], 'color': colors[m]}))
            rows.append({'Rule': MODE_LABELS[m], 'Signal': f"{pd.Timestamp(t['signal_date']):%Y-%m-%d}",
                         'Entry': f"{pd.Timestamp(t['entry_date']):%Y-%m-%d} (age {t['entry_age_days']})",
                         'Exit': f"{pd.Timestamp(t['exit_date']):%Y-%m-%d} (age {t['exit_age_days']})",
                         'Gross bp': round(t['gross_bp'], 2), 'Net bp': round(t['pnl_bp'], 2)})
        else:
            rows.append({'Rule': MODE_LABELS[m], 'Signal': '-', 'Entry': (t or {}).get('reason', 'no trade'), 'Exit': '-',
                         'Gross bp': None, 'Net bp': None})
    fig.update_layout(height=320, margin={'l': 40, 'r': 10, 't': 10, 'b': 30}, paper_bgcolor='rgba(0,0,0,0)',
                      plot_bgcolor='rgba(0,0,0,0)', font={'color': THEME['text_main'], 'size': 11},
                      xaxis_title='days since the NIB started', yaxis_title='y(NIB) - y(OTR), bp',
                      legend={'orientation': 'h', 'y': -0.25})
    title = f"{det['asset_class']} {det['bucket']} OTRNIB: NIB {det['nib_id']} vs OTR {det['otr_id']}"
    return html.Div([
        html.Div(title, style={'fontWeight': 600, 'fontSize': '13px', 'marginBottom': '6px'}),
        html.Div("Long NIB / short OTR, 0.25bp per side. Gross bp is the narrowing of the NIB-OTR yield spread between entry and exit. "
                 "A rule shows 'no trade' when it never enters this episode (gates not met, or no quote).",
                 style={'color': THEME['text_sub'], 'fontSize': '11px', 'padding': '0 0 8px'}),
        chart_card('NIB - OTR spread by age, entries and exits marked', dcc.Graph(figure=fig, config={'displayModeBar': False})),
        dash_table.DataTable(data=rows, columns=[{'name': c, 'id': c} for c in rows[0]], style_header={'fontWeight': 600},
                             style_cell={'fontSize': '12px', 'textAlign': 'left', 'whiteSpace': 'normal'}),
    ])


def _new_issue_compare_table(books: dict):
    """One row per entry rule: trades, net bp, t-stat and the first/second-half average (is the edge fading?)."""
    from web.tabs.alpha.backtest.new_issue_book import MODE_LABELS
    rows = []
    for m, b in books.items():
        k = b['kpi']
        rows.append({'Rule': MODE_LABELS.get(m, m), 'Trades': k['n_trades'], 'Net bp': round(k['net_bp'], 1),
                     'Avg bp': round(k['avg_bp'], 2), 'Win rate': f"{k['win_rate']:.0f}%", 't-stat': round(k['t_stat'], 1),
                     'Avg, first half': round(k['first_half']['avg_bp'], 2), 'Avg, second half': round(k['second_half']['avg_bp'], 2)})
    return dash_table.DataTable(data=rows, columns=[{'name': c, 'id': c} for c in rows[0]], style_header={'fontWeight': 600},
                                style_cell={'fontSize': '12px', 'textAlign': 'left', 'whiteSpace': 'normal'})


def _new_issue_display(book: dict, only: Optional[str] = None, title: str = "New-Issue Event book (OTRNIB)",
                       compare: Optional[dict] = None):
    """KPIs, per-bucket table, step equity and per-trade table of the OTRNIB event backtest.
    ``only`` limits the trade list and chart to one instrument label such as 'TBond 10Y OTRNIB'."""
    k = book['kpi']
    closed = [t for t in book['closed'] if only is None or f"{t['asset_class']} {t['bucket']} OTRNIB" == only]
    pnl = [t['pnl_bp'] for t in closed]
    cum, run = [], 0.0
    for v in pnl:
        run += v
        cum.append(run)
    fig = go.Figure(go.Scatter(x=[pd.Timestamp(t['exit_date']) for t in closed], y=cum, mode='lines+markers',
                               line={'shape': 'hv', 'color': THEME['accent']}, name='cumulative net bp'))
    fig.update_layout(height=300, margin={'l': 40, 'r': 10, 't': 10, 'b': 30}, paper_bgcolor='rgba(0,0,0,0)',
                      plot_bgcolor='rgba(0,0,0,0)', font={'color': THEME['text_main'], 'size': 11},
                      yaxis_title='bp (yield, one unit per leg)', showlegend=False)
    rows = [{'Instrument': f"{t['asset_class']} {t['bucket']} OTRNIB", 'NIB': t['episode_id'],
             'Signal': f"{pd.Timestamp(t['signal_date']):%Y-%m-%d}", 'Entry': f"{pd.Timestamp(t['entry_date']):%Y-%m-%d}",
             'Exit': f"{pd.Timestamp(t['exit_date']):%Y-%m-%d}", 'Entry age (d)': t['entry_age_days'],
             'Gross bp': round(t['gross_bp'], 2), 'Net bp': round(t['pnl_bp'], 2)}
            for t in sorted(closed, key=lambda t: pd.Timestamp(t['entry_date']))]
    skipped = [t for t in book['trades'] if t.get('status') != 'closed'
               and (only is None or f"{t['asset_class']} {t['bucket']} OTRNIB" == only)]
    why = {}
    for t in skipped:
        why[t.get('reason', '?')] = why.get(t.get('reason', '?'), 0) + 1
    pn = np.array(pnl) if pnl else np.array([])
    kp = [{'label': 'Trades', 'value': f"{len(pn)}", 'sub': f"of {len(pn) + len(skipped)} episodes"},
          {'label': 'Net bp', 'value': f"{pn.sum():.1f}" if len(pn) else '-', 'sub': 'after 0.25bp per side, T+1'},
          {'label': 'Avg bp / trade', 'value': f"{pn.mean():.2f}" if len(pn) else '-'},
          {'label': 'Win rate', 'value': f"{100 * (pn > 0).mean():.0f}%" if len(pn) else '-'},
          {'label': 't-stat', 'value': f"{k['t_stat']:.1f}" if only is None and np.isfinite(k['t_stat']) else '-',
           'sub': 'mean / s.e. over trades'}]
    per = [{**p, 'Win rate': None if pd.isna(p['Win rate']) else round(p['Win rate'], 0),
            'Net bp': round(p['Net bp'], 1), 'Avg bp': None if pd.isna(p['Avg bp']) else round(p['Avg bp'], 2)}
           for p in book['per_bucket'] if only is None or p['Instrument'] == only]
    cols = lambda r: [{'name': c, 'id': c} for c in r[0].keys()] if r else []
    return html.Div([
        html.Div(title, style={'fontWeight': 600, 'fontSize': '13px', 'marginBottom': '6px'}),
        kpi_row(kp),
        html.Div("Long NIB / short OTR, one trade per issue episode, 0.25bp per side; units are yield bp of the NIB-OTR spread. "
                 "The listing is a calendar event, so the headline rule enters at the first quoted close (no signal, no gates) "
                 "and holds 5 trading days. The premium is a first-day effect: it needs the first close to be executable "
                 "(the T+1 row below earns almost nothing), and it is weaker in the second half of the sample. "
                 + (f"Not traded: {', '.join(f'{v} {k_}' for k_, v in why.items())}." if why else ''),
                 style={'color': THEME['text_sub'], 'fontSize': '11px', 'padding': '4px 0 10px'}),
        *([html.H6("Entry rules compared", style={'color': THEME['text_main'], 'margin': '4px 0 6px'}),
           _new_issue_compare_table(compare), html.Div(style={'height': '10px'})] if compare and only is None else []),
        chart_card('Cumulative net P&L (steps at each exit)', dcc.Graph(figure=fig, config={'displayModeBar': False})),
        *([html.H6("By bucket", style={'color': THEME['text_main'], 'margin': '14px 0 6px'}),
           dash_table.DataTable(data=per, columns=cols(per), style_header={'fontWeight': 600},
                                style_cell={'fontSize': '12px', 'textAlign': 'left'})] if per else []),
        html.H6("Trades", style={'color': THEME['text_main'], 'margin': '14px 0 6px'}),
        dash_table.DataTable(data=rows, columns=cols(rows), page_size=20, style_header={'fontWeight': 600},
                             style_cell={'fontSize': '12px', 'textAlign': 'left'}) if rows
        else html.Div("No closed trades.", style={'color': THEME['text_sub']}),
    ])


def _pair_book_strip(b: dict, spread_type: str):
    """One-line pooled-book summary shown above a pair instrument's own backtest."""
    return html.Div([
        html.Div(f"{spread_type} pair book (Track A + B candidates that pass the gate): {b['n']} instruments, pooled",
                 style={'fontWeight': 600, 'fontSize': '12px'}),
        kpi_row([
            {'label': 'Book Sharpe', 'value': f"{b['sharpe']:.2f}",
             'sub': f"{b['from']:%Y-%m} to {b['to']:%Y-%m}"},
            {'label': 'In-sample', 'value': f"{b['sharpe_is']:.2f}", 'sub': f"before {b['cut']:%Y-%m-%d}"},
            {'label': 'Last 12 months', 'value': f"{b['sharpe_ho']:.2f}", 'sub': 'holdout-style window'},
            {'label': 'Avg pair correlation', 'value': f"{b['avg_corr']:.2f}"},
            {'label': 'Days in market (per name)', 'value': f"{b['in_market'] * 100:.0f}%"},
        ]),
        html.Div("An instrument alone is in a position ~10% of days (about 3 trades in 3 years), so its own Sharpe is "
                 "low and noisy; judge the strategy on the book. Current universe, equal risk per name, no margin limit.",
                 style={'color': THEME['text_sub'], 'fontSize': '11px', 'padding': '4px 0 10px'}),
    ], style={'padding': '6px 0'})


def _standard_windows_table(full_results: dict):
    """H1: the same run judged on fixed reporting windows side by side (not the one window chosen above)."""
    eq = full_results.get('equity_ts') if isinstance(full_results, dict) else None
    if not isinstance(eq, pd.Series) or eq.empty:
        return None
    eq = eq.astype(float).copy()
    eq.index = pd.to_datetime(eq.index)
    pnl = eq.diff().fillna(0.0)
    tdf = full_results.get('trades_df')
    entries = pd.to_datetime(tdf['entry_date']) if isinstance(tdf, pd.DataFrame) and 'entry_date' in tdf else pd.Series(dtype='datetime64[ns]')
    rows = []
    for label, w in _STD_WINDOWS:
        if w is None:
            p = pnl
        elif w == 'ytd':
            p = pnl.loc[pnl.index >= pd.Timestamp(pnl.index[-1].year, 1, 1)]
        else:
            p = pnl.iloc[-w:]
        if len(p) < 20:
            continue
        sd = float(p.std())
        cum = p.cumsum()
        rows.append(html.Tr([html.Td(label), html.Td(f"{p.index[0]:%Y-%m-%d}"),
                             html.Td(f"{(p.mean() / sd * np.sqrt(252)) if sd > 0 else 0.0:.2f}"),
                             html.Td(f"{p.sum():,.0f}"), html.Td(f"{float((cum.cummax() - cum).max()):,.0f}"),
                             html.Td(str(int((entries >= p.index[0]).sum())))]))
    if not rows:
        return None
    th = {'textAlign': 'left', 'padding': '4px 10px', 'fontSize': '11px', 'color': THEME['text_sub']}
    return html.Div([
        html.Div("Standard reporting windows (same parameters, net of cost, T+1 fills)",
                 style={'fontSize': '12px', 'fontWeight': '600', 'color': THEME['text_main'], 'marginBottom': '4px'}),
        html.Table([html.Thead(html.Tr([html.Th(h, style=th) for h in
                                        ('Window', 'From', 'Sharpe', 'P&L (bp)', 'Max DD (bp)', 'Trades')])),
                    html.Tbody(rows)], style={'fontSize': '11px', 'borderCollapse': 'collapse'}),
    ], style={'marginBottom': '12px', 'padding': '8px 10px', 'border': '1px solid var(--border-strong)',
              'borderRadius': '4px'})


_SUB_BOOK_COLORS = ['#5B8FF9', '#E0A23C', '#9270CA', '#5AD8A6', '#E8684A', '#6DC8EC']


def _sub_book_attribution(df_equity: pd.DataFrame, sub_book_of: dict, weights: dict, bp_to_mm: float):
    """Per sub-book P&L / risk table and cumulative chart (attribution only; the book is sized pooled).

    df_equity: weighted cumulative P&L per asset (bp). Risk share = cov(sub-book, book) / var(book) of daily P&L,
    so the shares add to 100%. Sharpe is raw (no funding), same basis as the headline.
    Returns (table, chart, cumulative P&L by sub-book in MM) or (None, None, None) with fewer than 2 sub-books.
    """
    from ..data.core_seed import sub_book_sort_key
    groups = {}
    for a in df_equity.columns:
        groups.setdefault(sub_book_of.get(a, 'Other'), []).append(a)
    if len(groups) < 2:
        return None, None, None
    names = sorted(groups, key=sub_book_sort_key)
    cum = pd.DataFrame({g: df_equity[groups[g]].sum(axis=1) for g in names})
    daily = cum.diff().fillna(0.0)
    tot = daily.sum(axis=1)
    cum_tot = cum.sum(axis=1)
    var_tot = float(tot.var())
    rows = []
    for g in names + ['TOTAL']:
        d = tot if g == 'TOTAL' else daily[g]
        c = cum_tot if g == 'TOTAL' else cum[g]
        sd = float(d.std())
        rest = tot - d
        rows.append({
            'Sub-book': g,
            'Names': sum(len(v) for v in groups.values()) if g == 'TOTAL' else len(groups[g]),
            'Weight': f"{(1.0 if g == 'TOTAL' else sum(weights.get(a, 0.0) for a in groups[g])) * 100:.1f}%",
            'PnL (MM)': round(float(c.iloc[-1]) * bp_to_mm, 2),
            'PnL share': f"{float(c.iloc[-1]) / float(cum_tot.iloc[-1]) * 100:.0f}%" if abs(float(cum_tot.iloc[-1])) > 1e-9 else '',
            'Risk share': f"{float(d.cov(tot)) / var_tot * 100:.0f}%" if var_tot > 0 else '',
            'Sharpe': round(float(d.mean()) / sd * np.sqrt(252), 2) if sd > 0 else 0.0,
            'Ann vol (MM)': round(sd * np.sqrt(252) * bp_to_mm, 2),
            'Max DD (MM)': round(-float((c.cummax() - c).max()) * bp_to_mm, 2),
            'Corr to rest': '' if g == 'TOTAL' or rest.std() == 0 or sd == 0 else round(float(d.corr(rest)), 2),
        })
    table = dash_table.DataTable(
        columns=[{'name': c, 'id': c} for c in rows[0]],
        data=rows,
        style_header={'backgroundColor': THEME['table_header'], 'color': THEME['text_main'], 'fontWeight': 'bold'},
        style_cell={'backgroundColor': THEME['bg_card'], 'color': THEME['text_main'], 'textAlign': 'left',
                    'fontSize': '12px', 'padding': '6px 10px'},
        style_data_conditional=[
            {'if': {'filter_query': '{PnL (MM)} > 0', 'column_id': 'PnL (MM)'}, 'color': THEME['success']},
            {'if': {'filter_query': '{PnL (MM)} < 0', 'column_id': 'PnL (MM)'}, 'color': THEME['danger']},
            {'if': {'filter_query': '{Sub-book} = "TOTAL"'}, 'fontWeight': 'bold'},
        ],
    )
    fig = go.Figure()
    for i, g in enumerate(names):
        fig.add_trace(go.Scatter(x=cum.index, y=cum[g].values * bp_to_mm, mode='lines', name=g,
                                 line=dict(color=_SUB_BOOK_COLORS[i % len(_SUB_BOOK_COLORS)], width=1.8)))
    fig.add_trace(go.Scatter(x=cum.index, y=cum_tot.values * bp_to_mm, mode='lines', name='Total',
                             line=dict(color=THEME['success'], width=2.5)))
    fig.add_hline(y=0, line_dash='dot', line_color=THEME['text_sub'])
    fig.update_layout(
        title='Cumulative PnL by sub-book (attribution only; sizing is pooled)',
        xaxis={'title': '', 'gridcolor': GRID, 'tickformat': '%b\n%Y'},
        yaxis={'title': 'PnL (MM)', 'gridcolor': GRID},
        template=THEME['chart_template'], paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
        height=300, margin={'l': 60, 'r': 180, 't': 40, 'b': 30},
        legend=dict(orientation='v', yanchor='top', y=0.99, xanchor='left', x=1.01, font=dict(size=10),
                    bgcolor='rgba(0,0,0,0)'),
    )
    return table, dcc.Graph(figure=fig, config={'displayModeBar': False}), cum * bp_to_mm


def register_backtest_callbacks(app) -> None:
    """Register all Backtest subtab callbacks."""

    def _load_portfolio_snapshot(optimized_data):
        """Prefer the persisted Alpha snapshot so Backtest matches Summary."""
        try:
            import os

            if os.path.exists(_SUMMARY_ALPHA_PARQUET):
                df_snap = pd.read_parquet(_SUMMARY_ALPHA_PARQUET)
                if isinstance(df_snap, pd.DataFrame) and not df_snap.empty:
                    if 'ID' in df_snap.columns:
                        df_snap = df_snap[df_snap['ID'].astype(str).ne('TOTAL')].copy()
                    if '_timestamp' in df_snap.columns:
                        df_snap = df_snap.sort_values('_timestamp')
                    return df_snap.to_dict('records')
        except Exception:
            pass

        return optimized_data or []

    def _resolve_portfolio_source(source, optimized_data, default_portfolio_data):
        """Return the (portfolio_records, is_default) the panel should use.

        ``source`` is the 'bt-portfolio-source' dropdown value. Client mode
        keeps the existing behaviour (saved Alpha snapshot, else the
        Portfolio-tab store); default mode uses the pre-built
        'bt-default-portfolio-store' data so it never depends on the
        Portfolio tab having been run.
        """
        if source in _DEFAULT_PORTFOLIO_SPREAD_TYPE or source in _BOOK_SOURCES:
            return (default_portfolio_data or []), True
        return _load_portfolio_snapshot(optimized_data), False

    # -------------------------------------------------------------------------
    # BACKTEST: Build Default Category Portfolio
    # -------------------------------------------------------------------------
    @app.callback(
        Output('bt-default-portfolio-store', 'data'),
        Input('bt-portfolio-source', 'value'),
    )
    def build_default_portfolio_store(source):
        if source == _BOND_CURVE_SOURCE:
            try:
                return build_bond_curve_book()
            except Exception as e:
                print(f"[bt-default-portfolio] failed to build Bond-Curve book: {e}")
                return []
        if source == _POOLED_SOURCE:
            try:
                return build_default_pooled_portfolio({
                    st: _DEFAULT_PORTFOLIO_MIN_HISTORY.get(st, 1200)
                    for st in _DEFAULT_PORTFOLIO_SPREAD_TYPE.values()})
            except Exception as e:
                print(f"[bt-default-portfolio] failed to build pooled Core+Swap book: {e}")
                return []
        if source == _NEW_ISSUE_SOURCE:
            try:
                from web.tabs.alpha.backtest.new_issue_book import book_records
                return book_records()
            except Exception as e:
                print(f"[bt-default-portfolio] failed to build New-Issue book: {e}")
                return []
        spread_type = _DEFAULT_PORTFOLIO_SPREAD_TYPE.get(source)
        if not spread_type:
            return None
        try:
            return build_default_category_portfolio(
                spread_type, min_history_days=_DEFAULT_PORTFOLIO_MIN_HISTORY.get(spread_type, 1200))
        except Exception as e:
            print(f"[bt-default-portfolio] failed to build {spread_type} book: {e}")
            return []

    # -------------------------------------------------------------------------
    # BACKTEST: Mode Tab Selector
    # -------------------------------------------------------------------------
    # Both panels are mounted once (see build_backtest_layout) and stay in the
    # DOM the whole session; switching tabs only toggles which one is visible.
    # That's what lets a run's charts/results and dropdown selections survive
    # switching back and forth, instead of the previous behaviour of tearing
    # one panel down and rebuilding the other from scratch on every switch.
    @app.callback(
        [Output('backtest-individual-panel', 'style'),
         Output('backtest-portfolio-panel', 'style')],
        Input('backtest-mode-tabs', 'value'),
    )
    def toggle_backtest_mode_visibility(mode):
        show = {'display': 'block'}
        hide = {'display': 'none'}
        if mode == 'portfolio':
            return hide, show
        return show, hide

    @app.callback(
        Output('bt-mode-summary', 'children'),
        [Input('backtest-mode-tabs', 'value'),
         Input('bt-spread-type', 'value'),
         Input('bt-instrument', 'value'),
         Input('bt-portfolio-source', 'value')],
    )
    def update_backtest_mode_summary(mode, spread_type, instrument, source):
        if mode == 'portfolio':
            labels = {'client': 'Client Portfolio', 'default_tenor_spread': 'Core: Curve & Cross-Asset',
                      'default_swap_spread': 'Swap Spread book',
                      _POOLED_SOURCE: 'Alpha book: Core + Swap (pooled)',
                      _BOND_CURVE_SOURCE: 'Bond-Curve book', _NEW_ISSUE_SOURCE: 'New-Issue Event book'}
            return f"Portfolio · {labels.get(source, source or '—')}"
        return f"{spread_type or '—'} · {instrument or 'select instrument'}"

    # -------------------------------------------------------------------------
    # BACKTEST: Persist Spread/Instrument/Portfolio-Source Selection
    # -------------------------------------------------------------------------
    # Both panels stay mounted for the life of the session (see
    # toggle_backtest_mode_visibility above), so this Store is only needed to
    # restore selections across a page reload/new session, not across a mode
    # switch.
    @app.callback(
        Output('bt-selection-store', 'data'),
        [Input('bt-spread-type', 'value'),
         Input('bt-instrument', 'value'),
         Input('bt-portfolio-source', 'value')],
        State('bt-selection-store', 'data'),
    )
    def persist_backtest_selection(spread_type, instrument, portfolio_source, saved_selection):
        saved_selection = dict(saved_selection or {})
        if spread_type is not None:
            saved_selection['spread_type'] = spread_type
        if instrument is not None:
            saved_selection['instrument'] = instrument
        if portfolio_source is not None:
            saved_selection['portfolio_source'] = portfolio_source
        return saved_selection

    # -------------------------------------------------------------------------
    # BACKTEST: Populate Instrument Dropdown
    # -------------------------------------------------------------------------
    @app.callback(
        [Output('bt-instrument', 'options'),
         Output('bt-instrument', 'value')],
        Input('bt-spread-type', 'value'),
        State('bt-selection-store', 'data'),
    )
    def update_instrument_options(spread_type, saved_selection):
        if not spread_type:
            return [], None

        if spread_type == 'BondNewIssue':
            # One instrument per issue episode (newest first); the bucket book is in Portfolio.
            try:
                from web.tabs.alpha.backtest.new_issue_book import list_episodes
                eps = list_episodes()
            except Exception:
                eps = []
            options = [{'label': e['label'], 'value': e['key']} for e in eps]
            saved_selection = saved_selection or {}
            keep = saved_selection.get('instrument') if saved_selection.get('spread_type') == spread_type else None
            return options, (keep if keep in {o['value'] for o in options} else None)

        macro_options = []
        if spread_type == 'TBondSwap':
            macro_options = [
                {'label': 'Macro: TBond-FR007:1Y', 'value': f"{MACRO_PREFIX}TBond-FR007:1Y"},
                {'label': 'Macro: TBond-FR007:5Y', 'value': f"{MACRO_PREFIX}TBond-FR007:5Y"},
            ]

        df = load_spread_data(spread_type)
        options = macro_options if df is None or df.empty else (
            macro_options + [{'label': str(idx), 'value': str(idx)} for idx in df.index]
        )

        saved_selection = saved_selection or {}
        saved_instrument = saved_selection.get('instrument')
        saved_spread_type = saved_selection.get('spread_type')
        valid_values = {opt['value'] for opt in options}
        # Only keep the saved instrument if it still belongs to this spread
        # type (i.e. this call is the initial mount, not a genuine spread-type
        # change) and still appears in the freshly loaded options.
        if saved_spread_type == spread_type and saved_instrument in valid_values:
            return options, saved_instrument
        return options, None

    # -------------------------------------------------------------------------
    # BACKTEST: Display the current monthly regime for the selected instrument
    # -------------------------------------------------------------------------
    @app.callback(
        [Output('bt-regime-badge', 'children'),
         Output('bt-saved-state-badge', 'children')],
        [Input('bt-spread-type', 'value'),
         Input('bt-instrument', 'value'),
         Input('bt-save-params-status', 'children')],
    )
    def update_monthly_regime_badge(spread_type, instrument, _save_status):
        saved_badge = ""
        if spread_type == 'BondNewIssue':
            return (html.Span("Event strategy: one trade per issue episode, no regime router, no saved parameters.",
                              style={'color': THEME['text_sub'], 'fontSize': '12px'}), "")
        if is_pair_instrument(spread_type, instrument):
            # Pair instruments never use the monthly regime router: mean reversion only, one-way, default preset.
            saved = has_saved_state(spread_type, instrument)
            return (html.Span("Pair instrument: mean reversion only, one-way (long first leg), no regime router.",
                              style={'color': THEME['text_sub'], 'fontSize': '12px'}),
                    html.Span("Saved parameters in use (no regime schedule is stored for pairs)." if saved else
                              "Default preset (pairs are not tuned per instrument; Save only to override).",
                              style={'color': THEME['success'] if saved else THEME['text_sub'], 'fontSize': '11px'}))
        if spread_type and instrument and not (
            isinstance(instrument, str) and instrument.startswith(MACRO_PREFIX)
        ):
            if has_saved_state(spread_type, instrument):
                saved_badge = html.Span(
                    ui_status("ok", "Reviewed & saved — portfolio backtest uses this instrument's own parameters/regime schedule."),
                    style={'color': THEME['success'], 'fontSize': '11px'},
                )
            else:
                saved_badge = html.Span(
                    "Using default parameters/regime (not yet reviewed & saved for this instrument).",
                    style={'color': THEME['warning'], 'fontSize': '11px'},
                )
        return _regime_badge_for(spread_type, instrument), saved_badge

    def _regime_badge_for(spread_type, instrument):
        if not instrument or not spread_type:
            return ""

        try:
            from curves.calibration.regime import DEFAULT_REGIME_WINDOW, compute_regime_features
            regime = 'uncertain'
            score = 0.0
            regime_source = 'time-series'

            ts = None
            if isinstance(instrument, str) and instrument.startswith(MACRO_PREFIX):
                macro_name = instrument[len(MACRO_PREFIX):]
                ts = load_macro_series(macro_name)
            else:
                spread_df = load_spread_timeseries(spread_type)
                if spread_df is not None and instrument in spread_df.columns:
                    ts = spread_df[instrument].dropna()

            if ts is None or len(ts) < DEFAULT_REGIME_WINDOW + 5:
                return html.Span("Current month: insufficient history — no trade.", style={'color': THEME['warning'], 'fontSize': '12px'})

            regime_info = compute_regime_features(ts, window=DEFAULT_REGIME_WINDOW)
            regime = regime_info.get('regime', 'uncertain')
            score = regime_info.get('regime_score', 0.0)

            if np.isnan(score):
                score = 0.0

            regime_color = {'mean_reverting': THEME['success'], 'trending': THEME['accent'], 'uncertain': THEME['warning']}.get(regime, THEME['text_sub'])

            if regime == 'uncertain':
                badge_extra = html.Span(
                    f"  (score: {score:+.2f}; no trade)",
                    style={'color': THEME['warning'], 'fontSize': '11px'},
                )
            else:
                badge_extra = html.Span(
                    f"  (score: {score:+.2f}, source: {regime_source})",
                    style={'color': THEME['text_sub'], 'fontSize': '11px'},
                )
            # What the backtest actually trades: the monthly router's assigned
            # style (updates at review dates; sticky through 'uncertain'
            # months). The classifier above is recomputed on today's data and
            # can differ from it, so show both rather than let them look
            # contradictory.
            routed_extra = None
            if spread_type == 'TenorSpread' and not str(instrument).startswith(MACRO_PREFIX):
                try:
                    _res = run_instrument_backtest(spread_type, instrument)
                    _sched = _res.get('monthly_style_schedule') if isinstance(_res, dict) else None
                    if isinstance(_sched, pd.DataFrame) and not _sched.empty:
                        _last = _sched.iloc[-1]
                        _assigned = str(_last.get('assigned_style', '') or '').upper()
                        _mreg = str(_last.get('regime', '') or '')
                        _label = {'MR': 'MEAN-REVERTING', 'TREND': 'MOMENTUM'}.get(_assigned, _assigned)
                        routed_extra = html.Div([
                            html.Span("Monthly router (traded): ", style={'color': THEME['text_sub'], 'fontSize': '12px'}),
                            html.Span(_label, style={'color': THEME['accent'], 'fontWeight': 'bold', 'fontSize': '13px'}),
                            html.Span(f"  (last review: {_mreg})", style={'color': THEME['text_sub'], 'fontSize': '11px'}),
                        ])
                except Exception:
                    routed_extra = None
            badge = html.Div([
                *([routed_extra] if routed_extra is not None else []),
                html.Span("Current month (60d classifier): " if routed_extra is not None else "Current month: ",
                          style={'color': THEME['text_sub'], 'fontSize': '12px'}),
                html.Span(regime.upper().replace('_', '-'), style={'color': regime_color, 'fontWeight': 'bold', 'fontSize': '13px'}),
                badge_extra,
            ])
            return badge

        except Exception as exc:
            return html.Span(f"Regime detection error: {exc}", style={'color': THEME['warning'], 'fontSize': '11px'})

    # -------------------------------------------------------------------------
    # BACKTEST: Spread-type parameter presets, overridden by saved per-instrument
    # params when this instrument has already been reviewed & saved.
    # -------------------------------------------------------------------------
    @app.callback(
        [Output('bt-entry-z', 'value'),
         Output('bt-exit-z', 'value'),
         Output('bt-stop-z', 'value'),
         Output('bt-min-hold', 'value'),
         Output('bt-theta', 'value'),
         Output('bt-mom-window', 'value'),
         Output('bt-vol-window', 'value'),
         Output('bt-trailing-mult', 'value'),
         Output('bt-carry-z-weight', 'value'),
         Output('bt-mr-lookback', 'value'),
         Output('bt-allow-short', 'value')],
        [Input('bt-spread-type', 'value'),
         Input('bt-instrument', 'value')],
    )
    def preset_backtest_params(spread_type, instrument):
        # stop_z=3.0 in both presets: see run_monthly_style_backtest's stop_z default for the measured
        # rationale. mr_lookback=120 matches run_monthly_style_backtest's MR_LOOKBACK default.
        p = _instrument_param_preset(spread_type, instrument)
        allow = ['allow'] if p['allow_short'] is None else (['allow'] if p['allow_short'] else [])
        return tuple(p[k] for k in _PARAM_KEYS) + (allow,)

    # -------------------------------------------------------------------------
    # BACKTEST: Run Individual Backtest
    # -------------------------------------------------------------------------
    @app.callback(
        [Output('bt-individual-results', 'children'),
         Output('bt-individual-status', 'children')],
        Input('bt-run-individual-btn', 'n_clicks'),
        [State('bt-spread-type', 'value'),
         State('bt-instrument', 'value'),
         State('bt-entry-z', 'value'),
         State('bt-exit-z', 'value'),
         State('bt-stop-z', 'value'),
         State('bt-period', 'value'),
         State('bt-theta', 'value'),
         State('bt-mom-window', 'value'),
         State('bt-vol-window', 'value'),
         State('bt-trailing-mult', 'value'),
         State('bt-carry-z-weight', 'value'),
         State('bt-allow-short', 'value'),
         State('bt-min-hold', 'value'),
         State('bt-mr-lookback', 'value')],
        prevent_initial_call=True
    )
    def run_individual_backtest(
        n_clicks, spread_type, instrument, entry_z, exit_z, stop_z, period, theta,
        mom_window, vol_window, trailing_mult, carry_z_weight, allow_short, min_hold,
        mr_lookback
    ):
        if not n_clicks:
            return html.Div(), ""

        if not spread_type or not instrument:
            return html.Div("Please select spread type and instrument.", style={'color': THEME['text_sub']}), ""

        if spread_type == 'BondNewIssue':                      # event strategy: one issue episode per instrument
            try:
                from web.tabs.alpha.backtest.new_issue_book import episode_detail, EPISODE_SEP, ASSET_CLASSES
                parts = str(instrument).split(EPISODE_SEP)
                if len(parts) != 3 or parts[0] not in ASSET_CLASSES:
                    return html.Div("Pick an issue episode from the instrument list.", style={'color': THEME['warning']}), ""
                det = episode_detail(*parts)
                if det is None:
                    return html.Div(f"No data for episode {instrument}.", style={'color': THEME['warning']}), ""
                return _new_issue_episode_display(det), f"Backtest completed at {datetime.now().strftime('%H:%M:%S')}"
            except Exception as e:
                import traceback
                traceback.print_exc()
                return html.Div(f"Error executing OTRNIB backtest: {e}", style={'color': THEME['danger']}), ""

        ts = None
        display_instrument = instrument
        if isinstance(instrument, str) and instrument.startswith(MACRO_PREFIX):
            macro_name = instrument[len(MACRO_PREFIX):]
            display_instrument = macro_name
            ts = load_macro_series(macro_name)
        else:
            spread_ts = load_spread_timeseries(spread_type)
            if spread_ts is None:
                return html.Div(f"No time series data available for {spread_type}.", style={'color': THEME['warning']}), ""
            if instrument in spread_ts.columns:
                ts = spread_ts[instrument]
            else:
                return html.Div(f"Instrument {instrument} not found in data.", style={'color': THEME['warning']}), ""

        if ts is None or len(ts.tail(period).dropna()) < 60:
            return html.Div("Insufficient data for backtest.", style={'color': THEME['warning']}), ""
        # Full history goes to the engine (warm regime router / z anchor);
        # only trading and display are limited to the selected period.
        bt_start = window_start(ts, period)

        is_yield_based = spread_type in YIELD_BASED_SPREAD_TYPES

        carry_roll_ts_instrument: Optional[pd.Series] = None
        carry_roll_bp = 0.0
        ou_mean: Optional[float] = None
        is_stationary = False
        if not (isinstance(instrument, str) and instrument.startswith(MACRO_PREFIX)):
            try:
                cr_df = load_carry_roll_timeseries(spread_type)
                if isinstance(cr_df, pd.DataFrame) and not cr_df.empty:
                    if instrument in cr_df.columns:
                        carry_roll_ts_instrument = cr_df[instrument].dropna()
                    else:
                        cols_lower = {c.strip().lower(): c for c in cr_df.columns}
                        key_lower = str(instrument).strip().lower()
                        if key_lower in cols_lower:
                            carry_roll_ts_instrument = cr_df[cols_lower[key_lower]].dropna()

                snap_df = load_spread_data(spread_type)
                if isinstance(snap_df, pd.DataFrame) and not snap_df.empty:
                    row = None
                    if instrument in snap_df.index:
                        row = snap_df.loc[instrument]
                    elif 'ID' in snap_df.columns:
                        _m = snap_df['ID'].astype(str) == str(instrument)
                        if _m.any():
                            row = snap_df.loc[_m].iloc[0]

                    if row is not None:
                        for c in ['carry_roll', 'carry', 'CarryRoll3m', 'CarryRoll', 'Carry', 'carry_roll_3m']:
                            if c in row.index:
                                v = row.get(c)
                                if v is not None and np.isfinite(float(v)):
                                    carry_roll_bp = float(v)
                                    break
                        # ADF-confirmed stationary → use the OU long-run mean
                        # (StatInfo['mean']) as the MR fair-value anchor instead
                        # of a plain rolling(120) mean, so the backtest's entry
                        # signal is consistent with the same stationarity test
                        # that qualifies this spread for mean-reversion trading
                        # in the live Scan screener.
                        is_stationary = str(row.get('stationary', '')).strip().upper() == 'YES'
                        if is_stationary and 'mean' in row.index:
                            _m_val = row.get('mean')
                            if _m_val is not None and np.isfinite(float(_m_val)):
                                ou_mean = float(_m_val)
            except Exception:
                carry_roll_ts_instrument = None
                carry_roll_bp = 0.0
                ou_mean = None

            # YTM-based spreads: stored carry/snapshot carry is computed on the raw
            # spread value. Flip so LONG = expecting the spread to fall/narrow
            # (economically long the higher-yielding leg's price).
            # Same rule as run_instrument_backtest (backtest_state.carry_needs_negate):
            # XsYs TenorSpreads flip; flies, cross-curve TenorSpread names and
            # SwapSpread are already stored as BUY = engine LONG and must NOT be
            # negated again here. (This block used to carry its own copy of the rule,
            # which kept flipping SwapSpread after the shared one was fixed.)
            _needs_negate = carry_needs_negate(spread_type, instrument if isinstance(instrument, str) else '')
            if _needs_negate:
                if carry_roll_ts_instrument is not None:
                    carry_roll_ts_instrument = -carry_roll_ts_instrument
                carry_roll_bp = -carry_roll_bp

            # ou_mean is the fair-value anchor for the PRICE SERIES passed to the
            # engine below (`-ts if _negate_ts else ts`), so it must follow that
            # same sign flip -- NOT `_needs_negate`, which only governs carry's
            # already-sign-adjusted storage convention. Using `_needs_negate` here
            # left ou_mean un-negated for fly instruments (3+ \d+s groups, e.g.
            # CGB-10s20s30s) while the price series was still negated, putting
            # `mean` and `s` on opposite sides of zero and producing spurious
            # z-scores of 20+ (see blended_mr_mean / composite z-score, Sep 2025+).
            if ou_mean is not None and is_yield_based:
                ou_mean = -ou_mean

        try:
            duration_mult = _get_duration_mult(instrument, spread_type)
            bc_long, bc_short = backtest_borrow_cost_bp(spread_type, instrument)

            # Carry is raw carry+roll only: no financing (deducted at portfolio
            # level) and no borrow cost (partly netted against the Beta book) --
            # see BACKTEST_INCLUDE_BORROW_COST in backtest_state.py. So there is
            # no direction-specific SELL carry series either.
            _cr_sell_for_chart = None    # negated carry_roll for SELL chart display
            _cr_sell_for_backtest = None  # unnegated carry_roll for SELL _carry_accrual

            _negate_ts = is_yield_based

            # Same execution rules as the book (Phase 5): liquidity cost, entry block, T+1 fills.
            from .backtest_state import (backtest_liquidity_inputs, BACKTEST_FILL_LAG,
                                         BACKTEST_CONFIRM_DAYS, BACKTEST_MAX_HOLD_DAYS)
            if isinstance(instrument, str) and instrument.startswith(MACRO_PREFIX):
                _liq = (0.0, None)
            else:
                _liq = backtest_liquidity_inputs(spread_type, instrument, ts.index)
            _bt_kwargs = dict(
                ts=-ts if _negate_ts else ts,
                spread_type=spread_type,
                entry_z=entry_z or 2.0,
                exit_z=exit_z or 0.5,
                stop_z=stop_z or 3.0,
                min_hold=int(min_hold) if min_hold is not None else 7,
                theta=float(theta) if theta is not None else 1.25,
                vol_window=int(vol_window) if vol_window is not None else 60,
                trailing_mult=float(trailing_mult) if trailing_mult is not None else 3.0,
                carry_roll_ts=carry_roll_ts_instrument,
                carry_roll_bp=carry_roll_bp,
                duration_mult=duration_mult,
                borrow_cost_long_bp=bc_long,
                borrow_cost_short_bp=bc_short,
                allow_short=_allow_short_enabled(allow_short) and short_allowed(instrument),
                carry_roll_sell_ts=_cr_sell_for_backtest,
                mom_window=int(mom_window) if mom_window is not None else 20,
                ou_mean=ou_mean,
                carry_z_weight=float(carry_z_weight) if carry_z_weight is not None else 0.5,
                mr_lookback=int(mr_lookback) if mr_lookback is not None else 120,
                allow_trend_style=_allow_trend_style_for(spread_type, instrument),
                start_date=bt_start,
                txn_cost_bp=_liq[0], entry_allowed=_liq[1],
                fill_lag=BACKTEST_FILL_LAG, confirm_days=BACKTEST_CONFIRM_DAYS, max_hold=BACKTEST_MAX_HOLD_DAYS,
            )
            _pair_inp = None
            if is_pair_instrument(spread_type, instrument):
                # Pair instruments (OFR{k}OTR-*, <bond>-HDG): same hedge-aware inputs as the book / Candidates
                # runner -- P&L on yesterday's bonds, forced close at a hedge change, one-way, no carry/mean anchor.
                _pair_inp = pair_backtest_inputs(spread_type, instrument)
                if _pair_inp is not None:
                    _bt_kwargs.update(
                        ts=_pair_inp['spread_ts'], pnl_ts=_pair_inp['pnl_ts'], force_close=_pair_inp['force_close'],
                        min_sigma=0.01, allow_short=False, ou_mean=None, carry_roll_ts=_pair_inp.get('carry_roll_ts'), carry_roll_bp=0.0,
                        carry_z_weight=0.0, duration_mult=float(_pair_inp.get('duration') or 1.0),
                        borrow_cost_long_bp=0.0, borrow_cost_short_bp=0.0, allow_trend_style=False)
            results = _run_monthly_style_switch_backtest(**_bt_kwargs)
            try:
                _windows = _standard_windows_table(
                    _run_monthly_style_switch_backtest(**{**_bt_kwargs, 'start_date': None}))
            except Exception:
                _windows = None

            # For YTM-based spreads: restore original display signs after internal inversion.
            if _negate_ts and isinstance(results, dict):
                results['spread_ts'] = ts if bt_start is None else ts.loc[ts.index >= bt_start]
                for key in ('zscore_ts', 'composite_signal_ts', 'trend_state_ts', 'norm_mom_ts'):
                    series = results.get(key)
                    if isinstance(series, pd.Series):
                        results[key] = -series
                # NOTE: direction labels ('LONG'/'SHORT') from both engines are already
                # correct after the sign inversion above — the engines see -ts, so
                # their internal LONG (position=+1) means "expects the inverted series
                # to rise", i.e. "expects the raw yield-based spread to fall/narrow",
                # which is exactly the documented LONG convention for yield-based
                # spreads. No further relabeling is needed (previously the trend path
                # incorrectly re-flipped LONG/SHORT here, mislabeling every trend
                # signal for TenorSpread/SwapSpread/etc.).
                for trade in results.get('trades', []):
                    for k in ('entry_price', 'exit_price', 'entry_z', 'exit_z'):
                        if k in trade:
                            trade[k] = -trade[k]
                open_trade = results.get('open_trade')
                if isinstance(open_trade, dict):
                    for k in ('entry_price', 'current_price', 'entry_z'):
                        if k in open_trade and open_trade[k] is not None:
                            open_trade[k] = -open_trade[k]
                _tdf = results.get('trades_df')
                if isinstance(_tdf, pd.DataFrame) and not _tdf.empty:
                    for k in ('entry_price', 'exit_price', 'entry_z', 'exit_z'):
                        if k in _tdf.columns:
                            results['trades_df'][k] = -_tdf[k]
        except Exception as exc:
            import traceback
            return html.Div(f"Backtest engine error: {exc}\n{traceback.format_exc(limit=8)}", style={'color': THEME['warning'], 'whiteSpace': 'pre-wrap', 'fontSize': '11px', 'padding': '10px'}), f"Error at {datetime.now().strftime('%H:%M:%S')}"

        # Inject SELL carry+roll timeseries for chart display
        if isinstance(results, dict) and _cr_sell_for_chart is not None:
            results['carry_roll_sell_ts'] = _cr_sell_for_chart
        if isinstance(results, dict):
            # The style schedule is produced inside the runner from the same
            # (sign-normalised) series the engines see — do not recompute it here
            # from the raw series, which would classify yield-based spreads on the
            # opposite orientation.
            results['spread_type'] = spread_type

        n_reviews = 0
        n_tradeable = 0
        _sched = results.get('monthly_style_schedule') if isinstance(results, dict) else None
        if isinstance(_sched, pd.DataFrame) and not _sched.empty:
            n_reviews = int(len(_sched))
            n_tradeable = int(_sched['assigned_style'].isin(['mr', 'trend']).sum())

        status = (
            f"Backtest completed at {datetime.now().strftime('%H:%M:%S')} "
            f"[monthly regime routing; {n_tradeable}/{n_reviews} months tradeable]"
        )
        try:
            display = build_backtest_results_display(results, title=f"Backtest: {display_instrument} ({spread_type})")
            if _windows is not None:
                display = html.Div([_windows, display])
            _book = pair_book_summary(spread_type) if is_pair_instrument(spread_type, instrument) else None
            if _book:
                display = html.Div([_pair_book_strip(_book, spread_type), display])
        except Exception as exc:
            import traceback
            display = html.Div(f"Display error: {exc}\n{traceback.format_exc(limit=6)}", style={'color': THEME['warning'], 'whiteSpace': 'pre-wrap', 'fontSize': '11px', 'padding': '10px'})

        return display, status

    # -------------------------------------------------------------------------
    # BACKTEST: Save reviewed instrument's parameters + monthly regime schedule
    # -------------------------------------------------------------------------
    @app.callback(
        Output('bt-save-params-status', 'children'),
        Input('bt-save-params-btn', 'n_clicks'),
        [State('bt-spread-type', 'value'),
         State('bt-instrument', 'value'),
         State('bt-entry-z', 'value'),
         State('bt-exit-z', 'value'),
         State('bt-stop-z', 'value'),
         State('bt-period', 'value'),
         State('bt-theta', 'value'),
         State('bt-mom-window', 'value'),
         State('bt-vol-window', 'value'),
         State('bt-trailing-mult', 'value'),
         State('bt-carry-z-weight', 'value'),
         State('bt-allow-short', 'value'),
         State('bt-min-hold', 'value'),
         State('bt-mr-lookback', 'value')],
        prevent_initial_call=True,
    )
    def save_individual_backtest_params(
        n_clicks, spread_type, instrument, entry_z, exit_z, stop_z, period, theta,
        mom_window, vol_window, trailing_mult, carry_z_weight, allow_short, min_hold,
        mr_lookback,
    ):
        if not n_clicks:
            return ""
        if not spread_type or not instrument:
            return "Select a spread type and instrument before saving."
        if isinstance(instrument, str) and instrument.startswith(MACRO_PREFIX):
            return "Macro series are not saveable (no spread_type/instrument key)."

        if spread_type == 'BondNewIssue':
            return "Event episodes have no parameters to save."
        if is_pair_instrument(spread_type, instrument):
            # The pair runner reads only these parameters; there is no regime schedule and no short side to save.
            try:
                save_instrument_params(spread_type, instrument, {
                    'entry_z': entry_z if entry_z is not None else 2.0,
                    'exit_z': exit_z if exit_z is not None else 0.5,
                    'stop_z': stop_z if stop_z is not None else 3.0,
                    'min_hold': int(min_hold) if min_hold is not None else 7,
                    'theta': theta if theta is not None else 1.25,
                    'mom_window': mom_window if mom_window is not None else 20,
                    'vol_window': vol_window if vol_window is not None else 60,
                    'trailing_mult': trailing_mult if trailing_mult is not None else 1.5,
                    'carry_z_weight': float(carry_z_weight) if carry_z_weight is not None else 0.5,
                    'mr_lookback': int(mr_lookback) if mr_lookback is not None else 120,
                    'allow_short': False,
                })
                return (f"Saved parameters for {instrument} ({spread_type}) at {datetime.now().strftime('%H:%M:%S')} "
                        "[pair: MR only, one-way, no regime schedule]")
            except Exception as exc:
                return f"Save failed: {exc}"

        try:
            spread_ts = load_spread_timeseries(spread_type)
            if spread_ts is None or instrument not in spread_ts.columns:
                return f"No time series data available for {instrument}."
            # Full history, not tail(period): a truncated series leaves the
            # first months on 'insufficient_history' -> default MR, and that
            # schedule would then be saved as the reviewed one.
            ts = spread_ts[instrument]

            # Match run_individual_backtest's orientation exactly: the schedule
            # must be built on the same (sign-normalised) series the engine
            # actually sees, or a yield-based spread's regime classification
            # here would silently disagree with the one used at run time.
            is_yield_based = spread_type in YIELD_BASED_SPREAD_TYPES
            ts_for_schedule = -ts if is_yield_based else ts

            schedule, month_to_style = build_monthly_style_schedule(
                ts_for_schedule, _default_style_for_spread(spread_type),
                allow_trend_style=_allow_trend_style_for(spread_type, instrument),
            )
            if schedule.empty:
                return "Could not build a monthly regime schedule (insufficient history)."

            params = {
                'entry_z': entry_z if entry_z is not None else 2.0,
                'exit_z': exit_z if exit_z is not None else 0.5,
                'stop_z': stop_z if stop_z is not None else 3.0,
                'min_hold': int(min_hold) if min_hold is not None else 7,
                'theta': theta if theta is not None else 1.25,
                'mom_window': mom_window if mom_window is not None else 20,
                'vol_window': vol_window if vol_window is not None else 60,
                'trailing_mult': trailing_mult if trailing_mult is not None else 3.0,
                'carry_z_weight': float(carry_z_weight) if carry_z_weight is not None else 0.5,
                'mr_lookback': int(mr_lookback) if mr_lookback is not None else 120,
                'allow_short': _allow_short_enabled(allow_short),
            }
            save_instrument_state(spread_type, instrument, params, month_to_style, schedule)
            n_tradeable = int(schedule['assigned_style'].isin(['mr', 'trend']).sum())
            return (
                f"Saved {instrument} ({spread_type}) at {datetime.now().strftime('%H:%M:%S')} "
                f"[{n_tradeable}/{len(schedule)} months tradeable]"
            )
        except Exception as exc:
            return f"Save failed: {exc}"

    # -------------------------------------------------------------------------
    # BACKTEST: Portfolio Data Preview Callback
    # -------------------------------------------------------------------------
    @app.callback(
        Output('bt-portfolio-data-preview', 'children'),
        [Input('alpha-optimized-weights', 'data'),
         Input('bt-portfolio-source', 'value'),
         Input('bt-default-portfolio-store', 'data')],
    )
    def update_portfolio_preview(optimized_data, source, default_portfolio_data):
        portfolio_data, is_default = _resolve_portfolio_source(source, optimized_data, default_portfolio_data)

        if not portfolio_data:
            msg = (
                "Could not build the default portfolio (no long-history instruments found)."
                if is_default else
                "No portfolio data loaded. Please go to the 'Portfolio' tab and run 'Calculate Score & Allocation' first."
            )
            return html.P(msg, style={'color': 'var(--accent-amber)', 'fontStyle': 'italic', 'fontSize': '12px'})

        try:
            n_assets = len(portfolio_data)
            total_weight = sum(float(item.get('weight', 0) or 0) for item in portfolio_data)
            n_buy  = sum(1 for item in portfolio_data if item.get('direction') == 'BUY')
            n_sell = sum(1 for item in portfolio_data if item.get('direction') == 'SELL')

            style_counts: dict = {}
            for item in portfolio_data:
                style = item.get('style', 'Unknown')
                style_counts[style] = style_counts.get(style, 0) + 1

            sorted_assets = sorted(portfolio_data, key=lambda x: float(x.get('weight', 0) or 0), reverse=True)
            asset_rows = []
            n_reviewed = 0
            for item in sorted_assets:
                w = float(item.get('weight', 0) or 0)
                _dir = item.get('direction', 'N/A')
                _dir_color = 'var(--accent-green)' if _dir == 'BUY' else ('var(--negative)' if _dir == 'SELL' else 'var(--text-muted)')
                full_id = str(item.get('ID', ''))
                _sp_type = item.get('spread_type', '')
                _inst = full_id.split('|', 1)[1] if '|' in full_id else full_id
                if not _sp_type and '|' in full_id:
                    _sp_type = full_id.split('|', 1)[0]
                _reviewed = bool(_sp_type) and has_saved_state(_sp_type, _inst)
                if _reviewed:
                    n_reviewed += 1
                _review_tag = html.Span(
                    " [reviewed]" if _reviewed else " [default]",
                    style={'color': 'var(--accent-green)' if _reviewed else 'var(--text-muted)',
                           'fontSize': '10px', 'marginLeft': '4px'},
                )
                asset_rows.append(html.Div([
                    html.Span('•', style={'color': 'var(--text-muted)', 'marginRight': '6px'}),
                    html.Span(f"{item.get('ID', 'Unknown')} — {w*100:.1f}%", style={'color': 'var(--text-secondary)'}),
                    html.Span(f" ({_dir})", style={'color': _dir_color, 'fontWeight': '600', 'marginLeft': '4px'}),
                    _review_tag,
                ], style={'fontSize': '11px', 'padding': '3px 0', 'fontFamily': 'var(--font-mono, monospace)'}))

            _stat_lbl = {'fontSize': '9px', 'fontWeight': '600', 'letterSpacing': '0.05em',
                         'textTransform': 'uppercase', 'color': 'var(--text-muted)', 'marginBottom': '2px'}

            return html.Div([
                html.Div([
                    html.Div([html.Div("Total Assets", style=_stat_lbl), html.Div(f"{n_assets}", style={'color': 'var(--accent-amber)', 'fontSize': '13px', 'fontWeight': '600'})]),
                    html.Div([html.Div("Weight Sum", style=_stat_lbl), html.Div(f"{total_weight*100:.1f}%", style={'color': 'var(--text-primary)', 'fontSize': '13px'})]),
                    html.Div([html.Div("Direction", style=_stat_lbl), html.Div(f"BUY: {n_buy} / SELL: {n_sell}", style={'color': 'var(--text-primary)', 'fontSize': '12px'})]),
                    html.Div([html.Div("Styles", style=_stat_lbl), html.Div(' | '.join([f"{k}: {v}" for k, v in style_counts.items()]), style={'color': 'var(--text-primary)', 'fontSize': '11px'})]),
                ], style={'display': 'grid', 'gridTemplateColumns': '1fr 1fr', 'gap': '8px', 'marginBottom': '8px'}),
                html.Div(
                    f"{n_reviewed} of {n_assets} instruments reviewed & saved (own params/regime schedule); "
                    f"{n_assets - n_reviewed} use the default parameters/regime below.",
                    style={'fontSize': '10px', 'color': 'var(--text-muted)', 'fontStyle': 'italic', 'marginBottom': '10px'},
                ),
                html.Div(
                    "Active Portfolio Assets (Backtest Universe)"
                    + (" — Default: Curve & Cross-Asset Spreads (risk parity, direction from z-score):" if is_default else ":"),
                    style={'fontSize': '11px', 'color': 'var(--text-muted)', 'marginBottom': '6px'},
                ),
                html.Div(asset_rows, style={'maxHeight': '180px', 'overflowY': 'auto', 'border': '1px solid var(--border-default)',
                                            'borderRadius': '4px', 'padding': '6px 10px', 'background': 'var(--surface-input)'}),
            ])
        except Exception as e:
            return html.P(f"Error parsing portfolio data: {str(e)}", style={'color': 'var(--negative)'})

    # Portfolio backtest date mode: show the preset dropdown or the calendar picker,
    # and seed the picker from the preset so switching to Custom starts sensible.
    @app.callback(
        [Output('bt-port-period-container', 'style'),
         Output('bt-port-dates-container', 'style')],
        Input('bt-port-date-mode', 'value'),
    )
    def toggle_port_date_mode(mode):
        dates_style = {'gridColumn': '1 / -1', 'position': 'relative', 'zIndex': 999}
        if mode == 'custom':
            return {'display': 'none'}, {**dates_style, 'display': 'block'}
        return {'display': 'block'}, {**dates_style, 'display': 'none'}

    @app.callback(
        [Output('bt-port-date-range', 'start_date'),
         Output('bt-port-date-range', 'end_date')],
        Input('bt-port-period', 'value'),
        prevent_initial_call=True,
    )
    def sync_port_dates_from_preset(period):
        end = pd.Timestamp.today().normalize()
        start = end - pd.tseries.offsets.BDay(int(period or 504))
        return start.date(), end.date()

    # -------------------------------------------------------------------------
    # BACKTEST: Run Portfolio Backtest
    # -------------------------------------------------------------------------
    @app.callback(
        [Output('bt-portfolio-results', 'children'),
         Output('bt-portfolio-status', 'children'),
         Output('bt-portfolio-last-result-store', 'data')],
        Input('bt-run-portfolio-btn', 'n_clicks'),
        [State('alpha-optimized-weights', 'data'),
         State('bt-portfolio-source', 'value'),
         State('bt-default-portfolio-store', 'data'),
         State('bt-initial-capital', 'value'),
         State('bt-txn-cost', 'value'),
         State('bt-port-period', 'value'),
         State('bt-port-date-mode', 'value'),
         State('bt-port-date-range', 'start_date'),
         State('bt-port-date-range', 'end_date'),
         State('bt-entry-z', 'value'),
         State('bt-exit-z', 'value'),
         State('bt-stop-z', 'value'),
         State('bt-min-hold', 'value'),
         State('bt-port-er-gate-on', 'value'),
         State('bt-port-er-max', 'value'),
         State('bt-port-er-window', 'value')],
        prevent_initial_call=True
    )
    def run_portfolio_backtest(n_clicks, optimized_data, source, default_portfolio_data,
                               capital, txn_cost, period,
                               date_mode, custom_start, custom_end,
                               entry_z, exit_z, stop_z, min_hold,
                               er_gate_on, er_max, er_window):
        if not n_clicks:
            return html.Div(), "", None

        optimized_data, is_default = _resolve_portfolio_source(source, optimized_data, default_portfolio_data)

        if not optimized_data:
            msg = (
                "Could not build the default portfolio (no long-history instruments found)."
                if is_default else
                "No optimized portfolio data found. Please go to the 'Portfolio' tab and run 'Calculate Score & Allocation' first."
            )
            return html.Div(msg, style={'color': THEME['warning'], 'padding': '20px'}), "Waiting for portfolio data...", None

        if source == _NEW_ISSUE_SOURCE:                        # event book: its own engine, no weights / margin
            try:
                from web.tabs.alpha.backtest.new_issue_book import run_book, MODES
                allm = {m: run_book(m) for m in MODES}
                book = allm['event_day']
                return (_new_issue_display(book, compare=allm), f"Backtest completed at {datetime.now().strftime('%H:%M:%S')} - "
                        f"{book['kpi']['n_trades']} trades", None)
            except Exception as e:
                import traceback
                traceback.print_exc()
                return html.Div(f"Error executing New-Issue book backtest: {e}", style={'color': THEME['danger']}), "Error", None

        try:
            # 'Max Margin (MM)' backtest setting: the netted-margin budget the
            # book's gross notional (and so every MM P&L figure) is sized to.
            margin_budget_mm = capital
            lookback_days = int(period) if period is not None else 252
            # Custom mode: explicit calendar window instead of trailing N rows.
            win_start = win_end = None
            if date_mode == 'custom':
                if not custom_start or not custom_end:
                    return (html.Div("Pick both a start and an end date.",
                                     style={'color': THEME['warning'], 'padding': '20px'}),
                            "Date range incomplete", None)
                win_start, win_end = pd.Timestamp(custom_start), pd.Timestamp(custom_end)
                if win_start >= win_end:
                    return (html.Div("Start date must be before end date.",
                                     style={'color': THEME['warning'], 'padding': '20px'}),
                            "Invalid date range", None)
                lookback_days = max(int(np.busday_count(win_start.date(), win_end.date())), 1)

            asset_data = {}
            weights = {}
            valid_assets = []

            for item in optimized_data:
                full_id = item.get('ID')
                weight = float(item.get('weight', 0.0))
                if not full_id or weight <= 0:
                    continue
                spread_type = item.get('spread_type')
                instrument = full_id
                if '|' in full_id:
                    _type, _inst = full_id.split('|', 1)
                    if not spread_type:
                        spread_type = _type
                    instrument = _inst
                if not spread_type:
                    continue
                df_spread = load_spread_timeseries(spread_type)
                if df_spread is None or instrument not in df_spread.columns:
                    print(f"[WARN] Data not found for {full_id} (Type={spread_type}, Inst={instrument})")
                    continue
                series = df_spread[instrument].dropna()
                if len(series) < 10:
                    continue
                # Different spread types store their index as str, datetime.date,
                # or Timestamp (see load_spread_timeseries per-type branches) —
                # normalize before combining series across types into one
                # DataFrame below, or sort_index() raises on the mixed-type index.
                if not isinstance(series.index, pd.DatetimeIndex):
                    series = series.copy()
                    series.index = pd.to_datetime(series.index)
                asset_data[full_id] = series
                weights[full_id] = weight
                valid_assets.append(full_id)

            if not valid_assets:
                return html.Div("Failed to load historical data for any selected assets.", style={'color': THEME['danger']}), "Data load failed", None

            # Each instrument backtests over its own available history, trimmed
            # to the requested lookback independently — NOT the intersection of
            # every instrument's history. A single recently-issued bond in the
            # book (e.g. a bond a few weeks old) would otherwise collapse every
            # other instrument's usable window down to that bond's short
            # history, well under run_spread_backtest's own 130-day minimum,
            # and silently zero out the whole portfolio backtest. Equity curves
            # are combined by union (ffill/fillna(0), see df_equity below), so
            # instruments never need a shared price index up front.

            # --- Per-trade signal-driven backtests, combined by portfolio weight ---
            item_lookup = {_i.get('ID'): _i for _i in optimized_data if _i.get('ID')}
            total_weight_raw = sum(weights[a] for a in valid_assets)
            alloc_weights = {a: weights[a] / total_weight_raw for a in valid_assets}

            _TRACE_COLORS = [
                'rgba(100,149,237,0.8)', 'rgba(255,165,0,0.8)',   'rgba(255,99,71,0.8)',
                'rgba(144,238,144,0.8)', 'rgba(238,130,238,0.8)', 'rgba(64,224,208,0.8)',
                'rgba(255,215,0,0.8)',   'rgba(250,128,114,0.8)', 'rgba(173,216,230,0.8)',
                'rgba(255,182,193,0.8)',
            ]

            weighted_equity: dict = {}
            _cap_ctx: dict = {}
            weighted_position: dict = {}
            trade_summaries: list = []
            # Weighted-average margin per unit of book notional (DV01-based
            # single-leg proxy, ~2.5x-calibrated for the cross-leg netting it
            # can't see -- see estimate_margin_mm). Lets ROE be reported
            # alongside ROA: ROA is return on gross notional, ROE is return
            # on the capital the book actually ties up as margin.
            margin_ratio_per_notional = 0.0

            for asset in valid_assets:
                _item = item_lookup.get(asset, {})
                weight = alloc_weights[asset]
                spread_type = _item.get('spread_type', '')
                # `style` is never "trend"/"TrendFollowing" in this codebase (only
                # MeanReversion/Carry/EventDriven/Mixed/Unknown are ever assigned),
                # so a substring check here always routes to MR. Trend-following was
                # tried book-wide via a monthly regime router and disabled after it
                # hurt Sharpe (mislabeled trend broadly); the reviewed exception is
                # the explicit TREND_ROUTED_INSTRUMENTS whitelist below, populated
                # only from instruments where a full MR-vs-trend backtest scan showed
                # MR structurally can't trade the spread and trend is consistently
                # profitable across both full-history and recent windows.
                run_trend = (spread_type, asset) in TREND_ROUTED_INSTRUMENTS
                try:
                    _dur = _get_duration_mult(asset, spread_type)
                    margin_ratio_per_notional += weight * estimate_margin_mm(1.0, _dur)
                except Exception:
                    pass

                ts = asset_data[asset].sort_index()
                if win_start is not None:
                    ts = ts.loc[win_start:win_end]
                elif lookback_days < len(ts):
                    ts = ts.iloc[-lookback_days:]
                is_yield_based = spread_type in YIELD_BASED_SPREAD_TYPES
                ts_bt = -ts if is_yield_based else ts

                _cr_ts, _cr_bp = None, 0.0
                _ou_mean: Optional[float] = None
                try:
                    _cr_df = load_carry_roll_timeseries(spread_type)
                    if isinstance(_cr_df, pd.DataFrame) and asset in _cr_df.columns:
                        _cr_ts = _cr_df[asset].dropna()
                    _snap = load_spread_data(spread_type)
                    if isinstance(_snap, pd.DataFrame) and asset in _snap.index:
                        _row = _snap.loc[asset]
                        for _c in ['carry_roll', 'carry', 'CarryRoll3m']:
                            if _c in _row.index:
                                _v = _row.get(_c)
                                if _v is not None and np.isfinite(float(_v)):
                                    _cr_bp = float(_v)
                                    break
                        # Same ADF-gated OU-mean anchor as the individual backtest
                        # path (see engine_mr.run_spread_backtest's ou_mean docstring)
                        # — only used for MR-style assets below.
                        if str(_row.get('stationary', '')).strip().upper() == 'YES' and 'mean' in _row.index:
                            _mv = _row.get('mean')
                            if _mv is not None and np.isfinite(float(_mv)):
                                _ou_mean = float(_mv)
                except Exception:
                    pass

                # YTM-based spreads: flip stored carry to match the price-series
                # inversion above (LONG = expecting the spread to fall/narrow).
                # Carry is flipped only where stored flipped (XsYs); flies and
                # cross-curve TenorSpread names are already BUY = engine LONG.
                # ou_mean follows the series inversion, not the carry rule.
                if carry_needs_negate(spread_type, asset):
                    if _cr_ts is not None:
                        _cr_ts = -_cr_ts
                    _cr_bp = -_cr_bp
                if is_yield_based and _ou_mean is not None:
                    _ou_mean = -_ou_mean

                dur = _get_duration_mult(asset, spread_type)
                _bc_long, _bc_short = backtest_borrow_cost_bp(spread_type, asset)

                # Reviewed instruments (Save Parameters on the individual panel)
                # get their own tuned params and month-by-month MR/trend regime
                # schedule instead of the book-wide global params + one static
                # style tag for the whole history. Unreviewed instruments fall
                # through to the existing behaviour below unchanged.
                _saved_params = load_instrument_params(spread_type, asset)
                # SwapSpread names always take the preset path: the book-wide UI defaults (entry 2.0 /
                # exit 0.5, no heavy carry weight) gave book Sharpe 1.25 against 1.96 for the swap preset
                # (2026-12-02 test), so unsaved swap names must not fall through to them.
                if _saved_params is not None or spread_type == 'SwapSpread' or is_pair_instrument(spread_type, asset.split('|', 1)[1] if '|' in asset else asset):
                    # Same builder as the Candidates reconcile / Individual run
                    # (saved params, preset for gaps, regime recomputed -- not the
                    # frozen saved month_to_style), so a Core name holds the same
                    # position in every view. Window follows this run's lookback.
                    _inst_id = asset.split('|', 1)[1] if '|' in asset else asset
                    res = run_instrument_backtest(spread_type, _inst_id, period=lookback_days,
                                                  start=win_start, end=win_end)
                    if res is None:
                        res = {'error': 'saved-state backtest failed'}
                    if 'error' not in res and isinstance(res.get('equity_ts'), pd.Series):
                        eq = res['equity_ts'].copy()
                        eq.index = pd.to_datetime(eq.index)
                        weighted_equity[asset] = eq * weight
                        weighted_position[asset] = _signed_position(res, eq.index, weight)
                        _cap_ctx[asset] = (spread_type, _inst_id, res.get('trades'), dur)
                        trade_summaries.append({
                            'Asset': asset,
                            'Direction': latest_position(res),
                            'Input Dir': _item.get('direction', 'N/A'),
                            'Style': f"{_item.get('style', 'N/A')} (reviewed)",
                            'Weight': f"{weight * 100:.1f}%",
                            '# Trades': res.get('n_trades', 0),
                            'Win Rate': f"{res.get('win_rate', 0):.0f}%",
                            'Wtd PnL (bp)': round(float(res.get('total_pnl', 0)) * weight, 1),
                        })
                        continue
                    # Saved-state path failed to produce usable results; fall
                    # through to the default single-style backtest below rather
                    # than silently dropping the asset from the book.

                _entry_z  = float(entry_z)  if entry_z  is not None else 2.0
                _exit_z   = float(exit_z)   if exit_z   is not None else 0.5
                _stop_z   = float(stop_z)   if stop_z   is not None else 3.0
                _min_hold = int(min_hold) if min_hold is not None else 7
                _er_max = float(er_max) if ('on' in (er_gate_on or []) and er_max is not None) else None
                _er_window = int(er_window) if er_window is not None else 20

                try:
                    if run_trend:
                        # Validated TenorSpread trend preset (matches
                        # preset_backtest_params below and the backtest that
                        # justified this instrument's TREND_ROUTED_INSTRUMENTS
                        # entry: mom_window=30/trailing_mult=2.0, not the generic
                        # 20/1.5 run_trend_backtest_dc defaults).
                        res = run_trend_backtest_dc(
                            spread_ts=ts_bt, carry_roll_ts=_cr_ts,
                            carry_roll_bp=_cr_bp, duration_mult=dur,
                            allow_short=True,
                            spread_type=spread_type,
                            theta=1.50 if spread_type == 'TenorSpread' else 1.25,
                            mom_window=30 if spread_type == 'TenorSpread' else 20,
                            vol_window=90 if spread_type == 'TenorSpread' else 60,
                            trailing_mult=2.0 if spread_type == 'TenorSpread' else 1.5,
                            adaptive_theta=True,
                            theta_min_mult=0.5,
                            theta_max_mult=2.5,
                            min_hold=_min_hold,
                        )
                    else:
                        res = run_spread_backtest(
                            spread_ts=ts_bt, carry_roll_ts=_cr_ts,
                            carry_roll_bp=_cr_bp, duration_mult=dur,
                            borrow_cost_long_bp=_bc_long,
                            borrow_cost_short_bp=_bc_short,
                            spread_type=spread_type,
                            entry_z=_entry_z,
                            exit_z=_exit_z,
                            stop_z=_stop_z,
                            min_hold=_min_hold,
                            ou_mean=_ou_mean,
                            er_max=_er_max,
                            er_window=_er_window,
                            txn_cost_bp=backtest_txn_cost_bp(spread_type, asset.split('|', 1)[1] if '|' in asset else asset),
                        )
                except Exception:
                    continue

                if 'error' in res or not isinstance(res.get('equity_ts'), pd.Series):
                    continue

                eq = res['equity_ts'].copy()
                eq.index = pd.to_datetime(eq.index)
                weighted_equity[asset] = eq * weight
                weighted_position[asset] = _signed_position(res, eq.index, weight)
                _cap_ctx[asset] = (spread_type, asset.split('|', 1)[1] if '|' in asset else asset, res.get('trades'), dur)

                trade_summaries.append({
                    'Asset': asset,
                    'Direction': latest_position(res),
                    'Input Dir': _item.get('direction', 'N/A'),
                    'Style': f"{_item.get('style', 'N/A')} (trend-routed)" if run_trend else _item.get('style', 'N/A'),
                    'Weight': f"{weight * 100:.1f}%",
                    '# Trades': res.get('n_trades', 0),
                    'Win Rate': f"{res.get('win_rate', 0):.0f}%",
                    'Wtd PnL (bp)': round(float(res.get('total_pnl', 0)) * weight, 1),
                })

            if not weighted_equity:
                return html.Div("No backtest results for any assets.", style={'color': THEME['danger'], 'padding': '20px'}), "No results", None

            # H1 (Phase 5): the same book on fixed reporting windows, from a full-history re-run of every name that
            # uses the shared instrument backtest (saved params or SwapSpread). Same weights; no capacity cap.
            _std_tbl, _std_n = None, 0
            try:
                _full, _ent = {}, []
                for _a, (_st, _iid, _tr, _du) in _cap_ctx.items():
                    if load_instrument_params(_st, _a) is None and _st != 'SwapSpread':
                        continue
                    _r = run_instrument_backtest(_st, _iid, period=10 ** 6)
                    if not isinstance(_r, dict) or not isinstance(_r.get('equity_ts'), pd.Series):
                        continue
                    _e = _r['equity_ts'].astype(float)
                    _e.index = pd.to_datetime(_e.index)
                    _full[_a] = _e.diff().fillna(0.0) * alloc_weights[_a]
                    _ent += [t.get('entry_date') for t in _r.get('trades', [])]
                if _full:
                    _std_n = len(_full)
                    _std_tbl = _standard_windows_table({
                        'equity_ts': pd.DataFrame(_full).sort_index().fillna(0.0).sum(axis=1).cumsum(),
                        'trades_df': pd.DataFrame({'entry_date': pd.to_datetime(_ent)})})
            except Exception:
                _std_tbl = None

            # Capacity cap (settings: BACKTEST_CAPACITY_CAP, CAPACITY_K): shrink packages whose leg DV01 would exceed
            # k x the benchmark bond's daily DV01 and hand the freed weight to the uncapped names pro rata.
            _cap_note = ''
            if BACKTEST_CAPACITY_CAP and _cap_ctx and margin_ratio_per_notional > 0:
                try:
                    from ..data.turnover import capacity_scale
                    try:
                        _cap_budget = float(str(margin_budget_mm).replace(',', ''))
                    except (TypeError, ValueError):
                        _cap_budget = float('nan')
                    if not np.isfinite(_cap_budget) or _cap_budget <= 0:
                        _cap_budget = 2000.0
                    _cap_n = _cap_budget / margin_ratio_per_notional
                    _scale = {}
                    for _a, (_st, _iid, _tr, _du) in _cap_ctx.items():
                        if _a in weighted_equity and _tr:
                            _scale[_a] = capacity_scale(_st, _iid, _tr, alloc_weights[_a], _cap_n, _du,
                                                        CAPACITY_K, weighted_equity[_a].index)
                    _binding = {a: sc for a, sc in _scale.items() if (sc < 0.9999).any()}
                    if _binding:
                        _short = pd.Series(0.0, index=pd.DataFrame(weighted_equity).sort_index().index)
                        for a, sc in _binding.items():
                            _short = _short.add(alloc_weights[a] * (1.0 - sc), fill_value=0.0)
                        _unc_w = pd.Series(0.0, index=_short.index)
                        for a in weighted_equity:
                            sc = _scale.get(a)
                            _unc = (sc >= 0.9999) if sc is not None else pd.Series(True, index=weighted_equity[a].index)
                            _unc_w = _unc_w.add(alloc_weights[a] * _unc.astype(float), fill_value=0.0)
                        _boost = (1.0 + _short / _unc_w.replace(0, np.nan)).fillna(1.0)
                        for a in list(weighted_equity):
                            eq_w = weighted_equity[a]
                            d = eq_w.diff().fillna(eq_w.iloc[0])
                            sc = _scale.get(a, pd.Series(1.0, index=eq_w.index))
                            bo = _boost.reindex(eq_w.index).ffill().fillna(1.0)
                            d = d * sc.where(sc < 0.9999, bo)
                            weighted_equity[a] = d.cumsum()
                            if a in weighted_position and a in _scale:
                                weighted_position[a] = weighted_position[a] * _scale[a].reindex(weighted_position[a].index).fillna(1.0)
                        _cap_note = (f"Capacity cap {CAPACITY_K:.0%} of daily benchmark DV01 at {_cap_budget:,.0f}MM budget: "
                                     f"{len(_binding)} packages scaled down on some trades; freed weight moved to uncapped names.")
                except Exception as _cap_exc:
                    _cap_note = f"Capacity cap skipped ({_cap_exc})"

            df_equity = pd.DataFrame(weighted_equity).sort_index().ffill().fillna(0)
            portfolio_equity = df_equity.sum(axis=1)

            total_pnl = float(portfolio_equity.iloc[-1])
            n_days = len(portfolio_equity)
            port_daily = portfolio_equity.diff().fillna(0)
            avg_pnl = float(port_daily.mean())
            std_pnl = float(port_daily.std())
            sharpe = (avg_pnl / std_pnl * np.sqrt(252)) if std_pnl > 0 else 0.0
            running_max = np.maximum.accumulate(portfolio_equity.values)
            max_drawdown = float((running_max - portfolio_equity.values).max())
            win_days = (port_daily > 0).sum()
            win_rate = (win_days / n_days * 100) if n_days > 0 else 0.0

            # Percent-of-notional views of the bp figures. The equity curve is
            # already DV01-scaled (engine_monthly: price_pnl = Δspread ×
            # position × duration_mult), i.e. bp of *price* per unit notional,
            # so 100bp = 1% of notional -- no capital assumption needed.
            total_pnl_pct = total_pnl / 100.0
            max_drawdown_pct = max_drawdown / 100.0
            # Average annual return on assets: arithmetic (not compounded) --
            # the book runs unit notional per instrument rather than
            # reinvesting, so scaling the mean daily P&L is the honest
            # annualization here.
            roa_annual_pct = (avg_pnl * 252.0) / 100.0
            # Return on equity: ROA rescaled from gross notional to the
            # margin the book actually ties up (margin_ratio_per_notional,
            # from estimate_margin_mm -- a DV01 proxy, not a netted margin
            # calculation, see its docstring). None when the ratio couldn't
            # be computed for any asset in this book (e.g. an unknown
            # spread_type falls through _get_duration_mult's 1.0 default,
            # which is handled, but a fully empty book is not).
            roe_annual_pct = (
                roa_annual_pct / margin_ratio_per_notional
                if margin_ratio_per_notional > 0 else None
            )

            # --- P&L in MM at the Portfolio tab's netted-margin budget ---------
            # bp figures are bp of gross book notional (weights sum to 1), so
            # MM = bp / 1e4 x N where N is the gross notional that ties up the
            # budget (backtest 'Max Margin (MM)') in netted margin. With a
            # saved portfolio snapshot, N is its own sized book (sum |notional_mm|)
            # rescaled so its netted margin (sum margin_mm) equals the budget;
            # without one (Default books) N falls back to budget / DV01-proxy ratio.
            try:
                _budget = float(str(margin_budget_mm).replace(',', ''))
            except (TypeError, ValueError):
                _budget = float('nan')
            if not np.isfinite(_budget) or _budget <= 0:
                _budget = 1000.0
            _snap = {str(_i.get('ID')): _i for _i in optimized_data if _i.get('ID')}
            _snap_notional = sum(abs(float(pd.to_numeric(_snap[_a].get('notional_mm'), errors='coerce') or 0.0))
                                 for _a in valid_assets if _a in _snap and _a in weighted_equity)
            _snap_margin = sum(float(pd.to_numeric(_snap[_a].get('margin_mm'), errors='coerce') or 0.0)
                               for _a in valid_assets if _a in _snap and _a in weighted_equity)
            if not is_default and _snap_notional > 0 and _snap_margin > 0:
                _margin_scale = _budget / _snap_margin
                _gross_n_mm = _snap_notional * _margin_scale
                _mm_basis = 'saved portfolio snapshot (netted margin_mm), rescaled to budget'
            elif margin_ratio_per_notional > 0:
                _margin_scale = float('nan')
                _gross_n_mm = _budget / margin_ratio_per_notional
                _mm_basis = 'DV01-proxy margin ratio (no saved snapshot)'
            else:
                _margin_scale = float('nan')
                _gross_n_mm = float('nan')
                _mm_basis = 'unavailable'
            _bp_to_mm = _gross_n_mm / 1e4
            for _ts_row in trade_summaries:
                _ts_row['Wtd PnL (MM)'] = round(float(weighted_equity[_ts_row['Asset']].iloc[-1]) * _bp_to_mm, 2)

            # --- Chart: per-trade weighted equity + portfolio total ---
            fig = go.Figure()
            _sorted_assets = sorted(weighted_equity, key=lambda a: -alloc_weights[a])
            for _ci, _a in enumerate(_sorted_assets):
                _eq = weighted_equity[_a]
                _dir = item_lookup.get(_a, {}).get('direction', '')
                _color = _TRACE_COLORS[_ci % len(_TRACE_COLORS)]
                fig.add_trace(go.Scatter(
                    x=_eq.index, y=_eq.values * _bp_to_mm,
                    mode='lines',
                    name=f"{_a} ({alloc_weights[_a]*100:.0f}% {_dir})",
                    line=dict(color=_color, width=1),
                    opacity=0.65,
                ))
            fig.add_trace(go.Scatter(
                x=portfolio_equity.index, y=portfolio_equity.values * _bp_to_mm,
                mode='lines', name='Portfolio Total',
                line=dict(color=THEME['success'], width=2.5),
                fill='tozeroy', fillcolor='rgba(0,204,150,0.07)',
            ))
            fig.add_hline(y=0, line_dash='dot', line_color=THEME['text_sub'])
            fig.update_layout(
                title=f'Portfolio Cumulative PnL — {len(weighted_equity)} trades (signal-driven, weighted by allocation)',
                xaxis={'title': '', 'gridcolor': GRID, 'tickformat': '%b\n%Y'},
                yaxis={'title': f'PnL (MM) @ {_budget:,.0f}MM max margin', 'gridcolor': GRID},
                template=THEME['chart_template'], paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
                height=420, margin={'l': 60, 'r': 180, 't': 50, 'b': 40},
                legend=dict(orientation='v', yanchor='top', y=0.99, xanchor='left', x=1.01,
                            font=dict(size=9), bgcolor='rgba(0,0,0,0)', tracegroupgap=1),
            )
            chart = dcc.Graph(figure=fig, config={'displayModeBar': False})

            # Headline numbers as a KPI tile row (same values, sub-lines and colors as before).
            _pos_neg = lambda v: THEME['positive'] if v > 0 else THEME['negative']
            stats = kpi_row([
                {'label': "Sharpe Ratio", 'value': f"{sharpe:.2f}"},
                {'label': "Total Return", 'value': f"{total_pnl * _bp_to_mm:+,.1f} MM", 'color': _pos_neg(total_pnl),
                 'sub': f"{total_pnl_pct:+.2f}% of notional ({total_pnl:+.1f} bp) · "
                        f"{total_pnl * _bp_to_mm / _budget * 100:+.1f}% of max margin"},
                {'label': "Avg Annual Return (ROA)", 'value': f"{roa_annual_pct:+.2f}%", 'color': _pos_neg(roa_annual_pct),
                 'sub': f"{avg_pnl * 252.0 * _bp_to_mm:+,.1f} MM/yr ({avg_pnl * 252.0:+.1f} bp/yr)"},
                {'label': "Return on Margin (ROE)",
                 'value': f"{roe_annual_pct:+.1f}%" if roe_annual_pct is not None else "n/a",
                 'color': _pos_neg(roe_annual_pct) if roe_annual_pct is not None else THEME['text_sub'],
                 'sub': (f"margin ≈ {margin_ratio_per_notional * 100:.2f}% of notional (DV01 proxy)"
                         if margin_ratio_per_notional > 0 else "margin estimate unavailable")},
                {'label': "Max Drawdown", 'value': f"-{max_drawdown * _bp_to_mm:,.1f} MM", 'color': THEME['negative'],
                 'sub': f"-{max_drawdown * _bp_to_mm:,.1f} MM ({max_drawdown:.1f} bp)"},
                {'label': "Annual Vol", 'value': f"{std_pnl * np.sqrt(252) / 100.0:.2f}%"},
                {'label': "Win Rate (daily)", 'value': f"{win_rate:.1f}%"},
                {'label': "Trades loaded", 'value': f"{len(weighted_equity)}/{len(valid_assets)}"},
            ])

            from ..data.core_seed import alpha_sub_book
            _sub_book_of = {_a: alpha_sub_book(item_lookup.get(_a, {}).get('spread_type', ''), _a)
                            for _a in df_equity.columns}
            for _ts_row in trade_summaries:
                _ts_row['Sub-book'] = _sub_book_of.get(_ts_row['Asset'], '')
            try:
                _sb_table, _sb_chart, _sb_cum_mm = _sub_book_attribution(df_equity, _sub_book_of, alloc_weights, _bp_to_mm)
            except Exception as _sb_exc:
                print(f"[WARN] sub-book attribution failed: {_sb_exc}")
                _sb_table = _sb_chart = _sb_cum_mm = None

            contrib_table = dash_table.DataTable(
                columns=[{'name': c, 'id': c} for c in ['Asset', 'Sub-book', 'Direction', 'Input Dir', 'Style', 'Weight', '# Trades', 'Win Rate', 'Wtd PnL (MM)']],
                data=sorted(trade_summaries, key=lambda x: -x['Wtd PnL (MM)']),
                page_size=15,
                style_header={'backgroundColor': THEME['table_header'], 'color': THEME['text_main'], 'fontWeight': 'bold'},
                style_cell={'backgroundColor': THEME['bg_card'], 'color': THEME['text_main'], 'textAlign': 'left', 'fontSize': '12px', 'padding': '6px 10px'},
                style_data_conditional=[
                    {'if': {'filter_query': '{Wtd PnL (MM)} > 0', 'column_id': 'Wtd PnL (MM)'}, 'color': THEME['success']},
                    {'if': {'filter_query': '{Wtd PnL (MM)} < 0', 'column_id': 'Wtd PnL (MM)'}, 'color': THEME['danger']},
                    {'if': {'filter_query': '{Direction} = "BUY"',  'column_id': 'Direction'}, 'color': THEME['success']},
                    {'if': {'filter_query': '{Direction} = "SELL"', 'column_id': 'Direction'}, 'color': THEME['danger']},
                ],
            )

            results_content = html.Div([
                stats,
                *([_std_tbl, html.Div(f"Windows table: full-history re-run of {_std_n} of {len(weighted_equity)} names "
                                      "(those using the shared instrument backtest), same weights, no capacity cap.",
                                      style={'fontSize': '10px', 'color': THEME['text_sub'], 'marginTop': '-8px',
                                             'marginBottom': '10px'})] if _std_tbl is not None else []),
                chart_card('Portfolio Cumulative PnL', chart),
                *([html.H6("Sub-book Attribution", style={'color': THEME['text_main'], 'marginTop': '20px',
                                                          'marginBottom': '8px'}),
                   _sb_table, _sb_chart] if _sb_table is not None else []),
                html.H6("Per-Trade Breakdown", style={'color': THEME['text_main'], 'marginTop': '20px', 'marginBottom': '8px'}),
                contrib_table,
            ])
            status_msg = f"Backtest completed at {datetime.now().strftime('%H:%M:%S')} — {len(weighted_equity)}/{len(valid_assets)} trades over {n_days} days"

            # Serialize the run's result for the "Save Result" button (a
            # separate callback, not saved here automatically -- the run and
            # the persist-to-disk action are kept as distinct user steps).
            _instruments_snapshot = [
                {
                    'ID': _a,
                    'spread_type': item_lookup.get(_a, {}).get('spread_type', ''),
                    'direction': item_lookup.get(_a, {}).get('direction', 'N/A'),
                    'style': item_lookup.get(_a, {}).get('style', 'N/A'),
                    'sub_book': alpha_sub_book(item_lookup.get(_a, {}).get('spread_type', ''), _a),
                    'weight': alloc_weights[_a],
                }
                for _a in valid_assets if _a in alloc_weights
            ]
            _eq_m = df_equity.copy()
            _eq_m.insert(0, 'Total', portfolio_equity)
            _pos_m = pd.DataFrame(weighted_position).reindex(df_equity.index).fillna(0.0)
            _pos_m.insert(0, 'Total', _pos_m.sum(axis=1))
            monthly_export = {
                name: {'index': [d.strftime('%Y-%m-%d') for d in df_m.index],
                       'columns': list(df_m.columns),
                       'data': df_m.round(6).values.tolist()}
                for name, df_m in (('Position (weight)', _pos_m.resample('ME').last().dropna(how='all')),)
            }
            _eq_m_mm = _eq_m * _bp_to_mm
            _month_end_cum = _eq_m_mm.resample('ME').last().dropna(how='all')
            _month_end_chg = _month_end_cum.diff()
            _month_end_chg.iloc[0] = _month_end_cum.iloc[0]
            for _name, _df_m in (('Cumulative PnL (MM)', _month_end_cum),
                                 ('Monthly PnL (MM)', _month_end_chg)):
                monthly_export[_name] = {
                    'index': [d.strftime('%Y-%m-%d') for d in _df_m.index],
                    'columns': list(_df_m.columns),
                    'data': _df_m.round(4).values.tolist(),
                }
            if _sb_cum_mm is not None:
                _sb_m = _sb_cum_mm.resample('ME').last().dropna(how='all')
                monthly_export['Sub-book Cum PnL (MM)'] = {
                    'index': [d.strftime('%Y-%m-%d') for d in _sb_m.index],
                    'columns': list(_sb_m.columns),
                    'data': _sb_m.round(4).values.tolist(),
                }
            _alloc_rows = []
            for _a in valid_assets:
                if _a not in weighted_equity:
                    continue
                _it = item_lookup.get(_a, {})
                _bp_i = float(weighted_equity[_a].iloc[-1])
                _alloc_rows.append({
                    'ID': _a,
                    'spread_type': _it.get('spread_type', ''),
                    'sub_book': _sub_book_of.get(_a, ''),
                    'direction': _it.get('direction', 'N/A'),
                    'weight': alloc_weights[_a],
                    'notional_mm (scaled to budget)': (
                        float(pd.to_numeric(_snap.get(_a, {}).get('notional_mm'), errors='coerce')) * _margin_scale
                        if np.isfinite(_margin_scale) and _a in _snap else alloc_weights[_a] * _gross_n_mm),
                    'PnL (MM)': round(_bp_i * _bp_to_mm, 3),
                })
            _alloc_rows.append({'ID': 'TOTAL', 'weight': 1.0,
                                'PnL (MM)': round(total_pnl * _bp_to_mm, 3)})
            mm_summary = {
                'assumptions': [
                    ['Max margin (MM) - backtest setting', _budget],
                    ['Gross book notional N (MM)', _gross_n_mm],
                    ['Basis', _mm_basis],
                    ['Capacity cap', _cap_note or 'off'],
                    ['Snapshot margin scale factor', _margin_scale],
                    ['Formula', 'PnL_MM = bp / 10,000 x N'],
                    ['Lookback (trading days)', lookback_days],
                ],
                'instruments': _alloc_rows,
            }
            store_data = {
                'mm_summary': mm_summary,
                'portfolio_source': source,
                'equity_ts': portfolio_equity.to_json(orient='split', date_format='iso'),
                'sharpe': sharpe,
                'total_pnl_bp': total_pnl,
                'max_drawdown_bp': max_drawdown,
                'total_return_pct': total_pnl_pct,
                'max_drawdown_pct': max_drawdown_pct,
                'roa_annual_pct': roa_annual_pct,
                'roe_annual_pct': roe_annual_pct,
                'margin_ratio_per_notional': margin_ratio_per_notional,
                'instruments': _instruments_snapshot,
                'lookback_days': lookback_days,
                'gross_notional_mm': float(_gross_n_mm) if np.isfinite(_gross_n_mm) else None,
                'monthly_export': monthly_export,
            }

            return results_content, status_msg, store_data

        except Exception as e:
            import traceback
            traceback.print_exc()
            return html.Div(f"Error executing portfolio backtest: {str(e)}", style={'color': THEME['danger']}), "Error", None

    # -------------------------------------------------------------------------
    # BACKTEST: Save the last portfolio-backtest run's result to disk
    # -------------------------------------------------------------------------
    # Kept as a separate, explicit action rather than auto-saving every run:
    # the run button is cheap to click while iterating on settings, and only
    # a result the user has reviewed and wants to keep (e.g. for a later
    # beta+alpha combination) should overwrite the persisted file.
    @app.callback(
        Output('bt-save-portfolio-result-status', 'children'),
        Input('bt-save-portfolio-result-btn', 'n_clicks'),
        State('bt-portfolio-last-result-store', 'data'),
        prevent_initial_call=True,
    )
    def save_portfolio_backtest(n_clicks, store_data):
        if not n_clicks:
            return ""
        if not store_data or 'equity_ts' not in store_data:
            return "Run the portfolio backtest first — nothing to save."
        try:
            equity_ts = pd.read_json(io.StringIO(store_data['equity_ts']), orient='split', typ='series')
            equity_ts.index = pd.to_datetime(equity_ts.index)
            save_portfolio_backtest_result(
                portfolio_source=store_data.get('portfolio_source', ''),
                equity_ts=equity_ts,
                sharpe=store_data.get('sharpe', 0.0),
                total_pnl_bp=store_data.get('total_pnl_bp', 0.0),
                max_drawdown_bp=store_data.get('max_drawdown_bp', 0.0),
                instruments=store_data.get('instruments', []),
                lookback_days=store_data.get('lookback_days', 0),
                total_return_pct=store_data.get('total_return_pct', float('nan')),
                max_drawdown_pct=store_data.get('max_drawdown_pct', float('nan')),
                roa_annual_pct=store_data.get('roa_annual_pct', float('nan')),
                roe_annual_pct=store_data.get('roe_annual_pct'),
                margin_ratio_per_notional=store_data.get('margin_ratio_per_notional', float('nan')),
                gross_notional_mm=(store_data.get('gross_notional_mm')
                                   if store_data.get('gross_notional_mm') is not None else float('nan')),
            )
            return f"Saved {len(store_data.get('instruments', []))} instruments at {datetime.now().strftime('%H:%M:%S')}"
        except Exception as exc:
            return f"Save failed: {exc}"

    # -------------------------------------------------------------------------
    # BACKTEST: Download month-end cumulative P&L and positions as Excel
    # -------------------------------------------------------------------------
    @app.callback(
        Output('bt-portfolio-data-download', 'data'),
        Input('bt-download-portfolio-data-btn', 'n_clicks'),
        State('bt-portfolio-last-result-store', 'data'),
        prevent_initial_call=True,
    )
    def download_portfolio_backtest_data(n_clicks, store_data):
        export = (store_data or {}).get('monthly_export')
        if not n_clicks or not export:
            return no_update

        mm_summary = (store_data or {}).get('mm_summary')

        def _write(buf):
            with pd.ExcelWriter(buf, engine='openpyxl') as xw:
                if mm_summary:
                    pd.DataFrame(mm_summary['assumptions'], columns=['Item', 'Value']).to_excel(
                        xw, sheet_name='MM Assumptions', index=False)
                    pd.DataFrame(mm_summary['instruments']).to_excel(
                        xw, sheet_name='PnL by Instrument (MM)', index=False)
                for sheet, d in export.items():
                    df = pd.DataFrame(d['data'], index=pd.to_datetime(d['index']), columns=d['columns'])
                    df.index.name = 'Month End'
                    df.to_excel(xw, sheet_name=sheet)

        stamp = datetime.now().strftime('%Y%m%d_%H%M')
        return dcc.send_bytes(_write, f"alpha_portfolio_backtest_{stamp}.xlsx")
