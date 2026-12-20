# -*- coding: utf-8 -*-
"""Mature-pair relative value (``otr_ofr_rv``) under existing ``TBondCurve`` /
``CBondCurve`` (see docs/dev/tbondcurve-30y-otr-ofr-plan.md).

Restricted to the turnover-ranked OFR ladder for leg1 (OFRk, k=2..depth) —
this module never trades NIB, so it cannot overlap with the BondNewIssue
rotation-ladder event strategy by construction (see the plan's "Overlap
Avoidance and Portfolio Netting"). Reuses the same point-in-time OFR-ladder
history already captured by ``curves.calibration.otr_ofr_universe``
(``{asset_class}-newissue.pkl``). The CURRENTLY ACTIVE (otr_id, ofrk_id)
episode per tenor bucket is exposed as an extra pair-instrument row/column
merged into the existing ``{asset_class}-spds.pkl['BondCurve']`` structure,
so it shows up in the same TBondCurve/CBondCurve dropdown as ordinary
bond-vs-curve instruments (distinguished by ``|`` in the ID:
``<ofrk_id>|<otr_id>``).

**Leg2 is OTR, not OFR1** (2026-09-07 decision). OFR1 remains the reference
leg for AFFINE CURVE CALIBRATION elsewhere (it is the anchor every other rung
is priced against) — that is unrelated and unchanged. But the actual TRADED
leg2 here is OTR: OTR carries a liquidity premium that makes it expensive/hard
to borrow to short, whereas OTR is a strategic beta-book holding, so the
short leg of this RV trade is financed by selling an existing long position
rather than sourcing a fresh borrow. OFR1 is not, in general, held in the
beta book, so pairing OFRk against OFR1 would require borrowing OFR1 to short
it -- exactly the cost this construction avoids by using OTR instead.

The traded object for each pair is the difference of the two legs' affine-curve
residuals against that pair's OTR leg:

    pair(t) = (y_k(t) - curve_k(t)) - (y_otr(t) - curve_otr(t))

Differencing residuals rather than raw yields removes the curve slope between
the two maturities (which moves with the curve and does not mean-revert) and
cancels the affine model's common cross-sectional level bias, since both legs
carry it. The series spans the full overlap of the two legs' residual
histories, so it is not limited to the current episode's length.

Only the CURRENTLY ACTIVE episode per (tenor_bucket, ofrk_id) is surfaced as a
live candidate -- i.e. the episode whose last observed date is the bucket's
most recent date, meaning its OTR leg has not since rolled to a different
bond. A past episode whose OTR has since rolled off is closed and must not
appear as a tradeable pair (see build_otr_ofr_rv_rows).

A prior implementation fell back, for episodes shorter than MIN_EPISODE_ROWS,
to the OFRk bond's own rank history paired against whichever bond was OFR1 on
each date. That series does not depend on the pair's named reference bond, so
every pair sharing a leg-A collapsed onto one identical spread; with ~65% of
episodes below the threshold it was the active path for most rows. It has
been removed.
"""
from __future__ import annotations

import os
from typing import Dict, Optional

import numpy as np
import pandas as pd

from settings.paths import DIR_INPUT, DIR_DATA
from settings.fixed_income import NewIssueConfig, OfrOtrConfig, BondHedgeConfig
from curves.calibration.stat import OU_calibrate
from curves.utils.loader import loadInstrumentDefinition
from curves.utils.file import loadPKL, updatePKL, pkl_lock

from utils.log_window import get_logger
logger = get_logger(__name__)

MIN_EPISODE_ROWS = 20  # matches OU_calibrate's own stationarity-test floor

#: Floor (in %) on the z-score's volatility divisor, i.e. 0.3bp. A residual
#: pair is a much tighter series than a single bond's residual, so an
#: unusually quiet estimation window can drive ewm_vol close to zero and turn
#: an economically trivial move into a double-digit z-score. Floor the divisor
#: rather than dropping the row, so the pair stays visible but cannot dominate
#: the ranking on scale alone.
MIN_ZSCORE_VOL = 0.003


def _load_residual_panel(asset_class: str) -> pd.DataFrame:
    """Per-bond affine-curve residual panel (``ytm_act - ytm_quo``, in %).

    The RV object for an OFR{k}-vs-OTR pair is the difference of the two
    legs' curve residuals, not the difference of their raw yields:

        pair(t) = (y_k - curve_k) - (y_otr - curve_otr)

    Differencing raw yields (the previous behaviour) leaves in the genuine
    curve slope between two different maturities, which moves with the curve
    and does not mean-revert. Differencing residuals removes that slope --
    and also cancels the affine model's cross-sectional level bias, which is
    common to both legs (measured on TBond: a -7bp median residual that
    drifted from -1.9bp in 2023 to -8.7bp in 2026, i.e. far too slow for any
    252-day OU mean to track).
    """
    try:
        px = loadPKL(os.path.join(DIR_INPUT, f'{asset_class}-cvpx.pkl'))
    except Exception as exc:  # pragma: no cover - defensive I/O
        logger.warning("Could not load %s-cvpx.pkl for residual pairs: %s", asset_class, exc)
        return pd.DataFrame()
    act, quo = px.get('ytm_act'), px.get('ytm_quo')
    if not isinstance(act, pd.DataFrame) or not isinstance(quo, pd.DataFrame):
        return pd.DataFrame()
    act = act.apply(pd.to_numeric, errors='coerce')
    quo = quo.apply(pd.to_numeric, errors='coerce').reindex(index=act.index, columns=act.columns)
    return act - quo


