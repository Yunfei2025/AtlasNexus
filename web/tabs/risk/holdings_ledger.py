# -*- coding: utf-8 -*-
"""Append-only holdings ledger for Summary > Tickets.

Holdings come from two places: the internal system (a snapshot you read off its screen) and the fills you mark
in the app. The ledger records every change with its source so the two never get mixed up or counted twice.

Event kinds
  set    the holding IS this quantity at ``as_of`` (an internal snapshot, a migration, a manual correction)
  delta  the holding changed by this quantity at ``as_of`` (a ticket fill, a package fill, a maturity)

Holding(code) = replay of its events in ``as_of`` order: a ``set`` resets, a ``delta`` adds. A fill that is
dated after a snapshot therefore adds to it; a fill dated before the snapshot is already inside the snapshot and
is ignored (it is overwritten by the ``set``). That is the rule that stops an internal screen that already
contains today's trades from being topped up by the same fills again.

``ticket_book.json`` stays the working cache the table reads; ``record_diff`` keeps the ledger in step with it
and ``reconcile`` compares the ledger with an internal snapshot.
"""

from __future__ import annotations

import re

import pandas as pd

from settings.paths import DIR_INPUT, DIR_INVENTORY

LEDGER_FILE = DIR_INVENTORY / 'ticket_ledger.csv'
# kept by hand, one row per bond: name (as the trade export writes it), code, instrument (curve label, optional)
NAME_MAP_FILE = DIR_INPUT / 'bond_codes.xlsx'
COLS = ['logged', 'as_of', 'source', 'kind', 'code', 'qty', 'note', 'ref']
SOURCES = ('internal_snapshot', 'confirmation', 'ticket_fill', 'package_fill', 'manual_adj', 'seed', 'migration', 'maturity')
_EPS = 1e-9
OPENING = pd.Timestamp('2000-01-01')
_CREDIT = re.compile(r'^(LGB|NCD|MTN|ICP)-?(\d+[MY])$', re.IGNORECASE)


def canon(name) -> str:
    """One spelling per credit curve label: LGB-5Y / lgb5y -> LGB5Y (likewise NCD, MTN, ICP). CGB-nY / CDB-nY are
    left alone (they resolve to on-the-run bonds) and so are real codes."""
    text = str(name or '').strip()
    m = _CREDIT.match(text)
    return f'{m[1].upper()}{m[2].upper()}' if m else text


def manual_map() -> list[dict]:
    """[{name, code, instrument}] from bond_codes.xlsx. Rows with no code yet are skipped; name and instrument are
    '' when blank. A bare code (260210) gets .IB."""
    try:
        df = pd.read_excel(NAME_MAP_FILE, dtype=str).fillna('')
    except FileNotFoundError:
        return []
    out = []
    for r in df.to_dict('records'):
        name, code, inst = (str(r.get(k, '')).strip() for k in ('name', 'code', 'instrument'))
        if code:
            out.append({'name': name, 'code': f'{code}.IB' if code.isdigit() else code, 'instrument': canon(inst)})
    return out


def name_codes() -> dict[str, str]:
    return {m['name']: m['code'] for m in manual_map() if m['name']}


def _now() -> pd.Timestamp:
    return pd.Timestamp.now().floor('s')


def load(raw: bool = False) -> pd.DataFrame:
    try:
        df = pd.read_csv(LEDGER_FILE, dtype={'code': str, 'note': str, 'source': str, 'kind': str, 'ref': str})
    except (FileNotFoundError, pd.errors.EmptyDataError):
        return pd.DataFrame(columns=COLS)
    if 'ref' not in df:
        df['ref'] = ''
    df[['note', 'ref']] = df[['note', 'ref']].fillna('')
    df['code'] = df['code'].map(canon)          # older rows may carry the hyphenated labels
    df['as_of'] = pd.to_datetime(df['as_of'], format='ISO8601')
    df['logged'] = pd.to_datetime(df['logged'], format='ISO8601')
    # Export date migrations retain the original audit rows but remove them
    # from replay. Markers and replacements are appended in the same batch.
    if not raw:
        superseded = set(df.loc[df['kind'] == 'supersede', 'note'])
        df = df[(df['kind'] != 'supersede') &
                ~((df['source'] == 'confirmation') & df['ref'].isin(superseded))].copy()
    # bonds booked under their name move to the code given in bond_codes.xlsx (the file itself is not rewritten).
    # A snapshot's 0 for the old name is dropped so that it cannot overwrite the code's own figure.
    names = name_codes()
    named = df['code'].isin(list(names))
    df = df[~(named & (df['kind'] == 'set') & (pd.to_numeric(df['qty']) == 0))].copy()
    df['code'] = df['code'].map(lambda c: names.get(c, c))
    return df


