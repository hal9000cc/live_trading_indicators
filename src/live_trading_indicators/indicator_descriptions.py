"""English parameter hints that `lti.metadata(include_descriptions=True)` attaches to the catalog.

Pure static reference text: nothing here is read by a validation, a calculation or the machine
fields of schema v1, and building it touches no quotes, no configuration and no network. Every
setting of every built-in indicator keeps exactly one hint; the catalog builder refuses a
diverging table. Shared wording for recurring settings lives in the constants and helpers
below so one meaning is written once.
"""


def _ma_kind(use):
    return f'Kind of moving average used for {use}; the dispatcher accepts the eight names listed in `enum`.'


def _source_field(use):
    return (f'Which OHLCV field feeds {use}; the default reads the closing price. '
            'Output metadata may declare unit or source_parameter; if both are absent, it does not '
            'specify the unit. Do not infer the result unit from the input field alone.')


_VALUE = _source_field('the indicator')

# The two aggregating indicators share one meaning for these settings, so they share one text.
TIMEFRAME_LOW = ('Fixed-duration lower timeframe from enum, including 1d and 1w, or its duration in '
                 'milliseconds; it must fit the call timeframe on the UTC grid. Calendar lower periods '
                 'are not supported, and the requested lower data must be available.')
BARS_ON_BINS = ('Divisor of the lower-bar count, at least 1. For a fixed-duration call bar, the number of '
                'price intervals is (lower bars inside one call bar) // bars_on_bins: 1h over 1m with 5 '
                'gets 60 // 5 = 12. Calendar call bars use the minimum lower-bar count among complete '
                'included periods, divided by bars_on_bins, for a common width across returned rows; '
                'at least two intervals must remain.')

