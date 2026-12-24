"""What ends an arm, and what merely gets recorded.

The four-arm endpoint is **distinct T2 designs per billed node-hour** over a common window,
and `campaigns/delta-small-molecule-arms.yaml` states in its own comment what a rate requires:
*"What must end an arm is the ALLOCATION, because an arm that stops early has had a different
draw budget from one that did not."* In the 2026-11-28 smoke that was not what happened. Arm A
stopped at 3 cycles (14m34s) and arm D at 5 (16m25s), both on *"every spec objective
satisfied"*, both far inside a one-hour wall; **5.079 of 16 authorised GPU-h were spent, 32%**.
`max_cycles: 200` was sized so that nothing but the allocation could bind, and satisfaction
bound first - at a different cycle in every arm, which puts an arm effect in the *denominator*
of a rate and makes §3's common window `T_cut = 3.25 h` unreachable.

`stop_on_satisfaction: false` is the withdrawal. It is deliberately NOT a widened bar (backlog
G1's antipattern): the satisfaction rule is unchanged, the count it asks for is unchanged, and
it is still evaluated every cycle. What changes is that the finding stops being a stop, and the
cycle at which an arm first believed itself done becomes a measured DEPENDENT VARIABLE - the
same treatment `stagnation_limit: 201` already gives `_stagnant` in the same file.

See asteer backlog 94.
"""
import json
import pathlib

import pytest

from impress_a.compose.validate import SiteCaps
from impress_a.core.pareto import Direction, Objective
from impress_a.core.spec import SatisfactionRule, Spec, SpecObjective
from impress_a.manager import CampaignManager, CampaignSpec
from impress_a.policy.planners import ThresholdPlanner
from impress_a.policy.registry import RolePair
from impress_a.policy.specifiers import ThresholdSpecifier
from impress_a.runtime.roles import RolesDriver
from impress_a.tools.registry import Registry

pytestmark = pytest.mark.asyncio

ROOT = "/tmp/impress_a_tests"
CHAIN = ["mock_generate", "mock_design", "mock_fold", "mock_score"]
#: Both bars are cleared by the first run, which is what makes this campaign stop early.
EASY = [Objective(name="iptm", direction=Direction.MAX, min=0.1),
        Objective(name="sc_rmsd", direction=Direction.MIN, max=99.0)]


@pytest.fixture(scope="module")
def reg():
    return Registry().load()


def _spec(cid: str, tmp_path, **kw) -> CampaignSpec:
    return CampaignSpec(campaign_id=cid, goal="stabilize", objectives=list(EASY),
                        budget={"gpu_hours": 2.0, "cpu_hours": 12.0},
                        max_cycles=kw.pop("max_cycles", 3),
                        site=SiteCaps(gpu_api="cuda", gpus_per_node=1),
                        backend="concurrent", backend_config={"workers": 2},
                        root=str(tmp_path), trust_root=str(tmp_path / "trust"), **kw)


def _pair() -> RolePair:
    return RolePair(ThresholdSpecifier(), ThresholdPlanner(stages=list(CHAIN)))


def _transitions(root, cid: str) -> list[dict]:
    found = [p for p in pathlib.Path(root).glob(f"{cid}/**/transitions.jsonl")
             if p.parent.name == "provenance"]
    assert len(found) == 1, f"expected one provenance transitions.jsonl, got {found}"
    return [json.loads(ln) for ln in found[0].read_text().splitlines() if ln.strip()]


async def test_a_satisfied_campaign_stops_by_default(reg, tmp_path):
    """The behaviour that is NOT changing, pinned first.

    A campaign whose question is "can this be done at all" is right to stop when it is. Every
    spec that declares nothing keeps this, which is why the default is `True`.
    """
    s = _spec("t-stop-default", tmp_path)
    res = await CampaignManager(s, _pair(), reg).run()

    assert s.stop_on_satisfaction is True, "the default must not move"
    assert res.stop_reason == "every spec objective satisfied"
    assert res.cycles < s.max_cycles, "it stopped before its cycle bound - that is the point"


