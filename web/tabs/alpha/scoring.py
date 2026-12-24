# -*- coding: utf-8 -*-
"""Correlation, risk parity, and scoring functions for the Alpha Book tabs."""

from __future__ import annotations

from typing import Dict, List, Any, Optional, Tuple

import numpy as np
import pandas as pd

from .data import _get_duration_mult, load_spread_timeseries, display_key


def compute_spread_correlation(
    spread_types: List[str],
    lookback_days: int = 252,
) -> Tuple[Optional[pd.DataFrame], Optional[pd.DataFrame]]:
    """Compute duration-adjusted correlation matrix across selected types.

    The return matrix is computed from duration-scaled spread changes, matching
    the risk space used by the risk-parity allocator.
    """
    all_spreads = {}
    duration_by_key: dict[str, float] = {}

    for stype in spread_types:
        ts = load_spread_timeseries(stype)
        if ts is not None and isinstance(ts, pd.DataFrame):
            ts = ts.tail(lookback_days)
            for col in ts.columns:
                col_key = display_key(stype, str(col))
                series = ts[col].copy()
                if series.index.has_duplicates:
                    series = series[~series.index.duplicated(keep='last')]
                series.index = series.index.astype(str)
                all_spreads[col_key] = series
                duration_by_key[col_key] = max(
                    0.01,
                    float(_get_duration_mult(str(col), str(stype))),
                )

    if len(all_spreads) < 2:
        return None, None

    df_spreads = pd.DataFrame(all_spreads)
    df_changes = df_spreads.diff().dropna()

    if df_changes.shape[0] < 20:
        return None, None

    duration_s = pd.Series(duration_by_key).reindex(df_changes.columns).fillna(1.0)
    price_changes = df_changes.mul(duration_s, axis='columns')
    corr_matrix = price_changes.corr()
    return corr_matrix, df_changes


def rank_low_correlation_pairs(
    corr_matrix: pd.DataFrame,
    top_n: int = 10,
) -> pd.DataFrame:
    """Rank pairs by lowest absolute correlation."""
    mask = np.triu(np.ones(corr_matrix.shape), k=1).astype(bool)
    corr_stacked = corr_matrix.where(mask).stack().reset_index()
    corr_stacked.columns = ['Asset A', 'Asset B', 'Correlation']
    corr_stacked['AbsCorr'] = corr_stacked['Correlation'].abs()
    return corr_stacked.sort_values('AbsCorr', ascending=True).head(top_n)


