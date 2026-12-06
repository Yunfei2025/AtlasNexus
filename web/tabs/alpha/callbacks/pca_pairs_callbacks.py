# -*- coding: utf-8 -*-
"""Sector PCA extremes strip on the Candidates Filters card: the 3 largest |Z| residuals, information only
(no trade / add buttons). Loads with the page and refreshes on every Scan."""

from __future__ import annotations

from dash import html
from dash.dependencies import Input, Output

from ..data import THEME, display_key
from ..sector_pca_screen import SPREAD_TYPE, top_extremes


def _chip(leg) -> html.Span:
    cheap = leg.zscore > 0
    color = THEME['success'] if cheap else THEME['danger']
    hl = f" · HL {leg.halflife:.0f}d" if leg.halflife is not None else ''
    return html.Span([
        html.Span(display_key(SPREAD_TYPE, leg.ticker), style={'color': 'var(--text-primary)', 'fontWeight': '600'}),
        html.Span(f" {leg.zscore:+.2f}", style={'color': color, 'fontFamily': 'var(--font-mono)'}),
        html.Span(f" {'cheap' if cheap else 'rich'}{hl}", style={'color': THEME['text_sub']}),
    ], title=f"R² {leg.r2 if leg.r2 is not None else 'n/a'} · stationary {leg.stationary or 'n/a'} · "
             f"{'turned' if leg.turned else 'still extending'}",
       style={'padding': '2px 8px', 'border': '1px solid var(--border-default)', 'borderRadius': '3px',
              'background': 'var(--surface-input)'})


def register_pca_pairs_callbacks(app) -> None:
    @app.callback(Output('alpha-pca-extremes', 'children'), Input('alpha-scan-btn', 'n_clicks'))
    def show_pca_extremes(_):
        try:
            legs = top_extremes(3)
        except Exception as exc:
            return html.Span(f"unavailable ({exc})", style={'color': THEME['text_sub']})
        if not legs:
            return html.Span("no data (run EOD)", style={'color': THEME['text_sub']})
        return [_chip(l) for l in legs]
