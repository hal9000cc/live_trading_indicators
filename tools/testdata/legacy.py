"""One-time import of trusted local NumPy pickles; never imports their generator."""

import io
import pickle
from numpy.core.multiarray import _reconstruct, scalar

import numpy as np

from .schema import CorpusError, fail


class NumpyUnpickler(pickle.Unpickler):
    def find_class(self, module, name):
        allowed = {
            ('numpy', 'ndarray'): np.ndarray,
            ('numpy', 'dtype'): np.dtype,
            ('numpy.core.multiarray', '_reconstruct'): _reconstruct,
            ('numpy._core.multiarray', '_reconstruct'): _reconstruct,
            ('numpy.core.multiarray', 'scalar'): scalar,
            ('numpy._core.multiarray', 'scalar'): scalar,
        }
        if (module, name) not in allowed:
            raise pickle.UnpicklingError(f'unsupported pickle global: {module}.{name}')
        return allowed[module, name]


def read_legacy(path, case_id):
    try:
        stream = io.BytesIO(path.read_bytes())
        values = NumpyUnpickler(stream).load()
        if stream.read():
            fail(case_id, 'trailing bytes in legacy archive')
        if type(values) is not dict or not values:
            fail(case_id, 'legacy result must be a nonempty dict')
        for name, array in values.items():
            if type(name) is not str or not name.isidentifier():
                fail(case_id, 'invalid legacy field name')
            if type(array) is not np.ndarray or array.ndim != 1 or len(array) == 0:
                fail(case_id, f'{name}: expected nonempty 1D ndarray')
        if len({len(a) for a in values.values()}) != 1:
            fail(case_id, 'legacy output length mismatch')
        return values
    except CorpusError:
        raise
    except (OSError, ValueError, TypeError, EOFError, pickle.UnpicklingError) as exc:
        fail(case_id, f'cannot read legacy file {path}: {exc}')


def encode_outputs(values, case_id):
    arrays, outputs = {}, []
    for name, array in values.items():
        if array.dtype == np.dtype('float64'):
            kind = 'nullable_bool' if name == 'is_reversal' else 'number'
            if kind == 'nullable_bool' and not np.all(np.isnan(array) | (array == 0) | (array == 1)):
                fail(case_id, f'{name}: invalid nullable boolean')
            arrays[name] = array.copy()
            outputs.append({'name': name, 'dtype': 'float64', 'kind': kind})
        elif name == 'point_type' and array.dtype.kind in 'OU':
            encoded = np.empty(len(array), dtype=np.int8)
            for i, value in enumerate(array):
                if value is None:
                    encoded[i] = 0
                elif type(value) in (str, np.str_) and value in ('H', 'L'):
                    encoded[i] = 1 if value == 'H' else -1
                else:
                    fail(case_id, f'{name}[{i}]: unsupported category {value!r}')
            arrays[name] = encoded
            outputs.append({'name': name, 'dtype': 'int8', 'kind': 'category',
                            'categories': {'0': None, '1': 'H', '-1': 'L'}})
        else:
            fail(case_id, f'{name}: unsupported legacy dtype {array.dtype}')
    return arrays, outputs


def verify_import(values, arrays, case_id):
    """Verify finite bits, NaN masks and every original category independently of NPZ compression."""
    if set(values) != set(arrays):
        fail(case_id, 'imported field set differs')
    for name, original in values.items():
        imported = arrays[name]
        if original.shape != imported.shape:
            fail(case_id, f'{name}: imported shape differs')
        if name == 'point_type':
            decoded = np.array([{0: None, 1: 'H', -1: 'L'}[int(v)] for v in imported], dtype=object)
            if not np.array_equal(original, decoded):
                fail(case_id, f'{name}: category mismatch')
        else:
            if original.dtype != imported.dtype or not np.array_equal(np.isnan(original), np.isnan(imported)):
                fail(case_id, f'{name}: dtype/NaN mask mismatch')
            valid = ~np.isnan(original)
            if original[valid].tobytes() != imported[valid].tobytes():
                fail(case_id, f'{name}: numeric bit mismatch')
