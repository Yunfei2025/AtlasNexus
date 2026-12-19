# -*- coding: utf-8 -*-
"""Execution-cost buckets for the Alpha backtest (Phase 2 of docs/plans/alpha_judgement_to_rules.md).

The Alpha portfolio backtest used to charge no transaction cost. Every package now pays half the leg bid-offer
on each side (entry and exit), by liquidity bucket, summed over its legs by absolute weight.

Figures are rough and meant to be edited (user 2026-12-02): liquid 0.25bp is the user's quoted bid-offer for
deep markets (CGB/CDB benchmarks, LGB, NCD, FR007-based Repo7d swaps); medium and thin are placeholders.
Units: bid-offer in yield bp. The engine turns it into P&L units with the instrument's duration multiplier.

Bucket assignment is static per leg for now (benchmark tenors liquid, off-benchmark or long CDB tenors worse).
Step 2 of the plan replaces it with a point-in-time turnover rule for the CGB/CDB legs, where the database has
daily volume (TBond/CBond px 'Volume').
"""
from __future__ import annotations

import re
from typing import List, Optional, Tuple

# Full bid-offer, yield bp, per bucket.
BID_OFFER_BP = {'liquid': 0.25, 'medium': 0.50, 'thin': 1.00}
_RANK = {'liquid': 0, 'medium': 1, 'thin': 2, 'na': 3}   # 'na' = not traded at all

# Benchmark tenors with a deep market, in years.
_CGB_LIQUID_Y = {1, 2, 5, 10, 30}
_CDB_LIQUID_Y = {1, 2, 5, 10}
_CDB_NOT_TRADED_Y = {20, 30}    # user 2026-12-02: CDB 20y/30y are not traded -> any spread with such a leg is out
_SWAP_TENORS_REPO7D = {'3m', '6m', '9m', '1y', '2y', '5y'}   # 7y/10y not tradable as spread legs (user 2026-12-02)
_SWAP_TENORS_BASIS_MEDIUM = {'1y', '5y'}

# Point-in-time rule (user 2026-12-02): benchmark-bond turnover, 亿 yuan per day, trailing median.
TURNOVER_LIQUID_MIN = 50.0
TURNOVER_MEDIUM_MIN = 15.0
_SWAP_TENORS_SHI3M_LIQUID = {'1y', '5y'}

# Track A OFR{k}OTR-* and Track B <bond>-HDG packages, weights 1,1; yield bp per side.
OFROTR_SIDE_COST_BP = 0.25   # user 2026-12-19: full bid-offer ~0.25bp even for the less liquid leg -> 0.5*0.25 + 0.5*0.25

_TOKEN = re.compile(r'(\d+)\s*([my])', re.IGNORECASE)
_PREFIXES = ('CDBCGB', 'LGBCGB', 'MTNCGB', 'NCDRepo7d', 'CGBRepo7d', 'CDB', 'CGB', 'Repo7d', 'Shi3M', 'Basis')


def _parse(instrument: str) -> Tuple[Optional[str], List[Tuple[int, str]]]:
    """('CGB', [(2,'y'), (5,'y')]) for 'CGB-2s5s'; tenors as (n, unit)."""
    name = str(instrument).strip()
    head, _, tail = name.partition('-')
    prefix = next((p for p in _PREFIXES if p.lower() == head.lower()), None)
    # '2s5s' / '2s5s10s' style tokens use 's' for years; swap names use 'y'/'m'.
    if re.search(r'\d+s', tail, re.IGNORECASE) and not re.search(r'\d+[my]', tail, re.IGNORECASE):
        toks = [(int(n), 'y') for n in re.findall(r'(\d+)s', tail, re.IGNORECASE)]
    else:
        toks = [(int(n), u.lower()) for n, u in _TOKEN.findall(tail)]
    return prefix, toks


def leg_weights(n_tenors: int) -> List[float]:
    """Absolute DV01-neutral-ish leg weights: slope 1,1; fly 1,2,1; single-tenor or cross-asset pair 1,1."""
    if n_tenors >= 3:
        return [1.0, 2.0, 1.0][:n_tenors] + [1.0] * max(0, n_tenors - 3)
    return [1.0, 1.0]


def _bucket_cgb(years: int) -> str:
    return 'liquid' if years in _CGB_LIQUID_Y else 'medium'


def _bucket_cdb(years: int) -> str:
    if years in _CDB_LIQUID_Y:
        return 'liquid'
    return 'na' if years in _CDB_NOT_TRADED_Y else 'medium'


