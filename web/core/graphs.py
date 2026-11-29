"""Graph-building callbacks for FI Engine Dash applications."""

from __future__ import annotations
import os
import re as _re
import json
import pickle
from typing import Any, Dict, List, Optional, Tuple, Union

import numpy as np
import pandas as pd
import plotly.graph_objs as go
from plotly.subplots import make_subplots
from dash import html
from dash.dependencies import Input, Output
from dash.exceptions import PreventUpdate

from settings.general import DateConfig
from settings.futures import FuturesConfig
from settings.fixed_income import BondConfig,  SpreadConfig, NewIssueConfig
from settings.paths import DIR_INPUT

from web.core.server import app
from web.core.styles import (
    layout_stat,
    layout_ts_line,
    getInfo,
    getTraceStat,
    getFixingType,
    getTrace,
    getZscoreTrace,
    getTraceAdd,
)
from web.core.load import spread_ts, fixing_ts, DATA_PATH

# Units map for different spread types
yunits = BondConfig.get_spread_units()
ospread = SpreadConfig.build_ospreado()


def _zscore_color(z: float) -> str:
    """Map z-score to a 5-step red->neutral->green scale for better signaling."""
    # Same 5 steps as before, drawn from the shared POS/NEG colors.
    if z >= 2.0:
        return '#41b078'                 # strong buy   — POS
    elif z >= 1.0:
        return 'rgba(65,176,120,0.45)'   # mild buy     — POS, faded
    elif z <= -2.0:
        return '#d56b6b'                 # strong sell  — NEG
    elif z <= -1.0:
        return 'rgba(213,107,107,0.45)'  # mild sell    — NEG, faded
    else:
        return '#3a4d6e'                 # neutral      — slate


def _suppress_curve_yield_jumps(
    curve_yield: pd.Series,
    close_yield: pd.Series,
    abs_limit: float = 20.0,
    diff_limit: float = 5.0,
) -> pd.Series:
    """Suppress impossible curve-yield spikes using the close-yield series as anchor."""
    curve = pd.to_numeric(curve_yield, errors='coerce').replace([np.inf, -np.inf], np.nan).astype(float).copy()
    if curve.empty:
        return curve

    close = pd.to_numeric(close_yield, errors='coerce').reindex(curve.index).astype(float)
    outlier = curve.abs().gt(abs_limit)
    if close.notna().any():
        outlier = outlier | (close.notna() & (curve - close).abs().gt(diff_limit))

    if not outlier.any():
        return curve

    # Explicit float64 cast after mask prevents object-dtype regression on some
    # pandas/numpy versions where mask() on nullable-float columns loses dtype.
    curve = curve.mask(outlier).astype('float64')
    original_index = curve.index
    try:
        curve.index = pd.to_datetime(curve.index)
        curve = curve.interpolate(method='time', limit_area='inside').ffill().bfill()
    except Exception:
        curve = curve.interpolate(method='linear', limit_area='inside').ffill().bfill()
    curve.index = original_index
    return curve


def _sector_pca_sort_key(ticker: str) -> tuple:
    """Return (group, tenor_months) sort key for SectorPCASpread tickers."""
    def _tenor_months(t: str) -> int:
        m = _re.match(r'^(\d+)(Y|M)$', t, _re.IGNORECASE)
        if not m:
            return 9999
        n, unit = int(m.group(1)), m.group(2).upper()
        return n * 12 if unit == 'Y' else n
    if ticker.startswith('TBond-'):
        return (0, _tenor_months(ticker.split('-', 1)[1]))
    if ticker.startswith('CBond-'):
        return (1, _tenor_months(ticker.split('-', 1)[1]))
    if ticker.startswith('FR007S'):
        return (2, _tenor_months(ticker.replace('FR007S', '').replace('.IR', '')))
    if ticker.startswith('SHI3MS'):
        return (3, _tenor_months(ticker.replace('SHI3MS', '').replace('.IR', '')))
    return (4, ticker)


# Explicit display order for TenorSpread (curve & cross-asset spreads).
# Unrecognised tickers sort after all listed ones, alphabetically.
_TENOR_SPREAD_ORDER = [
    'CGB-1s2s', 'CGB-2s5s', 'CGB-5s10s', 'CGB-10s20s', 'CGB-10s30s',
    'CDB-1s2s', 'CDB-2s5s', 'CDB-5s10s', 'CDB-10s30s',
    'CDBCGB-5y', 'CDBCGB-10y', 'CDBCGB-30y',
    'LGBCGB-5y', 'LGBCGB-10y', 'LGBCGB-30y',
    'CGBRepo7d-1y', 'CGBRepo7d-2y', 'CGBRepo7d-5y', 'CGBRepo7d-10y',
]
_TENOR_SPREAD_RANK = {ticker: i for i, ticker in enumerate(_TENOR_SPREAD_ORDER)}


def _tenor_spread_sort_key(ticker: str) -> tuple:
    return (_TENOR_SPREAD_RANK.get(ticker, len(_TENOR_SPREAD_ORDER)), ticker)


def _current_ofr_pair_ids(asset_class: str) -> set[str]:
    """Return the live ``{ofrk_id}|{ofr1_id}`` pair IDs across active tenor buckets.

    Mirrors the episode identity used to build these pairs in
    ``curves.refreshers.otr_ofr_rv._episode_rows_to_pair_frames``: a pair is
    only "current" while its most recent row still confirms that exact
    ``(ofr1_id, ofrk_id)`` combination. Matching on the right leg (OFR1)
    alone is not enough — a stale left leg can keep re-appearing paired with
    a since-promoted OFR1 even though the two are no longer actually paired.
    """
    path = os.path.join(DIR_INPUT, f"{asset_class}-newissue.pkl")
    data = _load_pickle_cached(path)
    if not isinstance(data, dict):
        return set()

    depth = NewIssueConfig.OFR_LADDER_DEPTH
    out: set[str] = set()
    for tenor_bucket, df in data.items():
        if not NewIssueConfig.is_data_ready(asset_class, tenor_bucket):
            continue
        if not isinstance(df, pd.DataFrame) or df.empty or 'ofr1_id' not in df.columns:
            continue
        ofr1_series = df['ofr1_id'].dropna()
        if ofr1_series.empty:
            continue
        ofr1_id = str(ofr1_series.iloc[-1]).strip()
        if not ofr1_id or ofr1_id == 'nan':
            continue
        for k in range(2, depth + 1):
            id_col = f'ofr{k}_id'
            if id_col not in df.columns:
                continue
            ofrk_series = df[id_col].dropna()
            if ofrk_series.empty:
                continue
            ofrk_id = str(ofrk_series.iloc[-1]).strip()
            if not ofrk_id or ofrk_id == 'nan' or ofrk_id == ofr1_id:
                continue
            out.add(f'{ofrk_id}|{ofr1_id}')
    return out


