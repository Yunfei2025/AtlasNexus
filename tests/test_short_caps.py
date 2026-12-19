from web.tabs.risk.short_caps import short_cap_alerts


def test_balance_cap_and_share_cap_use_net_short_only():
    phys = {'A.IB': -600.0, 'B.IB': -100.0, 'C.IB': 500.0}        # C is long: never tested
    bal = {'A.IB': 1000.0, 'B.IB': 5000.0, 'C.IB': 10.0}           # 亿
    out = short_cap_alerts(phys, bal, min_mm=1.0)
    texts = [t for _, t in out]
    assert any('A.IB' in t and '% of its' in t for t in texts)      # 600MM of 100000MM = 0.6% > 0.5%
    assert any('A.IB' in t and 'total short' in t for t in texts)   # 600/700 = 86% > 40%
    assert not any('B.IB' in t and '% of its' in t for t in texts)
    assert not any('C.IB' in t for t in texts)


def test_no_alert_when_small():
    assert short_cap_alerts({'A.IB': -10.0}, {'A.IB': 1000.0}, min_mm=1.0) == []
