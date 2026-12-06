"""Lightweight style constants for AtlasNexus apps.

We avoid importing `web.core` here because `web.core.__init__` eagerly loads
large pickles and data.

The CSS classes referenced (e.g. app__header, app__container) are provided
by existing assets in `web/assets/`.
"""

from __future__ import annotations

from typing import Any, Dict

# Mirror the style objects used by web/core/styles.py and fi.py

# Single source of truth for the navy ramp + signal colors. Mirrors the
# :root tokens in web/assets/design.css (--an-*).
TOKENS: Dict[str, str] = {
    "navy_950": "#060d1c", "navy_900": "#0a1428", "navy_850": "#0c1830",
    "navy_800": "#0e1d3a", "navy_750": "#102544", "navy_700": "#122a4c",
    "navy_600": "#17345c", "navy_500": "#21426e", "navy_400": "#2e547f",
    "navy_300": "#3a4d6e",
    "blue":   "#3d8bd4", "cyan":   "#45b6e6",
    "green":  "#2f9d6b", "amber":  "#e0a23c",
    "red":    "#d56b6b", "purple": "#7c70d6", "teal": "#36a6b8",
    "text":   "#e9eef8", "muted":  "#a4b6d2", "faint": "#4a5d7c",
}

# Per-book accent colors — keep in sync with .an-subtab--* classes and the
# --book-accent CSS variable injected by _set_book_accent in atlasnexus_daily.py.
BOOK_ACCENT: Dict[str, str] = {
    "market":     TOKENS["blue"],
    "beta":       TOKENS["blue"],
    "alpha":      TOKENS["amber"],
    "futures":    TOKENS["amber"],
    "risk":       TOKENS["green"],
    "run-center": TOKENS["purple"],
}

# ---------------------------------------------------------------------------
# Semantic colors — mirror web/assets/colors.css. Use these for anything that
# means gain/loss or buy/sell, instead of hex literals in tab code.
# ---------------------------------------------------------------------------
POS: str = "#41b078"        # --positive  (gain / BUY / long)
NEG: str = "#d56b6b"        # --negative  (loss / SELL / short)
WARN: str = TOKENS["amber"]  # --accent-amber used as warning
POS_BAR: str = "rgba(44,110,77,0.55)"   # --positive-bar
NEG_BAR: str = "rgba(138,58,58,0.55)"   # --negative-bar
NEUTRAL_BAR: str = "rgba(31,58,94,0.65)"  # --neutral-bar

# Shared THEME dict for tab code. Every tab used to define its own copy with
# drifting values; build it here instead with book_theme("<book>").
_THEME_BASE: Dict[str, str] = {
    "bg_main":        TOKENS["navy_800"],
    "bg_card":        TOKENS["navy_700"],
    "bg_raised":      TOKENS["navy_750"],
    "bg_input":       TOKENS["navy_600"],
    "text_main":      TOKENS["text"],
    "text_sub":       TOKENS["muted"],      # --text-secondary
    "text_muted":     "#6f83a3",            # --text-muted
    "border":         "#2a517f",            # --border-strong
    "border_sub":     "#1e3a5f",            # --border-default
    "blue":           TOKENS["blue"],
    "cyan":           TOKENS["cyan"],
    "purple":         TOKENS["purple"],
    "amber":          TOKENS["amber"],
    "accent_light":   TOKENS["cyan"],
    "success":        TOKENS["green"],      # confirm/generate buttons
    "warning":        WARN,
    "danger":         NEG,
    "positive":       POS,
    "negative":       NEG,
    "positive_bar":   POS_BAR,
    "negative_bar":   NEG_BAR,
    "neutral_bar":    NEUTRAL_BAR,
    "table_header":   TOKENS["navy_600"],
    "table_row_even": TOKENS["navy_700"],
    "table_row_odd":  TOKENS["navy_800"],
    "chart_template": "atlasnexus",
    "grid":           "rgba(164,182,210,0.08)",  # = GRID
    "zero_line":      "rgba(164,182,210,0.22)",  # = ZERO_LINE
}


def book_theme(book: str = "market", **overrides: str) -> Dict[str, str]:
    """Return the shared THEME dict with ``accent`` set to the book's accent.

    ``overrides`` replaces individual keys (e.g. ``accent=TOKENS["cyan"]``).
    """
    theme = dict(_THEME_BASE)
    theme["accent"] = BOOK_ACCENT.get(book, BOOK_ACCENT["market"])
    theme.update(overrides)
    return theme


