# -*- coding: utf-8 -*-
"""Futures Desk > Monitor: status table, forward P&L vs expected cone, apply / halt actions."""

from __future__ import annotations

import time

from dash import dcc, html
from dash.dependencies import Input, Output, State
from dash.exceptions import PreventUpdate
import plotly.graph_objects as go

from futures.backtest.costs import describe_exits
from web.tabs.beta.data import THEME

from . import approvals, fills
from .monitor import (
    BAND_HORIZON, HAIRCUT, MIN_FORWARD_DAYS, RETIRE_DD_MULT, RETIRE_MIN_RUN, REVIEW_DAYS, band, computed_to_applied, monitor_rows,
)
from .today import _TH, _td, _row, _note, _table, _GREEN, _RED, _AMBER

_STATUS = {'ok': ('OK', _GREEN), 'early': ('Early', 'var(--text-muted)'),
           'watch': ('Watch', _AMBER), 'pause': ('Pause', _AMBER), 'paused': ('Paused', _AMBER), 'halted': ('Halted', _RED),
           'approved': ('Approved', _GREEN), 'paper': ('Paper', 'var(--text-secondary)'), 'retire': ('Retire', _RED)}


def computed_status(row):
    """The Monitor's verdict on a row: 'retire' when a retirement rule holds, else the band assessment."""
    return 'retire' if (row.get('retire') or {}).get('retire') else row['assessment']['status']


def _retire_cell(rt):
    if rt is None:
        return _td('—')
    if rt['retire']:
        return _td('RETIRE', _RED, bold=True)
    dd = f"DD {rt['drawdown'] * 100:.1f}/{rt['dd_limit'] * 100:.1f}%" if rt['dd_limit'] else f"DD {rt['drawdown'] * 100:.1f}%"
    run = f"run {rt['run']}/{rt['run_limit']}" if rt.get('run_limit') is not None else f"run {rt['run']}"
    return _td(f"{dd} · {run} · review in {rt['next_review_in']}d", 'var(--text-secondary)')


def _figure(row, watch_sig, halt_sig):
    ser, mean, std = row['fwd']['series'], row['mean'], row['std']
    n = len(ser)
    horizon = max(n + 5, BAND_HORIZON)
    x, mid, lo1, hi1 = band(mean, std, horizon, watch_sig)
    _, _, lo2, hi2 = band(mean, std, horizon, halt_sig)
    pct = lambda a: a * 100
    fig = go.Figure()
    fig.add_trace(go.Scatter(x=x, y=pct(lo2), mode='lines', line={'width': 0}, hoverinfo='skip', showlegend=False))
    fig.add_trace(go.Scatter(x=x, y=pct(hi2), mode='lines', line={'width': 0}, fill='tonexty',
                             fillcolor='rgba(230,103,103,0.10)', hoverinfo='skip', name=f'±{halt_sig:g}σ'))
    fig.add_trace(go.Scatter(x=x, y=pct(lo1), mode='lines', line={'width': 0}, hoverinfo='skip', showlegend=False))
    fig.add_trace(go.Scatter(x=x, y=pct(hi1), mode='lines', line={'width': 0}, fill='tonexty',
                             fillcolor='rgba(57,135,229,0.16)', hoverinfo='skip', name=f'±{watch_sig:g}σ'))
    fig.add_trace(go.Scatter(x=x, y=pct(mid), mode='lines', line={'width': 1, 'dash': 'dot', 'color': '#a4b6d2'},
                             name='expected', hovertemplate='day %{x}: %{y:.2f}%<extra>expected</extra>'))
    if n:
        fig.add_trace(go.Scatter(
            x=list(range(1, n + 1)), y=pct(ser.cumsum().values), mode='lines+markers',
            line={'width': 2, 'color': '#e9eef8'}, marker={'size': 5}, name='paper P&L',
            text=[f"{d:%Y-%m-%d}" for d in ser.index],
            hovertemplate='%{text}: %{y:.2f}%<extra>paper P&L</extra>'))
    fig.update_layout(
        height=210, template=THEME['chart_template'], paper_bgcolor='rgba(0,0,0,0)', plot_bgcolor='rgba(0,0,0,0)',
        font={'color': '#e9eef8', 'size': 10}, margin=dict(l=44, r=8, t=26, b=30), showlegend=False,
        title={'text': f"{row['product']} · {row['rec']['candidate']}" + (' · daily' if row.get('daily') else ''), 'font': {'size': 11}, 'x': 0.01, 'y': 0.96},
        xaxis={'title': {'text': 'forward trading day', 'font': {'size': 9}}, 'gridcolor': 'rgba(100,140,200,0.12)', 'rangemode': 'tozero'},
        yaxis={'title': {'text': 'return on notional, %', 'font': {'size': 9}}, 'gridcolor': 'rgba(100,140,200,0.12)', 'zeroline': True},
    )
    return fig


