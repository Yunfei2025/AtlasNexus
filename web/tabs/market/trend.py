# -*- coding: utf-8 -*-
"""TREND tab for the AtlasNexus Daily Beta Book.

Provides:
  build_trend_layout()        – Dash layout component tree
  register_trend_callbacks()  – registers callbacks onto a given Dash app instance

Series data comes from the pre-computed ``trend-fig.obj`` pickle written by the
EOD pipeline (curves / factor engine).  The file is a ``dict[str, go.Figure]``
keyed by the same series identifiers used in the selector below.
"""

from __future__ import annotations

import os
from dash import dcc, html
from dash.dependencies import Input, Output

# ── Shared theme (aligned with the rest of Beta Book) ─────────────────────────
from web.tabs.ui.styles import book_theme, restyle_figure

THEME = book_theme("market")


def _place_group_labels(fig: dict) -> None:
    """Put "FUNDING RATES" / "CURVE FACTORS" at the top-left of rows 2 and 3.

    Figures pickled before 2026-11-29 placed them at y=0.685/0.355, inside the
    row above. Row tops are read from the y-axis domains, so this also holds
    if plotTrend's row heights change.
    """
    layout = fig.get("layout", {})
    tops = sorted({round(ax["domain"][1], 6) for k, ax in layout.items()
                   if k.startswith("yaxis") and isinstance(ax, dict) and ax.get("domain")},
                  reverse=True)
    if len(tops) < 3:
        return
    targets = {"FUNDING RATES": tops[1], "CURVE FACTORS": tops[2]}
    for ann in layout.get("annotations") or []:
        if isinstance(ann, dict) and ann.get("text") in targets:
            ann["y"] = targets[ann["text"]]
            ann["yanchor"] = "bottom"

# Marker key — mirrors the hero chart's trace colors/symbols (see
# curves/utils/plot.py TREND_THEME) so the legend lives outside the plot.
_MARKER_KEY = [
    {"kind": "line",   "color": "#ef4444", "label": "Series"},
    {"kind": "line",   "color": "#5b9bd5", "label": "Trend Line"},
    {"kind": "glyph",  "color": "#f5a623", "glyph": "▼", "label": "Local Max"},
    {"kind": "glyph",  "color": "#46c46e", "glyph": "▲", "label": "Local Min"},
    {"kind": "glyph",  "color": "#ef4444", "glyph": "✕", "label": "Downward Confirmed"},
    {"kind": "glyph",  "color": "#5b9bd5", "glyph": "✚", "label": "Upward Confirmed"},
]

# ── Dropdown options (disabled items act as visual group separators) ───────────
_OPTIONS = [
    {"label": "── Treasury Yields ──────────",   "value": "__t__",    "disabled": True},
    {"label": "1Y Treasury",                      "value": "中债国债到期收益率:1年"},
    {"label": "5Y Treasury",                      "value": "中债国债到期收益率:5年"},
    {"label": "10Y Treasury",                     "value": "中债国债到期收益率:10年"},
    {"label": "30Y Treasury",                     "value": "中债国债到期收益率:30年"},
    {"label": "── Treasury Slopes ─────────",    "value": "__ts__",   "disabled": True},
    {"label": "5Y − 1Y Treasury",                 "value": "中债国债到期收益率:5年-1年"},
    {"label": "10Y − 5Y Treasury",                "value": "中债国债到期收益率:10年-5年"},
    {"label": "30Y − 10Y Treasury",               "value": "中债国债到期收益率:30年-10年"},
    {"label": "── FR007 IRS ──────────────",     "value": "__irs__",  "disabled": True},
    {"label": "1Y FR007",                         "value": "FR007S1Y.IR"},
    {"label": "2Y FR007",                         "value": "FR007S2Y.IR"},
    {"label": "5Y FR007",                         "value": "FR007S5Y.IR"},
    {"label": "── IRS Slopes ───────────────",   "value": "__irss__", "disabled": True},
    {"label": "2Y − 1Y FR007",                    "value": "FR007:2Y-1Y"},
    {"label": "5Y − 2Y FR007",                    "value": "FR007:5Y-2Y"},
    {"label": "5Y − 1Y FR007",                    "value": "FR007:5Y-1Y"},
    {"label": "── Bond-Swap Spreads ────────",   "value": "__bsw__",  "disabled": True},
    {"label": "TBond − FR007  1Y",                "value": "TBond-FR007:1Y"},
    {"label": "TBond − FR007  2Y",                "value": "TBond-FR007:2Y"},
    {"label": "TBond − FR007  5Y",                "value": "TBond-FR007:5Y"},
]