PARAMETER_DESCRIPTIONS = {
    'AC': {
        'period_fast': 'Bars of the fast simple average of median price, (high + low) / 2; at '
                       'least 1 and the value must stay below period_slow.',
        'period_slow': 'Bars of the slow simple average of median price, (high + low) / 2; at least 1. '
                       'Subtracting it from the fast average gives the Awesome component.',
        'period_signal': 'Bars of the simple moving average subtracted from Awesome to obtain AC; at least 1.',
    },
    'ADL': {
        'ma_period': 'Bars of the average that produces adl_smooth; None keeps only the raw line and turns the '
                     'smoothed row off.',
        'ma_type': _ma_kind('adl_smooth'),
    },
    'ADX': {
        'period': 'Bars of the window that measures directional movement and DX.',
        'smooth': 'Bars of the final smoothing of DX; None takes the window from period, and at least 1 bar is needed.',
        'ma_type': _ma_kind('the directional smoothing steps'),
    },
    'ATR': {
        'smooth': 'Bars of the averaging window applied to true range to obtain atr.',
        'ma_type': _ma_kind('the true-range smoothing'),
    },
    'Aroon': {
        'period': 'Number of previous bars searched together with the current bar for the highest high '
                  'and the lowest low: the search contains period + 1 bars.',
    },
    'Awesome': {
        'period_fast': 'Window of the fast average of median price; it must stay below period_slow. '
                       'The selected moving-average kind determines its accepted window values.',
        'period_slow': 'Window of the slow average of median price; it must exceed period_fast. '
                       'The selected moving-average kind determines its accepted window values.',
        'ma_type_fast': _ma_kind('the fast average'),
        'ma_type_slow': _ma_kind('the slow average'),
        'normalized': 'True divides the oscillator by the current median price and reports a fraction of it '
                      'instead of the raw difference.',
    },
    'BBTrend': {
        'period_short': 'Bars of the short Bollinger window whose borders form the trend difference; at least 1.',
        'period_long': 'Bars of the long Bollinger window compared with the short one; at least 1.',
        'deviation': 'Standard deviations the Bollinger borders sit from their middle line in both windows; '
                     'at least 0.001.',
        'value': _source_field('both Bollinger windows'),
    },
    'BBW': {
        'period': 'Bars of the Bollinger window whose band width is measured as a percent of the middle line.',
        'deviation': 'Standard deviations the borders sit from the middle line.',
        'ma_type': _ma_kind('the middle line'),
        'value': _source_field('the Bollinger bands'),
        'highest_expansion_length': 'Bars of the lookback that marks the rolling maximum of the width; 0 leaves '
                                    'highest_expansion out of the result.',
        'lowest_contraction_length': 'Bars of the lookback that marks the rolling minimum of the width; 0 leaves '
                                     'lowest_contraction out of the result.',
    },
    'BollingerBands': {
        'period': 'Bars of the window the middle line and the deviation are measured over.',
        'deviation': 'Standard deviations a border sits from the middle line while its own side is not set.',
        'ma_type': _ma_kind('the middle line'),
        'value': _source_field('the bands'),
        'deviation_up': 'Standard deviations for the upper border; None falls back to deviation and any set value '
                        'must be positive.',
        'deviation_down': 'Standard deviations for the lower border; None falls back to deviation and any set value '
                          'must be positive.',
    },
    'CCI': {
        'period': 'Bars of the window that compares the typical price with its mean deviation.',
    },
    'CHOP': {
        'period': 'Bars of the window whose summed true ranges are compared with the window range; at least 2.',
        'offset': 'Signed bar shift of the finished row: out[i] holds the value of bar i - offset, so a negative '
                  'value reads later bars and 0 keeps the row in place.',
    },
    'CMF': {
        'period': 'Bars of the window over which the volume-weighted money-flow multipliers are summed.',
    },
    'Chandelier': {
        'period': 'Bars of the window that finds the extreme and averages the true range.',
        'multiplier': 'ATR multiplier measured away from the extreme to place the exit line.',
        'use_close': 'True builds the exit from the close; False builds it from the high and the low.',
    },
    'DonchianChannels': {
        'period': 'Bars of the rolling high-low window including the current bar; at least 1.',
        'offset': 'Signed bar shift of the channel rows: out[i] holds the channel of bar i - offset, so 1 shows '
                  'the previous bar, 0 the current one and a negative value brings later bars into earlier rows.',
    },
    'EMA': {
        'period': 'Bars of the exponential averaging window.',
        'value': _source_field('the average'),
    },
    'FibonacciRetracement': {
        'deviation': 'ATR multiplier of the per-bar pivot threshold, deviation * ATR(10) / close; 0 is allowed '
                     'and the value must be non-negative.',
        'pivot_legs': 'Confirmation window shared with ZigZag: a corner needs k = max(2, pivot_legs // 2) bars on '
                      'each side, so 10 requires five bars with each side.',
        'reverse': 'True swaps the two pivots: a level r is measured from the earlier pivot toward the recent '
                   'one instead of the other way round.',
    },
    'HV': {
        'period': 'Bars of the log-return window whose percent standard deviation is annualized.',
        'bars_per_year': 'Bars expected in one year for the annualization factor; None derives it from the call '
                         'timeframe, so 1h gives 8760, and an explicit number overrides that.',
    },
    'Ichimoku': {
        'period_short': 'Bars of the tenkan high-low window.',
        'period_mid': 'Bars of the kijun high-low window.',
        'period_long': 'Bars of the senkou B high-low window.',
        'offset_senkou': 'Bars the senkou cloud is displaced forward from the bar that produced it.',
        'offset_chikou': 'Bars the chikou line is displaced backward from the bar that produced it.',
    },
    'Keltner': {
        'period': 'Bars of the average at the centre of the channel.',
        'multiplier': 'ATR multiplier that sets the channel width around the centre line.',
        'period_atr': 'Bars of the ATR window that scales the channel.',
        'ma_type': _ma_kind('the centre line'),
        'ma_type_atr': _ma_kind('the ATR leg'),
    },
    'MA': {
        'period': 'Bars the moving average covers; the argument is required and the unit is bars.',
        'value': _source_field('the average'),
        'ma_type': _ma_kind('the average itself'),
    },
    'MACD': {
        'period_short': 'Bars of the fast average; the value must stay below period_long.',
        'period_long': 'Bars of the slow average.',
        'period_signal': 'Bars of the signal average taken over the difference line.',
        'ma_type': _ma_kind('the fast and the slow leg'),
        'ma_type_signal': _ma_kind('the signal line'),
        'value': _source_field('both averages'),
    },
    'MFI': {
        'period': 'Bars over which positive and negative raw money flows are summed. Each raw flow is '
                  'typical price, (high + low + close) / 3, multiplied by volume; its sign follows '
                  'the change in typical price.',
    },
    'MOM': {
        'period': 'Bars between the two values of the selected field that are compared; at least 1.',
        'value': _source_field('the difference'),
    },
    'OBV': {},
    'OHLCV': {},
    'OHLCVM': {
        'timeframe_low': TIMEFRAME_LOW,
        'bars_on_bins': BARS_ON_BINS,
    },
    'PPO': {
        'period_short': 'Bars of the fast average of the selected field; at least 1.',
        'period_long': 'Bars of the slow average; at least 1 and the value must stay above period_short.',
        'period_signal': 'Bars of the signal average of the percent row; 0 turns signal and hist off, and only '
                         'values above 0 take part in the calculation.',
        'ma_type': _ma_kind('the fast and the slow leg'),
        'ma_type_signal': _ma_kind('the signal line'),
        'value': _source_field('both averages'),
    },
    'ParabolicSAR': {
        'start': 'Initial acceleration factor, also restored when the trend reverses; it must stay at or '
                 'below maximum. New extreme points increase the factor by increment.',
        'maximum': 'Ceiling the acceleration factor climbs to; must not fall below start.',
        'increment': 'Amount added to the acceleration factor at every new extreme point of a trend.',
    },
    'PivotPoints': {
        'pivot_timeframe': 'Timeframe of the previous closed candle whose high, low and close produce the '
                           'levels. Whole call bars must fit inside each pivot period on the UTC grid; '
                           'equal timeframes are allowed, for example 1h calls accept 1h or 1d pivots.',
    },
    'ROC': {
        'period': 'Bars between the two values of the selected field that form the rate of change.',
        'ma_period': 'Bars of the average applied to the rate of change to obtain smooth_roc.',
        'ma_type': _ma_kind('smooth_roc'),
        'value': _source_field('the rate of change'),
    },
    'RSI': {
        'period': 'Bars of the window whose gains and losses are averaged into the relative strength.',
        'ma_type': _ma_kind('the gain and loss averages'),
        'value': _source_field('the oscillator'),
    },
    'SMA': {
        'period': 'Bars the simple average covers; a window always spans at least 1 bar and the argument is required.',
        'value': _source_field('the average'),
    },
    'StdDev': {
        'period': 'Bars of the window the deviation is measured over; at least 1.',
        'value': _source_field('the deviation'),
        'ddof': 'Divisor adjustment: 0 divides by N for the population deviation and 1 divides by N - 1 for the '
                'sample deviation; no other value is accepted.',
    },
    'StochRSI': {
        'period_rsi': 'Bars of the Wilder RSI whose values the stochastic position is measured over; at least 1.',
        'period_stoch': 'Bars of the RSI range that sets the bounds of the position; at least 1.',
        'smooth_k': 'Bars of the average that produces value_k; at least 1.',
        'smooth_d': 'Bars of the average that produces value_d; 0 leaves value_d out of the result.',
        'value': _source_field('the RSI before the stochastic'),
    },
    'Stochastic': {
        'period': 'Bars of the high-low range the close position is measured inside.',
        'period_d': 'Bars of the average that turns value_k into value_d.',
        'smooth': 'Bars of the average applied to the raw oscillator to obtain value_k.',
        'ma_type': _ma_kind('both smoothing steps'),
    },
    'Supertrend': {
        'period': 'Bars of the ATR window behind the bands.',
        'multiplier': 'ATR multiplier that sets the band distance from the source line.',
        'ma_type': _ma_kind('the ATR that scales the bands'),
    },
    'TEMA': {
        'period': 'Bars of each of the three exponential averaging stages.',
        'value': _source_field('the triple average'),
    },
    'TRIX': {
        'period': 'Bars of each of the three smoothing stages before the rate of change is taken.',
        'value': _source_field('the triple-smoothed series'),
    },
    'UO': {
        'period_fast': 'Bars of the buying-pressure to true-range sums whose ratio has weight 4; at least 1. '
                       'The three windows may have any order or be equal.',
        'period_mid': 'Bars of the buying-pressure to true-range sums whose ratio has weight 2; at least 1. '
                      'The three windows may have any order or be equal.',
        'period_slow': 'Bars of the buying-pressure to true-range sums whose ratio has weight 1; at least 1. '
                       'The three windows may have any order or be equal.',
    },
    'VWAP': {},
    'VWMA': {
        'period': 'Bars of the volume-weighted averaging window.',
        'value': _source_field('the weighted average'),
    },
    'VolumeClusters': {
        'timeframe_low': TIMEFRAME_LOW,
        'bars_on_bins': BARS_ON_BINS,
    },
    'VolumeOsc': {
        'period_short': 'Bars of the fast volume average; the value must stay below period_long.',
        'period_long': 'Bars of the slow volume average.',
        'ma_type': _ma_kind('both volume averages'),
    },
    'WMA': {
        'period': 'Bars of the linearly weighted window; at least 1.',
        'value': _source_field('the weighted average'),
    },
    'WilliamsR': {
        'period': 'Bars of the high-low range the close position is measured inside.',
    },
    'ZigZag': {
        'delta': 'Reversal threshold as a fraction of the reference pivot price: 0.02 means 2%. In confirmed mode '
                 'a local extremum must also pass the side-window checks; the threshold alone does not '
                 'confirm a corner.',
        'depth': 'Window used to search for an extremum when updating a classic corner; it does not guarantee '
                 'spacing between corners and applies only while pivot_legs is not set.',
        'type': 'Price row used for the corners; all five choices calculate both with pivot_legs=None and with '
                'pivot_legs set.',
        'end_points': 'True keeps the unfinished corner at the end of the history as a pivot; the parameter '
                      'applies only while pivot_legs is not set.',
        'pivot_legs': 'Confirmation window: a corner needs k = max(2, pivot_legs // 2) bars on each side, so 10 '
                      'requires five bars with each side; None keeps the classic delta and depth mode.',
    },
}