def _swap_bucket(prefix: str, tok: str) -> str:
    p = prefix.lower()
    if p == 'repo7d':
        return 'liquid' if tok in _SWAP_TENORS_REPO7D else 'thin'
    if p == 'shi3m':
        return 'liquid' if tok in _SWAP_TENORS_SHI3M_LIQUID else 'thin'   # Shi3M 1y/5y liquid (user 2026-12-02)
    return 'thin'


def leg_buckets(spread_type: str, instrument: str) -> List[str]:
    """Liquidity bucket of every leg of a package, in leg order (length = len(leg_weights))."""
    prefix, toks = _parse(instrument)
    if prefix is None or not toks:
        return ['medium', 'medium']
    p = prefix.lower()
    tokstr = [f'{n}{u}' for n, u in toks]
    yrs = [n if u == 'y' else 0 for n, u in toks]
    if p == 'cgb':
        return [_bucket_cgb(y) for y in yrs]
    if p == 'cdb':
        return [_bucket_cdb(y) for y in yrs]
    if p == 'cdbcgb':            # CDB x-year vs CGB x-year
        return [_bucket_cdb(yrs[0]), _bucket_cgb(yrs[0])]
    if p == 'lgbcgb':            # LGB leg: deep market (user 2026-12-02)
        return ['liquid', _bucket_cgb(yrs[0])]
    if p == 'mtncgb':            # MTN regime changed; kept conservative until reviewed
        return ['medium', _bucket_cgb(yrs[0])]
    if p == 'ncdrepo7d':         # NCD deep (user), Repo7d swap leg
        return ['liquid', _swap_bucket('Repo7d', tokstr[0])]
    if p == 'cgbrepo7d':
        return [_bucket_cgb(yrs[0]), _swap_bucket('Repo7d', tokstr[0])]
    if p in ('repo7d', 'shi3m'):
        return [_swap_bucket(p, t) for t in tokstr]
    if p == 'basis':             # Basis-1y/5y eligible (user 2026-12-02), kept medium (Shi3M 1y/5y are now liquid)
        return ['medium' if t in _SWAP_TENORS_BASIS_MEDIUM else 'thin' for t in tokstr]
    return ['thin'] * len(toks)  # Basis-*, unknown swap-like names


def is_tradable(spread_type: str, instrument: str) -> bool:
    """False if any leg is a tenor we do not trade (CDB 20y/30y)."""
    return 'na' not in leg_buckets(spread_type, instrument)


def liquidity_bucket(spread_type: str, instrument: str) -> str:
    """Worst leg bucket of the package."""
    return max(leg_buckets(spread_type, instrument), key=lambda b: _RANK[b])


def side_cost_bp(spread_type: str, instrument: str) -> float:
    """Execution cost per side in yield-bp units: sum over legs of weight x half bid-offer."""
    if spread_type in ('TBondCurve', 'CBondCurve') and re.match(r'^(OFR\d+OTR-|\d+\.[A-Z]+-HDG$)', str(instrument)):
        return OFROTR_SIDE_COST_BP
    if spread_type not in ('TenorSpread', 'SwapSpread'):
        return 0.0
    buckets = [b if b in BID_OFFER_BP else 'thin' for b in leg_buckets(spread_type, instrument)]
    w = leg_weights(len(buckets))
    if len(w) != len(buckets):                       # fly: weights follow the tenor tokens
        w = (w + [1.0] * len(buckets))[:len(buckets)]
    return float(sum(wi * 0.5 * BID_OFFER_BP[b] for wi, b in zip(w, buckets)))


class ShortCapConfig:
    """Portfolio-level caps on SHORT positions by real bond code, checked on the whole book (Beta + Alpha, Track A
    OTR shorts and Track B hedge shorts, netted per bond) - not per strategy. Placeholders, meant to be edited
    (user 2026-12-19: the cap belongs at portfolio level). Reported as Tickets alerts; nothing is resized."""
    MAX_PCT_OF_BALANCE = 0.5     # short face as % of the bond's outstanding balance (borrow is the real limit)
    MAX_SHARE_OF_SHORT = 40.0    # one bond's % of the book's total short face (concentration)
    MIN_BOOK_SHORT_MM = 100.0    # share rule only applies once total short face is at least this (MM)
    AMBER_AT = 0.8               # amber from this fraction of a cap, red above it