# Label lookup used by the chart title
_LABEL_MAP: dict[str, str] = {
    o["value"]: o["label"]
    for o in _OPTIONS
    if not o.get("disabled")
}

# ── Quick-access buttons (value, display label) ────────────────────────────────
_QUICK = [
    ("中债国债到期收益率:1年",   "1Y Tsy"),
    ("中债国债到期收益率:5年",   "5Y Tsy"),
    ("中债国债到期收益率:10年",  "10Y Tsy"),
    ("中债国债到期收益率:30年",  "30Y Tsy"),
    ("中债国债到期收益率:5年-1年",  "5s1s"),
    ("中债国债到期收益率:10年-5年", "10s5s"),
    ("中债国债到期收益率:30年-10年","30s10s"),
    ("FR007S1Y.IR",  "IRS 1Y"),
    ("FR007S2Y.IR",  "IRS 2Y"),
    ("FR007S5Y.IR",  "IRS 5Y"),
    ("FR007:2Y-1Y",  "IRS 2s1s"),
    ("FR007:5Y-2Y",  "IRS 5s2s"),
    ("FR007:5Y-1Y",  "IRS 5s1s"),
    ("TBond-FR007:1Y", "BdSwap 1Y"),
    ("TBond-FR007:2Y", "BdSwap 2Y"),
    ("TBond-FR007:5Y", "BdSwap 5Y"),
]

_BTN_BASE = {
    "width": "100%",
    "padding": "5px 8px",
    "background": "transparent",
    "color": "var(--text-secondary)",
    "border": "none",
    "borderRadius": "3px",
    "cursor": "pointer",
    "fontSize": "10px",
    "textAlign": "left",
    "fontFamily": "inherit",
    "transition": "all 0.12s",
}

_BTN_ACTIVE = {
    **_BTN_BASE,
    "background": "var(--accent-cyan)",
    "color": "var(--text-on-accent)",
}


def _marker_key() -> html.Div:
    """Marker legend lifted out of the chart."""
    items = []
    for m in _MARKER_KEY:
        if m["kind"] == "line":
            swatch = html.Div(style={
                "width": "18px", "height": "2px",
                "background": m["color"], "borderRadius": "1px",
                "flexShrink": "0",
            })
        else:
            swatch = html.Span(m["glyph"], style={
                "color": m["color"], "fontSize": "11px",
                "width": "14px", "display": "inline-block", "textAlign": "center",
            })
        items.append(html.Div(
            [swatch, html.Span(m["label"])],
            style={
                "display": "flex", "alignItems": "center", "gap": "5px",
                "color": "var(--text-secondary)", "fontSize": "10px",
            },
        ))
    return html.Div(
        items,
        style={
            "display": "flex",
            "flexWrap": "wrap",
            "gap": "14px",
            "padding": "6px 12px",
            "background": "var(--surface-panel)",
            "border": "1px solid var(--border-strong)",
            "borderRadius": "4px",
        },
    )


def _section_label(text: str) -> html.Div:
    return html.Div(
        text,
        style={
            "color": THEME["accent"],
            "fontSize": "10px",
            "fontWeight": "bold",
            "letterSpacing": "0.8px",
            "textTransform": "uppercase",
            "marginTop": "12px",
            "marginBottom": "6px",
        },
    )


