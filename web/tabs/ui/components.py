"""
components.py — AtlasNexus Dash Component Helpers
========================================================
DROP THIS FILE into  web/tabs/  (or web/) in your codebase.

Usage:
    from web.tabs.ui.components import button, card, badge, label_field

These are thin wrappers around html.* / dcc.* that apply consistent
AtlasNexus styles, matching the colours in ui/styles.py exactly.
All kwargs are forwarded to the underlying Dash component so you keep
full control (id, n_clicks, disabled, style overrides, className, etc.)

BEFORE:
    html.Button("Run EOD", id="an-btn-eod", n_clicks=0, style={
        'background':'var(--an-navy-500)','color':'#ffffff','border':'1px solid var(--an-border)',
        'borderRadius':'4px','padding':'6px 14px','cursor':'pointer','fontSize':'13px',
    })

AFTER:
    button("Run EOD", id="an-btn-eod", n_clicks=0)
"""

from __future__ import annotations
from typing import Any

from dash import html, dcc

from .styles import POS

# ── Colour / style constants (mirror tokens/colors.css via --an-* shim) ───────

_NAVY_800   = "#0e1d3a"   # --an-navy-800
_NAVY_700   = "#122a4c"   # --an-navy-700 / --surface-panel
_NAVY_600   = "#17345c"   # --an-navy-600 / --surface-input
_NAVY_500   = "#21426e"   # --an-navy-500 / --surface-hover
_BORDER     = "#2a517f"   # --an-border / --border-strong
_BORDER_SUB = "#1e3a5f"   # --an-border2 / --border-default
_BLUE       = "#3d8bd4"   # --an-blue / --accent-blue
_GREEN      = "#2f9d6b"   # --an-green / --accent-green
_AMBER      = "#e0a23c"   # --an-amber / --accent-amber
_RED        = "#d56b6b"   # --an-red / --negative
_PURPLE     = "#7c70d6"   # --an-purple / --accent-purple
_CYAN       = "#45b6e6"   # --an-cyan / --accent-cyan
_TEXT       = "#e9eef8"   # --an-text / --text-primary
_MUTED      = "#a4b6d2"   # --an-muted / --text-secondary

# Button variant → (background, border-color)
_BTN_VARIANTS: dict[str, tuple[str, str]] = {
    "primary":   (_NAVY_500, _BORDER),
    "secondary": ("#1a5276", _BLUE),
    "success":   ("#1a4731", _GREEN),
    "danger":    ("#6e1a1a", _RED),
    "warning":   ("#6e4b00", _AMBER),
}

_BASE_BTN: dict[str, Any] = {
    "color":        _TEXT,
    "borderRadius": "4px",
    "padding":      "6px 14px",
    "cursor":       "pointer",
    "fontSize":     "13px",
    "fontWeight":   "500",
    "lineHeight":   "1",
    "whiteSpace":   "nowrap",
}

_BASE_LABEL: dict[str, Any] = {
    "color":        _MUTED,
    "fontSize":     "11px",
    "marginBottom": "4px",
    "display":      "block",
    "letterSpacing": "0.06em",
    "textTransform": "uppercase",
}

_BASE_INPUT: dict[str, Any] = {
    "background":   _NAVY_600,
    "color":        _TEXT,
    "border":       f"1px solid {_BORDER}",
    "borderRadius": "4px",
    "padding":      "5px 8px",
    "width":        "100%",
    "fontSize":     "13px",
}

_BASE_CARD: dict[str, Any] = {
    "padding":      "14px 15px",
    "background":   _NAVY_700,
    "margin":       "10px 12px",
    "borderRadius": "4px",
    "border":       "1px solid var(--border-strong)",
}

_BASE_CARD_HDR: dict[str, Any] = {
    "color":         _MUTED,
    "fontSize":      "11px",
    "fontWeight":    "600",
    "letterSpacing": "0.08em",
    "textTransform": "uppercase",
    "marginBottom":  "10px",
}

# ── Helpers ────────────────────────────────────────────────────────────────────

