# -*- coding: utf-8 -*-
"""Read the inventory workbook and the confirmations text into the holdings ledger and the borrow book.

You edit two files outside the app and press "Read inventory files" in Summary > Risk:

  ../inventory/inventory.xlsx  sheets  Snapshot   internal inventory read off the other computer
                                       Trades     confirmed trades (same fields as the text file)
                                       Borrows    one row per bond borrow (replaces the stored borrow book)
                                       Collateral one row per collateral bond, linked to a borrow by ref
  ../inventory/confirmations.txt one trade per line, e.g.  2026-12-06 S 2400001.IB 50 @ 1.8300 BrokerX
                               the app's own ticket lines also work:  bid 2600006.IB 200MM @ 1.8300

Reading is repeatable: every trade and snapshot line carries a key, and a line already in the ledger is skipped, so
you can keep appending to the same files and press the button again. Rules for dates: a Snapshot date without a
time is the OPENING of that day (it does not contain that day's trades); a trade date without a time falls during
that day, after the opening snapshot. Put a time on a snapshot taken after the day's trades.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from settings.paths import DIR_INPUT, DIR_INVENTORY
from . import holdings_ledger as ledger

# all four files live in ../inventory, outside the git-synced ../input (DIR_INPUT is only read for bond codes)
WORKBOOK = DIR_INVENTORY / 'inventory.xlsx'
CONFIRM_TXT = DIR_INVENTORY / 'confirmations.txt'
BORROW_FILE = DIR_INVENTORY / 'borrow_book.json'
READ_STAMP = DIR_INVENTORY / 'last_read.json'

SHEETS = {
    'Snapshot': ['as_of', 'code', 'qty_mm'],
    'Trades': ['trade_id', 'date', 'time', 'side', 'code', 'qty_mm', 'price', 'counterparty', 'note'],
    'Borrows': ['ref', 'borrowed_code', 'face_mm', 'start', 'end', 'fee_bp', 'counterparty', 'margin_pct',
                'status', 'note'],
    'Collateral': ['ref', 'collateral_code', 'face_mm', 'haircut_pct'],
}
_BUY = {'b', 'buy', 'bid', 'receive', 'rec', 'long', '买', '买入'}
_SELL = {'s', 'sell', 'offer', 'pay', 'short', '卖', '卖出'}
_DATE = re.compile(r'^(\d{4})[-/.]?(\d{1,2})[-/.]?(\d{1,2})$')
_TIME = re.compile(r'^\d{1,2}:\d{2}(:\d{2})?$')
_CODE = re.compile(r'^[0-9A-Za-z_\-]+\.[A-Za-z]{2,3}$')
_MIDDAY = pd.Timedelta(hours=12)


@dataclass
class ImportResult:
    messages: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    new_trades: int = 0
    skipped_trades: int = 0
    new_snapshot_lines: int = 0
    borrows: int = 0
    holdings_changed: list[str] = field(default_factory=list)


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
    if isinstance(v, str):
        m = _DATE.match(v)
        if m:
            return pd.Timestamp(int(m[1]), int(m[2]), int(m[3]))
    try:
        t = pd.Timestamp(v)
    except (ValueError, TypeError):
        return None
    return None if pd.isna(t) else t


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

def make_template(path: Path = WORKBOOK) -> bool:
    """Write an empty workbook with the four sheets and a README; never overwrites an existing file."""
    if path.exists():
        return False
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    ws = wb.active
    ws.title = 'README'
    for r in (
        'Edit the sheets, save, then press "Read inventory files" in the app (Summary > Risk).',
        'The first time, put your whole internal inventory in Snapshot: it replaces whatever was typed in the app before. '
        'Snapshot: internal inventory. as_of with no time = opening of that day (excludes that day\'s trades); '
        'add a time if the snapshot already contains the day\'s trades. qty_mm: long +, short -.',
        'Trades: confirmed trades. side = B/S (or bid/offer/receive/pay). qty_mm > 0, the side gives the sign. '
        'date only = during that day. trade_id optional (broker reference); without it the line is keyed by its content.',
        'Borrows: one row per borrow, ref is your own label (B1, B2...). status = open / returned / rolled. '
        'Keep returned rows if you like: only open ones are checked. margin_pct = collateral value required as % of '
        'the borrowed bond value (100 if none).',
        'Collateral: one row per pledged bond, ref = the borrow it backs. haircut_pct = discount the broker applies.',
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
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return True


def _read_sheets(path: Path) -> dict[str, pd.DataFrame]:
    xl = pd.ExcelFile(path)
    out = {}
    for name, cols in SHEETS.items():
        df = xl.parse(name, dtype=object) if name in xl.sheet_names else pd.DataFrame(columns=cols)
        df.columns = [str(c).strip() for c in df.columns]
        out[name] = df
    return out


def _missing_cols(df: pd.DataFrame, sheet: str) -> list[str]:
    need = SHEETS[sheet]
    return [c for c in need if c not in df.columns and c not in ('trade_id', 'time', 'price', 'counterparty', 'note',
                                                                 'margin_pct', 'haircut_pct', 'fee_bp')]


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


def _snapshot_from_sheet(df: pd.DataFrame, known: set[str], problems: list[str]) -> dict[pd.Timestamp, dict[str, float]]:
    snaps: dict[pd.Timestamp, dict[str, float]] = {}
    for i, r in df.iterrows():
        if all(_clean(r.get(c)) is None for c in SHEETS['Snapshot']):
            continue
        line = f'inventory.xlsx Snapshot row {i + 2}'
        as_of, code, qty = _date(r.get('as_of')), _clean(r.get('code')), _num(r.get('qty_mm'))
        if as_of is None or code is None or qty is None:
            problems.append(f'{line}: needs as_of, code and qty_mm, skipped')
            continue
        code = _check_code(str(code), known, line, problems)
        if code is None:
            continue
        if code in snaps.setdefault(as_of, {}):
            problems.append(f'{line}: {code} appears twice for {as_of}, kept the first')
            continue
        snaps[as_of][code] = qty
    return snaps


def _borrows_from_sheets(sheets: dict[str, pd.DataFrame], known: set[str], problems: list[str]) -> list[dict]:
    borrows, refs = [], set()
    for i, r in sheets['Borrows'].iterrows():
        if all(_clean(r.get(c)) is None for c in SHEETS['Borrows']):
            continue
        line = f'inventory.xlsx Borrows row {i + 2}'
        ref, code, face = _clean(r.get('ref')), _clean(r.get('borrowed_code')), _num(r.get('face_mm'))
        start, end = _date(r.get('start')), _date(r.get('end'))
        if ref is None or code is None or face is None or face <= 0 or start is None or end is None:
            problems.append(f'{line}: needs ref, borrowed_code, face_mm > 0, start and end, skipped')
            continue
        ref = str(ref)
        if ref in refs:
            problems.append(f'{line}: ref {ref} used twice, skipped')
            continue
        if end < start:
            problems.append(f'{line}: end is before start, skipped')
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
    by_ref = {b['ref']: b for b in borrows}
    for i, r in sheets['Collateral'].iterrows():
        if all(_clean(r.get(c)) is None for c in SHEETS['Collateral']):
            continue
        line = f'inventory.xlsx Collateral row {i + 2}'
        ref, code, face = _clean(r.get('ref')), _clean(r.get('collateral_code')), _num(r.get('face_mm'))
        if ref is None or code is None or face is None or face <= 0:
            problems.append(f'{line}: needs ref, collateral_code and face_mm > 0, skipped')
            continue
        if str(ref) not in by_ref:
            problems.append(f'{line}: ref {ref} has no row in Borrows, skipped')
            continue
        code = _check_code(str(code), known, line, problems)
        if code is None:
            continue
        hc = _num(r.get('haircut_pct'))
        by_ref[str(ref)]['collateral'].append({'code': code, 'face': face, 'haircut_pct': 0.0 if hc is None else hc})
    return borrows


def load_borrows() -> list[dict]:
    try:
        import json
        return json.loads(BORROW_FILE.read_text(encoding='utf-8'))
    except Exception:
        return []


# ── the import ───────────────────────────────────────────────────────────────────────────────

def import_files(state: dict, workbook: Path = WORKBOOK, confirm: Path = CONFIRM_TXT,
                 today: pd.Timestamp | None = None) -> tuple[ImportResult, dict]:
    """Read both files into the ledger and the borrow book. Returns (result, new ticket_book state); the caller
    saves the state. Nothing is written when a file is unreadable."""
    import json
    res = ImportResult()
    ledger.ensure_seeded(state)
    df = ledger.load()
    known = _known_codes(set(df['code']) | set(ledger.cache_holdings(state)))
    problems: list[str] = []
    trades: list[dict] = []
    snaps: dict = {}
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
        trades += _trades_from_sheet(sheets['Trades'], known, problems)
        snaps = _snapshot_from_sheet(sheets['Snapshot'], known, problems)
        borrows = _borrows_from_sheets(sheets, known, problems)
    else:
        res.messages.append(f'{workbook.name} not found (use "Create Excel template").')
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

    # snapshots first, then trades (the ledger replays by time, so the order of writing does not matter)
    before = ledger.holdings(df)
    have = ledger.known_refs(df)
    for as_of in sorted(snaps):
        snap = snaps[as_of]
        todo = {c: q for c, q in snap.items() if f'S|{as_of:%Y-%m-%d %H:%M}|{c}' not in have}
        if not todo:
            continue
        expected = ledger.holdings(df, upto=as_of)
        for c, q in sorted(todo.items()):
            if abs(q - expected.get(c, 0.0)) >= 0.05:
                res.messages.append(f'Snapshot {as_of:%Y-%m-%d %H:%M} {c}: internal {q:g} vs app {expected.get(c, 0.0):g} '
                                    f'({q - expected.get(c, 0.0):+g}) - internal figure taken.')
        ledger.apply_snapshot(todo, as_of, note='inventory.xlsx')
        res.new_snapshot_lines += len(todo)
    counts: dict[str, int] = {}
    new_ev = []
    for t in sorted(trades, key=lambda x: x['when']):
        n = counts[t['key']] = counts.get(t['key'], 0) + 1   # identical lines are separate fills: key#1, key#2
        ref = f'{t["key"]}#{n}'
        if ref in have:
            res.skipped_trades += 1
            continue
        px = f' @ {t["price"]:g}' if t['price'] is not None else ''
        new_ev.append({'source': 'confirmation', 'kind': 'delta', 'code': t['code'], 'qty': t['qty'], 'as_of': t['when'],
                       'note': f'{t["src"]}{px} {t["cpty"]} {t["note"]}'.strip(), 'ref': ref})
    ledger.append(new_ev)
    res.new_trades = len(new_ev)

    # trades the app already booked itself the same day (Held / typed Holding) may now be counted twice
    app_src = {'package_fill', 'ticket_fill', 'manual_adj'}
    warned: set = set()
    for e in new_ev:
        day = pd.Timestamp(e['as_of']).normalize()
        same = df[(df['code'] == e['code']) & df['source'].isin(app_src) & (df['as_of'].dt.normalize() == day)]
        if len(same) and abs(same['qty'].sum()) > 1e-9 and (e['code'], day) not in warned:
            warned.add((e['code'], day))
            res.warnings.append(f'{e["code"]} on {day:%Y-%m-%d}: the app already booked {same["qty"].sum():+g} from '
                                f'Held/typed holdings and the confirmations add {e["qty"]:+g}. If they are the same '
                                f'trade it is now counted twice - take a snapshot or correct the Holding.')

    after = ledger.holdings()
    state = dict(state)
    for c, v in after.items():
        if abs(v - before.get(c, 0.0)) > 1e-9 or c not in state:
            entry = dict(state.get(c) or {})
            entry['holding'] = v
            state[c] = entry
            if abs(v - before.get(c, 0.0)) > 1e-9:
                res.holdings_changed.append(f'{c} {before.get(c, 0.0):g} -> {v:g}')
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
        'new_trades': res.new_trades, 'new_snapshot_lines': res.new_snapshot_lines, 'borrows': res.borrows}), encoding='utf-8')


def read_status() -> dict:
    """{'at': last read time or None, 'stale': [file names edited since that read]}."""
    import json
    try:
        st = json.loads(READ_STAMP.read_text(encoding='utf-8'))
    except Exception:
        st = {}
    stale = []
    for p, key in ((WORKBOOK, 'workbook_mtime'), (CONFIRM_TXT, 'confirm_mtime')):
        m = _mtime(p)
        if m is not None and (st.get(key) is None or m > st[key] + 1):
            stale.append(p.name)
    return {'at': st.get('at'), 'stale': stale}
