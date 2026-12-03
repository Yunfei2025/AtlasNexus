# -*- coding: utf-8 -*-
"""Risk / Summary tab layout."""

from __future__ import annotations

from dash import dcc, html, dash_table
import plotly.graph_objects as go

from web.tabs.beta.data import THEME, ALLOCATION_RESULTS
from .tickets import build_exec_report_table, build_packages_table, build_tickets_table
from settings.general import DEFAULT_TOTAL_CAPITAL_BN, DEFAULT_ALPHA_MARGIN_SHARE
from web.tabs.ui.styles import POS, NEG
from web.tabs.ui.components import loading as ui_loading


_COMBO_FIELD = {'backgroundColor': THEME['bg_input'], 'border': f'1px solid {THEME["table_header"]}',
                'borderRadius': '4px', 'padding': '0 9px', 'height': '34px', 'boxSizing': 'border-box',
                'color': THEME['text_main'], 'fontSize': '13px'}
_COMBO_GROUP = {'display': 'flex', 'flexDirection': 'column', 'gap': '5px'}


def _combo_label(text):
    return html.Label(text, style={'fontSize': '10px', 'fontWeight': '600', 'letterSpacing': '.05em',
                                   'textTransform': 'uppercase', 'color': THEME['text_sub'],
                                   'whiteSpace': 'nowrap'})