def append(events: list[dict]) -> None:
    """Append events (dicts with kind, code, qty, source and optional as_of / note / ref) to the ledger file.
    ``ref`` is a stable key for events that come from a file, so re-reading the same file never books them twice."""
    if not events:
        return
    now = _now()
    rows = [{'logged': now, 'as_of': pd.Timestamp(e.get('as_of') or now), 'source': e['source'], 'kind': e['kind'],
             'code': e['code'], 'qty': round(float(e['qty']), 4), 'note': e.get('note') or '',
             'ref': e.get('ref') or ''} for e in events]
    LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(rows, columns=COLS).to_csv(LEDGER_FILE, mode='a', index=False, header=not LEDGER_FILE.exists())


def holdings(df: pd.DataFrame | None = None, upto: pd.Timestamp | None = None,
             mapping: dict[str, str] | None = None) -> dict[str, float]:
    """Replay the ledger into {key: holding MM}; ``upto`` ignores events dated after it.

    Keys are real bond codes and book instruments. ``mapping`` ({real code: book instrument}, e.g. 112604058.IB ->
    NCD-1Y) matters for one rule: what is booked on the instrument itself (Done / typed in the app) is not allocated
    to a code, so an internal snapshot of any of its codes - which already contains those trades - resets that
    unallocated amount to 0. Use instrument_totals() for the per-instrument position."""
    df = load() if df is None else df
    if upto is not None:
        df = df[df['as_of'] <= upto]
    mapping = mapping or {}
    out: dict[str, float] = {}
    for r in df.sort_values(['as_of', 'logged'], kind='stable').itertuples():
        out[r.code] = float(r.qty) if r.kind == 'set' else out.get(r.code, 0.0) + float(r.qty)
        if r.kind == 'set' and r.source == 'internal_snapshot' and r.code in mapping:
            out[mapping[r.code]] = 0.0
    return {c: round(v, 4) for c, v in out.items()}


def instrument_totals(by_key: dict[str, float], mapping: dict[str, str] | None = None) -> dict[str, float]:
    """Roll real codes up to their book instrument: instrument = its unallocated amount + its codes."""
    mapping = mapping or {}
    out: dict[str, float] = {}
    for k, v in by_key.items():
        inst = mapping.get(k, k)
        out[inst] = round(out.get(inst, 0.0) + v, 4)
    return out


def cache_holdings(state: dict) -> dict[str, float]:
    """{code: holding} from the ticket_book.json state, skipping the package bookkeeping entry."""
    out = {}
    for c, e in state.items():
        if c.startswith('__') or not isinstance(e, dict):
            continue
        try:
            v = float(e.get('holding'))
        except (TypeError, ValueError):
            continue
        if v == v:
            out[c] = v
    return out


def record_diff(before: dict, after: dict, source: str, kind: str = 'delta', note: str = '') -> int:
    """Log what changed between two holdings dicts. ``delta`` writes the change, ``set`` writes the new level.
    Returns the number of events written."""
    ev = []
    for c in sorted(set(before) | set(after)):
        b, a = before.get(c, 0.0), after.get(c, 0.0)
        if abs(a - b) < _EPS:
            continue
        ev.append({'source': source, 'kind': kind, 'code': c, 'qty': (a - b) if kind == 'delta' else a, 'note': note})
    append(ev)
    return len(ev)