def build_trend_layout() -> html.Div:
    """Return the TREND tab content for the Market section."""

    quick_buttons = [
        html.Button(
            label,
            id=f"an-trend-btn-{val.replace(':', '-').replace('中债国债到期收益率:', 'tsy').replace('.', '_')}",
            n_clicks=0,
            style=_BTN_ACTIVE if val == "中债国债到期收益率:10年" else _BTN_BASE,
            className="qs-chip",
        )
        for val, label in _QUICK
    ]

    _lbl = {
        "color": "var(--text-muted)",
        "fontSize": "9px",
        "textTransform": "uppercase",
        "letterSpacing": "0.07em",
        "fontWeight": "600",
        "marginBottom": "6px",
        "display": "block",
    }

    return html.Div(
        [
            html.Div(
                [
                    # ── Left sidebar: Series panel + Quick Select panel ──────────
                    html.Div(
                        [
                            # Series panel (top)
                            html.Div(
                                [
                                    html.Div("Series", style=_lbl),
                                    dcc.Dropdown(
                                        id="an-trend-type",
                                        options=_OPTIONS,
                                        value="中债国债到期收益率:10年",
                                        clearable=False,
                                        optionHeight=28,
                                        style={"fontSize": "11px"},
                                    ),
                                ],
                                style={
                                    "background": "var(--surface-panel)",
                                    "border": "1px solid var(--border-strong)",
                                    "borderRadius": "4px 4px 0 0",
                                    "borderBottom": "none",
                                    "padding": "10px 12px",
                                },
                            ),
                            # Quick Select panel (bottom, flex to fill remaining height)
                            html.Div(
                                [
                                    html.Div("Quick Select", style=_lbl),
                                    html.Div(
                                        quick_buttons,
                                        style={
                                            "display": "flex",
                                            "flexDirection": "column",
                                            "gap": "2px",
                                            "overflowY": "auto",
                                            "maxHeight": "520px",
                                        },
                                    ),
                                ],
                                style={
                                    "background": "var(--surface-panel)",
                                    "border": "1px solid var(--border-strong)",
                                    "borderRadius": "0 0 4px 4px",
                                    "borderTop": "1px solid var(--border-default)",
                                    "padding": "10px 12px",
                                    "flex": "1",
                                    "minHeight": "0",
                                },
                            ),
                        ],
                        style={
                            "width": "190px",
                            "minWidth": "190px",
                            "flexShrink": "0",
                            "display": "flex",
                            "flexDirection": "column",
                            "alignSelf": "stretch",
                        },
                    ),

                    # ── Main content ─────────────────────────────────────────────
                    html.Div(
                        [
                            # Header: series title + "Updated" timestamp
                            html.Div(
                                id="an-trend-info",
                                style={
                                    "display": "flex",
                                    "alignItems": "baseline",
                                    "gap": "10px",
                                    "marginBottom": "10px",
                                },
                            ),
                            # Legend strip
                            _marker_key(),
                            # Chart
                            html.Div(
                                dcc.Graph(
                                    id="an-trend-graph",
                                    style={"height": "clamp(560px, 72vh, 820px)"},
                                    config={
                                        "displayModeBar": False,
                                        "displaylogo": False,
                                        "scrollZoom": True,
                                        "modeBarButtonsToRemove": [
                                            "select2d", "lasso2d", "autoScale2d",
                                            "zoomIn2d", "zoomOut2d", "toggleSpikelines",
                                            "hoverClosestCartesian", "hoverCompareCartesian",
                                        ],
                                        "toImageButtonOptions": {
                                            "format": "svg",
                                            "filename": "trend_chart",
                                        },
                                    },
                                    figure={
                                        "data": [],
                                        "layout": {
                                            "plot_bgcolor": 'rgba(0,0,0,0)',
                                            "paper_bgcolor": 'rgba(0,0,0,0)',
                                            "font": {"color": THEME["text_main"]},
                                            "xaxis": {"color": THEME["text_sub"]},
                                            "yaxis": {"color": THEME["text_sub"]},
                                            "annotations": [{
                                                "text": "Select a series — run EOD to generate data",
                                                "xref": "paper", "yref": "paper",
                                                "x": 0.5, "y": 0.5,
                                                "showarrow": False,
                                                "font": {"size": 13, "color": THEME["text_sub"]},
                                            }],
                                        },
                                    },
                                ),
                                className="an-card",
                                style={"marginTop": "10px"},
                            ),
                        ],
                        style={"flex": "1", "minWidth": "0"},
                    ),
                ],
                style={
                    "display": "flex",
                    "flexDirection": "row",
                    "gap": "12px",
                    "alignItems": "flex-start",
                },
            ),
        ],
        style={
            "padding": "10px 0 16px",
            "margin": "10px",
        },
    )


# ── Callbacks ──────────────────────────────────────────────────────────────────

