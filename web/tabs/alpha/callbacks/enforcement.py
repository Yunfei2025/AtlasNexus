# -*- coding: utf-8 -*-
"""Phase 5 UI enforcement (docs/plans/alpha_judgement_to_rules.md).

- Candidates card: a "non-default" badge when a frozen scan setting is changed; a scan run with one is logged.
- Individual backtest: a badge when the parameters differ from the instrument's preset / saved set; a run with
  them is logged as an experiment.
- Manual Add Trade: the reason status line (the add itself is refused without a reason, see correlation_callbacks).
"""
from __future__ import annotations

import dash
from dash import html
from dash.dependencies import Input, Output, State

from web.tabs.beta.data import THEME

from ..decision_log import BT_PARAM_IDS, SCAN_DEFAULTS, describe, log_decision, non_defaults

_BADGE = {'fontSize': '10px', 'fontWeight': '600', 'padding': '4px 8px', 'borderRadius': '4px',
          'border': f"1px solid {THEME['warning']}", 'color': THEME['warning'], 'marginBottom': '8px',
          'display': 'inline-block'}


def _badge(text: str):
    return html.Div(text, style=_BADGE)


def _bt_defaults(spread_type, instrument) -> dict:
    """{control id: (label, value)} of the instrument's own preset / saved parameters."""
    from .backtest_tab import _instrument_param_preset
    vals = _instrument_param_preset(spread_type, instrument)
    return {cid: (lab, vals[k]) for (cid, lab), k in zip(BT_PARAM_IDS, (
        'entry_z', 'exit_z', 'stop_z', 'min_hold', 'carry_z_weight', 'mr_lookback'))}


def register_enforcement_callbacks(app) -> None:
    scan_ids = list(SCAN_DEFAULTS)

    @app.callback(Output('alpha-frozen-badge', 'children'), [Input(c, 'value') for c in scan_ids])
    def scan_badge(*values):
        diffs = non_defaults(dict(zip(scan_ids, values)), SCAN_DEFAULTS)
        return _badge(f"⚠ Non-default scan settings: {describe(diffs)}. A scan run with them is logged.") if diffs else None

    @app.callback(Output('alpha-frozen-badge', 'title'), Input('alpha-scan-btn', 'n_clicks'),
                  [State(c, 'value') for c in scan_ids], prevent_initial_call=True)
    def log_scan(n, *values):
        diffs = non_defaults(dict(zip(scan_ids, values)), SCAN_DEFAULTS)
        if not n or not diffs:
            raise dash.exceptions.PreventUpdate
        log_decision('scan_non_default', 'Candidates scan', describe(diffs))
        return 'Logged'

    bt_ids = [c for c, _ in BT_PARAM_IDS]

    @app.callback(Output('bt-param-badge', 'children'),
                  [Input('bt-spread-type', 'value'), Input('bt-instrument', 'value')] + [Input(c, 'value') for c in bt_ids])
    def bt_badge(spread_type, instrument, *values):
        if not spread_type or not instrument:
            return None
        try:
            diffs = non_defaults(dict(zip(bt_ids, values)), _bt_defaults(spread_type, instrument))
        except Exception:
            return None
        return _badge(f"⚠ Experiment: {describe(diffs)}. The book trades the defaults; a run is logged.") if diffs else None

    @app.callback(Output('bt-param-badge', 'title'), Input('bt-run-individual-btn', 'n_clicks'),
                  [State('bt-spread-type', 'value'), State('bt-instrument', 'value')] + [State(c, 'value') for c in bt_ids],
                  prevent_initial_call=True)
    def log_bt(n, spread_type, instrument, *values):
        if not n or not spread_type or not instrument:
            raise dash.exceptions.PreventUpdate
        diffs = non_defaults(dict(zip(bt_ids, values)), _bt_defaults(spread_type, instrument))
        if not diffs:
            raise dash.exceptions.PreventUpdate
        log_decision('backtest_experiment', f'{spread_type}|{instrument}', describe(diffs))
        return 'Logged'

    @app.callback(Output('alpha-add-reason-status', 'children'), Input('alpha-add-trade-btn', 'n_clicks'),
                  [State('alpha-add-reason', 'value'), State('alpha-add-instrument', 'value')],
                  prevent_initial_call=True)
    def add_reason_status(n, reason, instrument):
        if not n:
            raise dash.exceptions.PreventUpdate
        if not str(reason or '').strip():
            return 'Type a reason first: manual adds bypass the scan and are logged.'
        return f'Added {instrument} (reason logged).' if instrument else ''
