"""Regression coverage for pandas datetime pickle compatibility."""

import importlib.util
import io
import os
import pickle
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from curves.utils.file import _safe_read_pickle
from utils.pickle_compat import DatetimeCompatUnpickler


def _legacy_nat_pickle(value):
    # Protocol 2 uses textual GLOBAL opcodes, so the pandas private name can
    # be changed without invalidating frame or string-length fields.
    data = pickle.dumps(value, protocol=2)
    new_name = b'pandas._libs.tslibs.nattype\n__nat_unpickle\n'
    old_name = b'pandas._libs.tslibs.nattype\n_nat_unpickle\n'
    assert new_name in data or old_name in data
    return data.replace(new_name, old_name)


@pytest.fixture
def web_load(monkeypatch):
    # Load this module without importing the rest of the Dash application.
    monkeypatch.setenv('WEB_PRELOAD', '0')
    path = Path(__file__).resolve().parents[1] / 'web' / 'core' / 'load.py'
    spec = importlib.util.spec_from_file_location('_test_web_core_load', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_legacy_nat_nested_in_dataframe_and_series():
    value = {
        'nat': pd.NaT,
        'frame': pd.DataFrame({'value': pd.Series([pd.NaT, 'bond'], dtype=object)}),
        'series': pd.Series([pd.NaT, 'other'], dtype=object),
    }
    result = DatetimeCompatUnpickler(io.BytesIO(_legacy_nat_pickle(value))).load()
    assert result['nat'] is pd.NaT
    pd.testing.assert_frame_equal(result['frame'], value['frame'])
    pd.testing.assert_series_equal(result['series'], value['series'])


def test_compat_preserves_unrelated_missing_global_error():
    data = b'cpandas._libs.tslibs.nattype\n_not_a_real_global\n.'
    with pytest.raises(AttributeError):
        DatetimeCompatUnpickler(io.BytesIO(data)).load()


def test_compat_loads_regular_datetime_values():
    value = pd.DataFrame({'dates': pd.to_datetime(['2024-01-01', None])})
    result = DatetimeCompatUnpickler(io.BytesIO(pickle.dumps(value))).load()
    pd.testing.assert_frame_equal(result, value)


def test_compat_scalar_fallback_and_unrelated_error():
    def fail(_dtype, _value):
        raise TypeError('original failure')

    scalar = DatetimeCompatUnpickler._compat_scalar(fail)
    assert scalar(np.dtype('datetime64[ns]'), np.array(['2024-01-01'], dtype='datetime64[ns]')) == np.datetime64('2024-01-01')
    with pytest.raises(TypeError, match='original failure'):
        scalar(np.dtype('int64'), 1)


def test_web_and_curve_loaders_preserve_legacy_artifact(tmp_path, monkeypatch, web_load):
    path = tmp_path / 'spreads.pkl'
    original = _legacy_nat_pickle({'nested': [pd.NaT]})
    path.write_bytes(original)

    # Force the fallback even on a pandas release which still has the old name.
    def fail_fast_path(*args, **kwargs):
        raise AttributeError('legacy NaT global unavailable')

    monkeypatch.setattr(pd, 'read_pickle', fail_fast_path)
    assert web_load._load_pickle(path)['nested'][0] is pd.NaT
    assert web_load._load_pickle_optional(path)['nested'][0] is pd.NaT
    assert _safe_read_pickle(str(path))['nested'][0] is pd.NaT
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


def test_alpha_cache_loads_legacy_snapshot_and_invalidates_on_change(tmp_path, monkeypatch, capsys):
    from web.tabs.alpha.data import io as alpha_io

    path = tmp_path / 'Alpha-spreadsrt.pkl'
    original = _legacy_nat_pickle({'Repo-5y': [pd.NaT]})
    path.write_bytes(original)
    alpha_io._PICKLE_CACHE.clear()

    def fail_fast_path(*args, **kwargs):
        raise AttributeError('legacy NaT global unavailable')

    monkeypatch.setattr(alpha_io.pickle, 'load', fail_fast_path)
    monkeypatch.setattr(pd, 'read_pickle', fail_fast_path)
    result = alpha_io._load_pickle_safe(path)
    assert result['Repo7d-5y'][0] is pd.NaT
    assert alpha_io._load_pickle_safe(path) is result
    assert path.read_bytes() == original
    assert capsys.readouterr().out == ''

    path.write_bytes(_legacy_nat_pickle({'Repo-10y': [pd.NaT]}))
    mtime = path.stat().st_mtime + 5
    os.utime(path, (mtime, mtime))
    updated = alpha_io._load_pickle_safe(path)
    assert updated['Repo7d-10y'][0] is pd.NaT
    assert updated is not result


def test_alpha_snapshot_and_source_loader_read_legacy_nat(tmp_path, monkeypatch):
    from curves.refreshers import alpha_snapshot
    from utils.io import load_frame

    path = tmp_path / 'Alpha-spreadsrt.pkl'
    original = _legacy_nat_pickle({'Repo-5y': [pd.NaT]})
    path.write_bytes(original)

    def fail_fast_path(*args, **kwargs):
        raise AttributeError('legacy NaT global unavailable')

    monkeypatch.setattr(pd, 'read_pickle', fail_fast_path)
    monkeypatch.setattr(alpha_snapshot, '_snapshot_is_stale', lambda paths: False)
    assert load_frame(str(path))['Repo7d-5y'][0] is pd.NaT
    assert alpha_snapshot.load_alpha_spreads_snapshot(tmp_path)['Repo7d-5y'][0] is pd.NaT
    assert path.read_bytes() == original


def test_alpha_cache_reports_invalid_files_and_does_not_cache_them(tmp_path, capsys):
    from web.tabs.alpha.data import io as alpha_io

    missing = tmp_path / 'missing.pkl'
    assert alpha_io._load_pickle_safe(missing) is None
    assert capsys.readouterr().out == ''

    path = tmp_path / 'broken.pkl'
    path.write_bytes(b'not a pickle')
    assert alpha_io._load_pickle_safe(path) is None
    assert 'Fallback also failed' in capsys.readouterr().out
    assert str(path) not in alpha_io._PICKLE_CACHE
    assert path.read_bytes() == b'not a pickle'


@pytest.fixture
def legacy_bond_files(tmp_path, monkeypatch):
    from web.tabs.beta.layouts import _bond_signals
    from web.tabs.market import data as market_data, pricer

    for module in (_bond_signals, market_data, pricer):
        monkeypatch.setattr(module, 'DIR_INPUT', tmp_path)

    for bond_type in ('TBond', 'CBond'):
        frame = pd.DataFrame({
            'TTM': [5.0, 5.0], 'Zscore': [-1.5, 0.1],
            'Carry(3m,bp)': [2.0, 1.0], 'Roll(3m,bp)': [3.0, 1.0],
            'date': pd.Series([pd.NaT, pd.NaT], index=['bond', 'bond|pair'], dtype=object),
        }, index=['bond', 'bond|pair'])
        (tmp_path / f'{bond_type}-spdsrt.pkl').write_bytes(_legacy_nat_pickle({'BondCurve': frame}))
        ref = {'RefBond': pd.DataFrame({'Term near 5Y': ['bond']})}
        (tmp_path / f'{bond_type}-cvref.pkl').write_bytes(pickle.dumps(ref))

    def fail_fast_path(*args, **kwargs):
        raise AttributeError('legacy NaT global unavailable')

    monkeypatch.setattr(pd, 'read_pickle', fail_fast_path)
    return tmp_path


@pytest.mark.parametrize('bond_type', ['TBond', 'CBond'])
def test_beta_and_market_read_legacy_bond_signals(legacy_bond_files, bond_type):
    from web.tabs.beta.layouts._bond_signals import _load_bond_signal_frame
    from web.tabs.market.pricer import _load_bond_spdsrt

    path = legacy_bond_files / f'{bond_type}-spdsrt.pkl'
    original = path.read_bytes()
    frame, source = _load_bond_signal_frame(bond_type)
    assert source == 'BondCurve'
    assert list(frame['Code']) == ['bond']
    assert frame.loc['bond', 'date'] is pd.NaT
    assert len(_load_bond_spdsrt(bond_type)) == 2
    assert path.read_bytes() == original


def test_market_bond_tables_read_legacy_bond_signals(legacy_bond_files, monkeypatch):
    from web.tabs.market import data

    reference = data._load_bond_table(['5Y'])
    assert reference.loc[0, 'CGB_CR'] == 5.0
    assert reference.loc[0, 'CDB_CR'] == 5.0

    monkeypatch.setattr(data, '_select_on_the_run_bonds', lambda bond_type, tenors: {t: 'bond' for t in tenors})
    otr = data._load_on_the_run_bonds()
    assert otr.loc[0, 'CGB_CR'] == 5.0
    assert otr.loc[0, 'CDB_CR'] == 5.0


def test_realtime_spread_caches_handle_legacy_nat_and_invalidate(legacy_bond_files, monkeypatch, capsys):
    monkeypatch.setenv('WEB_PRELOAD', '0')
    monkeypatch.setenv('LOAD_TICKS', '0')
    from web.core import scripts
    from web.tabs.fixed_income.spreads import _pickle_cache

    path = legacy_bond_files / 'TBond-spdsrt.pkl'
    original = path.read_bytes()
    for cache, load in ((scripts._PICKLE_CACHE, scripts.Utils.load_pickle_cached),
                        (_pickle_cache._PICKLE_CACHE, _pickle_cache.load_pickle_cached)):
        cache.clear()
        data = load(path)
        assert data['BondCurve'].loc['bond', 'date'] is pd.NaT
        assert load(path) is data
        os.utime(path, (path.stat().st_mtime + 5, path.stat().st_mtime + 5))
        assert load(path) is not data
    assert path.read_bytes() == original
    assert capsys.readouterr().out == ''