def _filter_current_ofr1_mature_rv(stype: str, spread: pd.DataFrame) -> pd.DataFrame:
    """Keep ordinary bond-curve rows and append only still-live mature RV pairs."""
    if stype not in {"TBondCurve", "CBondCurve"} or spread.empty:
        return spread

    idx = spread.index.astype(str)
    pair_mask = idx.str.contains('|', regex=False)
    base_spread = spread.loc[~pair_mask].copy()
    pair_spread = spread.loc[pair_mask].copy()
    if pair_spread.empty:
        return base_spread

    asset_class = "TBond" if stype == "TBondCurve" else "CBond"
    current_pairs = _current_ofr_pair_ids(asset_class)
    if not current_pairs:
        return base_spread

    pair_spread = pair_spread.loc[pair_spread.index.astype(str).isin(current_pairs)]
    if pair_spread.empty:
        return base_spread

    if 'label' in pair_spread.columns and 'label' in base_spread.columns:
        pair_labels = set(pair_spread['label'].astype(str))
        base_spread = base_spread.loc[~base_spread['label'].astype(str).isin(pair_labels)]

    return pd.concat([base_spread, pair_spread], axis=0)


# Thresholds and type groupings
ZSCORE_ALERT_THRESHOLD: float = 2.0
TYPES_SIMPLE_ONLY: set[str] = set()
TYPES_WITH_FS: set[str] = {"SectorPCASpread"}
TYPES_BINARY: set[str] = {"BinarySpread"}

# Simple on-disk pickle cache keyed by file mtime to avoid repeated loads
_FIG_CACHE: Dict[str, Tuple[float, Any]] = {}


def _load_pickle_cached(path_obj) -> Any:
    """Load a pickle once per file mtime to avoid redundant disk IO."""
    path = str(path_obj)
    try:
        mtime = os.path.getmtime(path)
    except FileNotFoundError:
        return None
    cached = _FIG_CACHE.get(path)
    if cached and cached[0] == mtime:
        return cached[1]
    with open(path, 'rb') as f:
        obj = pickle.load(f)
    _FIG_CACHE[path] = (mtime, obj)
    return obj


def _build_fixing_trace(fixing_series: pd.Series) -> List[go.Scatter]:
    """Create secondary-axis fixing trace for overlay."""
    return [
        go.Scatter(
            name=fixing_series.name,
            x=fixing_series.index,
            y=fixing_series.values,
            yaxis="y2",
            line={"width": 1, "color": "red"},
        )
    ]


def _compute_x_range(spread_type: str, series: pd.Series) -> Dict[str, Any]:
    if spread_type in ["SectorPCASpread", "BinarySpread"]:
        return dict(start=min(series.index), end=max(series.index))
    dates = DateConfig.get_date_mappings()
    return dict(start=dates["d1y"], end=dates["d"])