def monitor_view(rows, watch_sig, halt_sig, fills_summary=None):
    if not rows:
        return html.Div([
            html.Div("No approved strategies to monitor.", style={'fontSize': '12px', 'color': 'var(--text-primary)'}),
            _note("Approve a candidate in Research first (walk-forward → Approve)."),
        ])
    body, notes, graphs = [], [], []
    for r in rows:
        prod, rec = r['product'], r['rec']
        if 'error' in r:
            body.append(_row([_td(prod, left=True, bold=True), _td(rec['candidate']),
                              html.Td(f"unavailable: {r['error']}", colSpan=10,
                                      style={'padding': '5px 8px', 'fontSize': '10px', 'color': _RED})]))
            continue
        a, fwd = r['assessment'], r['fwd']
        n = len(fwd['series'])
        ret = fwd['series'].sum() * 100
        exp = HAIRCUT * r['mean'] * n * 100 if r['mean'] is not None else float('nan')
        comp = _STATUS[computed_status(r)]
        rt = r.get('retire')
        cur = _STATUS.get(r['current'], (r['current'], 'var(--text-muted)'))
        body.append(_row([
            _td(prod, left=True, bold=True),
            _td(rec['candidate'] + (f" · {describe_exits(rec['exits'])}" if rec.get('exits') else '')),
            _td(f"{rec['wf_last_day']}"), _td(str(n)),
            _td(f"{ret:+.2f}%", _GREEN if ret > 0 else (_RED if ret < 0 else 'var(--text-secondary)')),
            _td(f"{exp:+.2f}%"), _td('—' if a['z'] is None else f"{a['z']:+.1f}"),
            _td(f"{a['streak']} / {a['halt_at']}", _AMBER if a['streak'] >= max(a['halt_at'] - 2, 2) else 'var(--text-secondary)'),
            _td(str(fwd['trades'])), _retire_cell(rt), _td(comp[0], comp[1], bold=True), _td(cur[0], cur[1], bold=True),
        ]))
        name = f"{prod}{' daily' if r.get('daily') else ''}"
        if rt and rt['retire'] and r['current'] != 'halted':
            notes.append(_note(f"{name}: RETIRE by rule: {'; '.join(rt['reasons'])}. Apply statuses retires it (it leaves "
                               f"the book and is logged, so it is not re-approved on the same evidence).", _RED))
        for why in a['reasons']:
            notes.append(_note(f"{prod}: {why}", _STATUS[a['status']][1]))
        fs = (fills_summary or {}).get(r['key'])
        if fs and fs.get('over') and r['current'] != 'paper':
            gap = fs['real_bp'] - fs['paper_bp'] if fs['trips'] else None
            notes.append(_note(f"{name}: your slippage ({fs['mean_bp']:+.2f}bp) is above the assumed half-spread "
                               f"({fs['assumed_bp']:.2f}bp)" + (f"; you are {gap:+.1f}bp behind paper over {fs['trips']} round "
                               f"trips" if gap is not None else '') + ". That is execution, not the strategy: the "
                               f"retirement rules judge the paper record. Fix the fills (limit orders, quieter times, "
                               f"smaller size) rather than switching strategy.", _AMBER))
        if r['current'] == 'paper':
            ok, why = approvals.promote_check(fwd)
            notes.append(_note(f"{prod}{' daily' if r.get('daily') else ''} is on paper, not traded: "
                               + (f"ready to promote ({why})." if ok else f"not ready to promote: {why}."),
                               _GREEN if ok else 'var(--text-muted)'))
        if r['current'] == 'halted' and (rec.get('status_reason') or '').startswith('retired by rule'):
            notes.append(_note(f"{name} is retired ({rec.get('status_reason', '')}, {rec.get('status_at', '')}): pick "
                               f"another candidate in Research; this one can return only on evidence that ends "
                               f"{approvals.RETIRE_COOLDOWN_DAYS} days after its retirement.", _RED))
        elif r['current'] == 'paused':
            notes.append(_note(f"{name} is paused ({rec.get('status_reason', '')}, {rec.get('status_at', '')}): it sits out "
                               f"while its paper P&L is below the band and returns by itself on Apply statuses once back "
                               f"inside.", _AMBER))
        elif r['current'] == 'halted':
            notes.append(_note(f"{prod} is halted ({rec.get('status_reason', '')}, {rec.get('status_at', '')}); "
                               "re-run the walk-forward and approve again in Research to resume.", _RED))
        graphs.append(dcc.Graph(figure=_figure(r, watch_sig, halt_sig), config={'displayModeBar': False}))
    head = ["Product", "Strategy", "Evidence to", "Fwd days", "Fwd return", "Expected", "z", "Losing streak / halts at",
            "Round trips", "Retire rules", "Computed", "Stored"]
    return html.Div([
        _table(head, body), *notes,
        _note(f"Retirement rules (set before trading, judged on the paper replay, not your fills): retire when the "
              f"longest forward losing run is longer than the evidence's worst and at least {RETIRE_MIN_RUN} days; when the forward drawdown is beyond "
              f"{RETIRE_DD_MULT:g}x the evidence's worst; or when the forward Sharpe since approval is below 0 at a "
              f"review checkpoint (every {REVIEW_DAYS} forward days, about 6 months). Nothing else retires a strategy: "
              f"a strategy with a true Sharpe of 1 loses money over 3 months about a third of the time, so bad weeks "
              f"between checkpoints are expected. Retire rules column = drawdown / limit · losing run / its "
              f"limit · trading days to the next review. For daily strategies the drawdown limit is wide (years of "
              f"low-Sharpe evidence hold deep drawdowns), so the review checkpoint is the rule that binds."),
        retired_view(),
        html.Div(graphs, style={'display': 'grid', 'gridTemplateColumns': 'repeat(auto-fit, minmax(340px, 1fr))',
                                'gap': '8px', 'marginTop': '10px'}),
        _note(f"Paper replay of each approved strategy (default parameters, its approved cost; intraday ones flat at the close, daily ones held overnight) "
              f"on the local contract files for the trading days after its walk-forward ended; it is not your "
              f"actual fills. Expected path = {HAIRCUT:g} × the walk-forward's mean daily return (haircut for "
              f"selection bias); bands = ±σ·√days from the walk-forward's daily volatility. With fewer than "
              f"{MIN_FORWARD_DAYS} forward days the status stays Early. Return is on notional, before position sizing."),
    ])


