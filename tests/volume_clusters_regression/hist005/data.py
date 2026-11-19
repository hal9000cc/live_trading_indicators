"""Small raw inputs, independent of LTI calculations."""

import numpy as np


SYMBOLS = [f"{prefix}{symbol}{suffix}" for symbol in ("btc", "eth", "etc")
           for prefix, suffix in (("", "usdt"), ("um/", "usdt"), ("cm/", "usd_perp"))] + ["um/xrpusdt"]
BOUND_SYMBOLS = ["ethusdt", "um/ethusdt", "cm/ethusd_perp"]
ACTIVE_SYMBOLS = ["btcusdt", "ethusdt", "um/btcusdt", "um/ethusdt", "cm/btcusd_perp", "cm/ethusd_perp"]
TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d"]
BIG_TIMEFRAMES = TIMEFRAMES[4:]
SHORT_TIMEFRAMES = ["1m", "1h", "12h", "1d"]


def raw_rows(begin, end, step):
    times = np.arange(np.datetime64(begin, "ms"), np.datetime64(end, "ms"), step)
    return [(time, 100 + i % 17, 105 + i % 17, 98 + i % 17, 102 + i % 17, 30 + i % 11)
            for i, time in enumerate(times)]


def daily_rows(begin, end):
    return raw_rows(begin, end, np.timedelta64(1, "D"))