def _compute_y_range(
    spread_type: str,
    series: pd.Series,
    x_range: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    if x_range is not None:
        try:
            # series.index may be plain datetime.date (TenorSpread) while
            # x_range's bounds are always datetime.datetime (_compute_x_range)
            # — comparing the two raises inside .loc[] and used to be silently
            # swallowed here, leaking the full multi-year history into what
            # should be a 1-year-windowed min/max. Normalize both sides to
            # pandas Timestamps before slicing so the window filter actually
            # takes effect.
            idx = pd.to_datetime(series.index)
            start = pd.Timestamp(x_range["start"])
            end = pd.Timestamp(x_range["end"])
            mask = (idx >= start) & (idx <= end)
            filtered = series.loc[mask].dropna()
            if len(filtered) > 0:
                series = filtered
        except Exception:
            pass
    return dict(low=float(series.min()) - 1, up=float(series.max()) + 1)


def _select_layout(
    spread_type: str,
    title: str,
    y_unit: str,
    x_range: Dict[str, Any],
    y_range: Dict[str, Any],
    lineinfo: Optional[Dict[str, Any]] = None,
    has_zscore: bool = False,
) -> Dict[str, Any]:
    if spread_type == "SectorPCASpread":
        return layout_ts_line(title, y_unit, x_range, y_range, lineinfo, shape=True, has_zscore=has_zscore)
    if spread_type == "BinarySpread":
        return layout_ts_line(title, y_unit, x_range, y_range, lineinfo, xmulti=True, has_zscore=has_zscore)
    return layout_ts_line(title, y_unit, x_range, y_range, lineinfo, ymulti=True, shape=True, has_zscore=has_zscore)


def build_spread_series(b: str, season: int, stype: str) -> Dict[str, Any]:
    """Assemble primary and auxiliary time series required for a spread chart."""

    def _build_stat_info_from_spread(spread_df: pd.DataFrame) -> pd.DataFrame:
        """Create a minimal StatInfo table when only a Spread DataFrame is available."""
        stat_cols = ['stationary', 'halflife', 'mean', 'vol', 'max', 'min']
        stat_info = pd.DataFrame(index=spread_df.columns, columns=stat_cols)
        stat_info.index.name = 'ID'
        for col in spread_df.columns:
            sp = pd.to_numeric(spread_df[col], errors='coerce').dropna()
            if len(sp) == 0:
                continue
            stat_info.loc[col, 'mean'] = float(sp.mean())
            stat_info.loc[col, 'vol'] = float(sp.std()) if len(sp) > 1 else 0.0
            stat_info.loc[col, 'max'] = float(sp.max())
            stat_info.loc[col, 'min'] = float(sp.min())
            stat_info.loc[col, 'halflife'] = np.nan
            stat_info.loc[col, 'stationary'] = 'NO'
        for c in ['halflife', 'mean', 'vol', 'max', 'min']:
            stat_info[c] = pd.to_numeric(stat_info[c], errors='coerce')
        return stat_info

    def _normalize_dataset(raw_ds: Any) -> Dict[str, Any]:
        """Normalize spread dataset to a dict interface used by chart builders.

        Some spread types (notably TenorSpread fallback files) may be loaded as
        a plain DataFrame instead of a dict with Spread/StatInfo.
        """
        if isinstance(raw_ds, dict):
            if 'StatInfo' in raw_ds and isinstance(raw_ds['StatInfo'], pd.DataFrame):
                return raw_ds
            if 'Spread' in raw_ds and isinstance(raw_ds['Spread'], pd.DataFrame):
                d = dict(raw_ds)
                d['StatInfo'] = _build_stat_info_from_spread(d['Spread'])
                return d

        if isinstance(raw_ds, pd.DataFrame):
            spread_df = raw_ds.apply(pd.to_numeric, errors='coerce')
            return {
                'Spread': spread_df,
                'StatInfo': _build_stat_info_from_spread(spread_df),
            }

        raise ValueError(f"Unsupported spread dataset type: {type(raw_ds)}")

    def _resolve_datasets(spread_type: str):
        raw_ds = (
            spread_ts[spread_type][FuturesConfig.SEASONS[season]]
            if spread_type == "NetBasis"
            else spread_ts[spread_type]
        )
        d = _normalize_dataset(raw_ds)
        tenors = list(d["StatInfo"].index)
        return d, tenors

    def _ensure_tenor(selected: str, tenors: List[str]) -> str:
        return selected if selected in tenors else tenors[0]

    def _primary_series(spread_type: str, d, tenor: str) -> Union[pd.Series, pd.DataFrame]:
        if spread_type in ["TBondCurve", "CBondCurve"] + ospread:
            cl = d["CloseYield"][tenor]
            cy_clean = _suppress_curve_yield_jumps(d["CurveYield"][tenor], cl)
            s = 100 * (cl - cy_clean).dropna()
        else:
            s = 100 * d["Spread"][tenor].dropna()
        return s

    dfts, tenor_options = _resolve_datasets(stype)
    b = _ensure_tenor(b, tenor_options)
    primary_series = _primary_series(stype, dfts, b)

    figinfo = getInfo(b, primary_series, dfts, "", stype)
    ftype = getFixingType(b)

    def _build_additional_series(spread_type: str, d, tenor: str, season_idx: int) -> Dict[Union[int, str], Any]:
        extra: Dict[Union[int, str], Any] = {}
        if spread_type == "BinarySpread":
            slope = 100 * d["StatInfo"].loc[tenor, "slope"]
            incpt = 100 * d["StatInfo"].loc[tenor, "intercept"]
            r2 = d["StatInfo"].loc[tenor, "R2"]
            x_vals = np.arange(0, primary_series.shape[0], 1)
            y_vals = slope * x_vals + incpt
            extra[0] = pd.Series(y_vals, index=x_vals)
            extra[1] = f"y={slope:.2f}x+{incpt:.2f}, R2: {r2:.2f}"
            return extra
        if spread_type in ["TBondCurve", "CBondCurve"] + ospread:
            cl = spread_ts[spread_type]["CloseYield"][tenor]
            extra[0] = cl
            extra[1] = _suppress_curve_yield_jumps(spread_ts[spread_type]["CurveYield"][tenor], cl)
            # CR(3m,bp) for BondCurve types: Spread series (annual %, 0.01=1bp) on y4
            if spread_type in ["TBondCurve", "CBondCurve"]:
                try:
                    spd_cr = spread_ts[spread_type].get("Spread")
                    if isinstance(spd_cr, pd.DataFrame) and tenor in spd_cr.columns:
                        extra['cr_buy'] = spd_cr[tenor]
                except Exception:
                    pass
            return extra
        if spread_type in ["TBondSwap", "CBondSwap"]:
            bc = spread_ts[spread_type]["BondCarry"][tenor]
            extra[0] = bc  # backward compat
            extra['cr_buy'] = bc    # annual bp → divide by 4 for 3m bp in trace
            extra['cr_sell'] = -bc
            return extra
        if spread_type == "SwapSpread":
            extra[0] = spread_ts[spread_type]["CarryRoll3m"][tenor]
            return extra
        if spread_type == "NetBasis":
            extra[0] = spread_ts["NetIRR"][FuturesConfig.SEASONS[season_idx]][tenor]
            return extra
        if spread_type == "TenorSpread":
            try:
                cr3m = spread_ts["TenorSpread"].get("CarryRoll3m")
                if isinstance(cr3m, pd.DataFrame) and tenor in cr3m.columns:
                    extra['cr_buy'] = cr3m[tenor]   # 3m % BUY carry (×100 for bp in trace)
                    extra['cr_sell'] = -cr3m[tenor]
            except Exception:
                pass
            extra[0] = pd.Series(dtype=float)
            return extra
        extra[0] = pd.Series(dtype=float)
        return extra

    additional_series: Dict[Union[int, str], Any] = _build_additional_series(stype, dfts, b, season)

    # Z-score = (spread - mean) / ewm_vol, using the same EWMA(span=60) vol
    # `getInfo` already resolved into `figinfo["line"]` -- current-regime scale
    # rather than a static full-window blend, so a quiet-then-active spread
    # still registers as statistically extreme. Computed generically for every
    # spread type (not just TenorSpread) so the Z-score overlay is available
    # everywhere on the Spread Time Series chart.
    _li = figinfo["line"]
    if _li.get("ewm_vol"):
        additional_series['zscore'] = ((primary_series - _li["mean"]) / _li["ewm_vol"]).dropna()

    date_common = fixing_ts.index.intersection(primary_series.index)
    fs = fixing_ts.loc[date_common, ftype]
    return {"df": primary_series, "df1": additional_series, "fs": fs, "figinfo": figinfo}


@app.callback(Output("bond-graph", "figure"),
              Input("data-refresh", "n_intervals"),
              Input('bond-type', 'value'),
              )
def bondcurve(interval, btype):
    try:
       figure = _load_pickle_cached(os.path.join(DIR_INPUT,btype+'-fig.obj'))
       return figure
    except FileNotFoundError:
       return("Error: The figure file does not exist.")


@app.callback(Output("irs-graph", "figure"),
              Input("data-refresh", "n_intervals"),
              Input('curve-type', 'value'),
              )
def irscurve(interval, ctype):
    try:
       figure = _load_pickle_cached(os.path.join(DIR_INPUT,'IRS-'+ctype+'fig.obj'))
       return figure
    except FileNotFoundError:
       return("Error: The figure file does not exist.")


def _ref_bonds_table_data(curve_type: str):
    """Reference bonds at standard tenors, showing only the relevant bond ID column.

    For TBond (China Government), show Tenor + CGB.
    For CBond (China Policybank), show Tenor + CDB.
    Data sourced from the Market Data tab's canonical reference set.
    """
    try:
        from web.tabs.market.data import _load_reference_bonds
        df = _load_reference_bonds()
        if df.empty:
            return [], []

        if curve_type == "TBond":
            df = df[["Tenor", "CGB"]]
            columns = [
                {"name": "Tenor", "id": "Tenor"},
                {"name": "CGB", "id": "CGB"},
            ]
        elif curve_type == "CBond":
            df = df[["Tenor", "CDB"]]
            columns = [
                {"name": "Tenor", "id": "Tenor"},
                {"name": "CDB", "id": "CDB"},
            ]
        else:
            # Fallback for non-bond curves (shouldn't happen, but be safe)
            return [], []

        return df.to_dict("records"), columns
    except Exception as e:
        print(f"[curves_graph] ref bonds load error: {e}")
        return [], []


_CURVE_TYPE_LABELS = {
    "TBond": "China Government Bond",
    "CBond": "China Policybank Bond",
    "IRSSpot": "IRS Spot Curve",
    "IRSForward": "IRS Forward Curve",
}


def _trace_field(trace: Any, field: str, default: Any = None) -> Any:
    """Read a field off a trace, whether it's a plain dict (plotCurve) or a
    go.Scatter/go.Bar object (plotIRSSpotCurve/plotIRSForwardCurve return go.Figure)."""
    if isinstance(trace, dict):
        return trace.get(field, default)
    return getattr(trace, field, default)


def _trace_by_name(figure: Any, name: str) -> Any:
    """Find a trace (dict or graph_objs trace) by its `name` in a pickled Plotly figure."""
    traces = figure.get("data", []) if isinstance(figure, dict) else getattr(figure, "data", [])
    for tr in traces:
        if _trace_field(tr, "name") == name:
            return tr
    return None


def _decode_plotly_array(value: Any) -> Any:
    """Decode Plotly 6.x's compact typed-array form ({'dtype', 'bdata'}), which
    go.Scatter/.Bar properties can return as-is after a pickle round-trip."""
    if isinstance(value, dict) and "bdata" in value and "dtype" in value:
        import base64
        return np.frombuffer(base64.b64decode(value["bdata"]), dtype=np.dtype(value["dtype"]))
    return value


def _xy_series(trace: Any) -> pd.Series:
    if trace is None:
        return pd.Series(dtype=float)
    x = pd.to_numeric(pd.Series(_decode_plotly_array(_trace_field(trace, "x", []))), errors="coerce")
    y = pd.to_numeric(pd.Series(_decode_plotly_array(_trace_field(trace, "y", []))), errors="coerce")
    s = pd.Series(y.to_numpy(), index=x.to_numpy()).dropna()
    return s[~s.index.isna()].sort_index()


def _nearest(series: pd.Series, target: float) -> Optional[float]:
    if series.empty:
        return None
    idx = (series.index.to_series() - target).abs().idxmin()
    return float(series.loc[idx])


def _annuity_mdur(term_years: float, rate: float = 0.03, freq: int = 2) -> float:
    """Approximate modified duration of a par instrument at a given tenor,
    using a simple annuity closed-form (same style as curves.generators.pairs.swap_dv01,
    duplicated inline here since graphs.py only has bare (tenor, yield) points, no schedule)."""
    if term_years <= 0:
        return 0.0
    alpha = 1.0 / freq
    n = int(round(term_years * freq))
    v = 1.0 / (1.0 + rate / freq)
    annuity = alpha * (v * (1 - v ** n) / (1 - v)) if n > 0 else 0.0
    return annuity


def _curve_snapshot_stats(curve_type: str, figure: Any) -> Dict[str, Any]:
    """Derive the right-rail snapshot (spot levels, slope, bid-offer, fwd peak)
    directly from the already-drawn traces, so the rail always matches the chart."""
    stats: Dict[str, Any] = {}
    try:
        if curve_type in ("TBond", "CBond"):
            # plotCurve names the fitted hero (yield) curve trace 'SpotRate'.
            hero = _xy_series(_trace_by_name(figure, "SpotRate"))
            band = _trace_by_name(figure, "Bid–Offer")
            mid = _xy_series(_trace_by_name(figure, "Mid"))
            if not hero.empty:
                s10y = _nearest(hero, 10.0)
                s1y = _nearest(hero, 1.0)
                s5y = _nearest(hero, 5.0)
                stats["10Y Spot"] = s10y
                stats["1Y Spot"] = s1y
                if s5y is not None and s1y is not None:
                    stats["1s5s"] = (s5y - s1y) * 100.0
                spot_arr = hero.values.astype(float)
                tenor_arr = hero.index.values.astype(float)
                if len(tenor_arr) > 1:
                    # Best rolldown point: 1Y rolldown = y(T) - y(T-1Y), interpolated
                    # off the smooth fitted spot curve, holding the curve static, then
                    # duration-weighted (bp x Mdur(T-1Y)) to approximate the actual 1Y
                    # total-return effect rather than raw yield pickup — otherwise the
                    # metric is biased toward the belly regardless of price sensitivity.
                    horizon = 1.0
                    eligible = tenor_arr[tenor_arr - horizon >= tenor_arr.min()]
                    if len(eligible) > 0:
                        y_now = np.interp(eligible, tenor_arr, spot_arr)
                        y_rolled = np.interp(eligible - horizon, tenor_arr, spot_arr)
                        rolldown_bp = (y_now - y_rolled) * 100.0
                        mdur = np.array([_annuity_mdur(t - horizon) for t in eligible])
                        rolldown_return_bp = rolldown_bp * mdur
                        rd_series = pd.Series(rolldown_return_bp, index=eligible)
                        rd_peak_idx = rd_series.idxmax()
                        rd_peak_val = rd_series.max()
                        if not pd.isna(rd_peak_idx) and not pd.isna(rd_peak_val):
                            stats["Best Rolldown"] = (float(rd_peak_val), float(rd_peak_idx))
            if band is not None:
                lo = pd.to_numeric(pd.Series(_decode_plotly_array(_trace_field(band, "base", []))), errors="coerce")
                width = pd.to_numeric(pd.Series(_decode_plotly_array(_trace_field(band, "y", []))), errors="coerce")
                spr = (width.dropna().abs() * 100.0)  # abs() ensures positive spread
                if not spr.empty:
                    stats["Avg Bid–Ofr"] = float(spr.mean())
                stats["Instruments"] = int(lo.notna().sum())
            elif not mid.empty:
                stats["Instruments"] = int(mid.shape[0])
        elif curve_type in ("IRSSpot", "IRSForward"):
            # plotIRSSpotCurve names the fit trace 'r7dFitCurve'/'s3mFitCurve';
            # plotIRSForwardCurve names it 'FR007FitCurve'/'Shibor3MFitCurve'.
            hero_name = "FR007FitCurve" if curve_type == "IRSForward" else "r7dFitCurve"
            sec_name = "Shibor3MFitCurve" if curve_type == "IRSForward" else "s3mFitCurve"
            hero = _xy_series(_trace_by_name(figure, hero_name))
            sec = _xy_series(_trace_by_name(figure, sec_name))
            if not hero.empty:
                s10y = _nearest(hero, 10.0)
                s5y = _nearest(hero, 5.0)
                stats["FR007 10Y"] = s10y
                stats["FR007 5Y"] = s5y
                # Repo7d-1s5s: use actual IRS contract quotes (FR007S5Y.IR - FR007S1Y.IR)
                # from IRS-spdsrt.pkl, not derived from fitted curve.
                try:
                    irs_data = _load_pickle_cached(os.path.join(DIR_INPUT, 'IRS-spdsrt.pkl'))
                    if irs_data and 'swaps' in irs_data:
                        swaps = irs_data['swaps']
                        if 'FR007S5Y.IR' in swaps.index and 'FR007S1Y.IR' in swaps.index:
                            s5y_quote = float(swaps.loc['FR007S5Y.IR', 'Quote'])
                            s1y_quote = float(swaps.loc['FR007S1Y.IR', 'Quote'])
                            stats["Repo7d-1s5s"] = (s5y_quote - s1y_quote) * 100.0
                except Exception:
                    pass  # Fallback: leave Repo7d-1s5s unset if data unavailable
            if not sec.empty:
                stats["Shibor3M 10Y"] = _nearest(sec, 10.0)
            if curve_type == "IRSSpot" and not hero.empty and len(hero) > 1:
                # Best rolldown point on the FR007 spot swap curve: 1Y rolldown
                # = rate(T) - rate(T-1Y), interpolated off the fitted curve, then
                # duration-weighted (bp x Mdur(T-1Y), annuity proxy per
                # curves.generators.pairs.swap_dv01) to approximate 1Y total return.
                tenor_arr = hero.index.values.astype(float)
                rate_arr = hero.values.astype(float)
                horizon = 1.0
                eligible = tenor_arr[tenor_arr - horizon >= tenor_arr.min()]
                if len(eligible) > 0:
                    r_now = np.interp(eligible, tenor_arr, rate_arr)
                    r_rolled = np.interp(eligible - horizon, tenor_arr, rate_arr)
                    rolldown_bp = (r_now - r_rolled) * 100.0
                    mdur = np.array([_annuity_mdur(t - horizon, rate=0.015, freq=4) for t in eligible])
                    rolldown_return_bp = rolldown_bp * mdur
                    rd_series = pd.Series(rolldown_return_bp, index=eligible)
                    rd_peak_idx = rd_series.idxmax()
                    rd_peak_val = rd_series.max()
                    if not pd.isna(rd_peak_idx) and not pd.isna(rd_peak_val):
                        stats["Best Rolldown"] = (float(rd_peak_val), float(rd_peak_idx))
    except Exception as e:
        print(f"[curve_snapshot] stats error: {e}")
    return stats


def _snapshot_stat(label: str, value: str, big: bool = False) -> html.Div:
    return html.Div([
        html.Div(label, className="curve-snapshot__k"),
        html.Div(value, className="curve-snapshot__v" + (" curve-snapshot__v--big" if big else "")),
    ], className="curve-snapshot__stat")


def _render_curve_snapshot(curve_type: str, stats: Dict[str, Any]) -> Any:
    """Build the right-rail 'Curve Snapshot' panel matching the restyled mockup."""
    if not stats:
        return []

    if curve_type in ("TBond", "CBond"):
        rows = [html.H3("Curve Snapshot", className="curve-snapshot__title")]
        s10y = stats.get("10Y Spot")
        if s10y is not None:
            rows.append(_snapshot_stat("10Y Spot", f"{s10y:.3f} %", big=True))
        grid_top = []
        s1y = stats.get("1Y Spot")
        if s1y is not None:
            grid_top.append(_snapshot_stat("1Y Spot", f"{s1y:.3f} %"))
        slope = stats.get("1s5s")
        if slope is not None:
            grid_top.append(_snapshot_stat("Repo7d-1s5s", f"{slope:+.1f} bp"))
        if grid_top:
            rows.append(html.Div(grid_top, className="curve-snapshot__grid2"))
        grid_bottom = []
        spr = stats.get("Avg Bid–Ofr")
        if spr is not None:
            grid_bottom.append(_snapshot_stat("Avg Bid–Ofr", f"{spr:.1f} bp"))
        n = stats.get("Instruments")
        if n is not None:
            grid_bottom.append(_snapshot_stat("Instruments", str(n)))
        if grid_bottom:
            rows.append(html.Div(className="curve-snapshot__divider"))
            rows.append(html.Div(grid_bottom, className="curve-snapshot__grid2"))
        rolldown = stats.get("Best Rolldown")
        if rolldown is not None:
            rows.append(html.Div(className="curve-snapshot__divider"))
            rows.append(_snapshot_stat("Best Rolldown Return (1Y) @ Term", f"{rolldown[0]:+.1f} bp @ {rolldown[1]:.2f}Y"))
        return rows

    # IRS spot / forward
    rows = [html.H3("Curve Snapshot", className="curve-snapshot__title")]
    fr10 = stats.get("FR007 10Y")
    if fr10 is not None:
        rows.append(_snapshot_stat("FR007 10Y", f"{fr10:.3f} %", big=True))
    grid_top = []
    fr5 = stats.get("FR007 5Y")
    if fr5 is not None:
        grid_top.append(_snapshot_stat("FR007 5Y", f"{fr5:.3f} %"))
    slope = stats.get("Repo7d-1s5s")
    if slope is not None:
        grid_top.append(_snapshot_stat("Repo7d-1s5s", f"{slope:+.1f} bp"))
    if grid_top:
        rows.append(html.Div(grid_top, className="curve-snapshot__grid2"))
    grid_bottom = []
    shi10 = stats.get("Shibor3M 10Y")
    if shi10 is not None:
        grid_bottom.append(_snapshot_stat("Shibor3M 10Y", f"{shi10:.3f} %"))
    if grid_bottom:
        rows.append(html.Div(className="curve-snapshot__divider"))
        rows.append(html.Div(grid_bottom, className="curve-snapshot__grid2"))
    rolldown = stats.get("Best Rolldown")
    if rolldown is not None:
        rows.append(html.Div(className="curve-snapshot__divider"))
        rows.append(_snapshot_stat("Best Rolldown Return (1Y) @ Term", f"{rolldown[0]:+.1f} bp @ {rolldown[1]:.2f}Y"))
    return rows


@app.callback([Output("curves-graph", "figure"),
               Output("curves-title", "children"),
               Output("ref-bonds-container", "style"),
               Output("ref-bonds-t", "data"),
               Output("ref-bonds-t", "columns"),
               Output("curves-chart-subtitle", "children"),
               Output("curves-snapshot", "children")],
              Input("data-refresh", "n_intervals"),
              Input('curve-selection', 'value'),
              )
def curves_graph(interval, curve_type):
    """Combined callback for bond and IRS curves."""
    from datetime import datetime
    subtitle = _CURVE_TYPE_LABELS.get(curve_type, curve_type or "")
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    subtitle_with_time = f"{subtitle} · {timestamp}"
    try:
        if curve_type in ['TBond', 'CBond']:
            # Bond curves
            figure = _load_pickle_cached(os.path.join(DIR_INPUT, curve_type + '-fig.obj'))
            title = "Real Time Bond Curves"
            ref_bonds_style = {"display": "block"}  # Show reference bonds table
            ref_bonds_data, ref_bonds_columns = _ref_bonds_table_data(curve_type)
        elif curve_type == 'IRSSpot':
            # IRS Spot curve
            figure = _load_pickle_cached(os.path.join(DIR_INPUT, 'IRS-spotfig.obj'))
            title = "Real Time Interest Rate Swap Curves - Spot"
            ref_bonds_style = {"display": "none"}  # Hide reference bonds table
            ref_bonds_data, ref_bonds_columns = [], []
        elif curve_type == 'IRSForward':
            # IRS Forward curve
            figure = _load_pickle_cached(os.path.join(DIR_INPUT, 'IRS-forwardfig.obj'))
            title = "Real Time Interest Rate Swap Curves - Forward"
            ref_bonds_style = {"display": "none"}  # Hide reference bonds table
            ref_bonds_data, ref_bonds_columns = [], []
        else:
            # Default fallback
            figure = _load_pickle_cached(os.path.join(DIR_INPUT, 'TBond-fig.obj'))
            title = "Real Time Bond Curves"
            ref_bonds_style = {"display": "block"}
            ref_bonds_data, ref_bonds_columns = _ref_bonds_table_data("TBond")

        snapshot = _render_curve_snapshot(curve_type, _curve_snapshot_stats(curve_type, figure))
        return figure, title, ref_bonds_style, ref_bonds_data, ref_bonds_columns, subtitle_with_time, snapshot
    except FileNotFoundError:
        empty_figure = {"data": [], "layout": {"title": "Error: The figure file does not exist."}}
        return empty_figure, "Error Loading Curves", {"display": "none"}, [], [], subtitle_with_time, []


@app.callback(Output("trend-graph", "figure"),
              Input("data-refresh", "n_intervals"),
              Input('trend-type', 'value'),
              )
def trend(interval, ctype):
    try:
       figure = _load_pickle_cached(os.path.join(DIR_INPUT,'trend-fig.obj'))
       return figure[ctype]
    except FileNotFoundError:
       return("Error: The figure file does not exist.")


# NOTE: bar-click -> #ticker wiring lives in
# web/tabs/fixed_income/spreads.py::_display_click_data, which is a strict
# superset of this (handles BondNewIssue specially and writes the
# display-truncated OFR-ladder label alongside the real ID in the
# "ticker-id" store). A duplicate @app.callback(Output("ticker", ...)) here
# used to double-fire on every bar click and race with it for the same
# output; removed. display_click_data is kept as a plain function only for
# any remaining direct callers/tests.
def display_click_data(clickData):
    if not clickData or "points" not in clickData or not clickData["points"]:
        raise PreventUpdate
    point = clickData["points"][0]
    customdata = point.get("customdata")
    if isinstance(customdata, (list, tuple)) and customdata:
        return customdata[0]
    if customdata is not None:
        return customdata
    return point.get("x", point.get("label"))


# NOTE: the "graph-spread-bar" callback wiring lives in
# web/tabs/fixed_income/spreads.py::_update_spread_bar, a strict superset of
# this (futures types, Misc-spds.pkl fallback, manual refresh button). A
# duplicate @app.callback here raced it for the same output on the shared
# app; removed. statistics is kept as a plain function for its real caller.
def statistics(interval, data_rt_js, stype, season):
    if not data_rt_js:
        empty_layout = layout_stat(yunits.get(stype, "Z-score"))
        return go.Figure(data=[], layout=empty_layout)
    data_rt = json.loads(data_rt_js)

    if stype == 'NetBasis':
        df_raw = data_rt.get(stype, {}).get(FuturesConfig.SEASONS[season])
    else:
        df_raw = data_rt.get(stype)
    if df_raw is None:
        raise PreventUpdate
    df_ = pd.DataFrame(df_raw)
    yunit = "Z-score"
    keep_cols = ['spread', 'Zscore']
    if 'label' in df_.columns:
        keep_cols.append('label')
    spread = df_[keep_cols].dropna(subset=['spread', 'Zscore']).copy()
    spread = _filter_current_ofr1_mature_rv(stype, spread)
    if spread.empty:
        empty_layout = layout_stat(yunit)
        return go.Figure(data=[], layout=empty_layout)
    spread['color'] = spread['Zscore'].apply(_zscore_color)

    # Sort by index (ticker code) for better readability
    if stype == 'SectorPCASpread':
        spread = spread.loc[sorted(spread.index, key=_sector_pca_sort_key)]
    elif stype == 'TenorSpread':
        # ICPRepo7d-* is the retired name for the same NCD/ICP-vs-repo
        # instrument now generated as NCDRepo7d-* (curves.generators.stat);
        # it lingers in Tenor-spds.pkl because updatePKL merges by column
        # rather than overwriting, so filter the stale duplicate here.
        spread = spread.loc[~spread.index.astype(str).str.startswith('ICPRepo7d-')]
        spread = spread.loc[sorted(spread.index, key=_tenor_spread_sort_key)]
    else:
        spread = spread.sort_index()
    
    trace = getTraceStat(spread,stype)
    layout = layout_stat(yunit)
    figure = go.Figure(data=[trace], layout=layout)
    figure.update_layout(clickmode='event+select')
    return figure


# NOTE: the "graph-spread" callback wiring lives in
# web/tabs/fixed_income/spreads.py::_update_spread_ts, which drives this
# function from the "ticker-id" store (the real ticker) rather than the
# "ticker" div (a display label). A duplicate @app.callback(Output(
# "graph-spread", ...)) here registered first on the shared app and won,
# feeding display labels into build_spread_series; those miss StatInfo.index
# and got silently coerced to tenors[0] (TBond-1.0Y) by _ensure_tenor.
# Removed -- spreadts is kept as a plain function for its real caller.
def spreadts(stype, season, b):
    dfc = build_spread_series(b, season, stype)
    df = dfc["df"]
    df1 = dfc["df1"]
    fs = dfc["fs"]
    figinfo = dfc["figinfo"]
    title = figinfo["title"]
    lineinfo = figinfo["line"]

    zscore = df1.get('zscore') if isinstance(df1, dict) else None
    trace_main = getTrace(df, stype)
    trace_zscore = getZscoreTrace(zscore)
    trace_add = getTraceAdd(df1, stype, ticker=b)
    trace_fs = _build_fixing_trace(fs)
    has_zscore = bool(zscore is not None and not zscore.empty)

    if stype in TYPES_BINARY:
        data = trace_main + trace_add
        has_zscore = False  # trace_zscore is never included for this type
    elif stype in TYPES_SIMPLE_ONLY:
        data = trace_main
        has_zscore = False
    elif stype in TYPES_WITH_FS:
        data = trace_zscore + trace_main + trace_fs
    else:
        data = trace_zscore + trace_main + trace_fs + trace_add

    xrg = _compute_x_range(stype, df)
    # Z-score owns the primary axis when available (see getZscoreTrace); the
    # raw spread range only matters for its own demoted y5 axis, scoped below.
    if has_zscore:
        yrg = _compute_y_range(stype, zscore, x_range=xrg)
    else:
        yrg = _compute_y_range(stype, df, x_range=xrg)
    layout = _select_layout(stype, title, yunits[stype], xrg, yrg, lineinfo, has_zscore=has_zscore)

    # Explicitly scope yaxis2 (fixing overlay), yaxis3/yaxis4 (CR 3m) and yaxis5
    # (demoted raw spread) ranges to the visible x-window so right axes scale
    # to 1Y data, not full history.
    _axis_sources = [("yaxis2", trace_fs), ("yaxis3", trace_add), ("yaxis4", trace_add), ("yaxis5", trace_main)]
    for axis_key, traces in _axis_sources:
        if axis_key not in layout:
            continue
        _vals: List[float] = []
        _tag = axis_key.replace("yaxis", "y")  # "yaxis2" → "y2", "yaxis3" → "y3", etc.
        for t in traces:
            if getattr(t, "yaxis", None) == _tag and t.x is not None and t.y is not None:
                try:
                    s = pd.Series(list(t.y), index=pd.to_datetime(list(t.x))).dropna()
                    s = s.loc[xrg["start"]:xrg["end"]]
                    _vals.extend(s.values.tolist())
                except Exception:
                    pass
        if _vals:
            layout[axis_key]["range"] = [min(_vals) - 1, max(_vals) + 1]

    if not has_zscore:
        return dict(data=data, layout=layout)

    return _split_zscore_subplot(data, layout)


# Row-2 axis re-anchoring: the flat single-panel layout puts the demoted
# spread on y5 and type-specific overlays on y2/y3/y4, all "overlaying: y"
# (the primary axis, which z-score occupies). Splitting z-score into its own
# row means row 2's own primary axis takes the 'y' slot instead, so every
# other axis's "overlaying" target moves from 'y' to row 2's primary axis
# name and its domain is clipped to row 2's vertical span.
_ROW2_OVERLAY_AXES = ("yaxis2", "yaxis3", "yaxis4", "yaxis5")

# layout_ts_line() dicts (a) use the legacy Plotly.js "titlefont" key, invalid
# on the modern graph_objs axis schema used by update_yaxes/update_xaxes
# below, and (b) hardcode anchor='x' for the old single-x-axis panel — wrong
# once row 1/row 2 have their own x-axes; make_subplots already computes the
# correct anchor per row, so it must not be clobbered by the copied dict.
def _sanitize_axis_dict(d: Dict[str, Any]) -> Dict[str, Any]:
    d = dict(d)
    d.pop("anchor", None)
    font = d.pop("titlefont", None)
    if font and isinstance(d.get("title"), str):
        d["title"] = {"text": d["title"], "font": font}
    return d


def _split_zscore_subplot(data: List[Any], layout: Dict[str, Any]) -> Dict[str, Any]:
    """Rebuild a flat one-panel {data, layout} dict as a 2-row subplot figure.

    Row 1 (top): Z-score + its mean/±1σ/±2σ threshold lines — the actual
    entry/exit signal, on its own clean axis (one axis, per the "never a
    dual-axis chart" rule: overlaying it with the raw spread invents a
    scale relationship that isn't there).
    Row 2 (bottom): everything else (raw spread + any type-specific
    overlays), keeping their existing relative right-side axes but rebased
    onto row 2's own primary axis instead of sharing row 1's.
    """
    fig = make_subplots(
        rows=2, cols=1,
        shared_xaxes=True,
        vertical_spacing=0.08,
        row_heights=[0.38, 0.62],
    )

    # Row 2's own primary axis takes over the 'y' slot that z-score vacates;
    # every other flat-layout axis (y2..y5) is renamed once, up front, to a
    # fixed target so trace tags and axis names are computed from the same
    # single mapping — never mutated and re-scanned (a trace on y5, once
    # promoted to y2, must not then be swept up by a later y2->y3 rename).
    _axis_tag_map = {"y": "y2", "y5": "y2", "y2": "y3", "y3": "y4", "y4": "y5"}

    zscore_traces = [t for t in data if getattr(t, "yaxis", "y") in (None, "y")]
    other_traces = [t for t in data if getattr(t, "yaxis", "y") not in (None, "y")]

    for t in zscore_traces:
        fig.add_trace(t, row=1, col=1)
    for t in other_traces:
        # fig.add_trace(row=, col=) overwrites .yaxis to match the subplot's
        # base axis, so the target axis must be reapplied on the trace
        # already inside fig.data — not on `t` before it's added.
        target = _axis_tag_map.get(t.yaxis or "y", t.yaxis or "y")
        fig.add_trace(t, row=2, col=1)
        fig.data[-1].update(yaxis=target)

    # --- Row 1: Z-score axis + threshold shapes/annotations ---
    y1_layout = _sanitize_axis_dict(layout.get("yaxis", {}))
    y1_layout["fixedrange"] = True
    fig.update_yaxes(y1_layout, row=1, col=1)

    shapes = list(layout.get("shapes", []) or [])
    annotations = list(layout.get("annotations", []) or [])
    for shp in shapes:
        shp["yref"] = "y1"
    for ann in annotations:
        ann["yref"] = "y1"
    fig.update_layout(shapes=shapes, annotations=annotations)

    # --- Row 2: main spread axis + any type-specific overlay axes ---
    # The main "Spread" trace was on y5 in the flat layout (see getTrace) —
    # promote it to row 2's own primary axis ('y2' in the 2-row figure).
    y2_layout = _sanitize_axis_dict(layout.get("yaxis5", layout.get("yaxis", {})))
    y2_layout.pop("overlaying", None)
    y2_layout.pop("side", None)
    y2_layout["fixedrange"] = True
    fig.update_yaxes(y2_layout, row=2, col=1)

    # Any remaining type-specific overlay axes (fixing rate / CR buy-sell /
    # curve yield) keep overlaying row 2's own axis, positioned further out
    # on the right so they don't collide with row 2's primary axis line.
    # Row-2 axes are named yaxis3/yaxis4/yaxis5 in the 2-row figure (yaxis and
    # yaxis2 are already taken by row 1's primary and row 2's primary axes),
    # matching the trace-tag renames in _axis_tag_map above.
    _right_positions = {"yaxis3": 0.97, "yaxis4": 0.90, "yaxis5": 0.83}
    _source_of = {"yaxis3": "yaxis2", "yaxis4": "yaxis3", "yaxis5": "yaxis4"}
    for new_name, right_pos in _right_positions.items():
        src_key = _source_of[new_name]
        if src_key not in layout:
            continue
        axis_layout = _sanitize_axis_dict(layout[src_key])
        axis_layout["overlaying"] = "y2"
        axis_layout["position"] = right_pos
        axis_layout["anchor"] = "free"
        fig.layout[new_name] = axis_layout

    fig.update_xaxes(_sanitize_axis_dict(layout.get("xaxis", {})), row=2, col=1)

    base = {k: v for k, v in layout.items()
            if k not in ("shapes", "annotations", "xaxis", "yaxis", "yaxis2", "yaxis3", "yaxis4", "yaxis5")}
    fig.update_layout(**base)
    return fig
