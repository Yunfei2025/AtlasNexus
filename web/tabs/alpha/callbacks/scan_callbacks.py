# -*- coding: utf-8 -*-
"""Scan and candidate-list callbacks for the Alpha candidates subtab."""

from __future__ import annotations

import logging
from datetime import datetime
import json as _json

import numpy as np
import pandas as pd

from dash import dcc, html, callback_context, no_update
from dash.dependencies import Input, Output, State, ALL
from dash.exceptions import PreventUpdate

from ..data import THEME, ZSCORE_ENTRY_THRESHOLD, TREND_ROUTED_INSTRUMENTS, _get_input_dir, load_spread_data, load_core_seed, display_key, get_realtime_spread_bp, _get_ttm_display
from ..scoring import compute_scan_score
from .backtest_state import backtest_open_direction, short_allowed
from .core_positions import get_open_core_positions
from .held_positions import get_open_backtest_positions, get_sweep_status
from .helpers import (
    _ALPHA_CORR_COLORSCALE,
    _apply_seasonal_quality_gate,
    _get_upstream_regime,
    _load_alpha_book_positions,
    _load_seasonal_screener,
    _merge_curated_entries,
    _normalize_curated_entry,
    _style_to_regime,
)

logger = logging.getLogger(__name__)


_BT_EXTRA_COLS = ['bt_driven', 'held', 'new', 'status', 'entry_date', 'days_held', 'open_pnl',
                  'entry_z_bt', 'signal_now', 'entry_z_thd']


def _apply_backtest_driven_rows(df_all: pd.DataFrame, categories, core_keep) -> tuple[pd.DataFrame, dict]:
    """Replace the scanner's TenorSpread/SwapSpread rows with the backtest's own.

    Rows are raw snapshot rows (same units as the scanner's, so the later unit conversions
    apply unchanged) with the backtest's direction, z-score and composite in the scanner's
    BUY-positive frame. Core seed names are left to the Open Positions (Core) section.
    """
    from curves.refreshers.alpha import load_alpha_spreads_snapshot
    from .helpers import filter_core_sub_books
    from .held_positions import BACKTEST_DRIVEN_TYPES

    cats = [c for c in (categories or []) if c in {'Tenor-Spread', 'Swap-Spread'}]
    if not cats:
        return df_all, {}
    if isinstance(df_all, pd.DataFrame) and not df_all.empty and 'spread_type' in df_all.columns:
        df_all = df_all[~df_all['spread_type'].astype(str).isin(BACKTEST_DRIVEN_TYPES)].copy()
    try:
        core_ids = {('TenorSpread', str(x.get('ID', ''))) for x in load_core_seed()}
        rows, status = get_open_backtest_positions(
            load_alpha_spreads_snapshot(dir_input=_get_input_dir()), cats, skip=core_ids)
    except Exception:
        logger.exception("Backtest-driven candidate rows failed")
        return df_all, {}
    rows = [r for r in rows if r.get('spread_type') in BACKTEST_DRIVEN_TYPES]
    if not rows:
        return df_all, status
    bt = pd.DataFrame(rows)
    bt['bt_driven'] = True
    bt['style'] = 'MeanReversion'
    bt['Zscore'] = pd.to_numeric(bt['Zscore_bt'], errors='coerce')
    bt['composite_z'] = pd.to_numeric(bt['composite_bt'], errors='coerce')
    bt['entry_z_used'] = pd.to_numeric(bt['entry_z_thd'], errors='coerce')
    bt['abs_zscore'] = bt['Zscore'].abs()
    bt = bt.drop(columns=[c for c in ('Zscore_bt', 'composite_bt', 'enterable', 'instrument') if c in bt.columns])
    bt = filter_core_sub_books(bt, core_keep)
    out = pd.concat([df_all, bt], axis=0, ignore_index=True) if isinstance(df_all, pd.DataFrame) and not df_all.empty else bt
    out['bt_driven'] = out['bt_driven'].eq(True)
    return out, status