def button(
    label: str,
    *,
    variant: str = "primary",
    style_overrides: dict | None = None,
    **kwargs,
) -> html.Button:
    """Themed html.Button.

    Args:
        label:           Button text.
        variant:         One of "primary" | "secondary" | "success" | "danger" | "warning".
        style_overrides: Dict merged on top of the base style (e.g. marginRight="10px").
        **kwargs:        Forwarded to html.Button (id, n_clicks, disabled, …).

    Example:
        button("Run EOD", id="an-btn-eod", n_clicks=0)
        button("Delete", id="btn-del", variant="danger")
        button("Save",   id="btn-save", variant="success", style_overrides={"marginLeft": "8px"})
    """
    bg, border = _BTN_VARIANTS.get(variant, _BTN_VARIANTS["primary"])
    style: dict[str, Any] = {
        **_BASE_BTN,
        "background": bg,
        "border":     f"1px solid {border}",
        **(style_overrides or {}),
    }
    return html.Button(label, style=style, **kwargs)


def lbl(text: str, **kwargs) -> html.Label:
    """Small all-caps muted label, matching _LBL_STYLE."""
    style = {**_BASE_LABEL, **(kwargs.pop("style", {}) or {})}
    return html.Label(text, style=style, **kwargs)


def card(
    title: str,
    children: Any,
    *,
    style_overrides: dict | None = None,
    **kwargs,
) -> html.Div:
    """Titled card panel (_card_style + _card_hdr pattern).

    Example:
        card("DAILY PIPELINE", html.Div([...]))
    """
    card_style = {**_BASE_CARD, **(style_overrides or {})}
    return html.Div(
        [
            html.Div(title, style=_BASE_CARD_HDR),
            children,
        ],
        style=card_style,
        **kwargs,
    )


def badge(
    text: str,
    *,
    status: str = "idle",
    **kwargs,
) -> html.Span:
    """Inline status badge pill (mirrors the an-status-pill CSS class).

    status: "ok" | "warn" | "error" | "idle"
    
    Example:
        badge("FINISHED", status="ok")
        badge("RUNNING",  status="warn")
        badge("FAILED",   status="error")
    """
    _STATUS: dict[str, tuple[str, str]] = {
        "ok":    ("#1a4731", _GREEN),
        "warn":  ("#6e4b00", _AMBER),
        "error": ("#6e1a1a", _RED),
        "idle":  ("#1c2540", _MUTED),
    }
    bg, fg = _STATUS.get(status, _STATUS["idle"])
    style = {
        "background":   bg,
        "color":        fg,
        "border":       f"1px solid {fg}",
        "borderRadius": "3px",
        "padding":      "1px 6px",
        "fontSize":     "11px",
        "fontWeight":   "600",
        "whiteSpace":   "nowrap",
        **(kwargs.pop("style", {}) or {}),
    }
    return html.Span(text, style=style, className="an-status-pill", **kwargs)


def label_field(
    label_text: str,
    input_component: Any,
    *,
    min_width: str = "140px",
    flex: str = "0 0 auto",
    z_index: int | None = None,
    **kwargs,
) -> html.Div:
    """Label stacked above an input (dropdown, date picker, etc.).

    Example:
        label_field("As Of Date", dcc.DatePickerSingle(id="asof", ...))
        label_field("Instrument", dcc.Dropdown(id="btype", options=[...], value="IRS"))
    """
    wrapper_style: dict[str, Any] = {
        "display":   "flex",
        "flexDirection": "column",
        "minWidth":  min_width,
        "flex":      flex,
    }
    if z_index is not None:
        wrapper_style["position"] = "relative"
        wrapper_style["zIndex"]   = str(z_index)
    wrapper_style.update(kwargs.pop("style", {}) or {})
    return html.Div(
        [lbl(label_text), input_component],
        style=wrapper_style,
        **kwargs,
    )


def button_row(*buttons: Any, gap: str = "8px") -> html.Div:
    """Flex row of buttons with consistent gap.

    Example:
        button_row(
            button("Update Data",  id="btn-update"),
            button("Run EOD",      id="btn-eod"),
            button("Run EOD+Data", id="btn-eod-update"),
        )
    """
    return html.Div(
        list(buttons),
        style={
            "display":    "flex",
            "flexDirection": "row",
            "alignItems": "center",
            "flexWrap":   "wrap",
            "gap":        gap,
        },
    )


def section_header(text: str, **kwargs) -> html.Div:
    """Bold all-caps section heading, same style as _card_hdr."""
    style = {**_BASE_CARD_HDR, **(kwargs.pop("style", {}) or {})}
    return html.Div(text, style=style, **kwargs)


