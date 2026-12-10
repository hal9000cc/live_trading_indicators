"""The ordinary suite verifies this checkout only; see tests/conftest.py bootstrap.

Historical generator replay is an explicit maintenance command (see
docs/testing/source-contexts.md). It is never registered as a pytest plugin,
so default collection and execution never run an older source context and never
require unavailable Git objects.
"""
