# -*- coding: utf-8 -*-
"""Summary > Books > Portfolio Combination rendering callbacks."""

from __future__ import annotations

from dash import dcc, html
from dash.dependencies import Input, Output, State
import plotly.graph_objects as go

from settings.general import DEFAULT_TOTAL_CAPITAL_BN, DEFAULT_ALPHA_MARGIN_SHARE
from web.tabs.beta.data import THEME
from .combination import build_combination, MAX_MARGIN_UTILIZATION
from web.tabs.ui.styles import GRID

# THEME (beta palette) has no 'purple' key -- define the risk-parity marker
# colour locally rather than reaching into the alpha palette.
_RP_COLOR = '#7c70d6'


def _stat(value: str, label: str, color: str, border: bool = True) -> html.Div:
    style = {'display': 'flex', 'flexDirection': 'column', 'alignItems': 'center',
             'padding': '4px 20px'}
    if border:
        style['borderRight'] = f'1px solid {THEME["table_header"]}'
    return html.Div([
        html.Span(value, style={'fontSize': '18px', 'fontWeight': '700', 'color': color}),
        html.Span(label, style={'fontSize': '11px', 'color': THEME['text_sub'], 'marginTop': '2px'}),
    ], style=style)


def _metric_card(title: str, metrics: dict, accent: str, pnl_mm: float,
                  cap_mm: float = 0.0, base_label: str = 'Capital base',
                  margin_ann_return: Optional[float] = None, extra=None) -> html.Div:
    def row(label, value):
        return html.Div([
            html.Span(label, style={'color': THEME['text_sub'], 'fontSize': '11px'}),
            html.Span(value, style={'color': THEME['text_main'], 'fontSize': '11px', 'fontWeight': '600'}),
        ], style={'display': 'flex', 'justifyContent': 'space-between', 'padding': '2px 0'})

    pnl_color = THEME['success'] if pnl_mm >= 0 else THEME['danger']

    # margin_ann_return (Alpha only): the book's annualized return on its own
    # usable MARGIN rather than its notional -- what the capital it actually
    # ties up earned, as opposed to 'Ann. Return' above (notional-based,
    # unlevered, comparable to Beta's own capital-based figure). See
    # build_combination's m_alpha_margin for the derivation.
    margin_row = (
        [row('Ann. Return (on margin, x util)', f"{margin_ann_return * 100:+.2f}%")]
        if margin_ann_return is not None else []
    )

    return html.Div([
        html.Div(title, style={'color': THEME['text_sub'], 'fontSize': '11px',
                                'textTransform': 'uppercase', 'letterSpacing': '.06em',
                                'marginBottom': '6px'}),
        # Headline Sharpe in plain text: the card label already names the book, so
        # color stays reserved for signed values (the P&L line below).
        html.Div(f"{metrics['sharpe']:.2f}", style={'fontSize': '22px', 'fontWeight': '700',
                                                     'color': THEME['text_main'], 'marginBottom': '4px'}),
        html.Div(f"{pnl_mm:+,.1f} MM CNY", style={'fontSize': '13px', 'fontWeight': '600',
                                                   'color': pnl_color, 'marginBottom': '8px'}),
        row('Ann. Vol', f"{metrics['vol'] * 100:.2f}%"),
        row('Ann. Return', f"{metrics['ann_return'] * 100:+.2f}%"),
    ] + margin_row + [
        row(base_label, f"{cap_mm:,.0f} MM"),
        row(f'Total Return (PnL / {base_label.lower()})', f"{(pnl_mm / cap_mm * 100) if cap_mm else float('nan'):+.2f}%"),
        row('Total PnL (net of cost)', f"{pnl_mm:+,.1f} MM"),
        row('Max Drawdown', f"{metrics['max_drawdown'] * 100:.2f}%"),
    ] + ([extra] if extra is not None else []), style={
        'backgroundColor': THEME['bg_main'], 'padding': '12px 14px', 'borderRadius': '4px',
        'border': f'1px solid {THEME["table_header"]}', 'flex': '1', 'minWidth': '170px',
    })


