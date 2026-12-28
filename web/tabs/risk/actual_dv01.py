# -*- coding: utf-8 -*-
"""Actual DV01 by tenor and instrument type, from the inventory, for the Risk tab's DV01 duration ladder.

Bonds and swaps are the holdings behind Summary > Tickets (everything held, including positions outside the book).
Bond futures have no holdings there: their DV01 comes from futures rows of the inventory.xlsx Swaps sheet.

So that a position that matches its target shows equal bars, an instrument in the book is bucketed in the same
tenor and carries the same DV01 per MM as its target; anything else falls back to its own duration.
"""

from __future__ import annotations

import re

_SWAP = re.compile(r'^(?:FR007S|SHI3MS)(\d+)([MY])\.IR$', re.IGNORECASE)
_LABEL = re.compile(r'^(?:LGB|NCD|MTN|ICP|CGB-|CDB-)(\d+)([MY])$', re.IGNORECASE)
_FUT_TENOR = {'TS': '2Y', 'TF': '5Y', 'T': '10Y', 'TL': '30Y'}
_MIN_MM = 0.05


def _target_maps(pos: dict) -> tuple[dict, dict]:
    """({code: tenor bucket}, {code: DV01 MM/bp per MM}) of the book's targets, keyed as the inventory keys them."""
    otr = pos.get('otr_cgb') or {}

    def tradable(code):
        m = re.fullmatch(r'CGB-(\d+Y)', str(code), re.IGNORECASE)
        bond = otr.get(m.group(1).upper()) if m else None
        return bond if bond and bond != '—' else code

    tenor, weight = {}, {}
    for code, cells in (pos.get('code_kt') or {}).items():
        for (t, _col), v in cells.items():
            if abs(v) > weight.get(tradable(code), 0.0):
                weight[tradable(code)], tenor[tradable(code)] = abs(v), t
    cap, dv01 = {}, {}
    for code, g in (pos.get('gross_pos') or {}).items():
        c = tradable(code)
        cap[c] = cap.get(c, 0.0) + sum(abs(g.get(f'{b}{s}', 0.0)) for b in ('Beta', 'Alpha') for s in ('Long', 'Short'))
        dv01[c] = dv01.get(c, 0.0) + sum(abs(g.get(f'{b}DV01{s}', 0.0)) for b in ('Beta', 'Alpha')
                                         for s in ('Long', 'Short'))
    return tenor, {c: dv01[c] / cap[c] for c in cap if cap[c] > _MIN_MM and dv01[c] > 0}


BOND_COLS = ['CGB', 'CDB', 'LGB', 'NCD', 'Other bonds']
LADDER_COLS = BOND_COLS + ['Swaps', 'Futures']
_PROVINCE = re.compile(r'^\d{2}(北京|天津|河北|山西|内蒙|辽宁|大连|吉林|黑龙江|上海|江苏|浙江|宁波|安徽|福建|厦门|江西|山东|青岛|'
                       r'河南|湖北|湖南|广东|深圳|广西|海南|重庆|四川|贵州|云南|西藏|陕西|甘肃|青海|宁夏|新疆)')


def bond_typer(code_map: dict | None = None, names: dict | None = None, info: dict | None = None):
    """A function code / curve label / bond name -> one of BOND_COLS. ``code_map`` {code: curve label}, ``names``
    {code: bond short name}, ``info`` {'CGB' | 'CDB' | 'LGB': codes in that bond table}."""
    code_map, names, info = code_map or {}, names or {}, info or {}

    def bond_type(code) -> str:
        code = str(code)
        label = code_map.get(code, code)
        m = re.match(r'^(LGB|NCD|MTN|ICP|CGB|CDB)-?\d+[MY]$', label, re.IGNORECASE)
        if m:
            kind = m[1].upper()
            return kind if kind in BOND_COLS else 'Other bonds'
        name = names.get(code, code)
        if '国债' in name:
            return 'CGB'
        if _PROVINCE.match(name):
            return 'LGB'
        for kind in ('CGB', 'CDB', 'LGB'):         # CDB = policy banks (CDB, ADBC, Exim)
            if code in info.get(kind, ()):
                return kind
        digits = code.split('.')[0]
        if re.fullmatch(r'11\d{7}', digits):
            return 'NCD'
        if re.fullmatch(r'\d{2}0[234]\d{2}', digits):
            return 'CDB'
        if re.fullmatch(r'\d{2}00\d{2,3}', digits):
            return 'CGB'
        return 'Other bonds'

    return bond_type


