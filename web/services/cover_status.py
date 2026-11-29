"""Data for the cover page (web/assets/cover.html), served as /cover-status.json.

Everything comes from artifacts the EOD run already writes, so the cover shows
real numbers with their as-of date (it previously showed hard-coded quotes with
random-walk sparklines):

* as-of date and EOD status/time: same sources as the app header
* ticker: six CN rates series from ``trend-fig.obj`` (written at EOD by
  curves/generators/trend.py), last value, 1-day change in bp, 60-day history

Kept light: no web.core import (that loads large pickles); the trend pickle is
re-read only when its file changes.
"""
from __future__ import annotations

import base64
import datetime as _dt
import os
import pickle
from typing import Any

import numpy as np

from settings.paths import DIR_INPUT

# (label, trend-fig key, trace name or None for the figure's main series)
_TICKER_SPEC = [
    ("FR007",     "中债国债到期收益率:10年", "FR007.IR"),
    ("SHIBOR 3M", "中债国债到期收益率:10年", "SHIBOR3M.IR"),
    ("CGB 1Y",    "中债国债到期收益率:1年",  None),
    ("CGB 10Y",   "中债国债到期收益率:10年", None),
    ("CGB 30Y",   "中债国债到期收益率:30年", None),
    ("IRS 5Y",    "FR007S5Y.IR",             None),
]
_SPARK_POINTS = 60
_cache: dict[str, Any] = {"mtime": None, "ticker": []}


def _as_array(v) -> np.ndarray:
    """Plotly stores arrays either plainly or base64-encoded ({'dtype', 'bdata'})."""
    if isinstance(v, dict) and "bdata" in v:
        return np.frombuffer(base64.b64decode(v["bdata"]), dtype=np.dtype(v.get("dtype", "f8")))
    return np.asarray(v if v is not None else [], dtype=float)


def _ticker() -> list[dict]:
    path = DIR_INPUT / "trend-fig.obj"
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return []
    if mtime == _cache["mtime"]:
        return _cache["ticker"]
    try:
        with open(path, "rb") as fh:
            figs = pickle.load(fh)
    except Exception:
        return _cache["ticker"]
    out = []
    for label, key, trace_name in _TICKER_SPEC:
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
        ok = ~np.isnan(y)
        y, x = y[ok], x[ok]
        if len(y) < 2:
            continue
        out.append({
            "name": label,
            "value": round(float(y[-1]), 4),            # % (yield / rate)
            "change_bp": round(float(y[-1] - y[-2]) * 100.0, 2),
            "date": str(x[-1])[:10],
            "spark": [round(float(v), 4) for v in y[-_SPARK_POINTS:]],
        })
    _cache.update(mtime=mtime, ticker=out)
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