def _residual_pair_series(residuals: pd.DataFrame, ofrk_id: str, leg2_id: str) -> pd.Series:
    """``resid(ofrk) - resid(leg2)`` on the dates both legs are observed.

    ``leg2_id`` is the pair's OTR leg (see module docstring for why OTR,
    not OFR1, is the traded reference leg).

    Returns an empty Series when either leg is missing from the panel, so the
    caller can fall back rather than fabricate a one-legged spread.
    """
    if residuals.empty or ofrk_id not in residuals.columns or leg2_id not in residuals.columns:
        return pd.Series(dtype=float)
    return (residuals[ofrk_id] - residuals[leg2_id]).dropna()


def _bond_own_rank_history(df: pd.DataFrame, bond_id: str, depth: int) -> pd.DataFrame:
    """This bond's own (yield, paired-OFR1-id, paired-OFR1-yield) history across
    every date it held any rank OFR2..OFR{depth} -- never OFR1 (a different
    economic role: OFR1 is the reference leg every other rung is priced
    against, not itself an RV leg). A bond that was previously OFR1 before
    rolling down the ladder only contributes its OFR2+ dates.
    """
    rows = []
    for j in range(2, depth + 1):
        id_col, ytm_col = f'ofr{j}_id', f'ytm_ofr{j}'
        if id_col not in df.columns or ytm_col not in df.columns:
            continue
        mask = df[id_col].astype(str) == bond_id
        if not mask.any():
            continue
        sub = df.loc[mask, [ytm_col, 'ofr1_id', 'ytm_ofr1']].rename(
            columns={ytm_col: 'ytm_own'}
        )
        rows.append(sub)
    if not rows:
        return pd.DataFrame(columns=['ytm_own', 'ofr1_id', 'ytm_ofr1'])
    combined = pd.concat(rows, axis=0)
    # A bond can hold at most one rank on a given date; keep first occurrence
    # if the ladder ever double-counts (defensive, shouldn't normally happen).
    combined = combined[~combined.index.duplicated(keep='first')].sort_index()
    return combined


def _episode_rows_to_pair_frames(df: pd.DataFrame, residuals: Optional[pd.DataFrame] = None) -> Dict[str, Dict[str, pd.Series]]:
    """Group a per-bucket universe history into OFRk-vs-OTR pair episodes.

    For each rung k = 2..OFR_LADDER_DEPTH, groups rows by the (otr_id, ofrk_id)
    identity pair (an "episode" persists while both legs' confirmed identity
    stays the same) and exposes ``ofr{k} - otr`` as the mature-RV spread. OTR
    is leg2 rather than OFR1 -- see module docstring for the liquidity-premium
    / beta-book-financing rationale.

    Only the episode that is CURRENTLY ACTIVE for a given (bucket, ofrk_id) --
    i.e. whose last row is the bucket's most recent date -- is returned. A
    closed episode (OTR has since rolled to a different bond) is excluded so
    it cannot leak into the live candidate set as if it were still tradeable.

    The traded object is the difference of the two legs' affine-curve
    residuals against THIS pair's own OTR (see _residual_pair_series), which
    removes the curve slope between the two maturities and cancels the model's
    common level bias. ``CalibrationSpread`` is that residual pair whenever the
    two legs overlap for at least MIN_EPISODE_ROWS observations, else the
    episode's raw-yield spread.
    """
    out: Dict[str, Dict[str, pd.Series]] = {}
    if df is None or df.empty or 'otr_id' not in df.columns:
        return out
    if residuals is None:
        residuals = pd.DataFrame()
    depth = NewIssueConfig.OFR_LADDER_DEPTH
    latest_date = df.index.max()
    for k in range(2, depth + 1):
        id_col, ytm_col = f'ofr{k}_id', f'ytm_ofr{k}'
        if id_col not in df.columns or ytm_col not in df.columns or 'ytm_otr' not in df.columns:
            continue
        pair_key = df['otr_id'].astype(str) + '|' + df[id_col].astype(str)
        for _pair, group in df.groupby(pair_key):
            g = group.sort_index()
            # Skip a closed episode: its OTR/ofrk identity pairing has since
            # rolled to something else, so it is no longer live/tradeable.
            if g.index.max() != latest_date:
                continue
            otr = pd.to_numeric(g['ytm_otr'], errors='coerce')
            ofrk = pd.to_numeric(g[ytm_col], errors='coerce')
            spread = (ofrk - otr).dropna()
            if spread.empty:
                continue
            otr_id = str(g['otr_id'].iloc[-1])
            ofrk_id = str(g[id_col].iloc[-1])
            if pd.isna(otr_id) or otr_id in ('nan', '') or pd.isna(ofrk_id) or ofrk_id in ('nan', ''):
                continue
            # A mature RV pair must contain two distinct instruments.  A
            # repeated identifier creates a synthetic self-spread with zero
            # economic leg difference and must never enter the candidate set.
            if ofrk_id == otr_id:
                continue

            # Residual pair against THIS pair's named OTR, extended over the
            # full overlapping history of the two legs. This replaces the old
            # `_bond_own_rank_history` fallback, which paired the OFRk bond
            # against *whichever* bond happened to hold the reference role on
            # each date: that made the resulting series independent of the
            # pair's own reference leg, so every pair sharing a leg-A
            # collapsed to one identical spread (observed: 33 leg-A bonds
            # spanning 160 pair rows, 0 of which varied across their different
            # reference partners). Because ~65% of episodes are shorter than
            # MIN_EPISODE_ROWS, that fallback was the active path for most rows.
            resid_pair = _residual_pair_series(residuals, ofrk_id, otr_id)

            # Calibrate on the residual pair whenever it is long enough; fall
            # back to the episode's own raw-yield spread only when the residual
            # panel cannot cover this pair (missing leg or too little overlap),
            # never to a series built against a different reference bond.
            # `mean`/`vol` must describe the SAME series the live `spread` is
            # measured against, so the display and calibration series always
            # fall back together -- mixing a residual level against a
            # raw-yield mean would silently corrupt the z-score.
            use_residual = len(resid_pair) >= MIN_EPISODE_ROWS
            calibration_spread = resid_pair if use_residual else spread

            display_close = ofrk.reindex(spread.index)
            display_curve = otr.reindex(spread.index)
            display_spread = resid_pair if use_residual else spread

            pair_id = f'{ofrk_id}|{otr_id}'
            out[pair_id] = {
                'leg2_id': otr_id, 'ofrk_id': ofrk_id,
                'CloseYield': display_close,
                'CurveYield': display_curve,
                'Spread': display_spread,
                'CalibrationSpread': calibration_spread,
            }
    return out


