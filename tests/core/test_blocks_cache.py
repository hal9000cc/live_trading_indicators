import hashlib
import numpy as np
import pytest
from live_trading_indicators.datasources.blocks_cache import BlockCache


def get_data(index):
    return b''.join(hashlib.md5(f'block {index}'.encode() * i).digest() for i in range(1000))


@pytest.mark.parametrize('files', [1, 5], ids=['one-file', 'five-files'])
def test_blocks_cache(tmp_path, files):
    n_blocks = 50
    order = np.random.default_rng(20220701).permutation(n_blocks)

    def filename(index):
        return str(tmp_path / f'test{index // 10 if files == 5 else 0}.dat')

    cache = BlockCache(b'test')
    try:
        for index in order:
            cache.save_block(filename(index), int(index), n_blocks, get_data(index))
    finally:
        cache.close_block_file()
    assert len(list(tmp_path.glob('*.dat'))) == files
    # Reopening verifies persisted allocation headers, in a different order.
    for replay in (order, order[::-1]):
        cache = BlockCache(b'test')
        try:
            for index in replay:
                assert cache.load_block(filename(index), int(index)) == get_data(index)
        finally:
            cache.close_block_file()
    assert not list(tmp_path.glob('*.tmp'))
