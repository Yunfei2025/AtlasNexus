# -*- coding: utf-8 -*-
"""Portfolio subtab callbacks: Recalculate correlation, Scoring & Allocation."""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Dict, Optional

import numpy as np
import pandas as pd

from dash import dcc, html, dash_table, no_update
from dash.dash_table.Format import Format, Scheme
from dash.dependencies import Input, Output, State
from dash.exceptions import PreventUpdate
import plotly.graph_objects as go

from settings.paths import DIR_INPUT as _DIR_INPUT, account_path
from settings.general import DEFAULT_ALPHA_CAPITAL_MM, DEFAULT_ALPHA_BOND_MARGIN_RATE, DEFAULT_ALPHA_SWAP_MARGIN_RATE
from ...risk.helpers import _leg_volume_ratio

from ..data import (
    THEME, SPREAD_CATEGORIES, ZSCORE_ENTRY_THRESHOLD,
    load_spread_data, load_spread_timeseries, display_key,
    _get_duration_mult, has_saved_state, resolve_legs, resolve_legs3, fly_leg_dv01_ratios, _load_leg_data,
)
from ..data.duration import _tenor_to_duration, get_breakeven_3m_bp, get_carry_roll_3m_bp
from ..data.legs import dv01_neutral_lots
from ..scoring import _compute_risk_parity_weights
from .core_positions import mr_stop_target_bp
from web.tabs.ui.styles import POS, NEG
from web.tabs.ui.components import kpi_row, status as ui_status


_SUMMARY_ALPHA_PARQUET = str(account_path('summary_alpha_portfolio.parquet'))

# Simple conservative proxy for derivative initial margin when a CCP/SIMM
# calculation is not available. These are model assumptions, not quoted
# market margin requirements; they are deliberately tenor-sensitive so a
# short-end swap spread is not charged the same flat percentage as a long-end
# spread. The notional floor preserves a minimum liquidity/operational charge,
# and is itself tenor-bucketed (same buckets as the stress table) so it never
# flattens out the DV01 signal at the short end -- without this, every tenor
# from 3M to 1Y previously floored to the same 0.25% and looked flat.
_SWAP_MARGIN_TENOR_STRESS_BP = (
    (1.0, 10.0),
    (3.0, 20.0),
    (5.0, 35.0),
    (10.0, 50.0),
    (float('inf'), 75.0),
)
_SWAP_MARGIN_MIN_RATE_BY_TENOR = (
    (1.0, 0.0006),
    (3.0, 0.0012),
    (5.0, 0.0025),
    (10.0, 0.0025),
    (float('inf'), 0.0025),
)


def _swap_leg_tenor_duration(leg: Any) -> tuple[float, float] | None:
    """Return (tenor years, duration) parsed from an IRS leg code."""
    match = re.search(r'(\d+(?:\.\d+)?)([mMyY])', str(leg or ''))
    if match is None:
        return None
    value = float(match.group(1))
    unit = match.group(2).lower()
    tenor_years = value / 12.0 if unit == 'm' else value
    return tenor_years, max(0.01, float(_tenor_to_duration(f'{value:g}{unit}')))


def _swap_derivative_margin_mm(
    leg1: Any,
    leg2: Any,
    leg1_notional_mm: float,
    leg2_notional_mm: float,
    fallback_notional_mm: float,
    fallback_rate: float,
) -> float:
    """Estimate derivative margin from leg DV01 plus a liquidity floor.

    This is a transparent proxy for environments without CCP/SIMM margin
    files. It uses gross leg DV01 rather than net notional, then applies a
    tenor-bucket stress and a small gross-notional floor. Unknown leg codes
    retain the legacy flat-rate fallback.
    """
    leg1_info = _swap_leg_tenor_duration(leg1)
    leg2_info = _swap_leg_tenor_duration(leg2)
    if leg1_info is None or leg2_info is None:
        return abs(float(fallback_notional_mm)) * float(fallback_rate)

    max_tenor = max(leg1_info[0], leg2_info[0])
    stress_bp = next(stress for tenor, stress in _SWAP_MARGIN_TENOR_STRESS_BP if max_tenor <= tenor)
    min_rate = next(rate for tenor, rate in _SWAP_MARGIN_MIN_RATE_BY_TENOR if max_tenor <= tenor)
    gross_notional_mm = abs(float(leg1_notional_mm)) + abs(float(leg2_notional_mm))
    gross_dv01_k = (
        abs(float(leg1_notional_mm)) * leg1_info[1] / 10.0
        + abs(float(leg2_notional_mm)) * leg2_info[1] / 10.0
    )
    dv01_margin_mm = gross_dv01_k * stress_bp / 1000.0
    notional_floor_mm = gross_notional_mm * min_rate
    return round(max(dv01_margin_mm, notional_floor_mm), 2)


def _as_positive_float(value: Any) -> float | None:
    """Return a positive finite float, or ``None`` when no usable value exists."""
    numeric = pd.to_numeric(value, errors='coerce')
    if pd.notna(numeric) and np.isfinite(numeric) and float(numeric) > 0:
        return float(numeric)
    return None


def _upsert_snapshot(new_df: pd.DataFrame, parquet_path: str, id_cols: list[str]) -> pd.DataFrame:
    """Insert-or-update by id_cols: keep existing rows, replace matched ones, add new ones."""
    import os
    existing = None
    if os.path.exists(parquet_path):
        try:
            existing = pd.read_parquet(parquet_path)
        except Exception:
            existing = None

    if existing is None or existing.empty:
        new_df.to_parquet(parquet_path, index=False)
        return new_df

    all_cols = list(dict.fromkeys(list(existing.columns) + list(new_df.columns)))
    existing = existing.reindex(columns=all_cols)
    new_df = new_df.reindex(columns=all_cols)

    if all(c in existing.columns and c in new_df.columns for c in id_cols):
        merge_key = existing[id_cols].astype(str).agg('|'.join, axis=1)
        new_key = set(new_df[id_cols].astype(str).agg('|'.join, axis=1).tolist())
        kept = existing.loc[~merge_key.isin(new_key)].copy()
    else:
        kept = existing.copy()

    merged = pd.concat([kept, new_df], ignore_index=True)
    merged.to_parquet(parquet_path, index=False)
    return merged


def _scale_notionals_to_capital(
    notional: pd.Series, direction_sign: pd.Series, mask: pd.Series,
    total_capital_mm: float, lot_mm: float, floor_to_lot: bool = True,
) -> pd.Series:
    """Step B: scale the masked (bond/swap/tenor) magnitudes so their net signed
    notional (sum of magnitude x BUY/SELL sign) equals ``total_capital_mm``.

    With ``floor_to_lot=False`` the scaled magnitudes stay unrounded; the caller
    floors once at the very end. Flooring before this scale-up zeroed any row whose
    pre-scale size was under one lot, even when its scaled size was far above it.

    Returns the magnitudes only -- BUY +/SELL - is applied afterwards. The scale
    divides by abs(net): when SELLs outweigh BUYs the net is negative, and a
    signed divisor flipped the sign of every notional in the book.
    """
    out = notional.copy()
    raw_signed = (notional[mask] * direction_sign[mask]).sum()
    if mask.any() and abs(raw_signed) > 1e-6:
        scale = total_capital_mm / abs(raw_signed)
        scaled = notional[mask] * scale
        out[mask] = np.floor(scaled / lot_mm) * lot_mm if floor_to_lot else scaled
    return out


def _floor_to_lot(notional: pd.Series, lot_mm: float) -> pd.Series:
    """Final sizing step: round magnitudes DOWN to the lot (toward zero for SELLs);
    a row whose final size is under one lot goes to 0."""
    return np.sign(notional) * np.floor(notional.abs() / lot_mm + 1e-9) * lot_mm


def netted_trs_margin_by_leg(
    trades: Any, bond_margin_rate: float, swap_margin_rate: float,
) -> dict:
    """Book-level (netted) TRS / derivative margin, attributed to each leg code.

    ``trades`` is one list per Alpha trade of ``(leg_code, signed_notional_mm)`` pairs
    (an empty code marks a leg that does not exist). Bond legs (``.IB``) net by raw
    notional across trades; IRS-type legs net by signed DV01 and are converted back to
    margin with the tenor-stress / minimum-rate buckets; unrecognised codes are never
    netted and take the flat swap rate; a trade with no resolved leg is charged on its
    leg-1 notional (conservative floor).

    Returns ``{leg_key: {'kind', 'exposure', 'margin'}}`` where ``exposure`` is the signed
    net notional (its sign says long/short) and ``margin`` is that leg's share of the
    book's netted margin in MM. Sum of ``margin`` is what Total Capital is checked against.
    """
    bond_exposure: dict[str, float] = {}
    dv01_k: dict[str, float] = {}
    swap_notional: dict[str, float] = {}
    max_tenor: dict[str, float] = {}
    unresolved_abs: dict[str, float] = {}
    unresolved_signed: dict[str, float] = {}

    for legs in trades:
        resolved = False
        first_notional = None
        for leg, notional in legs:
            if first_notional is None:
                first_notional = float(notional)
            if not leg:
                continue
            resolved = True
            notional = float(notional)
            if leg.endswith('.IB'):
                bond_exposure[leg] = bond_exposure.get(leg, 0.0) + notional
                continue
            tenor_dur = _swap_leg_tenor_duration(leg)
            if tenor_dur is None:
                unresolved_abs[leg] = unresolved_abs.get(leg, 0.0) + abs(notional)
                unresolved_signed[leg] = unresolved_signed.get(leg, 0.0) + notional
                continue
            tenor_years, duration = tenor_dur
            dv01_k[leg] = dv01_k.get(leg, 0.0) + notional * duration / 10.0
            swap_notional[leg] = swap_notional.get(leg, 0.0) + notional
            max_tenor[leg] = max(max_tenor.get(leg, 0.0), tenor_years)
        if not resolved and first_notional is not None:
            key = '(unresolved trade)'
            unresolved_abs[key] = unresolved_abs.get(key, 0.0) + abs(first_notional)
            unresolved_signed[key] = unresolved_signed.get(key, 0.0) + first_notional

    out: dict = {}
    for leg, exposure in bond_exposure.items():
        out[leg] = {'kind': 'bond', 'exposure': exposure, 'margin': abs(exposure) * bond_margin_rate}
    for leg, k in dv01_k.items():
        tenor = max_tenor[leg]
        stress_bp = next(stress for t, stress in _SWAP_MARGIN_TENOR_STRESS_BP if tenor <= t)
        min_rate = next(rate for t, rate in _SWAP_MARGIN_MIN_RATE_BY_TENOR if tenor <= t)
        out[leg] = {
            'kind': 'swap', 'exposure': swap_notional[leg],
            'margin': max(abs(k) * stress_bp / 1000.0, abs(swap_notional[leg]) * min_rate),
        }
    for leg, abs_notional in unresolved_abs.items():
        out[leg] = {'kind': 'unresolved', 'exposure': unresolved_signed[leg], 'margin': abs_notional * swap_margin_rate}
    return out


