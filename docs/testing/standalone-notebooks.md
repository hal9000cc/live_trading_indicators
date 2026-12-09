# Standalone notebook verification

Each published notebook must run independently of the repository: download
one `.ipynb`, install `live_trading_indicators` with its listed extras, open
it in ordinary Jupyter and select **Restart & Run All**. Additional example
dependencies must come only from the package's declared optional dependencies.
Jupyter itself is the execution environment.

See the [notebook guide](../examples/notebooks.md) for files, extras and
public data sources.

## Verifying the contract

1. Build the candidate wheel and install it with the required extras in a
   separate environment with a standard Jupyter Python kernel.
2. Copy only the `.ipynb` being tested into a new working directory. Remove
   checkout-specific `PYTHONPATH` and kernel search-path settings.
3. Restart the kernel and execute every cell in order. Check for errors,
   the actual LTI import path and saved outputs.
4. Shut down the kernel and Jupyter process. In a new process, read the saved
   notebook and data and check result completeness. Record exit codes and
   confirm that no members of the old sessions remain alive.
5. Repeat in a separate environment with an editable installation. Run the
   notebook from the same independent directory, not the repository root.

Do not add `tools` imports, alter `sys.path`, copy project helper modules or
replace the kernel with a special launcher to make an example work. Check
installation, real execution, saving, rereading and process shutdown as one
end-to-end path.

## Assessing results

For examples, inspect output and plots; for the showcase, check every displayed
indicator and its UTC window. For the benchmark, verify actual input counts,
parameters and the meaning of each timing. Label the small profile explicitly:
it does not establish performance at annual scale.

Before a long run, exercise the same path on a small profile, including result
saving and process shutdown. New data does not replace old measurements
without identifying its size and conditions. Run a heavy benchmark separately
when its scale is needed.

For reproducibility, retain the input notebook, executed copy, library versions,
installation command, data parameters and logs. Preserve data and final results;
cleanup removes only temporary runtime resources. After the readback process
exits and cleanup finishes, start another independent process. Reread the saved
results and the same database, compare hashes and file identity, and require
`ok` from SQLite's `PRAGMA integrity_check`. Retain the outcome and confirmation
that all processes have exited. This checks retained data after cleanup,
rather than merely reporting deletion of runtime files.
