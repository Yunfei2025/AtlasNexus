import numpy as np
import pandas as pd

from curves.refreshers import bond_hedge_pairs as bh


def test_turnover_falls_back_to_saved_file(tmp_path, monkeypatch):
    idx = pd.date_range('2025-01-01', periods=3)
    act = pd.DataFrame(1.0, index=idx, columns=['a.IB', 'b.IB'])
    saved = pd.DataFrame([[0.1, 0.2]] * 3, index=idx, columns=['a.IB', 'b.IB'])
    monkeypatch.setattr(bh, 'DIR_INPUT', str(tmp_path))
    saved.to_pickle(tmp_path / 'TBond-turnover.pkl')

    def no_db(*a, **k):
        raise FileNotFoundError('no database')

    out = bh._load_turnover('TBond', act, no_db, None, None)
    assert np.allclose(out.values, saved.values)
