# -*- coding: utf-8 -*-
"""Futures Desk > Monitor: the options playbook. Static instructions for the two option uses agreed on 2026-12-04:
overnight gap protection for the daily strategies, and debit spreads for exposure to contracts too big for the
CNY 300k margin budget (IM). Nothing here trades or is backtested; option trades are logged as manual trades."""

from __future__ import annotations

from dash import html

_H = {'fontSize': '11px', 'fontWeight': '700', 'color': 'var(--text-primary)', 'margin': '10px 0 4px'}
_P = {'fontSize': '10px', 'color': 'var(--text-secondary)', 'margin': '2px 0', 'lineHeight': '1.5'}
_LI = {'fontSize': '10px', 'color': 'var(--text-secondary)', 'lineHeight': '1.5'}
_WARN = {**_P, 'color': 'var(--accent-amber, #d4a017)'}


def _ul(items):
    return html.Ul([html.Li(i, style=_LI) for i in items], style={'margin': '2px 0 4px', 'paddingLeft': '18px'})


def _ol(items):
    return html.Ol([html.Li(i, style=_LI) for i in items], style={'margin': '2px 0 4px', 'paddingLeft': '18px'})


def playbook_view():
    return html.Div([
        html.P("Two uses only. Options are not a general substitute for futures here: futures margin is a deposit you "
               "get back, an option premium is spent, and holding options all the time costs more than these "
               "strategies earn. Option prices below are rough (about 20% volatility): check real quotes first.", style=_P),

        html.Div("1. Overnight gap protection (daily strategies: TL, AU, AG, JM)", style=_H),
        html.P("The safety stop is checked in trading hours only. When the price opens beyond it after a weekend or "
               "holiday, the fill is at the open, so the loss can run well past the stop.", style=_P),
        html.P("When to protect: only when gap risk is concentrated, never every night.", style=_P),
        _ul([
            "Long holidays: Spring Festival and National Day (exchanges shut for a week or more while foreign markets "
            "trade). Decide on the last trading day before the break.",
            "Gold and silver on major US event nights: FOMC, US CPI, non-farm payrolls.",
            "Ordinary nights and weekends: no protection; the stop and position sizing cover them.",
        ]),
        html.P("How (pick one):", style=_P),
        _ol([
            "Default, free: halve each daily position on the last trading day before a long holiday (close half the "
            "lots near the close), and restore it on the first trading day after. Log both as manual trades with "
            "the note 'holiday half'.",
            "Keep full size and buy a put (for a long) or a call (for a short) about 5% beyond the current price, expiring "
            "just after the holiday, one option per futures lot (same underlying size). Rough cost for a 2-week "
            "option: about 0.2% of notional (about CNY 1.5k per AU lot). Let it expire, or sell it on the first day "
            "back if it still has value.",
        ]),
        html.P("Where it applies: AU has listed options (SHFE). AG and JM: ask your broker whether options are listed and "
               "liquid enough; if not, use the halve-the-position way. TL has no listed options and rarely gaps past its "
               "stop: halve it before long holidays if you want protection.", style=_P),
        html.P("Do not buy protection continuously: a 1-month 5% put on gold costs about 0.5-0.6% of notional, about "
               "7% a year if rolled, more than a trend strategy earns.", style=_WARN),

        html.Div("2. Debit spreads (exposure to IM within the CNY 300k margin budget)", style=_H),
        html.P("Not now: only after the daily trend book (TL, AU, AG, JM) has held up on paper at the review (end of "
               "February 2027), and only if you want IM in the trend book. One IM futures lot is about CNY 1.2M "
               "notional, too big for equal risk at 300k.", style=_P),
        html.P("Long signal (call debit spread on CSI 1000 options, MO):", style=_P),
        _ol([
            "Buy a call with the strike nearest the index, 1-2 months to expiry.",
            "Sell a call with a strike about 5% higher, same expiry, same number of contracts.",
            "Rough figures for one spread at CSI 1000 about 6,200: cost about 1.7% of notional (about CNY 10k), which "
            "is the most you can lose; most you can gain about 5% minus the cost (about CNY 20k); exposure about 1/6 "
            "of an IM futures lot. The sold call is covered by the bought one: confirm the margin with your broker.",
        ]),
        html.P("Short signal: the mirror trade, a put debit spread (buy a put near the index, sell a put about 5% lower).",
               style=_P),
        html.P("Managing it:", style=_P),
        _ul([
            "Open when the IM daily trend signal turns on; close the whole spread when it flips or goes flat.",
            "With about one week left to expiry and the signal still on, roll: close it and open the next month's.",
            "Size: count each spread as its exposure (about 1/6 IM lot) inside the per-product risk budget on Today.",
            "Log every leg as a manual trade (product IM, contract = the option code, note 'debit spread' and the "
            "strikes). The paper results are futures-based and will not match option P&L: review it separately in "
            "the CSV export.",
        ]),
        html.P("Trade-offs: the upside is capped at the upper strike (it cuts a trend strategy's biggest winners), and the "
               "options lose value while the trend stalls. Do not use options for the intraday strategies: their "
               "bid-offer is too wide for intraday edges.", style=_WARN),
    ])
