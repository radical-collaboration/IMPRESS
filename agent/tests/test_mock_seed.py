"""A mock's science may not be a function of its wiring.

`tools/mock_agents._upstream` builds each mock's RNG seed from what its upstream tasks
produced. Three times now it has included something that is a NAME rather than a number, and
each time a change that touched no science reshuffled every draw below it:

1. seeding on `str(inputs)` put the QC report in the seed, so adding one field to
   `GateResult` changed the demo campaign's outcome;
2. the input KEYS were in the seed, so keying inputs by declared port instead of
   `dep0..depN` - a rename of the wiring - changed the cycle count;
3. `outputs` is a dict, so its KEYS were in the seed. Giving `mock_mpnn_design` the
   `sequences` port the real tool gained moved `complex_plddt` on the front from **0.858 to
   0.818** and failed a test whose band is 0.82-0.95.

The first two fixes each removed one offender and stopped. These tests pin the rule that
replaces them: **numbers, and the tool that produced them - never a name.** See asteer
backlog 101.
"""
from __future__ import annotations

from impress_a.tools.mock_agents import _rng, _upstream


def _payload(tool="mock_generate", outputs=None, metrics=None, **extra):
    """One upstream task's payload, as `exec/dispatch` assembles it."""
    return {"tool": tool,
            "outputs": outputs if outputs is not None else {"designs": "backbone[1]"},
            "metrics": metrics if metrics is not None else {"ss_fraction": 0.6,
                                                            "designability": 0.72},
            "qc": {"verdict": "pass", "gates": []},
            "cost": {"gpu_hours": 0.1}, "usage": {}, "cost_measured": {}, **extra}


def _seed(inputs):
    """The number a mock would actually draw from, which is what has to be stable."""
    return _rng(("some_tool", {"temperature": 0.1}, "r0001_l0_s1", _upstream(inputs))).random()


# ---------------------------------------------------------------------------
# What must NOT move the draw.
# ---------------------------------------------------------------------------

def test_adding_an_output_port_no_longer_reshuffles_the_chain():
    """The third instance, as one assertion.

    `mock_mpnn_design`'s spec declares a `sequences` port because the real tool gained one.
    Publishing it moved `complex_plddt` 0.858 -> 0.818. Widening the band to absorb that is
    the move [G1] forbids - it hides a reshuffle behind a looser bar - so the seed is what had
    to change.
    """
    before = {"backbone": _payload(outputs={"structure": "complex"})}
    after = {"backbone": _payload(outputs={"structure": "complex",
                                           "sequences": "/tmp/r0001_l0.fa"})}

    assert _seed(before) == _seed(after), (
        "one more output port moved the draw, so adding a port to a surrogate still "
        "re-baselines the whole chain")


def test_renaming_an_output_port_no_longer_reshuffles_the_chain():
    before = {"backbone": _payload(outputs={"designs": "backbone[1]"})}
    after = {"backbone": _payload(outputs={"structures": "backbone[1]"})}
    assert _seed(before) == _seed(after)


def test_renaming_an_input_port_no_longer_reshuffles_the_chain():
    """Instance 2, still fixed, and now by the rule rather than by one exclusion."""
    assert _seed({"backbone": _payload()}) == _seed({"dep0": _payload()})


def test_a_qc_schema_change_no_longer_reshuffles_the_chain():
    """Instance 1, likewise."""
    before = {"backbone": _payload()}
    after = {"backbone": _payload(qc={"verdict": "pass", "gates": [], "scored_at": "now"})}
    assert _seed(before) == _seed(after)


def test_renaming_a_metric_no_longer_reshuffles_the_chain():
    """The one this fix adds, and the reason metric VALUES are sorted rather than items.

    A metric name is a name. The pairing is not needed in a seed: a mock that depends on an
    upstream number reads it by name in its own `run`, explicitly - `FoldAgent` turns
    `seq_recovery` into `iptm` - so the science stays visible in the code instead of being
    smuggled through a hash.
    """
    before = {"backbone": _payload(metrics={"ss_fraction": 0.6, "designability": 0.72})}
    after = {"backbone": _payload(metrics={"secondary_structure": 0.6, "designable": 0.72})}
    assert _seed(before) == _seed(after)


def test_the_cost_and_usage_a_task_reports_do_not_reach_the_seed():
    """Measured cost is a property of the machine, not of the science.

    A mock whose draw moved because a laptop was busier than usual would be unreproducible by
    construction, and `usage` grows a field whenever telemetry does.
    """
    before = {"backbone": _payload()}
    after = {"backbone": _payload(cost={"gpu_hours": 9.9},
                                  usage={"wall_s": 41.0, "phases": {"import": 3.0}},
                                  cost_measured={"gpu_hours": 7.7})}
    assert _seed(before) == _seed(after)


# ---------------------------------------------------------------------------
# What MUST move the draw.
# ---------------------------------------------------------------------------

def test_a_different_upstream_measurement_still_moves_the_draw():
    """The seed is not inert. A downstream mock on a better backbone must draw differently.

    Without this the whole chain's variance would come from task identity alone, and an
    upstream parameter change would be invisible downstream except through the one metric a
    mock reads explicitly - a surrogate whose last stage cannot be moved from its first.
    """
    before = {"backbone": _payload(metrics={"ss_fraction": 0.6, "designability": 0.72})}
    after = {"backbone": _payload(metrics={"ss_fraction": 0.9, "designability": 0.72})}
    assert _seed(before) != _seed(after)


def test_a_different_upstream_tool_still_moves_the_draw():
    """A tool id is a name, and it is the one name kept.

    It is the identity of the work rather than a label on a slot: a chain that swaps one tool
    for another is a different experiment, and `mock_noodle` standing in for `mock_generate`
    is this project's own example of a substitution that must be visible.
    """
    assert _seed({"backbone": _payload(tool="mock_generate")}) != \
        _seed({"backbone": _payload(tool="mock_noodle")})


def test_two_upstreams_in_either_order_are_one_seed_not_two():
    """Inputs are sorted by port before hashing, so delivery order cannot move the science."""
    a = _payload(tool="mock_generate")
    b = _payload(tool="mock_design", metrics={"seq_recovery": 0.68, "diversity": 0.14})
    assert _seed({"backbone": a, "sequences": b}) == _seed({"sequences": b, "backbone": a})


def test_a_metric_that_is_not_a_number_does_not_raise():
    """Values are sorted by `repr`, so a mixed-type metric dict is orderable.

    Mock metrics are floats today. `sorted()` on mixed types raises `TypeError`, and a seed
    helper that can raise turns a surrogate into a crash on the first tool that reports a
    string.
    """
    seeded = _seed({"backbone": _payload(metrics={"mode": "fast", "n": 3, "q": 0.5})})
    assert isinstance(seeded, float)


def test_an_upstream_with_no_metrics_is_still_seeded():
    """A tool reporting nothing is not the same as no tool at all."""
    assert _seed({"backbone": _payload(metrics={})}) != _seed({})
    # A payload that carries no `metrics` key at all - a crash before one was recorded - is
    # the same evidence as one reporting nothing, and neither may raise.
    absent = {k: v for k, v in _payload().items() if k != "metrics"}
    assert _seed({"backbone": absent}) == _seed({"backbone": _payload(metrics={})})


def test_a_non_dict_input_is_passed_through_rather_than_dropped():
    """An ordering-only dependency can deliver something that is not a task payload."""
    assert _seed({"dep0": "raw"}) != _seed({"dep0": "other"})