def load_bond_typer():
    from settings.paths import DIR_INPUT
    from utils.pickle_compat import read_pickle_compat
    from . import holdings_ledger as ledger, inventory_files as files
    info = {}
    for kind, table in (('CGB', 'TBond'), ('CDB', 'CBond'), ('LGB', 'LBond')):
        try:
            info[kind] = set(read_pickle_compat(DIR_INPUT / f'{table}-InstrumentInfo.pkl').index.astype(str))
        except Exception:
            info[kind] = set()
    names = {m['code']: m['name'] for m in ledger.manual_map() if m['name']}
    return bond_typer(files.code_to_instrument(), names, info)


def build_actual_grid(pos: dict, holdings: dict, marks: dict, futures: dict) -> tuple[dict, list]:
    """({tenor: {CGB, CDB, LGB, NCD, Other bonds, Swaps, Futures, Other: MM/bp}}, [held instruments with no duration, left out]).

    ``holdings`` signed MM per instrument, ``marks`` {bond code: (yield, duration)}, ``futures`` {contract: DV01 k/bp}.
    """
    from .inventory_files import swap_dv01_k_per_mm
    grid = {t: {c: 0.0 for c in pos['kt_cols']} for t in pos['tenor_order']}
    tenor_of, per_mm = _target_maps(pos)
    bond_type = pos.get('bond_type') or bond_typer()
    skipped = []
    for code, mm in holdings.items():
        if abs(mm) < _MIN_MM:
            continue
        # a bond with no mark takes the tenor of the curve label it is mapped to (bond_codes.xlsx / Bonds sheet)
        swap, label = _SWAP.match(code), _LABEL.match((pos.get('code_map') or {}).get(code, code))
        dur = marks[code][1] if code in marks else None
        years = None
        if label:
            years = int(label[1]) / (12.0 if label[2].upper() == 'M' else 1.0)
        if swap:                  # exactly the DV01 of the Swaps sheet (and of the ticket notional)
            k = swap_dv01_k_per_mm(code)
            ratio = k / 1000.0 if k else None
            years = int(swap[1]) / (12.0 if swap[2].upper() == 'M' else 1.0)
        else:
            ratio = per_mm.get(code) or (dur * 1e-4 if dur else years * 0.92 * 1e-4 if years else None)
        tenor = tenor_of.get(code)
        if tenor is None:
            if swap:
                tenor = pos['dur_to_tenor'](years)
            elif dur or years:
                tenor = pos['dur_to_tenor'](dur if dur else years * 0.92)
        if ratio is None or tenor is None:
            skipped.append(code)
            continue
        col = 'Swaps' if swap else bond_type(code)
        grid[tenor][col] = round(grid[tenor][col] + mm * ratio, 4)
    for contract, dv01_k in futures.items():
        m = re.match(r'^(TS|TF|TL|T)\d', contract.upper())
        if m:
            t = _FUT_TENOR[m[1]]
            grid[t]['Futures'] = round(grid[t]['Futures'] + dv01_k / 1000.0, 4)
    return grid, skipped


def load_actual_grid(pos: dict) -> tuple[dict, list]:
    from . import holdings_ledger as ledger, inventory_files as files, tickets as T
    from .ticket_prices import _bond_marks
    pos = {**pos, 'code_map': files.code_to_instrument()}
    return build_actual_grid(pos, ledger.cache_holdings(T._load_state()), _bond_marks(), files.load_futures_dv01())
