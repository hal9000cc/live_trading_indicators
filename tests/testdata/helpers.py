"""Independent synthetic metadata and content helpers."""
import hashlib
import json
from pathlib import Path

import numpy as np

LEGACY_TEST_COMMIT = '8b0287ec427898abead5a15e6c5042e019ab3b75'
PROCESSING_COMMIT = '87560a164a3e1e9fbd1afdab4728e000cab70878'


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, allow_nan=False), encoding='utf-8')


def comparison(name):
    return {'actual': name, 'expected': name, 'atol': 1e-8, 'rtol': 0,
            'start': 0, 'stop': None, 'nan': 'exact', 'time_shift': 0,
            'actual_scale': 1, 'reason': 'Independent synthetic full-history example.'}


def input_arrays():
    time = np.arange(24, dtype=np.int64) * 3600000 + 1640995200000
    return {'time': time, **{name: np.arange(24, dtype=np.float64) + offset
            for name, offset in [('open', 10), ('high', 12), ('low', 9), ('close', 11), ('volume', 100)]}}


def dataset(path, identifier='shared', commit=PROCESSING_COMMIT):
    return {'id': identifier, 'path': path.name, 'sha256': digest(path), 'rows': 24,
            'time_unit': 'ms', 'source': 'binance', 'symbol': 'btcusdt', 'timeframe': '1h',
            'requested_range': ['2022-01-01', '2022-01-01'],
            'actual_range': ['2022-01-01T00:00:00Z', '2022-01-01T23:00:00Z'],
            'preprocessing': {'restore_empty_bars': True, 'max_empty_bars_fraction': 1,
                              'max_empty_bars_consecutive': -1, 'endpoints_required': False,
                              'with_incomplete_bar': False, 'aggregation': 'requested timeframe'},
            'lti_commit': commit, 'acquired_at_utc': '2026-11-16T00:00:00Z',
            'provenance': 'reconstructed'}