def fills_view(rows=None, summ=None):
    """Your fills against the paper strategy: slippage per fill vs the half-spread the walk-forward assumed, and
    your round-trip P&L vs the paper one. Empty until tickets are marked done with a fill."""
    rows = fills.fill_rows() if rows is None else rows
    title = html.Div("Your fills vs paper", style={'fontSize': '12px', 'fontWeight': '600', 'marginTop': '14px',
                                                   'color': 'var(--text-secondary)'})
    if not rows:
        return html.Div([title, _note("No fills logged yet. In the Live monitor's order tickets, tick Done and type "
                                      "your fill price: each fill is compared with the signal price the backtest "
                                      "trades at.")])
    summ = fills.summary(rows) if summ is None else summ
    body = []
    for r in summ:
        over = r['over']
        slip_col = _RED if over else (_GREEN if over is False else 'var(--text-secondary)')
        gap = r['real_bp'] - r['paper_bp']
        body.append(_row([
            _td(r['strategy'], left=True, bold=True), _td(str(r['fills'])),
            _td('—' if r['mean_ticks'] is None else f"{r['mean_ticks']:+.1f}"),
            _td(f"{r['mean_bp']:+.2f}", slip_col, bold=True),
            _td('—' if r['assumed_bp'] is None else f"{r['assumed_bp']:.2f}"),
            _td(f"{r['worst_bp']:+.2f}"), _td(str(r['trips'])),
            _td(f"{r['real_bp']:+.1f}" if r['trips'] else '—'), _td(f"{r['paper_bp']:+.1f}" if r['trips'] else '—'),
            _td(f"{gap:+.1f}" if r['trips'] else '—', _RED if r['trips'] and gap < 0 else 'var(--text-secondary)'),
        ]))
    head = ["Strategy", "Fills", "Mean slip (ticks)", "Mean slip (bp)", "Assumed (bp/side)", "Worst (bp)",
            "Round trips", "Your P&L (bp)", "Paper P&L (bp)", "You − paper (bp)"]
    flagged = [r['strategy'] for r in summ if r['over']]
    out = [title, _table(head, body)]
    if flagged:
        out.append(_note(f"Slippage above the backtest's assumed half-spread: {', '.join(flagged)}. The walk-forward "
                         f"Sharpe overstates what you get; fix the execution or keep the size small.", _RED))
    out.append(_note("Slippage = your fill against the ticket's signal price, positive = worse for you, per fill. "
                     "The backtest fills at the signal price plus the assumed half-spread (plus fees, which are the "
                     "same for you), so a mean slippage at or below the assumed value keeps the measured edge. "
                     "P&L per round trip is on the entry price, before fees. Fills logged before 2026-12-01 have "
                     "no signal price and are left out."))
    return html.Div(out)


