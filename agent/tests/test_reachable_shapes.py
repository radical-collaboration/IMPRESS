"""Every graph a Planner can compose, not just the one the campaign declares.

Arms B and C of the 2026-11-28 shakedown each had a cycle where the planner **dropped
`rfd3_design`** and re-designed sequences on backbones it already had. That five-tool graph
hashes to `11724f84f2ae9ad3`, against the two shapes `impress-a trust --assert` had been told
to cover - `f5b21d82924fbcd0` at width 1 and `78e730c67750a361` at width 4 - and its ledger
entry reads `seen` then `clean`: **admitted untrusted**, under the interlock's
10%-of-available scrutiny cap.

The margin was 6%. At the moment of admission `spent=6.40`, `available=13.60`, `cap=1.360`
against a `need` of `1.28`; under the pre-Amendment-2 budget of 15.0 the cap would have been
0.860 and **arm B would have been refused mid-run**, which §11 lists as an abort. Arms A and D
never varied their graph, so their ledgers stayed byte-identical while B's and C's did not -
which means the pre-registration's *"no arm spends allocation re-earning trust on a proven
Toolkit"* held only for the arms that happened not to deviate, and the interlock was taxing an
arm for the thing the experiment is measuring.

So the assertion has to cover the shapes a Planner can reach, and this is what pins the
enumeration to the Planner's own rule rather than to a guess at it. See asteer backlog 95.
"""
import pathlib

import pytest

from impress_a.cli import SUBCHAIN_EVIDENCE, _signatures_for, load_spec, reachable_chains
from impress_a.tools.registry import Registry
from impress_a.tools.view import view_of

ARMS = pathlib.Path(__file__).resolve().parents[1] / "campaigns/delta-small-molecule-arms.yaml"

#: The three signatures hardware has actually shown, from the shakedown's own ledgers.
WIDTH_1 = "f5b21d82924fbcd0"
WIDTH_4 = "78e730c67750a361"
#: The one that ran untrusted: the declared chain minus `rfd3_design`, at width 4.
DEVIATION = "11724f84f2ae9ad3"


@pytest.fixture(scope="module")
def reg():
    return Registry().load()


@pytest.fixture(scope="module")
def spec():
    return load_spec(ARMS)


def test_the_enumeration_contains_the_shape_that_ran_untrusted(spec, reg):
    """The whole of backlog 95, as one assertion.

    `11724f84f2ae9ad3` is not a hypothetical. It is what arms B and C composed on hardware,
    and the enumeration has to produce it from the spec file alone - before the run, with no
    ledger to read.
    """
    sigs = {sig for sig, _tools, _w, _declared in _signatures_for(spec, [1, 4])}

    assert DEVIATION in sigs, (
        "the five-tool shape that was admitted untrusted in the shakedown is still not "
        "enumerated, so asserting from this spec would leave it untrusted again")
    assert {WIDTH_1, WIDTH_4} <= sigs, \
        "the two shapes the smoke DID assert must still be covered"


def test_the_declared_chain_is_distinguished_from_every_sub_chain(spec):
    """The second half of the row: what evidence each assertion rests on.

    `impress-a validate-tasks` composes the **declared** chain once at width 1 and runs it, so
    every Task in a sub-chain is proven on this hardware - and the sub-chain's own wiring is
    not. Asserting one on the strength of the whole is a claim, and a claim belongs in
    `asserted_reason` where a later reader will look for it, rather than being assumed.
    """
    shapes = _signatures_for(spec, [1, 4])
    declared = [s for s in shapes if s[3]]
    assert len(declared) == 2, \
        f"exactly one declared-chain shape per width, got {[s[1] for s in declared]}"
    assert {s[0] for s in declared} == {WIDTH_1, WIDTH_4}
    assert all(len(s[1]) == 6 for s in declared)
    assert any(not s[3] for s in shapes), "no sub-chain enumerated at all"
    assert all(len(s[1]) <= 6 for s in shapes)

    # And the qualifier says what is missing rather than merely that something is.
    assert "not itself executed by validate-tasks" in SUBCHAIN_EVIDENCE
    assert "every Task here is proven" in SUBCHAIN_EVIDENCE