# (asset_class, tenor_bucket) combos EXCLUDED from the TBondCurve/CBondCurve
# mature-RV pair rows this module builds. (TBond, 30Y) moved to the
# New-Issue OTR/OFR Event tab as its own OFR{k}OFR1-CGB30Y stage family
# (curves/refreshers/newissue_spreads.py's _STAGES / _STAGE_SCOPE,
# web/tabs/alpha/data/loaders.py's OFR{k}OFR1 label support) per the
# 2026-09-06 decision -- the OFR ladder gets its own home there rather than
# living alongside ordinary bond-vs-curve spreads under TBondCurve.
_EXCLUDED_BUCKETS: set = set()  # legacy name; Track A covers every active bucket (incl. TBond 30Y)

import re as _re
_ROLE_ID_RE = _re.compile(r'^OFR\d+OTR-')
HEDGE_SUFFIX = BondHedgeConfig.SUFFIX
_HEDGE_ID_RE = _re.compile(r'^\d+\.[A-Z]+-HDG$')   # Track B: <bond>-HDG (bond vs its liquid hedge)
_LEGACY_HEDGE_ID_RE = _re.compile(r'^\d+\.[A-Z]+-L$')   # pre-2026-12-19 name, only so a refresh drops old rows


def is_rv_instrument_id(x) -> bool:
    """True for ids this module owns: legacy ``a|b`` pairs and ``OFR{k}OTR-{bucket}``."""
    t = str(x)
    return '|' in t or bool(_ROLE_ID_RE.match(t)) or bool(_HEDGE_ID_RE.match(t)) or bool(_LEGACY_HEDGE_ID_RE.match(t))


def pair_gate_reason(asset_class: str, instrument_id: str, stationary, halflife) -> str:
    """'' when a pair instrument may be a candidate, else why not (see OfrOtrConfig.GATE_*)."""
    iid = str(instrument_id)
    m = _re.match(r'^OFR\d+OTR-(.+)$', iid)
    if m and (asset_class, m.group(1)) in OfrOtrConfig.GATE_NO_GO:
        return f"{asset_class} {m.group(1)} OFRkOTR: no-go bucket (net-negative in sample)"
    if m:
        # Track A is gated by bucket only: the validated go buckets include CBond 10Y, whose series fail the
        # ADF / half-life test (35d, p>0.05) yet earned the most (Phase 5), so the statistical gate would remove
        # the best names.  Track B keeps the ADF + half-life gate below.
        return ""
    if str(stationary).strip().upper() != 'YES':
        return "not stationary (full-history ADF p > 0.05)"
    hl = pd.to_numeric(halflife, errors='coerce')
    if not np.isfinite(hl) or hl > OfrOtrConfig.GATE_MAX_HALFLIFE:
        return f"half-life {hl:.0f}d > {OfrOtrConfig.GATE_MAX_HALFLIFE:.0f}d" if np.isfinite(hl) else "half-life unavailable"
    return ""


