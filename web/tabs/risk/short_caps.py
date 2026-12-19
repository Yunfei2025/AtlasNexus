# -*- coding: utf-8 -*-
"""Portfolio-level short caps (Tickets > Alerts).

Whole-book check on net short face per real bond code (``phys``: signed MM, Beta + Alpha netted, so an OTR that is
short in one Track A pair and long in a Track B hedge nets before it is tested). Two rules, caps in
``settings.liquidity.ShortCapConfig``:
  * short face as % of the bond's outstanding balance;
  * a bond's share of the book's total short face.
Report only: it flags, it does not resize or reject trades.
"""
from __future__ import annotations

from typing import Dict, List, Mapping, Optional, Tuple

from settings.liquidity import ShortCapConfig as C

_MM_PER_YI = 100.0   # balance is stored in 亿 (100mm CNY); positions are in MM


def _level(used: float, cap: float) -> Optional[str]:
    if cap <= 0 or used <= 0:
        return None
    r = used / cap
    return 'red' if r > 1.0 else ('amber' if r >= C.AMBER_AT else None)


def short_cap_alerts(phys: Mapping[str, float], balance_yi: Mapping[str, float],
                     min_mm: float = 0.0) -> List[Tuple[str, str]]:
    """[(level, text)] for bonds near or over a cap. ``balance_yi``: code -> outstanding balance in 亿."""
    shorts: Dict[str, float] = {c: -float(v) for c, v in phys.items() if v is not None and -float(v) > max(min_mm, 1e-9)}
    total = sum(shorts.values())
    out: List[Tuple[str, str]] = []
    for code, s in sorted(shorts.items(), key=lambda kv: -kv[1]):
        bal = balance_yi.get(code)
        if bal is not None and bal == bal and bal > 0:
            pct = 100.0 * s / (bal * _MM_PER_YI)
            lv = _level(pct, C.MAX_PCT_OF_BALANCE)
            if lv:
                out.append((lv, f"short cap: {code} short {s:g}MM is {pct:.2f}% of its {bal:g}亿 balance "
                                f"(cap {C.MAX_PCT_OF_BALANCE:g}%)"))
        if total >= C.MIN_BOOK_SHORT_MM:
            share = 100.0 * s / total
            lv = _level(share, C.MAX_SHARE_OF_SHORT)
            if lv:
                out.append((lv, f"short cap: {code} is {share:.0f}% of the book's {total:g}MM total short "
                                f"(cap {C.MAX_SHARE_OF_SHORT:g}%)"))
    return out


def latest_balances(asset_classes=('TBond', 'CBond')) -> Dict[str, float]:
    """code -> latest outstanding balance (亿); empty when the database files are missing."""
    out: Dict[str, float] = {}
    try:
        from curves.calibration.otr_ofr_universe import _load_balance_history
    except Exception:
        return out
    for ac in asset_classes:
        try:
            b = _load_balance_history(ac)
            if not b.empty:
                out.update({str(k): float(v) for k, v in b.iloc[-1].dropna().items()})
        except Exception:
            continue
    return out
