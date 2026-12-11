"""The ordinary suite verifies this checkout only; see tests/conftest.py bootstrap.

Historical generator replay is an explicit maintenance command (see
docs/testing/source-contexts.md). It is never registered as a pytest plugin,
so default collection and execution never run an older source context and never
require unavailable Git objects.
"""

import sys

import pytest


_NOTEBOOK_ONLY = {
    "tests/showcase/test_notebook.py": {
        "test_saved_notebook_outputs_are_executed_and_nonempty": "saved cell execution counts and outputs",
        "test_gallery_covers_live_catalog_and_a_separate_range_chart": "saved notebook chart gallery",
        "test_saved_notebook_explains_actual_version_and_market_window_in_utc": "saved notebook provenance and stdout",
        "test_notebook_never_silently_skips_catalog_entries": "saved notebook cell execution policy",
    },
    "tests/showcase/test_execution.py": {
        "test_controlled_notebook_exercises_public_path_and_sqlite_lifecycle":
            "controlled notebook execution lifecycle",
        "test_single_request_six_second_grace_accepts_real_exit_after_reply_delay": "notebook kernel delayed shutdown",
        "test_grace_expiry_fails_even_though_the_real_process_exits_zero_later": "notebook shutdown timeout contract",
        "test_external_sigterm_death_after_the_reply_is_a_failed_exit": "notebook kernel exit after reply",
        "test_producer_aborts_before_export_when_grace_expires": "notebook execution stops before export on timeout",
        "test_product_small_matches_independent_input_public_calls_and_outputs":
            "product notebook execution and outputs",
    },
    "tests/showcase/test_replay_identity.py": {
        "test_replay_accepts_true_distinct_git_history_with_identical_executed_sources":
            "saved and replayed notebook execution provenance",
        "test_replay_rejects_falsified_execution_source_identity[baseTreeAtExecution]":
            "recorded notebook execution tree",
        "test_replay_rejects_falsified_execution_source_identity[files]":
            "recorded notebook launcher source hashes",
        "test_replay_rejects_falsified_execution_source_identity[libraryDiffSha256]":
            "recorded notebook execution library diff hash",
        "test_replay_rejects_git_tree_in_place_of_execution_commit[saved]":
            "saved notebook execution commit type",
        "test_replay_rejects_git_tree_in_place_of_execution_commit[replay]":
            "replayed notebook execution commit type",
        "test_replay_rejects_a_commit_whose_library_tree_changed[saved]":
            "saved notebook execution library tree",
        "test_replay_rejects_a_commit_whose_library_tree_changed[replay]":
            "replayed notebook execution library tree",
    },
}


def pytest_addoption(parser):
    parser.addoption("--windows-offline", action="store_true",
                     help="Run the native Windows offline suite with explicit notebook-only skips")


def pytest_configure(config):
    if not config.getoption("--windows-offline"):
        return
    if sys.platform != "win32" or sys.implementation.name != "cpython":
        raise pytest.UsageError("--windows-offline requires native Windows CPython")
    if config.getoption("--run-network", default=False) or config.option.runxfail:
        raise pytest.UsageError("--windows-offline requires network blocking and normal xfail handling")
    if config.option.markexpr or config.option.keyword:
        raise pytest.UsageError("--windows-offline requires -m= and no keyword expression")


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(items):
    for item in items:
        file, _, name = item.nodeid.partition("::")
        reason = _NOTEBOOK_ONLY.get(file, {}).get(name)
        if reason is not None:
            item.add_marker(pytest.mark.notebook_only(reason=reason))


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    if item.config.getoption("--windows-offline"):
        mark = item.get_closest_marker("notebook_only")
        if mark is not None:
            pytest.skip("notebook-only on Windows: " + mark.kwargs["reason"])
