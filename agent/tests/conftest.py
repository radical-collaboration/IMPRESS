"""Fixtures shared by every test in this directory.

This is the first `conftest.py` in the package, and it exists for one reason: **a cap exported
into the operator's shell must not decide a test's assertion.**

`exec/resources.thread_caps` lets an exported `OMP_NUM_THREADS` (and its three siblings) win over
the share a campaign computed - documented, deliberate, and backlog 105's open question. The
consequence for the suite is that four `test_placement` tests asserted on whatever the shell was
launched with: they pass from a clean shell and fail under `delta_env_setup.sh:170-172`, which
exports three of these as 1. That is the shell `CLAUDE.md` tells a Delta session to source, so
the suite failed for following its own instructions.

Clearing the five keys `thread_caps` manages makes the computed cap the thing under test. It is
repo-wide rather than local to `test_placement.py` because the trap is environmental: any later
test that renders a `Placement` inherits it. A test that wants an operator's cap still sets one -
`monkeypatch.setenv` runs after this fixture - which is how the operator rule keeps its own test.
"""
from __future__ import annotations

import pytest

from impress_a.exec.resources import THREAD_VARS

#: Exactly what `thread_caps` sets, and nothing else: this fixture is not a general environment
#: sandbox and should not become one.
_MANAGED = (*THREAD_VARS, "OMP_WAIT_POLICY")


@pytest.fixture(autouse=True)
def _thread_caps_are_not_inherited(monkeypatch):
    for var in _MANAGED:
        monkeypatch.delenv(var, raising=False)
