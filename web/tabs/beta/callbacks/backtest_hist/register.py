# -*- coding: utf-8 -*-
"""Dash callback registration for the Backtest tab. Thin wrapper: all
orchestration logic lives in orchestrator.py (no Dash import there), all
chart/table construction lives in _figures.py — this module only wires Input/
Output/State and translates orchestrator exceptions into the same
user-facing error figures the original single-file callback produced."""

from __future__ import annotations

import traceback

import pandas as pd
import dash
from dash import dcc, html
from dash.dependencies import Input, Output, State

from multiasset.config import RiskModelConfig
from ...data import THEME
from ._ui_callbacks import register_ui_callbacks
from .orchestrator import run_historical_allocation, NoSignalsAvailable, BacktestInputError
from ._figures import (
    empty_figure, error_figure, warning_figure,
    build_allocation_figure, build_pnl_figure, build_metrics_kpis, build_holdings_table,
)
from web.tabs.ui.components import status as ui_status


def register_backtest_hist_callbacks(app):
    """Register historical-allocation backtest callbacks."""

    register_ui_callbacks(app)

    # 5. Historical Analysis (Backtest Tab) - Correlation-Based Strategy
    @app.callback(
        [Output('historical-allocation-chart', 'figure'),
         Output('pnl-attribution-chart', 'figure'),
         Output('performance-metrics-container', 'children'),
         Output('asset-changes-container', 'children'),
         Output('backtest-results-store', 'data')],
        [Input('run-history-button', 'n_clicks')],
        [State('backtest-capital-input', 'value'),
         State('backtest-capital-unit', 'value'),
         State('history-date-range', 'start_date'),
         State('history-date-range', 'end_date'),
         State('backtest-corr-lookback', 'value'),
         State('backtest-top-pairs', 'value'),
         State('backtest-alloc-mode', 'value')]
    )
    def update_historical_allocation(n_clicks, total_capital, capital_unit, start_date, end_date,
                                     corr_lookback, top_pairs, alloc_mode):
        if n_clicks == 0:
            fig = empty_figure()
            return fig, fig, None, None, None

        # Refresh factor-rates.pkl incrementally before backtesting so that
        # any data gap since the last "Predict" run is filled automatically.
        try:
            from multiasset.factor_backtest import update_factor_rates
            from settings.paths import DIR_INPUT
            _, n_new = update_factor_rates(DIR_INPUT)
            if n_new:
                print(f"Portfolio backtest: factor-rates.pkl +{n_new} new day(s) appended")
        except Exception as ufr_exc:
            print(f"Warning: factor-rates incremental update failed: {ufr_exc}")

        try:
            result = run_historical_allocation(
                total_capital, capital_unit, start_date, end_date,
                corr_lookback, top_pairs, alloc_mode,
            )
        except NoSignalsAvailable as e:
            unavail_fig = warning_figure(
                "Factor Model Scaling — no signals available",
                str(e) + "<br>Run the Individual Factors backtest first to generate signals.",
            )
            return unavail_fig, unavail_fig, None, html.Div(
                "Factor Model Scaling needs factor signals — run the Individual Factors "
                "backtest to populate factor-backtest.pkl, then retry.",
                style={'color': THEME['warning'], 'padding': '20px', 'textAlign': 'center'},
            ), None
        except BacktestInputError as e:
            err_fig = warning_figure(e.fig_title, themed=e.themed)
            div_style = ({'color': THEME['warning'], 'padding': '20px', 'textAlign': 'center'}
                        if e.themed else {'color': THEME['warning']})
            return err_fig, err_fig, None, html.Div(e.div_message, style=div_style), None
        except Exception as e:
            traceback.print_exc()
            err_fig = error_figure(str(e))
            return err_fig, err_fig, None, html.Div(f"Error: {str(e)}", style={'color': THEME['danger']}), None

        _alloc_df = result.get('df_alloc_daily')
        if _alloc_df is None or _alloc_df.empty:
            _alloc_df = result['df_history']
        fig_alloc = build_allocation_figure(
            _alloc_df, set(result['all_assets_ever']) | (set(_alloc_df.columns) - {'Date'}),
            result['display_start'], result['display_end'],
        )
        # Futures / swap overlay legs have their own P&L columns; chart them too,
        # but keep them out of all_assets_ever (that list becomes the saved asset pool).
        _ov = result.get('duration_overlay')
        _pnl_assets = (list(result['all_assets_ever']) + list(_ov.deriv_pnl.columns)
                       if _ov is not None else result['all_assets_ever'])
        fig_pnl = build_pnl_figure(
            result['df_pnl'], _pnl_assets,
            result['display_start'], result['display_end'],
            nav_series=result['nav_series'], nav_net_series=result['nav_net_series'],
        )
        metrics_table = build_metrics_kpis(result['metrics']) if result['metrics'] is not None else None
        asset_changes_table = build_holdings_table(result['asset_holdings_rows'])

        # Surface factors that were selected but held no sleeve — a factor
        # added to the pool without a saved FactorModel run in the
        # Individual Factors tab is otherwise silently dropped (contributes
        # zero weight) and the run looks unchanged from before it was added.
        unreplicated = result.get('unreplicated_factors') or []
        if unreplicated:
            warning_banner = html.Div(
                ui_status("warn", f"No saved FactorModel signal for: {', '.join(unreplicated)} — "
                f"these factors contributed no sleeve to this run. Run + Save "
                f"them in the Individual Factors tab first."),
                style={'color': THEME['warning'], 'padding': '10px', 'marginBottom': '10px',
                       'border': f"1px solid {THEME['warning']}", 'borderRadius': '4px'},
            )
            asset_changes_table = html.Div([warning_banner, asset_changes_table])

        # Near-duplicate factors: informational only - nothing is filtered; the risk parity makes them
        # share one risk budget, so they add a sleeve and turnover but little diversification.
        collinear = result.get('collinear_pairs') or []
        if collinear:
            info_banner = html.Div(
                f"ℹ️ Near-duplicate factors in this pool (|correlation| ≥ {RiskModelConfig.COLLINEAR_WARN_CORR:.2f} in at least half the months): "
                + ", ".join(f"{d['a']} / {d['b']} ({d['pct_months']:.0f}% of months)" for d in collinear)
                + ". They share one risk budget in the risk parity; consider dropping one if you want fewer sleeves.",
                style={'color': THEME['text_sub'], 'padding': '10px', 'marginBottom': '10px',
                       'border': f"1px solid {THEME['text_sub']}", 'borderRadius': '4px'},
            )
            asset_changes_table = html.Div([info_banner, asset_changes_table])

        return fig_alloc, fig_pnl, metrics_table, asset_changes_table, result['results_payload']

    # 6. Save Result — persist the last run so the beta+alpha combination
    # panel (web/tabs/risk/books/combination_callbacks.py) reads a fixed,
    # known beta result via multiasset.storage.load_last_backtest_result
    # instead of nothing (that panel never re-runs this backtest itself).
    @app.callback(
        Output('save-history-backtest-status', 'children'),
        Input('save-history-backtest-button', 'n_clicks'),
        State('backtest-results-store', 'data'),
        prevent_initial_call=True,
    )
    def save_historical_backtest_result(n_clicks, results_payload):
        if not n_clicks:
            return ""
        if not results_payload or 'equity_series' not in results_payload:
            return "Run the historical analysis first — nothing to save."
        try:
            from multiasset.storage import save_backtest_result, describe_last_save
            save_backtest_result(
                equity_series=results_payload['equity_series'],
                sharpe=results_payload.get('sharpe', 0.0),
                annualized_return=results_payload.get('annualized_return', 0.0),
                max_drawdown=results_payload.get('max_drawdown', 0.0),
                asset_pool=results_payload.get('asset_pool', []),
                total_capital=results_payload.get('total_capital', 0.0),
                start_date=results_payload.get('start_date'),
                end_date=results_payload.get('end_date'),
                cash_benchmark=results_payload.get('cash_benchmark'),
                alloc_mode=results_payload.get('alloc_mode'),
            )
            return ui_status("ok", f"Saved at {pd.Timestamp.now().strftime('%H:%M:%S')} — {describe_last_save()}")
        except Exception as e:
            traceback.print_exc()
            return ui_status("warn", f"Save failed: {e}")

    # 7. Download Data — month-end cumulative P&L and position (million CNY), one sheet each,
    # Total column first, then one column per asset.
    @app.callback(
        Output('history-data-download', 'data'),
        Input('download-history-data-button', 'n_clicks'),
        State('backtest-results-store', 'data'),
        prevent_initial_call=True,
    )
    def download_historical_backtest_data(n_clicks, results_payload):
        export = (results_payload or {}).get('monthly_export')
        if not n_clicks or not export:
            return dash.no_update

        def _write(buf):
            with pd.ExcelWriter(buf, engine='openpyxl') as xw:
                for sheet, d in export.items():
                    df = pd.DataFrame(d['data'], index=pd.to_datetime(d['index']), columns=d['columns'])
                    df.index.name = 'Month End'
                    df.to_excel(xw, sheet_name=sheet)

        stamp = pd.Timestamp.now().strftime('%Y%m%d_%H%M')
        return dcc.send_bytes(_write, f"beta_portfolio_backtest_{stamp}.xlsx")