def select_diverse_instruments(
    corr_matrix: pd.DataFrame,
    candidates: list[dict],
    n: int = 10,
    max_abs_corr: float = 1.0,
    locked: list[dict] | None = None,
) -> list[str]:
    """Select up to *n* instruments using greedy maximin diversity.

    At each step we pick the candidate whose maximum absolute correlation
    with any already-selected instrument is lowest (i.e. most 'orthogonal'
    to the current selection).  A candidate is rejected entirely if its
    max |corr| with any selected instrument exceeds *max_abs_corr*.
    Ties are broken by preferring spread categories not yet represented,
    then by z-score.

    Parameters
    ----------
    corr_matrix :
        Full correlation matrix keyed by display_key() strings.
    candidates :
        Raw candidate dicts from the scan (fields: ID, spread_type, Zscore).
    n :
        Target portfolio size.
    max_abs_corr :
        Hard ceiling on pairwise |corr| for acceptance into the curated list.
        Instruments whose |corr| with any already-selected peer exceeds this
        are skipped.  Default 1.0 (no filtering).
    locked :
        Instruments to treat as already selected from the start -- e.g. the
        Alpha core (default TenorSpread) book's current OPEN positions (see
        docs/plans/portfolio_construction_beta_alpha.md §5.2). Locked
        instruments count toward every later candidate's max-|corr| check
        (so a satellite candidate too correlated with the core gets rejected
        same as if it were too correlated with another satellite pick), but
        never occupy one of the *n* output slots and are never returned --
        they're the fixed backdrop being diversified against, not new picks.
        Dicts use the same ``{ID, spread_type, ...}`` shape as *candidates*;
        entries not present in ``corr_matrix.columns`` are silently dropped
        (e.g. insufficient price history for the correlation lookback).
        A candidate that happens to share (spread_type, ID) with a locked
        entry is excluded from *candidates* too (it's the same instrument,
        already occupying its slot as the locked backdrop) -- but a
        candidate merely sharing ``spread_type`` with a locked entry (e.g.
        another TenorSpread instrument that is NOT itself currently held) is
        NOT excluded on that basis alone; it competes for an output slot
        like any other candidate. Corrected 2026-09-25 per user: an earlier
        version excluded every TenorSpread candidate outright, which silently
        dropped manually-picked core-category candidates that were never
        actually locked/held.

    Returns
    -------
    List of display_key strings in selection order (most diverse first).
    Locked instruments are never included in this list.
    """
    from .data import display_key as _display_key

    # Locked instruments' keys, computed up front so candidate-pool building
    # can exclude only the specific instruments already locked (not their
    # whole spread_type -- see the `locked` docstring note above).
    locked_keys: set[str] = set()
    for c in (locked or []):
        inst  = str(c.get('ID', '') or '')
        stype = str(c.get('spread_type', '') or '')
        if not inst or not stype:
            continue
        dk = _display_key(stype, inst)
        if dk in corr_matrix.columns:
            locked_keys.add(dk)

    # Build a lookup from display_key → candidate metadata.
    cand_meta: dict[str, dict] = {}
    for c in (candidates or []):
        inst  = str(c.get('ID', '') or '')
        stype = str(c.get('spread_type', '') or '')
        if not inst or not stype:
            continue
        dk = _display_key(stype, inst)
        if dk in locked_keys:
            continue
        if dk in corr_matrix.columns and dk not in cand_meta:
            cand_meta[dk] = c

    available = list(cand_meta.keys())
    if not available:
        # No candidates match — fall back to all matrix columns, still
        # excluding locked instruments' own columns (e.g. the locked seed's
        # own price series, which correlation_callbacks.py includes in
        # corr_matrix so `locked`'s max-|corr| check has values to compare
        # against).
        available = [col for col in corr_matrix.columns if col not in locked_keys]

    abs_corr = corr_matrix.abs()

    selected: list[str] = []
    selected_stypes: set[str] = set()

    # Seed the selection with locked instruments (e.g. the live core book) so
    # every candidate's max-|corr| check below is measured against them from
    # the start, without ever letting them consume one of the n output slots.
    for c in (locked or []):
        inst  = str(c.get('ID', '') or '')
        stype = str(c.get('spread_type', '') or '')
        if not inst or not stype:
            continue
        dk = _display_key(stype, inst)
        if dk not in locked_keys:
            continue
        if dk in selected:
            continue
        selected.append(dk)
        selected_stypes.add(stype)
        # A locked instrument might also appear in `candidates` (e.g. the
        # core book itself was included in the scan) -- don't let it be
        # picked again as a "new" selection.
        if dk in available:
            available.remove(dk)

    # Seed: pick the instrument with the highest |z-score| among all available
    # -- but still subject to max_abs_corr against anything already selected
    # (i.e. locked). Without this check the seed step would ignore the locked
    # core book entirely and admit a candidate purely on z-score even when
    # it's highly correlated with an existing core holding.
    def _zscore(dk: str) -> float:
        try:
            return abs(float(cand_meta.get(dk, {}).get('Zscore', 0) or 0))
        except (TypeError, ValueError):
            return 0.0

    def _max_corr_with_selected(dk: str) -> float:
        if not selected or dk not in abs_corr.index:
            return 0.0
        return float(abs_corr.loc[dk, selected].max())

    remaining = list(available)
    n_locked = len(selected)
    if remaining and len(selected) - n_locked < n:
        seed_pool = [dk for dk in remaining if _max_corr_with_selected(dk) <= max_abs_corr]
        if seed_pool:
            seed = max(seed_pool, key=_zscore)
            selected.append(seed)
            selected_stypes.add(str(cand_meta.get(seed, {}).get('spread_type', '')))
            remaining.remove(seed)

    while remaining and (len(selected) - n_locked) < n:
        best_dk: str | None = None
        best_score: float = float('inf')   # lower = more diverse

        for dk in remaining:
            if dk not in abs_corr.index:
                continue
            corr_with_selected = abs_corr.loc[dk, selected]
            max_corr_with_selected = float(corr_with_selected.max())

            # Hard reject: too correlated with an already-selected instrument
            # (locked or previously picked).
            if max_corr_with_selected > max_abs_corr:
                continue

            # Category diversity bonus: if this spread_type is not yet selected,
            # treat it as slightly more distant (−0.05 nudge).
            stype = str(cand_meta.get(dk, {}).get('spread_type', ''))
            effective_score = max_corr_with_selected
            if stype and stype not in selected_stypes:
                effective_score -= 0.05

            if effective_score < best_score:
                best_score = effective_score
                best_dk = dk
            elif effective_score == best_score and best_dk is not None:
                if _zscore(dk) > _zscore(best_dk):
                    best_dk = dk

        if best_dk is None:
            break
        selected.append(best_dk)
        selected_stypes.add(str(cand_meta.get(best_dk, {}).get('spread_type', '')))
        remaining.remove(best_dk)

    return [dk for dk in selected if dk not in locked_keys]


def risk_parity_weights(
    cov_matrix: pd.DataFrame,
    risk_budget: Optional[Dict[str, float]] = None,
) -> pd.Series:
    """Compute risk parity weights given covariance matrix."""
    n = cov_matrix.shape[0]
    assets = cov_matrix.columns.tolist()

    if risk_budget is None:
        target_rc = np.ones(n) / n
    else:
        target_rc = np.array([risk_budget.get(a, 1/n) for a in assets])
        target_rc = target_rc / target_rc.sum()

    cov = cov_matrix.values

    w = np.ones(n) / n
    for _ in range(100):
        port_var = w.T @ cov @ w
        if port_var < 1e-12:
            break
        marginal_risk = cov @ w
        risk_contrib = w * marginal_risk / np.sqrt(port_var)
        total_risk = np.sum(risk_contrib)
        if total_risk < 1e-12:
            break
        rc_pct = risk_contrib / total_risk
        adjustment = target_rc / (rc_pct + 1e-8)
        w = w * adjustment
        w = w / w.sum()

    return pd.Series(w, index=assets)



# Book-level risk budget (user, 2026-12-03): all SwapSpread names together take 20% of the Alpha book's risk and
# every other (core) name shares the rest; equal risk within each group. Test on 2023-03..2026-11 at T+1 (swap
# lookback 80, sleeves scaled to equal trailing vol): core alone 2.32, core 80 / swap 20 2.37, 1:1 2.09. Splitting
# the core further into cross-tenor / cross-product budgets added nothing (2.27-2.34), so the core stays pooled.
# Only applies when both groups are in the book.
ALPHA_SLEEVE_RISK_BUDGET: Dict[str, float] = {'SwapSpread': 0.20}


def _sleeve_target_rc(trade_ids, spread_type_by_id: Dict[str, str]) -> np.ndarray:
    """Per-name target risk share: budgeted spread types share their budget equally, the rest share the remainder."""
    n = len(trade_ids)
    types = [str(spread_type_by_id.get(t, '')) for t in trade_ids]
    present = {k: v for k, v in ALPHA_SLEEVE_RISK_BUDGET.items() if k in types}
    n_rest = sum(1 for t in types if t not in present)
    if not present or n_rest == 0:
        return np.ones(n) / n
    rest = max(0.0, 1.0 - sum(present.values()))
    counts = {k: types.count(k) for k in present}
    tgt = np.array([present[t] / counts[t] if t in present else rest / n_rest for t in types])
    return tgt / tgt.sum()


