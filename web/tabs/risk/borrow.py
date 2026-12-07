# -*- coding: utf-8 -*-
"""Borrow and collateral checks for Summary > Risk.

A short in a cash bond needs the bond borrowed, and a borrow locks up collateral bonds. What can hurt is
a deadline or a gap, so every open borrow is checked for:

  deadline   business days to the end date (return or roll before it)
  maturity   the borrowed bond or a collateral bond matures on or before the end date
  coverage   collateral value after haircut vs the value the borrow requires (full prices, latest close)
  locked     collateral pledged vs the bonds actually held (a pledged bond cannot also be sold)
  shorts     net short per bond vs the open borrowed face (an uncovered short, or a borrow nobody uses)

Swaps (.IR) are never borrowed, so they are skipped. The borrow book itself comes from inventory.xlsx
(inventory_files.py); this module only reads it.
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from settings.paths import DIR_INPUT

RED_DAYS, AMBER_DAYS = 2, 5     # business days to the end date
THIN_COVER = 1.03               # coverage below this is flagged as thin
_TOL_MM = 0.05


def bond_table() -> pd.DataFrame:
    """code -> maturity date and full price, from every *Bond-InstrumentInfo.pkl."""
    frames = []
    for f in sorted(DIR_INPUT.glob('*Bond-InstrumentInfo.pkl')):
        try:
            d = pd.read_pickle(f)
            frames.append(pd.DataFrame({'maturity': pd.to_datetime(d['到期日期']), 'full_px': pd.to_numeric(d['收盘价:元（全价）'], errors='coerce')},
                                       index=d.index.astype(str)))
        except Exception:
            continue
    if not frames:
        return pd.DataFrame(columns=['maturity', 'full_px'])
    out = pd.concat(frames)
    return out[~out.index.duplicated(keep='last')]


def _bdays(a: pd.Timestamp, b: pd.Timestamp) -> int:
    return int(np.busday_count(a.date(), b.date()))


def evaluate(borrows: list[dict], holdings: dict[str, float], bonds: pd.DataFrame | None = None,
             today: pd.Timestamp | None = None) -> dict:
    """Return {'rows': per-borrow rows, 'collateral': per-collateral-bond rows, 'issues': [(level, text, kind)]}.
    level is 'red' (act today), 'amber' (act soon) or 'info'; kind is deadline / maturity / price / cover /
    pledged / uncovered / idle. ``holdings`` is signed MM per code."""
    bonds = bond_table() if bonds is None else bonds
    today = (today or pd.Timestamp.today()).normalize()
    rows, issues = [], []
    open_b = [b for b in borrows if b.get('status') == 'open']

    def mat(code):
        return bonds['maturity'].get(code) if code in bonds.index else None

    def px(code):
        v = bonds['full_px'].get(code) if code in bonds.index else None
        return None if v is None or pd.isna(v) else float(v)

    for b in open_b:
        end = pd.Timestamp(b['end'])
        left = _bdays(today, end) if end >= today else -_bdays(end, today)
        flags: list[str] = []
        worst = ['ok']

        def flag(level: str, label: str, text: str, kind: str, _flags=flags, _worst=worst, _ref=b['ref']):
            _flags.append(label)
            issues.append((level, f'{_ref}: {text}', kind))
            if level == 'red' or _worst[0] == 'ok':
                _worst[0] = level

        who = f"{b['code']} (cpty {b['cpty'] or '-'})"
        if left < 0:
            flag('red', 'OVERDUE', f"{who} ended {b['end']} - return or roll it.", 'deadline')
        elif left == 0:
            flag('red', 'DUE TODAY', f"{who} ends today - return or roll it.", 'deadline')
        elif left <= RED_DAYS:
            flag('red', f'ENDS IN {left}D', f"{who} ends {b['end']} ({left} business day(s)).", 'deadline')
        elif left <= AMBER_DAYS:
            flag('amber', f'ends in {left}d', f"{who} ends {b['end']} ({left} business days).", 'deadline')
        m = mat(b['code'])
        if m is not None and m <= end:
            flag('red', 'BOND MATURES', f"the borrowed {b['code']} matures {m:%Y-%m-%d}, on or before the end date {b['end']}.", 'maturity')
        p_b = px(b['code'])
        need = b['face'] * p_b / 100.0 * b['margin_pct'] / 100.0 if p_b else None
        have, missing = 0.0, []
        for c in b['collateral']:
            cm, cp = mat(c['code']), px(c['code'])
            if cm is not None and cm <= end:
                flag('red', f"COLL {c['code']} MATURES", f"collateral {c['code']} matures {cm:%Y-%m-%d}, on or before the end date {b['end']}.", 'maturity')
            if cp is None:
                missing.append(c['code'])
            else:
                have += c['face'] * cp / 100.0 * (1 - c['haircut_pct'] / 100.0)
        cover = have / need if need and not missing else None
        if missing or need is None:
            flag('amber', 'NO PRICE', f"no price for {', '.join(missing) or b['code']}, coverage not computed.", 'price')
        elif not b['collateral']:
            flag('red', 'NO COLLATERAL', f"{b['code']} has no collateral listed.", 'cover')
        elif cover < 1.0:
            flag('red', 'UNDERCOVERED', f"collateral covers {cover:.1%} of the requirement - top up before a margin call.", 'cover')
        elif cover < THIN_COVER:
            flag('amber', 'THIN', f"collateral cushion is only {cover - 1:.1%}.", 'cover')
        rows.append({'Ref': b['ref'], 'Borrowed': b['code'], 'Face': b['face'], 'End': b['end'], 'Days': left,
                     'Fee bp': b['fee_bp'], 'Cpty': b['cpty'],
                     'Collateral': ', '.join(f"{c['code']} {c['face']:g}" for c in b['collateral']),
                     'Coverage': None if cover is None else round(cover, 4),
                     'Flag': ' · '.join(flags) or 'ok', 'Level': worst[0]})
    rows.sort(key=lambda r: r['Days'])

    # locked vs held
    locked: dict[str, float] = {}
    for b in open_b:
        for c in b['collateral']:
            locked[c['code']] = locked.get(c['code'], 0.0) + c['face']
    coll_rows = []
    for code, lk in sorted(locked.items()):
        held = holdings.get(code, 0.0)
        free = held - lk
        m = mat(code)
        coll_rows.append({'Code': code, 'Held': round(held, 4), 'Locked': round(lk, 4), 'Free': round(free, 4),
                          'Matures': f'{m:%Y-%m-%d}' if m is not None else ''})
        if free < -_TOL_MM:
            issues.append(('red', f"{code}: {lk:g}MM pledged but only {held:g}MM held - the pledge is not backed by inventory.", 'pledged'))

    # shorts vs borrowed face
    borrowed: dict[str, float] = {}
    for b in open_b:
        borrowed[b['code']] = borrowed.get(b['code'], 0.0) + b['face']
    for code in sorted(set(borrowed) | {c for c, h in holdings.items() if h < -_TOL_MM}):
        if code.upper().endswith('.IR'):
            continue
        short = max(0.0, -holdings.get(code, 0.0))
        bor = borrowed.get(code, 0.0)
        if short - bor > _TOL_MM:
            issues.append(('red', f"{code}: short {short:g}MM but only {bor:g}MM borrowed - {short - bor:g}MM uncovered.", 'uncovered'))
        elif bor - short > _TOL_MM:
            issues.append(('info', f"{code}: {bor:g}MM borrowed but only {short:g}MM short - {bor - short:g}MM of borrow is idle (still paying the fee).", 'idle'))
    order = {'red': 0, 'amber': 1, 'info': 2}
    issues.sort(key=lambda i: order[i[0]])
    return {'rows': rows, 'collateral': coll_rows, 'issues': issues}
