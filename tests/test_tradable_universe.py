"""Tradable universe switch (settings.universe): beta pool/sleeves and alpha books follow one setting."""

import pytest

from settings import universe as U


@pytest.fixture
def lgb(monkeypatch):
    monkeypatch.setenv('FI_TRADABLE_UNIVERSE', 'lgb_long_end')


def test_full_universe_restricts_nothing(monkeypatch):
    monkeypatch.delenv('FI_TRADABLE_UNIVERSE', raising=False)
    assert U.current_universe() == 'full'
    assert U.beta_allowed_assets() is None
    assert U.filter_alpha_instruments(['CGB-5s10s', 'LGBCGB-10y']) == ['CGB-5s10s', 'LGBCGB-10y']


def test_unknown_universe_is_an_error(monkeypatch):
    monkeypatch.setenv('FI_TRADABLE_UNIVERSE', 'nope')
    with pytest.raises(ValueError):
        U.current_universe()


def test_projection_keeps_totals_and_turns_slope_into_10s30s():
    w = {1: -5 / 18, 2: -3 / 18, 5: -1 / 18, 10: 1 / 18, 20: 3 / 18, 30: 5 / 18}   # CN IRSL
    p = U.project_tenor_weights(w, [10, 30])
    assert p[10] == pytest.approx(-6.5 / 18) and p[30] == pytest.approx(6.5 / 18)
    lvl = U.project_tenor_weights({t: 1 / 6 for t in w}, [10, 30])
    assert sum(lvl.values()) == pytest.approx(1.0) and lvl[10] == pytest.approx(4.5 / 6)


def test_beta_sleeves_and_pool_use_only_lgb_long_end(lgb):
    from multiasset.book.sizing import factor_mimicking_weights
    from web.tabs.beta.data import FACTOR_TO_ASSET_MAP, get_assets_from_factors, selected_factors

    for f in ('IRDL.CN', 'IRSL.CN', 'CRDL.LGB', 'CRSL.LGB'):
        w, is_yield = factor_mimicking_weights(f, FACTOR_TO_ASSET_MAP)
        assert is_yield and set(w) <= {'LGB10Y', 'LGB30Y'}
    assert sum(factor_mimicking_weights('IRDL.CN', FACTOR_TO_ASSET_MAP)[0].values()) == pytest.approx(1.0)
    assert [a['name'] for a in get_assets_from_factors(['IRDL.CN', 'CRDL.CDB'])] == ['LGB10Y', 'LGB30Y']
    assert set(selected_factors()) <= set(U.UNIVERSES['lgb_long_end']['beta_factors'])


def test_full_universe_sleeves_unchanged(monkeypatch):
    monkeypatch.delenv('FI_TRADABLE_UNIVERSE', raising=False)
    from multiasset.book.sizing import _full_factor_mimicking_weights, factor_mimicking_weights
    from web.tabs.beta.data import FACTOR_TO_ASSET_MAP
    for f in ('IRDL.CN', 'IRCV.CN', 'CRSL.CDB'):
        assert factor_mimicking_weights(f, FACTOR_TO_ASSET_MAP) == _full_factor_mimicking_weights(f, FACTOR_TO_ASSET_MAP)


def test_beta_save_is_not_spliced_across_universes(lgb):
    from multiasset.storage import _incompatible_reason
    old = {'total_capital': 1.0, 'equity_series': [{'date': '2026-01-02', 'value': 0.0}]}   # pre-switch save = full
    assert 'universe' in _incompatible_reason(old, {'total_capital': 1.0, 'universe': 'lgb_long_end'})
    assert _incompatible_reason(dict(old, universe='lgb_long_end'), {'total_capital': 1.0, 'universe': 'lgb_long_end'}) is None


def test_illiquid_lgb_tenors_are_never_traded(monkeypatch):
    """Full universe: LGB only at 10Y/30Y in both books (user, 2026-12-23)."""
    monkeypatch.delenv('FI_TRADABLE_UNIVERSE', raising=False)
    from multiasset.book.sizing import factor_mimicking_weights
    from web.tabs.beta.data import FACTOR_TO_ASSET_MAP, get_assets_from_factors, selected_factors

    for f in ('CRDL.LGB', 'CRSL.LGB'):
        w, is_yield = factor_mimicking_weights(f, FACTOR_TO_ASSET_MAP)
        assert is_yield and set(w) == {'LGB10Y', 'LGB30Y'}
    assert sum(factor_mimicking_weights('CRDL.LGB', FACTOR_TO_ASSET_MAP)[0].values()) == pytest.approx(1.0)
    assert factor_mimicking_weights('CRCV.LGB', FACTOR_TO_ASSET_MAP) is None          # 2 tenors: no curvature
    assert 'CRCV.LGB' not in selected_factors()
    names = [a['name'] for a in get_assets_from_factors(['CRDL.LGB', 'CRDL.CDB'])]
    assert not {'LGB1Y', 'LGB3Y', 'LGB5Y'} & set(names) and {'LGB10Y', 'LGB30Y', 'CDB1Y'} <= set(names)
    assert U.filter_alpha_instruments(['LGBCGB-5y', 'LGBCGB-10y', 'LGBCGB-30y', 'CGB-5s10s']) == \
        ['LGBCGB-10y', 'LGBCGB-30y', 'CGB-5s10s']
