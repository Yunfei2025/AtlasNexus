"""Compatibility for trusted pandas/NumPy pickles from other versions."""

import pickle

import numpy as np
import pandas as pd


def _legacy_nat_unpickle(_value=None):
    """Reconstruct the singleton referenced by older pandas NaT pickles."""
    return pd.NaT


class DatetimeCompatUnpickler(pickle._Unpickler):
    """Handle legacy NaT, NumPy datetime scalars and pandas array state."""

    def find_class(self, module, name):
        # This pandas private name is absent in some versions, so intercept it
        # before asking the standard unpickler to resolve the global.
        if module == 'pandas._libs.tslibs.nattype' and name == '_nat_unpickle':
            return _legacy_nat_unpickle
        cls = super().find_class(module, name)
        if name == 'scalar' and module in (
            'numpy', 'numpy.core.multiarray', 'numpy._core.multiarray'
        ):
            return self._compat_scalar(cls)
        return cls

    def load_build(self):
        # Older pandas serialized NDArrayBacked datetime arrays as (dtype, data).
        stack = self.stack
        state = stack[-1]
        inst = stack[-2] if len(stack) >= 2 else None
        if inst is not None and isinstance(state, tuple) and len(state) == 2:
            try:
                from pandas._libs.arrays import NDArrayBacked
                if isinstance(inst, NDArrayBacked):
                    np_dtype, data = state
                    if hasattr(np_dtype, 'kind') and np_dtype.kind in ('M', 'm'):
                        target = 'datetime64[ns]' if np_dtype.kind == 'M' else 'timedelta64[ns]'
                        arr = np.asarray(data).astype(target)
                        stack.pop()
                        stack.pop()
                        NDArrayBacked.__init__(inst, arr, arr.dtype)
                        stack.append(inst)
                        return
            except Exception:
                pass
        super().load_build()

    dispatch = dict(pickle._Unpickler.dispatch)
    dispatch[ord('b')] = load_build

    @staticmethod
    def _compat_scalar(orig):
        def _call(dtype, val):
            try:
                return orig(dtype, val)
            except (TypeError, ValueError, NotImplementedError):
                if hasattr(dtype, 'kind') and dtype.kind in ('M', 'm'):
                    try:
                        return np.asarray(val, dtype=dtype)
                    except Exception:
                        if isinstance(val, np.ndarray):
                            if val.size:
                                return np.asarray(val.reshape(-1)[0], dtype=dtype)
                        return np.asarray(val, dtype='datetime64[ns]' if dtype.kind == 'M' else 'timedelta64[ns]')
                raise
        return _call


def read_pickle_compat(path):
    """Read a trusted pickle, falling back to legacy datetime compatibility.

    The source file is never rewritten. Pandas retains its usual fast path,
    including support for pickle compression inferred from the file name.
    """
    try:
        return pd.read_pickle(path)
    except Exception:
        with open(path, 'rb') as file:
            return DatetimeCompatUnpickler(file).load()