def test_the_enumeration_is_the_planners_own_rule(spec, reg):
    """Not a guess at what a Planner might do: the rule it actually applies.

    `ThresholdPlanner._resolve` seeds `need` from the producers of the ready objectives'
    targets and then, if anything is needed at all, requires a producer for every one of the
    campaign's RANKED objectives - because a node missing one of those can never be feasible,
    and the executor refuses such a graph outright (backlog A8). So the chain for a subset is
    exactly `required_closure(ranked, subset)`, which is what `reachable_chains` computes.

    The consequence worth pinning is the exclusion: a subset omitting a ranked producer is
    composable and NOT reachable, and asserting it would grant trust to a shape that cannot
    run. For this chain that is 21 of the 63 structurally closed subsets.
    """
    from itertools import combinations

    view = view_of(reg, list(spec.stages))
    declared = [t for t in spec.stages if t in view]
    chains = {tuple(c) for c in reachable_chains(spec, reg)}

    # Every chain is require-closed: a tool whose input port has a producer in the chain is
    # wired to it, and no chain needs a tool it does not contain.
    for chain in chains:
        need, wiring = set(), {}
        for tool in chain:
            view.require(tool, list(chain), need, wiring)
        assert tuple(t for t in declared if t in need) == chain, \
            f"{chain} is not closed under `require`, so no Planner composes it"

    # Composable but unreachable: closed under `require`, yet missing a ranked producer.
    ranked = [o.name for o in spec.objectives]
    composable = set()
    for size in range(1, len(declared) + 1):
        for subset in combinations(declared, size):
            need, wiring = set(), {}
            for tool in subset:
                view.require(tool, list(subset), need, wiring)
            if tuple(t for t in declared if t in need) == subset:
                composable.add(subset)

    assert chains < composable, "the reachable set must be a strict subset of the composable"
    for chain in composable - chains:
        # Each of these fails one of the two conditions the Planner imposes, and the message
        # says which - an excluded shape with no reason is an enumeration that has drifted.
        missing = [m for m in ranked if view.producer_of(m, list(chain)) is None]
        closure, _w = view.required_closure(ranked, list(chain))
        orphans = [t for t in chain if t not in closure]
        assert missing or orphans, (
            f"{chain} reports every ranked objective AND contains nothing the chain does "
            f"not need, so a Planner can reach it - it must be enumerated")
        # And what the Planner composes INSTEAD is enumerated - unless it composes nothing,
        # which is a chain reporting no ranked objective at all and so refused by A8.
        assert not closure or tuple(closure) in chains, \
            f"{chain} narrows to {closure}, which must itself be enumerated"

    # The orphan case is worth naming, because it is the one a reader will not predict. The
    # declared chain minus `packmin` and `ligandmpnn_design` keeps `rfd3_design`, and nothing
    # left in it consumes a bare backbone: `fastrelax` wants the packed complex `packmin`
    # builds. So `require` never reaches rfd3, the Planner composes the three-tool chain, and
    # the four-tool set is closed only because the enumeration above seeded it by hand.
    orphaned = ("rfd3_design", "fastrelax", "filter_shape", "boltz_predict")
    assert orphaned in composable and orphaned not in chains
    assert tuple(view.required_closure(ranked, list(orphaned))[0]) == (
        "fastrelax", "filter_shape", "boltz_predict")


def test_the_full_chain_alone_is_not_enough(spec):
    """The behaviour this replaces, stated so the regression is nameable.

    Asserting the declared chain at two widths is what the smoke did, and it is what left
    `11724f84f2ae9ad3` untrusted. Two shapes is the number to regress to.
    """
    shapes = _signatures_for(spec, [1, 4])
    assert len(shapes) > 2, (
        f"only {len(shapes)} shape(s) enumerated - this is the smoke's behaviour, which "
        f"admitted a deviating graph untrusted under the scrutiny cap")
    assert len({s[0] for s in shapes}) == len(shapes), \
        "two shapes hashed the same, so one of them is not being asserted"


def test_width_is_still_part_of_the_signature(spec):
    """Backlog A10, unchanged: replica multiplicity is hashed, so width 4 is its own shape.

    Enumerating chains must not quietly collapse the width axis - the shakedown found an
    unasserted shape on each axis, G13 on width and 95 on chain, and fixing one by losing the
    other buys nothing.
    """
    one = {sig for sig, _t, w, _d in _signatures_for(spec, [1]) for _ in (0,) if w == 1}
    four = {sig for sig, _t, w, _d in _signatures_for(spec, [4]) if w == 4}
    assert one and four
    assert not (one & four), "a chain hashed the same at width 1 and width 4"


def test_a_campaign_with_one_stage_still_enumerates_it(reg):
    """The degenerate case: nothing to narrow, and the answer is still the chain itself."""
    from impress_a.compose.validate import SiteCaps
    from impress_a.core.pareto import Direction, Objective
    from impress_a.manager import CampaignSpec

    s = CampaignSpec(campaign_id="t-one", goal="g",
                     objectives=[Objective(name="iptm", direction=Direction.MAX, min=0.1)],
                     site=SiteCaps(gpu_api="cuda", gpus_per_node=1),
                     stages=["mock_fold"])
    assert reachable_chains(s, reg) == [["mock_fold"]]
