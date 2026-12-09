# pandas input regressions

The `tests/pandas_source_regression/` suite checks that `Indicators(DataFrame)`
copies time and the five numeric OHLCV arrays before validating and restoring
gaps. Changes to the original DataFrame and the internal snapshot must not
affect each other. Tests exercise public `Indicators` and `OHLCV`.

## Manual oracle

The input contains eight hourly bars from `2022-07-01T00:00` through
`2022-07-01T07:00`, inclusive. Time has dtype `datetime64[ms]`; the other five
fields are `float64`. Input open is `100 + i`; close differs by `-0.5` for even
i and `+0.5` for odd i. High/low are 2 above/below the maximum/minimum of
open and close. Only close at positions 2 and 3 is replaced with NaN; other
input OHLC values remain numeric. This detects restoration of close alone
instead of all OHLC fields.

The complete expected restoration result is specified literally in `helpers.py`:

| Field | Values at positions 0…7 |
| --- | --- |
| open | 100, 101, 101.5, 101.5, 104, 105, 106, 107 |
| high | 102, 103.5, 101.5, 101.5, 106, 107.5, 108, 109.5 |
| low | 97.5, 99, 101.5, 101.5, 101.5, 103, 103.5, 105 |
| close | 99.5, 101.5, 101.5, 101.5, 103.5, 105.5, 105.5, 107.5 |
| volume | 10, 11, 12, 13, 14, 15, 16, 10 |

The close before the gaps is 101.5. Time and volume are not restored and must
match the input exactly. LTI does not calculate the oracle; comparisons are
exact, without tolerances. Complete input literals are also supplied for
no-gap and restore=False cases, including NaN in the latter.

## Coverage

| Behavior | Checks in `test_snapshot.py` |
| --- | --- |
| Restoration | `test_public_restore_twice_from_same_dataframe`: a real DataFrame without an adapter, equality at limits 0.25/2, complete OHLC/time/volume/dtype checks |
| Input reuse | Two successive Indicators instances from one DataFrame; deep exact input comparison after each constructor and OHLCV call; both results compared with the oracle |
| Memory ownership | `test_restore_keeps_backing_and_exported_views_unchanged` and `test_six_fields_have_no_shared_memory`: two backing states, actual view/owner flags, no shared memory for all six fields |
| Snapshot independence | `test_dataframe_mutation_cannot_change_snapshot`: each column mutated separately through `.loc`; `test_direct_backing_mutation_cannot_change_snapshot`: each external NumPy buffer mutated separately, with two view modes |
| Errors and limits | Fraction 0.24 and consecutive 1 raise `LTIExceptionTooManyEmptyBars`; both endpoints raise `LTIExceptionQuotationDataNotFound` before deliberately violated limits are checked; input stays unchanged; restore=False preserves NaN |
| Types and write protection | Complete values and dtype without gaps, with restore=False and after restoration; read_only source and public result; actual write rejection for each field |

`InputState` retains a deep DataFrame copy, including named index/columns,
dtypes and pandas flags. It also retains NumPy views, their owner chains,
value copies and original writeable flags. Checks run in `finally` after the
constructor too, so an exception cannot hide a partial input mutation.

### Why the tests do not rely on Copy-on-Write

Backing scenarios use a real DataFrame created with
`pd.DataFrame(dict_of_numpy_arrays, copy=False)`. Before passing it to LTI,
tests check `np.shares_memory` and the actual writeable flag of each external
array. Read-only scenarios set flags on their own input buffers **before**
creating the DataFrame; borrowed memory is never unlocked.

Pandas with Copy-on-Write can export read-only views even over writable backing.
`copy=True` still performs a real pandas copy: the fixture does not require
shared memory after copying. It observes the fields and writable state of
each `to_numpy` result separately, and checks flag preservation only for views
that actually belong to the input. Internal restoration and subsequent
read-only protection of an owned snapshot are not changes to the DataFrame.

The local `writable_exports` fixture adapts only `Series.to_numpy` for arrays
that actually share memory with the six buffers of that test. It calls real
pandas, creates a new view without copying and makes only that owned view
writable. It retains all exported views, their original values and flags.
The success case separately checks that the LTI constructor itself extracted
all six fields as writable arrays at the export boundary, rather than only
observing them beforehand. An explicit copy makes these arrays part of the
snapshot. The fixture is removed automatically after the test. LTI restoration,
validation and copying are not replaced. The main pandas 3 success case uses
no adapter.

A successful DataFrame assignment alone does not establish snapshot independence:
CoW may detach memory. Tests therefore also check all six fields against every
observed input buffer with `np.shares_memory`, then mutate each external
writable buffer directly. The test confirms that the DataFrame sees the new
value while source_data, existing OHLCV and repeated OHLCV stay unchanged.
Flags are not changed after the constructor in this check. Separate tests
verify strict flag preservation so an early flag failure cannot hide aliasing.

## Isolation and reproduction

Prepare an active venv with the `test` extra using the
[development guide](../development.md). From the checkout root, run:

```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest tests/pandas_source_regression -q
```

On Windows, set `PYTEST_DISABLE_PLUGIN_AUTOLOAD=1` using your shell's syntax.
The shared [pytest infrastructure](test-environment.md) blocks network access
and isolates user configuration.

Before the first `Indicators`, a local autouse fixture redirects the real
`config.get_home_folder` to `tmp_path`, creates JSON configuration and verifies
its loading through `config_load`. Cache/source/log/database paths are all
inside `tmp_path`. JUnit properties record HOME and case paths; teardown checks
that HOME is unchanged. The suite needs neither network access nor a personal
quotation database.

Record the actual Python, pandas, NumPy and pytest versions when reproducing a run.

## What the suite establishes

Checks detect attempts to restore into a read-only view, changes to user-owned
writable backing, shared memory and snapshots that change with their input.
Success applies to the LTI version being tested and does not replace
[full project validation](final-validation.md).
