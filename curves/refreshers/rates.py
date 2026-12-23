"""
Created on Wed Jul  5 13:59:25 2023

Refactor: OOP structure with performance improvements for curve reference refreshing
@author: 马云飞
"""

import argparse
import os
import sys
import pickle
import pathlib
import numpy as np
import pandas as pd
import sympy as sp
from datetime import datetime, date
from multiprocessing import Pool
from typing import Dict, Any, Tuple, List, Optional, cast
import logging

# local libraries
PATH = pathlib.Path(__file__).parent.parent.parent
sys.path.insert(0, str(PATH))

from curves.utils.loader import loadInstrumentDefinition, loadStatData, loadRefData
from curves.utils.retrieve import retrieveEnvRT
from settings.paths import DIR_INPUT
from settings.general import GeneralConfig, DateConfig
from settings.fixed_income import BondConfig
from curves.calibration.stat import statAdjust
import curves.affine.affine as af
from curves.utils.plot import plotCurve
from curves.calibration.selector import RefBondSelector, compute_spot_term_panels, _as_scalar_bond_id
from utils.pickle_compat import read_pickle_compat

# logging using centralized setup
from utils.log_window import get_logger
logger = get_logger(__name__)

# --- Worker globals for multiprocessing (reduces pickling overhead on Windows) ---
_WORKER_ENV_DEF: Optional[pd.DataFrame] = None
_WORKER_CURVE: Any = None


def _init_worker(env_def, curve):
    global _WORKER_ENV_DEF, _WORKER_CURVE
    _WORKER_ENV_DEF = env_def
    _WORKER_CURVE = curve


def _price_bucket(bucket):
    if _WORKER_ENV_DEF is None or _WORKER_CURVE is None:
        raise RuntimeError("Pricing worker is not initialized")
    return _WORKER_CURVE.affinePricing(_WORKER_ENV_DEF, bucket)


