# -*- coding: utf-8 -*-
"""Tradable universe switch, shared by the beta and alpha books (user, 2026-12-23).

``TRADABLE_UNIVERSE`` names one entry of ``UNIVERSES``. 'full' is the whole book (no restriction).
'lgb_long_end' trades only LGB 10Y and 30Y: LGB 1Y/3Y/5Y yield below FR007 funding most days.

Beta ('beta_assets', 'beta_factors'): the factor pool is cut to ``beta_factors`` (the CN rates factors and
the LGB credit factors; curvature is left out because two tenors cannot express it), and every factor's
mimicking portfolio is re-expressed on ``beta_assets`` by moving each tenor's DV01 to the nearest allowed
tenors (linear in maturity between them, all of it to the nearest one outside them; see
``project_tenor_weights``). The assets are held outright, so their P&L carries the CGB rates move as
well as the LGB spread. Credit is long-only (``RiskModelConfig.CREDIT_LONG_ONLY``), so a day whose net
signal is short holds nothing.

Alpha ('alpha_instruments'): only these spread names enter the default books and the client portfolio.
LGBCGB-10y / LGBCGB-30y are long LGB vs short CGB (LGB cannot be shorted, so they are BUY-only).

The backtests read this same setting, and saved results record it: a saved beta result from another
universe is not spliced onto, and a saved alpha book from another universe is not combined.
Change the universe -> re-run (and re-save) the beta and alpha backtests.
"""

from __future__ import annotations

import os
from typing import Dict, Iterable, List, Optional

UNIVERSES: Dict[str, dict] = {
    'full': {
        'label': 'Full book',
        'beta_assets': None,
        'beta_factors': None,
        'alpha_instruments': None,
        'alpha_swap_book': True,
    },
    'lgb_long_end': {
        'label': 'LGB 10Y / 30Y only',
        'beta_assets': ('LGB10Y', 'LGB30Y'),
        'beta_factors': ('IRDL.CN', 'IRSL.CN', 'CRDL.LGB', 'CRSL.LGB'),
        'alpha_instruments': ('LGBCGB-10y', 'LGBCGB-30y'),
        'alpha_swap_book': False,      # no SwapSpread name: the alpha book is the core book alone
    },
}

# The switch. The environment variable FI_TRADABLE_UNIVERSE overrides it (e.g. for a one-off backtest).
TRADABLE_UNIVERSE = 'full'

# Illiquid instruments never traded, in EVERY universe (user, 2026-12-23): LGB is traded only at 10Y/30Y.
# Beta: these assets leave the pool and each factor that used them is re-expressed on the remaining
# assets of its curve by maturity (LGB level/slope -> LGB10Y/30Y; LGB curvature, which two tenors cannot
# express, is not replicable and is left out of the default pool). Alpha: these names never enter a book.
BETA_EXCLUDED_ASSETS = ('LGB1Y', 'LGB3Y', 'LGB5Y')
ALPHA_EXCLUDED_INSTRUMENTS = ('LGBCGB-5y',)


def current_universe() -> str:
    name = os.environ.get('FI_TRADABLE_UNIVERSE') or TRADABLE_UNIVERSE
    if name not in UNIVERSES:
        raise ValueError(f"Unknown tradable universe {name!r}; choose one of {sorted(UNIVERSES)}")
    return name


def universe_label(name: Optional[str] = None) -> str:
    return UNIVERSES[name or current_universe()]['label']


def _spec(key: str):
    return UNIVERSES[current_universe()][key]


def beta_allowed_assets() -> Optional[tuple]:
    """Asset names the beta book may hold, or None for no restriction."""
    return _spec('beta_assets')


def beta_excluded_assets() -> tuple:
    """Assets the beta book never holds, whatever the universe."""
    return tuple(BETA_EXCLUDED_ASSETS)


def filter_beta_factors(factors: Iterable[str]) -> List[str]:
    allowed = _spec('beta_factors')
    return [f for f in factors if allowed is None or f in allowed]


def filter_alpha_instruments(names: Iterable[str]) -> List[str]:
    return [n for n in names if alpha_instrument_allowed(n)]


def alpha_has_swap_book() -> bool:
    return bool(_spec('alpha_swap_book'))


def alpha_instrument_allowed(name) -> bool:
    if str(name) in ALPHA_EXCLUDED_INSTRUMENTS:
        return False
    allowed = _spec('alpha_instruments')
    return allowed is None or str(name) in allowed


def project_tenor_weights(weights_by_tenor: Dict[float, float], target_tenors: Iterable[float]) -> Dict[float, float]:
    """Move DV01 weights from any tenor onto ``target_tenors``: linear in maturity between the two
    neighbouring targets, all of it to the nearest target outside their range. Totals are preserved,
    so a level factor stays a level factor and a slope factor becomes the steepener between the
    targets."""
    targets = sorted(float(t) for t in target_tenors)
    out = {t: 0.0 for t in targets}
    for t, w in weights_by_tenor.items():
        t = float(t)
        if t <= targets[0]:
            out[targets[0]] += w
        elif t >= targets[-1]:
            out[targets[-1]] += w
        else:
            for lo, hi in zip(targets, targets[1:]):
                if lo <= t <= hi:
                    a = (t - lo) / (hi - lo)
                    out[lo] += w * (1 - a)
                    out[hi] += w * a
                    break
    return out