def stat(
    label_text: str,
    value: str,
    *,
    value_color: str = _TEXT,
    **kwargs,
) -> html.Div:
    """Small labelled stat (KPI cell).

    Example:
        stat("Latest EOD", "2026-06-17")
        stat("Status",     "completed", value_color=POS)
    """
    return html.Div(
        [
            html.Div(label_text, style={**_BASE_LABEL, "marginBottom": "2px"}),
            html.Div(value, style={"color": value_color, "fontSize": "14px", "fontWeight": "600"}),
        ],
        style={"display": "flex", "flexDirection": "column", **(kwargs.pop("style", {}) or {})},
        **kwargs,
    )


def dropdown(
    *,
    style_overrides: dict | None = None,
    theme_overrides: dict | None = None,
    **kwargs,
) -> dcc.Dropdown:
    """dcc.Dropdown pre-wired with AtlasNexus style + optionHeight=30.

    Example:
        dropdown(id="btype", options=[...], value="IRS", clearable=False)
    """
    style  = {"fontSize": "13px", **(style_overrides or {})}
    return dcc.Dropdown(style=style, optionHeight=30, **kwargs)


def asset_pool_item(name: str, meta: str = "") -> html.Div:
    """Compact tag-style row for an asset pool list (replaces wide colour bars).

    Example:
        asset_pool_item("Gold", "(Precious Metals — N/A)")
        asset_pool_item("Gold")  # meta is optional
    """
    children = [html.Span(name, className="asset-pool-item__name")]
    if meta:
        children.append(html.Span(meta, className="asset-pool-item__meta"))
    return html.Div(children, className="asset-pool-item")


def input_number(
    *,
    style_overrides: dict | None = None,
    **kwargs,
) -> dcc.Input:
    """dcc.Input[type=number] with AtlasNexus styling.

    Example:
        input_number(id="workers", value=4, min=1, max=32, step=1)
    """
    style = {**_BASE_INPUT, **(style_overrides or {})}
    return dcc.Input(type="number", style=style, **kwargs)


# ---------------------------------------------------------------------------
# Icons and status messages (replace emoji). Icons are CSS masks defined in
# web/assets/icons.css, so they take the surrounding text color.
# ---------------------------------------------------------------------------
_STATUS_ICON = {"ok": "check", "error": "x", "warn": "alert", "info": "info"}


def icon(name: str, tone: str | None = None) -> html.Span:
    """Line icon, e.g. ``html.Button([icon("save"), "Save Result"], ...)``.

    Names: check x alert info play stop refresh save download upload file
    search chart plus clipboard trash bell settings.
    """
    cls = f"an-icon an-icon-{name}"
    if tone:
        cls += f" an-tone-{tone}"
    return html.Span(className=cls)


def status(tone: str, text: Any) -> html.Span:
    """Status message with a colored leading icon.

    ``tone``: "ok" (green check), "error" (red cross), "warn" (amber triangle),
    "info" (grey info). The text keeps its parent's color.
    """
    return html.Span([icon(_STATUS_ICON.get(tone, "info"), tone), text], className="an-msg")


def kpi_row(cells: list) -> html.Div:
    """Row of KPI tiles (one ruled strip; styles in design.css .an-kpi-*).

    Each cell is ``(label, value)``, ``(label, value, color)`` or a dict with
    keys ``label``, ``value`` and optional ``color`` / ``sub`` (a small line
    under the value) / ``badge`` (a component placed after the value).
    """
    tiles = []
    for c in cells:
        if not isinstance(c, dict):
            c = dict(zip(("label", "value", "color"), c))
        value_style = {"color": c["color"]} if c.get("color") else None
        value = [c["value"]] + ([c["badge"]] if c.get("badge") is not None else [])
        tile = [html.Div(c["label"], className="an-kpi-cell__label"),
                html.Div(value, className="an-kpi-cell__value", style=value_style)]
        if c.get("sub"):
            tile.append(html.Div(c["sub"], className="an-kpi-cell__sub"))
        tiles.append(html.Div(tile, className="an-kpi-cell"))
    return html.Div(tiles, className="an-kpi-grid")


def loading(*args, **kwargs):
    """dcc.Loading with the app's one loading style.

    A thin accent bar (web/assets/design.css .an-loadbar) over the area; the
    current content stays visible but dimmed instead of disappearing, and
    nothing shows for callbacks that finish within 300 ms. ``type`` and
    ``color`` from older call sites are ignored.
    """
    kwargs.pop("type", None)
    kwargs.pop("color", None)
    kwargs.setdefault("custom_spinner", html.Div(className="an-loadbar"))
    kwargs.setdefault("overlay_style", {"visibility": "visible", "opacity": 0.55})
    kwargs.setdefault("delay_show", 300)
    return dcc.Loading(*args, **kwargs)