def retired_view(log=None):
    """The retirement log: how many strategies were dropped and why. A long list in a short time is the
    switching loop the rules are meant to stop."""
    log = approvals.load_retired() if log is None else log
    if not log:
        return _note("Retired strategies: none yet.")
    body = [_row([_td(r['retired_at'][:10], left=True), _td(r['key'], bold=True), _td(r['candidate']),
                  _td(r.get('was') or '—'), _td('—' if r.get('fwd_days') is None else str(r['fwd_days'])),
                  _td('; '.join(r['reasons']))]) for r in reversed(log)]
    return html.Div([
        html.Div(f"Retired strategies ({len(log)})", style={'fontSize': '11px', 'fontWeight': '600', 'marginTop': '10px',
                                                            'color': 'var(--text-secondary)'}),
        _table(["Retired", "Key", "Strategy", "Was", "Fwd days", "Rule"], body),
        _note(f"A retired strategy can be approved again for the same product only on evidence that ends "
              f"{approvals.RETIRE_COOLDOWN_DAYS} days after its retirement."),
    ])


def register_monitor_callbacks(app):
    thresholds = [State('fd-mon-watch', 'value'), State('fd-mon-halt', 'value'), State('fd-mon-losses', 'value')]

    def _params(w, h, n):
        if not all(isinstance(v, (int, float)) and v > 0 for v in (w, h, n)) or w >= h:
            return None
        return float(w), float(h), int(n)

    @app.callback(
        [Output('fd-mon-container', 'children'), Output('fd-mon-pick', 'options'), Output('fd-mon-health', 'data')],
        [Input('fd-data-stamp', 'data'), Input('fd-subtabs', 'value'), Input('fd-mon-watch', 'value'),
         Input('fd-mon-halt', 'value'), Input('fd-mon-losses', 'value')],
    )
    def fd_monitor(_stamp, subtab, watch, halt, losses):
        if subtab != 'monitor':
            raise PreventUpdate
        p = _params(watch, halt, losses)
        if p is None:
            return html.Div("Watch σ must be positive and below Halt σ; losing days must be positive.",
                            style={'color': _RED, 'fontSize': '11px'}), [], {}
        try:
            rows = monitor_rows(*p)
            opts = [{'label': f"{r['product']} · {r['rec']['candidate']}"
                              + (f" ({r['current']})" if r['current'] in ('halted', 'paper') else ''),
                     'value': r['key']} for r in rows]   # halted ones too, so they can be seen
            health = {r['key']: computed_status(r) for r in rows if 'assessment' in r}
            try:
                frows = fills.fill_rows()
                fsum = fills.summary(frows) if frows else []
                fv = fills_view(frows, fsum)
            except Exception as e:
                fsum, fv = [], _note(f"Fills report unavailable: {e}", _RED)
            return html.Div([monitor_view(rows, p[0], p[1], {f['strategy']: f for f in fsum}), fv]), opts, health
        except Exception as e:
            return html.Div(f"Monitor unavailable: {e}", style={'color': _RED, 'fontSize': '11px'}), [], {}

    @app.callback(
        [Output('fd-mon-note', 'children'), Output('fd-data-stamp', 'data', allow_duplicate=True)],
        Input('fd-mon-apply', 'n_clicks'), thresholds, prevent_initial_call=True,
    )
    def fd_apply(_n, watch, halt, losses):
        p = _params(watch, halt, losses)
        if p is None:
            return "Fix the thresholds first.", no_stamp()
        changed = []
        for r in monitor_rows(*p):
            if 'error' in r:
                continue
            rt = r.get('retire') or {}
            if rt.get('retire') and r['current'] != 'halted':
                approvals.retire(r['key'], rt['reasons'], fwd_days=len(r['fwd']['series']))
                changed.append(f"{r['product']}{' daily' if r.get('daily') else ''} → retired")
                continue
            new = computed_to_applied(r['current'], r['assessment']['status'])
            if new != r['current']:
                reason = '; '.join(r['assessment']['reasons']) or 'back within the band'
                set_status(r['key'], new, reason)
                changed.append(f"{r['product']}{' daily' if r.get('daily') else ''} → {new}")
        msg = "Applied: " + (', '.join(changed) if changed else "no status changes") + "."
        return msg, {'t': time.time(), 'msg': msg}

    @app.callback(
        [Output('fd-mon-note', 'children', allow_duplicate=True),
         Output('fd-data-stamp', 'data', allow_duplicate=True)],
        Input('fd-mon-halt-now', 'n_clicks'), State('fd-mon-pick', 'value'), prevent_initial_call=True,
    )
    def fd_halt_now(_n, product):
        if not product:
            return "Pick a product to halt.", no_stamp()
        set_status(product, 'halted', 'halted manually')
        msg = f"{product} halted manually; it leaves today's book until re-approved in Research."
        return msg, {'t': time.time(), 'msg': msg}


    @app.callback(
        [Output('fd-mon-note', 'children', allow_duplicate=True),
         Output('fd-data-stamp', 'data', allow_duplicate=True)],
        Input('fd-mon-promote', 'n_clicks'), [State('fd-mon-pick', 'value')] + thresholds, prevent_initial_call=True,
    )
    def fd_promote(_n, key, watch, halt, losses):
        if not key:
            return "Pick a paper strategy to promote.", no_stamp()
        msg = promote(key, _params(watch, halt, losses) or (1.0, 2.0, 5))
        return msg, ({'t': time.time(), 'msg': msg} if msg.startswith('Promoted') else no_stamp())


