"""No expectations, timeframes, symbols, clocks or source IDs may drift in replay."""
from .historical import verify


def test_historical_slice_bytes_and_import_adaptations():
    verify()
