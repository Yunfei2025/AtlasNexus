import pytest

from web.tabs.alpha.callbacks import backtest_tab as B
from web.tabs.alpha.data import saved_state as S


@pytest.fixture
def fns(tmp_path, monkeypatch):
    monkeypatch.setattr(S, '_state_path', lambda: tmp_path / 'state.pkl')
    out = {}

    class App:
        def callback(self, *a, **k):
            def d(f):
                out[f.__name__] = f
                return f
            return d
    B.register_backtest_callbacks(App())
    return out


def test_pair_save_stores_params_only_and_badges_say_so(fns):
    st, inst = 'TBondCurve', 'OFR1OTR-10Y'
    reg, saved = fns['update_monthly_regime_badge'](st, inst, '')
    assert 'one-way' in reg.children and 'Default preset' in saved.children
    assert fns['preset_backtest_params'](st, inst)[-1] == []          # short side off
    msg = fns['save_individual_backtest_params'](1, st, inst, 1.5, 0.5, 3.0, 756, 1.25, 20, 60, 1.5, 0.5, ['allow'], 7, 120)
    assert msg.startswith('Saved parameters')
    p = S.load_instrument_params(st, inst)
    assert p['entry_z'] == 1.5 and p['allow_short'] is False
    assert S.load_monthly_regime(st, inst) is None
    _, saved2 = fns['update_monthly_regime_badge'](st, inst, '')
    assert 'Saved parameters in use' in saved2.children
    assert fns['preset_backtest_params'](st, inst)[0] == 1.5 and fns['preset_backtest_params'](st, inst)[-1] == []