def register_scan_callbacks(app) -> None:
    # 'composite_z'/'entry_z_used': the carry-adjusted z-score and per-instrument
    # entry threshold that actually gate MeanReversion candidates and set their
    # direction (see alpha_candidates.build_alpha_candidates/_add_composite_score)
    # -- shown next to the raw 'Zscore' so the two can be compared directly,
    # since carry can shift composite_z's sign relative to the raw Zscore near
    # the threshold.
    _mr_display_cols = ['ID', 'spread_type', 'ttm_display', 'direction', 'regime', 'Zscore', 'composite_z', 'entry_z_used', 'spread', 'mean', 'vol', 'halflife', 'hedge_age_d', 'carry_roll', 'breakeven_3m', 'seasonal_edge_bps', 'seasonal_label', 'score', 'stop_loss', 'profit_target']
    _trend_display_cols = ['ID', 'spread_type', 'ttm_display', 'direction', 'regime', 'Zscore', 'spread', 'mean', 'vol', 'carry_roll', 'breakeven_3m', 'seasonal_edge_bps', 'seasonal_label', 'score', 'trend_state', 'stop_loss', 'profit_target']
    _carry_display_cols = ['ID', 'spread_type', 'ttm_display', 'direction', 'regime', 'Zscore', 'spread', 'mean', 'vol', 'carry_roll', 'carry_sigma', 'breakeven_3m', 'seasonal_edge_bps', 'seasonal_label', 'score', 'stop_loss', 'profit_target']
    _event_display_cols = ['ID', 'spread_type', 'ttm_display', 'direction', 'regime', 'Zscore', 'spread', 'mean', 'vol', 'carry_roll', 'breakeven_3m', 'seasonal_edge_bps', 'seasonal_label', 'score', 'event_age_days', 'stop_loss', 'profit_target']

    def _without_core(df: pd.DataFrame) -> pd.DataFrame:
        """Drop Core-book (TenorSpread seed) rows from scan candidates.

        The Core book follows the backtest with its saved per-instrument params
        (Open Positions (Core) card), not the scan's MR/Carry gates -- the two
        disagreed on 12 of 14 names, e.g. Carry says BUY where the backtest is
        SELL. Satellite and non-seed TenorSpread rows are unaffected.
        """
        if df is None or df.empty or 'ID' not in df.columns or 'spread_type' not in df.columns:
            return df
        try:
            seed = {str(x.get('ID', '')) for x in load_core_seed()}
        except Exception:
            return df
        is_core = df['spread_type'].astype(str).eq('TenorSpread') & df['ID'].astype(str).isin(seed)
        return df[~is_core].copy() if is_core.any() else df

    def _without_unshortable(df: pd.DataFrame) -> pd.DataFrame:
        """Drop SELL candidates on LGB/MTN/NCD spreads (credit bond leg can't be shorted)."""
        if df is None or df.empty or 'ID' not in df.columns or 'direction' not in df.columns:
            return df
        bad = (df['direction'].astype(str).str.strip().str.upper().eq('SELL')
               & ~df['ID'].astype(str).map(short_allowed))
        return df[~bad].copy() if bad.any() else df

    # Categories of the last Scan click, so a card removal re-renders the same universe.
    _last_scan = {'categories': None}

    def _render_candidates_from_df(df_input: pd.DataFrame, dismissed_core=None):
        df_input = _without_unshortable(_without_core(df_input))
        if df_input is None:
            return html.Div("No candidates found.", style={'color': THEME['text_sub'], 'fontSize': '12px', 'padding': '6px 8px', 'fontStyle': 'italic'}), [], {}

        _all_display_cols = list(dict.fromkeys(_mr_display_cols + _trend_display_cols + _carry_display_cols + _event_display_cols + ['style'] + _BT_EXTRA_COLS))
        df_display = df_input.copy()
        if 'ID' not in df_display.columns and df_display.index.name == 'ID':
            df_display = df_display.reset_index()
        if 'ID' in df_display.columns:
            df_display = df_display.drop_duplicates(subset=['ID'], keep='first')
        available_all = [c for c in _all_display_cols if c in df_display.columns]
        df_display = df_display[available_all].copy()

        # Panel routing uses the RAW style below (style_s, before any
        # collapsing) so Carry/Momentum/EventDriven land in their own
        # section. 'regime' is a separate, deliberately-coarser diagnostic
        # column (mean-reverting/momentum/uncertain) shown alongside style
        # for context -- see _style_to_regime in helpers.py for the same
        # collapse used elsewhere. Do NOT overwrite df_display['style']
        # itself with the collapsed label, or routing below breaks.
        style_s = (
            df_display['style'].astype(str).str.strip().str.lower()
            if 'style' in df_display.columns
            else pd.Series('', index=df_display.index, dtype=str)
        )

        candidate_data = df_display.to_dict('records')

        if 'carry_roll' in df_display.columns and 'direction' in df_display.columns:
            # Snapshot carry is BUY-oriented; flip sign for SELL in card
            # display so it reflects what the ACTUAL position earns (a SELL
            # on negative raw carry_roll earns positive carry from the short
            # side). TenorSpread's earlier financing/borrow-cost adjustment
            # (the _ts_mask block above) only adjusts MAGNITUDE by direction
            # (long vs short borrow cost) -- it does not flip the base sign,
            # so TenorSpread needs this same flip too. Corrected 2026-09-22
            # per user: previously excluded here on the (incorrect) assumption
            # that the financing adjustment already handled it.
            _sell_mask = df_display['direction'].astype(str).str.strip().str.upper().eq('SELL')
            df_display.loc[_sell_mask, 'carry_roll'] = (
                pd.to_numeric(df_display.loc[_sell_mask, 'carry_roll'], errors='coerce').multiply(-1)
            )

        for col in ['Zscore', 'composite_z', 'entry_z_used', 'spread', 'mean', 'vol', 'carry_roll', 'carry_sigma', 'halflife', 'score', 'stop_loss', 'profit_target', 'trend_state', 'regime_confidence', 'efficiency_ratio', 'hurst', 'ttm_display', 'breakeven_3m', 'seasonal_edge_bps', 'event_age_days']:
            if col in df_display.columns:
                df_display[col] = pd.to_numeric(df_display[col], errors='coerce').round(1)

        _mr_avail = [c for c in _mr_display_cols if c in df_display.columns]
        _trend_avail = [c for c in _trend_display_cols if c in df_display.columns]
        _carry_avail = [c for c in _carry_display_cols if c in df_display.columns]
        _event_avail = [c for c in _event_display_cols if c in df_display.columns]

        regime_s = (
            df_display['regime'].astype(str).str.strip().str.lower().replace('nan', 'unknown')
            if 'regime' in df_display.columns
            else pd.Series('unknown', index=df_display.index, dtype=str)
        )

        # Candidate ``style`` selects the strategy card: Mean-Reversion,
        # Momentum, Carry, and Event-Driven are each routed to their own
        # section. The statistical ``regime`` column (above) remains a
        # separate diagnostic and must not move a row between sections.
        style_mr = style_s.isin({'meanreversion', 'mean-reverting', 'mean_reverting', 'mr'})
        # 'momentum' is what build_alpha_candidates actually assigns -- it's
        # carved out of the Carry-eligible pool by trend_state, not a
        # separate 'Trend'/'TrendFollowing' style (no code path ever
        # produces those). Keep 'trend'/'trendfollowing' in the isin for
        # forward-compat in case that ever changes upstream.
        style_momentum = style_s.isin({'momentum', 'trend', 'trendfollowing'})
        style_carry = style_s.eq('carry')
        style_event = style_s.eq('eventdriven')
        is_bt = (df_display['bt_driven'].eq(True) if 'bt_driven' in df_display.columns
                 else pd.Series(False, index=df_display.index))
        style_mr = style_mr & ~is_bt
        style_momentum = style_momentum & ~is_bt
        style_carry = style_carry & ~is_bt
        style_event = style_event & ~is_bt
        uncertain_unmapped = ~style_mr & ~style_momentum & ~style_carry & ~style_event & ~is_bt
        df_bt = df_display[is_bt].copy()
        if not df_bt.empty:
            df_bt['_new'] = df_bt.get('new', False).eq(True)
            df_bt = df_bt.sort_values(['_new', 'spread_type', 'days_held'], ascending=[False, True, True]).drop(columns='_new')

        df_mr = df_display[style_mr][_mr_avail].copy()
        df_trend = df_display[style_momentum][_trend_avail].copy()
        df_carry = df_display[style_carry][_carry_avail].copy()
        df_event = df_display[style_event][_event_avail].copy()
        df_uncertain = df_display[uncertain_unmapped][_mr_avail].copy()

        regime_counts = regime_s.value_counts(dropna=False)
        regime_summary = ', '.join([f"{k}: {int(v)}" for k, v in regime_counts.items()])
        style_summary_div = html.Div(f"Regime: {regime_summary}", style={'color': THEME['text_sub'], 'fontSize': '11px', 'marginBottom': '8px'})

        def _signal_cards(df_rows, max_z=4.0, show_trend_tag=False):
            cards = []
            for row in df_rows:
                inst = str(row.get('ID', '') or '')
                stype = str(row.get('spread_type', '') or '')
                label = display_key(stype, inst)
                realtime_spread_bp = get_realtime_spread_bp(stype, inst)
                direction = str(row.get('direction', '') or '').upper()
                z_raw = row.get('Zscore', None)
                try:
                    z = float(z_raw)
                except (TypeError, ValueError):
                    z = 0.0

                if direction == 'BUY':
                    pill = html.Span('BUY', style={
                        'backgroundColor': THEME['success'], 'color': '#000',
                        'fontWeight': 'bold', 'fontSize': '10px', 'padding': '2px 8px',
                        'borderRadius': '3px', 'minWidth': '36px', 'textAlign': 'center',
                        'display': 'inline-block',
                    })
                elif direction == 'SELL':
                    pill = html.Span('SELL', style={
                        'backgroundColor': THEME['danger'], 'color': '#fff',
                        'fontWeight': 'bold', 'fontSize': '10px', 'padding': '2px 8px',
                        'borderRadius': '3px', 'minWidth': '36px', 'textAlign': 'center',
                        'display': 'inline-block',
                    })
                else:
                    pill = html.Span('—', style={'color': THEME['text_sub'], 'fontSize': '10px', 'minWidth': '36px', 'display': 'inline-block'})

                z_clamped = max(-max_z, min(max_z, z))
                bar_pct = abs(z_clamped) / max_z * 50.0
                bar_color = THEME['danger'] if z < 0 else THEME['success']
                if z < 0:
                    bar_style = {
                        'position': 'absolute', 'right': '50%',
                        'width': f'{bar_pct:.1f}%', 'height': '100%',
                        'backgroundColor': bar_color, 'opacity': '0.7',
                        'borderRadius': '2px 0 0 2px',
                    }
                else:
                    bar_style = {
                        'position': 'absolute', 'left': '50%',
                        'width': f'{bar_pct:.1f}%', 'height': '100%',
                        'backgroundColor': bar_color, 'opacity': '0.7',
                        'borderRadius': '0 2px 2px 0',
                    }

                score_raw = row.get('score', None)
                try:
                    score_val = float(score_raw)
                except (TypeError, ValueError):
                    score_val = None
                if show_trend_tag:
                    # Momentum rows: Zscore here IS the pullback z-score
                    # (trend_momentum against the established trend),
                    # overwritten from the level Zscore by
                    # _add_momentum_ma_zscore -- THIS is what the
                    # MOMENTUM_CARRY_MIN_SCORE entry gate checks
                    # (|Zscore| >= threshold), not the separate 'score'
                    # (expected-edge/risk) column, which is display/ranking
                    # only for Momentum rows. See the card legend above.
                    z_title = (
                        f"Momentum pullback z-score (the entry gate): {z:+.2f}σ."
                        + (f" Edge/risk score (display only): {score_val:+.2f}." if score_val is not None else "")
                    )
                else:
                    z_title = f"Zscore: {z:+.2f}σ"
                z_bar = html.Div(title=z_title, style={'position': 'relative', 'height': '6px',
                                        'backgroundColor': THEME['bg_main'],
                                        'borderRadius': '3px', 'overflow': 'hidden',
                                        'width': '72px', 'display': 'inline-block',
                                        'verticalAlign': 'middle', 'marginLeft': '6px',
                                        'cursor': 'help'},
                                 children=[html.Div(style=bar_style)])
                z_label = html.Span(f'{z:+.1f}σ', title=z_title, style={
                    'fontSize': '10px', 'color': bar_color,
                    'fontWeight': 'bold', 'marginLeft': '4px', 'verticalAlign': 'middle',
                    'cursor': 'help',
                })

                seas_label = str(row.get('seasonal_label', '') or '').strip().lower()
                seas_tag = None
                if seas_label == 'strong':
                    seas_tag = html.Span('S↑↑', title='Strong seasonal tailwind (consistency ≥75%)', style={
                        'backgroundColor': '#0d5c0d', 'color': '#7fff7f',
                        'fontSize': '9px', 'fontWeight': 'bold', 'padding': '1px 4px',
                        'borderRadius': '3px', 'marginLeft': '5px',
                        'verticalAlign': 'middle', 'cursor': 'default',
                    })
                elif seas_label == 'weak':
                    seas_tag = html.Span('S↑', title='Weak seasonal tailwind (consistency ≥60%)', style={
                        'backgroundColor': '#2a4a2a', 'color': '#a0d0a0',
                        'fontSize': '9px', 'fontWeight': 'bold', 'padding': '1px 4px',
                        'borderRadius': '3px', 'marginLeft': '5px',
                        'verticalAlign': 'middle', 'cursor': 'default',
                    })
                elif seas_label == 'against':
                    seas_tag = html.Span('S↓', title='Seasonal headwind (consistency ≥60% in opposite direction)', style={
                        'backgroundColor': '#4a1a1a', 'color': '#d09090',
                        'fontSize': '9px', 'fontWeight': 'bold', 'padding': '1px 4px',
                        'borderRadius': '3px', 'marginLeft': '5px',
                        'verticalAlign': 'middle', 'cursor': 'default',
                    })

                trend_tag = None
                if show_trend_tag and (stype, inst) in TREND_ROUTED_INSTRUMENTS:
                    trend_tag = html.Span('TREND', title=(
                        'Backtested with the trend engine (momentum z-score entry, '
                        'vol-normalized trailing stop), not mean-reversion. MR '
                        'structurally cannot trade this spread (near-zero trade '
                        'count / losing); trend is consistently profitable '
                        'full-history and recent -- confirmed by backtest, not '
                        'the regime router (disabled book-wide).'
                    ), style={
                        'backgroundColor': '#FF9800', 'color': '#000',
                        'fontSize': '9px', 'fontWeight': 'bold', 'padding': '1px 5px',
                        'borderRadius': '3px', 'marginLeft': '5px',
                        'verticalAlign': 'middle', 'cursor': 'help',
                    })

                carry_tag = None
                carry_raw = row.get('carry_roll', None)
                try:
                    carry_bp = float(carry_raw)
                except (TypeError, ValueError):
                    carry_bp = np.nan
                if pd.notna(carry_bp):
                    carry_color = THEME['success'] if carry_bp >= 0 else THEME['danger']
                    carry_tag = html.Span(
                        f'{carry_bp:+.1f}bp',
                        title='Carry (bp, 3m)',
                        style={
                            'fontSize': '9px',
                            'fontWeight': '700',
                            'color': carry_color,
                            'marginLeft': '6px',
                            'verticalAlign': 'middle',
                            'padding': '1px 5px',
                            'borderRadius': '3px',
                            'border': f'1px solid {carry_color}55',
                            'backgroundColor': f'{carry_color}1A',
                        },
                    )
                else:
                    carry_tag = html.Span(
                        'Carry n/a',
                        title='Carry (bp, 3m) unavailable for this row',
                        style={
                            'fontSize': '9px',
                            'fontWeight': '700',
                            'color': THEME['text_sub'],
                            'marginLeft': '6px',
                            'verticalAlign': 'middle',
                            'padding': '1px 5px',
                            'borderRadius': '3px',
                            'border': f'1px solid {THEME["text_sub"]}55',
                            'backgroundColor': f'{THEME["text_sub"]}12',
                        },
                    )

                spread_tag = None
                if realtime_spread_bp is not None and np.isfinite(realtime_spread_bp):
                    spread_color = THEME['accent']
                    spread_tag = html.Span(
                        f'{realtime_spread_bp:.1f}bp',
                        title='Realtime yield spread from current bid/ofr mid quotes',
                        style={
                            'fontSize': '10px',
                            'fontWeight': '700',
                            'color': spread_color,
                            'marginLeft': '7px',
                            'verticalAlign': 'middle',
                            'padding': '1px 5px',
                            'borderRadius': '3px',
                            'border': f'1px solid {spread_color}55',
                            'backgroundColor': f'{spread_color}1A',
                        },
                    )

                right_cluster = [z_bar, z_label, carry_tag]
                if row.get('new') is True:
                    right_cluster.append(html.Span(
                        'NEW', title='The backtest signals an entry on the latest close (fills T+1).',
                        style={'backgroundColor': THEME['success'], 'color': '#000', 'fontSize': '9px',
                               'fontWeight': 'bold', 'padding': '1px 5px', 'borderRadius': '3px',
                               'marginLeft': '6px', 'verticalAlign': 'middle', 'cursor': 'help'}))
                elif row.get('past_target') is True:
                    right_cluster.append(html.Span(
                        'PAST TARGET',
                        title=(f"The backtest holds this trade (day {row.get('days_held', '?')}) and its signal has already "
                               f"crossed the target, but exits are only allowed after {row.get('min_hold_days', '?')} days. "
                               f"The z-score shown is today's (opposite side of the mean), not the entry's - "
                               f"not a new entry; it exits when the minimum hold is met."),
                        style={'backgroundColor': THEME['warning'], 'color': '#000', 'fontSize': '9px',
                               'fontWeight': 'bold', 'padding': '1px 5px', 'borderRadius': '3px',
                               'marginLeft': '6px', 'verticalAlign': 'middle', 'cursor': 'help'}))
                elif row.get('held') is True:
                    _pnl = row.get('open_pnl')
                    try:
                        _pnl_txt = f" · {float(_pnl):+.1f}bp"
                    except (TypeError, ValueError):
                        _pnl_txt = ''
                    right_cluster.append(html.Span(
                        f"HELD {row.get('days_held', '?')}d{_pnl_txt}",
                        title=(f"Backtest has been in this trade since {row.get('entry_date', '?')} "
                               f"(entry signal {float(row.get('entry_z_bt') or 0):+.2f}); open P&L in bp. "
                               f"Signal now {float(row.get('signal_now') or 0):+.2f}, still beyond half the "
                               f"{float(row.get('entry_z_thd') or 0):g} entry, so a late entry is still allowed."),
                        style={'backgroundColor': THEME['accent'], 'color': '#000', 'fontSize': '9px',
                               'fontWeight': 'bold', 'padding': '1px 5px', 'borderRadius': '3px',
                               'marginLeft': '6px', 'verticalAlign': 'middle', 'cursor': 'help'}))
                if seas_tag is not None:
                    right_cluster.append(seas_tag)
                if trend_tag is not None:
                    right_cluster.append(trend_tag)

                remove_btn = html.Button(
                    '×',
                    id={'type': 'alpha-candidate-remove', 'stype': stype, 'inst': inst},
                    n_clicks=0,
                    title='Remove candidate',
                    style={
                        'background': 'none',
                        'border': f"1px solid {THEME['danger']}",
                        'color': THEME['danger'],
                        'borderRadius': '3px',
                        'cursor': 'pointer',
                        'padding': '0px 5px',
                        'fontSize': '11px',
                        'lineHeight': '1.3',
                        'marginLeft': '8px',
                        'flexShrink': '0',
                    },
                )

                card = html.Div([
                    html.Div([
                        html.Div([
                            pill,
                            html.Span(label, style={
                                'color': THEME['text_main'], 'fontSize': '12px',
                                'fontWeight': '500', 'marginLeft': '10px',
                            }),
                            spread_tag,
                        ], style={
                            'display': 'flex', 'alignItems': 'center',
                            'flex': '1', 'minWidth': '0', 'overflow': 'hidden',
                        }),
                        remove_btn,
                    ], style={
                        'display': 'flex', 'alignItems': 'center',
                        'justifyContent': 'space-between',
                    }),
                    html.Div(right_cluster, style={
                        'display': 'flex', 'alignItems': 'center',
                        'flexShrink': '0', 'marginLeft': '8px',
                        'marginTop': '4px',
                    }),
                ], style={
                    'display': 'flex', 'flexDirection': 'column',
                    'padding': '5px 10px', 'borderRadius': '4px',
                    'backgroundColor': THEME['bg_card'],
                    'borderLeft': f'3px solid {THEME["success"] if direction == "BUY" else (THEME["danger"] if direction == "SELL" else THEME["table_header"])}',
                    'marginBottom': '4px',
                })
                cards.append(card)
            return cards

        def _three_col_grid(cards):
            return html.Div(cards, style={
                'display': 'grid',
                'gridTemplateColumns': 'repeat(3, 1fr)',
                'gap': '4px',
            })

        _empty_style = {'color': THEME['text_sub'], 'fontSize': '12px', 'padding': '6px 8px', 'fontStyle': 'italic'}

        def _section_header(label, count, accent):
            return html.Div([
                html.Span('▌', style={'color': accent, 'fontSize': '14px', 'marginRight': '6px', 'verticalAlign': 'middle'}),
                html.Span(label, style={'color': THEME['text_main'], 'fontSize': '12px', 'fontWeight': '700', 'verticalAlign': 'middle'}),
                html.Span(f'  {count} signals', style={'color': THEME['text_sub'], 'fontSize': '11px', 'marginLeft': '6px', 'verticalAlign': 'middle'}),
            ], style={'marginBottom': '8px', 'marginTop': '0', 'paddingBottom': '5px',
                      'borderBottom': f'1px solid {accent}33'})

        bt_rows = df_bt.to_dict('records') if not df_bt.empty else []   # uncapped: every backtest signal
        mr_rows = df_mr.head(20).to_dict('records') if not df_mr.empty else []
        trend_rows = df_trend.head(20).to_dict('records') if not df_trend.empty else []
        carry_rows = df_carry.head(20).to_dict('records') if not df_carry.empty else []
        event_rows = df_event.head(20).to_dict('records') if not df_event.empty else []

        bt_cards = _signal_cards(bt_rows)
        mr_cards = _signal_cards(mr_rows)
        # TREND_ROUTED_INSTRUMENTS badge only makes sense in the Momentum
        # section -- it documents "this spread is backtested with the trend
        # engine, not MR", which reads as a contradiction on a card sitting
        # in Carry/Event-Driven/MR (e.g. CGB-10s30s can land in Carry on a
        # non-stationary day while still being trend-whitelisted).
        trend_cards = _signal_cards(trend_rows, show_trend_tag=True)
        carry_cards = _signal_cards(carry_rows)
        event_cards = _signal_cards(event_rows)

        # Uncertain (unmapped style) rows are intentionally not rendered --
        # df_uncertain is still computed above for the regime-summary line
        # and as a diagnostic, but per user 2026-09-21 we do not want to
        # show a candidate whose style didn't map to one of the four known
        # buckets; check df_uncertain directly (e.g. via a debugger or the
        # regime summary text) if that count is ever unexpectedly large.

        # Open Positions (Core): TenorSpread instruments the book actually
        # holds today, shown regardless of whether they clear today's fresh-
        # entry z-score gate -- the scan above only ever finds NEW entries, so
        # a held core position with a since-mean-reverted z-score silently
        # never appeared here before, even though it's live risk. Per user
        # 2026-09-25: these should be visible in Candidates & Correlation
        # Check, not just an invisible locked backdrop in the correlation
        # matrix on the right (see correlation_callbacks.py's core_seed_note).
        # Reconciled against the Backtest tab's engine so the card never shows
        # a saved position the backtest is flat on (and takes the backtest's
        # direction); a backtest that cannot run leaves the saved row as-is.
        open_core_rows, n_core_flat = get_open_core_positions()
        # Core names the user removed with × stay hidden for the session.
        _dismissed = {(str(d.get('spread_type', '')), str(d.get('instrument', ''))) for d in (dismissed_core or [])}
        open_core_rows = [r for r in open_core_rows
                          if ('TenorSpread', str(r.get('ID') or r.get('instrument') or '')) not in _dismissed]
        open_core_cards = _signal_cards(open_core_rows) if open_core_rows else []

        # Open Positions (Backtest): every OTHER tradable name the backtest is in today.
        # The scan above only finds new entries, so a trade entered a few days ago
        # whose signal has since faded (NCDRepo7d-1y: in at z=-2.5 on 12-14, -0.85 now)
        # vanished from Candidates while still live in the backtest. The sweep runs in
        # a background thread (~90s cold, cached per data date); click Scan again to refresh.
        held_rows, held_status = [], {}
        try:
            from curves.refreshers.alpha import load_alpha_spreads_snapshot
            _core_ids = {('TenorSpread', str(x.get('ID', ''))) for x in load_core_seed()}
            held_rows, held_status = get_open_backtest_positions(
                load_alpha_spreads_snapshot(dir_input=_get_input_dir()), _last_scan['categories'], skip=_core_ids)
        except Exception:
            logger.exception("Open backtest positions failed")
        _last_scan['pending'] = held_status.get('pending', 0)
        _shown_now = {(str(r.get('spread_type', '') or ''), str(r.get('ID', '') or ''))
                      for rows in (bt_rows, mr_rows, trend_rows, carry_rows, event_rows) for r in rows}
        held_rows = [r for r in held_rows
                     if r['spread_type'] not in ('TenorSpread', 'SwapSpread')   # own section above
                     and (r['spread_type'], r['ID']) not in _shown_now
                     and (r['spread_type'], r['ID']) not in _dismissed]
        held_rows.sort(key=lambda r: (str(r.get('spread_type')), -float(r.get('days_held') or 0)))
        held_cards = _signal_cards(held_rows) if held_rows else []

        sections = []
        if held_status.get('pending'):
            sections.append(html.Div(
                f"Checking backtests in the background ({held_status['pending']} instrument(s) left) -- "
                "this list is not complete yet and fills in by itself.",
                style={'color': THEME['warning'], 'fontSize': '10px', 'fontStyle': 'italic', 'marginBottom': '8px'}))
        if open_core_cards:
            sections.append(html.Div([
                _section_header('Open Positions (Core)', len(open_core_rows), THEME['accent']),
                html.P(
                    "Core book names the backtest holds today (incl. names not in the saved positions file) -- not a fresh scan signal, may not clear today's entry gate.",
                    style={'color': THEME['text_sub'], 'fontSize': '9px', 'fontStyle': 'italic', 'marginTop': '-4px', 'marginBottom': '8px'},
                ),
                _three_col_grid(open_core_cards),
            ], style={'marginBottom': '18px'}))
        elif n_core_flat:
            sections.append(html.Div(
                f"Open Positions (Core): all {n_core_flat} Core name(s) are FLAT in the backtest -- none shown.",
                style={'color': THEME['text_sub'], 'fontSize': '10px', 'fontStyle': 'italic',
                       'marginBottom': '14px'},
            ))

        if bt_cards:
            sections.append(html.Div([
                _section_header('Tenor / Swap Spread (Backtest)', len(bt_rows), THEME['success']),
                html.P(
                    "Taken from the Backtest tab's engine with each name's saved params: NEW = entry signalled on the "
                    "latest close (fills T+1); HELD = the backtest is in the trade and the signal is still beyond half the "
                    "entry threshold, so a late entry is still allowed.",
                    style={'color': THEME['text_sub'], 'fontSize': '9px', 'fontStyle': 'italic', 'marginTop': '-4px', 'marginBottom': '8px'},
                ),
                _three_col_grid(bt_cards),
            ], style={'marginBottom': '18px'}))

        if held_cards:
            sections.append(html.Div([
                _section_header('Open Positions (Backtest)', len(held_rows), THEME['accent']),
                html.P(
                    f"Non-Core names the backtest entered on an earlier day whose signal is still beyond half the entry "
                    f"threshold (do-not-cross rule), so a late entry is still allowed. {held_status.get('held_total', 0) - len(held_rows)} "
                    "more held names are past that line and omitted. HELD tag = days held and open P&L.",
                    style={'color': THEME['text_sub'], 'fontSize': '9px', 'fontStyle': 'italic', 'marginTop': '-4px', 'marginBottom': '8px'},
                ),
                _three_col_grid(held_cards),
            ], style={'marginBottom': '18px'}))

        if mr_cards:
            sections.append(html.Div([
                _section_header('Mean-Reversion', len(mr_rows), THEME['success']),
                _three_col_grid(mr_cards),
            ], style={'marginBottom': '18px'}))

        if trend_cards:
            sections.append(html.Div([
                _section_header('Momentum', len(trend_rows), '#FF9800'),
                _three_col_grid(trend_cards),
            ], style={'marginBottom': '18px'}))

        if carry_cards:
            sections.append(html.Div([
                _section_header('Carry', len(carry_rows), '#B388FF'),
                _three_col_grid(carry_cards),
            ], style={'marginBottom': '18px'}))

        if event_cards:
            sections.append(html.Div([
                _section_header('Event-Driven', len(event_rows), '#29B6F6'),
                _three_col_grid(event_cards),
            ]))

        if not sections:
            sections = [html.Div("No candidates found.", style=_empty_style)]

        metric_legend = html.Div([
            html.Span("Card metrics: ", style={'fontWeight': '600'}),
            html.Span("bar/σ = Zscore ", style={'color': THEME['text_sub']}),
            html.Span("(for Momentum rows this is the pullback z-score against the "
                      "established trend, and IS the entry gate: |Zscore| ≥ the Momentum "
                      "Zscore filter threshold; the separate 'score' shown on hover is "
                      "expected-edge/risk, display-only for Momentum rows); ",
                      style={'color': THEME['text_sub']}),
            html.Span("green/red pill", style={'color': THEME['success']}),
            html.Span(" = Carry (bp, 3m); ", style={'color': THEME['text_sub']}),
            html.Span("amber pill", style={'color': THEME['accent']}),
            html.Span(" = realtime spread (bp, live bid/ofr mid).", style={'color': THEME['text_sub']}),
        ], style={'color': THEME['text_sub'], 'fontSize': '10px', 'marginBottom': '6px'})

        table_out = html.Div([
            style_summary_div,
            metric_legend,
            html.Div(sections, style={'maxHeight': '500px', 'overflowY': 'auto', 'paddingRight': '4px'}),
        ])

        regime_store: dict = {}
        if 'regime' in df_input.columns and 'ID' in df_input.columns and 'spread_type' in df_input.columns:
            for _, _r in df_input.iterrows():
                _key = f"{_r.get('spread_type', '')}|{_r.get('ID', '')}"
                _reg = str(_r.get('regime', '')).strip().lower()
                _conf = _r.get('regime_confidence', np.nan)
                try:
                    _conf_f = float(_conf)
                except Exception:
                    _conf_f = float('nan')
                regime_store[_key] = {'regime': _reg, 'score': _conf_f}

        # The store feeds Check Correlation / Portfolio, so it must hold only the
        # candidates the cards above actually show (top 20 per section; unmapped-
        # style rows are not rendered). Otherwise the correlation matrix on the
        # right picks instruments the left panel never displays.
        _shown = {(str(r.get('spread_type', '') or ''), str(r.get('ID', '') or ''))
                  for rows in (bt_rows, mr_rows, trend_rows, carry_rows, event_rows) for r in rows}
        candidate_data = [r for r in candidate_data
                          if (str(r.get('spread_type', '') or ''), str(r.get('ID', '') or '')) in _shown]

        return table_out, candidate_data, regime_store

    def _progress_text() -> str:
        s = get_sweep_status()
        count = f" {s['done']} of {s['total']}" if s.get('running') and s.get('total') else ""
        return f"Checking backtests...{count} (the list fills in automatically)"

    def _no_rows(message: str, status: str, dismissed_core):
        """Scan result with no candidate rows. While backtests are still running the message is
        not final, so only the progress note is shown."""
        table_out, _, _ = _render_candidates_from_df(pd.DataFrame(), dismissed_core)
        pending = bool(_last_scan.get('pending'))
        if not pending:
            table_out = html.Div([html.Div(message, style={'color': THEME['warning']}), table_out])
        return table_out, (_progress_text() if pending else status), [], {}, not pending

    @app.callback(
        [Output('alpha-candidates-table-container', 'children'),
         Output('alpha-scan-status', 'children'),
         Output('alpha-selected-candidates', 'data'),
         Output('alpha-regime-store', 'data'),
         Output('alpha-scan-poll', 'disabled')],
        [Input('alpha-scan-btn', 'n_clicks'),
         Input('alpha-scan-ready', 'data')],
        [State('alpha-spread-categories-core', 'value'),
         State('alpha-spread-categories-satellite', 'value'),
         State('alpha-zscore-threshold', 'value'),
         State('alpha-direction-filter', 'value'),
         State('seasonal-prefilter-toggle', 'value'),
         State('seasonal-prefilter-min-consistency', 'value'),
         State('seasonal-prefilter-p-thresh', 'value'),
         State('alpha-trend-score-min', 'value'),
         State('alpha-carry-min-bp', 'value'),
         State('alpha-dismissed-core-store', 'data')],
        prevent_initial_call=True,
    )
    def scan_candidates(n_clicks, _ready, core_categories, satellite_categories, zscore_thd, direction, seasonal_prefilter, seasonal_min_consistency, seasonal_p_thresh, trend_score_min, carry_min_bp, dismissed_core):
        from .helpers import filter_core_sub_books, resolve_scan_categories
        categories, core_keep = resolve_scan_categories(core_categories, satellite_categories)
        _last_scan['categories'] = list(categories) if categories else None
        if not n_clicks or not categories:
            return html.Div("Select spread categories and click Scan.", style={'color': THEME['text_sub']}), "", [], {}, True

        use_seasonal_gate = bool(seasonal_prefilter and 'on' in (seasonal_prefilter or []))
        min_consistency = float(seasonal_min_consistency or 75) / 100.0
        seas_p_thresh = float(seasonal_p_thresh or 0.10)

        try:
            z_thd = float(zscore_thd) if zscore_thd is not None else float(ZSCORE_ENTRY_THRESHOLD)
        except Exception:
            z_thd = float(ZSCORE_ENTRY_THRESHOLD)

        try:
            from curves.refreshers.alpha import load_alpha_candidates

            obj = load_alpha_candidates(
                dir_input=_get_input_dir(),
                refresh=True,
                allowed_categories=categories,
                zscore_threshold=z_thd,
                max_per_style=20,
                lookback_days=252,
                max_abs_corr=0.6,
                top_n_low_corr=10,
            )
            df_all = filter_core_sub_books(obj.get('candidates'), core_keep)
            df_low = filter_core_sub_books(obj.get('selected_lowcorr'), core_keep)
            if isinstance(df_all, pd.DataFrame) and not df_all.empty:
                pass
            else:
                df_all = pd.DataFrame()
            if not isinstance(df_low, pd.DataFrame):
                df_low = pd.DataFrame()
        except Exception as exc:
            logger.exception("Alpha candidate scan failed")
            scanned_time = datetime.now().strftime('%H:%M:%S')
            return (
                html.Div(f"Scan failed: {exc}", style={'color': THEME['warning']}),
                f"Scan error at {scanned_time}", [], {}, True,
            )

        scanned_time = datetime.now().strftime('%H:%M:%S')

        # Tenor-Spread / Swap-Spread: rows come from the backtest itself (option B, user
        # 2026-12-18). The scanner's own composite z for these types disagreed with the
        # engine's, so its rows are replaced by the names the backtest is entering today
        # (ENTRY PENDING, tagged NEW) or holds and could still enter (signal beyond half the
        # entry threshold) -- same engine, params and T+1 rule as the Backtest tab.
        df_all, _bt_status = _apply_backtest_driven_rows(df_all, categories, core_keep)
        _last_scan['bt_status'] = _bt_status
        _last_scan['pending'] = _bt_status.get('pending', 0)

        if df_all.empty:
            return _no_rows("No candidates found (MR rows require composite z ≥ entry_z).",
                            f"Scanned at {scanned_time}", dismissed_core)

        if direction in {'buy', 'sell'}:
            target_dir = direction.upper()
            if 'direction' in df_all.columns:
                dir_s = df_all['direction'].astype(str).str.strip().str.upper()
                df_all = df_all[dir_s.eq(target_dir)].copy()
            elif 'Zscore' in df_all.columns and 'style' in df_all.columns:
                z_s = pd.to_numeric(df_all['Zscore'], errors='coerce')
                style_s = df_all['style'].astype(str).str.strip().str.lower()
                is_mr_row = style_s.eq('meanreversion')
                if direction == 'buy':
                    df_all = df_all[(is_mr_row & z_s.ge(z_thd)) | ((~is_mr_row) & z_s.ge(0))].copy()
                else:
                    df_all = df_all[(is_mr_row & z_s.le(-z_thd)) | ((~is_mr_row) & z_s.lt(0))].copy()

        if df_all.empty:
            return _no_rows("Candidates exist, but none match direction filter.",
                            f"Scanned at {scanned_time}", dismissed_core)

        if 'direction' not in df_all.columns and 'Zscore' in df_all.columns:
            df_all = df_all.copy()
            z_s = pd.to_numeric(df_all['Zscore'], errors='coerce')
            style_s = (
                df_all['style'].astype(str).str.strip().str.lower()
                if 'style' in df_all.columns
                else pd.Series('', index=df_all.index, dtype=str)
            )
            is_mr_row = style_s.eq('meanreversion')
            inferred_dir = pd.Series('', index=df_all.index, dtype=str)
            inferred_dir.loc[is_mr_row & z_s.ge(0)] = 'BUY'
            inferred_dir.loc[is_mr_row & z_s.lt(0)] = 'SELL'

            trend_state_s = pd.to_numeric(
                df_all.get('trend_state', pd.Series(np.nan, index=df_all.index)),
                errors='coerce',
            )
            trend_zt_s = pd.to_numeric(
                df_all.get('trend_momentum', z_s),
                errors='coerce',
            )
            trend_buy = (~is_mr_row) & trend_state_s.lt(0) & trend_zt_s.gt(0)
            trend_sell = (~is_mr_row) & trend_state_s.gt(0) & trend_zt_s.lt(0)
            inferred_dir.loc[trend_buy] = 'BUY'
            inferred_dir.loc[trend_sell] = 'SELL'
            df_all['direction'] = inferred_dir

        if 'style' in df_all.columns:
            inferred_regime = df_all['style'].map(_style_to_regime)
            if 'regime' not in df_all.columns:
                df_all['regime'] = inferred_regime
            else:
                regime_text = df_all['regime'].astype(str).str.strip().str.lower()
                missing_regime = regime_text.isin({'', 'nan', 'none', 'unknown', 'uncertain'})
                df_all.loc[missing_regime, 'regime'] = inferred_regime.loc[missing_regime]

        _seasonal_data = _load_seasonal_screener()
        if use_seasonal_gate:
            # The backtest has no seasonal gate, so backtest-driven rows are exempt.
            _bt_mask = df_all['bt_driven'].eq(True) if 'bt_driven' in df_all.columns else pd.Series(False, index=df_all.index)
            _bt_rows = df_all[_bt_mask].copy()
            df_all, excluded_count, evaluated_count = _apply_seasonal_quality_gate(
                df_all[~_bt_mask].copy(),
                _seasonal_data,
                min_consistency=min_consistency,
                p_value_threshold=seas_p_thresh,
            )
            df_all = pd.concat([df_all, _bt_rows], axis=0, ignore_index=True)
            if excluded_count:
                scanned_time += f' · seasonal gate excluded {excluded_count}'
            elif not evaluated_count:
                scanned_time += ' · seasonal gate: no current-month data'

        if df_all.empty:
            return _no_rows(
                f"No candidates passed the seasonal gate (consistency≥{min_consistency:.0%}, "
                f"p<{seas_p_thresh}). Relax the filter or turn it off.",
                f"Scanned at {scanned_time}", dismissed_core)

        if 'score' not in df_all.columns:
            df_all = compute_scan_score(df_all, seasonal_data=_seasonal_data)
            if 'composite_score_preview' in df_all.columns:
                df_all = df_all.copy()
                df_all['score'] = pd.to_numeric(df_all['composite_score_preview'], errors='coerce')

        if 'score' in df_all.columns:
            df_all = df_all.sort_values('score', ascending=False)
        elif 'abs_zscore' in df_all.columns:
            df_all = df_all.sort_values('abs_zscore', ascending=False)

        df_all = df_all.copy()
        _PCT_TYPES = {'TBondCurve', 'CBondCurve', 'TBondSwap', 'CBondSwap', 'TenorSpread', 'SwapSpread'}
        if 'spread_type' in df_all.columns:
            _pct_mask = df_all['spread_type'].isin(_PCT_TYPES)
            for _col in ('spread', 'mean', 'vol', 'risk_vol_63d'):
                if _col in df_all.columns:
                    df_all.loc[_pct_mask, _col] = (
                        pd.to_numeric(df_all.loc[_pct_mask, _col], errors='coerce') * 100.0
                    )

        # TenorSpread carry_roll is stored annual (spread_pct * 100, see
        # alpha_snapshot.py's TenorSpread block) -- convert to 3m here so it
        # matches every other spread_type's 3m-basis carry_roll. Per user
        # 2026-09-22: no financing-rate or bond-borrow-cost adjustment is
        # applied -- these positions net against an existing book, so
        # "the carry is roughly the spread" (raw annual carry, just rebased
        # to 3m), not the previous per-instrument financing/borrow-cost
        # estimate. Removed both the _fin_adj (FR007-vs-long-tenor-yield
        # differential) and _bc_adj (BondConfig.BORROW_COST short-sale cost)
        # terms that used to be added/subtracted here.
        if 'carry_roll' in df_all.columns and 'spread_type' in df_all.columns:
            _ts_mask = df_all['spread_type'].eq('TenorSpread')
            if _ts_mask.any():
                _cr_ts_annual = pd.to_numeric(df_all.loc[_ts_mask, 'carry_roll'], errors='coerce')
                _cr_3m = _cr_ts_annual * (90.0 / 360.0)
                df_all.loc[_ts_mask, 'carry_roll'] = _cr_3m.round(4)

        _snap_ttm_cache: dict = {}

        def _ttm_cached(stype: str, inst: str):
            if stype in ('TBondCurve', 'CBondCurve', 'TBondSwap', 'CBondSwap'):
                if stype not in _snap_ttm_cache:
                    _snap_ttm_cache[stype] = load_spread_data(stype)
                snap = _snap_ttm_cache[stype]
                if isinstance(snap, pd.DataFrame) and inst in snap.index and 'ttm' in snap.columns:
                    _ttm_val = snap.loc[inst, 'ttm']
                    if isinstance(_ttm_val, pd.Series):
                        _ttm_val = _ttm_val.iloc[0]
                    v = float(_ttm_val)
                    return round(v, 1) if v > 0 else None
                return None
            return _get_ttm_display(stype, inst)

        if 'spread_type' in df_all.columns and 'ID' in df_all.columns:
            df_all['ttm_display'] = [
                _ttm_cached(str(r.get('spread_type', '')), str(r.get('ID', '')))
                for _, r in df_all.iterrows()
            ]
            if 'carry_roll' in df_all.columns:
                _cr_be = pd.to_numeric(df_all['carry_roll'], errors='coerce')
                _dir_be = df_all.get('direction', pd.Series('', index=df_all.index)).astype(str).str.strip().str.upper()
                # carry_roll is stored BUY-oriented; flip sign for SELL so
                # breakeven reflects what the actual position earns. The
                # _ts_mask financing/borrow-cost block above only adjusts
                # TenorSpread's MAGNITUDE by direction -- it does not flip
                # the base sign, so TenorSpread needs this flip too (same
                # fix as the card-display flip above; corrected 2026-09-22
                # per user).
                _dir_sign_be = pd.Series(1.0, index=df_all.index, dtype=float)
                _dir_sign_be[_dir_be.eq('SELL')] = -1.0
                _cr_disp_be = _cr_be * _dir_sign_be
                _ttm_be = pd.to_numeric(df_all['ttm_display'], errors='coerce').replace(0, np.nan)
                _be_raw = (-_cr_disp_be / _ttm_be).where(_cr_disp_be.lt(0) & _ttm_be.notna())
                df_all['breakeven_3m'] = _be_raw.round(4)

        _spread_v = pd.to_numeric(df_all.get('spread', pd.Series(dtype=float)), errors='coerce')
        _mean_v = pd.to_numeric(df_all.get('mean', pd.Series(dtype=float)), errors='coerce')
        # Stop / target are z-score distances, so they must be scaled by the SAME sigma the displayed
        # Zscore is measured in (fixed 2026-11-21; they used risk_vol_63d, the std of DAILY changes, which
        # is ~4x smaller than the level sigma and made stops ~1-2 days of noise):
        #   * level Zscore (MR, and Momentum/Carry rows without a momentum z): ewm_vol, else the OU vol;
        #   * Momentum rows whose Zscore is the momentum z-score: the EWMA std of the 20d change
        #     (momentum_sigma, written by alpha_scoring._add_momentum_ma_zscore; older artifacts lack it).
        # ewm_vol / momentum_sigma are raw series units (%): x100 for the types whose spread is shown in bp.
        _scale_v = (
            df_all['spread_type'].isin(_PCT_TYPES).map({True: 100.0, False: 1.0}).astype(float)
            if 'spread_type' in df_all.columns else pd.Series(1.0, index=df_all.index)
        )
        _numcol = lambda c: pd.to_numeric(df_all[c], errors='coerce') if c in df_all.columns \
            else pd.Series(np.nan, index=df_all.index, dtype=float)
        _ewm_v = _numcol('ewm_vol').abs() * _scale_v
        _ou_vol = _numcol('vol').abs()                      # already in display units (scaled above)
        _vol_v = _ewm_v.where(_ewm_v.gt(0) & _ewm_v.notna(), _ou_vol)
        _mom_sig = _numcol('momentum_sigma').abs() * _scale_v
        _z_is_mom = _numcol('momentum_zscore').notna() & (_numcol('Zscore') - _numcol('momentum_zscore')).abs().lt(1e-9)
        _vol_v = _vol_v.where(~(_z_is_mom & _mom_sig.gt(0)), _mom_sig)
        _style_v = df_all.get('style', pd.Series(dtype=str)).astype(str).str.strip().str.lower()
        _is_mr_v = _style_v.eq('meanreversion')
        _dist_v = (_spread_v - _mean_v).abs()
        _z_v = pd.to_numeric(df_all.get('Zscore', pd.Series(dtype=float)), errors='coerce')
        _dir_v = df_all.get('direction', pd.Series(dtype=str)).astype(str).str.strip().str.upper()
        _dir_sign_v = pd.Series(1.0, index=df_all.index, dtype=float)
        _dir_sign_v[_dir_v.eq('SELL')] = -1.0

        _trend_target_bp = 2.0 * _vol_v   # mirror the stop (1:1); the old |dir*2 - z| pointed at the wrong side of z

        df_all['stop_loss'] = np.where(_is_mr_v, (_dist_v + 1.5 * _vol_v).round(4), (2.0 * _vol_v).round(4))
        df_all['profit_target'] = np.where(_is_mr_v, _dist_v.round(4), _trend_target_bp.round(4))

        if 'breakeven_3m' in df_all.columns and 'vol' in df_all.columns:
            _be_f = pd.to_numeric(df_all['breakeven_3m'], errors='coerce')
            _vol_f = pd.to_numeric(df_all['vol'], errors='coerce').abs()
            _ttm_f = pd.to_numeric(df_all.get('ttm_display', pd.Series(dtype=float)), errors='coerce')
            _reject = _be_f.gt(_vol_f) & _be_f.notna() & _vol_f.gt(0) & _ttm_f.notna()
            if _reject.any():
                df_all = df_all[~_reject].copy()
                if df_all.empty:
                    return _no_rows("All candidates filtered out by breakeven > vol constraint.",
                                    f"Filtered at {scanned_time}", dismissed_core)

        # Momentum Zscore filter: for Momentum rows, 'Zscore' IS the pullback
        # z-score (trend_momentum), overwritten from the level Zscore by
        # _add_momentum_ma_zscore -- NOT the separate 'score' (expected-
        # edge/risk) column, which remains ranking/display-only for Momentum
        # rows. Corrected 2026-09-22 per user: this re-applies
        # |Zscore| >= threshold (the same gate build_alpha_candidates already
        # bakes in at MOMENTUM_CARRY_MIN_SCORE), so the user's live UI
        # threshold can tighten/loosen it without a full rebuild.
        # Momentum bucket only -- Mean-Reversion gates on its own
        # composite_z/entry_z threshold, Carry on its own carry_sigma gate
        # (see CARRY_MIN_SIGMA in alpha_candidates.py), and Event-Driven is
        # ungated; none of those three use this gate.
        try:
            _trend_score_thd = float(trend_score_min) if trend_score_min is not None else 1.0
        except (TypeError, ValueError):
            _trend_score_thd = 1.0
        if _trend_score_thd > 0 and 'Zscore' in df_all.columns and 'style' in df_all.columns:
            _style_f = df_all['style'].astype(str).str.strip().str.lower()
            # 'momentum' is what build_alpha_candidates assigns (carved out
            # of the Carry pool by trend_state) -- see style_momentum note
            # in _render_candidates_from_df above.
            _is_trend_f = _style_f.isin({'momentum', 'trend', 'trendfollowing'})
            if _is_trend_f.any():
                _z_f = pd.to_numeric(df_all['Zscore'], errors='coerce')
                _fails_gate = _is_trend_f & ~_z_f.abs().ge(_trend_score_thd)
                if _fails_gate.any():
                    df_all = df_all[~_fails_gate].copy()

        # Carry bp filter: re-applies |carry_roll| >= threshold on top of
        # build_alpha_candidates' own bake-in (CARRY_MIN_ROLL_BP, currently
        # 5.0bp -- see alpha_candidates.py), so the live UI threshold can
        # tighten it without a full rebuild, same pattern as the Momentum
        # Zscore filter above. Carry bucket only -- Mean-Reversion gates on
        # composite_z/entry_z, Momentum on its own Zscore filter, and
        # Event-Driven is ungated.
        try:
            _carry_min_bp_thd = float(carry_min_bp) if carry_min_bp is not None else 5.0
        except (TypeError, ValueError):
            _carry_min_bp_thd = 5.0
        if _carry_min_bp_thd > 0 and 'carry_roll' in df_all.columns and 'style' in df_all.columns:
            _style_c = df_all['style'].astype(str).str.strip().str.lower()
            _is_carry_c = _style_c.eq('carry')
            if _is_carry_c.any():
                _cr_c = pd.to_numeric(df_all['carry_roll'], errors='coerce')
                _fails_carry_gate = _is_carry_c & ~_cr_c.abs().ge(_carry_min_bp_thd)
                if _fails_carry_gate.any():
                    df_all = df_all[~_fails_carry_gate].copy()

        table_out, candidate_data, regime_store = _render_candidates_from_df(df_all, dismissed_core)
        df_all = _without_unshortable(_without_core(df_all))
        style_counts = (
            df_all.get('style', pd.Series(dtype=str))
            .astype(str).str.strip().str.lower().value_counts()
        )
        mr_count = int(style_counts.get('meanreversion', 0))
        trend_count = int(style_counts.reindex(['momentum', 'trend', 'trendfollowing']).fillna(0).sum())
        carry_count = int(style_counts.get('carry', 0))
        event_count = int(style_counts.get('eventdriven', 0))
        status = (
            f"Found {len(df_all)} candidates at {scanned_time} (Core book follows backtest) "
            f"[MR={mr_count}, Momentum={trend_count}, Carry={carry_count}, Event-Driven={event_count}]"
        )

        pending = bool(_last_scan.get('pending'))
        if pending:
            status = f"{_progress_text()} · {len(df_all)} candidates so far"
        return table_out, status, candidate_data, regime_store, not pending

    @app.callback(
        [Output('alpha-scan-status', 'children', allow_duplicate=True),
         Output('alpha-scan-ready', 'data'),
         Output('alpha-scan-poll', 'disabled', allow_duplicate=True)],
        Input('alpha-scan-poll', 'n_intervals'),
        prevent_initial_call=True,
    )
    def poll_backtest_sweep(n_intervals):
        if get_sweep_status().get('running'):
            return _progress_text(), no_update, no_update
        # Sweep finished: stop polling and re-run the scan. It turns polling back on if names
        # outside that sweep (other categories) are still to be checked.
        return no_update, n_intervals, True

    @app.callback(
        [Output('alpha-candidates-table-container', 'children', allow_duplicate=True),
         Output('alpha-scan-status', 'children', allow_duplicate=True),
         Output('alpha-selected-candidates', 'data', allow_duplicate=True),
         Output('alpha-regime-store', 'data', allow_duplicate=True),
         Output('alpha-dismissed-core-store', 'data', allow_duplicate=True),
         Output('alpha-corr-results', 'children', allow_duplicate=True),
         Output('alpha-corr-matrix-store', 'data', allow_duplicate=True),
         Output('alpha-corr-proposed-store', 'data', allow_duplicate=True)],
        Input({'type': 'alpha-candidate-remove', 'stype': ALL, 'inst': ALL}, 'n_clicks'),
        [State('alpha-selected-candidates', 'data'),
         State('alpha-dismissed-core-store', 'data'),
         State('alpha-corr-matrix-store', 'data'),
         State('alpha-corr-proposed-store', 'data')],
        prevent_initial_call=True,
    )
    def remove_candidate(clicks, selected_candidates, dismissed_core, matrix_data, proposed):
        ctx = callback_context
        if not ctx.triggered:
            raise PreventUpdate

        trig = ctx.triggered[0].get('prop_id', '')
        raw_id = trig.split('.n_clicks')[0]

        try:
            btn_id = _json.loads(raw_id)
        except Exception:
            raise PreventUpdate

        stype = str(btn_id.get('stype', '') or '')
        inst = str(btn_id.get('inst', '') or '')
        if not stype or not inst:
            raise PreventUpdate

        # A real click, not a card re-render resetting n_clicks to 0.
        if not any(nc for nc in clicks if nc):
            raise PreventUpdate

        rows = list(selected_candidates or [])
        filtered = [
            r for r in rows
            if not (str(r.get('spread_type', '') or '') == stype and str(r.get('ID', '') or '') == inst)
        ]

        # Open Positions (Core) cards are not in the scan store (they are
        # recomputed on every render), so removal is remembered separately.
        dismissed = list(dismissed_core or [])
        entry = {'spread_type': stype, 'instrument': inst}
        if entry not in dismissed:
            dismissed.append(entry)

        df = pd.DataFrame(filtered) if filtered else pd.DataFrame(
            columns=['ID', 'spread_type', 'direction', 'regime', 'style', 'Zscore'])
        table_out, candidate_data, regime_store = _render_candidates_from_df(df, dismissed)
        status = f"Removed {display_key(stype, inst)}. {len(filtered)} scan candidates remaining."

        # The heatmap on the right was drawn by the last Check Correlation and
        # would still show the removed instrument. Drop it from the matrix and
        # proposed stores and replace the stale figure with a notice.
        ck = display_key(stype, inst)
        in_matrix = bool(matrix_data) and (ck in matrix_data or inst in matrix_data)
        corr_out, matrix_out = no_update, no_update
        if in_matrix:
            matrix_out = {c: {r: v for r, v in col.items() if r not in (ck, inst)}
                          for c, col in matrix_data.items() if c not in (ck, inst)}
            corr_out = html.Div(
                f"{ck} was removed. Click Check Correlation to rebuild the matrix.",
                style={'color': THEME['text_sub'], 'fontSize': '12px', 'fontStyle': 'italic'})
        proposed_out = no_update
        if proposed and any(str(e.get('spread_type', '')) == stype and str(e.get('instrument', '')) == inst
                            for e in proposed):
            proposed_out = [e for e in proposed
                            if not (str(e.get('spread_type', '')) == stype and str(e.get('instrument', '')) == inst)]
        return table_out, status, candidate_data, regime_store, dismissed, corr_out, matrix_out, proposed_out
