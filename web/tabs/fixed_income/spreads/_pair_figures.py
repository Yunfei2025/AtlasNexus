# -*- coding: utf-8 -*-
"""Spread-view chart for the TBondCurve / CBondCurve pair instruments.

``OFR{k}OTR-{bucket}`` (Track A) and ``<bond>-L`` (Track B): see
docs/dev/tbondcurve-cbondcurve-pair-signal-plan.md, Phase 3.

Panels: (1) both legs' yields with vertical markers where a leg changed,
(2) the traded signal with its mean and +-1/+-2 sigma bands (z-score scale = the EWMA vol the
backtest and the scanner use), (3) each leg's curve rich/cheap (residual to the affine curve)
where the curve covers the leg.  The header names the current legs and the gate verdict.
"""
from __future__ import annotations

from typing import Optional

import numpy as np
import pandas as pd
import plotly.graph_objs as go
from plotly.subplots import make_subplots

from ._futures_figures import fut_empty

_LEG1, _LEG2, _SIG, _BAND = '#1f77b4', '#ff7f0e', '#2ca02c', 'rgba(120,120,120,0.35)'


def pair_series(stype: str, ticker: str) -> Optional[dict]:
    """Series for one pair instrument (None if it cannot be built)."""
    from curves.refreshers.otr_ofr_rv import (
        _cached_panels, _role_series_for, _HEDGE_ID_RE, _role_lookup, pair_gate_reason)
    from curves.refreshers.bond_hedge_pairs import build_pair
    import os, re
    from curves.utils.file import loadPKL
    from settings.paths import DIR_INPUT
    ac = 'TBond' if stype == 'TBondCurve' else 'CBond'
    panels = _cached_panels(ac)
    resid = panels['resid']
    if _HEDGE_ID_RE.match(str(ticker)):
        d = build_pair(str(ticker)[:-4], panels)
        ids1 = pd.Series(str(ticker)[:-4], index=d.index)
        ids2 = d['L']
        sig = d['e']
        track = 'B'
    else:
        m = re.match(r'^OFR(\d+)OTR-(.+)$', str(ticker))
        if not m:
            return None
        k, bucket = int(m.group(1)), m.group(2)
        lad = loadPKL(os.path.join(DIR_INPUT, f'{ac}-newissue.pkl')).get(bucket)
        if not isinstance(lad, pd.DataFrame) or lad.empty:
            return None
        d = _role_series_for(ac, lad, k, bucket)
        ids1, ids2, sig = d['id1'], d['id2'], d['e']
        track = 'A'
    curve_ok = track == 'B' or ticker.endswith(('5Y', '10Y'))
    out = {'ac': ac, 'track': track, 'y1': d['y1'], 'y2': d['y2'], 'sig': sig, 'ids1': ids1, 'ids2': ids2,
           'chg': d.index[d['leg_change'].fillna(False).to_numpy(bool)]}
    if curve_ok:
        out['r1'] = _role_lookup(resid, ids1)
        out['r2'] = _role_lookup(resid, ids2)
    return out


def pair_figure(stype: str, ticker: str, gate_text: str = ''):
    try:
        s = pair_series(stype, ticker)
    except Exception as exc:                                  # pragma: no cover - defensive
        return fut_empty(f"Cannot build {ticker}: {str(exc)[:80]}")
    if s is None or s['sig'].dropna().empty:
        return fut_empty(f"No history for {ticker}")
    sig = s['sig'].dropna()
    has_curve = 'r1' in s
    rows = 3 if has_curve else 2
    fig = make_subplots(rows=rows, cols=1, shared_xaxes=True, vertical_spacing=0.06,
                        row_heights=[0.34, 0.40, 0.26] if has_curve else [0.45, 0.55],
                        subplot_titles=(['Leg yields (%)', 'Traded signal (bp)'] + (['Curve rich/cheap by leg (bp)'] if has_curve else [])))
    fig.add_trace(go.Scatter(x=s['y1'].index, y=s['y1'], name='Long leg', line=dict(color=_LEG1, width=1.4)), 1, 1)
    fig.add_trace(go.Scatter(x=s['y2'].index, y=s['y2'], name='Hedge leg', line=dict(color=_LEG2, width=1.4)), 1, 1)

    bp = sig * 100.0
    mean = float(bp.mean())
    vol = float(bp.ewm(span=60, min_periods=20).std().iloc[-1]) if len(bp) > 20 else float(bp.std())
    fig.add_trace(go.Scatter(x=bp.index, y=bp, name='Signal', line=dict(color=_SIG, width=1.5)), 2, 1)
    for mult, dash in ((0, 'solid'), (1, 'dot'), (-1, 'dot'), (2, 'dash'), (-2, 'dash')):
        fig.add_hline(y=mean + mult * vol, line=dict(color=_BAND, width=1, dash=dash), row=2, col=1)
    if has_curve:
        fig.add_trace(go.Scatter(x=s['r1'].index, y=s['r1'] * 100, name='Long leg vs curve', line=dict(color=_LEG1, width=1.1)), 3, 1)
        fig.add_trace(go.Scatter(x=s['r2'].index, y=s['r2'] * 100, name='Hedge leg vs curve', line=dict(color=_LEG2, width=1.1)), 3, 1)
        fig.add_hline(y=0, line=dict(color=_BAND, width=1), row=3, col=1)
    for d in s['chg']:
        for r in range(1, rows + 1):
            fig.add_vline(x=d, line=dict(color='rgba(200,60,60,0.45)', width=1, dash='dot'), row=r, col=1)

    last1 = s['ids1'].dropna().iloc[-1] if s['ids1'].notna().any() else ''
    last2 = s['ids2'].dropna().iloc[-1] if s['ids2'].notna().any() else ''
    z = (bp.iloc[-1] - mean) / vol if vol > 0 else float('nan')
    try:
        import os
        from curves.utils.file import loadPKL
        from settings.paths import DIR_INPUT
        for _b, _df in loadPKL(os.path.join(DIR_INPUT, f"{s['ac']}-newissue.pkl")).items():
            if isinstance(_df, pd.DataFrame) and 'otr_id' in _df.columns and _df['otr_id'].dropna().size \
                    and _df['otr_id'].dropna().iloc[-1] == last2:
                last2 = f"{last2} (OTR {_b})"
                break
    except Exception:
        pass
    head = f"{ticker}: long {last1} / short {last2} · signal {bp.iloc[-1]:.1f}bp · z {z:+.2f} · {len(s['chg'])} hedge changes"
    if gate_text:
        head += f" · NOT A CANDIDATE: {gate_text}"
    fig.update_layout(title=dict(text=head, font=dict(size=13)), plot_bgcolor='rgba(0,0,0,0)', paper_bgcolor='rgba(0,0,0,0)',
                      legend=dict(orientation='h', y=-0.08), margin=dict(l=50, r=20, t=70, b=40), height=620)
    return fig


def is_pair_ticker(stype: str, ticker) -> bool:
    if stype not in ('TBondCurve', 'CBondCurve') or not ticker:
        return False
    from curves.refreshers.otr_ofr_rv import is_rv_instrument_id
    return '|' not in str(ticker) and is_rv_instrument_id(ticker)
