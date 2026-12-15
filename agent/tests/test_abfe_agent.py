"""`abfe_label` still refuses -- later than it used to, and for the reason that is true.

**The refusal is the deliverable**, and this file is what keeps it one. `asteer_labels_agents`'
own docstring gives the rule: a label's output *supersedes a prediction and is never
recomputed*, so an invented `dg_abfe` does not merely report a wrong number once. It writes
itself into the design tree as measured truth, trains Model C against itself, and leaves no
`__superseded` trail saying where the real measurement should have been.

So what changed in this episode is **where** the refusal happens, not whether it does. It now
runs after the inputs resolve and the ATM system builds, which means the refusal proves its
inputs are usable rather than asserting they are not.
"""
from __future__ import annotations

import asyncio

import pytest

from impress_a.tools.asteer_labels_agents import (
    ABFELabelAgent,
    LabelAdapterNotImplemented,
    MissingRootInput,
)


class _Spec:
    id = "abfe_label"


class _Req:
    def __init__(self, inputs=None):
        self.inputs = inputs or {}
        self.node_id = "n0"


def _run(agent, req, params):
    return asyncio.run(agent.run(req, params))


def _agent():
    agent = ABFELabelAgent.__new__(ABFELabelAgent)
    agent.spec = _Spec()
    return agent


def test_it_still_refuses_and_names_what_is_actually_left(tmp_path):
    """Sampling and the estimator -- not "an engine", which this episode measured as present."""
    with pytest.raises(LabelAdapterNotImplemented) as caught:
        _run(_agent(), _Req(), {"structure_path": str(tmp_path)})
    message = str(caught.value).lower()
    assert "sampl" in message, message
    assert "estimator" in message, message
    # The old reason must be gone: the engine is here, and saying otherwise sends the next
    # reader looking for something to install.
    assert "atm/alchemical engine" not in message, message


def test_the_refusal_type_does_not_depend_on_the_caller_s_files(tmp_path):
    """**A contract, asserted by `test_labels_toolkit` too.** What is reported is the state of
    the TOOL, not of the caller's inputs, so a bad path and a good one refuse the same way -- a
    tool that cannot run in either case must not fail in two different classes."""
    for params in ({"structure_path": str(tmp_path)},
                   {"structure_path": "/nonexistent/holo.cif"},
                   {"structure_path": str(tmp_path), "md_params_dir": "/nonexistent"}):
        with pytest.raises(LabelAdapterNotImplemented):
            _run(_agent(), _Req(), params)


def test_an_unusable_input_is_still_named_in_the_message(tmp_path):
    """Swallowing the type must not swallow the diagnosis."""
    with pytest.raises(LabelAdapterNotImplemented) as caught:
        _run(_agent(), _Req(), {"structure_path": str(tmp_path)})
    message = str(caught.value)
    assert "not usable here" in message
    assert "AbfeInputsMissing" in message or "prmtop" in message


def test_the_root_input_check_still_comes_first():
    """Named before anything else, because it is the error a caller can fix."""
    with pytest.raises(MissingRootInput) as caught:
        _run(_agent(), _Req(), {})
    message = str(caught.value)
    assert "structure_path" in message
    assert "18" in message  # the declared GPU-h a default empty path would have spent


def test_the_refusal_is_not_a_bare_notimplementederror():
    """A bare one reads like a bug; this one is a pointer with an owner."""
    assert issubclass(LabelAdapterNotImplemented, NotImplementedError)
    assert LabelAdapterNotImplemented.__doc__


def test_nothing_it_can_return_carries_a_metric(tmp_path):
    """**The supersession guard.** The one failure mode that is worse than refusing."""
    try:
        result = _run(_agent(), _Req(), {"structure_path": str(tmp_path)})
    except (LabelAdapterNotImplemented, MissingRootInput):  # the only ways it may say no
        return  # refusing is the expected path, and it reports nothing by construction
    blob = repr(result)
    for metric in ("dg_abfe", "dg_sem", "n_lambda", "min_window_overlap", "cycle_closure_kcal"):
        assert metric not in blob, (
            f"abfe_label returned {metric} without sampling anything. A label supersedes a "
            "prediction and is never recomputed, so this would train Model C against itself.")
