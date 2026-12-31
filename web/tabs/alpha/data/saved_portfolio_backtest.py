# -*- coding: utf-8 -*-
"""Persisted portfolio-level backtest result, for combining with the beta book.

Written by the Portfolio Backtest panel's "Save Result" action. Distinct from
``saved_state.py`` (per-instrument params/regime, read back into every
portfolio run) -- this is the *output* of one portfolio run: the combined
daily equity curve plus the instrument/weight snapshot that produced it, so a
later beta+alpha combination reads a fixed, known result instead of
recomputing (expensive: a full risk-parity + per-instrument backtest sweep)
or silently picking up whatever the live snapshot contains that day.

Schema (single pickle, ``DIR_ALPHA_PARAMS / 'alpha_portfolio_backtest.pkl'``):
    {
        'asof': pd.Timestamp,           # when this result was saved
        'portfolio_source': str,        # 'client' | 'default_tenor_spread'
        'equity_ts': pd.Series,         # daily cumulative PnL, bp, DatetimeIndex
        'sharpe': float,
        'total_pnl_bp': float,
        'max_drawdown_bp': float,
        'total_return_pct': float,      # bp/100 -- the curve is already DV01-
        'max_drawdown_pct': float,      # scaled, so 100bp = 1% of notional
        'roa_annual_pct': float,        # mean daily PnL x 252, in %
        'roe_annual_pct': Optional[float],       # roa_annual_pct / margin_ratio_per_notional
        'margin_ratio_per_notional': float,      # DV01-proxy margin, see estimate_margin_mm
        'instruments': list[dict],      # [{ID, spread_type, direction, weight, ...}]
        'lookback_days': int,
        'gross_notional_mm': float,     # N the run's P&L is sized on (bp/1e4 x N = MM); NaN if unknown
    }

The two default alpha books are saved separately -- ``default_tenor_spread`` (Core) to
``alpha_portfolio_backtest_core.pkl`` and ``default_swap_spread`` (Swap) to
``alpha_portfolio_backtest_swap.pkl`` -- and ``load_portfolio_backtest_result`` returns their
notional-weighted combination (the alpha book = core + swap). Any other source (a client
portfolio) keeps the legacy single file. Saving one book never overwrites the other.
"""

from __future__ import annotations

import pickle
from typing import Any, Optional

import pandas as pd

from .io import _get_input_dir, _load_pickle_cached

_RESULT_FILENAME = 'alpha_portfolio_backtest.pkl'


def _result_path():
    try:
        from settings.paths import account_path
        base = account_path('alpha_params')   # saved results are per account; saved parameters are shared
    except ImportError:
        base = _get_input_dir() / 'alpha_params'
    base.mkdir(parents=True, exist_ok=True)
    return base / _RESULT_FILENAME


_COMPONENT_FILES = {
    'default_tenor_spread': 'alpha_portfolio_backtest_core.pkl',
    'default_swap_spread': 'alpha_portfolio_backtest_swap.pkl',
    # Core + Swap in one risk-parity pool (same allocation as live); when saved it IS the alpha book.
    'default_alpha_pooled': 'alpha_portfolio_backtest_pooled.pkl',
    # Own file so saving a Bond-Curve run never overwrites the legacy file; not part of the Core+Swap combination.
    'default_bond_curve': 'alpha_portfolio_backtest_bondcurve.pkl',
}


def _result_path_for(portfolio_source: str):
    legacy = _result_path()
    name = _COMPONENT_FILES.get(portfolio_source)
    return legacy.with_name(name) if name else legacy


def save_portfolio_backtest_result(
    portfolio_source: str,
    equity_ts: pd.Series,
    sharpe: float,
    total_pnl_bp: float,
    max_drawdown_bp: float,
    instruments: list[dict],
    lookback_days: int,
    total_return_pct: float = float('nan'),
    max_drawdown_pct: float = float('nan'),
    roa_annual_pct: float = float('nan'),
    roe_annual_pct: Optional[float] = None,
    margin_ratio_per_notional: float = float('nan'),
    gross_notional_mm: float = float('nan'),
) -> None:
    """Persist one portfolio backtest run's result, overwriting any prior save."""
    payload = {
        'asof': pd.Timestamp.now().normalize(),
        'portfolio_source': portfolio_source,
        'equity_ts': equity_ts.copy(),
        'sharpe': float(sharpe),
        'total_pnl_bp': float(total_pnl_bp),
        'max_drawdown_bp': float(max_drawdown_bp),
        'total_return_pct': float(total_return_pct),
        'max_drawdown_pct': float(max_drawdown_pct),
        'roa_annual_pct': float(roa_annual_pct),
        'roe_annual_pct': float(roe_annual_pct) if roe_annual_pct is not None else None,
        'margin_ratio_per_notional': float(margin_ratio_per_notional),
        'instruments': list(instruments),
        'lookback_days': int(lookback_days),
        'gross_notional_mm': float(gross_notional_mm) if gross_notional_mm is not None else float('nan'),
        'universe': _current_universe(),
    }
    with open(_result_path_for(portfolio_source), 'wb') as f:
        pickle.dump(payload, f, protocol=pickle.HIGHEST_PROTOCOL)