def register_trend_callbacks(app) -> None:
    """Register all TREND tab callbacks onto *app*."""

    # Pickle cache keyed by path → (mtime, object)
    _cache: dict[str, tuple[float, object]] = {}

    def _load_pickle_cached(path: str) -> object:
        try:
            mtime = os.path.getmtime(path)
        except FileNotFoundError:
            raise
        hit = _cache.get(path)
        if hit and hit[0] == mtime:
            return hit[1]
        import pickle
        with open(path, "rb") as fh:
            obj = pickle.load(fh)
        _cache[path] = (mtime, obj)
        return obj

    def _empty_figure(msg: str) -> dict:
        return {
            "data": [],
            "layout": {
                "plot_bgcolor": 'rgba(0,0,0,0)',
                "paper_bgcolor": 'rgba(0,0,0,0)',
                "font": {"color": THEME["text_sub"]},
                "xaxis": {"visible": False},
                "yaxis": {"visible": False},
                "annotations": [
                    {
                        "text": msg,
                        "xref": "paper",
                        "yref": "paper",
                        "x": 0.5,
                        "y": 0.5,
                        "showarrow": False,
                        "font": {"size": 13, "color": THEME["text_sub"]},
                    }
                ],
            },
        }

    # ── Quick-select buttons: each writes to the dropdown ──────────────────────
    # Build the list of output/input mappings at registration time so Dash sees
    # them as individual Input objects (pattern-matching not needed).
    _quick_btn_ids = [
        f"an-trend-btn-{val.replace(':', '-').replace('中债国债到期收益率:', 'tsy').replace('.', '_')}"
        for val, _label in _QUICK
    ]
    _quick_btn_values = [val for val, _label in _QUICK]

    @app.callback(
        Output("an-trend-type", "value"),
        [Input(btn_id, "n_clicks") for btn_id in _quick_btn_ids],
        prevent_initial_call=True,
    )
    def _quick_select(*n_clicks_list):
        import dash
        ctx = dash.callback_context
        if not ctx.triggered:
            raise dash.exceptions.PreventUpdate
        triggered_id = ctx.triggered[0]["prop_id"].split(".")[0]
        try:
            idx = _quick_btn_ids.index(triggered_id)
            return _quick_btn_values[idx]
        except ValueError:
            raise dash.exceptions.PreventUpdate

    # ── Highlight the quick-select button matching the active series ───────────
    @app.callback(
        [Output(btn_id, "style") for btn_id in _quick_btn_ids],
        Input("an-trend-type", "value"),
    )
    def _highlight_active_quick_select(ctype):
        return [_BTN_ACTIVE if val == ctype else _BTN_BASE for val in _quick_btn_values]

    # ── Main chart callback ────────────────────────────────────────────────────
    @app.callback(
        Output("an-trend-graph", "figure"),
        Output("an-trend-info", "children"),
        Input("data-refresh", "n_intervals"),
        Input("an-trend-type", "value"),
    )
    def _update_trend(n_intervals, ctype):
        import datetime
        import plotly.graph_objs as go

        label = _LABEL_MAP.get(ctype, ctype)
        timestamp = datetime.datetime.now().strftime("%H:%M:%S")

        try:
            from settings.paths import DIR_INPUT
            path = os.path.join(str(DIR_INPUT), "trend-fig.obj")
            figures = _load_pickle_cached(path)

            fig = figures.get(ctype)
            if fig is None:
                return (
                    _empty_figure(f"No data for: {label}"),
                    f"Series not found in trend-fig.obj: {ctype}",
                )

            fig = go.Figure(fig)
            legacy_td_prefixes = ("TD ", "TDST ")
            fig.data = tuple(
                trace for trace in fig.data
                if not (getattr(trace, "name", "") or "").startswith(legacy_td_prefixes)
            )

            # Convert to dict for safe mutation
            if hasattr(fig, "to_dict"):
                fig = fig.to_dict()
            else:
                import copy
                fig = copy.deepcopy(fig)

            # Figure is pickled at EOD by curves/utils/plot.py::plotTrend
            # (TREND_THEME); bring its background and fonts in line with the
            # atlasnexus chart template. Trace colors/positions are unchanged.
            fig = restyle_figure(fig)
            _place_group_labels(fig)
            # The series title lives in the HTML header instead of the plot
            # (single header, no triple-repeated "10Y Treasury").
            info = [
                html.Span(label, style={
                    "color": "var(--text-primary)",
                    "fontSize": "16px",
                    "fontWeight": "600",
                }),
                html.Span(f"Updated {timestamp}", style={
                    "color": "var(--text-muted)",
                    "fontSize": "12px",
                }),
            ]
            return fig, info

        except FileNotFoundError:
            return (
                _empty_figure("trend-fig.obj not found — run EOD pipeline to generate it"),
                "Data file missing",
            )
        except Exception as exc:
            return _empty_figure(f"Error: {exc}"), f"Error: {exc}"
