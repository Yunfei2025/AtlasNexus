from web.tabs.risk import tickets as tk


def test_hedge_change_shows_close_old_open_new():
    pos = {'alpha_rows': [{'Name': '230307.IB-HDG', 'SpreadType': 'CBondCurve', 'Direction': 'BUY',
                           'LegMM': [['230307.IB', 100.0], ['260203.IB', -81.0]]}]}
    state = {tk._PKG_KEY: {'CBondCurve|230307.IB-HDG': {'legs': {'230307.IB': 100.0, '250203.IB': -79.0}}}}
    r = tk._package_rows(pos, state, [])[0]
    assert r['_trade']['230307.IB'] == 0.0                    # long leg untouched
    assert r['_trade']['250203.IB'] == 79.0                   # old hedge bought back
    assert r['_trade']['260203.IB'] == -81.0                  # new hedge sold
    assert r['Order'].startswith('Hedge change: close 250203.IB and open 260203.IB')


def test_unchanged_hedge_has_no_hedge_change_text():
    pos = {'alpha_rows': [{'Name': '230307.IB-HDG', 'SpreadType': 'CBondCurve', 'Direction': 'BUY',
                           'LegMM': [['230307.IB', 100.0], ['260203.IB', -81.0]]}]}
    state = {tk._PKG_KEY: {'CBondCurve|230307.IB-HDG': {'legs': {'230307.IB': 50.0, '260203.IB': -40.0}}}}
    r = tk._package_rows(pos, state, [])[0]
    assert 'Hedge change' not in r['Order']
