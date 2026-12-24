"""When a campaign is entitled to say it is done.

Arm A of the four-arm smoke (job array `24732075`) terminated at cycle 3 on *"every spec
objective satisfied"* while holding a Pareto front of **0** and a population its own decision
prompt described as `{'size': 12, 'live': 0, 'failed': 12}`. Its Goal read *"Design at least
ten distinct small-molecule binders meeting every declared threshold"*. It reported success
holding none, and then - this is the part that cost the experiment something - it STOPPED,
which is why arm A spent the least allocation of the four and returned the fewest designs.

This is not G11 recurring. Ten of twelve `(run, lineage)` nodes genuinely cleared all three
objective bars, which is what `target_front: 10` asks for. The defect is the gap between two
notions of done:

* `DataRegistry.satisfies` counts READINGS of one metric, each bar independently. Ten nodes
  each clearing one of three bars satisfies all three bars and produces nothing.
* A node reaches the front only by clearing every bar at ONCE and passing acceptance gates
  that are not objectives - for the smoke, `metric_in_range[fa_rep]` and
  `metric_in_range[shape_complementarity]`.

Satisfaction now counts over `observation.feasible`: live nodes clearing every bounded bar and
eligible for the front. Feasibility rather than front membership, because the front also
applies Pareto domination - a better design evicts one - and a stop condition that can go back
to being unmet is not a stop condition. See asteer backlog 93.
"""
from __future__ import annotations

import pytest

from impress_a.core.artifacts import Property, PropertySource
from impress_a.core.data import DataRegistry, DatumKind, RealizedDatum
from impress_a.core.decision import CampaignObservation
from impress_a.core.pareto import Direction, Objective, feasible
from impress_a.core.qc import QCReport, QCVerdict
from impress_a.core.spec import SatisfactionRule, Spec, SpecObjective
from impress_a.core.tree import DesignNode
from impress_a.policy.specifier import BaseSpecifier, SpecEvidence

pytestmark = pytest.mark.asyncio

OBJS = [Objective(name="score", direction=Direction.MIN, max=-250.0),
        Objective(name="sc", direction=Direction.MAX, min=0.55)]


def _node(*, failed: bool = False, **metrics: float) -> DesignNode:
    n = DesignNode(cycle=0)
    for name, value in metrics.items():
        n.properties[name] = Property(
            name=name, value=value, source=PropertySource(name="t", authority=10))
    if failed:
        # What an acceptance gate that is NOT an objective does to a node: it is still a
        # perfectly good set of numbers, and it is not a design this campaign would hand
        # anybody. `fa_rep` was the one that bit in the smoke.
        n.qc = QCReport(verdict=QCVerdict.FAIL)
    return n


def _evidence(nodes: list[DesignNode]) -> SpecEvidence:
    """An observation built the way the executor builds one, including `feasible`.

    `feasible` is computed here with the same function `runtime/executor.observe` uses, so
    this exercises the contract rather than a convenient hand-made list.
    """
    obs = CampaignObservation(campaign_id="c", cycle=1, goal="g", objectives=OBJS,
                              feasible=feasible(nodes, OBJS))
    data = DataRegistry()
    # The registry is loaded with the same numbers, so the two notions of satisfaction are
    # being asked about identical evidence and differ only in how they count it.
    for n in nodes:
        for name, prop in n.properties.items():
            data.realized.append(RealizedDatum(
                kind=DatumKind.METRIC, name=name, value=prop.value, node_id=n.id))
        data.realized.append(RealizedDatum(kind=DatumKind.NODE, name=n.id, node_id=n.id))
    return SpecEvidence(obs, data)


def _as_spec(objectives: list[SpecObjective]) -> Spec:
    return Spec(objectives={o.id: o for o in objectives})


def _spec(n: int) -> Spec:
    return _as_spec([
        SpecObjective(aim=f"enough {o.name}", targets=[o.name],
                      satisfied_when=SatisfactionRule(
                          kind="metric_in_range", metric=o.name, n=n,
                          min=o.min, max=o.max))
        for o in OBJS])