def _compute_risk_parity_weights(df_candidates: pd.DataFrame) -> Tuple[Dict[str, float], np.ndarray, Dict[str, float]]:
    """Compute risk parity weights for alpha candidates using historical spread data.

    Returns
    -------
    weights_dict : Dict[str, float]
        Trade ID → weight (sums to 1.0)
    risk_contrib : np.ndarray
        Risk contribution per asset
    vol_computed : Dict[str, float]
        Trade ID → annualized raw spread volatility in basis points, computed
        from the same 252-day window used by the allocation.
    """
    from scipy.optimize import minimize

    spread_series: Dict[str, pd.Series] = {}
    duration_by_trade: Dict[str, float] = {}
    ts_cache: Dict[str, Any] = {}

    for _, row in df_candidates.iterrows():
        trade_id = row['ID']
        spread_type = row.get('spread_type', '')
        try:
            if spread_type not in ts_cache:
                ts_cache[spread_type] = load_spread_timeseries(spread_type)
            ts = ts_cache[spread_type]
            if ts is not None and isinstance(ts, pd.DataFrame) and trade_id in ts.columns:
                series = ts[trade_id].dropna().tail(252)
                spread_series[trade_id] = series
                duration_by_trade[trade_id] = max(
                    0.01,
                    float(_get_duration_mult(str(trade_id), str(spread_type))),
                )
        except Exception as e:
            print(f"Warning: Could not load spread time-series for {trade_id}: {e}")

    if len(spread_series) < 2:
        print("WARNING: Insufficient historical data for risk parity, using inverse volatility")
        n = len(df_candidates)
        weights = dict(zip(df_candidates['ID'], [1/n] * n))
        risk_contrib = np.ones(n) / n
        vol_fallback = {trade_id: np.nan for trade_id in df_candidates['ID']}
        return weights, risk_contrib, vol_fallback

    # Normalise index types (datetime.date vs str mismatch causes all rows to be NaN
    # after DataFrame alignment, triggering the equal-weight fallback).
    for _s in spread_series.values():
        _s.index = _s.index.astype(str)
    spread_df = pd.DataFrame(spread_series).dropna()

    if len(spread_df) < 20:
        print("WARNING: Too few common dates for covariance, using inverse volatility")
        n = len(df_candidates)
        weights = dict(zip(df_candidates['ID'], [1/n] * n))
        risk_contrib = np.ones(n) / n
        vol_fallback = {trade_id: np.nan for trade_id in df_candidates['ID']}
        return weights, risk_contrib, vol_fallback

    returns = spread_df.diff().dropna()
    # Winsorise each column using Tukey fences (IQR-based) to remove bad-tick
    # spikes that would otherwise inflate the covariance matrix by orders of
    # magnitude and make all risk contributions collapse to near zero.
    for col in returns.columns:
        _q1 = returns[col].quantile(0.25)
        _q3 = returns[col].quantile(0.75)
        _iqr = _q3 - _q1
        if _iqr > 0:
            returns[col] = returns[col].clip(lower=_q1 - 5 * _iqr, upper=_q3 + 5 * _iqr)

    # Convert spread changes to duration-adjusted price-risk changes.  A short
    # Repo7d-3m6m trade therefore carries materially less P&L risk per unit of
    # capital than a long Repo7d-1y5y trade with the same spread volatility.
    # The risk-parity covariance below must retain this scale; standardising
    # each column to unit variance would remove both duration and volatility.
    duration_s = pd.Series(duration_by_trade).reindex(returns.columns).fillna(1.0)
    price_returns = returns.mul(duration_s, axis='columns')

    # Direction is deliberately NOT applied here. Signing each column by BUY/SELL
    # makes hedging trades carry negative marginal risk, so the equal-risk-
    # contribution target (1/n) is unreachable: the hedge sits at min_w with RC
    # ~0 or negative and the others absorb the rest (RC 31.6 / -1.4 in the
    # Portfolio Allocation Results). Weights are solved on direction-agnostic
    # risk, so RC is evenly split; consequently the RC column is not the
    # signed P&L risk of the book.

    # Keep the table's Vol(BP) field as raw annualized spread volatility.  The
    # duration-adjusted price_returns below are used only for the risk-parity
    # covariance; reporting them as spread volatility would inflate long-tenor
    # spreads such as CDBCGB-10y by their duration multiplier.
    daily_spread_vols = returns.std()
    vol_computed = (daily_spread_vols * np.sqrt(252) * 100).to_dict()

    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    # DIAGNOSTICS: Risk parity input statistics (set _DEBUG_RP = True to enable)
    # ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
    _DEBUG_RP = False  # Set to True to enable detailed diagnostics
    if _DEBUG_RP:
        print("\n" + "="*75)
        print("RISK PARITY DIAGNOSTICS: Input Statistics & Correlations")
        print("="*75)
        print(f"Portfolio size: {len(spread_df.columns)} trades")
        print(f"Common observation dates: {len(spread_df)} (from {len(returns)+1} initial)")
        print(f"Optimization target: Equal Risk Contribution (ERC) per asset")
        print(f"Weight bounds: [min_w={1.0 / (3 * len(spread_df.columns)):.4f}, max_w=0.5000]")
        print(f"\nNote: High standalone vol + low correlation → lower weight (diversifier)")
        print(f"      High standalone vol + high correlation → much lower weight (redundant)")
        print("")

        for col in returns.columns:
            n_obs = len(returns[col].dropna())
            daily_vol = returns[col].std()
            annual_vol_pct = vol_computed.get(col, np.nan)
            print(f"{col:30s}: N={n_obs:3d}, daily_std={daily_vol:.8f}, ann_vol={annual_vol_pct:7.2f}%")

        # Check for FuturesSwap / TL specifically
        futures_cols = [c for c in returns.columns if 'FuturesSwap' in str(c) or 'TL' in str(c)]
        if futures_cols:
            print("\n" + "-"*75)
            print("FUTURES/TL CORRELATION ANALYSIS:")
            print("-"*75)
            print("(Negative correlation = diversifying; High positive = redundant)")
            print("")
            for futures_col in futures_cols:
                print(f"{futures_col}:")
                if futures_col in returns.columns:
                    std_futures = returns[futures_col].std()
                    if std_futures > 1e-8:
                        corrs_list = []
                        for other_col in returns.columns:
                            if other_col != futures_col and other_col in returns.columns:
                                std_other = returns[other_col].std()
                                if std_other > 1e-8:
                                    corr = returns[[futures_col, other_col]].corr().iloc[0, 1]
                                    corrs_list.append((other_col, corr))
                        corrs_list.sort(key=lambda x: abs(x[1]), reverse=True)
                        for peer, corr_val in corrs_list:
                            interpretation = "diversifying" if corr_val < -0.05 else ("redundant" if corr_val > 0.30 else "independent")
                            print(f"  vs {peer:28s}: corr={corr_val:7.4f} ({interpretation})")
        print("="*75 + "\n")

    cov_matrix = price_returns.cov()
    cov = cov_matrix.values
    n = len(cov)

    # Floor negative correlations at 0 for the weight solve. With a negatively
    # correlated pair a trade can have negative marginal risk, so no long-only
    # weight gives it the 1/n share and RC comes out uneven (-0.7 ... 56.3).
    # Equal risk contribution is only guaranteed to exist for non-negative
    # correlations, so diversification between opposite-moving spreads is
    # deliberately not credited. The clipped matrix can lose positive
    # semi-definiteness; repair it by clipping eigenvalues and restoring the
    # unit diagonal so volatilities are unchanged.
    _vols = np.sqrt(np.clip(np.diag(cov), 1e-24, None))
    _corr = np.clip(cov / np.outer(_vols, _vols), 0.0, 1.0)
    np.fill_diagonal(_corr, 1.0)
    _ev, _evec = np.linalg.eigh(_corr)
    if _ev.min() < 1e-8:
        _corr = (_evec * np.clip(_ev, 1e-8, None)) @ _evec.T
        _d = np.sqrt(np.diag(_corr))
        _corr = _corr / np.outer(_d, _d)
    cov = _corr * np.outer(_vols, _vols)

    def _risk_contribution(w, cov):
        port_var = w.T @ cov @ w
        if port_var < 1e-12:
            return np.ones(len(w)) / len(w)
        marginal_risk = cov @ w
        return (w * marginal_risk) / port_var

    _stype_by_id = dict(zip(df_candidates['ID'], df_candidates.get('spread_type', pd.Series('', index=df_candidates.index))))
    target_rc = _sleeve_target_rc(list(spread_df.columns), _stype_by_id)
    # Diversifying/hedge assets (near-zero or negative marginal risk against
    # the rest of the book at equal weight) can sit at a squared-error optimum
    # far below target_rc — the objective alone doesn't force them up, it just
    # trades off small gains there against small losses elsewhere. RC is also
    # non-monotonic in weight for a diversifier (raising its weight can push
    # RC further negative before it turns and climbs), so a hard inequality
    # constraint routinely fails SLSQP's line search. A soft penalty on floor
    # violations avoids that failure mode and lets multiple starting points
    # search past the bad local optimum near equal weight.
    rc_floor = 0.5 * target_rc

    def _objective_penalized(w, cov, floor_penalty):
        rc = _risk_contribution(w, cov)
        err = np.sum((rc - target_rc) ** 2)
        violation = np.clip(rc_floor - rc, 0.0, None)
        return err + floor_penalty * np.sum(violation ** 2)

    eq_constraint = [{'type': 'eq', 'fun': lambda w: np.sum(w) - 1.0}]
    # A floor that's too high (e.g. the old 1/(3n)) forces low-duration trades
    # (short-tenor SwapSpreads such as Repo7d-6m1y) to hold more weight than
    # their true ERC solution wants, clamping their RC far below the 1/n
    # target instead of letting the optimizer equalize risk properly. Keep a
    # small floor only to avoid near-zero/degenerate weights.
    min_w = 1.0 / (10 * n)
    # No 0.5 cap: with few trades one low-vol name needs >50% for equal risk.
    max_w = 1.0 - min_w * (n - 1)
    bounds = [(min_w, max_w) for _ in range(n)]
    w_equal = np.ones(n) / n

    starts = [w_equal]
    below_floor = np.where(_risk_contribution(w_equal, cov) < rc_floor)[0]
    # Push each below-floor name up individually, and (if more than one) all
    # together — these are the starting basins that reach the true
    # high-weight region a diversifier needs to clear the floor from.
    push_combos = [[i] for i in below_floor]
    if len(below_floor) > 1:
        push_combos.append(list(below_floor))
    for combo in push_combos:
        w_start = np.full(n, min_w)
        remaining = 1.0 - min_w * (n - len(combo))
        share = min(max_w, remaining / len(combo))
        for idx in combo:
            w_start[idx] = share
        leftover = 1.0 - w_start[combo].sum() - min_w * (n - len(combo))
        fill_idx = [i for i in range(n) if i not in combo]
        if leftover > 0 and fill_idx:
            w_start[fill_idx] = min_w + leftover / len(fill_idx)
        starts.append(w_start / w_start.sum())

    best_weights, best_violation = None, np.inf
    for floor_penalty in (10.0, 100.0, 1000.0):
        for w_start in starts:
            result = minimize(
                _objective_penalized,
                w_start,
                args=(cov, floor_penalty),
                method='SLSQP',
                bounds=bounds,
                constraints=eq_constraint,
                options={'maxiter': 500, 'ftol': 1e-10}
            )
            if not result.success:
                continue
            w_candidate = np.clip(result.x, min_w, max_w)
            w_candidate = w_candidate / w_candidate.sum()
            violation = np.sum(np.clip(rc_floor - _risk_contribution(w_candidate, cov), 0.0, None) ** 2)
            if violation < best_violation - 1e-12:
                best_weights, best_violation = w_candidate, violation

    if best_weights is None:
        print("WARNING: Risk parity optimization did not converge, using equal weights")
        weights_array = w_equal
    else:
        weights_array = best_weights

    weights_array = np.clip(weights_array, min_w, max_w)
    weights_array = weights_array / weights_array.sum()
    risk_contrib = _risk_contribution(weights_array, cov)

    weights_dict = {col: w for col, w in zip(spread_df.columns, weights_array)}
    print(f"Risk parity optimized: weight std={weights_array.std():.4f}, "
          f"RC std={risk_contrib.std():.4f}, min_w={weights_array.min():.4f}")

    return weights_dict, risk_contrib, vol_computed