def _current_universe() -> str:
    from settings.universe import current_universe
    return current_universe()


def _load_one(path) -> Optional[dict]:
    """A saved result, or None when missing or saved under another tradable universe
    (settings.universe; saves from before 2026-12-23 count as 'full')."""
    data = _load_pickle_cached(path)
    if not (isinstance(data, dict) and 'equity_ts' in data):
        return None
    return data if (data.get('universe') or 'full') == _current_universe() else None


def _universe_has_swaps() -> bool:
    """False when the tradable universe has no swap book (the alpha book is then core only)."""
    from settings.universe import alpha_has_swap_book
    return alpha_has_swap_book()


def _swap_risk_scale(core: dict, swap: dict, n_c: float, n_s: float) -> tuple[float, float]:
    """Factor k on the swap book's saved notional so swap takes its ALPHA_SLEEVE_RISK_BUDGET share of risk.

    Same rule the live allocation uses (scoring._sleeve_target_rc: swap's share of risk contribution,
    with correlation), measured on the realised daily P&L of the two saved backtests where both trade.
    Without it the combination was weighted by whatever margin each book happened to be saved on
    (2026-12-24: 2,000 MM each, so swap took ~69% of the risk while the Candidates book gives it 20%).
    Returns (k, realised swap risk share before scaling); k = 1 when there is too little overlap.
    """
    import numpy as np
    from web.tabs.alpha.scoring import ALPHA_SLEEVE_RISK_BUDGET

    budget = float(ALPHA_SLEEVE_RISK_BUDGET.get('SwapSpread', 0.0))
    daily = []
    for res, n in ((core, n_c), (swap, n_s)):
        e = res['equity_ts'].copy()
        e.index = pd.to_datetime(e.index)
        daily.append(e.sort_index().diff().dropna() * n)
    idx = daily[0].index.intersection(daily[1].index)
    if not 0.0 < budget < 1.0 or len(idx) < 60:
        return 1.0, float('nan')
    pc, ps = daily[0].reindex(idx), daily[1].reindex(idx)
    vc2, vs2, cov = float(pc.var()), float(ps.var()), float(pc.cov(ps))
    if vc2 <= 0 or vs2 <= 0:
        return 1.0, float('nan')

    def share(k: float) -> float:          # swap's risk contribution share at scale k
        rc_s = k * k * vs2 + k * cov
        return rc_s / (vc2 + 2.0 * k * cov + k * k * vs2)

    lo, hi = 1e-6, 1e3                     # share rises with k for any |corr| < 1
    for _ in range(100):
        mid = (lo * hi) ** 0.5
        lo, hi = (mid, hi) if share(mid) < budget else (lo, mid)
    return (lo * hi) ** 0.5, share(1.0)