async def test_readings_that_clear_every_bar_separately_do_not_satisfy_anything():
    """Arm A, reduced to its smallest form. This is the test that did not exist.

    Four nodes and two bars, asked for two designs. Each bar is cleared by two readings, so
    the OLD rule - counting readings per metric, each bar independently - called both
    objectives satisfied and the campaign complete. Not one of the four is a design: every
    node fails the bar the others clear.
    """
    nodes = [_node(score=-900.0, sc=0.10),      # clears `score`, fails `sc`
             _node(score=-800.0, sc=0.20),      # clears `score`, fails `sc`
             _node(score=100.0, sc=0.99),       # clears `sc`, fails `score`
             _node(score=200.0, sc=0.98)]       # clears `sc`, fails `score`
    ev = _evidence(nodes)
    spec = _spec(n=2)

    # The old unit of account, still available and still answering its own question.
    assert all(ev.data.satisfies(o.satisfied_when)
               for o in spec.objectives.values()), \
        "two readings clear each bar - this is what the campaign used to stop on"

    got = await BaseSpecifier().satisfied(spec, ev)
    assert got == [], (
        "no node clears both bars, so the campaign holds no design and may not claim "
        "to be done - this is asteer backlog 93")
    assert not spec.complete(), "and so the campaign is not complete and must keep going"


async def test_feasible_designs_do_satisfy_and_the_count_is_of_designs():
    """The positive case, and the one that fixes the arithmetic: `n` counts DESIGNS."""
    nodes = [_node(score=-300.0, sc=0.80), _node(score=-400.0, sc=0.70)]
    ev = _evidence(nodes)
    assert len(ev.observation.feasible) == 2

    assert len(await BaseSpecifier().satisfied(_spec(n=2), ev)) == 2, \
        "two designs clear every bar, and two were asked for"
    assert await BaseSpecifier().satisfied(_spec(n=3), ev) == [], \
        "three were asked for and two exist; `n` is a count of designs, not of readings"


async def test_an_acceptance_gate_that_is_not_an_objective_still_withholds_satisfaction():
    """The residue G4 left behind, and the second half of arm A's failure.

    [G4] aligned the objective thresholds with the acceptance gates that ARE objectives.
    These are the ones that are not: a node can clear every declared objective and still be
    refused the front - in the smoke by `metric_in_range[fa_rep]`. A campaign that counted it
    as satisfying would be reporting a design it would not itself accept.
    """
    nodes = [_node(score=-300.0, sc=0.80, failed=True),
             _node(score=-400.0, sc=0.70, failed=True)]
    ev = _evidence(nodes)

    assert all(ev.data.satisfies(o.satisfied_when)
               for o in _spec(n=2).objectives.values()), \
        "the numbers clear every declared objective, which is exactly the trap"
    assert ev.observation.feasible == []
    assert await BaseSpecifier().satisfied(_spec(n=2), ev) == [], \
        "a design the campaign's own gates reject cannot be a design it reports"


async def test_a_rule_naming_a_metric_that_is_not_an_objective_is_still_checked():
    """Feasibility is necessary, not sufficient.

    A Specifier may add an objective whose bar is not one of the campaign's ranking
    objectives. Counting those nodes as satisfying it merely because they are feasible would
    wave the new bar through - the opposite error to the one above, and just as quiet.
    """
    nodes = [_node(score=-300.0, sc=0.80, fa_rep=140.0),
             _node(score=-400.0, sc=0.70, fa_rep=40.0)]
    ev = _evidence(nodes)
    spec = _as_spec([SpecObjective(
        aim="packing", targets=["fa_rep"],
        satisfied_when=SatisfactionRule(kind="metric_in_range", metric="fa_rep",
                                        max=100.0, n=2))])

    assert len(ev.observation.feasible) == 2, "both are feasible on the campaign's objectives"
    assert await BaseSpecifier().satisfied(spec, ev) == [], \
        "only one of the two clears the new bar, and two were asked for"

    next(iter(spec.objectives.values())).satisfied_when.n = 1
    assert len(await BaseSpecifier().satisfied(spec, ev)) == 1


async def test_existence_rules_still_ask_the_registry():
    """`count`, `artifact_present` and `metric_present` ask what EXISTS, not what is good.

    Routing those through feasibility would make a campaign unable to acknowledge data that
    had plainly arrived - a tool reported a number, and the Listener would deny it because no
    design was good enough yet.
    """
    ev = _evidence([_node(score=100.0, sc=0.10)])       # arrived, and not feasible
    assert ev.observation.feasible == []

    spec = _as_spec([
        SpecObjective(aim="anything at all",
                      satisfied_when=SatisfactionRule(kind="count", n=1)),
        SpecObjective(aim="a reading of score", targets=["score"],
                      satisfied_when=SatisfactionRule(kind="metric_present",
                                                      metric="score", n=1))])
    assert len(await BaseSpecifier().satisfied(spec, ev)) == 2, \
        "both of these are about arrival, and the data arrived"