def compute_candidate_scores(
    df: pd.DataFrame,
    weights: Optional[Dict[str, float]] = None,
) -> pd.DataFrame:
    """Compute composite scores for candidates."""
    if weights is None:
        weights = {
            'zscore': 0.40,
            'mr_conf': 0.30,
            'vol_adj': 0.15,
            'liquidity': 0.15,
        }

    df = df.copy()

    if 'Zscore' in df.columns:
        abs_z = df['Zscore'].abs()
        df['zscore_score'] = (abs_z / abs_z.max() * 100).clip(0, 100)
    else:
        df['zscore_score'] = 50

    if 'halflife' in df.columns and 'stationary' in df.columns:
        hl = df['halflife'].clip(1, 120)
        hl_score = (1 - hl / 120) * 100
        stat_score = (df['stationary'] == 'YES').astype(float) * 50
        df['mr_score'] = (hl_score * 0.5 + stat_score).fillna(25)
    else:
        df['mr_score'] = 50

    if 'vol' in df.columns:
        vol = df['vol'].abs()
        vol_norm = vol / vol.max()
        df['vol_score'] = ((1 - vol_norm) * 100).clip(0, 100)
    else:
        df['vol_score'] = 50

    # Liquidity bucket of the worst leg (settings/liquidity.py): liquid 100, medium 60, thin 20, not traded 0.
    from settings.liquidity import liquidity_bucket
    _LIQ_SCORE = {'liquid': 100.0, 'medium': 60.0, 'thin': 20.0, 'na': 0.0}
    _ids = df['Instrument'] if 'Instrument' in df.columns else df['ID'] if 'ID' in df.columns else df.index.to_series()
    _types = df['spread_type'] if 'spread_type' in df.columns else pd.Series('TenorSpread', index=df.index)
    df['liquidity_score'] = [
        _LIQ_SCORE[liquidity_bucket(str(t), str(i).split('|', 1)[-1])] for t, i in zip(_types, _ids)
    ]

    df['composite_score'] = (
        weights['zscore'] * df['zscore_score'] +
        weights['mr_conf'] * df['mr_score'] +
        weights['vol_adj'] * df['vol_score'] +
        weights['liquidity'] * df['liquidity_score']
    )

    return df


