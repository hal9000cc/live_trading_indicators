"""Optional local timing; functional coverage is in test_calculations.py."""
import timeit
import pytest
import live_trading_indicators as lti
from .inputs import INDICATOR_PARAMS, assert_quotes
from .test_calculations import CALC_INDICATORS


@pytest.mark.benchmark
def test_benchmark(local_frame, record_property):
    def calculate():
        indicators = lti.Indicators(local_frame)
        assert_quotes(indicators.OHLCV(), local_frame)
        for name in CALC_INDICATORS:
            out = indicators.get_indicator(name)(**INDICATOR_PARAMS.get(name, {}))
            assert len(out) == len(local_frame)
            text = str(out)
            assert 'time' in text.lower()
        return indicators

    calculate()  # Untimed JIT warmup, then a fresh pool on each measurement.
    seconds = timeit.timeit(calculate, number=2)
    print(f'Local OHLCV and {len(CALC_INDICATORS)} indicators, two runs: {seconds:.6f}s')
    record_property('local_all_indicators_seconds_two_runs', seconds)