def _fit_notionals_to_margin(
    notional: pd.Series, financing_fn: Any, cap_mm: float, lot_mm: float, max_iter: int = 25,
) -> pd.Series:
    """Scale signed notionals down until ``financing_fn(notional) <= cap_mm``.

    Sizes round DOWN to the lot in magnitude (toward zero for SELLs too -- np.floor on
    a signed value rounds negative notionals away from zero, which grew every SELL by up
    to one lot and left the netted margin above the cap). Because the margin nets legs
    across trades, shrinking every trade is not guaranteed to shrink the netted figure,
    so the scale is tightened and re-checked until the cap holds.
    """
    margin = float(financing_fn(notional))
    if margin <= cap_mm or margin <= 1e-6:
        return notional
    scale = cap_mm / margin
    scaled = notional
    for _ in range(max_iter):
        scaled = np.sign(notional) * np.floor(notional.abs() * scale / lot_mm) * lot_mm
        margin = float(financing_fn(scaled))
        if margin <= cap_mm + 1e-9:
            break
        scale *= cap_mm / margin * 0.999
    return scaled


def register_portfolio_callbacks(app) -> None:
    """Register all Portfolio subtab callbacks."""

    # -------------------------------------------------------------------------
    # PORTFOLIO: Recalculate correlation matrix for the curated instrument list
    # -------------------------------------------------------------------------
    @app.callback(
        [Output('alpha-corr-matrix-store', 'data', allow_duplicate=True),
         Output('alpha-curated-recalc-status', 'children')],
        Input('alpha-curated-recalc-btn', 'n_clicks'),
        [State('alpha-curated-instruments-store', 'data'),
         State('alpha-book-positions-store', 'data'),
         State('alpha-corr-lookback', 'value')],
        prevent_initial_call=True,
    )
    def recalc_curated_correlation(n_clicks, instruments, positions, lookback):
        all_entries = list(instruments or []) + list(positions or [])
        if not all_entries:
            raise PreventUpdate

        lookback = lookback or 252

        seen: set = set()
        all_spreads = {}
        duration_by_key: dict[str, float] = {}
        for entry in all_entries:
            inst = entry.get('instrument', '')
            spread_type = entry.get('spread_type', '')
            if not inst or not spread_type:
                continue
            col_key = display_key(spread_type, inst)
            if col_key in seen:
                continue
            seen.add(col_key)
            ts = load_spread_timeseries(spread_type)
            if ts is not None and isinstance(ts, pd.DataFrame) and inst in ts.columns:
                s = ts[inst].copy()
                s.index = s.index.astype(str)
                all_spreads[col_key] = s
                duration_by_key[col_key] = max(
                    0.01,
                    float(_get_duration_mult(str(inst), str(spread_type))),
                )

        if len(all_spreads) < 2:
            return no_update, ui_status("warn", "Need ≥ 2 instruments with time-series data.")

        df_spreads = pd.DataFrame(all_spreads).tail(lookback)
        df_changes = df_spreads.diff().dropna()

        if len(df_changes) < 20:
            return no_update, ui_status("warn", "Insufficient history (< 20 days).")

        duration_s = pd.Series(duration_by_key).reindex(df_changes.columns).fillna(1.0)
        price_changes = df_changes.mul(duration_s, axis='columns')
        corr_matrix = price_changes.corr()
        ts_now = pd.Timestamp.now().strftime('%H:%M:%S')
        status = ui_status("ok", f"Duration-adjusted matrix recalculated at {ts_now} ({len(all_spreads)} instruments, {len(df_changes)} days)")
        return corr_matrix.to_dict(), status

    # -------------------------------------------------------------------------
    # PORTFOLIO: Run Scoring & Allocation
    # -------------------------------------------------------------------------
    @app.callback(
        [Output('alpha-scored-table-container', 'children'),
         Output('alpha-risk-chart-container', 'children'),
         Output('alpha-portfolio-summary', 'children'),
         Output('alpha-optimized-weights', 'data'),
         Output('alpha-portfolio-export-store', 'data'),
         Output('alpha-financing-summary', 'children')],
        Input('alpha-score-btn', 'n_clicks'),
        [State('alpha-selected-candidates', 'data'),
         State('alpha-mom-k', 'value'),
         State('alpha-mom-window', 'value'),
         State('alpha-total-capital', 'value'),
         State('alpha-alloc-method', 'value'),
         State('alpha-enforce-corr', 'value'),
         State('alpha-curated-instruments-store', 'data'),
         State('alpha-book-positions-store', 'data'),
         State('alpha-dv01-budget', 'value'),
         State('alpha-bond-margin-rate', 'value', allow_optional=True),
         State('alpha-swap-margin-rate', 'value'),
         State('alpha-repo-leverage', 'value')],
        prevent_initial_call=True
    )
    def run_scoring(n_clicks, candidates, mom_k, mom_window, total_capital, alloc_method, enforce_corr, curated_instruments, book_positions, total_dv01_budget, bond_margin_rate, swap_margin_rate, repo_leverage):
        if not n_clicks:
            return html.Div(), html.Div(), html.Div(), [], None, html.Div()

        if not candidates:
            # Fall back to saved positions instead of blocking
            saved = list(book_positions or []) + list(curated_instruments or [])
            if not saved:
                # The candidate store is session-scoped and can be lost after a
                # refresh or tab reload even though the scan artifact still exists.
                # Rebuild the latest low-correlation set so Generate Portfolio is
                # usable without requiring the user to repeat the entire workflow.
                try:
                    from curves.refreshers.alpha import load_alpha_candidates

                    latest = load_alpha_candidates(
                        dir_input=_DIR_INPUT,
                        refresh=True,
                        zscore_threshold=2.0,
                        max_per_style=20,
                        lookback_days=252,
                        max_abs_corr=0.6,
                        top_n_low_corr=10,
                    )
                    latest_df = latest.get('selected_lowcorr')
                    if not isinstance(latest_df, pd.DataFrame) or latest_df.empty:
                        latest_df = latest.get('candidates')
                    if isinstance(latest_df, pd.DataFrame) and not latest_df.empty:
                        candidates = latest_df.to_dict('records')
                except Exception as exc:
                    print(f"[portfolio] Could not recover latest candidates: {exc}")

            # Build minimal candidate rows from saved positions so the rest of the
            # pipeline can proceed without a prior scan.
            if saved and not candidates:
                _seen: set = set()
                candidates = []
                for _e in saved:
                    _inst = _e.get('instrument', '')
                    if not _inst or _inst in _seen:
                        continue
                    _seen.add(_inst)
                    _row = {
                        'ID': _inst,
                        'spread_type': _e.get('spread_type', ''),
                        'direction': _e.get('direction', 'BUY'),
                        'style': _e.get('regime', _e.get('style', '')),
                        'score': float(_e.get('score', 0.01)),
                    }
                    _z = pd.to_numeric(_e.get('Zscore', _e.get('zscore', None)), errors='coerce')
                    if pd.notna(_z):
                        _row['Zscore'] = float(_z)
                    candidates.append(_row)

            if not candidates:
                return (
                    html.Div("No candidates or saved positions available. Run Scan Candidates first.", style={'color': THEME['warning']}),
                    html.Div(), html.Div(), [], None, html.Div()
                )

        # Tradable universe switch (settings.universe): only allowed names are sized.
        from settings.universe import alpha_instrument_allowed, current_universe, universe_label
        candidates = [c for c in candidates if alpha_instrument_allowed(c.get('ID', c.get('instrument', '')))]
        if not candidates:
            return (
                html.Div(f"No candidate is in the tradable universe '{universe_label()}' "
                         f"({current_universe()}, settings/universe.py).", style={'color': THEME['warning']}),
                html.Div(), html.Div(), [], None, html.Div()
            )

        try:
            # Total Capital and DV01 Budget are free-text inputs (to allow
            # comma/space-tolerant typing), so a cleared or non-numeric value
            # must fall back to the default rather than raising and blanking
            # the whole results panel.
            total_capital = _as_positive_float(total_capital) or DEFAULT_ALPHA_CAPITAL_MM
            total_capital_mm = total_capital
            total_dv01_budget = _as_positive_float(total_dv01_budget) or 10.0
            # Book is financed entirely via TRS: bond legs are charged a flat
            # notional-based TRS haircut (bond_margin_rate) rather than a
            # physical-repo leverage ratio -- see Step G/H below.
            # repo_leverage/repo_margin_rate are accepted but currently
            # unused, kept only in case a physical-repo mode returns.
            bond_margin_rate = (_as_positive_float(bond_margin_rate) or DEFAULT_ALPHA_BOND_MARGIN_RATE * 100) / 100.0
            swap_margin_rate = (_as_positive_float(swap_margin_rate) or DEFAULT_ALPHA_SWAP_MARGIN_RATE * 100) / 100.0
            repo_leverage = max(1.0, _as_positive_float(repo_leverage) or 15.0)
            repo_margin_rate = 1.0 / repo_leverage  # noqa: unused (see comment above)

            # Merge all instruments from correlation matrix (curated_instruments) with saved positions (book_positions).
            # Combine both: curated from correlation check (new candidates) + book_positions (saved old trades).
            # When overlapping, curated takes precedence for updated metadata.
            _seen_insts: set = set()
            _merged_curated: list = []
            for _e in list(curated_instruments or []) + list(book_positions or []):
                _iname = _e.get('instrument', '')
                if _iname and _iname not in _seen_insts:
                    _seen_insts.add(_iname)
                    _merged_curated.append(_e)
            # Held / curated names outside the tradable universe leave the solve (to be closed).
            curated_instruments = [e for e in _merged_curated if alpha_instrument_allowed(e.get('instrument', ''))]

            # Executed Alpha-book rows (positive volume_mm) are "held": they
            # join the same risk-parity solve as every new candidate below --
            # capital/DV01 is shared, and a held row's size can move to keep
            # the whole book balanced -- but this key set lets the display
            # mark them so a resize reads as "rebalanced holding", not a
            # brand-new trade. Blank-volume target rows are plain candidates.
            existing_position_keys = {
                (str(entry.get('spread_type', '') or ''), str(entry.get('instrument', entry.get('ID', '')) or ''))
                for entry in (book_positions or [])
                if _as_positive_float(entry.get('volume_mm')) is not None
            }
            existing_position_keys.discard(('', ''))

            _held_count = len(existing_position_keys)

            df = pd.DataFrame(candidates)

            if curated_instruments:
                curated_ids = {e['instrument'] for e in curated_instruments}
                df_curated = df[df['ID'].isin(curated_ids)].copy()
                # Drop duplicates: candidates store may have the same ID under both
                # MR and trend sections; keep highest-score occurrence (already sorted).
                df_curated = df_curated.drop_duplicates(subset=['ID'], keep='first')
                present_ids = set(df_curated['ID'].tolist())
                median_score = df_curated['score'].median() if len(df_curated) > 0 and 'score' in df_curated.columns else 0.01
                extra_rows = []
                _snap_cache: Dict[str, Any] = {}
                _snap_cols = ['Zscore', 'spread', 'vol', 'ewm_vol', 'halflife', 'stationary',
                              'carry_roll', 'mean', 'reg_slope_per_day',
                              'expected_return_H', 'risk', 'direction', 'style',
                              'score', 'ttm_used', 'category']
                for entry in curated_instruments:
                    if entry['instrument'] not in present_ids:
                        inst  = entry['instrument']
                        stype = entry['spread_type']
                        cat = next(
                            (c for c, info in SPREAD_CATEGORIES.items() if stype in info.get('types', [])),
                            stype,
                        )
                        inst_row: Dict[str, Any] = {'ID': inst, 'spread_type': stype, 'category': cat}
                        if stype not in _snap_cache:
                            _snap_cache[stype] = load_spread_data(stype)
                        snap = _snap_cache[stype]
                        if snap is not None and inst in snap.index:
                            snap_row = snap.loc[inst]
                            for col in _snap_cols:
                                if col in snap_row.index and pd.notna(snap_row.get(col)):
                                    inst_row[col] = snap_row[col]
                        if 'Zscore' not in inst_row or pd.isna(pd.to_numeric(inst_row.get('Zscore'), errors='coerce')):
                            _entry_z = pd.to_numeric(entry.get('Zscore', entry.get('zscore', None)), errors='coerce')
                            if pd.notna(_entry_z):
                                inst_row['Zscore'] = float(_entry_z)
                        inst_row.setdefault('score', median_score)
                        inst_row.setdefault('direction', 'N/A')
                        # carry_roll is stored BUY-side (the table flips it for SELL at display) and
                        # in bp per 3 months, like the scanned rows. The snapshot holds TenorSpread
                        # annual, so these pool-built rows showed 4x the scan's CR(3m); rebase here.
                        # (The old SELL flip at this point never applied -- direction is still 'N/A'
                        # until the user override below -- and would double-flip with the display flip.)
                        _inst_dir = str(inst_row.get('direction', '') or '').strip().upper()
                        _cr_buy_3m = get_carry_roll_3m_bp(stype, inst, 'BUY')
                        if _cr_buy_3m is not None:
                            inst_row['carry_roll'] = _cr_buy_3m
                        # Snapshot 'spread'/'mean'/'vol' are stored in raw yield %
                        # for these types (see curves.refreshers.alpha_snapshot);
                        # scale to bp here to match the scanned-candidates path
                        # (web/tabs/alpha/callbacks/scan_callbacks.py _PCT_TYPES).
                        if stype in {'TBondCurve', 'CBondCurve', 'TBondSwap', 'CBondSwap', 'TenorSpread', 'SwapSpread'}:
                            for _col in ('spread', 'mean', 'vol', 'ewm_vol'):
                                if _col in inst_row:
                                    _v = pd.to_numeric(inst_row[_col], errors='coerce')
                                    if pd.notna(_v):
                                        inst_row[_col] = float(_v) * 100.0
                        # stop_loss/profit_target are only computed on the scanned
                        # path (scan_callbacks.py); curated instruments added
                        # directly never go through it, so derive them here from
                        # the same MR/trend formula.
                        # A key that is present but NaN (snapshot rows carry the columns) counts as missing,
                        # and a row without spread/mean still gets the vol-based stop/target: this is the ONLY
                        # place curated rows get them, and Books > Alpha reads them as saved.
                        _need_sl = pd.isna(pd.to_numeric(inst_row.get('stop_loss'), errors='coerce'))
                        _need_tp = pd.isna(pd.to_numeric(inst_row.get('profit_target'), errors='coerce'))
                        if _need_sl or _need_tp:
                            _spread_c = pd.to_numeric(inst_row.get('spread'), errors='coerce')
                            _mean_c = pd.to_numeric(inst_row.get('mean'), errors='coerce')
                            # sigma of the Zscore: the EWMA level vol (as in alpha_snapshot), else the OU vol --
                            # the same one the scan uses, so both paths give one stop / target.
                            _vol_c = pd.to_numeric(inst_row.get('ewm_vol'), errors='coerce')
                            if pd.isna(_vol_c) or abs(_vol_c) <= 0:
                                _vol_c = pd.to_numeric(inst_row.get('vol'), errors='coerce')
                            if pd.notna(_vol_c) and abs(_vol_c) > 0:
                                _vol_c_abs = abs(_vol_c)
                                _is_mr_c = str(inst_row.get('style', '') or '').strip().lower() in {'meanreversion', 'mean-reverting', 'mean_reverting'}
                                if _is_mr_c and pd.notna(_spread_c) and pd.notna(_mean_c):
                                    _dist_c = abs(_spread_c - _mean_c)
                                    _sl_c, _tp_c = _dist_c + 1.5 * _vol_c_abs, _dist_c
                                else:
                                    _sl_c, _tp_c = 2.0 * _vol_c_abs, 2.0 * _vol_c_abs   # trend / no level: mirror
                                if _need_sl:
                                    inst_row['stop_loss'] = round(_sl_c, 4)
                                if _need_tp:
                                    inst_row['profit_target'] = round(_tp_c, 4)
                        extra_rows.append(inst_row)
                if extra_rows:
                    df_curated = pd.concat([df_curated, pd.DataFrame(extra_rows)], ignore_index=True)

                # Apply user-assigned regime and direction overrides from curated store
                _entry_map = {e['instrument']: e for e in curated_instruments}
                for inst, entry in _entry_map.items():
                    # Normalize regime: handle 'momentum' vs 'trend-following' synonyms
                    stored_regime = str(entry.get('regime', '') or '').strip().lower()
                    if stored_regime in {'mean-reverting', 'meanreversion', 'mean_reverting', 'mr'}:
                        stored_regime = 'mean-reverting'
                    elif stored_regime in {'trend', 'trendfollowing', 'trend_following', 'carry', 'mixed', 'momentum', 'eventdriven'}:
                        stored_regime = 'momentum'

                    # Normalize direction
                    stored_dir = str(entry.get('direction', '') or '').strip().upper()
                    if stored_dir not in {'BUY', 'SELL'}:
                        stored_dir = ''

                    mask = df_curated['ID'] == inst
                    if mask.any():
                        if stored_dir:
                            df_curated.loc[mask, 'direction'] = stored_dir
                        if stored_regime in {'mean-reverting', 'momentum'}:
                            df_curated.loc[mask, 'style'] = stored_regime

                df = df_curated

            # Manually saved/book positions do not carry the scanner's score.
            # Give those rows a neutral positive score so they remain eligible
            # for allocation rather than all being filtered out below.
            if 'score' not in df.columns:
                df['score'] = 0.01
            df['score'] = pd.to_numeric(df['score'], errors='coerce').fillna(0.0)
            df_scored = df.sort_values('score', ascending=False)

            if not curated_instruments:
                df_scored = df_scored[df_scored['score'] > 0.001].copy()

            # df can be either a fresh pd.DataFrame(candidates) (default RangeIndex)
            # or df_curated (rebuilt via pd.concat(..., ignore_index=True) at the
            # extra_rows step above) — both start their own index at 0, so after
            # sort_values() the index may contain duplicate labels. A unique
            # RangeIndex here keeps every later .loc/.reindex by index safe.
            df_scored = df_scored.reset_index(drop=True)

            n_trades = len(df_scored)
            if n_trades == 0:
                return (
                    html.Div("No candidates or saved positions available to allocate.", style={'color': THEME['text_sub']}),
                    html.Div(), html.Div(), [], None, html.Div()
                )

            alloc_method = alloc_method or 'risk_parity'

            if alloc_method == 'equal':
                df_scored['weight'] = 1 / n_trades
            elif alloc_method == 'score':
                score_sum = df_scored['score'].sum()
                df_scored['weight'] = df_scored['score'] / score_sum if score_sum > 0 else 1 / n_trades
            elif alloc_method == 'inv_vol':
                if 'vol' in df_scored.columns:
                    inv_vol = 1 / df_scored['vol'].replace(0, np.nan).fillna(df_scored['vol'].mean())
                    df_scored['weight'] = inv_vol / inv_vol.sum()
                else:
                    df_scored['weight'] = 1 / n_trades
            else:  # risk_parity
                try:
                    weights_dict, risk_contrib, vol_computed = _compute_risk_parity_weights(df_scored)
                    df_scored['weight'] = df_scored['ID'].map(weights_dict).fillna(1 / n_trades)
                    rc_map = dict(zip(weights_dict.keys(), risk_contrib))
                    df_scored['risk_contribution'] = (
                        df_scored['ID'].map(rc_map).fillna(df_scored['weight']).multiply(100.0)
                    )

                    # Override Vol(BP) with raw annualized spread volatility from
                    # the same window. Duration affects allocation covariance, not
                    # the displayed spread-volatility measure.
                    _RAW_UNIT_TYPES = {'NetBasis', 'FuturesSwap'}
                    _is_raw_unit = (
                        df_scored['spread_type'].isin(_RAW_UNIT_TYPES)
                        if 'spread_type' in df_scored.columns
                        else pd.Series(False, index=df_scored.index)
                    )
                    _new_vol = df_scored['ID'].map(vol_computed)
                    df_scored['vol'] = _new_vol.where(~_is_raw_unit, df_scored.get('vol')).fillna(df_scored.get('vol', np.nan))
                except Exception as e:
                    print(f"WARNING: Risk parity failed: {e}, falling back to equal weights")
                    df_scored['weight'] = 1 / n_trades
                    df_scored['risk_contribution'] = 100 / n_trades

            weight_sum = df_scored['weight'].sum()
            if weight_sum > 0 and abs(weight_sum - 1.0) > 1e-9:
                df_scored['weight'] = df_scored['weight'] / weight_sum

            # Direction sign: +1 for BUY, -1 for SELL
            _direction_sign = (
                df_scored['direction'].apply(lambda d: -1.0 if str(d).strip().upper() == 'SELL' else 1.0)
                if 'direction' in df_scored.columns
                else pd.Series(1.0, index=df_scored.index)
            )

            # Rounding notional to a fixed 10mm lot silently zeroes out any row
            # whose dollar allocation is under 10mm — routine once capital is
            # split across 10+ names on a modest book (e.g. 150mm / 15 trades
            # averages 10mm/row before any single row even gets there). Scale
            # the lot size down so a typical row still rounds to a non-zero,
            # displayable notional; 10mm remains the ceiling for large books.
            _lot_mm = min(10.0, max(0.1, round(total_capital_mm / max(n_trades, 1) / 5, 1)))

            # Step A: initial unsigned notional from weights
            # Kept unrounded: Steps B/E rescale it, and the minimum-lot floor is
            # applied once after the margin fit (flooring here zeroed small-weight,
            # long-duration rows such as CGB-10s30s that scale well above a lot).
            df_scored['notional_mm'] = df_scored['weight'] * total_capital_mm

            # Step B: capital constraint for bond/swap/tenor spreads
            _CAPITAL_TYPES = {'TBondCurve', 'CBondCurve', 'TBondSwap', 'CBondSwap', 'TenorSpread', 'BondCurve', 'BondSwap'}
            _is_bond = (
                df_scored['spread_type'].isin(_CAPITAL_TYPES)
                if 'spread_type' in df_scored.columns
                else pd.Series(False, index=df_scored.index)
            )
            df_scored['notional_mm'] = _scale_notionals_to_capital(
                df_scored['notional_mm'], _direction_sign, _is_bond, total_capital_mm, _lot_mm,
                floor_to_lot=False,
            )

            # Step C: apply direction sign to all notionals
            df_scored['notional_mm'] = df_scored['notional_mm'] * _direction_sign

            # Step D: duration and DV01
            # Pre-load snapshots once per spread type so _get_duration_mult never
            # triggers a pickle read inside the per-row apply loop.
            _BOND_SNAP_TYPES = ('TBondCurve', 'TBondSwap', 'CBondCurve', 'CBondSwap')
            _snap_cache: dict[str, Optional[pd.DataFrame]] = {}
            if 'spread_type' in df_scored.columns:
                for _stype in df_scored['spread_type'].unique():
                    if _stype in _BOND_SNAP_TYPES and _stype not in _snap_cache:
                        try:
                            _snap_cache[_stype] = load_spread_data(_stype)
                        except Exception:
                            _snap_cache[_stype] = None

            df_scored['_duration'] = df_scored.apply(
                lambda r: _get_duration_mult(
                    str(r.get('ID', '')),
                    str(r.get('spread_type', '')),
                    snap=_snap_cache.get(str(r.get('spread_type', ''))),
                ),
                axis=1,
            )
            df_scored['DV01_k'] = (df_scored['notional_mm'].abs() * df_scored['_duration'] / 10_000 * 1_000).round(1)

            # Step E: DV01 constraint — each side ≤ total_dv01_budget MM CNY/bp
            _dv01_budget_k = total_dv01_budget * 1000
            _buy_mask  = _direction_sign > 0
            _sell_mask = _direction_sign < 0
            _buy_dv01  = df_scored.loc[_buy_mask,  'DV01_k'].sum() if _buy_mask.any()  else 0.0
            _sell_dv01 = df_scored.loc[_sell_mask, 'DV01_k'].sum() if _sell_mask.any() else 0.0
            # use the larger of the two sides so both sides stay within budget after scaling
            _single_side_dv01 = max(_buy_dv01, _sell_dv01) if (_buy_dv01 > 0 and _sell_dv01 > 0) else (_buy_dv01 + _sell_dv01)
            if _single_side_dv01 > 1e-6 and _dv01_budget_k > 0:
                _dv01_scale = _dv01_budget_k / _single_side_dv01
                df_scored['notional_mm'] = df_scored['notional_mm'] * _dv01_scale
                df_scored['DV01_k'] = (df_scored['notional_mm'].abs() * df_scored['_duration'] / 10_000 * 1_000).round(1)

            # Step F: Resolve underlying instrument legs for each trade
            try:
                _leg_data = _load_leg_data()
                leg1_list = []
                leg2_list = []
                leg3_list = []
                ratio_list = []
                ratio3_list = []
                _alpha_duration_snap_cache: Dict[str, Any] = {}
                for _, row in df_scored.iterrows():
                    stype = str(row.get('spread_type', ''))
                    tid = str(row.get('ID', ''))
                    dur = float(row.get('_duration', 0.0)) if pd.notna(row.get('_duration')) else 0.0
                    l1, l2, l3 = resolve_legs3(stype, tid, dur, _leg_data)
                    leg1_list.append(l1)
                    leg2_list.append(l2)
                    leg3_list.append(l3 or '')
                    if l3:
                        # Fly (belly=leg1, short wing=leg2, long wing=leg3):
                        # both wings' notional/DV01 ratios vs the belly,
                        # DV01-neutral split -- see fly_leg_dv01_ratios; sized off the
                        # resolved bonds' actual durations, not the nominal tenors.
                        dv01_ratios = fly_leg_dv01_ratios(stype, tid, legs=(l1, l2, l3))
                        r2, r3 = dv01_ratios if dv01_ratios is not None else (np.nan, np.nan)
                        ratio_list.append(round(float(r2), 4) if pd.notna(r2) else np.nan)
                        ratio3_list.append(round(float(r3), 4) if pd.notna(r3) else np.nan)
                    else:
                        leg_ratio = _leg_volume_ratio(l1, l2, stype, tid, dur, _alpha_duration_snap_cache)
                        ratio_list.append(round(float(leg_ratio), 4) if leg_ratio is not None else np.nan)
                        ratio3_list.append(np.nan)
                df_scored['Leg1'] = leg1_list
                df_scored['Leg2'] = leg2_list
                df_scored['Leg3'] = leg3_list
                df_scored['ratio_v2_v1'] = ratio_list
                df_scored['ratio_v3_v1'] = ratio3_list
            except Exception as e:
                print(f"WARNING: Leg resolution failed: {e}")
                df_scored['Leg1'] = ''
                df_scored['Leg2'] = ''
                df_scored['Leg3'] = ''
                df_scored['ratio_v2_v1'] = np.nan
                df_scored['ratio_v3_v1'] = np.nan

            # Step G: Net Notional + Margin (capital consumption)
            # This book is financed entirely via TRS (no physical bond repo),
            # so every leg -- bond or derivative -- is a synthetic funding
            # line with a dealer, not a two-sided physical repo/reverse-repo.
            # Each leg is classified as either:
            #   - Bond (leg code ends '.IB'): bond TRS haircut is priced off
            #     the bond's own price-volatility risk (issuer/liquidity),
            #     which dealers quote as a flat or tenor-bucketed rate on
            #     notional -- not DV01 -- so it is charged gross notional at
            #     `bond_margin_rate`. Two legs of a bond-vs-bond spread are
            #     two separate TRS tickets against two different, non-fungible
            #     bonds and are NOT netted against each other (only identical
            #     leg codes repeated across trades net -- see Step H).
            #   - Swap / Futures (IRS '.IR' legs, futures contract codes, or any
            #     unresolved leg as a conservative floor): rate-curve risk is
            #     genuinely DV01-driven (SIMM-style), funded via
            #     `_swap_derivative_margin_mm`'s tenor-stressed DV01 charge at
            #     `swap_margin_rate`.
            # Bond TRS capital uses gross bond legs at the configured rate:
            #   margin_bond = (|bond_leg1| + |bond_leg2|) * bond_margin_rate
            # For bond-vs-bond spreads this implies:
            #   net_notional = signed_leg1 * (1 - ratio)
            #   margin_bond = |signed_leg1| * (1 + ratio) * bond_margin_rate
            def _compute_net_and_margin(notional_mm: pd.Series) -> tuple:
                leg1_signed = notional_mm
                _ratio = pd.to_numeric(df_scored['ratio_v2_v1'], errors='coerce').fillna(1.0)
                leg2_signed = -leg1_signed * _ratio
                # Fly third leg (long wing): same sign as leg2 (both wings
                # opposite the belly) -- see resolve_legs3 sign convention.
                _ratio3 = pd.to_numeric(df_scored.get('ratio_v3_v1'), errors='coerce').fillna(0.0)
                leg3_signed = -leg1_signed * _ratio3

                _leg1 = df_scored['Leg1'].astype(str)
                _leg2 = df_scored['Leg2'].astype(str)
                _leg3 = df_scored.get('Leg3', pd.Series('', index=df_scored.index)).astype(str)
                _leg1_is_bond = _leg1.str.endswith('.IB')
                _leg2_is_bond = _leg2.str.endswith('.IB')
                _leg3_is_bond = _leg3.str.endswith('.IB')
                _leg1_exists = _leg1.str.len() > 0
                _leg2_exists = _leg2.str.len() > 0
                _leg3_exists = _leg3.str.len() > 0

                bond_gross = (
                    leg1_signed.abs().where(_leg1_is_bond, 0.0)
                    + leg2_signed.abs().where(_leg2_is_bond, 0.0)
                    + leg3_signed.abs().where(_leg3_is_bond, 0.0)
                )

                swapfut_net = (
                    leg1_signed.where(_leg1_exists & ~_leg1_is_bond, 0.0)
                    + leg2_signed.where(_leg2_exists & ~_leg2_is_bond, 0.0)
                    + leg3_signed.where(_leg3_exists & ~_leg3_is_bond, 0.0)
                )
                # Conservative floor: if both legs failed to resolve, still margin
                # the trade's own notional at the swap/futures rate rather than
                # silently letting it consume zero capital.
                _both_unresolved = (~_leg1_exists) & (~_leg2_exists) & (~_leg3_exists)
                _fallback = leg1_signed.abs().where(_both_unresolved, 0.0)

                derivative_margin = pd.Series(0.0, index=df_scored.index, dtype=float)
                for _idx in df_scored.index:
                    _is_derivative = bool(
                        (_leg1_exists.at[_idx] and not _leg1_is_bond.at[_idx])
                        or (_leg2_exists.at[_idx] and not _leg2_is_bond.at[_idx])
                        or (_leg3_exists.at[_idx] and not _leg3_is_bond.at[_idx])
                    )
                    if not _is_derivative:
                        continue
                    _leg1_mm = float(leg1_signed.at[_idx])
                    _leg2_mm = float(leg2_signed.at[_idx])
                    if _leg3_exists.at[_idx]:
                        # 3-leg fly derivative margin: treat as leg1-vs-leg2 plus
                        # leg1-vs-leg3, since _swap_derivative_margin_mm is a
                        # pairwise (2-leg) margin model with no native 3-leg form.
                        _leg3_mm = float(leg3_signed.at[_idx])
                        derivative_margin.at[_idx] = _swap_derivative_margin_mm(
                            _leg1.at[_idx], _leg2.at[_idx], _leg1_mm, _leg2_mm,
                            float(leg1_signed.at[_idx] + leg2_signed.at[_idx]),
                            swap_margin_rate,
                        ) + _swap_derivative_margin_mm(
                            _leg1.at[_idx], _leg3.at[_idx], _leg1_mm, _leg3_mm,
                            float(leg1_signed.at[_idx] + leg3_signed.at[_idx]),
                            swap_margin_rate,
                        )
                    else:
                        derivative_margin.at[_idx] = _swap_derivative_margin_mm(
                            _leg1.at[_idx],
                            _leg2.at[_idx],
                            _leg1_mm,
                            _leg2_mm,
                            float(swapfut_net.at[_idx]),
                            swap_margin_rate,
                        )

                net_notional = (leg1_signed + leg2_signed + leg3_signed).round(1)
                margin = (bond_gross * bond_margin_rate + derivative_margin + _fallback * swap_margin_rate).round(2)
                return net_notional, margin

            df_scored['net_notional_mm'], df_scored['margin_mm'] = _compute_net_and_margin(df_scored['notional_mm'])
            # rates this book was sized with: saved so Summary > Risk prices Alpha margin identically
            df_scored['_bond_margin_rate'] = bond_margin_rate
            df_scored['_swap_margin_rate'] = swap_margin_rate

            # Step H: net all matching leg exposures across the whole Alpha
            # book -- not per-trade -- before applying TRS funding or
            # derivative initial margin, so Total Capital gates the actual
            # netted financing requirement rather than the sum of each
            # trade's standalone margin.
            #
            # Bond legs (.IB) net by raw notional: two trades holding the
            # SAME bond code are two TRS tickets on the same underlying and
            # genuinely offset dollar-for-dollar. Two DIFFERENT bond codes
            # (e.g. the two legs of a bond-vs-bond curve spread) are two
            # separate TRS tickets against non-fungible collateral and are
            # never netted against each other -- only identical leg codes
            # repeated across trades net here.
            # Derivative legs (IRS/futures) net by signed DV01, not raw
            # notional -- a curve-slope trade's short-tenor leg carries a
            # large duration-matching ratio (e.g. Repo7d-3m1y's leg2 ratio is
            # ~4.4x leg1) purely to equalize duration, not to represent real
            # capital exposure. Netting that leg's notional against an
            # unrelated trade's same-tenor leg would treat a small-DV01 curve
            # trade as if it were a multi-billion-CNY outright position and
            # starve the book of capital headroom it doesn't actually need.
            # Netted DV01 is converted back to margin with the same
            # tenor-stress rate _swap_derivative_margin_mm already applies
            # per-trade, so the book-level and per-trade views agree.
            def _portfolio_financing(notional_mm: pd.Series) -> tuple[float, float, float]:
                _ratio = pd.to_numeric(df_scored['ratio_v2_v1'], errors='coerce').fillna(1.0)
                _ratio3 = pd.to_numeric(df_scored.get('ratio_v3_v1'), errors='coerce').fillna(0.0)
                _trades = []
                for leg1, leg2, leg3, ratio, ratio3, leg1_notional in zip(
                    df_scored['Leg1'].astype(str),
                    df_scored['Leg2'].astype(str),
                    df_scored.get('Leg3', pd.Series('', index=df_scored.index)).astype(str),
                    _ratio,
                    _ratio3,
                    notional_mm,
                ):
                    leg1_notional = float(leg1_notional)
                    _trades.append((
                        (leg1, leg1_notional),
                        (leg2, -leg1_notional * float(ratio)),
                        (leg3, -leg1_notional * float(ratio3)),
                    ))
                _by_leg = netted_trs_margin_by_leg(_trades, bond_margin_rate, swap_margin_rate)
                net_bond_mm = sum(abs(v['exposure']) for v in _by_leg.values() if v['kind'] == 'bond')
                net_derivative_margin_mm = sum(v['margin'] for v in _by_leg.values() if v['kind'] != 'bond')
                capital_without_repo = net_bond_mm + net_derivative_margin_mm
                capital_with_repo = net_bond_mm * bond_margin_rate + net_derivative_margin_mm
                return net_bond_mm, capital_without_repo, capital_with_repo

            _fitted_notional = _fit_notionals_to_margin(
                df_scored['notional_mm'], lambda n: _portfolio_financing(n)[2], total_capital_mm, _lot_mm,
            )
            # Single minimum-lot floor (rows under one lot -> 0). Flooring only
            # shrinks magnitudes, so the margin cap the fit enforced still holds.
            _fitted_notional = _floor_to_lot(_fitted_notional, _lot_mm)
            # 2-leg trades: both legs trade in 10MM lots, so pick the leg-1 lot
            # count (at or just below the fitted size) whose rounded leg 2
            # leaves the smallest residual DV01 -- see dv01_neutral_lots. Only
            # when the book itself is on the 10MM grid (small books use a finer
            # lot; see _lot_mm). Flies keep their size.
            if _lot_mm >= 10.0 - 1e-9:
                _r2 = pd.to_numeric(df_scored['ratio_v2_v1'], errors='coerce')
                _r3 = pd.to_numeric(df_scored.get('ratio_v3_v1'), errors='coerce')
                _two_leg = (
                    _r2.notna() & (_r3.isna() if _r3 is not None else True)
                    & df_scored['Leg1'].astype(str).str.len().gt(0)
                    & df_scored['Leg2'].astype(str).str.len().gt(0)
                )
                _fitted_notional = _fitted_notional.copy()
                for _i in df_scored.index[_two_leg]:
                    _fitted_notional.at[_i] = dv01_neutral_lots(
                        float(_fitted_notional.at[_i]), float(_r2.at[_i]), lot=10.0,
                    )
            if not _fitted_notional.equals(df_scored['notional_mm']):
                df_scored['notional_mm'] = _fitted_notional
                df_scored['DV01_k'] = (df_scored['notional_mm'].abs() * df_scored['_duration'] / 10_000 * 1_000).round(1)
                df_scored['net_notional_mm'], df_scored['margin_mm'] = _compute_net_and_margin(df_scored['notional_mm'])

            _ratio = pd.to_numeric(df_scored['ratio_v2_v1'], errors='coerce').fillna(1.0)
            _ratio3 = pd.to_numeric(df_scored.get('ratio_v3_v1'), errors='coerce').fillna(0.0)
            _leg1_abs = df_scored['notional_mm'].abs()
            _leg2_abs = _leg1_abs * _ratio
            _leg3_abs = _leg1_abs * _ratio3
            _leg1 = df_scored['Leg1'].astype(str)
            _leg2 = df_scored['Leg2'].astype(str)
            _leg1_bond = _leg1.str.endswith('.IB')
            _leg2_bond = _leg2.str.endswith('.IB')
            _leg1_exists = _leg1.str.len() > 0
            _leg2_exists = _leg2.str.len() > 0
            _gross_notional_mm = float((_leg1_abs + _leg2_abs + _leg3_abs).sum())
            _net_bond_mm, _capital_without_repo_mm, _capital_with_repo_mm = _portfolio_financing(df_scored['notional_mm'])
            _gross_leverage = _gross_notional_mm / _capital_with_repo_mm if _capital_with_repo_mm > 0 else 0.0

            # DV01-vs-capital shortfall check: Step E above scales notional up
            # to the DV01_budget target, but this Step H capital/margin check
            # runs AFTER Step E and can scale notional back down again to fit
            # total_capital_mm -- silently leaving the realized DV01 far
            # below the requested budget with no visible explanation. Capital
            # stays the hard constraint (never breach the margin budget); this
            # only surfaces the shortfall so it isn't mistaken for a sizing
            # bug when it is actually "not enough capital to reach that DV01".
            _achieved_dv01_k = max(_buy_dv01, _sell_dv01) if (_buy_dv01 > 0 and _sell_dv01 > 0) else (_buy_dv01 + _sell_dv01)
            if _dv01_budget_k > 1e-6 and _achieved_dv01_k < _dv01_budget_k * 0.99:
                _achieved_dv01_after = pd.to_numeric(df_scored['DV01_k'], errors='coerce')
                _buy_dv01_after = _achieved_dv01_after[_buy_mask].sum() if _buy_mask.any() else 0.0
                _sell_dv01_after = _achieved_dv01_after[_sell_mask].sum() if _sell_mask.any() else 0.0
                _achieved_dv01_k = max(_buy_dv01_after, _sell_dv01_after) if (_buy_dv01_after > 0 and _sell_dv01_after > 0) else (_buy_dv01_after + _sell_dv01_after)
            _dv01_shortfall_pct = (
                max(0.0, 1.0 - _achieved_dv01_k / _dv01_budget_k) if _dv01_budget_k > 1e-6 else 0.0
            )

            # Post-run summary as a KPI tile row (same numbers as before). A DV01
            # shortfall shows on the DV01 tile as a WARN badge with the reason.
            _short = _dv01_shortfall_pct > 0.01
            _short_badge = html.Span(f"{_dv01_shortfall_pct:.0%} short", style={
                'fontFamily': 'var(--font-mono)', 'fontSize': '10px', 'fontWeight': '600',
                'letterSpacing': '0.06em', 'textTransform': 'uppercase', 'color': THEME['warning'],
                'border': f"1px solid {THEME['warning']}", 'borderRadius': '2px', 'padding': '0 5px',
                'marginLeft': '8px', 'verticalAlign': '3px'}) if _short else None
            financing_summary = [kpi_row([
                {'label': 'Existing Positions', 'value': f'{_held_count} held', 'sub': 'resized with this run'},
                {'label': 'Total Capital', 'value': f'{total_capital_mm:,.1f}', 'sub': 'MM'},
                {'label': 'DV01 Budget' if not _short else 'DV01 Achieved / Budget',
                 'value': (f'{_achieved_dv01_k / 1000.0:,.3f}' if _short else f'{total_dv01_budget:,.3f}'),
                 'color': THEME['warning'] if _short else None, 'badge': _short_badge,
                 'sub': (f'of {total_dv01_budget:,.3f} MM/bp target — capital-constrained, not a sizing error'
                         if _short else 'MM CNY/bp')},
                {'label': 'Gross Leg Notional', 'value': f'{_gross_notional_mm:,.1f}', 'sub': 'MM'},
                {'label': 'Capital at Full Notional', 'value': f'{_capital_without_repo_mm:,.1f}', 'sub': 'MM, netted'},
                {'label': 'TRS Margin Used', 'value': f'{_capital_with_repo_mm:,.1f}', 'sub': 'MM, netted'},
                {'label': 'Gross Leverage', 'value': f'{_gross_leverage:.1f}x'},
            ])]

            # Breakeven (3m): only the Candidates scan computes it, so every row built from
            # the pool / saved book arrived without one and the b/e column was empty. Fill
            # missing values from the snapshot with the scan's rule (get_breakeven_3m_bp);
            # scanned rows that already carry one keep it.
            if 'breakeven_3m' not in df_scored.columns:
                df_scored['breakeven_3m'] = np.nan
            _be_have = pd.to_numeric(df_scored['breakeven_3m'], errors='coerce')
            df_scored['breakeven_3m'] = _be_have
            for _i in df_scored.index[_be_have.isna()]:
                _be = get_breakeven_3m_bp(
                    str(df_scored.at[_i, 'spread_type']), str(df_scored.at[_i, 'ID']),
                    str(df_scored.at[_i, 'direction']) if 'direction' in df_scored.columns else '')
                if _be is not None:
                    df_scored.at[_i, 'breakeven_3m'] = _be

            # Core (TenorSpread) names with saved params: derive Stop/Target from
            # those params (stop_z / exit_z) instead of the generic scan formula.
            # Mean-reverting names only; others keep the generic values.
            if 'stop_loss' in df_scored.columns and 'profit_target' in df_scored.columns:
                for _i in df_scored.index[df_scored['spread_type'].astype(str).eq('TenorSpread')]:
                    _cid = str(df_scored.at[_i, 'ID'])
                    if not has_saved_state('TenorSpread', _cid):
                        continue
                    try:
                        _st = mr_stop_target_bp(_cid)
                    except Exception:
                        _st = None
                    if _st is not None:
                        df_scored.at[_i, 'stop_loss'] = round(_st[0], 4)
                        df_scored.at[_i, 'profit_target'] = round(_st[1], 4)

            # Build downstream payload after leg + ratio enrichment so later
            # stages (Summary/Backtest/etc.) receive the ratio field.
            df_nonzero = df_scored[df_scored['weight'] > 0.0001].copy()
            optimized_results = df_nonzero.to_dict('records')

            display_cols = [
                'ID', 'Leg1', 'Leg2', 'Leg3', 'ratio_v2_v1', 'ratio_v3_v1', 'style', 'direction',
                'Zscore', 'spread', 'mean', 'vol',
                'carry_roll', 'breakeven_3m', 'stop_loss', 'profit_target',
                'seasonal_edge_bps',
                'weight', 'risk_contribution', 'notional_mm', 'margin_mm', 'DV01_k',
            ]
            available_cols = [c for c in display_cols if c in df_scored.columns]
            df_display = df_scored[available_cols].copy()

            # Saved positions with an executed volume_mm are held, not purely
            # new -- they now share the same risk-parity solve as every other
            # row (their size can move to keep the whole book balanced), but
            # the table still marks them so a resize reads as "rebalanced
            # holding", not "brand-new trade".
            if {'spread_type', 'ID'}.issubset(df_scored.columns):
                _held_mask = pd.Series(
                    list(zip(df_scored['spread_type'].astype(str), df_scored['ID'].astype(str))),
                    index=df_scored.index,
                ).isin(existing_position_keys)
            else:
                _held_mask = pd.Series(False, index=df_scored.index)

            # Render the human-readable display_key() label (matches the
            # Candidate Instruments table), not the raw ticker -- the raw ID
            # stays untouched in df_scored/optimized_results, which is what
            # downstream risk, allocation, and persistence code consumes.
            if 'ID' in df_display.columns and 'spread_type' in df_scored.columns:
                df_display['ID'] = [
                    display_key(stype, ident)
                    for stype, ident in zip(
                        df_scored.loc[df_display.index, 'spread_type'].astype(str),
                        df_scored.loc[df_display.index, 'ID'].astype(str),
                    )
                ]
            elif 'ID' in df_display.columns:
                df_display['ID'] = df_scored.loc[df_display.index, 'ID'].astype(str).to_numpy()

            if 'style' in df_display.columns:
                def _style_to_regime_label(value):
                    style_value = str(value).strip().lower()
                    if style_value in {'meanreversion', 'mean_reverting'}:
                        return 'mean-reverting'
                    if style_value in {'trend', 'trendfollowing', 'carry', 'mixed', 'eventdriven'}:
                        return 'momentum'
                    return value

                df_display['style'] = df_display['style'].map(_style_to_regime_label)

            for col in df_display.columns:
                # Display precision: 1 decimal everywhere except weight, a
                # 0-1 fraction that would collapse to 0.0/0.1 at 1 decimal.
                if col == 'weight':
                    df_display[col] = df_display[col].round(4)
                elif col == 'Zscore':
                    df_display[col] = df_display[col].round(2)
                elif col in ('ratio_v2_v1', 'ratio_v3_v1'):
                    # hedge ratios drive leg volumes: 1.459 / 0.245, not "1.5" / "0.2"
                    df_display[col] = df_display[col].round(3)
                elif df_display[col].dtype in ['float64', 'float32']:
                    df_display[col] = df_display[col].round(1)

            # Notional is signed by direction (BUY +, SELL -), the same convention as
            # Summary > Books and the Risk tab; TOTAL below is therefore the net.
            if 'notional_mm' in df_display.columns:
                _n_sign = (
                    df_display['direction'].astype(str).str.strip().str.upper().isin(['SELL', 'SHORT']).map({True: -1.0, False: 1.0})
                    if 'direction' in df_display.columns else 1.0
                )
                df_display['notional_mm'] = (pd.to_numeric(df_display['notional_mm'], errors='coerce').abs() * _n_sign).round(1)

            if 'carry_roll' in df_display.columns and 'direction' in df_display.columns:
                _sell = df_display['direction'].astype(str).str.strip().str.upper().eq('SELL')
                df_display.loc[_sell, 'carry_roll'] = (
                    pd.to_numeric(df_display.loc[_sell, 'carry_roll'], errors='coerce')
                    .multiply(-1).round(1)
                )
                # SELL slopes/flies earn the stored SELL carry series, not just -BUY (the TRS spread
                # is charged on every leg); same figure as Books > Alpha.
                for _i in df_display.index[_sell]:
                    _cr_pos = get_carry_roll_3m_bp(
                        str(df_display.at[_i, 'spread_type']) if 'spread_type' in df_display.columns else str(df_scored.at[_i, 'spread_type']),
                        str(df_display.at[_i, 'ID']), 'SELL')
                    if _cr_pos is not None:
                        df_display.at[_i, 'carry_roll'] = round(_cr_pos, 1)

            # Stop / Target are saved and scored as DISTANCES (bp) from entry; the table shows them as LEVELS
            # (same units as the spread column, measured from today's spread) so they sit on the right side:
            # BUY profits when the spread falls (stop above, target below), SELL the reverse. A trade with no
            # direction yet is treated as a BUY, as the Books table does.
            if {'spread', 'stop_loss', 'profit_target'}.issubset(df_display.columns):
                _sp_l = pd.to_numeric(df_display['spread'], errors='coerce')
                _sell_l = (df_display['direction'].astype(str).str.strip().str.upper().isin(['SELL', 'SHORT'])
                           if 'direction' in df_display.columns else pd.Series(False, index=df_display.index))
                _sgn_l = _sell_l.map({True: -1.0, False: 1.0}).astype(float)
                _sl_d = pd.to_numeric(df_display['stop_loss'], errors='coerce')
                _tp_d = pd.to_numeric(df_display['profit_target'], errors='coerce')
                df_display['stop_loss'] = (_sp_l + _sgn_l * _sl_d).round(1)
                df_display['profit_target'] = (_sp_l - _sgn_l * _tp_d).round(1)

            # Mark held rows (a saved position being resized, not a brand-new
            # trade) in the ID column, then remember their row_index within
            # df_display for styling before the TOTAL row is appended below
            # (df_display's positional order equals df_scored's here, so a
            # 0-based enumerate lines up with the table's eventual row_index).
            _held_row_indices = [i for i, keep in enumerate(_held_mask.to_numpy()) if keep]
            if 'ID' in df_display.columns and _held_row_indices:
                _held_display_idx = df_display.index[_held_row_indices]
                df_display.loc[_held_display_idx, 'ID'] = df_display.loc[_held_display_idx, 'ID'].astype(str) + '  [HELD]'

            summary_row: dict = {c: "" for c in df_display.columns}
            summary_row['ID'] = 'TOTAL'
            for col, decimals in [('weight', 4), ('risk_contribution', 1), ('notional_mm', 0), ('margin_mm', 1)]:
                if col in df_display.columns:
                    total = df_display[col].sum()
                    summary_row[col] = round(total, decimals)
            # DV01_k TOTAL: single-side (larger of BUY / SELL) to match budget constraint
            if 'DV01_k' in df_display.columns:
                _dir_s = df_display['direction'].astype(str).str.strip().str.upper() if 'direction' in df_display.columns else pd.Series('BUY', index=df_display.index)
                _ss_buy  = pd.to_numeric(df_display.loc[_dir_s.eq('BUY'),  'DV01_k'], errors='coerce').sum()
                _ss_sell = pd.to_numeric(df_display.loc[_dir_s.eq('SELL'), 'DV01_k'], errors='coerce').sum()
                summary_row['DV01_k'] = round(max(_ss_buy, _ss_sell), 1)
            # Margin TOTAL above is the sum of each trade's standalone margin. The
            # Total Capital limit is checked against the NETTED TRS margin (Step H:
            # legs on the same bond offset across trades), so show that as its own row.
            netted_row: dict = {c: "" for c in df_display.columns}
            netted_row['ID'] = f"NETTED (limit {total_capital_mm:,.0f})"
            if 'margin_mm' in df_display.columns:
                netted_row['margin_mm'] = round(float(_capital_with_repo_mm), 1)
            df_display = pd.concat([df_display, pd.DataFrame([summary_row, netted_row])], ignore_index=True)

            # Colors mirror guide/AlphaPortfolio.jsx STEP3_ROWS table:
            # translucent pill badges for regime/direction, sign-colored data cells.
            _GREEN, _RED = POS, NEG
            conditional_style = [
                {'if': {'filter_query': '{style} = "momentum"', 'column_id': 'style'},
                 'backgroundColor': 'rgba(224,162,60,0.15)', 'color': THEME['accent'], 'fontWeight': '600'},
                {'if': {'filter_query': '{style} = "mean-reverting"', 'column_id': 'style'},
                 'backgroundColor': 'rgba(34,211,238,0.12)', 'color': THEME['cyan'], 'fontWeight': '600'},

                {'if': {'filter_query': '{direction} = "BUY"', 'column_id': 'direction'},
                 'backgroundColor': 'rgba(65,176,120,0.18)', 'color': _GREEN, 'fontWeight': '700'},
                {'if': {'filter_query': '{direction} = "SELL"', 'column_id': 'direction'},
                 'backgroundColor': 'rgba(213,107,107,0.18)', 'color': _RED, 'fontWeight': '700'},

                {'if': {'filter_query': '{Zscore} > 0', 'column_id': 'Zscore'}, 'color': _GREEN, 'fontWeight': '600'},
                {'if': {'filter_query': '{Zscore} < 0', 'column_id': 'Zscore'}, 'color': _RED, 'fontWeight': '600'},

                {'if': {'filter_query': '{carry_roll} >= 0', 'column_id': 'carry_roll'}, 'color': _GREEN},
                {'if': {'filter_query': '{carry_roll} < 0', 'column_id': 'carry_roll'}, 'color': _RED},

                {'if': {'column_id': 'stop_loss'}, 'color': _RED},
                {'if': {'column_id': 'profit_target'}, 'color': _GREEN},
                {'if': {'column_id': 'score'}, 'fontWeight': '600'},
            ]

            total_row_idx = len(df_display) - 2      # TOTAL, then the NETTED margin row
            netted_row_idx = len(df_display) - 1
            conditional_style += [
                {'if': {'row_index': 'odd'}, 'backgroundColor': 'rgba(255,255,255,0.015)'},
                {'if': {'row_index': total_row_idx}, 'fontWeight': 'bold', 'borderTop': f'1px solid {THEME["accent"]}'},
                {'if': {'row_index': netted_row_idx}, 'fontWeight': 'bold', 'color': THEME['accent']},
                {'if': {'column_id': 'ID'}, 'whiteSpace': 'pre-line', 'lineHeight': '1.35', 'minWidth': '170px'},
            ]
            # Held rows are full participants in this run's risk-parity solve
            # (their size can move), just tagged [HELD] in the ID column so a
            # rebalanced holding doesn't read as a brand-new trade.
            conditional_style += [
                {'if': {'row_index': idx}, 'fontStyle': 'italic'}
                for idx in _held_row_indices
            ]

            _port_col_labels = {
                'Leg1': 'leg 1', 'Leg2': 'leg 2', 'Leg3': 'leg 3', 'style': 'style',
                'ratio_v2_v1': 'Ratio (V2/V1)', 'ratio_v3_v1': 'Ratio (V3/V1)',
                'Zscore': 'z-score', 'spread': 'spread(bp)', 'mean': 'mean(bp)',
                'vol': 'vol(bp)',
                'carry_roll': 'CR(3m)', 'breakeven_3m': 'b/e(3m)',
                'stop_loss': 'stop(bp)', 'profit_target': 'target(bp)',
                'seasonal_edge_bps': 'seas.edge', 'score': 'score',
                'weight': 'weight', 'risk_contribution': 'RC (%)',
                'notional_mm': 'NOTIONAL (MM)',
                'margin_mm': 'Margin (MM)', 'DV01_k': 'DV01(k)',
                'direction': 'DIR',
            }

            # Content-aware widths: estimate each column width from the longest
            # value (including header), then clamp to a practical range.
            _col_width_styles = []
            for _c in df_display.columns:
                _hdr = str(_port_col_labels.get(_c, _c))
                _vals = df_display[_c].fillna('').astype(str)
                _max_chars = max([len(_hdr)] + [len(v) for v in _vals.tolist()])
                _px = min(max(72, _max_chars * 8 + 24), 360)
                _col_width_styles.append({
                    'if': {'column_id': _c},
                    'minWidth': f'{_px}px',
                    'width': f'{_px}px',
                    'maxWidth': f'{_px}px',
                })

            def _scored_col(col_id, name):
                # Display formats only; records (and the download) keep raw values.
                col = {'name': name, 'id': col_id}
                if col_id == 'weight':      # 0.1820 -> 18.2%
                    col.update(type='numeric', format=Format(precision=1, scheme=Scheme.percentage))
                elif col_id == 'Zscore':    # always 2 dp
                    col.update(type='numeric', format=Format(precision=2, scheme=Scheme.fixed))
                return col

            table = dash_table.DataTable(
                id='alpha-scored-table',
                columns=[_scored_col(c, _port_col_labels.get(c, c)) for c in df_display.columns],
                data=df_display.to_dict('records'),
                style_table={'backgroundColor': 'transparent', 'minWidth': 'max-content'},
                style_header={'backgroundColor': 'var(--surface-panel)', 'color': THEME['text_sub'],
                              'fontWeight': '600', 'textAlign': 'left', 'border': 'none',
                              'borderBottom': '1px solid var(--border-strong)', 'fontSize': '10px',
                              'textTransform': 'uppercase', 'letterSpacing': '0.05em', 'position': 'sticky', 'top': '0'},
                style_cell={'backgroundColor': 'transparent', 'color': THEME['text_main'], 'textAlign': 'left',
                            'padding': '6px 8px', 'fontSize': '11px', 'border': 'none',
                            'borderBottom': '1px solid rgba(255,255,255,0.04)',
                            'whiteSpace': 'nowrap'},
                style_data_conditional=conditional_style + _col_width_styles,
                sort_action='native', page_size=len(df_display), fill_width=False,
            )
            table = html.Div(
                table,
                style={'overflowX': 'auto', 'overflowY': 'hidden', 'width': '100%', 'maxWidth': '100%'},
            )

            # Slim 4-metric result strip (top of the summary block, between the config bar and the blotter)
            _dir_u = df_display['direction'].astype(str).str.strip().str.upper() if 'direction' in df_display.columns else pd.Series('', index=df_display.index)
            _dv_k = pd.to_numeric(df_display['DV01_k'], errors='coerce').fillna(0.0) if 'DV01_k' in df_display.columns else pd.Series(0.0, index=df_display.index)
            _net_dv01_k = float(_dv_k[_dir_u.eq('BUY')].sum() - _dv_k[_dir_u.isin(['SELL', 'SHORT'])].sum())
            _cr_u = pd.to_numeric(df_display['carry_roll'], errors='coerce').fillna(0.0) if 'carry_roll' in df_display.columns else pd.Series(0.0, index=df_display.index)
            _est_carry_k = float((_cr_u * _dv_k).sum())      # bp (3m) x k CNY/bp = k CNY over 3m
            _util = _capital_with_repo_mm / total_capital if total_capital else 0.0
            _util_color = THEME['warning'] if _util > 0.95 else None
            result_strip = kpi_row([
                {'label': 'Total Margin', 'value': f'{_capital_with_repo_mm:,.1f}', 'sub': f'MM of {total_capital:,.1f} MM, netted'},
                {'label': 'Utilization', 'value': f'{_util:.1%}', 'color': _util_color},
                {'label': 'Net DV01', 'value': f'{_net_dv01_k:+,.1f}k',
                 'sub': f'BUY {_dv_k[_dir_u.eq("BUY")].sum():,.1f}k / SELL {_dv_k[_dir_u.isin(["SELL", "SHORT"])].sum():,.1f}k'},
                {'label': 'Est. Carry (3m)', 'value': f'{_est_carry_k:+,.1f}k', 'color': THEME['positive'] if _est_carry_k >= 0 else THEME['negative'],
                 'sub': 'CNY, CR(3m) x DV01'},
            ])

            summary = html.Div([
                result_strip,
                html.Div([
                    html.Div([html.Strong("Total Trades: ", style={'color': THEME['text_sub']}), html.Span(f"{len(df_scored)}", style={'color': THEME['text_main']})], style={'marginRight': '30px'}),
                    html.Div([html.Strong("Margin Budget: ", style={'color': THEME['text_sub']}), html.Span(f"{total_capital:.1f} MM CNY", style={'color': THEME['text_main']})], style={'marginRight': '30px'}),
                    html.Div([html.Strong("DV01 Budget: ", style={'color': THEME['text_sub']}), html.Span(f"{total_dv01_budget:.1f} MM CNY", style={'color': THEME['text_main']})], style={'marginRight': '30px'}),
                    html.Div([html.Strong("TRS Margin Used (Netted): ", style={'color': THEME['text_sub']}), html.Span(f"{_capital_with_repo_mm:.2f} / {total_capital:.1f} MM CNY", style={'color': THEME['text_main']})], style={'marginRight': '30px'}),
                    html.Div([html.Strong("Avg Score: ", style={'color': THEME['text_sub']}), html.Span(f"{df_scored['score'].mean():.3f}", style={'color': THEME['text_main']})], style={'marginRight': '30px'}),
                    html.Div([html.Strong("Risk Parity: ", style={'color': THEME['text_sub']}), html.Span(f"σ(RC)={df_scored['risk_contribution'].std():.3f}" if 'risk_contribution' in df_scored.columns else "N/A", style={'color': THEME['text_main']})], style={'marginRight': '30px'}),
                    html.Div([html.Strong("BUY/SELL: ", style={'color': THEME['text_sub']}), html.Span(f"{(df_scored['direction'] == 'BUY').sum()} / {(df_scored['direction'] == 'SELL').sum()}" if 'direction' in df_scored.columns else "N/A", style={'color': THEME['text_main']})]),
                ], style={'display': 'flex', 'flexWrap': 'wrap', 'marginBottom': '15px'}),
                html.Div([
                    html.Strong("By Regime: ", style={'color': THEME['text_sub']}),
                    html.Span(
                        " | ".join([f"{style}: {count}" for style, count in
                                    df_display.loc[df_display['style'].astype(str).ne(''), 'style'].value_counts(dropna=False).items()])
                        if 'style' in df_display.columns else "",
                        style={'color': THEME['text_main'], 'fontSize': '12px'},
                    ),
                ]),
            ])

            risk_chart = html.Div()
            if 'risk_contribution' in df_scored.columns and 'weight' in df_scored.columns:
                fig = go.Figure()
                df_chart = df_scored.nlargest(15, 'weight')[['ID', 'weight', 'risk_contribution']].copy()
                fig.add_trace(go.Bar(x=df_chart['ID'], y=df_chart['weight'] * 100, name='Weight (%)', marker_color=THEME['accent'], yaxis='y'))
                fig.add_trace(go.Bar(x=df_chart['ID'], y=df_chart['risk_contribution'], name='Risk Contribution (%)', marker_color=THEME['success'], yaxis='y'))
                fig.update_layout(
                    title={'text': 'Portfolio Allocation: Weights vs Risk Contributions', 'font': {'size': 14, 'color': THEME['text_main']}},
                    xaxis={'title': 'Trade ID', 'tickangle': -45, 'color': THEME['text_main']},
                    yaxis={'title': 'Percentage (%)', 'color': THEME['text_main']},
                    barmode='group', template=THEME['chart_template'],
                    paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
                    height=400, margin={'l': 60, 'r': 20, 't': 50, 'b': 100},
                    legend={'orientation': 'h', 'y': 1.1, 'x': 0.5, 'xanchor': 'center'},
                )
                risk_chart = dcc.Graph(figure=fig, config={'displayModeBar': False})

            export_payload = {
                'columns': _port_col_labels,
                'records': df_display.to_dict('records'),
            }
            return table, risk_chart, summary, optimized_results, export_payload, financing_summary

        except Exception as e:
            import traceback
            error_msg = f"Error in portfolio optimization: {str(e) or type(e).__name__}"
            print(f"[ERROR] {error_msg}")
            print(traceback.format_exc())
            return (
                html.Div(error_msg, style={
                    'color': THEME['warning'], 'padding': '10px 14px', 'margin': '10px 16px',
                    'border': f"1px solid {THEME['warning']}", 'borderRadius': '4px',
                    'backgroundColor': 'rgba(224,162,60,0.08)', 'fontWeight': '600',
                }),
                html.Div(),
                html.Div(f"Details: {str(e)[:100]}", style={'color': THEME['warning'], 'fontSize': '11px'}),
                [],
                None,
                html.Div(),
            )

    # ── Add to Portfolio (Alpha Book Summary snapshot) ─────────────────────
    @app.callback(
        Output('alpha-add-to-portfolio-status', 'children'),
        Input('alpha-add-to-portfolio-btn', 'n_clicks'),
        State('alpha-optimized-weights', 'data'),
        prevent_initial_call=True,
    )
    def add_alpha_to_portfolio(n_clicks, optimized_results):
        if not n_clicks:
            return no_update
        try:
            if not optimized_results:
                return html.Div(ui_status("warn", "Run analysis first — no results to add."),
                                 style={'color': THEME['warning'], 'fontWeight': '600'})

            df_scored = pd.DataFrame(optimized_results)
            import pathlib as _pl
            _pl.Path(_SUMMARY_ALPHA_PARQUET).parent.mkdir(parents=True, exist_ok=True)
            _save_cols = [
                c for c in [
                    'ID', 'spread_type', 'category', 'style', 'direction',
                    'Leg1', 'Leg2', 'Leg3', 'ratio_v2_v1', 'ratio_v3_v1',
                    'Zscore', 'spread', 'carry_roll', 'breakeven_3m', 'vol', 'halflife',
                    'stop_loss', 'profit_target',
                    'notional_mm', 'margin_mm', '_duration', 'DV01_k', 'weight', 'risk_contribution',
                    '_bond_margin_rate', '_swap_margin_rate',
                ] if c in df_scored.columns
            ]
            _snap = df_scored[_save_cols].copy()
            _snap['_timestamp'] = datetime.now().isoformat()
            # Upsert by (spread_type, ID): keeps prior trades that aren't in this run,
            # replaces values for trades that re-appear, adds genuinely new trades.
            _id_cols = [c for c in ('spread_type', 'ID') if c in _snap.columns] or ['ID']
            merged = _upsert_snapshot(_snap, _SUMMARY_ALPHA_PARQUET, _id_cols)
            print(f"Alpha snapshot merged: {_SUMMARY_ALPHA_PARQUET} ({len(merged)} rows after upsert)")
            return html.Div(ui_status("ok", f"Added to Portfolio Summary ({len(_snap)} rows)"),
                             style={'color': THEME['success'], 'fontWeight': '700'})
        except Exception as e:
            import traceback
            traceback.print_exc()
            return html.Div(ui_status("error", f"Error adding to portfolio: {e}"), style={'color': THEME['warning'], 'fontWeight': '600'})

    @app.callback(
        Output('alpha-portfolio-download', 'data'),
        Input('alpha-download-portfolio-btn', 'n_clicks'),
        State('alpha-portfolio-export-store', 'data'),
        prevent_initial_call=True,
    )
    def download_portfolio_table(n_clicks, export_payload):
        if not n_clicks or not export_payload or not export_payload.get('records'):
            raise PreventUpdate

        df_export = pd.DataFrame(export_payload['records'])
        column_labels = export_payload.get('columns', {})
        df_export = df_export.rename(columns=column_labels)
        filename = f"alpha_portfolio_allocation_{datetime.now():%Y%m%d_%H%M%S}.csv"
        return dcc.send_data_frame(df_export.to_csv, filename, index=False)