def compute_scan_score(
    df: pd.DataFrame,
    *,
    seasonal_data: "dict | None" = None,
    seasonal_month: "int | None" = None,
    seasonal_p_threshold: float = 0.10,
) -> pd.DataFrame:
    """Compute lightweight scan-time score for ranking and filtering.

    Parameters
    ----------
    df :
        Candidates DataFrame (requires columns: style, spread, mean, halflife,
        carry_roll, vol, direction; spread_type and ID for seasonal lookup).
    seasonal_data :
        Pre-loaded ``seasonal-spds.pkl`` dict
        ``{spread_type: DataFrame[instrument × month_key]}``.
        When provided together with *seasonal_month*, a
        ``seasonal_edge_bps`` column is added and included in the composite score.
    seasonal_month :
        Calendar month (1-12) for the seasonal edge lookup.
        Defaults to ``datetime.date.today().month`` when *seasonal_data* is given
        but *seasonal_month* is not supplied.
    seasonal_p_threshold :
        Only include the seasonal edge for cells whose binomial p-value is below
        this threshold (one-sided, no FDR correction). Default 0.10.
    """
    import datetime as _dt

    df = df.copy()

    style = (
        df['style'].astype(str).str.strip().str.lower()
        if 'style' in df.columns
        else pd.Series('', index=df.index, dtype=str)
    )
    is_mr = style.eq('meanreversion')

    spread = (
        pd.to_numeric(df['spread'], errors='coerce')
        if 'spread' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )
    mean = (
        pd.to_numeric(df['mean'], errors='coerce')
        if 'mean' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )
    halflife = (
        pd.to_numeric(df['halflife'], errors='coerce')
        if 'halflife' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )
    carry = (
        pd.to_numeric(df['carry_roll'], errors='coerce')
        if 'carry_roll' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )
    vol = (
        pd.to_numeric(df['vol'], errors='coerce').abs()
        if 'vol' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )

    risk = vol.replace(0, np.nan)
    fallback_risk = float(risk.median(skipna=True)) if not risk.dropna().empty else 1.0
    if not np.isfinite(fallback_risk) or fallback_risk <= 0:
        fallback_risk = 1.0
    risk = risk.fillna(fallback_risk)

    hl = halflife.replace(0, np.nan).abs()
    kappa_mr = (np.log(2) / hl).replace([np.inf, -np.inf], np.nan)
    reversion_factor = (1.0 - np.exp(-kappa_mr * 30.0)).fillna(0.0).clip(0.0, 1.0)
    expected_mr = (spread - mean).abs() * reversion_factor

    direction = (
        df['direction'].astype(str).str.strip().str.upper()
        if 'direction' in df.columns
        else pd.Series('', index=df.index, dtype=str)
    )
    dir_sign = pd.Series(1.0, index=df.index, dtype=float)
    dir_sign.loc[direction.eq('SELL')] = -1.0
    carry_basis_days = (
        pd.to_numeric(df['carry_basis_days'], errors='coerce')
        if 'carry_basis_days' in df.columns
        else pd.Series(90.0, index=df.index, dtype=float)
    )
    carry_basis_days = carry_basis_days.where(carry_basis_days.gt(0) & np.isfinite(carry_basis_days), 90.0)
    expected_tc = (carry.fillna(0.0) / 100.0) * dir_sign * (30.0 / carry_basis_days)

    expected_move = expected_tc.where(~is_mr, expected_mr)
    edge = expected_move.fillna(0.0)

    # ── Seasonal edge term ─────────────────────────────────────────────────────
    seasonal_edge = pd.Series(0.0, index=df.index, dtype=float)
    if seasonal_data and isinstance(seasonal_data, dict):
        month = int(seasonal_month or _dt.date.today().month)
        month_key = f'm{month}'
        has_stype = 'spread_type' in df.columns
        has_id    = 'ID' in df.columns
        if has_stype and has_id:
            for idx in df.index:
                stype = str(df.at[idx, 'spread_type'])
                inst  = str(df.at[idx, 'ID'])
                sdf   = seasonal_data.get(stype)
                if not isinstance(sdf, pd.DataFrame) or inst not in sdf.index:
                    continue
                if month_key not in sdf.columns:
                    continue
                cell = sdf.at[inst, month_key]
                if not isinstance(cell, dict):
                    continue
                p_val = float(cell.get('p_value', 1.0))
                if p_val >= seasonal_p_threshold:
                    continue
                avg_chg = float(cell.get('avg_chg_bp', 0.0))
                seas_dir = str(cell.get('direction', 'neutral'))
                # Sign the edge by trade direction vs seasonal direction.
                # BUY profits when spread widens (up); SELL profits when spread narrows (down).
                trade_dir = direction.at[idx]
                dir_match = (
                    (trade_dir == 'BUY'  and seas_dir == 'up')
                    or (trade_dir == 'SELL' and seas_dir == 'down')
                )
                signed_edge = abs(avg_chg) if dir_match else -abs(avg_chg)
                seasonal_edge.at[idx] = signed_edge

    df['seasonal_edge_bps'] = seasonal_edge

    # ── Seasonal label (independent of p-value gate) ───────────────────────────
    # Uses consistency + direction alignment only so the label works even when
    # n_years is too small for statistical significance.
    # Labels: 'strong' | 'weak' | 'against' | '' (no data)
    seasonal_label = pd.Series('', index=df.index, dtype=str)
    if seasonal_data and isinstance(seasonal_data, dict):
        month = int(seasonal_month or _dt.date.today().month)
        month_key = f'm{month}'
        if 'spread_type' in df.columns and 'ID' in df.columns:
            for idx in df.index:
                stype = str(df.at[idx, 'spread_type'])
                inst  = str(df.at[idx, 'ID'])
                sdf   = seasonal_data.get(stype)
                if not isinstance(sdf, pd.DataFrame) or inst not in sdf.index:
                    continue
                if month_key not in sdf.columns:
                    continue
                cell = sdf.at[inst, month_key]
                if not isinstance(cell, dict):
                    continue
                cons     = float(cell.get('consistency', 0.0))
                seas_dir = str(cell.get('direction', 'neutral'))
                trade_dir = direction.at[idx]
                tailwind = (
                    (trade_dir == 'BUY'  and seas_dir == 'up')
                    or (trade_dir == 'SELL' and seas_dir == 'down')
                )
                if cons >= 0.75:
                    seasonal_label.at[idx] = 'strong' if tailwind else 'against'
                elif cons >= 0.60:
                    seasonal_label.at[idx] = 'weak' if tailwind else 'against'
    df['seasonal_label'] = seasonal_label

    total_edge = edge + seasonal_edge / 100.0  # seasonal edge is in bp; edge is in price units
    df['edge_preview'] = total_edge
    df['composite_score_preview'] = (total_edge / risk).replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(lower=0.0)

    return df