def pnl_color(value: Any) -> str:
    """POS for >= 0, NEG for < 0; text_sub for missing / non-numeric."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return _THEME_BASE["text_sub"]
    if v != v:  # NaN
        return _THEME_BASE["text_sub"]
    return POS if v >= 0 else NEG


def side_color(side: Any) -> str:
    """POS for BUY/LONG/RCV, NEG for SELL/SHORT/PAY, text_sub otherwise."""
    s = str(side or "").upper()
    if s.startswith(("BUY", "LONG", "RCV", "RECEIVE")):
        return POS
    if s.startswith(("SELL", "SHORT", "PAY")):
        return NEG
    return _THEME_BASE["text_sub"]


# Top-level app tabs (Market/Beta Book/Alpha Book/...) and sub-tabs are
# styled via CSS classes — see .an-tabs / .an-tab / .an-tab--selected and
# .an-subtab / .an-subtab--selected in web/assets/design.css.
# Use className="an-tabs" / "an-tab" / "an-tab--selected" on dcc.Tabs/dcc.Tab,
# and className="an-subtab" / selected_className="an-subtab--selected" on
# sub-tabs, instead of inline style dicts.

summary_subtabs_style: Dict[str, Any] = {
    "marginBottom": "16px",
}

summary_subtabs_colors: Dict[str, Any] = {
    "border": TOKENS["navy_800"],
    "primary": TOKENS["blue"],
    "background": TOKENS["navy_600"],
}

# ---------------------------------------------------------------------------
# Plotly chart template "atlasnexus"
#
# Registered (and made the default) as soon as this module is imported, so
# every figure picks it up. Tab code should pass THEME['chart_template'] (or
# nothing) rather than 'plotly_dark', and should not set paper/plot
# backgrounds: charts are transparent and sit on their panel.
# ---------------------------------------------------------------------------
import plotly.graph_objects as go  # noqa: E402
import plotly.io as pio  # noqa: E402

CHART_BG: str = "rgba(0,0,0,0)"                 # transparent: chart sits on its panel
GRID: str = "rgba(164,182,210,0.08)"           # faint gridlines
ZERO_LINE: str = "rgba(164,182,210,0.22)"      # zero line, slightly stronger
_FONT_SANS = "IBM Plex Sans, -apple-system, Segoe UI, sans-serif"
_FONT_MONO = "IBM Plex Mono, SFMono-Regular, Menlo, Consolas, monospace"

# Muted series palette: distinguishable, and kept apart from POS/NEG so a
# series line is never mistaken for a gain/loss signal.
CHART_COLORWAY = [
    TOKENS["cyan"], TOKENS["amber"], TOKENS["purple"], TOKENS["teal"],
    "#8aa0bf", "#c58a3a", TOKENS["blue"], "#b07cc6", "#5fa8a0", "#a8b86b",
]

_AXIS: Dict[str, Any] = {
    "gridcolor":     GRID,
    "zerolinecolor": ZERO_LINE,
    "linecolor":     "rgba(164,182,210,0.22)",
    "showline":      False,
    "ticks":         "",
    "tickfont":      {"family": _FONT_MONO, "size": 11, "color": "#6f83a3"},
    "title_font":    {"family": _FONT_SANS, "size": 11, "color": TOKENS["muted"]},
    "showspikes":    True,
    "spikemode":     "across",
    "spikesnap":     "cursor",
    "spikethickness": 1,
    "spikecolor":    "rgba(164,182,210,0.35)",
    "spikedash":     "dot",
}

PLOTLY_LAYOUT_DEFAULTS: Dict[str, Any] = {
    "paper_bgcolor": CHART_BG,
    "plot_bgcolor":  CHART_BG,
    "font":          {"family": _FONT_SANS, "size": 11, "color": TOKENS["muted"]},
    "title":         {"x": 0, "xanchor": "left", "font": {"family": _FONT_SANS, "size": 13, "color": TOKENS["text"]}},
    "xaxis":         dict(_AXIS),
    "yaxis":         dict(_AXIS),
    "legend": {
        "bgcolor":     CHART_BG,
        "borderwidth": 0,
        "font":        {"family": _FONT_SANS, "size": 11, "color": TOKENS["muted"]},
    },
    "margin": {"t": 28, "b": 32, "l": 46, "r": 14},
    "hoverlabel": {
        "bgcolor":     TOKENS["navy_900"],
        "bordercolor": "#2a517f",
        "font":        {"family": _FONT_MONO, "size": 11, "color": TOKENS["text"]},
    },
    "colorway": CHART_COLORWAY,
}

# Plain atlas layer (kept for code that still references "atlas").
ATLAS_PLOTLY_TEMPLATE = go.layout.Template(layout=go.Layout(**PLOTLY_LAYOUT_DEFAULTS))

# Full template: plotly_dark's trace defaults (heatmap scales, table styling…)
# with the atlas layout on top.
_atlasnexus = go.layout.Template(pio.templates["plotly_dark"])
_atlasnexus.layout.update(PLOTLY_LAYOUT_DEFAULTS)
pio.templates["atlas"] = ATLAS_PLOTLY_TEMPLATE
pio.templates["atlasnexus"] = _atlasnexus
pio.templates.default = "atlasnexus"


def restyle_figure(fig: Dict[str, Any]) -> Dict[str, Any]:
    """Apply the atlasnexus look to a figure dict built elsewhere (e.g. pickled
    at EOD with older styling). Only backgrounds and font families change;
    trace colors, sizes and layout positions are left as they are."""
    layout = fig.setdefault("layout", {})
    layout["paper_bgcolor"] = CHART_BG
    layout["plot_bgcolor"] = CHART_BG
    font = dict(layout.get("font") or {})
    font["family"] = _FONT_SANS
    layout["font"] = font
    for key, axis in list(layout.items()):
        if (key.startswith("xaxis") or key.startswith("yaxis")) and isinstance(axis, dict):
            tickfont = dict(axis.get("tickfont") or {})
            tickfont["family"] = _FONT_MONO
            axis["tickfont"] = tickfont
            if "gridcolor" in axis:
                axis["gridcolor"] = GRID
    for ann in layout.get("annotations") or []:
        if isinstance(ann, dict) and isinstance(ann.get("font"), dict):
            ann["font"]["family"] = _FONT_SANS
    return fig