class BondCurveRefresher:
    """Refresh curve prices in an object-oriented, performant way."""

    def __init__(self, bond_type: str, max_workers: Optional[int] = None, min_maturity: float = BondConfig.PRICING_MIN_TTM, max_maturity: float = BondConfig.PRICING_MAX_TTM):
        self.bond_type = bond_type
        self.max_workers = max_workers if max_workers is not None else GeneralConfig.N_CORE
        self.min_maturity = min_maturity
        self.max_maturity = max_maturity
        self.curve: Any = None
        self.env: Optional[Dict[str, Any]] = None
        self.stat: Optional[Dict[str, Any]] = None
        self.ref: Optional[Dict[str, Any]] = None
        self.bond_ref_df: Optional[pd.DataFrame] = None
        self.env_quo: Optional[pd.Index] = None

    # ---- IO / Loading ----
    def load_curve_and_env(self) -> Tuple[Any, Dict[str, Any]]:
        curve_file_path = os.path.join(DIR_INPUT, f'{self.bond_type}-cvrt.obj')
        try:
            
            curve = read_pickle_compat(curve_file_path)
            env = loadInstrumentDefinition(self.bond_type)
            self.curve = curve
            self.env = env
            return curve, env
        except FileNotFoundError:
            logger.error(f"Curve file not found: {curve_file_path}")
            raise
        except Exception as e:
            logger.error(f"Error loading curve/env: {e}")
            raise

    def refresh_market_data(self, calc_date: date) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
        try:
            if self.env is None:
                raise ValueError("Environment must be loaded before refresh")
            env = cast(Dict[str, Any], retrieveEnvRT(self.env, self.bond_type))
            stat = cast(Dict[str, Any], loadStatData(self.bond_type))
            ref = cast(Dict[str, Any], loadRefData(self.bond_type))
            ref = self._refresh_missing_reference_bonds(env, ref, calc_date)
            # Use compute_spot_term_panels for single date computation
            price_range = [calc_date, calc_date]
            self.bond_ref_df = cast(
                pd.DataFrame,
                compute_spot_term_panels(env, price_range, ref['RefBond'], self.bond_type, 'inst', update=False),
            )
            self.env, self.stat, self.ref = env, stat, ref
            return env, stat, ref
        except Exception as e:
            logger.error(f"Error refreshing market data: {e}")
            raise

    def _refresh_missing_reference_bonds(self, env: Dict[str, Any], ref: Dict[str, Any], calc_date: date) -> Dict[str, Any]:
        """Refresh today's `RefBond` row if it points to bonds absent from the live universe."""
        ref_bond = ref.get('RefBond')
        if not isinstance(ref_bond, pd.DataFrame) or ref_bond.empty:
            selector = RefBondSelector()
            updated_ref_bond = selector.select_reference_bonds(
                env, [calc_date, calc_date], self.bond_type, daily=True, update=True
            )
            ref['RefBond'] = updated_ref_bond
            return ref

        if calc_date in ref_bond.index:
            ref_today = ref_bond.loc[calc_date]
        else:
            ref_today = ref_bond.iloc[-1]

        # Normalize potential one-element Series/Index entries to scalars
        ref_ids = [_as_scalar_bond_id(bond_id) for bond_id in ref_today.values if pd.notna(bond_id)]
        missing_ids = [bond_id for bond_id in ref_ids if bond_id not in env['Def'].index]
        if not missing_ids:
            return ref

        logger.warning(
            "Refreshing today's RefBond selection because these saved reference bonds are absent from live Def: %s",
            ", ".join(map(str, missing_ids)),
        )
        selector = RefBondSelector()
        updated_ref_bond = selector.select_reference_bonds(
            env, [calc_date, calc_date], self.bond_type, daily=True, update=True
        )
        ref['RefBond'] = updated_ref_bond
        return ref

    def compute_quoted_bonds(self) -> pd.Index:
        if self.env is None or self.curve is None:
            raise ValueError("Curve and environment must be loaded before computing quoted bonds")
        # ensure 剩余期限 exists or derive it
        if '剩余期限' not in self.env['Def'].columns:
            if '到期日期' in self.env['Def'].columns:
                # Convert curve.day to a pandas Timestamp so arithmetic with
                # `到期日期` (which is typically a DatetimeIndex/Series) is
                # performed between compatible types and does not raise.
                curve_day_ts = pd.Timestamp(self.curve.day)
                mat = self.env['Def']['到期日期'] - curve_day_ts
                # `mat` may be a Series of Timedelta-like objects; convert to
                # days in a robust way.
                try:
                    days = mat.dt.days if hasattr(mat, 'dt') else [int(d.days) for d in mat]
                except Exception:
                    days = [int(getattr(d, 'days', d // pd.Timedelta(days=1))) for d in mat]
                self.env['Def']['剩余期限'] = [float(d) / 365.0 for d in days]
        filt = (self.env['Def']['剩余期限'] > self.min_maturity) & (self.env['Def']['剩余期限'] < self.max_maturity)
        bonds = self.env['Def'][filt].index

        reference_bonds = pd.Index([], dtype=object)
        if hasattr(self.curve, 'reference') and isinstance(self.curve.reference, pd.Series):
            normalized_refs = [
                _as_scalar_bond_id(bond_id)
                for bond_id in self.curve.reference.dropna().tolist()
            ]
            normalized_refs = [bond_id for bond_id in normalized_refs if pd.notna(bond_id)]
            reference_bonds = pd.Index(normalized_refs, dtype=object).intersection(self.env['Def'].index)

        bonds = bonds.union(reference_bonds)
        self.env_quo = bonds
        return bonds

    @staticmethod
    def _make_buckets(index_like: pd.Index, worker_count: int) -> List[pd.Index]:
        if len(index_like) == 0:
            return []
        m = int(np.ceil(len(index_like) / worker_count))
        buckets = [index_like[m * i:m * (i + 1)] for i in range(worker_count)]
        return [b for b in buckets if len(b) > 0]

    def _ensure_reference_sensitivities(self, sen: pd.DataFrame) -> pd.DataFrame:
        """Backfill missing curve-reference sensitivities via TTM interpolation."""
        if self.env is None or self.curve is None or sen.empty:
            return sen
        if not hasattr(self.curve, 'reference') or not isinstance(self.curve.reference, pd.Series):
            return sen

        df_def = self.env.get('Def', pd.DataFrame())
        if '剩余期限' not in df_def.columns:
            return sen

        reference_bonds = [
            _as_scalar_bond_id(bond_id)
            for bond_id in self.curve.reference.dropna().tolist()
        ]
        reference_bonds = [bond_id for bond_id in reference_bonds if pd.notna(bond_id) and bond_id in df_def.index]
        missing_refs = [bond_id for bond_id in reference_bonds if bond_id not in sen.index]
        if not missing_refs:
            return sen

        source_terms = pd.to_numeric(df_def.reindex(sen.index)['剩余期限'], errors='coerce')
        valid_term_mask = source_terms.notna()
        source_terms = source_terms.loc[valid_term_mask]
        source_sen = sen.loc[source_terms.index].apply(pd.to_numeric, errors='coerce')
        valid_row_mask = source_sen.notna().all(axis=1)
        source_terms = source_terms.loc[valid_row_mask]
        source_sen = source_sen.loc[valid_row_mask]
        if source_sen.empty:
            return sen

        source_df = source_sen.copy()
        source_df['剩余期限'] = source_terms.astype(float)
        source_df = source_df.sort_values('剩余期限').drop_duplicates(subset='剩余期限', keep='last')
        if len(source_df) < 2:
            return sen

        x = source_df['剩余期限'].to_numpy(dtype=float)
        filled = sen.copy()
        filled_count = 0
        for bond_id in missing_refs:
            target_term = pd.to_numeric(pd.Series([df_def.loc[bond_id, '剩余期限']]), errors='coerce').iloc[0]
            if pd.isna(target_term):
                continue
            interpolated = {
                greek: float(np.interp(float(target_term), x, source_df[greek].to_numpy(dtype=float)))
                for greek in ['Greek1', 'Greek2', 'Greek3']
            }
            filled.loc[bond_id, ['Greek1', 'Greek2', 'Greek3']] = pd.Series(interpolated)
            filled_count += 1

        if filled_count:
            logger.info("Backfilled %d missing reference sensitivities for %s.", filled_count, self.bond_type)
        return filled.apply(pd.to_numeric, errors='coerce').dropna(how='all')

    # ---- Reference-point staleness filter ----
    def _stale_reference_info(self, side: str, max_spread_bp: float) -> Dict[Any, Tuple[float, str]]:
        """Identify reference bonds whose live quote on `side` is stale.

        A bond is flagged stale when:
          - It is missing from BondRT, OR
          - Its `side` YTM equals the CNBD valuation (fallback fired in
            curves/utils/retrieve._normalize_bondrt_frame), OR
          - Both bid and ofr are present and their spread > max_spread_bp.

        Returns {bond_id: (ttm, reason)}.
        """
        info: Dict[Any, Tuple[float, str]] = {}
        if self.env is None or self.ref is None or self.curve is None:
            return info
        bond_rt = self.env.get('BondRT')
        if bond_rt is None:
            return info
        if 'RefBond' not in self.ref or len(self.ref['RefBond']) == 0:
            return info
        df_def = self.env.get('Def', pd.DataFrame())
        if '剩余期限' not in df_def.columns or '估价收益率:%(中债)' not in df_def.columns:
            return info

        bond_ref_today = self.ref['RefBond'].iloc[-1]
        bid_col, ofr_col = '买价收益率', '卖价收益率'
        eps = 1e-6  # YTM equality tolerance (in %)

        for bond_id in bond_ref_today.values:
            bond_id = _as_scalar_bond_id(bond_id)
            if pd.isna(bond_id) or bond_id not in df_def.index:
                continue
            ttm = float(df_def.loc[bond_id, '剩余期限'])
            cnbd = pd.to_numeric(df_def.loc[bond_id, '估价收益率:%(中债)'], errors='coerce')

            reason: Optional[str] = None
            if bond_id not in bond_rt.index:
                reason = "absent from BondRT"
            else:
                row = bond_rt.loc[bond_id]
                bid_ytm = pd.to_numeric(row.get(bid_col), errors='coerce')
                ofr_ytm = pd.to_numeric(row.get(ofr_col), errors='coerce')
                side_ytm = bid_ytm if side == 'Bid' else ofr_ytm

                if pd.isna(side_ytm):
                    reason = f"no live {side}"
                elif pd.notna(cnbd) and abs(float(side_ytm) - float(cnbd)) < eps:
                    reason = f"{side}=CNBD (stale)"
                elif pd.notna(bid_ytm) and pd.notna(ofr_ytm):
                    spread_bp = abs(float(ofr_ytm) - float(bid_ytm)) * 100.0
                    if spread_bp > max_spread_bp:
                        reason = f"wide spread {spread_bp:.1f}bp"

            if reason is not None:
                info[bond_id] = (ttm, reason)
        return info

    def _drop_stale_refs(self, ref_series: pd.Series, side: str) -> pd.Series:
        """Drop stale reference points from `ref_series` (indexed by TTM)."""
        info = self._stale_reference_info(side, BondConfig.REF_BID_OFR_MAX_BP)
        if not info:
            return ref_series
        stale_ttms = np.array([t for (t, _) in info.values()], dtype=float)
        ref_ttms = ref_series.index.values.astype(float)
        if ref_ttms.size == 0:
            return ref_series
        # match each ref-point TTM to a stale-bond TTM within ~2 days
        tol = 2.0 / 365.0
        keep = np.array(
            [not np.any(np.abs(stale_ttms - t) < tol) for t in ref_ttms], dtype=bool
        )
        n_dropped = int((~keep).sum())
        if n_dropped == 0:
            return ref_series
        if (keep.sum()) < 4:
            logger.warning(
                f"{side} stale filter would leave <4 points "
                f"({int(keep.sum())} kept of {len(ref_ttms)}); skipping filter."
            )
            return ref_series
        logger.info(
            f"{side} dropped {n_dropped} stale ref point(s): "
            + "; ".join(f"τ={t:.2f}y {b} ({r})" for b, (t, r) in info.items())
        )
        return ref_series[keep]

    # ---- Mid-curve fit (item 4.1: single fit replacing independent Bid/Ofr fits) ----
    def _build_mid_ref_series(self) -> pd.Series:
        """Build the mid reference series the curve is fit to.

        Per bond: mid = average of its Bid/Ofr reference YTM. Where a side
        has no genuine live quote, ``curves/calibration/selector.py``'s
        ``extract_yield`` has already substituted the bond's CNBD valuation
        (``估价收益率:%(中债)``), so every reference bucket still carries a
        usable level and the realtime fit spans the SAME bonds as the EOD
        fit.

        Stale points are deliberately NOT dropped (2026-09-06 decision).
        The previous behaviour ran ``_drop_stale_refs`` on each side, which
        removed exactly the points ``extract_yield`` had just back-filled
        from CNBD -- the two layers worked against each other. On a day with
        few live quotes that starved the fit: measured 2026-09-04, EOD fit 8
        reference points while realtime fit only 4 (the bare
        ``min_points=4`` floor for a 3-factor model, with the entire sub-0.6y
        short end gone). Curvature is barely identified from 4 points, so it
        came out -1.01 vs EOD's -1.98, moving a 6.2y bond's fitted yield by
        ~6.4bp and its Z-score from -2.3 to -7.7 against the same
        mean/vol. A CNBD-valued anchor is a far better input than a missing
        tenor. ``_drop_stale_refs``/``_stale_reference_info`` are retained:
        the staleness signal still feeds the per-bond quote-quality weights
        (``_mid_ref_quality_weights``) and the published bid/ofr half-spread
        (``_quoted_bid_ofr_quotes``), so a stale point now counts for less
        rather than not at all.

        Replaces the previous two-independent-curve-fit architecture (F8):
        fitting bid_curve and ofr_curve as separate 3-factor regressions on
        ~9 noisy points each gives no guarantee ofr_curve(tau) >= bid_curve
        (tau), and a bond's model bid/ofr spread was an artifact of which
        reference bonds happened to be noisy that day, not of that bond's
        own liquidity. See docs/dev/affine-curve-improvement-plan.md item 4.1.
        """
        if self.bond_ref_df is None:
            return pd.Series(dtype=float)

        bid_series = self.bond_ref_df['Bid'].dropna()
        ofr_series = self.bond_ref_df['Ofr'].dropna()

        _ttm_idx_bid = pd.to_numeric(pd.Series(bid_series.index), errors='coerce')
        _fit_mask_bid = (_ttm_idx_bid >= BondConfig.FIT_MIN_TTM) & (_ttm_idx_bid <= BondConfig.FIT_MAX_TTM)
        if int(_fit_mask_bid.sum()) >= 3:
            bid_series = bid_series.loc[_fit_mask_bid.to_numpy(dtype=bool)]

        _ttm_idx_ofr = pd.to_numeric(pd.Series(ofr_series.index), errors='coerce')
        _fit_mask_ofr = (_ttm_idx_ofr >= BondConfig.FIT_MIN_TTM) & (_ttm_idx_ofr <= BondConfig.FIT_MAX_TTM)
        if int(_fit_mask_ofr.sum()) >= 3:
            ofr_series = ofr_series.loc[_fit_mask_ofr.to_numpy(dtype=bool)]

        # Log what WOULD have been dropped, so a day where most reference
        # quotes are CNBD fallbacks is still visible in the run log even
        # though the points are now kept.
        for _side, _series in (('Bid', bid_series), ('Ofr', ofr_series)):
            _kept = self._drop_stale_refs(_series, _side)
            _n_stale = len(_series) - len(_kept)
            if _n_stale:
                logger.info(
                    "%s: keeping %d stale reference point(s) (CNBD fallback) that the "
                    "old filter would have dropped; fitting %d point(s).",
                    _side, _n_stale, len(_series),
                )

        mid = pd.concat([bid_series, ofr_series], axis=1, keys=['Bid', 'Ofr']).mean(axis=1, skipna=True)
        return mid.dropna()

    def _factors_repriced_worse(
        self,
        old: np.ndarray,
        new: np.ndarray,
        ref_series: pd.Series,
        tolerance_bp: float = 25.0,
    ) -> bool:
        """True when `old` factors reprice today's anchors materially worse
        than `new` does, i.e. blending toward them would corrupt a good fit.

        Compares anchor-fit RMSE under each factor vector against the SAME
        S2/gamma/model. `tolerance_bp` is the allowed RMSE degradation: normal
        intraday drift keeps the previous fit within a few bp of the fresh
        one (which is exactly when the damping blend is useful), while a
        stale or degenerate persisted vector shows up as a far larger gap.
        """
        if self.curve is None or ref_series is None or ref_series.empty:
            return False
        try:
            S2 = np.asarray(self.curve.S2, dtype=float)
            S2_flat = tuple(S2.ravel())
            gamma_f = float(self.curve.gamma)
            taus = pd.to_numeric(pd.Series(ref_series.index), errors='coerce').to_numpy(dtype=float)
            actual = ref_series.to_numpy(dtype=float)

            def _rmse(x_arr: np.ndarray) -> float:
                fitted = np.array([
                    (lambda ab: ab[0] + ab[1] @ x_arr)(af.calAB_np(gamma_f, float(t), S2_flat, self.curve.mtype))
                    for t in taus
                ])
                return float(np.sqrt(np.nanmean((fitted - actual) ** 2)))

            rmse_old, rmse_new = _rmse(old), _rmse(new)
            if not (np.isfinite(rmse_old) and np.isfinite(rmse_new)):
                return False
            return (rmse_old - rmse_new) * 100.0 > tolerance_bp
        except Exception as exc:  # never let a diagnostic guard break the refresh
            logger.warning("Factor-staleness check failed (%s); keeping the EWMA blend.", exc)
            return False

    def _mid_ref_quality_weights(self, ref_series: pd.Series) -> Optional[pd.Series]:
        """Per-reference-point quality weight for the mid fit (item 2.3),
        indexed like ``ref_series`` (by TTM). Built from the same BondRT
        live/CNBD, bid-ofr spread, and volume signals ``_stale_reference_info``
        already reads, mapped from bond_id to TTM. Returns None if the
        required BondRT/RefBond/Def columns aren't available, so callers can
        fall back to the unweighted fit unchanged.
        """
        from curves.affine.curve import quote_quality_weights

        if self.env is None or self.ref is None:
            return None
        bond_rt = self.env.get('BondRT')
        df_def = self.env.get('Def', pd.DataFrame())
        if bond_rt is None or 'RefBond' not in self.ref or len(self.ref['RefBond']) == 0:
            return None
        if '剩余期限' not in df_def.columns or '估价收益率:%(中债)' not in df_def.columns:
            return None

        bond_ref_today = self.ref['RefBond'].iloc[-1]
        bid_col, ofr_col = '买价收益率', '卖价收益率'
        # Volume/turnover lives in env['Def'] (instrument definition), not
        # BondRT -- BondRT (see curves/utils/retrieve.py::_normalize_bondrt_frame)
        # only ever carries 买价收益率/卖价收益率/成交收益率.
        vol_col = '成交量' if '成交量' in df_def.columns else None
        eps = 1e-6

        ttms, is_live, spread_bp, volume = [], [], [], []
        for bond_id in bond_ref_today.values:
            bond_id = _as_scalar_bond_id(bond_id)
            if pd.isna(bond_id) or bond_id not in df_def.index:
                continue
            ttm = float(df_def.loc[bond_id, '剩余期限'])
            cnbd = pd.to_numeric(df_def.loc[bond_id, '估价收益率:%(中债)'], errors='coerce')

            live = False
            sb = np.nan
            vol = pd.to_numeric(df_def.loc[bond_id, vol_col], errors='coerce') if vol_col else np.nan
            if bond_id in bond_rt.index:
                row = bond_rt.loc[bond_id]
                bid_ytm = pd.to_numeric(row.get(bid_col), errors='coerce')
                ofr_ytm = pd.to_numeric(row.get(ofr_col), errors='coerce')
                mid_ytm = np.nanmean([bid_ytm, ofr_ytm]) if (pd.notna(bid_ytm) or pd.notna(ofr_ytm)) else np.nan
                live = pd.notna(mid_ytm) and not (pd.notna(cnbd) and abs(float(mid_ytm) - float(cnbd)) < eps)
                if pd.notna(bid_ytm) and pd.notna(ofr_ytm):
                    sb = abs(float(ofr_ytm) - float(bid_ytm)) * 100.0

            ttms.append(ttm)
            is_live.append(live)
            spread_bp.append(sb)
            volume.append(vol)

        if not ttms:
            return None

        idx = pd.Index(ttms, name='ttm')
        weights_by_ttm = quote_quality_weights(
            is_live=pd.Series(is_live, index=idx),
            spread_bp=pd.Series(spread_bp, index=idx),
            volume=pd.Series(volume, index=idx),
            max_spread_bp=BondConfig.REF_BID_OFR_MAX_BP,
        )
        # Collapse to one weight per TTM (duplicates shouldn't occur, but be
        # defensive) and align to ref_series's actual TTM index.
        weights_by_ttm = weights_by_ttm.groupby(level=0).mean()
        aligned = weights_by_ttm.reindex(pd.to_numeric(pd.Series(ref_series.index), errors='coerce').to_numpy())
        if aligned.isna().any():
            # A ref_series point with no matching quality info (e.g. it came
            # from the fallback single-side average and its TTM didn't
            # exactly match) gets neutral weight 1.0 rather than being
            # silently dropped from the weighted fit.
            aligned = aligned.fillna(1.0)
        aligned.index = ref_series.index
        return aligned

    def _price_mid(self) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
        """Fit ONE mid curve from filtered bid/ofr reference YTMs and price
        the full universe once off it (item 4.1). Replaces the previous
        per-side ``_price_one_side`` calls in ``run()``."""
        logger.info("Processing mid curve...")

        if self.bond_ref_df is None or self.curve is None or self.env is None or self.env_quo is None:
            raise ValueError("Pricing inputs are not initialized")

        ref_series = self._build_mid_ref_series()
        # Item 2.3: weight each reference point by quote quality (live vs
        # CNBD, bid-ofr spread width, volume) instead of the binary
        # keep/drop of the MAD screen alone -- a slightly stale/wide point
        # now counts for less rather than either 100% or 0%. Falls back to
        # the unweighted fit (weights=None) if quality info isn't available.
        quality_weights = self._mid_ref_quality_weights(ref_series)

        # Downweight the sub-1y points so the >1y curve (where pricing and RV
        # happen) drives the fit, while keeping them in to pin the short-rate
        # asymptote. Multiplied into the quality weights so both effects apply.
        from curves.generators.rates import _short_end_weights
        short_weights = _short_end_weights(ref_series.index, self.bond_type)
        if short_weights is not None:
            quality_weights = (
                short_weights if quality_weights is None
                else quality_weights * short_weights
            )

        # Same EWMA-blend rationale as the previous per-side fit: damp
        # refresh-to-refresh discrete jumps from a reference point crossing
        # the MAD-outlier or staleness gate between refreshes.
        prev_factors = getattr(self.curve, 'factors', None)
        self.curve.extractFactorsRobust(ref_series, self.curve.reference, k_mad=2.0, min_points=4, weights=quality_weights)
        if prev_factors is not None:
            alpha = BondConfig.RT_FACTOR_EWM_ALPHA
            new = np.array(self.curve.factors, dtype=float).ravel()
            old = np.array(prev_factors, dtype=float).ravel()
            if new.shape == old.shape:
                # Only blend against PREVIOUS factors that still reprice
                # today's anchors reasonably. The blend exists to damp
                # refresh-to-refresh noise, but it is a plain average: if the
                # persisted factors are stale or came from a degenerate fit,
                # it drags today's good fit toward them (observed: a run whose
                # reference set was empty persisted a level factor of ~0.46,
                # and the next run's correct 2.39 got averaged down to 1.42 --
                # a ~40-70bp error at every tenor). Worse, the blended result
                # is re-persisted, so one bad run poisons every later one.
                # Skip the blend when the old factors misprice the current
                # anchors far worse than the new ones do.
                if self._factors_repriced_worse(old, new, ref_series):
                    logger.warning(
                        "Previous factors reprice today's anchors far worse than the "
                        "fresh fit; skipping the EWMA blend for this refresh "
                        "(stale or degenerate persisted factors)."
                    )
                else:
                    self.curve.factors = sp.Matrix((alpha * new + (1 - alpha) * old).tolist())

        total = len(self.env_quo)
        if total == 0:
            return pd.DataFrame(), pd.DataFrame(), self.curve.fitting()

        worker_count = max(1, min(self.max_workers, total))
        buckets = self._make_buckets(self.env_quo, worker_count)

        if total <= 500 or worker_count == 1 or len(buckets) <= 1:
            dict_p = [self.curve.affinePricing(self.env['Def'], b) for b in buckets]
        else:
            try:
                with Pool(processes=min(worker_count, len(buckets)), initializer=_init_worker, initargs=(self.env['Def'], self.curve)) as pool:
                    dict_p = pool.map(_price_bucket, buckets)
            except Exception as e:
                logger.warning(f"Parallel pricing failed ({e}), falling back to sequential")
                dict_p = [self.curve.affinePricing(self.env['Def'], b) for b in buckets]

        dict_quote = {i: dict_p[i][0] for i in range(len(dict_p))}
        dict_sen = {i: dict_p[i][1] for i in range(len(dict_p))}
        quote_df = pd.concat(dict_quote).droplevel(0).sort_index()
        sen_df = pd.concat(dict_sen).droplevel(0).sort_index()

        quote_df = quote_df.apply(pd.to_numeric, errors='coerce').dropna()
        sen_df = sen_df.apply(pd.to_numeric, errors='coerce').dropna()

        logger.info(f"Finished computing mid curve at: {datetime.now().strftime('%H:%M:%S')}")
        return quote_df, sen_df, self.curve.fitting()

    def _quoted_bid_ofr_quotes(self, mid_quote_df: pd.DataFrame) -> Dict[str, pd.DataFrame]:
        """Apply the item 4.2 half-spread model to the mid quote to publish
        non-crossing Bid/Ofr yield quotes per bond, in the same
        {'Bid': df, 'Ofr': df} shape ``statAdjust``/downstream code expects
        from the old two-independent-curve pricing.
        """
        from curves.calibration.spread import apply_spread_to_mid

        if mid_quote_df.empty:
            return {'Bid': pd.DataFrame(), 'Ofr': pd.DataFrame()}

        mid_ytm = pd.to_numeric(mid_quote_df['收益率'], errors='coerce')

        reference_bonds = pd.Index([], dtype=object)
        if self.curve is not None and hasattr(self.curve, 'reference') and isinstance(self.curve.reference, pd.Series):
            reference_bonds = pd.Index(
                [_as_scalar_bond_id(b) for b in self.curve.reference.dropna().tolist()],
                dtype=object,
            )
        is_reference = pd.Series(mid_ytm.index.isin(reference_bonds), index=mid_ytm.index)

        df_def = self.env.get('Def', pd.DataFrame()) if self.env is not None else pd.DataFrame()
        tenor = pd.to_numeric(df_def.reindex(mid_ytm.index).get('剩余期限'), errors='coerce') \
            if '剩余期限' in df_def.columns else pd.Series(np.nan, index=mid_ytm.index)
        tenor = tenor.fillna(tenor.median() if tenor.notna().any() else 1.0)

        # Per-bond staleness: True only where the bond is a reference point
        # that is stale on BOTH sides this refresh (mirrors _build_mid_ref_series
        # dropping it from the mid fit entirely); other bonds have no direct
        # staleness signal here so default to not-stale.
        stale_bid = set(self._stale_reference_info('Bid', BondConfig.REF_BID_OFR_MAX_BP).keys())
        stale_ofr = set(self._stale_reference_info('Ofr', BondConfig.REF_BID_OFR_MAX_BP).keys())
        stale_both = stale_bid & stale_ofr
        is_stale = pd.Series(mid_ytm.index.isin(stale_both), index=mid_ytm.index)

        spread_df = apply_spread_to_mid(mid_ytm, tenor, is_reference, is_stale)

        bid_quote = mid_quote_df.copy()
        bid_quote['收益率'] = spread_df['Bid']
        ofr_quote = mid_quote_df.copy()
        ofr_quote['收益率'] = spread_df['Ofr']
        return {'Bid': bid_quote, 'Ofr': ofr_quote}

    # ---- Orchestration ----
    def run(self) -> Dict[str, Any]:
        # calculation date
        d = DateConfig.get_date_mappings()['d']
        logger.info(f"Refresh Market Data for {self.bond_type} at: {d.strftime('%H:%M:%S')}")
        calc_date = d.date()

        # load and refresh
        self.load_curve_and_env()
        env, stat, ref = self.refresh_market_data(calc_date)
        # bond ref and set members

        # self.bond_ref_df = pd.Series(spoti.values, index=termi.values) #create_bond_reference(spoti, termi)
        self.compute_quoted_bonds()

        # Item 4.1: fit ONE mid curve (replacing two independent Bid/Ofr
        # fits) and price the universe once off it; item 4.2 then publishes
        # non-crossing Bid/Ofr quotes around that single mid via the spread
        # model, preserving the {'Bid': ..., 'Ofr': ...} shape statAdjust
        # and downstream CvBid/CvOfr consumers expect. See
        # docs/dev/affine-curve-improvement-plan.md F8.
        mid_quote_df, mid_sen_df, mid_curve_fit = self._price_mid()

        if self.bond_ref_df is None:
            raise ValueError("Bond reference data is not initialized")

        quotedict = self._quoted_bid_ofr_quotes(mid_quote_df)
        sen = self._ensure_reference_sensitivities(mid_sen_df)
        refspot_avg = self.bond_ref_df[['Bid', 'Ofr']].mean(axis=1, skipna=True).to_frame()
        pxrt = {
            'Curve': mid_curve_fit,
            'RefSpot': refspot_avg,
            'Quote': statAdjust(quotedict, env, stat['BondCurve']),
            'Sen': sen
        }

        # plot and save
        figure = plotCurve(self.bond_type, pxrt)
        self._save_results(self.curve, pxrt, self.bond_type, figure)

        logger.info(f"Finished refreshing {self.bond_type} Curve at: {datetime.now().strftime('%H:%M:%S')}")
        return pxrt

    @classmethod
    def main(cls, bond_type='TBond', max_workers: Optional[int] = None):
        """Main entry point for the BondCurveRefresher"""
        try:
            instance = cls(bond_type=bond_type, max_workers=max_workers)
            instance.run()
        except Exception as e:
            logger.error(f"Error in main execution: {e}")
            raise

    @staticmethod
    def _save_results(curve: Any, pxrt: Dict[str, Any], btype: str, figure: Any) -> None:
        try:
            with open(os.path.join(DIR_INPUT, f'{btype}-cvrt.obj'), 'wb') as f:
                pickle.dump(curve, f)
            with open(os.path.join(DIR_INPUT, f'{btype}-fig.obj'), 'wb') as f:
                pickle.dump(figure, f)
            with open(os.path.join(DIR_INPUT, f'{btype}-rtquo.pkl'), 'wb') as f:
                pickle.dump(pxrt, f)
        except Exception as e:
            logger.error(f"Error saving results: {e}")
            raise

def main(bond_type='TBond', max_workers: Optional[int] = None):
    try:
        BondCurveRefresher.main(bond_type=bond_type, max_workers=max_workers)
    except Exception as e:
        logger.error(f"Error in main execution: {e}")
        sys.exit(1)
#%%
if __name__ == '__main__':
    main()