def compute_unified_edge_vol_score(
    df: pd.DataFrame,
    *,
    mom_window: int = 20,
    mom_k: float = 1.0,
) -> pd.DataFrame:
    """Compute a unified, weightless score across MR and Carry/Trend."""
    from .data import _get_input_dir

    df = df.copy()

    style = (
        df['style'].astype(str).str.strip().str.lower()
        if 'style' in df.columns
        else pd.Series('', index=df.index, dtype=str)
    )
    is_mr = style.eq('meanreversion')

    spread = (
        pd.to_numeric(df['spread'], errors='coerce')
        if 'spread' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )
    mean = (
        pd.to_numeric(df['mean'], errors='coerce')
        if 'mean' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )
    halflife = (
        pd.to_numeric(df['halflife'], errors='coerce')
        if 'halflife' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )
    carry = (
        pd.to_numeric(df['carry_roll'], errors='coerce')
        if 'carry_roll' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )
    vol = (
        pd.to_numeric(df['vol'], errors='coerce').abs()
        if 'vol' in df.columns
        else pd.Series(np.nan, index=df.index, dtype=float)
    )

    risk = vol.replace(0, np.nan)
    fallback_risk = float(risk.median(skipna=True)) if not risk.dropna().empty else 1.0
    if not np.isfinite(fallback_risk) or fallback_risk <= 0:
        fallback_risk = 1.0
    risk = risk.fillna(fallback_risk)

    carry_basis_days = (
        pd.to_numeric(df['carry_basis_days'], errors='coerce')
        if 'carry_basis_days' in df.columns
        else pd.Series(90.0, index=df.index, dtype=float)
    )
    carry_basis_days = carry_basis_days.where(carry_basis_days.gt(0) & np.isfinite(carry_basis_days), 90.0)
    carry_per_day = carry / carry_basis_days
    df['carry_per_day'] = carry_per_day

    mom_window_i = int(mom_window) if mom_window is not None else 20
    if mom_window_i < 1:
        mom_window_i = 1
    try:
        mom_k_f = float(mom_k) if mom_k is not None else 1.0
    except Exception:
        mom_k_f = 1.0

    momentum_per_day = pd.Series(np.nan, index=df.index, dtype=float)
    if 'momentum_per_day' in df.columns:
        momentum_per_day = pd.to_numeric(df['momentum_per_day'], errors='coerce')
    elif 'mom_per_day' in df.columns:
        momentum_per_day = pd.to_numeric(df['mom_per_day'], errors='coerce')
    elif {'spread_type', 'ID'}.issubset(df.columns):
        try:
            from curves.refreshers.alpha import load_historical_spread_series

            dir_input = _get_input_dir()
            df_tc = df.loc[~is_mr, ['spread_type', 'ID']].copy()
            for stype, grp in df_tc.groupby('spread_type'):
                ids = grp['ID'].astype(str).tolist()
                series_map = load_historical_spread_series(
                    str(stype),
                    ids,
                    dir_input=dir_input,
                    lookback_days=max(252, mom_window_i + 5),
                )
                for row_idx, cid in grp['ID'].astype(str).items():
                    s = series_map.get(f"{stype}|{cid}")
                    if isinstance(s, pd.Series) and len(s) > mom_window_i:
                        try:
                            mom_val = float(pd.to_numeric(s, errors='coerce').diff(mom_window_i).dropna().iloc[-1]) / float(mom_window_i)
                            momentum_per_day.at[row_idx] = mom_val
                        except Exception:
                            continue
        except Exception:
            pass

    df['momentum_per_day'] = momentum_per_day

    direction_in = (
        df['direction'].astype(str).str.strip().str.upper()
        if 'direction' in df.columns
        else pd.Series('', index=df.index, dtype=str)
    )

    z = pd.to_numeric(df['Zscore'], errors='coerce') if 'Zscore' in df.columns else pd.Series(np.nan, index=df.index)
    mr_dir = pd.Series('SELL', index=df.index, dtype=str)
    mr_dir.loc[z.gt(0)] = 'BUY'

    tc_dir = direction_in.copy()
    mom = momentum_per_day
    tc_dir = tc_dir.where(~(tc_dir.eq('') & mom.gt(0)), 'BUY')
    tc_dir = tc_dir.where(~(tc_dir.eq('') & mom.lt(0)), 'SELL')

    direction_score = tc_dir.where(~is_mr, mr_dir)
    df['direction_score'] = direction_score

    dir_sign = pd.Series(1.0, index=df.index, dtype=float)
    dir_sign.loc[direction_score.eq('SELL')] = -1.0
    df['dir_sign_score'] = dir_sign

    hl = halflife.replace(0, np.nan).abs()
    mr_reversion_pnl_per_day = ((spread - mean) / hl).replace([np.inf, -np.inf], np.nan)
    expected_mr = (dir_sign * mr_reversion_pnl_per_day).fillna(0.0) + (carry_per_day.fillna(0.0) * dir_sign)

    tc_raw = carry_per_day.fillna(0.0) + (mom_k_f * momentum_per_day.fillna(0.0))

    trend_confirm = pd.Series(1.0, index=df.index, dtype=float)
    has_mom = momentum_per_day.notna() & (momentum_per_day.abs() > 0)
    trend_confirm.loc[has_mom] = (momentum_per_day.loc[has_mom] * dir_sign.loc[has_mom] > 0).astype(float)
    df['trend_confirm'] = trend_confirm

    expected_tc = tc_raw * dir_sign * trend_confirm

    expected_move_per_day = expected_tc.where(~is_mr, expected_mr)
    df['expected_move_per_day'] = expected_move_per_day

    edge = expected_move_per_day.fillna(0.0)
    df['edge'] = edge
    df['risk'] = risk
    df['composite_score'] = (edge / risk).replace([np.inf, -np.inf], np.nan).fillna(0.0).clip(lower=0.0)
    return df


