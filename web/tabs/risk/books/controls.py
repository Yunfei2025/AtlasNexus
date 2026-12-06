# -*- coding: utf-8 -*-
"""Book toggle and column-visibility callbacks for Summary > Books."""

from __future__ import annotations

import dash
from dash import html
from dash.dependencies import Input, Output, State

from web.tabs.beta.data import THEME


def register_risk_book_control_callbacks(app):
    """Register the Summary > Books control callbacks."""

    # ── Beta / Alpha book toggle ────────────────────────────────────────────────
    _ACCENT = THEME['accent']
    _WARN = THEME['warning']
    
    def _book_btn_style(active: bool, accent: str):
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
    
    def _col_pill_style(active: bool):
        style = {
            'display': 'inline-flex', 'alignItems': 'center', 'gap': '5px',
            'padding': '3px 9px', 'borderRadius': '20px', 'fontSize': '10px',
            'fontWeight': '600', 'letterSpacing': '.05em', 'cursor': 'pointer',
            'border': f'1px solid {THEME["table_header"]}',
        }
        if active:
            style.update({'backgroundColor': 'rgba(61,139,212,0.25)', 'color': THEME['text_main'], 'borderColor': THEME['accent']})
        else:
            style.update({'color': THEME['text_sub']})
        return style
    
    def _col_pills_row(book: str, col_vis: dict):
        col_vis = col_vis or {}
        if book == 'alpha':
            return []  # the only pill (Volume) is Beta-only now
        names = {'volume': 'Col: Volume'}
        pills = []
        for k in ('volume',):
            style = _col_pill_style(bool(col_vis.get(k)))
            pills.append(html.Button(names[k], id=f'summary-col-pill-{k}', n_clicks=0, style=style))
        return pills
    
    @app.callback(
        [Output('summary-book-active', 'data'),
         Output('summary-book-beta-btn', 'style'),
         Output('summary-book-alpha-btn', 'style'),
         Output('summary-beta-table-container', 'style'),
         Output('summary-alpha-table-container', 'style'),
         Output('summary-col-pills-row', 'children')],
        [Input('summary-book-beta-btn', 'n_clicks'),
         Input('summary-book-alpha-btn', 'n_clicks'),
         Input('summary-col-visibility', 'data')],
        State('summary-book-active', 'data'),
        prevent_initial_call=True,
    )
    def _toggle_book(_beta_clicks, _alpha_clicks, col_vis, current_book):
        triggered = dash.ctx.triggered_id
        if triggered == 'summary-book-alpha-btn':
            book = 'alpha'
        elif triggered == 'summary-book-beta-btn':
            book = 'beta'
        else:
            book = current_book or 'beta'
    
        return (
            book,
            _book_btn_style(book == 'beta', _ACCENT),
            _book_btn_style(book == 'alpha', _WARN),
            {'minHeight': '60px', 'display': 'block' if book == 'beta' else 'none'},
            {'minHeight': '60px', 'display': 'block' if book == 'alpha' else 'none'},
            _col_pills_row(book, col_vis),
        )
    
    # ── Column-visibility pills ─────────────────────────────────────────────────
    @app.callback(
        Output('summary-col-visibility', 'data'),
        [Input('summary-col-pill-volume', 'n_clicks')],
        State('summary-col-visibility', 'data'),
        prevent_initial_call=True,
    )
    def _toggle_col_visibility(_vol_clicks, col_vis):
        col_vis = dict(col_vis or {})
        triggered = dash.ctx.triggered_id
        key = {
            'summary-col-pill-volume': 'volume',
        }.get(triggered)
        if key is None:
            raise dash.exceptions.PreventUpdate
        col_vis[key] = not col_vis.get(key, False)
        return col_vis

    # ── Top 4-metric Book Summary Strip ─────────────────────────────────────────
    @app.callback(
        Output('summary-books-kpi-strip', 'children'),
        [Input('summary-beta-rows-store', 'data'),
         Input('summary-alpha-rows-store', 'data'),
         Input('summary-book-active', 'data')],
    )
    def _update_books_kpi_strip(beta_rows, alpha_rows, active_book):
        from web.tabs.ui.styles import POS, NEG

        def _fnum(val):
            if val is None:
                return None
            s = str(val).replace(',', '').replace('%', '').strip()
            if not s or s == '—':
                return None
            try:
                return float(s)
            except (ValueError, TypeError):
                return None

        b_rows = [r for r in (beta_rows or []) if isinstance(r, dict) and r.get('Asset Name') not in ('TOTAL', None, '')]
        a_rows = [r for r in (alpha_rows or []) if isinstance(r, dict) and r.get('ID') not in ('TOTAL', None, '')]

        beta_cap = sum(v for r in b_rows if (v := _fnum(r.get('Capital (MM CNY)'))) is not None)
        alpha_margin = sum(v for r in a_rows if (v := _fnum(r.get('Margin (MM)'))) is not None)

        beta_mtm_vals = [v for r in b_rows if (v := _fnum(r.get('MtM (MM CNY)'))) is not None]
        alpha_mtm_vals = [v for r in a_rows if (v := _fnum(r.get('MtM Value (MM CNY)'))) is not None]
        has_mtm = bool(beta_mtm_vals or alpha_mtm_vals)
        total_mtm = sum(beta_mtm_vals) + sum(alpha_mtm_vals)

        def _kpi(label, value, color=THEME['text_main'], sub=None):
            return html.Div([
                html.Div(label, className='an-kpi-label'),
                html.Div([
                    html.Span(value, style={'color': color}),
                    html.Span(f"  {sub}", style={'fontSize': '11px', 'color': THEME['text_sub'], 'fontWeight': '400'}) if sub else None,
                ], className='an-kpi-value', style={'fontFamily': 'var(--font-mono)', 'fontSize': '16px', 'fontWeight': '600'}),
            ], className='an-kpi-cell')

        mtm_str = f"{total_mtm:+,.2f} MM" if has_mtm else "—"
        mtm_col = (POS if total_mtm >= 0 else NEG) if has_mtm else THEME['text_sub']

        return [
            _kpi("Beta Capital", f"¥{beta_cap:,.0f} MM" if b_rows else "—", THEME['accent']),
            _kpi("Alpha Margin", f"¥{alpha_margin:,.1f} MM" if a_rows else "—", THEME['warning']),
            _kpi("Active Positions", f"{len(b_rows) + len(a_rows)}", THEME['text_main'], f"({len(b_rows)}β / {len(a_rows)}α)"),
            _kpi("Book MtM P&L", mtm_str, mtm_col),
        ]
