# -*- coding: utf-8 -*-
"""Track B: fixed bond X against a stable liquid hedge L (``<X>-L``).

See docs/dev/tbondcurve-cbondcurve-pair-signal-plan.md section 8b.

Signal  e_X(t) = resid_X(t) - resid_L(t)   (affine-curve residuals, %), L chosen per date:
  candidates = bonds within +-1y of X's remaining maturity, more liquid than X (20-day mean
  turnover), with a valid yield and residual; take the top 3 by turnover, then the one nearest
  in maturity; sticky (keep yesterday's L while it is still a candidate).  No candidate -> NaN.
Trade   long X / short L when e is high (X cheap), one-way.  P&L is on the SAME two bonds as the
  previous close, so an L change is a force-close date and never books a jump.
"""
from __future__ import annotations

import os
from typing import Dict, Optional

import numpy as np
import pandas as pd

from settings.paths import DIR_INPUT, DIR_DATA

from settings.fixed_income import BondHedgeConfig as _C

MAT_WINDOW_Y = _C.MAT_WINDOW_Y
TURNOVER_WINDOW = _C.TURNOVER_WINDOW
TOP_N = _C.TOP_N


TURNOVER_FILE = '{}-turnover.pkl'


def _load_turnover(asset_class, act, _read_pickle_compat, _load_balance_history, _balance_asof):
    """Daily turnover (volume / balance) on act's grid. Built from the database px/balance files when they
    exist and saved to DIR_INPUT/{ac}-turnover.pkl; a machine without the database reads that file."""
    path = os.path.join(DIR_INPUT, TURNOVER_FILE.format(asset_class))
    try:
        px = _read_pickle_compat(os.path.join(str(DIR_DATA), f'{asset_class}-px.pkl'), f'{asset_class}-px.pkl')
        vol = px['Volume'].apply(pd.to_numeric, errors='coerce')
        vol.index = pd.to_datetime(vol.index)
        vol = vol.reindex(index=act.index, columns=act.columns)
        bal = _load_balance_history(asset_class)
        balm = pd.DataFrame(np.nan, index=act.index, columns=act.columns)
        if not bal.empty:
            pos = bal.index.searchsorted(act.index, side='right') - 1
            for d_i, p in enumerate(np.maximum(pos, 0)):
                balm.iloc[d_i] = pd.to_numeric(bal.iloc[p].reindex(act.columns), errors='coerce').to_numpy()
        turnover = vol / balm / 1e8
        if turnover.notna().any().any():
            try:
                turnover.to_pickle(path)
            except Exception:
                pass
            return turnover
    except Exception:
        if not os.path.exists(path):
            raise
    cached = pd.read_pickle(path)
    cached.index = pd.to_datetime(cached.index)
    return cached.reindex(index=act.index, columns=act.columns)



def load_panels(asset_class: str) -> Dict[str, pd.DataFrame]:
    """resid, yld (ytm_act), turnover (volume/balance), mat (years to maturity) -- all dates x bonds."""
    from curves.utils.file import loadPKL
    from curves.utils.loader import loadInstrumentDefinition, _read_pickle_compat
    from curves.calibration.otr_ofr_universe import _load_balance_history, _balance_asof
    cv = loadPKL(os.path.join(DIR_INPUT, f'{asset_class}-cvpx.pkl'))
    act = cv['ytm_act'].apply(pd.to_numeric, errors='coerce')
    quo = cv['ytm_quo'].apply(pd.to_numeric, errors='coerce').reindex(index=act.index, columns=act.columns)
    resid = act - quo
    df_def = loadInstrumentDefinition(asset_class)['Def']
    turnover = _load_turnover(asset_class, act, _read_pickle_compat, _load_balance_history, _balance_asof)
    mat_dt = pd.to_datetime(df_def['到期日期']).reindex(act.columns)
    mat = pd.DataFrame({c: (mat_dt[c] - act.index).days / 365.25 for c in act.columns}, index=act.index) \
        if False else pd.DataFrame(((mat_dt.to_numpy()[None, :] - act.index.to_numpy()[:, None]) / np.timedelta64(1, 'D')) / 365.25,
                                   index=act.index, columns=act.columns)
    return {'resid': resid, 'yld': act, 'turnover': turnover, 'mat': mat}


def pick_hedge(x: str, panels: Dict[str, pd.DataFrame]) -> pd.Series:
    """Per-date hedge id for bond x (NaN = not traded that day)."""
    resid, mat = panels['resid'], panels['mat']
    liq = panels['turnover'].rolling(TURNOVER_WINDOW, min_periods=10).mean()
    cols = resid.columns
    R, M, Lq = resid.to_numpy(), mat.to_numpy(), liq.to_numpy()
    xi = cols.get_loc(x)
    out = np.empty(len(resid), dtype=object)
    out[:] = np.nan
    prev = -1
    for t in range(len(resid)):
        if not np.isfinite(R[t, xi]) or not np.isfinite(M[t, xi]) or M[t, xi] <= 0 or not np.isfinite(Lq[t, xi]):
            prev = -1
            continue
        ok = np.isfinite(R[t]) & np.isfinite(M[t]) & (np.abs(M[t] - M[t, xi]) <= MAT_WINDOW_Y) & (Lq[t] > Lq[t, xi])
        ok[xi] = False
        if not ok.any():
            prev = -1
            continue
        if prev >= 0 and ok[prev]:
            out[t] = cols[prev]
            continue
        idx = np.where(ok)[0]
        top = idx[np.argsort(-Lq[t, idx])[:TOP_N]]
        j = top[np.argmin(np.abs(M[t, top] - M[t, xi]))]
        prev = j
        out[t] = cols[j]
    return pd.Series(out, index=resid.index)


def build_pair(x: str, panels: Dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Columns: L, e, y1, y2, leg_change, pnl_step (yield-% units, long X / short L, b = 1)."""
    L = pick_hedge(x, panels)
    resid, yld = panels['resid'], panels['yld']
    col = {c: i for i, c in enumerate(resid.columns)}
    Rn, Yn = resid.to_numpy(), yld.to_numpy()
    n = len(L)
    rl = np.full(n, np.nan)
    yl = np.full(n, np.nan)
    li = np.array([col.get(v, -1) if isinstance(v, str) else -1 for v in L.to_numpy()])
    m = li >= 0
    rl[m] = Rn[np.where(m)[0], li[m]]
    yl[m] = Yn[np.where(m)[0], li[m]]
    xi = col[x]
    e = pd.Series(Rn[:, xi] - rl, index=L.index)
    y1 = pd.Series(Yn[:, xi], index=L.index)
    y2 = pd.Series(yl, index=L.index)
    chg = (L != L.shift(1)) & L.notna() & L.shift(1).notna()
    # P&L from yesterday's package: same bonds, today's move
    lp = li.copy()
    lp = np.concatenate([[-1], lp[:-1]])
    y2_today_prev_hedge = np.full(n, np.nan)
    mp = lp >= 0
    y2_today_prev_hedge[mp] = Yn[np.where(mp)[0], lp[mp]]
    y2_prev = np.full(n, np.nan)
    y2_prev[mp] = Yn[np.where(mp)[0] - 1, lp[mp]]
    pnl = -(y1 - y1.shift(1)) + (pd.Series(y2_today_prev_hedge, index=L.index) - pd.Series(y2_prev, index=L.index))
    return pd.DataFrame({'L': L, 'e': e, 'y1': y1, 'y2': y2, 'leg_change': chg, 'pnl_step': pnl})