def select_diversified_trades(
    candidates: List[Dict],
    max_trades: int = 10,
) -> List[Dict]:
    """Select diversified trades using greedy low-correlation selection."""
    if not candidates or len(candidates) == 0:
        return []

    df = pd.DataFrame(candidates)

    df = df[
        (df.get('score', pd.Series([0] * len(df))) > 0) &
        (df.get('vol', pd.Series([np.nan] * len(df))).notna()) &
        (df.get('Zscore', pd.Series([np.nan] * len(df))).notna())
    ].copy()

    if len(df) == 0:
        return []

    score_col = 'score'
    if score_col in df.columns:
        df = df.sort_values(score_col, ascending=False)

    selected = []
    seen_types = set()

    for _, row in df.iterrows():
        if len(selected) >= max_trades:
            break
        spread_type = row.get('spread_type', '')
        if spread_type not in seen_types:
            selected.append(row.to_dict())
            seen_types.add(spread_type)

    for _, row in df.iterrows():
        if len(selected) >= max_trades:
            break
        if row.to_dict() not in selected:
            selected.append(row.to_dict())

    return selected[:max_trades]


def build_default_category_portfolio(
    spread_type: str,
    *,
    min_history_days: int = 1200,
    zscore_min_abs: float = 0.0,
) -> List[Dict[str, Any]]:
    """Build a static risk-parity book across every long-history instrument in
    one spread-type category, direction taken from each instrument's current
    z-score sign.

    Unlike the Scan/Score workflow (``curves.refreshers.alpha_candidates``),
    which is a threshold-gated *opportunity* list that changes day to day as
    spreads cross ``zscore_threshold``, this is a fixed universe: every
    instrument in the category with enough price history to backtest gets a
    risk-parity weight and a BUY/SELL tag, so the resulting book is stable and
    usable as a standing default portfolio (e.g. "Curve & Cross-Asset
    Spreads") rather than requiring the user to run a scan first.

    Direction convention matches ``compute_unified_edge_vol_score``'s
    ``mr_dir``: these are mean-reverting spreads, so a positive z-score (rich)
    is faded (SELL) and a negative z-score (cheap) is bought (BUY).

    Returns a list of ``{ID, spread_type, direction, style, weight, Zscore,
    score}`` records in the same shape ``alpha-optimized-weights`` stores, so
    it can be fed directly into the portfolio backtest.
    """
    df = _default_category_frame(spread_type, min_history_days=min_history_days, zscore_min_abs=zscore_min_abs)
    return _risk_parity_records(df) if df is not None else []