def _combine_components(core: dict, swap: dict) -> Optional[dict]:
    """Alpha book = core + swap, each on its own notional N (bp/1e4 x N = MM).

    The swap book's saved notional is first rescaled (``_swap_risk_scale``) so swap carries the same
    20% risk budget the live Candidates allocation gives it; N_swap below is that scaled notional.
    Combined bp is on N_core + N_swap: eq = (eq_core x N_core + eq_swap x N_swap) / N_total, and each
    instrument weight is rescaled by its book's notional share so the weights still sum to 1 (the
    margin-ratio estimate downstream depends on that). Cumulative curves are aligned on the union of
    dates -- 0 before a book's first day, flat after its last.
    """
    import numpy as np

    n_c = float(core.get('gross_notional_mm', float('nan')))
    n_s = float(swap.get('gross_notional_mm', float('nan')))
    if not (np.isfinite(n_c) and np.isfinite(n_s) and n_c > 0 and n_s > 0):
        return None
    n_s_saved = n_s
    swap_scale, swap_share_saved = _swap_risk_scale(core, swap, n_c, n_s)
    n_s = n_s * swap_scale
    n_t = n_c + n_s
    eqs = []
    for res in (core, swap):
        e = res['equity_ts'].copy()
        e.index = pd.to_datetime(e.index)
        eqs.append(e.sort_index())
    idx = eqs[0].index.union(eqs[1].index)
    eq = sum(e.reindex(idx).ffill().fillna(0.0) * n for e, n in zip(eqs, (n_c, n_s))) / n_t

    daily = eq.diff().fillna(0.0)
    std = float(daily.std())
    sharpe = float(daily.mean() / std * np.sqrt(252)) if std > 0 else 0.0
    mdd = float((np.maximum.accumulate(eq.values) - eq.values).max())
    total = float(eq.iloc[-1])
    roa = float(daily.mean() * 252.0) / 100.0

    instruments = []
    for res, n in ((core, n_c), (swap, n_s)):
        for inst in res.get('instruments') or []:
            d = dict(inst)
            d['weight'] = float(inst.get('weight') or 0.0) * n / n_t
            instruments.append(d)
    # Margin per unit of combined notional: notional-weighted mean of each book's own ratio.
    ratios = [(r.get('margin_ratio_per_notional'), n) for r, n in ((core, n_c), (swap, n_s))]
    mr = (sum(float(m) * n for m, n in ratios if m is not None and np.isfinite(m)) / n_t
          if all(m is not None and np.isfinite(m) for m, _ in ratios) else float('nan'))
    return {
        'asof': max(core.get('asof'), swap.get('asof')),
        'portfolio_source': 'default_tenor_spread+default_swap_spread',
        'equity_ts': eq,
        'sharpe': sharpe,
        'total_pnl_bp': total,
        'max_drawdown_bp': mdd,
        'total_return_pct': total / 100.0,
        'max_drawdown_pct': mdd / 100.0,
        'roa_annual_pct': roa,
        'roe_annual_pct': (roa / mr) if np.isfinite(mr) and mr > 0 else None,
        'margin_ratio_per_notional': mr,
        'instruments': instruments,
        'lookback_days': max(int(core.get('lookback_days', 0)), int(swap.get('lookback_days', 0))),
        'gross_notional_mm': n_t,
        'components': {'core': {'notional_mm': n_c, 'sharpe': core.get('sharpe'), 'asof': core.get('asof')},
                       'swap': {'notional_mm': n_s, 'sharpe': swap.get('sharpe'), 'asof': swap.get('asof'),
                                'saved_notional_mm': n_s_saved, 'risk_scale': swap_scale,
                                'risk_share_saved': swap_share_saved}},
    }


def load_portfolio_backtest_result() -> Optional[dict]:
    """Return the saved alpha-book backtest: the pooled Core + Swap run when saved, else core + swap combined.

    The pooled run (source 'default_alpha_pooled') sizes every trade in one risk-parity pool, as the live
    Candidates allocation does, so it is preferred over stitching the two separately saved books together.

    With only one default book saved (or either missing its notional) that book is returned alone and
    ``missing`` names what is absent, so callers can warn instead of silently showing half a book.
    The legacy single file (client portfolios, or saves from before the split) is the fallback.
    """
    pooled = _load_one(_result_path_for('default_alpha_pooled'))
    if pooled is not None:
        return pooled
    core = _load_one(_result_path_for('default_tenor_spread'))
    swap = _load_one(_result_path_for('default_swap_spread'))
    legacy = _load_one(_result_path())
    # A legacy file written by a default book before the split stands in for that book's own file.
    if legacy is not None:
        src = legacy.get('portfolio_source')
        if src == 'default_tenor_spread' and core is None:
            core = legacy
        elif src == 'default_swap_spread' and swap is None:
            swap = legacy
    if core is not None and swap is not None:
        combined = _combine_components(core, swap)
        if combined is not None:
            return combined
        # Notional missing on a component (saved before this change): can't weight them.
        out = dict(max((core, swap), key=lambda r: r.get('asof')))
        out['missing'] = 'notional_mm: re-save both books so core and swap can be combined'
        return out
    one = core or swap
    if one is not None:
        out = dict(one)
        if not (core is not None and swap is None and not _universe_has_swaps()):
            out['missing'] = 'swap' if core is not None else 'core'
        return out
    return legacy
