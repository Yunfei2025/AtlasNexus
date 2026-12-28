import pandas as pd
import pytest

from web.tabs.risk import actual_dv01 as A, inventory_files as F
from web.tabs.risk.charts import build_dv01_ladder_fig

TENORS = ['3M', '6M', '9M', '1Y', '2Y', '5Y', '10Y', '20Y', '30Y']
COLS = [*A.LADDER_COLS, 'Other']


def _pos():
    def bucket(d):
        return '1Y' if d < 1.5 else '5Y' if d < 7 else '10Y' if d < 12 else '30Y'
    return {'tenor_order': TENORS, 'kt_cols': COLS, 'dur_to_tenor': bucket, 'otr_cgb': {'10Y': 'T10.IB'},
            'bond_type': A.bond_typer(info={'CGB': {'T10.IB'}}),
            # target: CGB-10Y 100MM, DV01 0.09 MM/bp (booked under the curve label, held as the on-the-run bond)
            'code_kt': {'CGB-10Y': {('10Y', 'CGB'): 0.09}},
            'gross_pos': {'CGB-10Y': {'BetaLong': 100.0, 'BetaDV01Long': 0.09}}}


def test_grid_matches_target_for_a_matched_position_and_buckets_the_rest():
    grid, skipped = A.build_actual_grid(
        _pos(), {'T10.IB': 100.0, 'X.IB': -50.0, 'LGB5Y': 20.0, 'FR007S5Y.IR': 200.0, 'FR007S1Y.IR': -300.0, 'Z.IB': 5.0},
        {'T10.IB': (1.8, 8.0), 'X.IB': (1.5, 4.0)}, {'T2703.CFE': 35.0, 'TL2703': -10.0, 'BAD': 1.0})
    assert grid['10Y']['CGB'] == pytest.approx(0.09)             # target's DV01 per MM, not the bond's own 8.0
    assert grid['5Y']['Other bonds'] == pytest.approx(-50 * 4e-4)
    assert grid['5Y']['LGB'] == pytest.approx(20 * 5 * 0.92e-4)
    assert grid['5Y']['Swaps'] == pytest.approx(200 * F.swap_dv01_k_per_mm('FR007S5Y.IR') / 1000, abs=1e-4)
    assert grid['1Y']['Swaps'] < 0
    assert grid['10Y']['Futures'] == 0.035 and grid['30Y']['Futures'] == -0.01
    assert skipped == ['Z.IB']                                     # no duration anywhere


def test_figure_has_a_hatched_actual_stack():
    grid = {t: {c: 0.0 for c in COLS} for t in TENORS}
    tgt, act = {t: dict(v) for t, v in grid.items()}, {t: dict(v) for t, v in grid.items()}
    tgt['5Y']['CGB'], act['5Y']['CGB'] = 1.0, 0.6
    fig = build_dv01_ladder_fig(tgt, TENORS, act)
    names = [t.name for t in fig.data]
    assert 'CGB target' in names and 'CGB actual' in names
    a = fig.data[names.index('CGB actual')]
    assert a.marker.pattern.shape == '/' and a.offsetgroup == 'actual'
    assert any('gap +0.40' in (n.text or '') for n in fig.layout.annotations)
    assert [t.name for t in build_dv01_ladder_fig(tgt, TENORS).data] == ['CGB']


def test_futures_rows_of_the_swaps_sheet():
    df = pd.DataFrame([[20261207, 'FR007S5Y.IR', 100], [None, 't2703.cfe', 35], [None, 'TF2703', None]],
                      columns=F.SHEETS['Swaps'])
    assert F._futures_from_sheet(df) == {'T2703.CFE': 35.0}
    problems = []
    assert list(F._swapdv01_from_sheet(df, problems).values())[0]['codes'] == {'FR007S5Y.IR': 100.0} and not problems


def test_bond_types():
    f = A.bond_typer({'X.IB': 'NCD1Y'}, {'Y.IB': '26四川债85', 'Z.IB': '26超长特别国债06'}, {'CDB': {'260210.IB'}})
    got = [f(c) for c in ('X.IB', 'Y.IB', 'Z.IB', '260210.IB', '2600006.IB', '112604058.IB', 'MTN3Y', 'CGB-10Y', '26浙江26')]
    assert got == ['NCD', 'LGB', 'CGB', 'CDB', 'CGB', 'NCD', 'Other bonds', 'CGB', 'LGB']


def test_actual_grid_loads_cross_version_bond_info(tmp_path, monkeypatch):
    from settings import paths
    from web.tabs.risk import holdings_ledger, ticket_prices, tickets

    info = pd.DataFrame({'收盘收益率(%)': [1.623], '修正久期': [8.6647],
                         '到期日': pd.to_datetime(['2036-07-08'])}, index=['260210.IB'])
    info.to_pickle(tmp_path / 'CBond-InstrumentInfo.pkl')
    monkeypatch.setattr(paths, 'DIR_INPUT', tmp_path)
    monkeypatch.setattr(ticket_prices, 'DIR_INPUT', tmp_path)
    monkeypatch.setattr(F, 'code_to_instrument', lambda: {})
    monkeypatch.setattr(holdings_ledger, 'manual_map', lambda: [])
    monkeypatch.setattr(tickets, '_load_state', lambda: {'260210.IB': {'holding': 760.0}})
    monkeypatch.setattr(F, 'load_futures_dv01', lambda: {})
    monkeypatch.setattr(pd, 'read_pickle', lambda *_args, **_kwargs: (_ for _ in ()).throw(NotImplementedError()))

    pos = _pos()
    pos['bond_type'] = A.load_bond_typer()
    grid, skipped = A.load_actual_grid(pos)
    assert '260210.IB' not in skipped
    assert grid['10Y']['CDB'] == pytest.approx(760 * 8.6647e-4, abs=1e-4)


def test_bond_typer_loads_cross_version_info(tmp_path, monkeypatch):
    from settings import paths
    from web.tabs.risk import holdings_ledger

    pd.DataFrame(index=['999999.IB']).to_pickle(tmp_path / 'CBond-InstrumentInfo.pkl')
    monkeypatch.setattr(paths, 'DIR_INPUT', tmp_path)
    monkeypatch.setattr(F, 'code_to_instrument', lambda: {})
    monkeypatch.setattr(holdings_ledger, 'manual_map', lambda: [])
    monkeypatch.setattr(pd, 'read_pickle', lambda *_args, **_kwargs: (_ for _ in ()).throw(NotImplementedError()))
    assert A.load_bond_typer()('999999.IB') == 'CDB'
