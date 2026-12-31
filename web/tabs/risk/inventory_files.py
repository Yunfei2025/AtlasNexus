# -*- coding: utf-8 -*-
"""Read the inventory workbook and the confirmations text into the holdings ledger and the borrow book.

You edit two files outside the app and press "Read inventory files" in Summary > Risk:

  ../input/inventory.xlsx      sheets  Bonds      bond notional and open yield from the internal system
                                       Swaps      swap DV01 per contract (k CNY/bp)
                                                                            Trades     confirmed trades (same fields as the text file)
                                       Borrows    one row per bond borrow (replaces the stored borrow book)
                                       Collateral one row per collateral bond, linked to a borrow by ref
  ../input/confirmations.txt   one trade per line, e.g.  2026-12-06 S 2400001.IB 50 @ 1.8300 BrokerX
                               the app's own ticket lines also work:  bid 2600006.IB 200MM @ 1.8300
  ../input/trade/*.xlsx        the broker trade export (成交台账) as it is: 经纪商 + 经纪单号 key each trade

The workbook may also use the internal system's own layout, translated on read (_normalize): Bonds with ``Bond`` =
"26国开10(260210)" instead of ``code`` and ``notional`` in CNY instead of ``notional_mm``; Swaps with ``dv01_1e4``
(10k CNY/bp, sign opposite to the app's, so x -10) and codes like "CNR007_IRS 1Y" / "SHIB3M_IRS 1Y"; Borrows with the collateral on the borrow row
(``collateral``, ``face_mm_co``). Bare bond codes (260210) get ``.IB``.

Reading is repeatable: every trade and snapshot line carries a key, and a line already in the ledger is skipped.
A date-only snapshot is opening inventory. Broker exports use 发单日 plus 清算速度 calendar days as their effective
date, at noon; 成交日 is retained only to identify legacy ledger rows. Put a time on an intraday snapshot.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from settings.paths import DIR_INPUT, DIR_INVENTORY, account_path
from . import holdings_ledger as ledger

# The two files you edit are in ../input (the user's choice 2026-12-07; ../input is git-synced). What the app derives
# from them (ledger, borrow book, code map) is in ../input/inventory.
WORKBOOK = account_path('inventory.xlsx')
CONFIRM_TXT = account_path('confirmations.txt')
BORROW_FILE = DIR_INVENTORY / 'borrow_book.json'
READ_STAMP = DIR_INVENTORY / 'last_read.json'
CODE_MAP_FILE = DIR_INVENTORY / 'code_map.json'
FUTURES_FILE = DIR_INVENTORY / 'futures_dv01.json'
TRADE_DIR = account_path('trade')

SHEETS = {
    'Bonds': ['as_of', 'instrument', 'code', 'notional_mm', 'open_ytm'],
    'Swaps': ['as_of', 'code', 'dv01_k'],
    'Trades': ['trade_id', 'date', 'time', 'side', 'code', 'qty_mm', 'price', 'counterparty', 'note'],
    'Borrows': ['ref', 'borrowed_code', 'face_mm', 'start', 'end', 'fee_bp', 'counterparty', 'margin_pct',
                'status', 'note'],
    'Collateral': ['ref', 'collateral_code', 'face_mm', 'haircut_pct'],
}
_SWAP_CODE = re.compile(r'^(FR007S|SHI3MS)(\d+[MY])\.IR$', re.IGNORECASE)


def swap_dv01_k_per_mm(code: str):
    """DV01 in k CNY/bp of 1MM notional of today's standard contract (receive fixed = positive), or None for a
    non-swap. Duration from the tenor alone (web.tabs.alpha.data.duration._tenor_to_duration), so it is stable from
    one day to the next: a DV01 from the internal table converts to the same notional and back."""
    m = _SWAP_CODE.match(str(code or ''))
    if not m:
        return None
    from web.tabs.alpha.data.duration import _tenor_to_duration
    dur = float(_tenor_to_duration(m[2]))
    return dur * 0.1 if dur > 0 else None
_BUY = {'b', 'buy', 'bid', 'receive', 'rec', 'long', '买', '买入'}
_SELL = {'s', 'sell', 'offer', 'pay', 'short', '卖', '卖出'}
_DATE = re.compile(r'^(\d{4})[-/.]?(\d{1,2})[-/.]?(\d{1,2})$')
_TIME = re.compile(r'^\d{1,2}:\d{2}(:\d{2})?$')
_CODE = re.compile(r'^[0-9A-Za-z_\-]+\.[A-Za-z]{2,3}$')
_MIDDAY = pd.Timedelta(hours=12)
_FUT_CODE = re.compile(r'^(TS|TF|TL|T)\d{4}(\.CFE)?$', re.IGNORECASE)   # bond futures, rows of the Swaps sheet


@dataclass
class ImportResult:
    messages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    new_trades: int = 0
    skipped_trades: int = 0
    new_snapshot_lines: int = 0
    borrows: int = 0
    holdings_changed: list[str] = field(default_factory=list)
    codes: int = 0
    swap_lines: int = 0
    futures: int = 0


def _clean(v):
    if v is None or (isinstance(v, float) and v != v):
        return None
    if isinstance(v, str):
        v = v.strip()
        return v or None
    return v


def _num(v):
    v = _clean(v)
    if v is None:
        return None
    try:
        return float(str(v).upper().replace('MM', '').replace(',', ''))
    except ValueError:
        return None


def _date(v) -> pd.Timestamp | None:
    v = _clean(v)
    if v is None:
        return None
    if isinstance(v, (int, float)) and 19000101 <= v <= 21001231:     # 20261207 typed as a number
        v = str(int(v))
    if isinstance(v, str):
        m = _DATE.match(v)
        if m:
            try:
                return pd.Timestamp(int(m[1]), int(m[2]), int(m[3]))
            except ValueError:
                return None
    try:
        t = pd.Timestamp(v)
    except (ValueError, TypeError):
        return None
    return None if pd.isna(t) else t


def _snap_time(v) -> pd.Timestamp | None:
    """A snapshot's as_of: a date alone is the opening inventory for that date."""
    t = _date(v)
    if t is None:
        return None
    return t if t == t.normalize() else t


def _known_codes(extra=()) -> set[str]:
    codes = set(extra)
    for f in sorted(DIR_INPUT.glob('*Bond-InstrumentInfo.pkl')):
        try:
            codes |= set(pd.read_pickle(f).index.astype(str))
        except Exception:
            continue
    return codes