def build_risk_layout():
    """Build the layout for the Risk/Summary tab.

    Structure:
    1. Combination: Beta/Alpha composition (Total = Rf + Beta + Alpha)
    2. Exposure: Risk Factor sensitivities (Heatmap)
    3. Ticket: Detailed allocation/trade list
    """

    # --- Prepare Data for Exposure ---
    heatmap_fig = go.Figure()
    vol_table = None

    if ALLOCATION_RESULTS['portfolio'] is not None and ALLOCATION_RESULTS['factor_exposures'] is not None:
        try:
            summary = ALLOCATION_RESULTS['summary']
            factor_exp = ALLOCATION_RESULTS['factor_exposures']
            factor_risk = ALLOCATION_RESULTS['factor_risk']
            portfolio = ALLOCATION_RESULTS['portfolio']

            # --- Heatmap Logic ---
            assets_with_allocation = summary[summary['Allocation (CNY)'] >= 1000].nlargest(15, 'Allocation (CNY)')
            factor_names = sorted([f for f in factor_exp['Risk Factor'].unique() if f.startswith(('IRDL', 'IRSL', 'IRCV', 'FXDL', 'CMDL', 'SPDL', 'SPSL'))])
            asset_names = assets_with_allocation['Asset'].tolist()

            sensitivity_matrix = []
            for asset_name in asset_names:
                if asset_name in portfolio.assets:
                    asset = portfolio.assets[asset_name]
                    row = [asset.factors.get(factor, 0.0) for factor in factor_names]
                    sensitivity_matrix.append(row)
                else:
                    sensitivity_matrix.append([0.0] * len(factor_names))

            if asset_names and factor_names:
                heatmap_fig = go.Figure(data=go.Heatmap(
                    z=sensitivity_matrix, x=factor_names, y=asset_names,
                    colorscale='RdBu', zmid=0, text=sensitivity_matrix,
                    texttemplate="%{text:.2f}", textfont={"size": 10}
                ))
                heatmap_fig.update_layout(
                    title=None, height=400, margin=dict(l=10, r=10, t=10, b=10),
                    xaxis_title="Risk Factor", yaxis_title="Asset",
                    template=THEME['chart_template'], paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)', font={'color': THEME['text_main']}
                )

            # --- Volatility Table Logic ---
            factor_vol_df = factor_risk[factor_risk['Risk Factor'].isin(factor_names)].copy()
            display_cols = ['Risk Factor', 'Volatility (% ann.)']
            if 'Net Exposure' in factor_vol_df.columns:
                display_cols.append('Net Exposure')
            if 'Risk Contribution (%)' in factor_vol_df.columns:
                display_cols.append('Risk Contribution (%)')
            factor_vol_df = factor_vol_df[display_cols].copy()
            factor_vol_df['Volatility (% ann.)'] = factor_vol_df['Volatility (% ann.)'].apply(lambda x: f"{x:.2f}%")
            if 'Net Exposure' in factor_vol_df.columns:
                factor_vol_df['Net Exposure'] = factor_vol_df['Net Exposure'].apply(
                    lambda x: f"{x:+.3f}"
                )
            if 'Risk Contribution (%)' in factor_vol_df.columns:
                factor_vol_df['Risk Contribution (%)'] = factor_vol_df['Risk Contribution (%)'].apply(lambda x: f"{x:.1f}%")
            factor_vol_df = factor_vol_df.sort_values('Risk Factor')

            tbl_columns = [
                {'name': 'Risk Factor', 'id': 'Risk Factor'},
                {'name': 'Vol', 'id': 'Volatility (% ann.)'},
            ]
            if 'Net Exposure' in factor_vol_df.columns:
                tbl_columns.append({'name': 'Net Exp', 'id': 'Net Exposure'})
            if 'Risk Contribution (%)' in factor_vol_df.columns:
                tbl_columns.append({'name': 'RC %', 'id': 'Risk Contribution (%)'})

            vol_table = dash_table.DataTable(
                data=factor_vol_df.to_dict('records'),
                columns=tbl_columns,
                style_cell={'textAlign': 'center', 'padding': '8px', 'fontSize': '12px',
                          'backgroundColor': THEME['table_row_odd'], 'color': THEME['text_main'], 'border': 'none'},
                style_header={'backgroundColor': THEME['table_header'], 'color': THEME['text_main'], 'fontWeight': 'bold', 'border': 'none'},
                style_data_conditional=[
                    {'if': {'row_index': 'odd'}, 'backgroundColor': THEME['bg_card']},
                    {'if': {'filter_query': '{Net Exposure} contains "-"', 'column_id': 'Net Exposure'},
                     'color': NEG},
                    {'if': {'filter_query': '{Net Exposure} contains "+"', 'column_id': 'Net Exposure'},
                     'color': POS},
                ],
                style_table={'overflowY': 'auto', 'maxHeight': '400px'}
            )

        except Exception as e:
            print(f"Error generating Risk Layout: {e}")
            heatmap_fig.update_layout(title=f"Error: {e}")
            vol_table = html.Div(f"Error generating table: {str(e)}", style={'color': THEME['danger'], 'padding': '10px'})

    # --- Book toggle pill styling helpers ---
    def book_btn_style(active: bool, accent: str):
        base = {
            'padding': '7px 18px', 'fontSize': '13px', 'fontWeight': '500',
            'cursor': 'pointer', 'border': f'1px solid {THEME["table_header"]}',
            'transition': 'all 100ms',
        }
        if active:
            base.update({'backgroundColor': THEME['bg_input'], 'color': accent, 'borderColor': accent})
        else:
            base.update({'backgroundColor': 'transparent', 'color': THEME['text_sub']})
        return base

    def col_pill_style(active: bool):
        base = {
            'display': 'inline-flex', 'alignItems': 'center', 'gap': '5px',
            'padding': '3px 9px', 'borderRadius': '20px', 'fontSize': '10px',
            'fontWeight': '600', 'letterSpacing': '.05em', 'cursor': 'pointer',
            'border': f'1px solid {THEME["table_header"]}',
        }
        if active:
            base.update({'backgroundColor': 'rgba(61,139,212,0.25)', 'color': THEME['text_main'], 'borderColor': THEME['accent']})
        else:
            base.update({'color': THEME['text_sub']})
        return base

    # --- Assemble Layout ---
    # The Books/Risk/Tickets subtab bar is rendered by the app-level
    # _make_tab_switcher; we only build the content divs here.
    return html.Div([

        # ── Books subtab ─────────────────────────────────────────────────────
        html.Div(id='summary-tab-books', children=[

        # Books has two pages of its own -- Portfolio Combination (Beta+Alpha
        # blend analytics) and Portfolio Allocation Snapshot (per-book trade
        # tables) -- switched the same way Alpha > Backtest switches
        # Individual/Portfolio: a dcc.Tabs pill bar, both pages mounted at
        # once, visibility toggled by CSS display (see
        # toggle_books_page_visibility in books/controls.py) so neither
        # page's inputs/results reset when you switch back and forth.
        dcc.Tabs(
            id='summary-books-page-tabs', value='combination',
            className='tab-container an-pill-toggle',
            children=[
                dcc.Tab(label='Portfolio Combination', value='combination',
                        className='tab an-pill-toggle', selected_className='tab an-pill-toggle an-pill-toggle--selected'),
                dcc.Tab(label='Portfolio Allocation Snapshot', value='allocation',
                        className='tab an-pill-toggle', selected_className='tab an-pill-toggle an-pill-toggle--selected'),
            ],
            style={'marginBottom': '16px', 'width': 'fit-content'},
        ),

        # 1. Combination page — full page, no collapse. Both the strip and the
        # detail body are rendered by a callback from the two books' *saved*
        # backtest results (see books/combination.py); nothing here is
        # computed at layout time.
        html.Div(id='summary-books-page-combination', children=[
        html.Div([
            html.Div([
                html.Span("Portfolio Combination", style={
                    'fontSize': '11px', 'fontWeight': '600', 'letterSpacing': '.08em',
                    'textTransform': 'uppercase', 'color': THEME['text_sub'],
                    'whiteSpace': 'nowrap', 'marginRight': '16px',
                }),
                html.Div(id='summary-combo-strip', style={'display': 'flex', 'alignItems': 'center', 'flex': '1', 'overflow': 'hidden'}),
                html.Span(html.Span(className="an-icon an-icon-refresh", style={'marginRight': 0}),
                          id='summary-combo-refresh', n_clicks=0, title="Reload saved Beta/Alpha backtests from disk",
                           style={'fontSize': '13px', 'color': THEME['text_sub'], 'marginLeft': '8px', 'flexShrink': '0',
                                  'cursor': 'pointer', 'padding': '2px 4px'}),
            ], style={'display': 'flex', 'alignItems': 'center', 'padding': '4px 0'}),

            html.Div([
                html.Hr(style={'borderColor': THEME['table_header'], 'margin': '12px 0'}),

                # --- Blend-math note: how Combined return/vol are derived. Lives
                # at the top of the panel (not inside the Combined card) since it
                # explains all three cards' numbers, not just one.
                html.Div(id='summary-combo-formula', style={
                    'fontSize': '10px', 'color': THEME['text_sub'], 'marginBottom': '14px',
                    'paddingBottom': '10px', 'borderBottom': f'1px solid {THEME["table_header"]}'}),

                # --- Controls: one aligned row of labelled fields; help text lives in the
                # tooltips (title=) and the hint line below, not under each field. Alpha's
                # margin share is NOT auto-optimised (a fixed split, so changing the window
                # changes only the measured performance, not the split itself).
                html.Div([
                    html.Div([
                        _combo_label("Total Capital (BN CNY)"),
                        dcc.Input(id='summary-combo-total-capital', type='number',
                                  value=DEFAULT_TOTAL_CAPITAL_BN, min=0.001, step=1, debounce=True,
                                  style={**_COMBO_FIELD, 'width': '120px'}),
                    ], style=_COMBO_GROUP, title="Split into beta notional (unlevered) and alpha margin."),
                    html.Div([
                        _combo_label("Alpha Margin Share (%)"),
                        dcc.Input(id='summary-combo-alpha-margin-share', type='number',
                                  value=DEFAULT_ALPHA_MARGIN_SHARE * 100, min=0, max=100, step=5, debounce=True,
                                  style={**_COMBO_FIELD, 'width': '120px'}),
                    ], style=_COMBO_GROUP,
                       title="Beta gets the rest as notional. Fixed across windows."),
                    html.Div([
                        _combo_label("Backtest Window"),
                        dcc.Dropdown(
                            id='summary-combo-window',
                            options=[{'label': '1Y', 'value': '1Y'}, {'label': '2Y', 'value': '2Y'},
                                     {'label': '5Y', 'value': '5Y'}, {'label': '10Y', 'value': '10Y'},
                                     {'label': 'Max', 'value': 'MAX'}],
                            value='MAX', clearable=False, searchable=False,
                            style={'width': '100px', 'fontSize': '13px', 'color': '#111'},
                        ),
                    ], style=_COMBO_GROUP),
                    html.Div([
                        _combo_label("Custom Dates"),
                        html.Div(
                            dcc.DatePickerRange(
                                id='summary-combo-dates', display_format='YYYY-MM-DD',
                                start_date=None, end_date=None, clearable=True,
                                start_date_placeholder_text='Start', end_date_placeholder_text='End',
                                style={'fontSize': '12px'}),
                            className='combo-dates'),
                    ], style=_COMBO_GROUP, title="Overrides the Backtest Window. Clear to go back."),
                    html.Button("Run Analysis", id='summary-combo-run', n_clicks=0,
                                style={'fontSize': '12px', 'padding': '8px 16px', 'height': '34px',
                                       'backgroundColor': THEME['bg_input'], 'color': THEME['text_main'],
                                       'border': f'1px solid {THEME["accent"]}', 'borderRadius': '4px',
                                       'cursor': 'pointer', 'whiteSpace': 'nowrap'}),
                ], style={'display': 'flex', 'alignItems': 'flex-end', 'gap': '18px',
                          'flexWrap': 'wrap', 'padding': '12px 14px', 'marginBottom': '8px',
                          'backgroundColor': THEME['bg_main'], 'borderRadius': '4px',
                          'border': f'1px solid {THEME["table_header"]}'}),
                html.Div(id='summary-combo-margin-hint',
                         style={'fontSize': '10px', 'color': THEME['text_sub'], 'marginBottom': '16px'}),


                # --- Rendered analysis: metric cards, frontier, equity curves ---
                ui_loading(id='summary-combo-loading', type='circle', color=THEME['accent'],
                            children=html.Div(id='summary-combo-body')),
            ]),
        ], style={'backgroundColor': THEME['bg_card'], 'padding': '14px 20px', 'borderRadius': '4px'}),
        ]),  # end summary-books-page-combination

        # 2. Portfolio Allocation Snapshot page — full-width Beta/Alpha toggle
        html.Div(id='summary-books-page-allocation', style={'display': 'none'}, children=[
        html.Div([
            html.Div([
                html.Span("Portfolio Allocation Snapshot",
                          style={'color': THEME['text_main'], 'fontWeight': 'bold', 'fontSize': '13px'}),
                html.Div([
                    # Book toggle pills
                    html.Div([
                        html.Button("Beta", id='summary-book-beta-btn', n_clicks=0,
                                     style=book_btn_style(True, THEME['accent'])),
                        html.Button("Alpha", id='summary-book-alpha-btn', n_clicks=0,
                                     style=book_btn_style(False, THEME['warning'])),
                    ], style={'display': 'flex'}),
                    html.Button("REFRESH", id='summary-refresh-btn', n_clicks=0,
                                style={'fontSize': '13px', 'fontWeight': 'bold', 'padding': '8px 20px',
                                       'backgroundColor': THEME['accent'],
                                       'color': THEME['bg_card'],
                                       'border': f'1px solid {THEME["accent"]}',
                                       'borderRadius': '4px', 'cursor': 'pointer'}),
                    html.Button("Delete All", id='summary-delete-all-btn', n_clicks=0,
                                style={'fontSize': '11px', 'padding': '3px 10px',
                                       'backgroundColor': THEME['bg_input'],
                                       'color': THEME['danger'],
                                       'border': f'1px solid {THEME["danger"]}',
                                       'borderRadius': '4px', 'cursor': 'pointer'}),
                    html.Span(id='summary-refresh-status',
                              style={'fontSize': '11px', 'color': THEME['text_sub'],
                                     'fontStyle': 'italic'}),
                ], style={'display': 'flex', 'alignItems': 'center', 'gap': '10px'}),
            ], style={'display': 'flex', 'justifyContent': 'space-between',
                      'alignItems': 'center', 'marginBottom': '12px', 'flexWrap': 'wrap', 'gap': '10px'}),

            # Column-visibility pills — track via dcc.Store, options depend on active book
            dcc.Store(id='summary-book-active', data='beta'),
            dcc.Store(id='summary-col-visibility', data={'open_date': False, 'volume': False}),
            dcc.Store(id='summary-beta-sort', data={'col': None, 'dir': 'asc'}),
            dcc.Store(id='summary-alpha-sort', data={'col': None, 'dir': 'asc'}),
            dcc.Store(id='summary-beta-active-date-row', data=None),
            dcc.Store(id='summary-alpha-active-date-row', data=None),
            dcc.Store(id='summary-beta-rows-store', data=[]),
            dcc.Store(id='summary-alpha-rows-store', data=[]),
            html.Div([
                html.Span("Columns", style={
                    'fontSize': '10px', 'fontWeight': '600', 'letterSpacing': '.07em',
                    'textTransform': 'uppercase', 'color': THEME['text_sub'], 'marginRight': '4px',
                }),
                html.Button("Volume", id='summary-col-pill-volume', n_clicks=0, style=col_pill_style(False)),
            ], id='summary-col-pills-row', style={'display': 'flex', 'alignItems': 'center', 'gap': '6px', 'marginBottom': '10px', 'flexWrap': 'wrap'}),

            # Single full-width table container — content swapped by book toggle
            html.Div(id='summary-beta-table-container', style={'minHeight': '60px'}),
            html.Div(id='summary-alpha-table-container', style={'minHeight': '60px', 'display': 'none'}),

        ], style={'backgroundColor': THEME['bg_card'], 'padding': '16px 20px', 'borderRadius': '4px'}),
        ]),  # end summary-books-page-allocation

        ]),  # end summary-tab-books

        # ── Risk subtab ──────────────────────────────────────────────────────
        html.Div(id='summary-tab-risk', children=[

        # Header row
        html.Div([
            html.Div("Combined Book Risk", style={
                'color': THEME['text_main'], 'fontWeight': '600', 'fontSize': '16px', 'flex': '1',
            }),
            html.Div([
                html.Span(id='risk-refresh-status', style={
                    'fontSize': '11px', 'color': THEME['text_sub'], 'fontStyle': 'italic',
                    'fontFamily': 'var(--font-mono)',
                }),
                html.Button("Refresh", id='risk-refresh-btn', n_clicks=0, style={
                    'fontSize': '11px', 'padding': '3px 10px',
                    'backgroundColor': THEME['bg_input'], 'color': THEME['text_main'],
                    'border': f'1px solid {THEME["warning"]}', 'borderRadius': '4px', 'cursor': 'pointer',
                }),
            ], style={'display': 'flex', 'alignItems': 'center', 'gap': '10px'}),
        ], style={'display': 'flex', 'justifyContent': 'space-between', 'alignItems': 'center',
                  'marginBottom': '16px'}),

        ui_loading(type='circle', color=THEME['accent'], children=[

            # ── KPI strip (4 cards) ─────────────────────────────────────────
            html.Div(id='risk-kpi-container'),

            # ── Charts: Net Position (1fr) | DV01 + Factor Risk (440px) ─────
            html.Div([
                html.Div([
                    html.Div([
                        html.Div("Position by Instrument (net / gross)", className='risk-panel-header'),
                        html.Div([
                            dcc.Dropdown(
                                id='risk-netpos-view',
                                options=[
                                    {'label': 'Net', 'value': 'net'},
                                    {'label': 'Gross (long / short)', 'value': 'gross'},
                                    {'label': 'Substitute (executable)', 'value': 'substitute'},
                                ],
                                value='net',
                                clearable=False,
                                searchable=False,
                                style={'minWidth': '190px', 'fontSize': '11px'},
                            ),
                            dcc.Dropdown(
                                id='risk-netpos-book-filter',
                                options=[
                                    {'label': 'Mixed', 'value': 'mixed'},
                                    {'label': 'Beta', 'value': 'beta'},
                                    {'label': 'Alpha', 'value': 'alpha'},
                                ],
                                value='mixed',
                                clearable=False,
                                searchable=False,
                                style={'minWidth': '120px', 'fontSize': '11px'},
                            ),
                        ], style={'display': 'flex', 'gap': '8px'}),
                    ], style={'display': 'flex', 'justifyContent': 'space-between', 'alignItems': 'center', 'gap': '10px'}),
                    html.Div([
                        html.Div([
                            html.Div(style={'width': '8px', 'height': '8px', 'borderRadius': '1px',
                                            'background': c, 'flexShrink': '0'}),
                            html.Span(l, style={'fontSize': '11px', 'color': THEME['text_sub']}),
                        ], style={'display': 'flex', 'alignItems': 'center', 'gap': '5px'})
                        for c, l in [('#3d8bd4', 'Beta only'), ('#e0a23c', 'Alpha long'),
                                     ('#d56b6b', 'Alpha short'), ('#41b078', 'Mixed long')]
                    ], style={'display': 'flex', 'gap': '18px', 'marginBottom': '10px', 'flexWrap': 'wrap'}),
                    html.Div(id='risk-netpos-container',
                             children=[html.Div("Click Refresh to load positions.",
                                                style={'color': THEME['text_sub'], 'fontStyle': 'italic',
                                                       'padding': '20px', 'textAlign': 'center'})]),
                ], className='risk-panel'),

                html.Div([
                    html.Div([
                        html.Div([
                            html.Div("DV01 Duration Ladder (MM/bp)", className='risk-panel-header'),
                            html.Div([
                                dcc.Dropdown(
                                    id='risk-dv01-view',
                                    options=[
                                        {'label': 'Net', 'value': 'net'},
                                        {'label': 'Gross', 'value': 'gross'},
                                        {'label': 'Substitute (executable)', 'value': 'substitute'},
                                    ],
                                    value='net',
                                    clearable=False,
                                    searchable=False,
                                    style={'minWidth': '170px', 'fontSize': '11px'},
                                ),
                                dcc.Dropdown(
                                    id='risk-dv01-book-filter',
                                    options=[
                                        {'label': 'Mixed', 'value': 'mixed'},
                                        {'label': 'Beta', 'value': 'beta'},
                                        {'label': 'Alpha', 'value': 'alpha'},
                                    ],
                                    value='mixed',
                                    clearable=False,
                                    searchable=False,
                                    style={'minWidth': '120px', 'fontSize': '11px'},
                                ),
                            ], style={'display': 'flex', 'gap': '8px'}),
                        ], style={'display': 'flex', 'justifyContent': 'space-between', 'alignItems': 'center', 'gap': '10px'}),
                        html.Div(id='risk-dv01-container',
                                 children=[html.Div("Click Refresh to load positions.",
                                                    style={'color': THEME['text_sub'], 'fontStyle': 'italic',
                                                           'padding': '20px', 'textAlign': 'center'})]),
                    ], className='risk-panel'),
                    html.Div([
                        html.Div("Factor Risk Attribution · stored Beta book", className='risk-panel-header'),
                        html.Div(id='risk-factor-container',
                                 children=[html.Div("Click Refresh to load exposures.",
                                                    style={'color': THEME['text_sub'], 'fontStyle': 'italic',
                                                           'padding': '20px', 'textAlign': 'center'})]),
                    ], className='risk-panel'),
                ], className='risk-charts-right-col'),
            ], className='risk-charts-grid'),

            # ── Position Inventory (collapsible) ─────────────────────────────
            dcc.Store(id='risk-inventory-expanded', data=False),
            html.Div([
                html.Div([
                    html.Div("Position Inventory (Beta + Alpha)", className='risk-panel-header'),
                    html.Button("▼ Expand table", id='risk-inventory-toggle-btn', n_clicks=0, style={
                        'fontSize': '11px', 'padding': '3px 10px',
                        'backgroundColor': THEME['bg_input'], 'color': THEME['text_main'],
                        'border': f'1px solid {THEME["accent"]}', 'borderRadius': '4px', 'cursor': 'pointer',
                    }),
                ], style={'display': 'flex', 'justifyContent': 'space-between', 'alignItems': 'center',
                          'marginBottom': '10px'}),
                html.Div(id='risk-inventory-container',
                         children=[html.Div("Click Refresh to load positions.",
                                            style={'color': THEME['text_sub'], 'fontStyle': 'italic',
                                                   'padding': '20px', 'textAlign': 'center'})]),
            ], className='risk-panel', style={'marginTop': '16px'}),

        ]),

        ]),

        # ── Tickets subtab ───────────────────────────────────────────────────
        html.Div(id='summary-tab-tickets', children=[

            html.Div([
                html.Div([
                    html.Div("Trade Tickets", style={
                        'color': THEME['text_main'], 'fontWeight': '600', 'fontSize': '16px',
                    }),
                    html.Div(id='tickets-subtitle', style={
                        'fontSize': '11px', 'color': THEME['text_sub'], 'marginTop': '3px',
                    }),
                ]),
                html.Div([
                    html.Button("Generate Tickets", id='tickets-generate-btn', n_clicks=0, style={
                        'fontSize': '12px', 'fontWeight': 'bold', 'padding': '7px 16px',
                        'backgroundColor': THEME['accent'], 'color': THEME['bg_card'],
                        'border': f'1px solid {THEME["accent"]}', 'borderRadius': '4px', 'cursor': 'pointer',
                    }),
                    html.Span(id='tickets-gen-status', style={
                        'fontSize': '11px', 'color': THEME['text_sub'], 'fontStyle': 'italic'}),
                ], style={'display': 'flex', 'alignItems': 'center', 'gap': '10px'}),
            ], style={'display': 'flex', 'alignItems': 'center', 'justifyContent': 'space-between',
                      'flexWrap': 'wrap', 'gap': '10px', 'marginBottom': '14px'}),

            # Alpha spread packages: one ticket per package, worked as a package on T+1 (Phase 2c)
            html.Div("Alpha packages", style={'color': THEME['text_main'], 'fontWeight': '600',
                                              'fontSize': '13px', 'marginBottom': '4px'}),
            html.Div("Type the leg-1 MM done in Held: every leg moves by the same share and the bond holdings update. "
                     "Entries go at market on T+1 only while the spread has room before the do-not-cross level; "
                     "exits go at market.",
                     style={'fontSize': '11px', 'color': THEME['text_sub'], 'marginBottom': '6px'}),
            html.Div(build_packages_table(), className='risk-panel-flush-tbl', style={'marginBottom': '10px'}),
            # Execution log (Phase 2c, J8): fills and skipped entries vs the backtest's T+1 close
            html.Details([
                html.Summary("Execution report (Alpha packages)", style={
                    'color': THEME['text_main'], 'fontWeight': '600', 'fontSize': '13px', 'cursor': 'pointer'}),
                html.Div("When you fill a package, type the leg-1 MM in Held and, in Moved at fill, how many bp the spread "
                         "had moved toward the mean since the signal close (positive = worse). Mark a skipped entry "
                         "as 'missed'. Shortfall = your move minus the backtest's own T+1 move.",
                         style={'fontSize': '11px', 'color': THEME['text_sub'], 'margin': '4px 0 6px'}),
                html.Div(id='tickets-exec-summary', style={'fontSize': '12px', 'color': THEME['text_main'],
                                                           'marginBottom': '6px'}),
                html.Div(build_exec_report_table(), className='risk-panel-flush-tbl'),
            ], style={'marginBottom': '16px'}),

            # Holdings / targets / P&L table (Holding, Open Px and Ticket Px are editable)
            html.Div("Bonds", style={'color': THEME['text_main'], 'fontWeight': '600',
                                     'fontSize': '13px', 'marginBottom': '6px'}),
            html.Div(build_tickets_table(), className='risk-panel-flush-tbl'),

            # Broker lines from target - holding
            html.Div([
                html.Div("Trade tickets", style={'color': THEME['text_main'], 'fontWeight': '600',
                                                 'fontSize': '13px', 'marginBottom': '6px'}),
                dcc.Textarea(id='tickets-output', value='', readOnly=True, spellCheck=False,
                             placeholder='Click Generate Tickets to list the trades from holding to target.',
                             style={'width': '100%', 'height': '160px', 'fontFamily': 'var(--font-mono)',
                                    'fontSize': '12px', 'backgroundColor': THEME['bg_input'],
                                    'color': THEME['text_main'],
                                    'border': f'1px solid {THEME["table_header"]}', 'borderRadius': '4px',
                                    'padding': '8px'}),
            ], style={'marginTop': '14px'}),

        ]),

    ], style={'backgroundColor': THEME['bg_main'], 'padding': '20px', 'borderRadius': '4px', 'margin': '10px'})