async def test_the_allocation_binds_when_satisfaction_is_not_a_stop(reg, tmp_path):
    """The same campaign, one declaration different, running to its bound.

    Arm A and arm D reduced to their smallest form: identical objectives, identical tools
    clearing both bars on the first run, and the only difference is whether meeting the bar is
    a reason to hand the allocation back. `max_cycles` stands in for the wall clock here - it
    is the bound this campaign has - and the assertion is that it is what ends the run.
    """
    s = _spec("t-stop-allocation", tmp_path, stop_on_satisfaction=False)
    res = await CampaignManager(s, _pair(), reg).run()

    assert res.stop_reason != "every spec objective satisfied", (
        "the Spec was satisfied and the campaign handed back its allocation anyway - "
        "the denominator of a rate is then an arm effect (backlog 94)")
    assert res.stop_reason == f"max_cycles={s.max_cycles} reached"
    assert res.cycles == s.max_cycles, "every declared cycle must be spent"


async def test_satisfaction_is_still_measured_when_it_is_not_obeyed(reg, tmp_path):
    """The dependent variable the withdrawal buys back.

    Turning satisfaction off as a stopping rule would otherwise destroy the OBSERVATION along
    with the stop - and *when* an arm believes it is done is one of the more interesting things
    four reasoners could disagree about, since under the old behaviour it is the single number
    that decided how much allocation each arm drew.

    Written through `record_reasoning`, the one operation a reasoner may use to append to the
    campaign's own provenance (backlog H8), onto `transitions`, where the campaign's state
    changes already live.
    """
    s = _spec("t-stop-measured", tmp_path, stop_on_satisfaction=False)
    await CampaignManager(s, _pair(), reg).run()

    rows = [r for r in _transitions(tmp_path, s.campaign_id)
            if r.get("event") == "spec_satisfied"]
    assert rows, (
        "no `spec_satisfied` row: the stop was withdrawn and the finding went with it, "
        "which is a knob with no measurement behind it")
    first = rows[0]
    assert isinstance(first["cycle"], int)
    assert first["objectives"], "a satisfaction row that names no objective says nothing"
    assert first["declared"], "both bars are declared objectives, so both must be named here"
    assert first["applied"] is False, \
        "the row must say whether this campaign ACTED on the finding or only recorded it"

    # Once per OBJECTIVE, not once per cycle. The rule keeps holding every cycle after the
    # first, and a row per cycle would make the trace a function of how long the arm ran
    # rather than of when it believed itself done.
    seen = [oid for r in rows for oid in r["objectives"]]
    assert len(seen) == len(set(seen)), f"an objective was recorded twice: {rows}"

    # Exactly one of these rows is about the GOAL. Later rows name refinements, which the
    # Specifier opens and closes repeatedly over an allocation by design - which is why
    # `compare_arms.satisfaction_trace` counts only the rows carrying `declared`.
    goal_rows = [r for r in rows if r["declared"]]
    assert len(goal_rows) == 1, f"the declared objectives were satisfied twice: {goal_rows}"
    assert sorted(goal_rows[0]["declared"]) == sorted(goal_rows[0]["objectives"])


async def test_satisfaction_is_recorded_even_when_it_does_end_the_campaign(reg, tmp_path):
    """The measurement is not conditional on the knob.

    An arm that stops and an arm that does not must both leave the same row behind, or the two
    cannot be put in one table - and `impress-a compare` puts them in one table.
    """
    s = _spec("t-stop-recorded", tmp_path)
    res = await CampaignManager(s, _pair(), reg).run()
    assert res.stop_reason == "every spec objective satisfied"

    rows = [r for r in _transitions(tmp_path, s.campaign_id)
            if r.get("event") == "spec_satisfied"]
    assert rows, "the stopping arm recorded nothing about WHEN it was satisfied"
    assert rows[0]["applied"] is True