def _check_code(code, known: set[str], line: str, problems: list[str]) -> str | None:
    lookup = {k.upper(): k for k in known}
    if code.upper() in lookup:
        return lookup[code.upper()]
    if code.upper().endswith('.IR'):   # swaps and curve labels are not in the bond tables
        return code
    problems.append(f'{line}: unknown code "{code}" (not in the bond tables or the holdings), skipped')
    return None


def _trade(when: pd.Timestamp, side: str, code: str, qty: float, price, cpty, note, trade_id, src: str) -> dict:
    sign = 1.0 if side in _BUY else -1.0
    key = (f'T|id|{trade_id}' if trade_id else
           'T|' + hashlib.md5(f'{when}|{code}|{sign * qty:g}|{price if price is not None else ""}|{cpty or ""}'
                              .encode()).hexdigest()[:12])
    return {'when': when, 'code': code, 'qty': sign * qty, 'price': price, 'cpty': cpty or '', 'note': note or '',
            'key': key, 'src': src}


# ── confirmations text ───────────────────────────────────────────────────────────────────────

def parse_confirmations(text: str, known: set[str], today: pd.Timestamp | None = None) -> tuple[list[dict], list[str]]:
    """One trade per line. Tokens in any order: a date and/or time, a side word, a code, then qty and optional price
    (the first number is the quantity in MM, the second the price), and any other words as counterparty/note."""
    today = (today or pd.Timestamp.today()).normalize()
    out, problems = [], []
    for n, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith('#'):
            continue
        d, tm, side, code, nums, rest = None, None, None, None, [], []
        for tok in re.split(r'[\s,;]+', s.replace('@', ' ')):
            if not tok:
                continue
            low = tok.lower()
            if d is None and _DATE.match(tok):
                d = _date(tok)
            elif tm is None and _TIME.match(tok):
                tm = pd.Timedelta(tok if tok.count(':') == 2 else tok + ':00')
            elif side is None and low in (_BUY | _SELL):
                side = low
            elif code is None and _CODE.match(tok):
                code = tok
            elif _num(tok) is not None and len(nums) < 2:
                nums.append(_num(tok))
            else:
                rest.append(tok)
        line = f'confirmations.txt line {n}'
        if side is None or code is None or not nums:
            problems.append(f'{line}: needs a side, a code and a quantity - "{s}"')
            continue
        code = _check_code(code, known, line, problems)
        if code is None:
            continue
        if nums[0] <= 0:
            problems.append(f'{line}: quantity must be positive (the side gives the sign) - "{s}"')
            continue
        when = (d or today) + (tm if tm is not None else _MIDDAY)
        out.append(_trade(when, side, code, nums[0], nums[1] if len(nums) > 1 else None, ' '.join(rest), '', None, 'text'))
    return out, problems


# ── workbook ─────────────────────────────────────────────────────────────────────────────────

def make_template(path: Path = WORKBOOK, labels: list[str] | None = None, bonds: list[str] | None = None,
                  swaps: list[str] | None = None) -> bool:
    """Write an empty workbook with the sheets and a README; never overwrites an existing file. ``labels`` (book
    instruments that are not real codes, e.g. LGB30Y) pre-fill the Bonds sheet's instrument column so only the codes are left to type."""
    if path.exists():
        return False
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = 'README'
    for r in (
        'Edit the sheets, save, then press "Read files" in the app (Portfolio Summary > Tickets).',
        'Bonds: your bond inventory from the internal system. instrument = the curve label a bond belongs to (LGB10Y, '
        'NCD1Y, MTN3Y), several rows may share one: NCD1Y / 112604058.IB and NCD1Y / 112604055.IB. Leave it blank for '
        'CGB / CDB bonds. A label with no code books the total on the label. notional_mm: long +, short -. open_ytm (%) is used for '
        'the P&L. Type as_of once: it applies to the rows below the date. A date with no time = opening of that day '
        '(that day\'s trades add to it); add a time for a snapshot taken during the day. It is the whole bond book: a bond or label '
        'not listed (or with no notional) is 0 from that date.',
        'Swaps: DV01 per contract from the internal system, e.g. FR007S5Y.IR 100. dv01_k in k CNY/bp, receive fixed '
        'positive. It is the whole table for that index (FR007 / SHIBOR 3M): a tenor left blank or missing counts as 0. '
        'Bond futures go here too (e.g. T2703.CFE, long positive); they only feed the Risk tab DV01 ladder.',
        'Trades: confirmed trades. side = B/S (or bid/offer/receive/pay). qty_mm > 0, the side gives the sign. '
        'date only = during that day. trade_id optional (broker reference); without it the line is keyed by its content.',
        'Borrows: one row per borrow, ref optional (B1, B2...). status = open / returned / rolled (blank = open). '
        'Keep returned rows if you like: only open ones are checked. margin_pct = collateral value required as % of '
        'the borrowed bond value (100 if none).',
        'Collateral: one row per pledged bond, ref = the borrow it backs (blank = pooled behind the borrows with no '
        'ref). haircut_pct = discount the broker applies.',
        'Re-reading is safe: a trade or snapshot line already read is skipped. The Borrows and Collateral sheets are '
        'read as a whole each time (what is in the file is the borrow book).',
        'Also: confirmations.txt in the same folder, one trade per line: 2026-12-06 S 2400001.IB 50 @ 1.8300 BrokerX',
    ):
        ws.append([r])
    ws.column_dimensions['A'].width = 140
    for name, cols in SHEETS.items():
        sh = wb.create_sheet(name)
        sh.append(cols)
        for c in sh[1]:
            c.font = Font(bold=True)
        for i in range(len(cols)):
            sh.column_dimensions[chr(65 + i)].width = 16
    dv = DataValidation(type='list', formula1='"open,returned,rolled"', allow_blank=True)
    wb['Borrows'].add_data_validation(dv)
    dv.add('I2:I500')
    sv = DataValidation(type='list', formula1='"B,S"', allow_blank=True)
    wb['Trades'].add_data_validation(sv)
    sv.add('D2:D2000')
    for lab in sorted(set(labels or [])):
        wb['Bonds'].append([None, lab, None, None, None])
    for c in bonds or []:
        wb['Bonds'].append([None, None, c, None, None])
    for c in swaps or []:
        wb['Swaps'].append([None, c, None])
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return True


