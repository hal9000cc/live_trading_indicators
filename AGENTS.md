# Project instructions

## Documentation language

- All documentation merged into `develop` must be in English. This includes
  the README, project rules, guides, test documentation and notebook prose.
- Keep task descriptions, contracts and task records in Russian. Keep these
  internal records outside the documentation published in `develop`.
- Documents that remain outside `develop`, including working architecture
  documents and implementation notes, are written in Russian.
- Before merging documentation into `develop`, translate its prose into English
  and check local links and heading anchors. Preserve API names, commands,
  file paths and numeric examples.
- Published documentation describes the library and reproducible development
  procedures. Do not include internal task identifiers or status notes,
  session logs, machine-specific paths, temporary evidence links or recorded
  acceptance results.

## Prerelease checks

- Run the full ordinary test suite, excluding benchmarks, on both Linux and
  Windows for the exact release-candidate commit. Record the results for each
  platform in the release task. Choose the runner setup separately.
- The [performance regression check](#performance-regression-check) is a
  required release-task item for the release candidate.

### Performance regression check

1. Use the same revision of [`benchmarks.ipynb`](benchmarks.ipynb) for the
   previous stable release and the candidate. Verify which version each kernel
   imports. Use the same stand, quotation data, date range, and benchmark
   settings, with comparable Python and dependency versions and host load.
   Keep the same stable baseline when testing a subsequent candidate.
2. Before timing, verify that the previous stable release can read the
   benchmark quotations from the stand database. If it cannot use the
   database as it is, stop and ask the user how to proceed. Check that both
   versions use the same quotation inputs and that all required data is
   available before the timed runs. Before starting the full runs, verify the
   same execution path end to end on a small profile.
3. Run the full benchmark four times on the previous stable release, then four
   times on the candidate. For each version, use the first run for warm-up and
   take the arithmetic mean of runs 2–4 for each row, including OHLCV. Record
   all four raw timings for each row, the library versions, the candidate SHA,
   the notebook revision, and the environment in the release task.
4. Compare matching rows with the same timeframe, parameters, and bar counts.
   Calculate the slowdown as `(candidate mean / stable mean - 1) × 100%`.
   Investigate every row that is more than 5% slower. If the spread of
   measurements leaves the result unclear, repeat the comparison under
   controlled conditions. Fix confirmed regressions and repeat the check on
   the corrected candidate. Record missing or incomparable rows and keep the
   check open while a result required for acceptance remains unresolved.