def register_combination_callbacks(app):
    """Render the Portfolio Combination strip + expanded analysis."""

    @app.callback(
        [Output('summary-combo-strip', 'children'),
         Output('summary-combo-body', 'children'),
         Output('summary-combo-margin-hint', 'children'),
         Output('summary-combo-formula', 'children')],
        [Input('summary-combo-total-capital', 'value'),
         Input('summary-combo-alpha-margin-share', 'value'),
         Input('summary-combo-refresh', 'n_clicks'),
         Input('summary-combo-run', 'n_clicks')],
        [State('summary-combo-window', 'value'),
         State('summary-combo-dates', 'start_date'),
         State('summary-combo-dates', 'end_date')],
    )
    def _render_combination(total_capital_bn, alpha_margin_share_pct, _refresh_clicks, _run_clicks, window,
                            start_date=None, end_date=None):
        # Imported here, not at module scope: both loaders touch the
        # filesystem, and the saved files can be rewritten by the Alpha /
        # Multi-Asset tabs while this session is open -- re-reading on every
        # callback keeps the card in step with the latest save.
        from web.tabs.alpha.data import load_portfolio_backtest_result
        from multiasset.storage import load_last_backtest_result

        beta_result = load_last_backtest_result()
        alpha_result = load_portfolio_backtest_result()

        # UI input is BN CNY (billions); build_combination and everything it
        # returns (beta_notional_mm, alpha_margin_mm, pnl_*_mm, ...) works in
        # MM CNY, so convert once here at the boundary.
        # An empty/invalid input (None) used to become 0 capital, which zeroed every
        # card's MM figure; fall back to the default instead.
        try:
            cap_bn = float(total_capital_bn)
        except (TypeError, ValueError):
            cap_bn = 0.0
        if cap_bn <= 0:
            cap_bn = DEFAULT_TOTAL_CAPITAL_BN
        total_capital = cap_bn * 1000.0
        window = window or 'MAX'

        # Margin share is a fixed, explicit split (default 20%, set on the
        # input itself) -- NOT auto-recomputed to the max-Sharpe point.
        # Auto-optimizing here used to mean switching the backtest window
        # silently changed the split too (a different window has different
        # realized vol/correlation, and because alpha is margined a small
        # shift in optimal margin share is a much larger shift in notional
        # weight), making "the split changed" indistinguishable from "the
        # window changed". A cleared input falls back to the same fixed default
        # default rather than re-optimizing. The max-Sharpe/risk-parity
        # points for the current window are still surfaced in "Suggested
        # Splits" below for reference -- they're just not auto-applied.
        margin_share = float(alpha_margin_share_pct) / 100.0 if alpha_margin_share_pct is not None else DEFAULT_ALPHA_MARGIN_SHARE

        result = build_combination(beta_result, alpha_result, total_capital, margin_share,
                                    max_margin_utilization=MAX_MARGIN_UTILIZATION, window=window,
                                    start_date=start_date or None, end_date=end_date or None)

        if 'error' in result:
            strip = html.Span(result['error'], style={'color': THEME['warning'], 'fontSize': '12px'})
            body = html.Div(result['error'], style={'color': THEME['warning'], 'fontSize': '12px',
                                                     'padding': '12px 0'})
            return strip, body, "", ""

        combined = result['combined']
        corr = result['correlation']
        rolling_corr = result['rolling_correlation']
        worst_corr = result['worst_window_correlation']
        corr_window = result['rolling_correlation_window']
        corr_flag = result['rolling_correlation_flag']
        div_ratio = result['diversification_ratio']
        ms = result['alpha_margin_share']
        w = result['alpha_weight']
        util = result['max_margin_utilization']

        # Blend-math note -- rendered into 'summary-combo-formula' at the top
        # of the panel (see layout.py), not inside the Combined card: it
        # explains where every card's numbers come from, not just Combined's.
        formula = html.Div([
            html.Div(
                f"Ann. return = {1 - ms:.2f} × Beta + {ms:.2f} × Alpha (on margin) "
                f"= {1 - ms:.2f} × {result['beta']['ann_return'] * 100:+.1f}% "
                f"+ {ms:.2f} × {result['alpha_margin_metrics']['ann_return'] * 100:+.1f}% "
                f"= {combined['ann_return'] * 100:+.1f}%  (compounded, so the blend is approximate)",
            ),
            html.Div(
                f"Alpha (on margin) = Alpha per unit of notional ({result['alpha']['ann_return'] * 100:+.2f}% ann.) "
                f"× {util:.2f} utilization ÷ {result['margin_ratio'] * 100:.2f}% margin ratio "
                f"(= × {w / ms:.1f}); ≈ {w:.1f}× notional per unit of capital.",
                style={'marginTop': '3px'},
            ),
            html.Div(
                ("Sharpe: Beta & Combined over cash (FR007); Alpha is already an excess return."
                 if result.get('beta_benchmark') != 'none' else
                 "FR007 unavailable: Beta & Combined Sharpe are not over cash."),
                style={'marginTop': '3px'},
            ),
            *([html.Div(f"Alpha = {'core + swap (pooled risk parity, as live)' if alpha_result.get('portfolio_source') == 'default_alpha_pooled' else 'core + swap (two saved books, swap scaled to its risk budget)' if '+' in str(alpha_result.get('portfolio_source')) else alpha_result.get('portfolio_source')}"
                        + (f" - NOT combined, missing: {alpha_result['missing']}. Save both Alpha books' backtests."
                           if alpha_result.get('missing') else
                           f" (notional {alpha_result['components']['core']['notional_mm']:,.0f} + "
                           f"{alpha_result['components']['swap']['notional_mm']:,.0f} MM"
                           + (f"; swap scaled ×{alpha_result['components']['swap']['risk_scale']:.2f} from its saved size "
                              f"to the 20% swap risk budget used in Candidates"
                              if alpha_result['components']['swap'].get('risk_scale') not in (None, 1.0) else '')
                           + ")"
                           if alpha_result.get('components') else ''),
                        style={'marginTop': '3px',
                               'color': THEME['warning'] if alpha_result.get('missing') else THEME['text_sub']})]
              if alpha_result else []),
        ])

        total_capital_mm = result['total_capital_mm']
        beta_notional_mm = result['beta_notional_mm']
        alpha_margin_mm = result['alpha_margin_mm']
        alpha_margin_usable_mm = result['alpha_margin_usable_mm']
        alpha_notional_mm = result['alpha_notional_mm']

        # --- Collapsed strip: the three headline answers ---
        strip = html.Div([
            _stat(f"{combined['sharpe']:.2f}", 'Combined Sharpe (vs cash)', THEME['accent']),
            _stat(f"{combined['ann_return'] * 100:+.2f}%", 'Ann. Return', THEME['text_main']),
            _stat(f"{(1 - ms) * 100:.0f}/{ms * 100:.0f}", 'Beta Notional / Alpha Margin', THEME['text_main']),
            _stat(f"{corr:+.2f}", 'Correlation',
                  THEME['success'] if corr < 0.3 else THEME['warning']),
            _stat(f"{div_ratio:.2f}x", 'Diversification', THEME['success'] if div_ratio > 1.1 else THEME['text_sub'],
                  border=worst_corr is not None),
        ] + ([
            _stat(f"{worst_corr:+.2f}", f'Worst {corr_window}d Corr.',
                  THEME['danger'] if worst_corr >= corr_flag else THEME['text_sub'],
                  border=False),
        ] if worst_corr is not None else []), style={'display': 'flex', 'alignItems': 'center'})

        # --- Capital allocation: beta's notional and alpha's margin at the
        # requested split (both drawn from the same total_capital_mm pool),
        # plus alpha's own notional derived from its margin ratio.
        alloc_card = html.Div([
            html.Div("Capital Allocation", style={'color': THEME['text_sub'], 'fontSize': '11px',
                                                   'textTransform': 'uppercase', 'letterSpacing': '.06em',
                                                   'marginBottom': '8px'}),
            html.Div(f"{total_capital_mm:,.0f} MM CNY total", style={
                'fontSize': '20px', 'fontWeight': '700', 'color': THEME['text_main'], 'marginBottom': '10px'}),
            html.Div([
                html.Span('Beta notional', style={'color': THEME['accent'], 'fontSize': '11px', 'fontWeight': '600'}),
                html.Span(f"{beta_notional_mm:,.0f} MM  ({(1 - ms) * 100:.0f}%)",
                          style={'color': THEME['text_main'], 'fontSize': '11px', 'fontWeight': '600'}),
            ], style={'display': 'flex', 'justifyContent': 'space-between', 'padding': '2px 0'}),
            html.Div([
                html.Span('Alpha margin (cap)', style={'color': THEME['warning'], 'fontSize': '11px', 'fontWeight': '600'}),
                html.Span(f"{alpha_margin_mm:,.0f} MM  ({ms * 100:.0f}%)",
                          style={'color': THEME['text_main'], 'fontSize': '11px', 'fontWeight': '600'}),
            ], style={'display': 'flex', 'justifyContent': 'space-between', 'padding': '2px 0'}),
            html.Div([
                html.Span('Alpha margin (usable)', style={'color': THEME['text_sub'], 'fontSize': '11px'}),
                html.Span(f"{alpha_margin_usable_mm:,.0f} MM  ({util * 100:.0f}% of cap)",
                          style={'color': THEME['text_sub'], 'fontSize': '11px'}),
            ], style={'display': 'flex', 'justifyContent': 'space-between', 'padding': '2px 0'}),
            html.Div([
                html.Span('Alpha notional', style={'color': THEME['warning'], 'fontSize': '11px'}),
                html.Span(f"{alpha_notional_mm:,.0f} MM  ({result['margin_ratio'] * 100:.1f}% margin ratio)",
                          style={'color': THEME['text_sub'], 'fontSize': '11px'}),
            ], style={'display': 'flex', 'justifyContent': 'space-between', 'padding': '2px 0'}),
        ], style={'backgroundColor': THEME['bg_main'], 'padding': '12px 14px', 'borderRadius': '4px',
                  'border': f'1px solid {THEME["table_header"]}', 'flex': '1', 'minWidth': '190px'})

        # --- Combined-book backtest: the headline chart, own row, full width ---
        combined_chart = go.Figure()
        eq_combined = ((1.0 + result['returns']['combined']).cumprod() - 1.0) * 100.0
        combined_chart.add_trace(go.Scatter(
            x=eq_combined.index, y=eq_combined.values, mode='lines',
            name=f'Combined ({(1 - ms) * 100:.0f}/{ms * 100:.0f})', fill='tozeroy',
            line={'color': THEME['success'], 'width': 2.4},
            fillcolor='rgba(47,157,107,0.10)',
        ))
        # Each dotted line is the book's CONTRIBUTION to the combined return (beta x (1-ms),
        # alpha x w), not its standalone return. Alpha's saved series is per unit of alpha
        # NOTIONAL (~0.74% over 10y); the combined book holds w = ms*util/margin_ratio of
        # capital in it, so the unscaled line looked ~100x too small next to Combined.
        # Alpha is expressed on margin (x util / margin_ratio), so its weight is the margin share ms.
        _alpha_on_margin = result['returns']['alpha'] * util / result['margin_ratio']
        for key, color, label, series in (
            ('beta', THEME['accent'], f'Beta contribution ({(1 - ms):.2f} x Beta)',
             result['returns']['beta'] * (1.0 - ms)),
            ('alpha', THEME['warning'], f'Alpha contribution ({ms:.2f} x Alpha on margin)',
             _alpha_on_margin * ms),
        ):
            equity = ((1.0 + series).cumprod() - 1.0) * 100.0
            combined_chart.add_trace(go.Scatter(
                x=equity.index, y=equity.values, mode='lines', name=label,
                line={'color': color, 'width': 1.2, 'dash': 'dot'},
            ))
        combined_chart.update_layout(
            title={'text': 'Combined Book Backtest', 'font': {'size': 12, 'color': THEME['text_sub']}},
            xaxis={'title': '', 'gridcolor': GRID, 'tickformat': '%b\n%Y'},
            yaxis={'title': 'Cumulative return (%)', 'gridcolor': GRID},
            template=THEME['chart_template'], paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
            height=320, margin={'l': 55, 'r': 20, 't': 40, 'b': 35},
            legend={'orientation': 'h', 'y': 1.12, 'x': 0, 'font': {'size': 10}},
        )

        # --- Frontier: combined Sharpe across every margin share (secondary) ---
        sweep = result['sweep']
        frontier = go.Figure()
        frontier.add_trace(go.Scatter(
            x=sweep['alpha_margin_share'] * 100, y=sweep['sharpe'],
            mode='lines', name='Combined Sharpe (vs cash)',
            line={'color': THEME['accent'], 'width': 2},
        ))
        # Marker lines are often only a few % apart, so their labels would
        # collide on one row: place them inside the plot, right of each line,
        # and step a label down one row when its line is close to the previous.
        _markers = sorted((
            (result['max_sharpe_margin_share'] * 100, THEME['success'], 'Max Sharpe'),
            (result['risk_parity_margin_share'] * 100, _RP_COLOR, 'Risk Parity'),
            (ms * 100, THEME['warning'], 'Selected'),
        ))
        _x = sweep['alpha_margin_share'] * 100
        _span = float(_x.max() - _x.min()) or 1.0
        _prev_x, _row = None, 0
        for x_pct, color, label in _markers:
            # a label is ~1/4 of this narrow chart's width
            _row = _row + 1 if (_prev_x is not None and x_pct - _prev_x < 0.25 * _span) else 0
            _prev_x = x_pct
            frontier.add_vline(x=x_pct, line_dash='dot', line_color=color)
            frontier.add_annotation(
                x=x_pct, y=0.98 - 0.09 * _row, xref='x', yref='paper',
                text=label, showarrow=False, xanchor='left', yanchor='top', xshift=3,
                font={'size': 9, 'color': color}, bgcolor='rgba(10,20,40,0.75)',
            )
        # Subtitle names the window/day-count the curve was fit on -- this
        # frontier is a statistic of one finite sample (realized vol/Sharpe/
        # correlation over exactly these days), not a fixed reference curve:
        # a different window (different realized correlation especially,
        # amplified further at higher margin share since alpha's notional
        # weight w = ms*util/margin_ratio grows fast with ms) can reshape it
        # substantially. Naming the window makes that sample-dependence
        # visible instead of implying the curve is stable across periods.
        window_label = result.get('window', 'MAX')
        window_text = 'full history' if window_label == 'MAX' else window_label
        frontier.update_layout(
            title={'text': f'Diversification Frontier — {window_text} ({result["n_days"]}d)',
                   'font': {'size': 12, 'color': THEME['text_sub']}},
            xaxis={'title': 'Alpha margin share of capital (%)', 'gridcolor': GRID},
            yaxis={'title': 'Combined Sharpe (vs cash)', 'gridcolor': GRID},
            template=THEME['chart_template'], paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
            height=320, margin={'l': 55, 'r': 20, 't': 40, 'b': 45}, showlegend=False,
        )

        # --- Rolling correlation: is the diversification stable over time, or
        # does the full-sample number hide a stress-period spike? See
        # docs/plans/portfolio_construction_beta_alpha.md §5.1.
        if rolling_corr is not None and not rolling_corr.empty:
            rolling_chart = go.Figure()
            rolling_chart.add_hrect(
                y0=corr_flag, y1=1.0, fillcolor='rgba(213,107,107,0.10)', line_width=0,
            )
            rolling_chart.add_trace(go.Scatter(
                x=rolling_corr.index, y=rolling_corr.values, mode='lines',
                name=f'{corr_window}d rolling correlation',
                line={'color': THEME['accent'], 'width': 1.6},
            ))
            rolling_chart.add_hline(y=corr_flag, line_dash='dot', line_color=THEME['danger'],
                                     annotation_text=f'flag ≥ {corr_flag:+.1f}',
                                     annotation_position='top left',
                                     annotation_font={'size': 9, 'color': THEME['danger']})
            rolling_chart.add_hline(y=corr, line_dash='dot', line_color=THEME['text_sub'],
                                     annotation_text='full-sample',
                                     annotation_position='bottom left',
                                     annotation_font={'size': 9, 'color': THEME['text_sub']})
            rolling_chart.update_layout(
                title={'text': f'{corr_window}d Rolling Beta↔Alpha Correlation',
                       'font': {'size': 12, 'color': THEME['text_sub']}},
                xaxis={'title': '', 'gridcolor': GRID, 'tickformat': '%b\n%Y'},
                yaxis={'title': 'Correlation', 'gridcolor': GRID, 'range': [-1, 1]},
                template=THEME['chart_template'], paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
                height=320, margin={'l': 55, 'r': 20, 't': 40, 'b': 35}, showlegend=False,
            )
            rolling_corr_section = dcc.Graph(figure=rolling_chart, config={'displayModeBar': False})
        else:
            rolling_corr_section = html.Div(
                f"Not enough overlapping history for a {corr_window}d rolling-correlation view yet "
                f"({result['n_days']} days available) — full-sample correlation above is the only "
                f"diversification read until more saved-backtest history accumulates.",
                style={'color': THEME['text_sub'], 'fontSize': '11px', 'fontStyle': 'italic',
                       'padding': '30px', 'textAlign': 'center'},
            )

        rp_ms = result['risk_parity_margin_share']
        ms_best = result['max_sharpe_margin_share']
        reco = html.Div([
            html.Div("Suggested Splits", style={'color': THEME['text_sub'], 'fontSize': '11px',
                                                 'textTransform': 'uppercase', 'letterSpacing': '.06em',
                                                 'marginBottom': '8px'}),
            html.Div([
                html.Span('Max Sharpe', style={'color': THEME['text_sub'], 'fontSize': '11px'}),
                html.Span(f"{(1 - ms_best) * 100:.0f}/{ms_best * 100:.0f} → {result['max_sharpe']:.2f}",
                          style={'color': THEME['success'], 'fontSize': '11px', 'fontWeight': '600'}),
            ], style={'display': 'flex', 'justifyContent': 'space-between', 'padding': '2px 0'}),
            html.Div([
                html.Span('Risk Parity', style={'color': THEME['text_sub'], 'fontSize': '11px'}),
                html.Span(f"{(1 - rp_ms) * 100:.0f}/{rp_ms * 100:.0f} → {result['risk_parity']['sharpe']:.2f}",
                          style={'color': _RP_COLOR, 'fontSize': '11px', 'fontWeight': '600'}),
            ], style={'display': 'flex', 'justifyContent': 'space-between', 'padding': '2px 0'}),
            html.Div([
                html.Span('Selected', style={'color': THEME['text_sub'], 'fontSize': '11px'}),
                html.Span(f"{(1 - ms) * 100:.0f}/{ms * 100:.0f} → {combined['sharpe']:.2f}",
                          style={'color': THEME['warning'], 'fontSize': '11px', 'fontWeight': '600'}),
            ], style={'display': 'flex', 'justifyContent': 'space-between', 'padding': '2px 0'}),
            html.Div("Splits are Beta notional / Alpha margin share.",
                     style={'fontSize': '9px', 'color': THEME['text_sub'], 'marginTop': '6px', 'fontStyle': 'italic'}),
        ], style={'backgroundColor': THEME['bg_main'], 'padding': '12px 14px', 'borderRadius': '4px',
                  'border': f'1px solid {THEME["table_header"]}', 'flex': '1', 'minWidth': '170px'})

        worst_corr_note = (
            f" · worst {corr_window}d corr {worst_corr:+.2f}"
            f"{' (≥ flag)' if worst_corr >= corr_flag else ''}"
            if worst_corr is not None else ""
        )
        overlap = html.Div(
            f"Window {result['start']:%Y-%m-%d} → {result['end']:%Y-%m-%d} ({result['n_days']}d) · "
            f"correlation {corr:+.2f} · diversification {div_ratio:.2f}x" + worst_corr_note +
            " · The frontier is fit on this window only.",
            style={'fontSize': '10px', 'color': THEME['text_sub'], 'marginTop': '10px'},
        )

        body = html.Div([
            # Row 1: per-book metrics + capital allocation + suggested splits (5 cards)
            html.Div([
                _metric_card('Beta Book', result['beta'], THEME['accent'], result['pnl_beta_mm'],
                              cap_mm=result['beta_notional_mm']),
                _metric_card('Alpha Book', result['alpha'], THEME['warning'], result['pnl_alpha_mm'],
                              cap_mm=result['alpha_margin_mm'], base_label='Margin',
                              margin_ann_return=result['alpha_margin_metrics']['ann_return']),
                _metric_card('Combined', combined, THEME['success'], result['pnl_combined_mm'],
                              cap_mm=result['total_capital_mm']),
                alloc_card,
                reco,
            ], style={'display': 'grid', 'gridTemplateColumns': 'repeat(auto-fit, minmax(195px, 1fr))',
                      'gap': '10px', 'marginBottom': '12px'}),
            # Row 2: full-width Combined Book Backtest equity curve
            html.Div([
                dcc.Graph(figure=combined_chart, config={'displayModeBar': False}),
            ], style={'backgroundColor': THEME['bg_main'], 'padding': '8px 10px', 'borderRadius': '4px',
                      'border': f'1px solid {THEME["table_header"]}', 'marginBottom': '12px'}),
            # Row 3: 2-column split — Diversification Frontier (left) | Rolling Correlation (right)
            html.Div([
                html.Div([dcc.Graph(figure=frontier, config={'displayModeBar': False})],
                         style={'backgroundColor': THEME['bg_main'], 'padding': '8px 10px', 'borderRadius': '4px',
                                'border': f'1px solid {THEME["table_header"]}', 'minWidth': '0'}),
                html.Div([rolling_corr_section],
                         style={'backgroundColor': THEME['bg_main'], 'padding': '8px 10px', 'borderRadius': '4px',
                                'border': f'1px solid {THEME["table_header"]}', 'minWidth': '0'}),
            ], style={'display': 'grid', 'gridTemplateColumns': 'repeat(auto-fit, minmax(380px, 1fr))',
                      'gap': '10px', 'marginBottom': '8px'}),
            overlap,
        ])

        margin_ratio = result.get('margin_ratio')
        alpha_notional_mm = result.get('alpha_notional_mm')
        if margin_ratio is not None and alpha_notional_mm is not None:
            margin_hint = (
                f"Alpha margin ratio ≈ {margin_ratio * 100:.1f}% (approximate): "
                f"{alpha_margin_mm:,.0f} MM margin ≈ {alpha_notional_mm:,.0f} MM notional."
            )
        else:
            margin_hint = ""

        return strip, body, margin_hint, formula