def add_missing_sheets(path: Path = WORKBOOK, labels: list[str] | None = None) -> list[str]:
    """Add sheets introduced after the workbook was made without touching the others. The file is
    copied to inventory.xlsx.bak first. Returns the sheet names added."""
    import shutil
    from openpyxl import load_workbook
    from openpyxl.styles import Font
    wb = load_workbook(path)
    missing = [n for n in SHEETS if n not in wb.sheetnames]
    if not missing:
        return []
    shutil.copy2(path, path.with_suffix('.xlsx.bak'))
    for name in missing:
        sh = wb.create_sheet(name)
        sh.append(SHEETS[name])
        for c in sh[1]:
            c.font = Font(bold=True)
        if name == 'Bonds':
            for lab in sorted(set(labels or [])):
                sh.append([None, lab, None, None, None])
    wb.save(path)
    return missing


def _read_sheets(path: Path) -> dict[str, pd.DataFrame]:
    xl = pd.ExcelFile(path)
    out = {}
    for name, cols in SHEETS.items():
        df = xl.parse(name, dtype=object) if name in xl.sheet_names else pd.DataFrame(columns=cols)
        df.columns = [str(c).strip() for c in df.columns]
        out[name] = df
    return _normalize(out)


_NAMED = re.compile(r'^(.*?)\s*[(（]\s*([0-9A-ZaZ]+(?:\.[A-Za-z]{2,3})?)\s*[)）]\s*$')   # 26国开10(260210)
_BARE = re.compile(r'^\d{6,9}$')                                            # 260210, 112602142
_SWAP_ALIAS = {'CNR007_IRS': 'FR007S', 'FR007_IRS': 'FR007S', 'SHIB3M_IRS': 'SHI3MS', 'SHIBOR3M_IRS': 'SHI3MS'}
_SWAP_NAME = re.compile(r'^([A-Z0-9_]+?)\s*(\d+)([DWMY])$', re.IGNORECASE)


def _ib(code):
    """A bare interbank code (260210, or the number 260210.0 Excel gives) -> 260210.IB; anything else unchanged."""
    v = _clean(code)
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    v = str(v).strip()
    return f'{v}.IB' if _BARE.match(v) else v


def _swap_code(name) -> tuple[str | None, str]:
    """'CNR007_IRS 1Y' -> ('FR007S1Y.IR', ''). 7D folds into 1M; 0D/1D have no instrument -> (None, 'drop').
    Other text (Sum, a FR007S5Y.IR code) is returned unchanged for the usual checks."""
    text = str(_clean(name) or '')
    m = _SWAP_NAME.match(text)
    if not m or m[1].upper() not in _SWAP_ALIAS:
        return text, ''
    n, unit = int(m[2]), m[3].upper()
    pre = _SWAP_ALIAS[m[1].upper()]
    if unit in ('D', 'W'):
        if n <= 1 and unit == 'D':
            return None, 'drop'
        return f'{pre}1M.IR', 'fold'
    return f'{pre}{n}{unit}.IR', ''