async def test_a_refinement_is_still_satisfied_so_the_specifier_can_escalate():
    """What is withheld is narrow, and the narrowness is load-bearing.

    `ThresholdSpecifier` holds at most `MAX_OPEN_REFINEMENTS` open refinements at a time, and a
    satisfied refinement is what frees the slot for the next one. Withholding SATISFIED from
    refinements as well would freeze the Specifier at its first escalation for the whole
    allocation - muting half of what the arms are comparing in order to measure the other half.

    So: a declared objective (no `parent_node`) stays open; a refinement does not.
    """
    driver = RolesDriver(_goal(), _SaysBothAreSatisfied(), None,
                         stop_on_satisfaction=False)
    declared = SpecObjective(aim="a", statement="declared", targets=["iptm"],
                             satisfied_when=SatisfactionRule(kind="metric_in_range",
                                                             metric="iptm", min=0.1, n=1))
    refinement = SpecObjective(aim="a", statement="refine", targets=["iptm"],
                               parent_node="n1",
                               satisfied_when=SatisfactionRule(kind="metric_in_range",
                                                               metric="iptm", min=0.9, n=1))
    driver.spec = Spec(objectives={declared.id: declared, refinement.id: refinement})
    session = _RecordingSession()

    await driver._respecify(session, _evidence(), turn=2)

    assert driver.spec.objectives[refinement.id].status.is_open is False, \
        "a satisfied refinement must close, or the Specifier can never escalate again"
    assert driver.spec.objectives[declared.id].status.is_open, \
        "a declared objective must stay open: the allocation is what ends the arm"
    assert not driver.spec.complete()
    assert [r["event"] for r in session.records] == ["spec_satisfied"]
    assert sorted(session.records[0]["objectives"]) == sorted([declared.id, refinement.id])
    assert session.records[0]["declared"] == [declared.id], \
        "`declared` separates the ids that were WITHHELD from the ones that were applied"


async def test_a_lost_satisfaction_row_does_not_end_an_arm():
    """`RemoteSession.record_reasoning` raises on a refusal, by design.

    That contract is right - "it was written or you were told" - and the catcher is the caller.
    Here the caller is the Listener, and an arm that died at hour three because a bookkeeping
    row could not be appended would have lost the allocation to its own provenance.
    """
    driver = RolesDriver(_goal(), _SaysBothAreSatisfied(), None,
                         stop_on_satisfaction=False)
    declared = SpecObjective(aim="a", statement="declared", targets=["iptm"],
                             satisfied_when=SatisfactionRule(kind="metric_in_range",
                                                             metric="iptm", min=0.1, n=1))
    driver.spec = Spec(objectives={declared.id: declared})

    await driver._respecify(_RefusingSession(), _evidence(), turn=1)

    assert driver.spec.objectives[declared.id].status.is_open, \
        "the campaign must carry on with its objective still open"


async def test_the_observation_carries_the_rule_a_remote_driver_needs(reg, tmp_path):
    """ADR 0007's parity of evidence, in the half that says how a campaign is driven.

    A remote driver builds itself from the observation and from nothing else. Without this
    field arm C would stop on satisfaction while A, B and D ran to their allocation - a
    difference between arms which is not the model, which is exactly what `impress-a compare`'s
    one-variable guard exists to refuse. It is the same gap `max_cycles` and `target_front`
    each had, found twice before (backlogs G11 and X1).
    """
    s = _spec("t-stop-observed", tmp_path, stop_on_satisfaction=False)
    mgr = CampaignManager(s, _pair(), reg)
    assert mgr.executor.observe().stop_on_satisfaction is False
    # And the default survives the round trip, so no campaign that declares nothing moves.
    plain = _spec("t-stop-observed-default", tmp_path)
    assert CampaignManager(plain, _pair(), reg).executor.observe().stop_on_satisfaction


# -- doubles ----------------------------------------------------------------

def _goal():
    from impress_a.core.goal import Goal
    return Goal(text="g", objectives=list(EASY))


def _evidence():
    from impress_a.core.data import DataRegistry
    from impress_a.core.decision import CampaignObservation
    from impress_a.policy.specifier import SpecEvidence
    return SpecEvidence(
        CampaignObservation(campaign_id="c", cycle=4, goal="g", objectives=list(EASY)),
        DataRegistry())


class _SaysBothAreSatisfied:
    """A Specifier that finds every open objective satisfied and revises nothing."""

    name = "always-satisfied"

    async def satisfied(self, spec, ev):
        return [o.id for o in spec.open_objectives()]

    async def revise(self, spec, ev):
        from impress_a.core.spec import SpecRevision
        return SpecRevision()


class _RecordingSession:
    """Only the two operations `_respecify` reaches, and it must reach no others."""

    def __init__(self):
        self.records: list[dict] = []

    async def record_reasoning(self, kind, record):
        assert kind == "transitions", kind
        self.records.append(record)

    async def publish_spec(self, payload):
        return None


class _RefusingSession(_RecordingSession):
    async def record_reasoning(self, kind, record):
        raise RuntimeError("record_reasoning('transitions'): refused")
