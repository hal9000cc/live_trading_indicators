# Date regressions for DataFrame sources

```sh
python -m pytest tests/offline_date_regression -q
```

The suite uses public `Indicators(dataframe)` and `SMA`, shared pytest isolation
and manual expectations. It checks positional and keyword calls, strings,
numeric YYYYMMDD dates, pandas datetime and epoch ms in the input time column.

Every date here is an argument of the `SMA` call: the DataFrame constructor gets
the table only, because the table defines the working period. Rejection of non-`None`
bounds and of `with_incomplete_bar=True` at that constructor is a separate negative
scenario checked in the core suite, not a substitute for the calculations here.

NaN, timestamps, dtype, shape and finite values are compared separately with
zero tolerances. After successful and failing calls, tests check the original
DataFrame, exported buffers and their writeable flags.

Typed and string boundaries must produce consistent results and exceptions.
Negative checks mutate copies of a real SMA result: the NaN mask, a finite
value by one ULP and the last timestamp by 1 ms. The same comparison must
reject every mutation.

See the [development guide](../../docs/development.md) for environment setup.