def _normalize(sheets: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    """Translate the internal system's layout into the app's columns (see the module docstring). The app's own
    layout passes through unchanged. Bonds gains a ``name`` column (the bond's short name) used to resolve the
    names in the broker trade export."""
    b = sheets['Bonds'].copy()
    if 'code' not in b:
        b['code'] = None
    names = [None] * len(b)
    if 'Bond' in b:
        codes = []
        for k, (code, full) in enumerate(zip(b['code'], b['Bond'])):
            bond_name = _clean(full)
            m = _NAMED.match(str(bond_name or ''))
            if m:
                names[k] = m[1].strip()
            elif _clean(code) is not None:
                # The current internal workbook has a separate Code column
                # and plain Bond names (without a trailing parenthesized code).
                names[k] = str(bond_name) if bond_name is not None else None
            codes.append(_ib(code) if _clean(code) is not None else (_ib(m[2]) if m else None))
        b['code'] = codes
    else:
        b['code'] = [_ib(c) for c in b['code']]
    b['name'] = names
    if 'notional_mm' not in b and 'notional' in b:
        b['notional_mm'] = [None if _num(v) is None else _num(v) / 1e6 for v in b['notional']]
    sheets['Bonds'] = b

    sw = sheets['Swaps'].copy()
    if 'code' in sw and len(sw):
        if 'dv01_k' not in sw and 'dv01_1e4' in sw:
            # 10k -> k CNY/bp, and the internal table's sign is the opposite of the app's (receive fixed = positive)
            sw['dv01_k'] = [None if _num(v) is None else _num(v) * -10 for v in sw['dv01_1e4']]
        if 'as_of' not in sw:
            sw['as_of'] = None
        if all(_clean(v) is None for v in sw['as_of']):          # no date on the swap table: the Bonds snapshot's
            dates = [d for d in (_date(v) for v in b.get('as_of', [])) if d is not None]
            if dates:
                sw.loc[sw.index[0], 'as_of'] = max(dates)
        rows, folded, index = [], set(), {}
        last = None
        for _, r in sw.iterrows():
            last = _clean(r.get('as_of')) or last
            code, how = _swap_code(r.get('code'))
            if how == 'drop' or str(code).strip().lower() in ('sum', 'total', '合计', '总计'):
                continue
            row = r.to_dict()
            row['as_of'], row['code'] = last, code
            key = (str(last), code)
            if key in index and (how == 'fold' or key in folded):     # 7D and 1M of the same date add up
                prev = rows[index[key]]
                prev['dv01_k'] = (_num(prev['dv01_k']) or 0.0) + (_num(row['dv01_k']) or 0.0)
                folded.add(key)
                continue
            if how == 'fold':
                folded.add(key)
            index.setdefault(key, len(rows))
            rows.append(row)
        sw = pd.DataFrame(rows, columns=list(sw.columns))
    sheets['Swaps'] = sw

    bo = sheets['Borrows'].copy()
    if 'borrowed_code' in bo:
        bo['borrowed_code'] = [_ib(c) for c in bo['borrowed_code']]
    if 'collateral' in bo and len(bo):                  # collateral on the borrow row
        coll = []
        refs = list(bo['ref']) if 'ref' in bo else [None] * len(bo)
        for k, (i, r) in enumerate(bo.iterrows()):
            if _clean(r.get('collateral')) is None:
                continue
            if _clean(refs[k]) is None:
                refs[k] = f'row{i + 2}'
            coll.append({'ref': refs[k], 'collateral_code': _ib(r.get('collateral')),
                         'face_mm': r.get('face_mm_co'), 'haircut_pct': r.get('haircut_pct')})
        bo['ref'] = refs
        co = sheets['Collateral']
        sheets['Collateral'] = pd.concat([co, pd.DataFrame(coll, columns=SHEETS['Collateral'])], ignore_index=True) \
            if len(co) else pd.DataFrame(coll, columns=SHEETS['Collateral'])
    sheets['Borrows'] = bo
    co = sheets['Collateral'].copy()
    if 'collateral_code' in co:
        co['collateral_code'] = [_ib(c) for c in co['collateral_code']]
    sheets['Collateral'] = co
    return sheets


def _missing_cols(df: pd.DataFrame, sheet: str) -> list[str]:
    need = SHEETS[sheet]
    return [c for c in need if c not in df.columns and c not in ('trade_id', 'time', 'price', 'counterparty', 'note',
                                                                 'margin_pct', 'haircut_pct', 'fee_bp', 'open_ytm', 'instrument',
                                                                 'status')]


# ── book instrument -> real codes ────────────────────────────────────────────────────────────

def is_code(name: str) -> bool:
    """A real security code (2600006.IB, FR007S1Y.IR) as opposed to a book label (LGB30Y, NCD1Y)."""
    return bool(_CODE.match(str(name or '')))


def load_code_map() -> list[dict]:
    """[{instrument, code}]: which curve label each real bond belongs to, from the Bonds sheet and, taking
    precedence, the instrument column of bond_codes.xlsx."""
    out = {e['code']: e for e in _sheet_code_map()}
    for m in ledger.manual_map():
        if is_label(m['instrument']):
            out[m['code']] = {'instrument': m['instrument'], 'code': m['code']}
    return list(out.values())


def _sheet_code_map() -> list[dict]:
    """The mapping remembered from the Bonds sheet (code_map.json)."""
    import json
    try:
        return [{**e, 'instrument': ledger.canon(e['instrument'])}
                for e in json.loads(CODE_MAP_FILE.read_text(encoding='utf-8'))]
    except Exception:
        return []


def is_label(name) -> bool:
    """A curve label the book trades by name (LGB5Y, NCD1Y, MTN3Y). CGB / CDB are traded by bond code."""
    return bool(ledger._CREDIT.match(str(name or '').strip()))


def code_to_instrument(entries: list[dict] | None = None) -> dict[str, str]:
    """{real code: book instrument}, the roll-up used for holdings."""
    return {e['code']: e['instrument'] for e in (load_code_map() if entries is None else entries)}


def instrument_codes(entries: list[dict] | None = None) -> dict[str, list[str]]:
    """{book instrument: [real codes]}, one to many (NCD1Y -> 112604058.IB, 112604055.IB)."""
    out: dict[str, list[str]] = {}
    for e in (load_code_map() if entries is None else entries):
        out.setdefault(e['instrument'], []).append(e['code'])
    return out


def _codes_from_sheet(df: pd.DataFrame, problems: list[str], stored: list[dict] | None = None) -> list[dict]:
    """The code -> instrument mapping after reading the Bonds sheet. A row with both columns maps that bond to the
    label; a row with a code and a blank instrument removes its mapping. Bonds no longer in the sheet keep theirs, so
    deleting a sold-out row never orphans a position. Only curve labels roll up: a CGB / CDB bond is already tracked
    under its own code, so a tag such as CDB10Y on it is ignored."""
    out = {e['code']: e['instrument'] for e in (stored or [])}
    seen: dict[str, str] = {}
    for i, r in df.iterrows():
        inst, code = _clean(r.get('instrument')), _clean(r.get('code'))
        if code is None or not is_code(str(code)):
            continue
        code = str(code)
        inst = ledger.canon(inst) if inst is not None else None
        if inst is None or inst == code or not is_label(inst):
            out.pop(code, None)
            continue
        if seen.get(code, inst) != inst:
            problems.append(f'inventory.xlsx Bonds row {i + 2}: {code} is already mapped to {seen[code]}, kept that')
            continue
        seen[code] = out[code] = inst
    return [{'instrument': inst, 'code': code} for code, inst in out.items()]


def _trades_from_sheet(df: pd.DataFrame, known: set[str], problems: list[str]) -> list[dict]:
    out = []
    for i, r in df.iterrows():
        if all(_clean(r.get(c)) is None for c in SHEETS['Trades']):
            continue
        line = f'inventory.xlsx Trades row {i + 2}'
        d, side, code, qty = _date(r.get('date')), str(_clean(r.get('side')) or '').lower(), _clean(r.get('code')), _num(r.get('qty_mm'))
        if d is None or side not in (_BUY | _SELL) or code is None or qty is None or qty <= 0:
            problems.append(f'{line}: needs date, side (B/S), code and a positive qty_mm, skipped')
            continue
        code = _check_code(str(code), known, line, problems)
        if code is None:
            continue
        tv = _clean(r.get('time'))
        tm = (pd.Timedelta(str(tv) if str(tv).count(':') == 2 else str(tv) + ':00') if tv is not None else _MIDDAY)
        out.append(_trade(d.normalize() + tm, side, code, qty, _num(r.get('price')),
                          _clean(r.get('counterparty')), _clean(r.get('note')), _clean(r.get('trade_id')), 'excel'))
    return out


def _snapshot_from_sheet(df: pd.DataFrame, known: set[str], problems: list[str]) -> tuple[dict, dict]:
    """Bonds sheet -> ({as_of: {code: notional MM}}, {code: open ytm of its latest row}). as_of is typed once and
    applies to the rows below it; a row with no notional yet (a pre-filled code) is skipped."""
    snaps: dict[pd.Timestamp, dict[str, float]] = {}
    opens: dict[str, tuple] = {}
    last = None
    for i, r in df.iterrows():
        last = _snap_time(r.get('as_of')) or last
        code, qty = _clean(r.get('code')), _num(r.get('notional_mm'))
        if code is None and is_label(r.get('instrument')):      # label total, bonds not listed
            code = str(r.get('instrument')).strip()
        if code is None or qty is None:
            continue
        line = f'inventory.xlsx Bonds row {i + 2}'
        if last is None:
            problems.append(f'{line}: no as_of date on this row or above, skipped')
            continue
        code = _check_code(ledger.canon(code), known, line, problems)
        if code is None:
            continue
        if code in snaps.setdefault(last, {}):
            problems.append(f'{line}: {code} appears twice for {last:%Y-%m-%d}, kept the first')
            continue
        snaps[last][code] = qty
        ytm = _num(r.get('open_ytm'))
        if ytm is not None and (code not in opens or last >= opens[code][0]):
            opens[code] = (last, ytm)
    return snaps, {c: y for c, (_, y) in opens.items()}


def _futures_from_sheet(df: pd.DataFrame) -> dict | None:
    """{contract: DV01 k/bp} of the latest as_of among the futures rows of the Swaps sheet; None without any."""
    snaps: dict = {}
    last = None
    for _, r in df.iterrows():
        last = _date(r.get('as_of')) or last
        code, dv01 = str(_clean(r.get('code')) or '').replace(' ', '').upper(), _num(r.get('dv01_k'))
        if last is not None and dv01 is not None and _FUT_CODE.match(code):
            snaps.setdefault(last, {})[code] = dv01
    return snaps[max(snaps)] if snaps else None


def load_futures_dv01() -> dict:
    import json
    try:
        return json.loads(FUTURES_FILE.read_text(encoding='utf-8'))
    except Exception:
        return {}


def _swapdv01_from_sheet(df: pd.DataFrame, problems: list[str]) -> dict:
    """Swaps sheet -> {as_of: {'codes': {contract code: DV01 k}, 'prefixes': {code prefix}}}. as_of is typed once and
    applies to the rows below it; a row with no dv01_k yet is skipped."""
    snaps: dict = {}
    last = None
    for i, r in df.iterrows():
        last = _snap_time(r.get('as_of')) or last
        code, dv01 = _clean(r.get('code')), _num(r.get('dv01_k'))
        if code is None or dv01 is None or _FUT_CODE.match(str(code).replace(' ', '')):
            continue
        line = f'inventory.xlsx Swaps row {i + 2}'
        m = _SWAP_CODE.match(str(code).replace(' ', ''))
        if last is None or not m or swap_dv01_k_per_mm(m[0]) is None:
            problems.append(f'{line}: needs an as_of date (here or above) and a swap code such as FR007S5Y.IR, skipped')
            continue
        code = f'{m[1].upper()}{m[2].upper()}.IR'
        snap = snaps.setdefault(last, {'codes': {}, 'prefixes': set()})
        if code in snap['codes']:
            problems.append(f'{line}: {code} appears twice for {last:%Y-%m-%d}, kept the first')
            continue
        snap['codes'][code] = dv01
        snap['prefixes'].add(m[1].upper())
    return snaps


def _borrows_from_sheets(sheets: dict[str, pd.DataFrame], known: set[str], problems: list[str]) -> list[dict]:
    """Borrows + Collateral. ref is optional: collateral rows without one are a pool behind the open borrows without
    one, shared between them in proportion to their face."""
    borrows, refs, auto = [], set(), []
    for i, r in sheets['Borrows'].iterrows():
        if all(_clean(r.get(c)) is None for c in SHEETS['Borrows']):
            continue
        line = f'inventory.xlsx Borrows row {i + 2}'
        ref, code, face = _clean(r.get('ref')), _clean(r.get('borrowed_code')), _num(r.get('face_mm'))
        start, end = _date(r.get('start')), _date(r.get('end'))
        if code is None or face is None or face <= 0 or start is None or end is None:
            problems.append(f'{line}: needs borrowed_code, face_mm > 0, start and end, skipped')
            continue
        unnamed = ref is None
        ref = str(ref) if ref is not None else f'row{i + 2}'
        if ref in refs:
            problems.append(f'{line}: ref {ref} used twice, skipped')
            continue
        if end < start:
            problems.append(f'{line}: end {end:%Y-%m-%d} is before start {start:%Y-%m-%d} (wrong year?), skipped')
            continue
        code = _check_code(str(code), known, line, problems)
        if code is None:
            continue
        status = str(_clean(r.get('status')) or 'open').lower()
        if status not in ('open', 'returned', 'rolled'):
            problems.append(f'{line}: status "{status}" is not open/returned/rolled, treated as open')
            status = 'open'
        refs.add(ref)
        borrows.append({'ref': ref, 'code': code, 'face': face, 'start': f'{start:%Y-%m-%d}', 'end': f'{end:%Y-%m-%d}',
                        'fee_bp': _num(r.get('fee_bp')), 'cpty': _clean(r.get('counterparty')) or '',
                        'margin_pct': _num(r.get('margin_pct')) or 100.0, 'status': status,
                        'note': _clean(r.get('note')) or '', 'collateral': []})
        if unnamed and status == 'open':
            auto.append(borrows[-1])
    by_ref = {b['ref']: b for b in borrows}
    for i, r in sheets['Collateral'].iterrows():
        if all(_clean(r.get(c)) is None for c in SHEETS['Collateral']):
            continue
        line = f'inventory.xlsx Collateral row {i + 2}'
        ref, code, face = _clean(r.get('ref')), _clean(r.get('collateral_code')), _num(r.get('face_mm'))
        if code is None or face is None or face <= 0:
            problems.append(f'{line}: needs collateral_code and face_mm > 0, skipped')
            continue
        if ref is not None and str(ref) not in by_ref:
            problems.append(f'{line}: ref {ref} has no row in Borrows, skipped')
            continue
        if ref is None and not auto:
            problems.append(f'{line}: no open borrow without a ref was read for it to back (see the Borrows '
                            f'warnings, or give it a ref), skipped')
            continue
        code = _check_code(str(code), known, line, problems)
        if code is None:
            continue
        hc = _num(r.get('haircut_pct'))
        hc = 0.0 if hc is None else hc
        if ref is not None:
            by_ref[str(ref)]['collateral'].append({'code': code, 'face': face, 'haircut_pct': hc})
            continue
        total = sum(b['face'] for b in auto)
        for b in auto:
            b['collateral'].append({'code': code, 'face': round(face * b['face'] / total, 4), 'haircut_pct': hc})
    return borrows


def load_borrows() -> list[dict]:
    try:
        import json
        return json.loads(BORROW_FILE.read_text(encoding='utf-8'))
    except Exception:
        return []


# ── broker trade export (成交台账) ──────────────────────────────────────────────────────────────

# NCD codes are 11 + year + bank number + serial: 26交通银行CD182 -> 112606182. Banks seen in the inventory are learned
# from its names; these are the ones known before (兴业 10 and 浦发 09 from the user, 2026-12-08).
_NCD_BANKS = {'工商银行': '02', '农业银行': '03', '中国银行': '04', '建设银行': '05', '交通银行': '06',
              '中信银行': '08', '浦发银行': '09', '兴业银行': '10', '华夏银行': '18', '广发银行': '20'}
_NCD_NAME = re.compile(r'^(\d{2})(.+?)CD(\d{3})$')
NEW_NCD_LABEL = 'NCD1Y'          # a new NCD from a trade is assumed 1Y until the Bonds sheet says otherwise
_TRADE_COLS = {'broker': '经纪商', 'id': '经纪单号', 'when': '成交日', 'order_date': '发单日',
               'speed': '清算速度', 'bond': '债券信息', 'side': '方向',
               'price': '成交价', 'qty': '成交量(万)', 'cpty': '对手方机构', 'status': '状态'}
_CANCELLED = ('撤', '取消', '作废', '删除')


def _export_execution_date(order_date, speed):
    """Effective date from the order date and a non-negative calendar-day offset."""
    day, speed = _date(order_date), _clean(speed)
    if day is None or speed is None:
        return None
    text = str(speed).strip().upper()
    match = re.fullmatch(r'(?:T\s*)?\+?(\d+)(?:\.0+)?', text)
    if not match:
        return None
    try:
        return day.normalize() + pd.Timedelta(days=int(match[1])) + _MIDDAY
    except (OverflowError, ValueError):
        return None


def _learn_ncd_banks(names: dict[str, str]) -> dict[str, str]:
    banks = dict(_NCD_BANKS)
    for name, code in names.items():
        m = _NCD_NAME.match(name)
        c = code.split('.')[0]
        if m and len(c) == 9 and c[2:4] == m[1]:
            banks[m[2]] = c[4:6]
    return banks


def resolve_name(text, names: dict[str, str], banks: dict[str, str]) -> tuple[str, str]:
    """A bond as the broker export writes it -> (code, how): how is 'code', 'inventory' (a name in the Bonds
    sheet), 'ncd' (built from the bank number) or 'name' (unknown: booked under the name itself)."""
    t = str(_clean(text) or '').strip()
    if _CODE.match(t):
        return t, 'code'
    if _BARE.match(t):
        return f'{t}.IB', 'code'
    if t in names:
        return names[t], 'inventory'
    m = _NCD_NAME.match(t)
    if m and m[2] in banks:
        return f'11{m[1]}{banks[m[2]]}{m[3]}.IB', 'ncd'
    return t, 'name'


def trade_files(folder: Path = TRADE_DIR) -> list[Path]:
    return sorted(p for p in folder.glob('*.xlsx') if not p.name.startswith('~$')) if folder.exists() else []


def _trades_from_exports(files_: list[Path], names: dict[str, str], banks: dict[str, str],
                         problems: list[str]) -> tuple[list[dict], set[str]]:
    """Every trade in the broker exports -> (trades, new NCD codes built from their names)."""
    out, new_ncd = [], set()
    seen_export_ids: dict[str, dict] = {}
    for f in files_:
        try:
            xl = pd.ExcelFile(f)
            df = next((d for d in (xl.parse(s, dtype=object) for s in xl.sheet_names)
                       if _TRADE_COLS['bond'] in [str(c).strip() for c in d.columns]), None)
        except Exception as e:
            problems.append(f'{f.name}: could not read ({e})')
            continue
        if df is None:
            problems.append(f'{f.name}: no sheet with a {_TRADE_COLS["bond"]} column, skipped')
            continue
        df.columns = [str(c).strip() for c in df.columns]
        col = {k: v if v in df else None for k, v in _TRADE_COLS.items()}
        for i, r in df.iterrows():
            g = lambda k: _clean(r.get(col[k])) if col[k] else None
            if g('bond') is None:
                continue
            line = f'{f.name} row {i + 2}'
            if any(w in str(g('status') or '') for w in _CANCELLED):
                continue
            side = str(g('side') or '').strip().lower()
            when, qty = _export_execution_date(g('order_date'), g('speed')), _num(g('qty'))
            if when is None:
                problems.append(f'{line}: needs a valid 发单日 and non-negative 清算速度, skipped')
                continue
            if side not in (_BUY | _SELL) or qty is None or qty <= 0:
                problems.append(f'{line}: needs 方向 (买入/卖出) and a positive 成交量(万), skipped')
                continue
            code, how = resolve_name(g('bond'), names, banks)
            if how == 'ncd':
                new_ncd.add(code)
            elif how == 'name':
                problems.append(f'{line}: no code for "{code}", booked under the name - add its code to {ledger.NAME_MAP_FILE.name}')
            tid = f'{g("broker") or ""}-{g("id")}' if g('id') is not None else None
            trade = _trade(when, side, code, qty / 100.0, _num(g('price')), g('cpty'), '', tid, f.name)
            # A broker can reuse a deal ID on another order date. Do not use
            # the filename: exports can overlap and contain the same fill.
            order_day = _date(g('order_date')).normalize()
            identity = _trade(order_day + _MIDDAY, side, code, qty / 100.0, _num(g('price')),
                              g('cpty'), '', tid, f.name)['key']
            trade['key'] = f'E|v2|{order_day:%Y-%m-%d}|{identity}'
            old_when = _date(g('when'))
            if old_when is not None and old_when == old_when.normalize():
                old_when += _MIDDAY
            trade['legacy_when'] = old_when
            trade['legacy_key'] = f'T|id|{tid}' if tid else None
            if not tid and old_when is not None:
                trade['legacy_key'] = _trade(old_when, side, code, qty / 100.0, _num(g('price')),
                                             g('cpty'), '', None, f.name)['key']
            if tid:
                prior = seen_export_ids.get(trade['key'])
                payload = (trade['when'], trade['code'], trade['qty'], trade['price'])
                if prior is not None:
                    prior_payload = (prior['when'], prior['code'], prior['qty'], prior['price'])
                    if payload != prior_payload:
                        problems.append(f'{line}: repeated trade ID {tid} has conflicting details, kept the first')
                    continue
                seen_export_ids[trade['key']] = trade
            out.append(trade)
    return out, new_ncd


# ── the import ───────────────────────────────────────────────────────────────────────────────

def _booked(df: pd.DataFrame) -> dict:
    """{snapshot ref: the figure last booked under it}."""
    return {r.ref: float(r.qty) for r in df.sort_values('logged', kind='stable').itertuples() if r.ref.startswith('S|')}


def _is_new(booked: dict, as_of, code: str, qty: float) -> bool:
    ref = f'S|{as_of:%Y-%m-%d %H:%M}|{code}'
    return ref not in booked or abs(booked[ref] - qty) > 1e-3


def import_files(state: dict, workbook: Path = WORKBOOK, confirm: Path = CONFIRM_TXT,
                 today: pd.Timestamp | None = None, trade_dir: Path | None = None) -> tuple[ImportResult, dict]:
    """Read both files into the ledger and the borrow book. Returns (result, new ticket_book state); the caller
    saves the state. Nothing is written when a file is unreadable."""
    import json
    trade_dir = TRADE_DIR if trade_dir is None else trade_dir
    res = ImportResult()
    ledger.ensure_seeded(state)
    df = ledger.load()
    known = _known_codes(set(df['code']) | set(ledger.cache_holdings(state)))
    problems: list[str] = []
    trades: list[dict] = []
    snaps: dict = {}
    swap_snaps: dict = {}
    opens: dict = {}
    borrows = None

    if workbook.exists():
        try:
            sheets = _read_sheets(workbook)
        except Exception as e:
            res.warnings.append(f'Could not read {workbook.name}: {e}')
            return res, state
        for name in SHEETS:
            miss = _missing_cols(sheets[name], name)
            if miss:
                res.warnings.append(f'{workbook.name} sheet {name} is missing column(s): {", ".join(miss)}')
        codes = _codes_from_sheet(sheets['Bonds'], problems, _sheet_code_map())
        names = {}
        for _, row in sheets['Bonds'].iterrows():
            code = _clean(row.get('code'))
            if code is None:
                continue
            # Support both the normalized short name and the exact Bond cell.
            # The latter matters when internal-system names no longer include
            # the old ``Name (code)`` suffix.
            for bond_name in (row.get('name'), row.get('Bond')):
                bond_name = _clean(bond_name)
                if bond_name is not None:
                    names[str(bond_name)] = str(code)
        names.update(ledger.name_codes())
        exports, new_ncd = _trades_from_exports(trade_files(trade_dir), names, _learn_ncd_banks(names), problems)
        mapped = {e['code'] for e in codes + load_code_map()}
        codes += [{'instrument': NEW_NCD_LABEL, 'code': c} for c in sorted(new_ncd - mapped)]
        CODE_MAP_FILE.parent.mkdir(parents=True, exist_ok=True)
        CODE_MAP_FILE.write_text(json.dumps(codes, indent=1, ensure_ascii=False), encoding='utf-8')
        res.codes = len(codes)
        known |= {e['code'] for e in codes}      # NCD / LGB codes are not in the bond tables
        known |= {t['code'] for t in exports}    # an unknown name is booked as it is (the user adds the code later)
        known |= {m['code'] for m in ledger.manual_map()}
        known |= {ledger.canon(v) for v in sheets['Bonds'].get('instrument', []) if is_label(v)}
        trades += _trades_from_sheet(sheets['Trades'], known, problems)
        trades += exports
        snaps, opens = _snapshot_from_sheet(sheets['Bonds'], known, problems)
        swap_snaps = _swapdv01_from_sheet(sheets['Swaps'], problems)
        futures = _futures_from_sheet(sheets['Swaps'])
        FUTURES_FILE.parent.mkdir(parents=True, exist_ok=True)
        FUTURES_FILE.write_text(json.dumps(futures or {}), encoding='utf-8')
        res.futures = len(futures or {})
        borrows = _borrows_from_sheets(sheets, known, problems)
    else:
        res.warnings.append(f'{workbook.name} not found (use "Create Excel template").')
        known |= set(code_to_instrument())
    mapping = code_to_instrument()
    if confirm.exists():
        t, p = parse_confirmations(confirm.read_text(encoding='utf-8-sig'), known, today)
        problems += p
        seen = {x['key'] for x in trades}
        for x in t:
            if x['key'] in seen:
                res.warnings.append(f'{x["code"]} {x["qty"]:+g} on {x["when"]:%Y-%m-%d} is in both the Excel and the '
                                    f'text file; booked once (from the Excel).')
            else:
                trades.append(x)
    res.warnings += problems

    # Reconcile trades first so a whole-book snapshot also sees pre-snapshot
    # trades in newly discovered exports, even for bonds omitted from the sheet.
    before = ledger.instrument_totals(ledger.holdings(df, mapping=mapping), mapping)
    have = ledger.known_refs(df)
    counts: dict[str, int] = {}
    new_ev = []
    superseded: set[str] = set()
    for t in sorted(trades, key=lambda x: x['when']):
        n = counts[t['key']] = counts.get(t['key'], 0) + 1
        ref = f'{t["key"]}#{n}'
        if ref in have:
            prior = df[df['ref'] == ref]
            if len(prior) != 1 or any(r.as_of != t['when'] or r.code != t['code'] or
                                      abs(float(r.qty) - t['qty']) > 1e-4 for r in prior.itertuples()):
                res.warnings.append(f'{t["src"]}: already-booked trade {ref} has changed; review the ledger')
            res.skipped_trades += 1
            continue
        legacy_key = t.get('legacy_key')
        if legacy_key:
            old = df[(df['source'] == 'confirmation') & (df['kind'] == 'delta') &
                     df['ref'].str.startswith(legacy_key + '#') & ~df['ref'].isin(superseded)]
            old_when = t.get('legacy_when')
            same_time = old[old['as_of'] == old_when] if old_when is not None else old
            matches = same_time[(same_time['code'] == ledger.canon(t['code'])) &
                                ((same_time['qty'].astype(float) - t['qty']).abs() <= 1e-4) &
                                same_time['note'].str.match(r'^[^\s]+\.xlsx(?:\s|$)', case=False)]
            if old_when is None and len(old):
                res.warnings.append(f'{t["src"]}: cannot reconcile existing trade {legacy_key} without its original 成交日')
                continue
            if len(same_time) and len(matches) == 0:
                res.warnings.append(f'{t["src"]}: existing trade {legacy_key} has conflicting details; review the ledger')
                continue
            if len(matches):
                original = matches.iloc[0]
                # Suppressing a shared ref would remove multiple audit rows.
                if (df['ref'] == original['ref']).sum() != 1:
                    res.warnings.append(f'{t["src"]}: ambiguous legacy trade {legacy_key}; review the ledger')
                    continue
                superseded.add(original['ref'])
                new_ev.append({'source': 'migration', 'kind': 'supersede', 'code': original['code'], 'qty': 0,
                               'as_of': original['as_of'], 'note': original['ref'],
                               'ref': 'X|' + original['ref']})
        px = f' @ {t["price"]:g}' if t['price'] is not None else ''
        new_ev.append({'source': 'confirmation', 'kind': 'delta', 'code': t['code'], 'qty': t['qty'], 'as_of': t['when'],
                       'note': f'{t["src"]}{px} {t["cpty"]} {t["note"]}'.strip(), 'ref': ref})
    ledger.append(new_ev)
    trade_ev = [e for e in new_ev if e['kind'] == 'delta']
    res.new_trades = len(trade_ev)
    for as_of in sorted(snaps):
        # the Bonds sheet is the whole bond book (the user's rule, 2026-12-08): a bond or curve label the app holds
        # at that time but the sheet does not list is 0
        now = ledger.load()
        booked = _booked(now)
        snap = dict(snaps[as_of])
        for c, v in ledger.holdings(now, upto=as_of, mapping=mapping).items():
            if c not in snap and abs(v) > 1e-9 and not c.upper().endswith('.IR'):
                snap[c] = 0.0
        todo = {c: q for c, q in snap.items() if _is_new(booked, as_of, c, q)}
        if not todo:
            continue
        # compare per book instrument: the codes of NCD1Y add up before they are compared with the app's NCD1Y
        expected = ledger.instrument_totals(ledger.holdings(now, upto=as_of, mapping=mapping), mapping)
        internal: dict[str, float] = {}
        for c, q in todo.items():
            internal[mapping.get(c, c)] = internal.get(mapping.get(c, c), 0.0) + q
        for inst, q in sorted(internal.items()):
            if abs(q - expected.get(inst, 0.0)) >= 0.05:
                res.messages.append(f'Snapshot {as_of:%Y-%m-%d %H:%M} {inst}: internal {q:g} vs app {expected.get(inst, 0.0):g} '
                                    f'({q - expected.get(inst, 0.0):+g}) - internal figure taken.')
        ledger.apply_snapshot(todo, as_of, note='inventory.xlsx')
        res.new_snapshot_lines += len(todo)
    # swap DV01 tables: stored as the notional of today's standard contract with that DV01
    for as_of in sorted(swap_snaps):
        sw = swap_snaps[as_of]
        now = ledger.load()
        booked = _booked(now)
        expected = ledger.holdings(now, upto=as_of, mapping=mapping)
        full = dict(sw['codes'])
        for c, v in expected.items():          # the table is the whole distribution of that index
            if c not in full and abs(v) > 1e-9 and any(c.upper().startswith(p) for p in sw['prefixes']):
                full[c] = 0.0
        todo = {c: d for c, d in full.items() if _is_new(booked, as_of, c, d / swap_dv01_k_per_mm(c))}
        if not todo:
            continue
        for c, d in sorted(todo.items()):
            k = swap_dv01_k_per_mm(c)
            app = expected.get(c, 0.0) * k
            if abs(d - app) >= 0.05:
                res.messages.append(f'SwapDV01 {as_of:%Y-%m-%d %H:%M} {c}: internal {d:+.1f}k vs app {app:+.1f}k '
                                    f'({d - app:+.1f}k/bp) - internal figure taken.')
        ledger.apply_snapshot({c: round(d / swap_dv01_k_per_mm(c), 4) for c, d in todo.items()}, as_of,
                              note='SwapDV01 (notional of the standard contract)')
        res.swap_lines += len(todo)
    # trades the app already booked itself the same day (Held / typed Holding) may now be counted twice
    app_src = {'package_fill', 'ticket_fill', 'manual_adj'}
    warned: set = set()
    for e in trade_ev:
        day = pd.Timestamp(e['as_of']).normalize()
        same = df[(df['code'] == e['code']) & df['source'].isin(app_src) & (df['as_of'].dt.normalize() == day)]
        if len(same) and abs(same['qty'].sum()) > 1e-9 and (e['code'], day) not in warned:
            warned.add((e['code'], day))
            res.warnings.append(f'{e["code"]} on {day:%Y-%m-%d}: the app already booked {same["qty"].sum():+g} from '
                                f'Held/typed holdings and the confirmations add {e["qty"]:+g}. If they are the same '
                                f'trade it is now counted twice - take a snapshot or correct the Holding.')

    after = ledger.instrument_totals(ledger.holdings(mapping=mapping), mapping)
    state = dict(state)
    for name, code in ledger.name_codes().items():       # drop the holding cached under the old name
        old = state.pop(name, None)
        if old and old.get('open_px') is not None:
            state[code] = {'open_px': old['open_px'], **(state.get(code) or {})}
    for c in mapping:                      # a mapped code's quantity lives in its instrument's holding
        if c in state and state[c].get('holding') is not None:
            state[c] = {**state[c], 'holding': None}
    for c, v in after.items():
        if abs(v - before.get(c, 0.0)) > 1e-9 or c not in state:
            entry = dict(state.get(c) or {})
            entry['holding'] = v
            state[c] = entry
            if abs(v - before.get(c, 0.0)) > 1e-9:
                res.holdings_changed.append(f'{c} {before.get(c, 0.0):g} -> {v:g}')
    for c, ytm in opens.items():             # open yield from the Bonds sheet, for the P&L
        state[c] = {**(state.get(c) or {}), 'open_px': ytm}
    if borrows is not None:
        BORROW_FILE.parent.mkdir(parents=True, exist_ok=True)
        BORROW_FILE.write_text(json.dumps(borrows, indent=1, ensure_ascii=False), encoding='utf-8')
        res.borrows = len(borrows)
    _stamp(workbook, confirm, res)
    return res, state


def _mtime(p: Path):
    return p.stat().st_mtime if p.exists() else None


def _stamp(workbook: Path, confirm: Path, res: ImportResult) -> None:
    import json
    READ_STAMP.parent.mkdir(parents=True, exist_ok=True)
    READ_STAMP.write_text(json.dumps({
        'at': f'{pd.Timestamp.now():%Y-%m-%d %H:%M}', 'workbook': str(workbook), 'confirm': str(confirm),
        'workbook_mtime': _mtime(workbook), 'confirm_mtime': _mtime(confirm),
        'names_mtime': _mtime(ledger.NAME_MAP_FILE),
        'trade_mtime': max((_mtime(p) for p in trade_files()), default=None),
        'new_trades': res.new_trades, 'new_snapshot_lines': res.new_snapshot_lines, 'borrows': res.borrows}), encoding='utf-8')


def read_status() -> dict:
    """{'at': last read time or None, 'stale': [file names edited since that read]}."""
    import json
    try:
        st = json.loads(READ_STAMP.read_text(encoding='utf-8'))
    except Exception:
        st = {}
    stale = []
    for p, key in ((WORKBOOK, 'workbook_mtime'), (CONFIRM_TXT, 'confirm_mtime'), (ledger.NAME_MAP_FILE, 'names_mtime')):
        m = _mtime(p)
        if m is not None and (st.get(key) is None or m > st[key] + 1):
            stale.append(p.name)
    newest = max((_mtime(p) for p in trade_files()), default=None)
    if newest is not None and (st.get('trade_mtime') is None or newest > st['trade_mtime'] + 1):
        stale.append(f'{TRADE_DIR.name}/')
    return {'at': st.get('at'), 'stale': stale}
