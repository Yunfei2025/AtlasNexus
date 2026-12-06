# -*- coding: utf-8 -*-
"""Futures Desk layout: Portfolio (value "today") / Research / Monitor / Volatility."""

from __future__ import annotations

from dash import dcc, html

from web.tabs.beta.layouts.backtest import build_factor_backtest_layout, build_pool_correlation_card
from web.tabs.volatility import build_volatility_layout
from web.tabs.ui.styles import summary_subtabs_style, summary_subtabs_colors
from web.tabs.ui.components import icon as ui_icon
from web.tabs.ui.components import loading as ui_loading
from .options_playbook import playbook_view

SUBTABS = [("Portfolio", "today"), ("Research", "research"), ("Monitor", "monitor"), ("Volatility", "volatility")]


def _placeholder(title, lines):
    return html.Div([
        html.Div(title, style={'fontSize': '11px', 'fontWeight': '600', 'letterSpacing': '0.09em', 'textTransform': 'uppercase', 'color': 'var(--text-secondary)',
                               'marginBottom': '6px'}),
        *[html.Div(t, style={'fontSize': '11px', 'color': 'var(--text-muted)', 'lineHeight': '1.6'}) for t in lines],
    ], style={'border': '1px solid var(--border-strong)', 'borderRadius': '4px', 'padding': '14px 16px'})


