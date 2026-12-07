import json

import pandas as pd
import pytest

import web.tabs.market.data as M

TODAY = pd.Timestamp.today().normalize()


def _info(rows):
    """rows: code -> (issued days ago, years left, volume yi, balance)"""
    return pd.DataFrame({
        '起息日期': [TODAY - pd.Timedelta(days=r[0]) for r in rows.values()],
        '到期日期': [TODAY + pd.Timedelta(days=int(r[1] * 365)) for r in rows.values()],
        '证券全称': ['2026年记账式附息国债'] * len(rows),
        '成交量': [r[2] * 1e8 for r in rows.values()],
        '债券余额:亿': [r[3] for r in rows.values()],
    }, index=list(rows))


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(M, 'DIR_INPUT', tmp_path)
    monkeypatch.setattr(M, '_OTR_STICKY_STATE_PATH', str(tmp_path / 'state.json'))
    monkeypatch.setattr(M, '_OTR_VOLUME_HISTORY_PATH', str(tmp_path / 'vol.json'))
    monkeypatch.setattr(M, '_OTR_PINS_PATH', str(tmp_path / 'pins.json'))

    def run(rows, state=None, history=None, pins=None):
        _info(rows).to_pickle(tmp_path / 'TBond-InstrumentInfo.pkl')
        for path, data in (('state.json', state), ('vol.json', history), ('pins.json', pins)):
            if data is not None:
                (tmp_path / path).write_text(json.dumps(data))
        return M._select_on_the_run_bonds('TBond', ['10Y', '30Y'])
    return run


def test_volume_not_turnover_and_leaves_small_new_issue(env):
    # held 30Y = a small new issue: high turnover, low volume -> replaced by the most traded bond
    rows = {'NEW30': (40, 29.9, 24, 500), 'BIG30': (110, 29.7, 870, 2920), 'TEN': (110, 9.7, 492, 5211)}
    assert env(rows, state={'TBond': {'30Y': 'NEW30'}})['30Y'] == 'BIG30'


def test_near_tie_goes_to_newer_issue(env):
    rows = {'OLD30': (160, 29.6, 884, 3180), 'NEW30': (110, 29.7, 871, 2920), 'TEN': (110, 9.7, 492, 5211)}
    assert env(rows)['30Y'] == 'NEW30'


def test_sticky_until_leader_trades_margin_times(env):
    rows = {'A': (200, 9.5, 100, 5000), 'B': (100, 9.6, 140, 5000)}
    assert env(rows, state={'TBond': {'10Y': 'A'}})['10Y'] == 'A'          # 140 < 1.5 x 100: stay
    rows = {'A': (200, 9.5, 100, 5000), 'B': (100, 9.6, 160, 5000)}
    assert env(rows)['10Y'] == 'B'                                       # avg B 150 >= 1.5 x avg A 100


def test_older_bond_can_take_over(env):
    rows = {'OLD': (300, 9.2, 1386, 3690), 'NEW': (150, 9.6, 240, 2510)}
    assert env(rows, state={'TBond': {'10Y': 'NEW'}})['10Y'] == 'OLD'


def test_average_damps_one_day_spike(env):
    d = [f'{TODAY - pd.Timedelta(days=k):%Y-%m-%d}' for k in (4, 3, 2, 1)]
    hist = {'TBond': {day: {'A': 300e8, 'B': 100e8} for day in d}}      # stored as raw Wind volume
    rows = {'A': (200, 9.5, 100, 5000), 'B': (100, 9.6, 400, 5000)}     # B spikes today only
    assert env(rows, state={'TBond': {'10Y': 'A'}}, history=hist)['10Y'] == 'A'


def test_pin_and_no_volume(env):
    rows = {'A': (200, 9.5, 900, 5000), 'B': (100, 9.6, 100, 5000)}
    assert env(rows, pins={'TBond': {'10Y': 'B'}})['10Y'] == 'B'
    assert env(rows, pins={'TBond': {'10Y': 'GONE'}})['10Y'] in ('A', 'B')       # a stale pin is ignored
    rows = {'A': (200, 9.5, 0, 5000), 'B': (100, 9.6, 0, 5000)}
    (M.DIR_INPUT / 'vol.json').unlink()
    (M.DIR_INPUT / 'pins.json').write_text('{}')
    assert env(rows, state={'TBond': {'10Y': 'A'}})['10Y'] == 'A'
