import json

import numpy as np
import pandas as pd

from web.core.scripts import _json_default


def test_timestamp_nat_and_numpy_cells_serialise():
    row = {'last_leg_change': pd.Timestamp('2026-12-01'), 'none': pd.NaT, 'n': np.int64(3), 'x': np.float64(1.5)}
    out = json.loads(json.dumps(row, default=_json_default))
    assert out == {'last_leg_change': '2026-12-01', 'none': None, 'n': 3, 'x': 1.5}