def build_futures_desk_layout():
    _lbl = {'fontSize': '9px', 'fontWeight': '600', 'textTransform': 'uppercase', 'letterSpacing': '0.06em',
            'color': 'var(--text-muted)', 'display': 'block', 'marginBottom': '3px'}
    _inp = {'background': 'var(--surface-input)', 'color': 'var(--text-primary)', 'fontSize': '11px',
            'border': '1px solid var(--border-default)', 'borderRadius': '4px', 'padding': '4px 8px', 'width': '110px'}
    _btn = {'padding': '5px 12px', 'fontSize': '10px', 'fontWeight': '600', 'cursor': 'pointer',
            'background': 'var(--surface-input)', 'color': 'var(--text-secondary)',
            'border': '1px solid var(--border-default)', 'borderRadius': '4px'}
    _card = {'border': '1px solid var(--border-strong)', 'borderRadius': '4px', 'overflow': 'hidden'}
    _head = {'padding': '10px 16px', 'background': 'var(--surface-panel)', 'fontSize': '11px', 'fontWeight': '600', 'letterSpacing': '0.09em', 'textTransform': 'uppercase', 'color': 'var(--text-secondary)',
             'borderBottom': '1px solid var(--border-strong)'}

    def _field(label, id_, value, step):
        return html.Div([html.Label(label, style=_lbl),
                         dcc.Input(id=id_, type='number', value=value, min=0, step=step, debounce=True,
                                   persistence=True, persistence_type='local', style=_inp)])

    controls = html.Div([
        _field("Capital (CNY)", 'fd-capital', 1000000, 10000),
        _field("Risk / product (%)", 'fd-risk-pct', 0.25, 0.05),
        _field("Stop (× daily σ)", 'fd-stop-mult', 0.5, 0.1),
        _field("Daily loss limit (%)", 'fd-loss-limit', 1.0, 0.1),
        html.Button([ui_icon("refresh"), "Reload data"], id='fd-today-refresh', n_clicks=0, style={**_btn, 'alignSelf': 'flex-end'}, title=(
            "Re-read the local data files and recompute the screen, book and heat map. Nothing is fetched: "
            "daily and intraday files are updated by your other data apps.")),
        html.Button([ui_icon("upload"), "Sync bar cache"], id='fd-sync', n_clicks=0, style={**_btn, 'alignSelf': 'flex-end'}, title=(
            "Write 1-minute bars of every intraday tick file to database/futures_desk/bars (~0.2 MB per contract), "
            "so another computer that shares database/ can run Research, Today and Monitor without the tick files in database/futures. "
            "Only contracts whose tick file changed are rebuilt.")),
        html.Div(id='fd-today-status', style={'fontSize': '10px', 'color': 'var(--text-muted)', 'alignSelf': 'flex-end',
                                              'marginLeft': 'auto'}),
    ], className='an-card', style={'display': 'flex', 'gap': '16px', 'alignItems': 'flex-end', 'padding': '8px 12px',
                                   'flexWrap': 'wrap', 'overflow': 'visible'})

    today = html.Div([
        dcc.Store(id='fd-data-stamp'),
        controls,
        html.Div([
            html.Div([html.Div("Portfolio", style=_head),
                      html.Div([
                          dcc.Dropdown(id='fd-pf-pick', placeholder="Approved strategy to add", clearable=True,
                                       style={'width': '260px', 'fontSize': '10px'}),
                          html.Button("＋ Add to portfolio", id='fd-pf-add', n_clicks=0, style=_btn, title=(
                              "Approve a candidate in Research first; then add its product here. The portfolio is "
                              "what Today sizes and the Monitor's orders trade.")),
                          html.Div(id='fd-pf-note', style={'fontSize': '10px', 'color': 'var(--text-muted)'}),
                      ], style={'display': 'flex', 'gap': '10px', 'alignItems': 'center', 'flexWrap': 'wrap',
                                'padding': '10px 16px 0'}),
                      ui_loading(type='circle', color='var(--accent-blue)', style={'minHeight': '80px'},
                                  children=html.Div(id='fd-book-container', style={'padding': '12px 16px'}))],
                     style={**_card, 'minWidth': '0'}),
            html.Div(build_pool_correlation_card(), style={'minWidth': '0'}),
        ], style={'display': 'grid', 'gridTemplateColumns': 'minmax(0, 1.55fr) minmax(360px, 1fr)', 'gap': '12px',
                  'alignItems': 'start'}),
        html.Div([html.Div("Pool screen", style=_head),
                  ui_loading(type='circle', color='var(--accent-blue)', style={'minHeight': '80px'},
                              children=html.Div(id='fd-screen-container', style={'padding': '12px 16px'}))],
                 style=_card),
    ], style={'display': 'flex', 'flexDirection': 'column', 'gap': '12px', 'padding': '10px 0 16px'})

    orders = html.Div([
        html.Div([
            html.Span("Orders: what to type into your app",
                      style={'textTransform': 'uppercase', 'letterSpacing': '0.09em'}),
            html.Span(id='fd-clock', style={'fontSize': '11px', 'fontWeight': '500', 'color': 'var(--text-secondary)',
                                            'marginLeft': 'auto'}),
            html.Button([ui_icon("bell"), "Enable alerts"], id='fd-alerts-enable', n_clicks=0, style=_btn, title=(
                "Browser notifications for new tickets and the flatten reminder (this browser only, nothing is "
                "sent anywhere). The page must stay open.")),
        ], style={**_head, 'textTransform': 'none', 'letterSpacing': 'normal',   # only the title is uppercase
                  'display': 'flex', 'alignItems': 'center', 'gap': '12px', 'flexWrap': 'wrap'}),
        html.Div([
            html.Div(id='fd-flatten-banner', style={'display': 'none'}),
            ui_loading(type='circle', color='var(--accent-blue)', style={'minHeight': '40px'},
                        children=html.Div(id='fd-orders-container')),
            html.Details([
                html.Summary("Trade log: manual trades, notes, export for review", style={
                    'cursor': 'pointer', 'fontSize': '11px', 'fontWeight': '600', 'color': 'var(--text-secondary)',
                    'marginTop': '10px'}),
                html.Div([
                    html.Div([html.Label("Product", style=_lbl),
                              dcc.Input(id='fd-man-product', type='text', placeholder='AU', debounce=False,
                                        style={'width': '60px', 'fontSize': '10px'})]),
                    html.Div([html.Label("Contract", style=_lbl),
                              dcc.Input(id='fd-man-contract', type='text', placeholder='AU2702',
                                        style={'width': '80px', 'fontSize': '10px'})]),
                    html.Div([html.Label("Side", style=_lbl),
                              dcc.Dropdown(id='fd-man-side', options=[{'label': 'Buy', 'value': 1}, {'label': 'Sell', 'value': -1}],
                                           clearable=False, style={'width': '80px', 'fontSize': '10px'})]),
                    html.Div([html.Label("Open / close", style=_lbl),
                              dcc.Dropdown(id='fd-man-kind', options=[{'label': 'Open', 'value': 'open'}, {'label': 'Close', 'value': 'close'}],
                                           clearable=False, style={'width': '90px', 'fontSize': '10px'})]),
                    html.Div([html.Label("Lots", style=_lbl),
                              dcc.Input(id='fd-man-lots', type='number', min=1, step=1, style={'width': '60px', 'fontSize': '10px'})]),
                    html.Div([html.Label("Fill price", style=_lbl),
                              dcc.Input(id='fd-man-fill', type='number', style={'width': '90px', 'fontSize': '10px'})]),
                    html.Div([html.Label("Note", style=_lbl),
                              dcc.Input(id='fd-man-note', type='text', placeholder='why', style={'width': '200px', 'fontSize': '10px'})]),
                    html.Button([ui_icon("plus"), "Log manual trade"], id='fd-man-add', n_clicks=0, style={**_btn, 'alignSelf': 'flex-end'},
                                title="A trade you made without a ticket, so the log matches your broker statement. It is "
                                      "kept in the export but left out of the slippage report (it has no signal price)."),
                    html.Button([ui_icon("download"), "Export trade log (CSV)"], id='fd-log-export', n_clicks=0,
                                style={**_btn, 'alignSelf': 'flex-end'},
                                title="Every ticket and manual trade on file: fills, slippage, skips with reasons, notes and "
                                      "round-trip P&L (yours vs paper)."),
                    dcc.Download(id='fd-log-download'),
                ], style={'display': 'flex', 'gap': '10px', 'flexWrap': 'wrap', 'alignItems': 'flex-start', 'marginTop': '8px'}),
                html.Div(id='fd-man-note-msg', style={'fontSize': '10px', 'color': 'var(--text-muted)', 'marginTop': '4px'}),
                html.Div(id='fd-tradelog-list', style={'marginTop': '6px'}),
            ]),
        ], style={'padding': '10px 16px 12px'}),
        dcc.Store(id='fd-desk-clock', storage_type='memory'),
        dcc.Store(id='fd-done-stamp', storage_type='memory'),
        dcc.Store(id='fd-mon-health', storage_type='memory'),
        dcc.Interval(id='fd-clock-tick', interval=15_000),
    ], style={**_card, 'overflow': 'visible'})

    live = html.Div([
        html.Div("Live monitor (Wind minute bars; after the close the finished day is fetched once and saved)", style=_head),
        html.Div([
            html.Div([html.Label("Products (max 5)", style=_lbl),
                      dcc.Dropdown(id='fd-live-products', multi=True, placeholder="Pick approved products",
                                   persistence=True, persistence_type='local',
                                   style={'minWidth': '280px', 'fontSize': '10px'})]),
            html.Div([html.Label("Refresh every", style=_lbl),
                      dcc.Dropdown(id='fd-live-minutes', options=[{'label': f'{m} min', 'value': m} for m in (5, 10, 15)],
                                   value=15, clearable=False, style={'width': '100px', 'fontSize': '10px'})]),
            html.Button([ui_icon("play"), "Start live"], id='fd-live-start', n_clicks=0, style={**_btn, 'alignSelf': 'flex-end'}),
            html.Button([ui_icon("stop"), "Stop"], id='fd-live-stop', n_clicks=0, style={**_btn, 'alignSelf': 'flex-end'}),
            html.Button([ui_icon("download"), "Backfill 10 nights"], id='fd-night-backfill', n_clicks=0, style={**_btn, 'alignSelf': 'flex-end'}, title=(
                "Fetch the last 7 finished night sessions (AU, AG, AL, CU, JM) once, one Wind request per product per "
                "night, into live/night_history. Nights already on file are skipped, so repeating costs nothing. "
                "Research > include night session reads this history.")),
            html.Div(id='fd-backfill-note', style={'fontSize': '10px', 'color': 'var(--text-muted)', 'alignSelf': 'flex-end'}),
            html.Div(id='fd-live-note', style={'fontSize': '10px', 'color': 'var(--text-muted)', 'alignSelf': 'flex-end'}),
        ], style={'display': 'flex', 'gap': '16px', 'alignItems': 'flex-start', 'flexWrap': 'wrap',
                  'padding': '12px 16px'}),
        ui_loading(type='circle', color='var(--accent-blue)', style={'minHeight': '40px'},
                    children=html.Div(id='fd-live-container', style={'padding': '0 16px 12px'})),
        # mirror of the server's live loop (live_runner), refreshed every 15 s by fd-clock-tick; the loop itself
        # lives in memory on the server, so a server restart never resumes fetching
        dcc.Store(id='fd-live-state', storage_type='memory'),
    ], style={**_card, 'overflow': 'visible'})

    playbook = html.Details([
        html.Summary("Options playbook: overnight gap protection and debit spreads", style={
            'cursor': 'pointer', 'fontSize': '12px', 'fontWeight': '600', 'color': 'var(--text-secondary)',
            'padding': '6px 2px'}),
        html.Div(playbook_view(), style={**_card, 'padding': '12px 16px'}),
    ])

    status_strip = html.Div([
        html.Div([html.Div(label, className='an-kpi-cell__label'),
                  html.Div("—", id=id_, className='an-kpi-cell__value', style={'fontSize': '14px'})],
                 className='an-kpi-cell')
        for label, id_ in (("Session", 'fd-st-session'), ("Live Feed", 'fd-st-feed'),
                           ("Alerts", 'fd-st-alerts'), ("Flatten Countdown", 'fd-st-flatten'))
    ], className='an-kpi-grid', style={'marginBottom': '0'})

    monitor = html.Div([
        status_strip,
        orders,
        playbook,
        live,
        html.Details([
            html.Summary("Strategy health: forward paper P&L, statuses, pause / retire", style={
                'cursor': 'pointer', 'fontSize': '12px', 'fontWeight': '600', 'color': 'var(--text-secondary)',
                'padding': '6px 2px'}),
            html.Div([
                _field("Watch below (σ)", 'fd-mon-watch', 1.0, 0.5),
                _field("Pause below (σ)", 'fd-mon-halt', 2.0, 0.5),
                _field("Pause after N losing days (min)", 'fd-mon-losses', 5, 1),
                html.Button("Apply statuses", id='fd-mon-apply', n_clicks=0, style={**_btn, 'alignSelf': 'flex-end'}, title=(
                    "Write the computed statuses to the approvals file. Paused strategies sit out of today's book and return "
                    "by themselves on a later Apply once back inside the band; a RETIRE flag retires the strategy (logged, "
                    "and it cannot be re-approved on the same evidence).")),
                html.Div([dcc.Dropdown(id='fd-mon-pick', placeholder="Pick a product", clearable=True,
                                       style={'width': '200px', 'fontSize': '10px'}),
                          html.Button("Halt now", id='fd-mon-halt-now', n_clicks=0, style=_btn, title=(
                              "Keep the record but take the product out of today's book until it is re-approved.")),
                          html.Button("Promote to live", id='fd-mon-promote', n_clicks=0, style=_btn, title=(
                              "Move a paper strategy into today's book. Needs at least 10 forward round trips and a "
                              "forward return of at least zero.")),
                          ],
                         style={'display': 'flex', 'gap': '8px', 'alignSelf': 'flex-end', 'alignItems': 'center'}),
                html.Div(id='fd-mon-note', style={'fontSize': '10px', 'color': 'var(--text-muted)', 'alignSelf': 'flex-end'}),
            ], style={**_card, 'display': 'flex', 'gap': '16px', 'alignItems': 'flex-start', 'padding': '12px 16px',
                      'flexWrap': 'wrap', 'overflow': 'visible'}),
            html.Div([html.Div("Portfolio strategies: forward paper P&L vs expected", style=_head),
                      ui_loading(type='circle', color='var(--accent-blue)', style={'minHeight': '80px'},
                                  children=html.Div(id='fd-mon-container', style={'padding': '12px 16px'}))],
                     style={**_card, 'marginTop': '10px'}),
        ]),
    ], style={'display': 'flex', 'flexDirection': 'column', 'gap': '12px', 'padding': '10px 0 16px'})

    return html.Div([
        dcc.Tabs(
            id="fd-subtabs", value="research",
            children=[dcc.Tab(label=label, value=value, className="an-subtab",
                              selected_className="an-subtab--selected an-subtab--amber")
                      for label, value in SUBTABS],
            style={**summary_subtabs_style, "marginTop": "8px"}, colors=summary_subtabs_colors,
        ),
        html.Div([
            html.Div(id="fd-today-div", children=today, style={"display": "none"}),
            html.Div(id="fd-research-div", children=build_factor_backtest_layout(), style={"display": "block"}),
            html.Div(id="fd-monitor-div", children=monitor, style={"display": "none"}),
            html.Div(id="fd-volatility-div", children=build_volatility_layout(), style={"display": "none"}),
        ], style={"position": "relative"}),
    ], className="an-tab-pane")
