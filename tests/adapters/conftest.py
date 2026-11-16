import pytest
from types import SimpleNamespace

from adapters.transport import install_history


@pytest.fixture
def history(monkeypatch):
    return install_history(monkeypatch)


@pytest.fixture(autouse=True)
def no_wall_clock_sleep(monkeypatch):
    from live_trading_indicators.datasources import binance, ccxt

    def forbidden(seconds):
        raise AssertionError(f'real sleep is forbidden in adapter tests: {seconds}')

    # Guard LTI's waits without replacing subprocess's internal process waits.
    monkeypatch.setattr(binance, 'time_module', SimpleNamespace(sleep=forbidden))
    monkeypatch.setattr(ccxt, 'time', SimpleNamespace(sleep=forbidden))
