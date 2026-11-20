import datetime as dt
import numpy as np
import os

TESTS_DATA_DIR = os.path.join(os.path.dirname(__file__), 'data')


def compare_with_nan(value1, value2, accuracy=1e-08):

    ixb_nan1 = np.isnan(value1)
    ixb_nan2 = np.isnan(value2)

    if (ixb_nan1 != ixb_nan2).any():
        print(f'Not identical nan: {ixb_nan1.sum()}, {ixb_nan2.sum()}')
        return False

    if (~ixb_nan1).sum() == 0:
        return True

    max_error = abs(value1[~ixb_nan1] - value2[~ixb_nan1]).max()
    if max_error > accuracy:
        print(f'max error {max_error}')
        return False

    return True