def _load_close_panel(asset_class: str) -> pd.DataFrame:
    """Per-bond close-yield panel (%), ``{asset_class}-px.pkl['Close']`` under DIR_DATA."""
    from curves.utils.loader import _read_pickle_compat
    px = _read_pickle_compat(os.path.join(str(DIR_DATA), f'{asset_class}-px.pkl'), f'{asset_class}-px.pkl')
    return px['Close'].apply(pd.to_numeric, errors='coerce')


def _role_lookup(close: pd.DataFrame, ids: pd.Series) -> pd.Series:
    """close[ids[t], t] for every date (NaN when the id is missing)."""
    ids = ids.reindex(close.index)
    cols = {c: i for i, c in enumerate(close.columns)}
    arr = close.to_numpy(dtype=float)
    out = np.full(len(close), np.nan)
    for r, bid in enumerate(ids.to_numpy()):
        j = cols.get(bid)
        if j is not None:
            out[r] = arr[r, j]
    return pd.Series(out, index=close.index)


def build_role_series(ladder: pd.DataFrame, yld: pd.DataFrame, k: int,
                      resid: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Role series for OFR{k}-vs-OTR from the issue-order ladder.

    Signal e (2026-12-19 Phase 5: the regression did not beat the raw spread, so it is dropped):
      * ``resid`` given -> curve-adjusted spread e = r1 - r2 (affine-curve residuals of the two legs).
      * ``resid`` None  -> raw yield spread e = y1 - y2.
    Hedge ratio 1 (yield-neutral, which is DV01-neutral after the long-leg duration scaling).

    Columns: y1, y2 (yields, %), id1, id2, leg_change (bool), fit (= y1 - e, so close - curve = e),
    e, pnl_step (one-day P&L of the package held from the previous close, long OFRk / short OTR, in
    yield-% units: positive when the long leg's yield falls relative to the hedge), dy1, dy2.
    """
    lad = ladder[~ladder.index.duplicated(keep='last')].sort_index()
    lad = lad.reindex(lad.index.intersection(yld.index))
    id1, id2 = lad[f'ofr{k}_id'], lad['otr_id']
    y1 = _role_lookup(yld, id1)
    y2 = _role_lookup(yld, id2)
    ok = id1.notna() & id2.notna()
    y1, y2 = y1.where(ok), y2.where(ok)
    if resid is not None:
        e = (_role_lookup(resid, id1) - _role_lookup(resid, id2)).where(ok)
    else:
        e = y1 - y2
    fit = y1 - e
    # A role change = both legs known on both days and at least one id differs (a NaN rung is a data gap,
    # not a change).
    both = id1.notna() & id2.notna() & id1.shift(1).notna() & id2.shift(1).notna()
    chg = both & ((id1 != id1.shift(1)) | (id2 != id2.shift(1)))
    # package P&L from the previous close: same bonds as yesterday, today's move
    dy1 = _role_lookup(yld, id1.shift(1)) - y1.shift(1)
    dy2 = _role_lookup(yld, id2.shift(1)) - y2.shift(1)
    return pd.DataFrame({'y1': y1, 'y2': y2, 'id1': id1, 'id2': id2, 'leg_change': chg,
                         'fit': fit, 'e': e, 'pnl_step': -dy1 + dy2, 'dy1': dy1, 'dy2': dy2})


def _role_series_for(asset_class: str, df: pd.DataFrame, k: int, bucket: str) -> pd.DataFrame:
    panels = _cached_panels(asset_class)
    use_curve = OfrOtrConfig.SIGNAL_BY_BUCKET.get(bucket, 'raw') == 'curve'
    return build_role_series(df, panels['yld'], k, panels['resid'] if use_curve else None)


_ROWS_CACHE: dict = {}


def build_otr_ofr_rv_rows(asset_class: str) -> Dict[str, Dict[str, pd.Series]]:
    """All pair rows for one asset class (Track A + Track B), cached on the input files' mtimes.

    This is a daily strategy built from closes: the intraday refresh calls it several times a day, and
    the inputs (cvpx close panel, px database, newissue ladder) only change once a day, so a repeat call
    with unchanged files returns the cached rows instead of rebuilding ~100 series.
    """
    files = (os.path.join(DIR_INPUT, f'{asset_class}-cvpx.pkl'), os.path.join(str(DIR_DATA), f'{asset_class}-px.pkl'),
             os.path.join(DIR_INPUT, f'{asset_class}-newissue.pkl'))
    key = (asset_class,) + tuple(os.path.getmtime(f) if os.path.exists(f) else 0 for f in files)
    if key not in _ROWS_CACHE:
        _ROWS_CACHE.pop(next((k for k in _ROWS_CACHE if k[0] == asset_class), None), None)
        _ROWS_CACHE[key] = _build_otr_ofr_rv_rows(asset_class)
    return _ROWS_CACHE[key]


def _last_change(flag: pd.Series):
    """Date of the most recent hedge/role change (NaT if none in the history)."""
    hit = flag[flag.fillna(False).astype(bool)]
    return hit.index[-1] if len(hit) else pd.NaT


def _family(instrument_id) -> str:
    """'A' = role-based OFR{k}OTR-*, 'B' = bond vs its hedge, '' otherwise."""
    t = str(instrument_id)
    return 'A' if _ROLE_ID_RE.match(t) else ('B' if _HEDGE_ID_RE.match(t) else '')


def _build_otr_ofr_rv_rows(asset_class: str) -> Dict[str, Dict[str, pd.Series]]:
    """Track A rows: one ``OFR{k}OTR-{bucket}`` instrument per (rank, active bucket)."""
    data = loadPKL(os.path.join(DIR_INPUT, f'{asset_class}-newissue.pkl'))
    try:
        _cached_panels(asset_class)
    except Exception as exc:
        logger.warning("Track A: panels unavailable for %s: %s", asset_class, exc)
        return {}
    merged: Dict[str, Dict[str, pd.Series]] = {}
    for bucket in NewIssueConfig.active_tenor_buckets(asset_class):
        df = data.get(bucket)
        if not isinstance(df, pd.DataFrame) or df.empty or 'otr_id' not in df.columns:
            continue
        for k in OfrOtrConfig.RANKS:
            if f'ofr{k}_id' not in df.columns:
                continue
            rs = _role_series_for(asset_class, df, k, bucket)
            e = rs['e'].dropna()
            if len(e) < MIN_EPISODE_ROWS:
                continue
            iid = OfrOtrConfig.ID_FMT.format(k=k, bucket=bucket)
            merged[iid] = {
                'Spread': e, 'CalibrationSpread': e,
                'CloseYield': rs['y1'].reindex(e.index), 'CurveYield': rs['fit'].reindex(e.index),
                'leg2_id': str(rs['id2'].dropna().iloc[-1]), 'ofrk_id': iid,
                'leg1_id': str(rs['id1'].dropna().iloc[-1]),
                'last_change': _last_change(rs['leg_change']),
                'pickup_bp': _latest_pickup_bp(rs['y1'], rs['y2']),
            }
    merged.update(_build_hedge_rows(asset_class, data))
    return merged


_PANEL_CACHE: dict = {}


def _cached_panels(asset_class: str):
    from curves.refreshers.bond_hedge_pairs import load_panels
    key = (asset_class,) + tuple(
        os.path.getmtime(f) if os.path.exists(f) else 0
        for f in (os.path.join(DIR_INPUT, f'{asset_class}-cvpx.pkl'), os.path.join(str(DIR_DATA), f'{asset_class}-px.pkl')))
    if key not in _PANEL_CACHE:
        _PANEL_CACHE.clear()
        _PANEL_CACHE[key] = load_panels(asset_class)
    return _PANEL_CACHE[key]


def _role_ids(data: dict) -> set:
    """Latest NIB/OTR/OFR1/OFR2 per bucket -- kept out of Track B as X (dedupe with Track A)."""
    out = set()
    for df in data.values():
        if isinstance(df, pd.DataFrame) and not df.empty and 'otr_id' in df.columns:
            dd = df.dropna(subset=['otr_id'])
            if not dd.empty:
                r = dd.iloc[-1]
                out |= {r.get(c) for c in ('nib_id', 'otr_id', 'ofr1_id', 'ofr2_id')}
    return {x for x in out if isinstance(x, str)}


def hedge_universe(asset_class: str, panels, data: dict) -> list:
    """Track B X universe: live bonds 2-10.5y with a residual on the last date, not an OTR/OFR1/OFR2/NIB role."""
    df_def = loadInstrumentDefinition(asset_class)['Def']
    last = panels['resid'].iloc[-1]
    mat = panels['mat'].iloc[-1]
    roles = _role_ids(data)
    return [b for b in panels['resid'].columns
            if b not in roles and pd.notna(last.get(b)) and BondHedgeConfig.X_MIN_TTM <= float(mat.get(b, np.nan)) <= BondHedgeConfig.X_MAX_TTM
            and b in df_def.index]


def _build_hedge_rows(asset_class: str, data: dict) -> Dict[str, Dict[str, pd.Series]]:
    from curves.refreshers.bond_hedge_pairs import build_pair
    try:
        panels = _cached_panels(asset_class)
    except Exception as exc:
        logger.warning("Track B: panels unavailable for %s: %s", asset_class, exc)
        return {}
    out: Dict[str, Dict[str, pd.Series]] = {}
    for x in hedge_universe(asset_class, panels, data):
        d = build_pair(x, panels)
        e = d['e'].dropna()
        if len(e) < BondHedgeConfig.MIN_HISTORY_DAYS or not isinstance(d['L'].dropna().iloc[-1:].squeeze(), str):
            continue
        iid = f'{x}{HEDGE_SUFFIX}'
        out[iid] = {'Spread': e, 'CalibrationSpread': e,
                    'CloseYield': d['y1'].reindex(e.index), 'CurveYield': (d['y1'] - d['e']).reindex(e.index),
                    'leg1_id': x, 'leg2_id': str(d['L'].dropna().iloc[-1]), 'ofrk_id': iid,
                    'last_change': _last_change(d['leg_change']),
                    'pickup_bp': _latest_pickup_bp(d['y1'], d['y2'])}
    return out


def _pickup_ts(y_long: pd.Series, y_hedge: pd.Series) -> pd.Series:
    """Daily 3-month carry (%, the engine's convention) of long-leg / short-hedge: the yield pickup
    y_long - y_hedge x 90/360, accrued while the position is open.  The hedge is sized DV01-flat, so the
    pickup per unit notional of the long leg is about y_long - y_hedge.  Borrow cost is not included
    (portfolio level, plan decision 9)."""
    return ((y_long - y_hedge) * (90.0 / 360.0)).dropna()


def _latest_pickup_bp(y_long: pd.Series, y_hedge: pd.Series) -> float:
    """Latest 3-month package carry in bp of the long leg's notional (same quantity the pair backtest accrues)."""
    p = _pickup_ts(y_long, y_hedge)
    return float(p.iloc[-1]) * 100.0 if len(p) else float('nan')


def role_instrument_legs(asset_class: str, instrument_id: str):
    """(leg1, leg2) = (OFRk id, OTR id) on the latest ladder row, or ('', '')."""
    if _HEDGE_ID_RE.match(str(instrument_id)):
        try:
            si = loadPKL(os.path.join(DIR_INPUT, f'{asset_class}-spds.pkl'))['BondCurve']['StatInfo']
            r = si.loc[str(instrument_id)]
            return (str(r['leg1_id']), str(r['leg2_id']))
        except Exception:
            return ('', '')
    m = _ROLE_ID_RE.match(str(instrument_id))
    mm = _re.match(r'^OFR(\d+)OTR-(.+)$', str(instrument_id))
    if not m or not mm:
        return ('', '')
    try:
        df = loadPKL(os.path.join(DIR_INPUT, f'{asset_class}-newissue.pkl')).get(mm.group(2))
        row = df.dropna(subset=['otr_id', f'ofr{mm.group(1)}_id']).iloc[-1]
        return (str(row[f'ofr{mm.group(1)}_id']), str(row['otr_id']))
    except Exception:
        return ('', '')


def _leg_duration(asset_class: str, bond_id: str) -> float:
    """Modified duration of the long leg. A yield-neutral (b=1) package hedged DV01-flat has
    price P&L = D_long x yield P&L, so this is the engine's ``duration_mult``."""
    try:
        d = loadInstrumentDefinition(asset_class)['Def'].loc[bond_id, '修正久期']
        return float(d) if pd.notna(d) and float(d) > 0 else 1.0
    except Exception:
        return 1.0


def ofrotr_backtest_inputs(asset_class: str, instrument_id: str) -> Optional[Dict[str, pd.Series]]:
    """Inputs for ``run_monthly_style_backtest`` for one ``OFR{k}OTR-{bucket}`` id.

    ``spread_ts = -e`` (long OFRk / short OTR when e is high -> engine long),
    ``pnl_ts`` = cumulative package P&L on the same bonds as the previous
    close, ``force_close`` = role-change dates.
    """
    if _HEDGE_ID_RE.match(str(instrument_id)):
        from curves.refreshers.bond_hedge_pairs import build_pair
        d = build_pair(str(instrument_id)[:-len(HEDGE_SUFFIX)], _cached_panels(asset_class))
        e = d['e'].dropna()
        return {'spread_ts': -e, 'pnl_ts': d['pnl_step'].reindex(e.index).fillna(0.0).cumsum(),
                'force_close': d['leg_change'].reindex(e.index).fillna(False), 'roles': d,
                'carry_roll_ts': _pickup_ts(d['y1'], d['y2']).reindex(e.index),
                'duration': _leg_duration(asset_class, str(instrument_id)[:-len(HEDGE_SUFFIX)])}
    m = _re.match(r'^OFR(\d+)OTR-(.+)$', str(instrument_id))
    if not m:
        return None
    k, bucket = int(m.group(1)), m.group(2)
    data = loadPKL(os.path.join(DIR_INPUT, f'{asset_class}-newissue.pkl'))
    df = data.get(bucket)
    if not isinstance(df, pd.DataFrame) or df.empty:
        return None
    rs = _role_series_for(asset_class, df, k, bucket)
    e = rs['e'].dropna()
    return {
        'spread_ts': -e,
        'pnl_ts': rs['pnl_step'].fillna(0.0).cumsum(),
        'force_close': rs['leg_change'],
        'roles': rs,
        'carry_roll_ts': _pickup_ts(rs['y1'], rs['y2']).reindex(e.index),
        'duration': _leg_duration(asset_class, str(rs['id1'].dropna().iloc[-1])),
    }


def refresh_otr_ofr_rv_spreads(asset_class: str, update: bool = True) -> Dict[str, pd.DataFrame]:
    """Merge mature OFR-ladder pair rows into ``{asset_class}-spds.pkl['BondCurve']``.

    Any previously-merged pair rows (index containing ``|``) are dropped and
    rebuilt fresh each call so stale/closed episodes do not linger.
    """
    pairs = build_otr_ofr_rv_rows(asset_class)

    spds_file = os.path.join(DIR_INPUT, f'{asset_class}-spds.pkl')
    with pkl_lock(spds_file):
        spds = loadPKL(spds_file)
        bond_curve = spds.get('BondCurve') if isinstance(spds, dict) else None
        if not isinstance(bond_curve, dict):
            logger.warning("%s missing BondCurve; skipping otr_ofr_rv merge for %s.", spds_file, asset_class)
            return {}

        stat_info = bond_curve.get('StatInfo')
        close_yield = bond_curve.get('CloseYield')
        curve_yield = bond_curve.get('CurveYield')
        spread = bond_curve.get('Spread')
        if not isinstance(stat_info, pd.DataFrame):
            stat_info = pd.DataFrame()
        if not isinstance(close_yield, pd.DataFrame):
            close_yield = pd.DataFrame()
        if not isinstance(curve_yield, pd.DataFrame):
            curve_yield = pd.DataFrame()
        if not isinstance(spread, pd.DataFrame):
            spread = pd.DataFrame()

        # Drop stale pair rows/columns from a previous merge before rebuilding.
        stat_info = stat_info.loc[[i for i in stat_info.index if not is_rv_instrument_id(i)]] if not stat_info.empty else stat_info
        close_yield = close_yield.loc[:, [c for c in close_yield.columns if not is_rv_instrument_id(c)]] if not close_yield.empty else close_yield
        curve_yield = curve_yield.loc[:, [c for c in curve_yield.columns if not is_rv_instrument_id(c)]] if not curve_yield.empty else curve_yield
        spread = spread.loc[:, [c for c in spread.columns if not is_rv_instrument_id(c)]] if not spread.empty else spread

        if not pairs:
            bond_curve['StatInfo'] = stat_info
            bond_curve['CloseYield'] = close_yield
            bond_curve['CurveYield'] = curve_yield
            bond_curve['Spread'] = spread
            spds['BondCurve'] = bond_curve
            if update:
                updatePKL(spds, spds_file, rewrite=True)
            return bond_curve

        env = loadInstrumentDefinition(asset_class)
        df_def = env['Def']

        new_close_cols, new_curve_cols, new_spread_cols = {}, {}, {}
        new_stat_rows = {}
        for pair_id, series in pairs.items():
            new_close_cols[pair_id] = series['CloseYield']
            new_curve_cols[pair_id] = series['CurveYield']
            new_spread_cols[pair_id] = series['Spread']

            calibration_spread = series.get('CalibrationSpread', series['Spread'])
            stat = OU_calibrate(pd.DataFrame({pair_id: calibration_spread}))
            row = stat.loc[pair_id].to_dict() if pair_id in stat.index else {}
            leg2_id = series['leg2_id']
            ttm = np.nan
            # Sizing duration follows the LONG leg (X / OFRk): the package is DV01-sized off it.
            _ttm_leg = series.get('leg1_id', series['ofrk_id'])
            if _ttm_leg not in df_def.index:
                _ttm_leg = leg2_id
            if _ttm_leg in df_def.index:
                ttm = pd.to_numeric(df_def.loc[_ttm_leg].get('剩余期限'), errors='coerce')
            row['ttm'] = float(ttm) if pd.notna(ttm) else np.nan
            # Display label omits the fixed OTR reference leg (implied for every
            # row in this ladder); pair_id itself (ofrk_id|otr_id) remains the
            # real lookup key everywhere else (StatInfo index, click handler
            # customdata, backtest/portfolio instrument IDs).
            row['label'] = series['ofrk_id']
            row['leg1_id'] = series.get('leg1_id', series['ofrk_id'])
            row['leg2_id'] = leg2_id
            row['family'] = _family(pair_id)
            row['last_leg_change'] = series.get('last_change', pd.NaT)
            row['pickup_3m_bp'] = series.get('pickup_bp', np.nan)
            row['vol_ratio'] = np.nan
            row['close'] = float(series['CurveYield'].iloc[-1] + row.get('mean', np.nan)) if pd.notna(row.get('mean', np.nan)) else np.nan
            new_stat_rows[pair_id] = row

        stat_info = pd.concat([stat_info, pd.DataFrame(new_stat_rows).T]) if not stat_info.empty else pd.DataFrame(new_stat_rows).T
        stat_info.index.name = 'ID'
        close_yield = close_yield.combine_first(pd.DataFrame(new_close_cols)) if not close_yield.empty else pd.DataFrame(new_close_cols)
        curve_yield = curve_yield.combine_first(pd.DataFrame(new_curve_cols)) if not curve_yield.empty else pd.DataFrame(new_curve_cols)
        spread = spread.combine_first(pd.DataFrame(new_spread_cols)) if not spread.empty else pd.DataFrame(new_spread_cols)
        if not spread.index.is_unique:
            spread = spread[~spread.index.duplicated(keep='last')]

        bond_curve['StatInfo'] = stat_info
        bond_curve['CloseYield'] = close_yield
        bond_curve['CurveYield'] = curve_yield
        bond_curve['Spread'] = spread
        spds['BondCurve'] = bond_curve

        if update:
            updatePKL(spds, spds_file, rewrite=True)

        return bond_curve


def refresh_otr_ofr_rv_realtime(asset_class: str, update: bool = True) -> pd.DataFrame:
    """Merge mature OFR-ladder pair rows into ``{asset_class}-spdsrt.pkl['BondCurve']``.

    This is the file the legacy "Spread Analysis" bar chart
    (web/core/scripts.py::refresh) reads directly, so pairs must be merged
    here too (in addition to ``{asset_class}-spds.pkl``) to appear there.
    """
    pairs = build_otr_ofr_rv_rows(asset_class)

    rt_file = os.path.join(DIR_INPUT, f'{asset_class}-spdsrt.pkl')
    with pkl_lock(rt_file):
        rt = loadPKL(rt_file)
        df_bc = rt.get('BondCurve') if isinstance(rt, dict) else None
        if not isinstance(df_bc, pd.DataFrame):
            logger.warning("%s missing BondCurve; skipping otr_ofr_rv realtime merge for %s.", rt_file, asset_class)
            return pd.DataFrame()

        df_bc = df_bc.loc[[i for i in df_bc.index if not is_rv_instrument_id(i)]] if not df_bc.empty else df_bc
        if not pairs:
            rt['BondCurve'] = df_bc
            if update:
                updatePKL(rt, rt_file, rewrite=True)
            return df_bc

        env = loadInstrumentDefinition(asset_class)
        df_def = env['Def']

        rows = {}
        for pair_id, series in pairs.items():
            sp = series['Spread']
            calibration_spread = series.get('CalibrationSpread', sp)
            stat = OU_calibrate(pd.DataFrame({pair_id: calibration_spread}))
            row = stat.loc[pair_id].to_dict() if pair_id in stat.index else {}
            leg2_id = series['leg2_id']
            _ttm_leg = series.get('leg1_id', series['ofrk_id'])
            if _ttm_leg not in df_def.index:
                _ttm_leg = leg2_id
            ttm = pd.to_numeric(df_def.loc[_ttm_leg].get('剩余期限'), errors='coerce') if _ttm_leg in df_def.index else np.nan
            row['ttm'] = float(ttm) if pd.notna(ttm) else np.nan
            # Display label omits the fixed OTR reference leg (implied for every
            # row in this ladder); pair_id itself (ofrk_id|otr_id) remains the
            # real lookup key everywhere else (StatInfo index, click handler
            # customdata, backtest/portfolio instrument IDs).
            row['label'] = series['ofrk_id']
            row['leg1_id'] = series.get('leg1_id', series['ofrk_id'])
            row['leg2_id'] = leg2_id
            row['family'] = _family(pair_id)
            row['last_leg_change'] = series.get('last_change', pd.NaT)
            row['pickup_3m_bp'] = series.get('pickup_bp', np.nan)
            row['CloseYield'] = float(series['CloseYield'].iloc[-1])
            row['CurveYield'] = float(series['CurveYield'].iloc[-1])
            row['spread'] = float(sp.iloc[-1])
            mean_v = row.get('mean', np.nan)
            # Prefer ewm_vol (EWMA(60), matches the backtest engines' entry-signal
            # scale) over the static full-sample 'vol'; see alpha_snapshot.py's
            # BondCurve block for the full rationale.
            vol_v = row.get('ewm_vol', np.nan)
            if not pd.notna(vol_v):
                vol_v = row.get('vol', np.nan)
            if pd.notna(vol_v):
                vol_v = max(float(vol_v), MIN_ZSCORE_VOL)
            row['Zscore'] = float((row['spread'] - mean_v) / vol_v) if pd.notna(mean_v) and pd.notna(vol_v) and vol_v else np.nan
            rows[pair_id] = row

        new_rows = pd.DataFrame(rows).T
        df_bc = pd.concat([df_bc, new_rows]) if not df_bc.empty else new_rows
        df_bc = df_bc[~df_bc.index.duplicated(keep='last')] if not df_bc.index.is_unique else df_bc
        df_bc.index.name = 'ID'
        rt['BondCurve'] = df_bc

        if update:
            updatePKL(rt, rt_file, rewrite=True)

        return df_bc


def main():
    for asset_class in ('TBond', 'CBond'):
        try:
            n = len(build_otr_ofr_rv_rows(asset_class))
            refresh_otr_ofr_rv_spreads(asset_class, update=True)
            refresh_otr_ofr_rv_realtime(asset_class, update=True)
            logger.info("otr_ofr_rv merged for %s: %d mature pair(s).", asset_class, n)
        except Exception as e:
            logger.error("Error refreshing otr_ofr_rv for %s: %s", asset_class, e)
            raise


if __name__ == '__main__':
    main()
