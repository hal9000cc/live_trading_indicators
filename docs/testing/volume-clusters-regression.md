# VolumeClusters regressions

For an ordinary timeframe, `mv_price` selects the midpoint of the price bin with
the largest volume **in each histogram row**. Output shape is `(n,)`, with dtype
`float64`. Ties select the first bin, corresponding to the lower price.

## Independent example

| Bin edges | Volumes | Expected midpoint |
| --- | --- | --- |
| 10, 14, 18, 22 | 3, 0, 15 | 20 |
| 50, 54, 58, 62 | 15, 0, 3 | 52 |
| 100, 104, 108, 112 | 3, 12, 3 | 106 |
| 200, 204, 208, 212 | 6, 6, 6 | 202 |

Each row has its own price range and maximum. This example detects selection
of edges from another row, shape errors and incorrect tie handling. An
independent NumPy histogram verifies the manual expectations from the input
H/L/C and volume before comparison with LTI.

## Commands

```sh
python -m pytest tests/volume_clusters_regression/test_small_path.py -q
python -m pytest tests/volume_clusters_regression -q
```

The suite uses public `Indicators` and local source responses. Calculations,
histograms, `SourceData` and SQLite remain real. The small path checks writing
and rereading quotes without another source download.

Additional cases cover short selections, different bin indices, first and last
bins, exact volume ties, calendar intervals and an incomplete live hour.
A controlled clock makes it possible to test a genuinely short live bar;
a historical request that expands data to a full day cannot replace it.

Comparisons preserve OHLCV, the time axis, histogram and edges, consistency
with OHLCVM and input memory. The shared
[pytest bootstrap](test-environment.md) isolates the environment.