def build_default_pooled_portfolio(
    min_history_by_type: Dict[str, int],
    *,
    zscore_min_abs: float = 0.0,
) -> List[Dict[str, Any]]:
    """Core (TenorSpread) + Swap (SwapSpread) default universes in ONE risk-parity pool.

    Same allocation as the live Candidates / Portfolio Optimization book: every trade goes into a single
    ``_compute_risk_parity_weights`` call, so the SwapSpread names share ALPHA_SLEEVE_RISK_BUDGET (20%)
    and the cross-trade correlations between core and swap names are in the covariance -- instead of
    risk-parity inside each book and a book-level scale afterwards. ``min_history_by_type`` keeps each
    type's own history rule (swap history starts 2022, so it cannot meet the core's 1200 rows).
    """
    frames = [f for f in (_default_category_frame(st, min_history_days=n, zscore_min_abs=zscore_min_abs)
                          for st, n in min_history_by_type.items()) if f is not None]
    if not frames:
        return []
    return _risk_parity_records(pd.concat(frames, ignore_index=True))


def _default_category_frame(spread_type: str, *, min_history_days: int,
                            zscore_min_abs: float) -> Optional[pd.DataFrame]:
    """One spread type's default universe with direction / carry / score set, before any weighting."""
    from .data import load_spread_data, has_7y_leg

    snap = load_spread_data(spread_type)
    if snap is None or snap.empty:
        return None

    ts = load_spread_timeseries(spread_type)
    if ts is None or ts.empty:
        return None

    long_hist = {
        c for c in ts.columns
        if pd.to_numeric(ts[c], errors='coerce').dropna().shape[0] >= min_history_days
    }
    # 7y is not traded: drop any spread with a 7s leg (CGB-5s7s10s, ...).
    universe = [i for i in snap.index if i in long_hist and not has_7y_leg(i)]
    from settings.liquidity import is_tradable
    universe = [i for i in universe if is_tradable(spread_type, i)]   # e.g. CDB 20y/30y legs are not traded
    if spread_type == 'SwapSpread':
        # Only names whose every leg has a reliable two-way market (Repo7d 3m-5y, Shi3M 1y/5y, Basis-1y/5y);
        # the rest are rebalancing instruments, not spread trades (user 2026-12-02).
        from curves.refreshers.alpha_candidates import is_swapspread_liquid
        universe = [i for i in universe if is_swapspread_liquid(i)]
    from settings.universe import filter_alpha_instruments
    universe = filter_alpha_instruments(universe)       # tradable universe switch (settings.universe)
    if not universe:
        return None

    df = snap.loc[universe].copy()
    df['ID'] = df.index.astype(str)
    df['spread_type'] = spread_type
    df['style'] = 'meanreversion'

    z = pd.to_numeric(df.get('Zscore'), errors='coerce')
    df = df[z.notna() & (z.abs() >= float(zscore_min_abs))].copy()
    if df.empty:
        return None
    z = pd.to_numeric(df['Zscore'], errors='coerce')

    direction = pd.Series('BUY', index=df.index, dtype=str)
    direction.loc[z.gt(0)] = 'SELL'
    df['direction'] = direction

    # carry_roll is stored BUY-side; flip for SELL legs to match the
    # convention the rest of the alpha pipeline uses (see run_scoring).
    if 'carry_roll' in df.columns:
        carry = pd.to_numeric(df['carry_roll'], errors='coerce')
        df['carry_roll'] = carry.where(direction.eq('BUY'), -carry)

    # A neutral positive score: this book is not scan-ranked, every member
    # is included by construction, so score only needs to be > 0 to survive
    # the downstream "score > 0" filters that assume a scanned candidate list.
    df['score'] = z.abs().clip(lower=0.01)
    return df


def _risk_parity_records(df: pd.DataFrame) -> List[Dict[str, Any]]:
    """Risk-parity weights (with the sleeve budget) over the rows of ``df``, as backtest records."""
    df = df.reset_index(drop=True)
    weights_dict, risk_contrib, _vol = _compute_risk_parity_weights(df)
    df['weight'] = df['ID'].map(weights_dict).fillna(1.0 / len(df))
    df['risk_contribution'] = df['ID'].map(dict(zip(weights_dict.keys(), risk_contrib))).fillna(0.0)

    keep_cols = ['ID', 'spread_type', 'direction', 'style', 'weight',
                 'Zscore', 'score', 'risk_contribution', 'carry_roll', 'vol']
    keep_cols = [c for c in keep_cols if c in df.columns]
    return df[keep_cols].sort_values('weight', ascending=False).to_dict('records')