def ensure_seeded(state: dict) -> bool:
    """First use: the holdings already in ticket_book.json become the opening ``set`` events (source migration)."""
    if LEDGER_FILE.exists():
        return False
    cur = cache_holdings(state)
    # dated before everything: the first snapshot you read in replaces these typed holdings, and trades dated
    # before that snapshot stay inside it
    append([{'source': 'migration', 'kind': 'set', 'code': c, 'qty': v, 'as_of': OPENING,
             'note': 'opening balance from ticket_book.json'} for c, v in sorted(cur.items())])
    if not LEDGER_FILE.exists():   # nothing held yet: still mark the ledger as started
        LEDGER_FILE.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(columns=COLS).to_csv(LEDGER_FILE, index=False)
    return True


def parse_snapshot(text: str, known_codes: set[str] | None = None) -> tuple[dict[str, float], list[str]]:
    """Parse pasted/typed lines ``code qty`` (separators: space, comma, tab, ``=``) into {code: qty}.

    Returns (snapshot, problems). Lines that do not parse, repeated codes and codes not in ``known_codes``
    (matched case-insensitively) are reported rather than guessed, because photographed numbers misread easily."""
    snap: dict[str, float] = {}
    problems: list[str] = []
    lookup = {k.upper(): k for k in known_codes} if known_codes else None
    for n, line in enumerate(text.splitlines(), 1):
        s = line.strip()
        if not s or s.startswith('#'):
            continue
        parts = [p for p in s.replace(',', ' ').replace('\t', ' ').replace('=', ' ').split(' ') if p]
        if len(parts) != 2:
            problems.append(f'line {n}: expected "code qty", got "{s}"')
            continue
        code, q = parts
        try:
            qty = float(q)
        except ValueError:
            problems.append(f'line {n}: quantity "{q}" is not a number')
            continue
        if lookup is not None:
            if code.upper() not in lookup:
                problems.append(f'line {n}: unknown code "{code}"')
                continue
            code = lookup[code.upper()]
        if code in snap:
            problems.append(f'line {n}: {code} appears twice')
            continue
        snap[code] = qty
    return snap, problems


def reconcile(snapshot: dict[str, float], as_of: pd.Timestamp, cache: dict[str, float] | None = None,
              df: pd.DataFrame | None = None, tol: float = 0.05) -> pd.DataFrame:
    """Compare an internal snapshot taken at ``as_of`` with what the app expects at that moment.

    Expected = ledger replayed up to ``as_of`` (fills after the snapshot are excluded, so a screen that
    already holds today's trades is compared like with like). A code the app holds but the snapshot omits counts
    as internal 0 and is flagged in_snapshot False. Returns code, app, internal, diff, in_snapshot for |diff| >= tol."""
    expected = holdings(df, upto=as_of)
    if cache is not None:
        for c, v in cache.items():
            expected.setdefault(c, v)
    rows = []
    for c in sorted(set(expected) | set(snapshot)):
        app, internal = expected.get(c, 0.0), snapshot.get(c, 0.0)
        if abs(internal - app) >= tol:
            rows.append({'code': c, 'app': round(app, 4), 'internal': round(internal, 4),
                         'diff': round(internal - app, 4), 'in_snapshot': c in snapshot})
    return pd.DataFrame(rows, columns=['code', 'app', 'internal', 'diff', 'in_snapshot'])


def known_refs(df: pd.DataFrame | None = None) -> set[str]:
    df = load() if df is None else df
    return {r for r in df['ref'] if r}


def apply_snapshot(snapshot: dict[str, float], as_of: pd.Timestamp, accept: set[str] | None = None,
                   note: str = '') -> list[str]:
    """Write the accepted snapshot lines as ``set`` events at ``as_of`` and return their codes.

    ``accept`` None = every code in the snapshot. Codes in the snapshot that the app already matches are
    written too, so the snapshot becomes the new anchor for later fills."""
    codes = [c for c in sorted(snapshot) if accept is None or c in accept]
    append([{'source': 'internal_snapshot', 'kind': 'set', 'code': c, 'qty': snapshot[c], 'as_of': as_of, 'note': note,
             'ref': f'S|{as_of:%Y-%m-%d %H:%M}|{c}'}
            for c in codes])
    return codes
