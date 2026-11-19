"""Strict expectations pass unchanged on a fixed candidate; baseline red is deliberate."""
import numpy as np
import pytest

from .helpers import (FIELDS, SYMBOL, regular_case, calendar_case, assert_fields,
                      assert_clusters, prove_raw_oracle)


CASES = [
    pytest.param((0,), id='n1-lastbin-index-ge-nrows'),
    pytest.param((0, 1), id='n2-lastbin-index-ge-nrows'),
    pytest.param((0, 1, 2), id='n3-different-ranges'),
    pytest.param((0, 1, 2, 0, 1, 2), id='n6-regular-matrix-repro'),
    pytest.param((1,), id='n1-firstbin'),
    pytest.param((2,), id='n1-first-tie'),
]


def read(pool, case, indicator='VolumeClusters'):
    return getattr(pool, indicator)(SYMBOL, case.timeframe,
                                   timeframe_low=case.low, bars_on_bins=case.bars_on_bins)


@pytest.mark.parametrize('indices', CASES)
def test_regular_shape_nrows(open_case, indices):
    case = regular_case(indices)
    pool, _, _, _ = open_case(case)
    assert read(pool, case).mv_price.shape == (len(indices),)


@pytest.mark.parametrize('indices', CASES)
def test_regular_midpoint_rows_ties(open_case, indices):
    case = regular_case(indices)
    pool, _, _, _ = open_case(case)
    actual = read(pool, case)
    assert actual.mv_price.dtype == np.dtype('float64')
    assert actual.mv_price.shape == case.midpoint.shape
    np.testing.assert_array_equal(actual.mv_price, case.midpoint)


@pytest.mark.parametrize('readonly', [True, False], ids=['readonly-input', 'writable-input'])
def test_regular_outputs_ohlcvm_and_input_unchanged(open_case, readonly):
    case = regular_case((0, 1, 2, 0, 1, 2))
    pool, source, snapshot, _ = open_case(case, readonly=readonly, live=False)
    reference = read(pool, case, 'OHLCVM')
    # OHLCVM is checked against the literal oracle, never used to generate it.
    assert_fields(reference, {**case.expected, 'mv_price': case.midpoint})
    before = (pool.source_data.count_datasource_get, pool.source_data.count_datasource_bars_get,
              pool.source_data.count_file_load, len(source.requests))
    actual = read(pool, case)
    # Check all other outputs before known baseline mv_price failure.
    assert_fields(actual, {**case.expected, 'clusters_price': case.edges, 'clusters_volume': case.hist})
    after = (pool.source_data.count_datasource_get, pool.source_data.count_datasource_bars_get,
             pool.source_data.count_file_load, len(source.requests))
    assert after == before
    source.assert_unchanged(snapshot)
    for field in FIELDS:
        np.testing.assert_array_equal(getattr(actual, field), getattr(reference, field))
    assert_clusters(actual, case)
    np.testing.assert_array_equal(actual.mv_price, reference.mv_price)


def test_calendar_control_outputs_ohlcvm_readonly(open_case):
    case = calendar_case()
    pool, source, snapshot, _ = open_case(case)
    actual = read(pool, case)
    assert_clusters(actual, case)
    reference = read(pool, case, 'OHLCVM')
    assert_fields(reference, {**case.expected, 'mv_price': case.midpoint})
    assert {r[1] for r in source.requests} == {'1d'}
    source.assert_unchanged(snapshot)


@pytest.mark.parametrize('indices', CASES)
def test_manual_numpy_histogram_oracles(indices):
    prove_raw_oracle(regular_case(indices))


def test_copy_controls_reject_wrong_shape_row_bin_and_tie():
    case = regular_case()
    # Comparator rejects each defect targeted by this contract without calling LTI.
    class Output:
        pass
    actual = Output()
    actual.mv_price = case.midpoint.copy()
    assert_fields(actual, {'mv_price': case.midpoint})
    for changed in (case.midpoint[:, None], case.midpoint[::-1],
                    np.array([15., 104., 206.]), np.array([17., 104., 210.])):
        actual.mv_price = changed
        with pytest.raises(AssertionError):
            assert_fields(actual, {'mv_price': case.midpoint})
