# Indicator showcase

Download [examples_show.ipynb](../../examples_show.ipynb) and open it in a
standard Python 3.11+ Jupyter kernel. Install the existing `plotting` extra in
the kernel's environment.

```sh
python -m pip install "live_trading_indicators[plotting]"
```

Choose **Restart & Run All**. The notebook reads public Binance USD-M Futures
BTCUSDT klines over HTTPS. It needs internet access to `fapi.binance.com` and
uses public requests without credentials. It creates `lti-gallery-data/` in
the working directory.

Every example calls the public LTI calculation and prints its UTC window,
timeframe and effective parameters above the chart. The main hourly window is
July 1 through July 5, 2022 inclusive. The calculation uses June 25 through
July 10 inclusive for warmup and for shifted or confirmed series. Pivot Points
use daily candles, OHLCVM and Volume Clusters use one-minute inputs,
and the separate Range Bars OHLCV chart uses July 4 minute candles in bar
order. Volume Clusters displays July 2 so individual hourly columns and bins
remain readable.

See [Published Jupyter notebooks](notebooks.md) for all three notebooks.
