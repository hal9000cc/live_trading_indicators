import numpy as np

# These legacy names are also re-exported by the package.
__all__ = [
    'np',
    'PRICE_TYPE',
    'VOLUME_TYPE',
    'VOLUME_TYPE_PRECISION',
    'UNKNOWN_PRICE',
    'TIME_TYPE',
    'TIME_TYPE_UNIT',
    'TIME_UNITS_IN_ONE_SECOND',
    'TIME_UNITS_NAME_FOR_TIMEDELTA',
    'TIME_UNITS_IN_ONE_DAY',
    'CONFIG_FILE_NAME',
]

PRICE_TYPE = float
VOLUME_TYPE = float
VOLUME_TYPE_PRECISION = 15

UNKNOWN_PRICE = np.nan

TIME_TYPE = 'datetime64[ms]'
TIME_TYPE_UNIT = 'ms'
ONE_DAY = np.timedelta64(1, 'D')
ONE_MILLISECOND = np.timedelta64(1, TIME_TYPE_UNIT)
TIME_UNITS_IN_ONE_SECOND = 1000
TIME_UNITS_NAME_FOR_TIMEDELTA = 'milliseconds'
TIME_UNITS_IN_ONE_DAY = 24 * 60 * 60 * 1000

CONFIG_FILE_NAME = 'config.json'

