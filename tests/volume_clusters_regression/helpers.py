"""Literal raw-bar oracles. No LTI call participates in expected construction."""
from dataclasses import dataclass
import numpy as np

FIELDS = ('time', 'open', 'high', 'low', 'close', 'volume')
SOURCE_ID = 'volume_clusters_regression_local'
SYMBOL = 'manual-clusters'
BEGIN = np.datetime64('2024-02-01', 'ms')


@dataclass
class Case:
    raw: tuple
    expected: dict
    edges: np.ndarray
    hist: np.ndarray
    midpoint: np.ndarray
    winners: np.ndarray
    timeframe: str = '1h'
    low: str = '15m'
    bars_on_bins: int = 1


def regular_case(indices=(0, 1, 2)):
    # Four raw quarters, point prices: all volume belongs to exactly one bin.
    prices = ((10., 11., 15., 18.), (100., 108., 120., 132.), (200., 204., 208., 216.))
    volumes = ((3., 3., 3., 15.), (18., 3., 3., 3.), (3., 12., 12., 3.))
    edges = ((10., 12., 14., 16., 18.), (100., 108., 116., 124., 132.), (200., 204., 208., 212., 216.))
    hist = ((6., 0., 3., 15.), (18., 3., 3., 3.), (3., 12., 12., 3.))
    midpoint = (17., 104., 206.)
    raw_time = BEGIN + np.arange(4 * len(indices)) * np.timedelta64(15, 'm')
    p = np.array([prices[i] for i in indices], dtype='float64').ravel()
    v = np.array([volumes[i] for i in indices], dtype='float64').ravel()
    raw = (raw_time, p.copy(), p.copy(), p.copy(), p.copy(), v)
    expected = dict(time=BEGIN + np.arange(len(indices)) * np.timedelta64(1, 'h'),
                    open=np.array([prices[i][0] for i in indices]),
                    high=np.array([prices[i][-1] for i in indices]),
                    low=np.array([prices[i][0] for i in indices]),
                    close=np.array([prices[i][-1] for i in indices]),
                    volume=np.array([sum(volumes[i]) for i in indices]))
    return Case(raw, expected, np.array([edges[i] for i in indices]),
                np.array([hist[i] for i in indices]), np.array([midpoint[i] for i in indices]),
                np.array([(3, 0, 1)[i] for i in indices]))


def calendar_case():
    p = np.array([10.] * 28 + [18.])
    raw = (BEGIN + np.arange(29) * np.timedelta64(1, 'D'),
           p.copy(), p.copy(), p.copy(), p.copy(), np.array([3.] * 28 + [15.]))
    return Case(raw, dict(time=np.array([BEGIN]), open=np.array([10.]), high=np.array([18.]),
                         low=np.array([10.]), close=np.array([18.]), volume=np.array([99.])),
                np.array([[10., 12., 14., 16., 18.]]), np.array([[84., 0., 0., 15.]]),
                np.array([11.]), np.array([0]), '1M', '1d', 7)


def prove_raw_oracle(case):
    # Independent NumPy implementation over raw H/L/C (not LTI histogram output).
    multiple = 29 if case.timeframe == '1M' else 4
    for row in range(len(case.midpoint)):
        span = slice(row * multiple, (row + 1) * multiple)
        samples = np.concatenate([case.raw[i][span] for i in (3, 2, 4)])
        weights = np.tile(case.raw[5][span] / 3, 3)
        hist, edges = np.histogram(samples, bins=4, weights=weights)
        np.testing.assert_array_equal(edges, case.edges[row])
        np.testing.assert_array_equal(hist, case.hist[row])
        # Explicit first of all maxima proves tie policy independently of actual.
        winner = np.flatnonzero(hist == hist.max())[0]
        assert winner == case.winners[row]
        assert (edges[winner] + edges[winner + 1]) / 2 == case.midpoint[row]


def assert_fields(data, expected):
    for field, wanted in expected.items():
        actual = getattr(data, field)
        assert actual.dtype == np.dtype('datetime64[ms]' if field == 'time' else 'float64'), field
        assert actual.shape == wanted.shape, field
        np.testing.assert_array_equal(actual, wanted, err_msg=field)


def assert_clusters(data, case):
    assert_fields(data, case.expected)
    assert_fields(data, dict(clusters_price=case.edges, clusters_volume=case.hist, mv_price=case.midpoint))


class NativeSource:
    """Only native columns at datasource.get_source seam; cache/calculations are real."""
    history_start = BEGIN

    def __init__(self, case):
        self.case = case
        self.requests = []
        self.returned = []

    @staticmethod
    def datasource_name():
        return SOURCE_ID

    @staticmethod
    def get_store_names(symbol):
        return '', symbol

    def bars_online_request(self, symbol, timeframe, start, end):
        assert symbol == SYMBOL
        assert str(timeframe) in ({self.case.low, '1h'} if self.case.timeframe == '1h' else {'1d'}), 'Only native bars may be supplied'
        self.requests.append((symbol, str(timeframe), str(start), str(end)))
        values = (tuple(self.case.expected[f] for f in FIELDS)
                  if str(timeframe) == '1h' else self.case.raw)
        mask = (values[0] >= start) & (values[0] <= end)
        if not mask.any():
            return None
        # Contiguous source-owned view: genuinely readonly input, not output mocking.
        at = np.flatnonzero(mask)
        result = tuple(a[at[0]:at[-1] + 1] for a in values)
        self.returned.extend((a, a.copy(), a.flags.writeable) for a in result)
        return result

    def assert_unchanged(self, snapshot):
        for array, expected, writable in snapshot + self.returned:
            np.testing.assert_array_equal(array, expected)
            assert array.flags.writeable == writable
