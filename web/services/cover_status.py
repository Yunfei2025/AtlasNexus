"""Data for the cover page (web/assets/cover.html), served as /cover-status.json.

Everything comes from artifacts the EOD run already writes, so the cover shows
real numbers with their as-of date (it previously showed hard-coded quotes with
random-walk sparklines):

* as-of date and EOD status/time: same sources as the app header
* ticker: six CN rates / spread series (CGB 10Y, CDBCGB-10Y, CGB-10s30s,
  FR001, FR007, FR007 5Y) from ``trend-fig.obj`` and ``Tenor-spds.pkl``
  (written at EOD), last value, 1-day change in bp, 60-day history

Kept light: no web.core import (that loads large pickles); the pickles are
re-read only when their files change.
"""
from __future__ import annotations

import base64
import datetime as _dt
import os
import pickle
from typing import Any

import numpy as np

from settings.paths import DIR_INPUT

# (label, source, key_or_col, trace_name, unit)
#   source == "trend": trend-fig.obj[key][trace_name] (in %)
#   source == "tenor": Tenor-spds.pkl['TenorSpread']['Spread'][col] (in % -> *100 for bp)
_TICKER_SPEC = [
    ("CGB 10Y",    "trend", "中债国债到期收益率:10年",        None,       "%"),
    ("CDBCGB-10Y", "tenor", "CDBCGB-10y",                     None,       "bp"),
    ("CGB-10s30s", "trend", "中债国债到期收益率:30年-10年",    None,       "bp"),
    ("FR001",      "trend", "中债国债到期收益率:10年",        "FR001.IR", "%"),
    ("FR007",      "trend", "中债国债到期收益率:10年",        "FR007.IR", "%"),
    ("FR007 5Y",   "trend", "FR007S5Y.IR",                    None,       "%"),
]
_SPARK_POINTS = 60
_cache: dict[str, Any] = {"trend_mtime": None, "tenor_mtime": None, "ticker": []}


def _as_array(v) -> np.ndarray:
    """Plotly stores arrays either plainly or base64-encoded ({'dtype', 'bdata'})."""
    if isinstance(v, dict) and "bdata" in v:
        return np.frombuffer(base64.b64decode(v["bdata"]), dtype=np.dtype(v.get("dtype", "f8")))
    return np.asarray(v if v is not None else [], dtype=float)


def _ticker() -> list[dict]:
    trend_path = DIR_INPUT / "trend-fig.obj"
    tenor_path = DIR_INPUT / "Tenor-spds.pkl"
    try:
        trend_mtime = os.path.getmtime(trend_path)
    except OSError:
        trend_mtime = None
    try:
        tenor_mtime = os.path.getmtime(tenor_path)
    except OSError:
        tenor_mtime = None

    if trend_mtime is None and tenor_mtime is None:
        return []
    if trend_mtime == _cache["trend_mtime"] and tenor_mtime == _cache["tenor_mtime"]:
        return _cache["ticker"]

    figs: dict[str, Any] = {}
    if trend_mtime is not None:
        try:
            with open(trend_path, "rb") as fh:
                figs = pickle.load(fh)
        except Exception:
            figs = {}

    tenor_spread = None
    if tenor_mtime is not None:
        try:
            import pandas as pd
            tenor_obj = pd.read_pickle(tenor_path)
            tenor_spread = (tenor_obj or {}).get("TenorSpread", {}).get("Spread")
        except Exception:
            tenor_spread = None

    out = []
    for label, source, key, trace_name, unit in _TICKER_SPEC:
        y = x = None
        if source == "trend":
            fig = figs.get(key)
            if fig is None:
                continue
            traces = list(fig.data) if hasattr(fig, "data") else list(fig.get("data", []))
            tr = next((t for t in traces if (t["name"] if isinstance(t, dict) else t.name) == trace_name), None) \
                if trace_name else (traces[0] if traces else None)
            if tr is None:
                continue
            y = _as_array(tr["y"]).astype(float)
            x = np.asarray(tr["x"])
        elif source == "tenor" and tenor_spread is not None and key in tenor_spread.columns:
            s = tenor_spread[key].dropna()
            if len(s) >= 2:
                y = s.to_numpy(dtype=float)
                x = np.asarray([str(idx)[:10] for idx in s.index])

        if y is None or x is None:
            continue
        ok = ~np.isnan(y)
        y, x = y[ok], x[ok]
        if len(y) < 2:
            continue

        scale = 100.0 if unit == "bp" else 1.0
        decimals = 2 if unit == "bp" else 4
        out.append({
            "name": label,
            "unit": unit,
            "value": round(float(y[-1]) * scale, decimals),
            "change_bp": round(float(y[-1] - y[-2]) * 100.0, 2),
            "date": str(x[-1])[:10],
            "spark": [round(float(v) * scale, decimals) for v in y[-_SPARK_POINTS:]],
        })
    _cache.update(trend_mtime=trend_mtime, tenor_mtime=tenor_mtime, ticker=out)
    return out


def _local_hhmm(iso_utc) -> str | None:
    """RunManifest.generated_at is UTC; show it in this computer's local time."""
    if not iso_utc:
        return None
    try:
        t = _dt.datetime.fromisoformat(str(iso_utc).replace("Z", "+00:00"))
        if t.tzinfo is None:
            t = t.replace(tzinfo=_dt.timezone.utc)
        return t.astimezone().strftime("%H:%M")
    except (TypeError, ValueError):
        return None


def cover_status() -> dict:
    from web.services.artifacts import find_latest_run, get_data_generation_date

    status: dict[str, Any] = {"asof": None, "eod_status": None, "eod_time": None, "ticker": []}
    try:
        meta = find_latest_run(mode="eod")
        status["asof"] = get_data_generation_date("TBond") or (meta.asof if meta else None)
        if meta:
            status["eod_status"] = (meta.status or "unknown").lower()
            status["eod_time"] = _local_hhmm(getattr(meta, "generated_at", None))
    except Exception:
        pass
    try:
        status["ticker"] = _ticker()
    except Exception:
        status["ticker"] = []
    return status