def promote(key, params=(1.0, 2.0, 5)):
    """Promote a paper strategy (key 'IM' or 'IM|1D') to 'approved' when its forward replay passes
    approvals.promote_check. Returns the message shown under the buttons."""
    row = next((r for r in monitor_rows(*params) if r['key'] == key), None)
    if row is None:
        return f"{key} is not in the Monitor (is it in the portfolio?)."
    if row['current'] != 'paper':
        return f"{key} is {row['current']}, not on paper: nothing to promote."
    if 'error' in row:
        return f"{key}: forward replay unavailable ({row['error']})."
    if (row.get('retire') or {}).get('retire'):
        return f"{key} stays on paper: a retirement rule holds ({'; '.join(row['retire']['reasons'])})."
    ok, why = approvals.promote_check(row['fwd'])
    if not ok:
        return f"{key} stays on paper: {why}."
    set_status(key, 'approved', f"promoted from paper: {why}")
    return f"Promoted {key} to live: {why}. It enters today's book."


def set_status(key, status, reason):
    """Store a status for an intraday approval (key 'IM') or a daily one (key 'IM|1D')."""
    if key.endswith('|1D'):
        return approvals.set_status_daily(key[:-3], status, reason)
    return approvals.set_status(key, status, reason)


def no_stamp():
    from dash import no_update
    return no_update
