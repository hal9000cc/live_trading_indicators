import pytest

from adapters.transport import install_history


@pytest.fixture
def history(monkeypatch):
    return install_history(monkeypatch)


@pytest.fixture(autouse=True)
def no_wall_clock_sleep(monkeypatch):
    import time

    def forbidden(seconds):
        raise AssertionError(f'real sleep is forbidden in adapter tests: {seconds}')

    monkeypatch.setattr(time, 'sleep', forbidden)
