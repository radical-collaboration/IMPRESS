"""T5 - the reasoner in a genuinely separate process.

`core/session.py` has always described the split it was designed for: "a reasoner on a
login node talking to an executor inside a batch allocation". Everything needed for it
was true - the surface is request/response, every value is serializable, the HTTP adapter
carries the whole control plane - except that nothing implemented `CampaignSession` over
that transport. A caller on the far side could submit and then poll, which is not the
same thing: a driver blocks in `result()`, a `conduct` reasoner collects with
`as_completed`, and neither of those crossed the wire.

The assertion that matters is the first one: an UNMODIFIED model-D policy, driven by the
unmodified driver, reaches the same tree and the same Pareto front from outside the
process as it does inside it. If that holds, "where the reasoner runs" really is a
deployment decision and not an architectural one.

Mock tools only - no GPU, no real toolkit, like the rest of the campaign tier.
"""
from __future__ import annotations

import asyncio
import contextlib
import json

import pytest

from impress_a.cli import ReasonerSink, control_campaign
from impress_a.compose.composer import Composer
from impress_a.compose.interlock import PatternRecord
from impress_a.compose.validate import SiteCaps
from impress_a.control.http import ControlPlaneClient, ControlPlaneServer
from impress_a.control.plane import InProcessControlPlane
from impress_a.control.session import RemoteSession
from impress_a.core.decision import ExperimentIntent
from impress_a.core.pareto import Direction, Objective
from impress_a.core.session import (
    CampaignSession,
    CampaignStopped,
    SubmissionRejected,
)
from impress_a.manager import CampaignManager, CampaignSpec
from impress_a.policy.planners import ThresholdPlanner
from impress_a.policy import registry as reasoners
from impress_a.policy.registry import RolePair
from impress_a.policy.specifiers import ThresholdSpecifier
from impress_a.runtime.roles import RolesDriver, goal_from_spec
from impress_a.tools.registry import Registry

CHAIN = ["mock_generate", "mock_design", "mock_fold", "mock_score"]
OBJS = [Objective(name="sc_rmsd", direction=Direction.MIN, max=3.0),
        Objective(name="iptm", direction=Direction.MAX, min=0.55),
        Objective(name="ddg", direction=Direction.MIN)]


@pytest.fixture(scope="module")
def reg():
    return Registry().load()


def _spec(cid, root, **kw):
    return CampaignSpec(campaign_id=cid, goal="stabilize", objectives=OBJS,
                        budget={"gpu_hours": 2.0, "cpu_hours": 12.0},
                        max_cycles=kw.pop("max_cycles", 4),
                        site=SiteCaps(gpu_api="cuda", gpus_per_node=1),
                        backend="concurrent", backend_config={"workers": 2},
                        root=str(root), **kw)


class Idle:
    """The in-process half of a split campaign: it holds the allocation and decides
    nothing. Every decision arrives from the other side of the socket."""

    name = "idle"

    async def conduct(self, session):
        await asyncio.sleep(3600)


async def _guarded(caller, plane, cid):
    """Run the caller, then end the campaign whatever happened - otherwise a failed
    assertion leaves `Idle` asleep and the test hangs instead of reporting."""
    try:
        await caller()
    finally:
        await plane.stop(cid, "caller finished")


def _pair():
    """Model D's two halves - which, since phase 11, is what model D *is*.

    `ThresholdPolicy` and the `decide(obs) -> Decision` contract are gone, so there is no
    "unchanged policy" to drive over the wire any more. The claim this file exists for is
    unchanged: where a reasoner runs is a deployment decision rather than an architectural
    one, and the same reasoner must reach the same campaign from outside the process.
    """
    return RolePair(ThresholdSpecifier(), ThresholdPlanner(stages=CHAIN))


def _shape(nodes):
    """Compare campaigns by what they FOUND, not by the ids they minted.

    Node ids carry a per-process token and a sequence, so two campaigns can be identical
    scientifically and share not one id. What has to match is the lineage structure, the
    QC verdict and the numbers.
    """
    return [(n.cycle, n.qc.verdict.value,
             sorted((k, p.value) for k, p in n.properties.items()))
            for n in nodes]


def _trust(mgr, reg, stages=CHAIN):
    """Mark the self-consistency shape already proven at this site.

    The interlock refuses to run an UNTRUSTED pattern concurrently with itself, so a
    fan-out of one novel workflow is not something any reasoner may do - remote or not.
    """
    sig = Composer(reg).compose(
        ExperimentIntent(goal="g", stages=stages, replicas=1), "probe"
    ).pattern_signature()
    mgr.trust.patterns[sig] = PatternRecord(signature=sig, trusted=True, clean_runs=3)


def test_a_remote_session_is_a_campaign_session():
    """`CampaignSession` is `runtime_checkable`; this is the check it exists for.

    A driver accepts a session, not a transport. If this fails, models A, B and D cannot
    be pointed at a remote campaign whatever else works.
    """
    session = RemoteSession(object(), "c-1")
    assert isinstance(session, CampaignSession)
    assert isinstance(session, CampaignSession) == isinstance(
        RemoteSession(object(), "c-2"), CampaignSession)


async def test_an_unchanged_policy_reaches_the_same_campaign_out_of_process(reg, tmp_path):
    """Model D, driven by its own two halves, over a socket - same result.

    Both halves get their own campaign root so each starts from an empty trust ledger;
    sharing one would let the first campaign promote the pattern the second then runs
    under different scrutiny, and the comparison would be measuring the ledger.
    """
    reference = await CampaignManager(
        _spec("t-parity", tmp_path / "in-process"), _pair(), reg).run()

    s = _spec("t-parity", tmp_path / "remote")
    mgr = CampaignManager(s, Idle(), reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)

    async with ControlPlaneServer(plane) as server:
        async def drive():
            async with ControlPlaneClient(server.base_url) as api:
                session = RemoteSession(api, cid, wait_s=10.0)
                assert isinstance(session, CampaignSession)
                # Exactly what `CampaignManager._reasoner()` builds in process, around
                # halves that have no idea they are not there.
                pair = _pair()
                await RolesDriver(
                    goal_from_spec(s), pair.specifier, pair.planner,
                    max_turns=s.max_cycles, max_attempts=s.max_attempts,
                    concurrency=s.concurrency).conduct(session)

        t = asyncio.create_task(_guarded(drive, plane, cid))
        res = await asyncio.wait_for(mgr.run(), timeout=180)
        await t

    assert len(res.tree) == len(reference.tree) > 0
    assert _shape(res.tree) == _shape(reference.tree), \
        "the same halves must explore the same design space from outside the process"
    assert _shape(res.front) == _shape(reference.front), \
        "and rank it the same way"
    assert res.stop_reason == reference.stop_reason
    assert res.cycles == reference.cycles


async def test_a_rejection_crosses_the_wire_with_its_gate_and_reason(reg, tmp_path):
    """Admission is synchronous, and a 409 is a `SubmissionRejected` on this side.

    The bounded retry depends on the policy being told WHY in the same breath as it
    asked. A transport that flattened the refusal into a generic error would leave
    `on_rejected` with nothing to act on.
    """
    s = _spec("t-remote-reject", tmp_path, max_cycles=99)
    mgr = CampaignManager(s, Idle(), reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)

    async with ControlPlaneServer(plane) as server:
        async def drive():
            async with ControlPlaneClient(server.base_url) as api:
                session = RemoteSession(api, cid)
                with pytest.raises(SubmissionRejected) as caught:
                    await session.submit(ExperimentIntent(
                        goal="g", stages=["no_such_tool"], replicas=1))
                assert caught.value.failure.gate == "type"
                assert "no_such_tool" in caught.value.failure.reason
                assert caught.value.failure.transient is False
                await session.stop("done")

        t = asyncio.create_task(_guarded(drive, plane, cid))
        await asyncio.wait_for(mgr.run(), timeout=60)
        await t


async def test_as_completed_delivers_runs_over_the_wire_as_they_finish(reg, tmp_path):
    """The other collection mechanism, remoted.

    In process this consumes `CampaignExecutor._completed`, an `asyncio.Queue` that by
    construction cannot be seen from another process. Here the same sequence arrives on
    the event stream - so a `conduct` reasoner fanning out and adapting to whatever lands
    first is expressible from outside the allocation too, which was the originating
    requirement for the whole decoupling.
    """
    s = _spec("t-remote-ensemble", tmp_path, max_cycles=99, concurrency=8)
    mgr = CampaignManager(s, Idle(), reg)
    _trust(mgr, reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)

    submitted: list[str] = []
    collected: list[str] = []
    overlapped = 0

    async with ControlPlaneServer(plane) as server:
        async def drive():
            nonlocal overlapped
            async with ControlPlaneClient(server.base_url) as api:
                session = RemoteSession(api, cid, wait_s=10.0, event_timeout_s=3.0)
                obs = await session.observe()
                for _ in range(4):
                    submitted.append(await session.submit(ExperimentIntent(
                        goal=obs.goal, stages=CHAIN, replicas=1)))
                overlapped = len(await session.inflight())
                async for outcome in session.as_completed(submitted):
                    collected.append(outcome.run_id)
                    assert outcome.artifacts, "a delivered run must carry what it made"
                await session.stop("ensemble complete")

        t = asyncio.create_task(_guarded(drive, plane, cid))
        res = await asyncio.wait_for(mgr.run(), timeout=180)
        await t

    assert overlapped > 1, "four experiments were submitted without waiting on any"
    assert sorted(collected) == sorted(submitted), \
        "every submitted run must be delivered exactly once"
    assert len(mgr.tree) >= 4, "each lineage is its own candidate"
    assert res.stop_reason == "ensemble complete"


async def test_as_completed_is_woken_when_the_campaign_ends(reg, tmp_path):
    """Nothing may be left iterating a campaign that has ended.

    In process the queue gets a `None` sentinel. Over the wire the sentinel is a record
    on the event stream, written at the same instant and for the same reason - after
    drain, when nothing further can possibly arrive.
    """
    s = _spec("t-remote-ended", tmp_path, max_cycles=99, concurrency=8)
    mgr = CampaignManager(s, Idle(), reg)
    _trust(mgr, reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)
    woken = asyncio.Event()

    async with ControlPlaneServer(plane) as server:
        async def drive():
            async with ControlPlaneClient(server.base_url) as api:
                session = RemoteSession(api, cid, wait_s=5.0, event_timeout_s=3.0)
                obs = await session.observe()
                rid = await session.submit(ExperimentIntent(
                    goal=obs.goal, stages=CHAIN, replicas=1))
                # Ask for one run that will land and one that never will.
                try:
                    async for _ in session.as_completed([rid, "r9999"]):
                        await session.stop("stopping with a run still wanted")
                except CampaignStopped:
                    woken.set()

        t = asyncio.create_task(_guarded(drive, plane, cid))
        await asyncio.wait_for(mgr.run(), timeout=120)
        await t

    assert woken.is_set(), \
        "as_completed must be woken by the campaign ending, not left waiting"


async def test_termination_wakes_an_outstanding_remote_result(reg, tmp_path):
    """The characteristic hazard of the split, now with a socket in the middle.

    In process `CampaignExecutor.result` races the run's future against the halt event,
    because a terminating executor that simply stops answering deadlocks its reasoner.
    That race has to survive the transport: a long poll that returned "nothing yet"
    forever would be the same deadlock wearing a timeout.

    The pump is deliberately not started, so the run's future is one nothing will ever
    set - which is exactly the state the hazard describes, without a fast mock tool
    racing the assertion.
    """
    s = _spec("t-remote-stop", tmp_path, max_cycles=99)
    mgr = CampaignManager(s, Idle(), reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)
    await mgr.executor.start()
    try:
        async with ControlPlaneServer(plane) as server, \
                ControlPlaneClient(server.base_url) as api:
            session = RemoteSession(api, cid, wait_s=20.0)
            obs = await session.observe()
            rid = await session.submit(ExperimentIntent(
                goal=obs.goal, stages=CHAIN, replicas=1))

            waiting = asyncio.create_task(session.result(rid))
            await asyncio.sleep(0.2)
            assert not waiting.done(), \
                "result() must BLOCK on the far side, not poll from this one"

            await session.stop("stopped while the reasoner was waiting")
            with pytest.raises(CampaignStopped):
                await asyncio.wait_for(waiting, timeout=20)
    finally:
        await mgr.executor.shutdown()


async def test_the_rest_of_the_session_reaches_the_executor(reg, tmp_path):
    """`status`, `inflight`, `cancel`, `backtrack` and `request_human` over the wire.

    Each of these existed on `CampaignSession` and on the executor and had no route
    between them, which is why a remote caller had to poll `run_result` and could not
    branch the tree at all. ADR 0007 is the reason they were added to the CORE protocol
    first and only then rendered as routes.
    """
    s = _spec("t-remote-ops", tmp_path, max_cycles=99, concurrency=4)
    mgr = CampaignManager(s, Idle(), reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)

    async with ControlPlaneServer(plane) as server:
        async def drive():
            async with ControlPlaneClient(server.base_url) as api:
                session = RemoteSession(api, cid, wait_s=10.0)
                obs = await session.observe()
                rid = await session.submit(ExperimentIntent(
                    goal=obs.goal, stages=CHAIN, replicas=1))

                assert (await session.status(rid)).run_id == rid
                assert rid in {r.run_id for r in await session.inflight()}
                with pytest.raises(KeyError):
                    await session.status("r9999")

                outcome = await session.result(rid)
                assert outcome.run_id == rid and outcome.nodes

                branched = await session.backtrack(outcome.nodes[0], "trying again")
                assert mgr.tree.get(branched).parent == outcome.nodes[0], \
                    "backtracking branches the tree; it never deletes"

                # `since` is a watermark into absorption order, and it has to cross the
                # wire or a remote observer cannot ask "what landed since I last looked".
                after = await session.observe(since=obs.seq)
                assert after.recent and after.seq > obs.seq
                assert not (await session.observe(since=after.seq)).recent

                await session.cancel(rid)          # advisory, and finished anyway
                await session.request_human("which ligand?", {"tried": 1})

        t = asyncio.create_task(_guarded(drive, plane, cid))
        await asyncio.wait_for(mgr.run(), timeout=120)
        await t

    assert mgr.pending_human is not None
    assert mgr.pending_human.question == "which ligand?", \
        "a request for a human must reach the executor, not just the socket"


async def test_a_remote_reasoner_sees_its_own_results(reg, tmp_path):
    """The hook has to cross the wire, or a reasoner quietly changes behaviour remotely.

    This is the one thing the parity test could not catch. `interpret` was called by the
    executor, on the executor's OWN policy - which in a split campaign is the placeholder
    holding the allocation, not the reasoner that is deciding anything. So a policy that
    accumulated across runs stopped accumulating the moment it moved out of process:
    `ThresholdPolicy._stalled` stayed at 0 and the `Backtrack` it guarded became unreachable.
    Nothing failed; the policy just silently became a different policy.

    `interpret` is gone with the `decide` contract (phase 11), and what replaced it is the
    structural fix rather than a hook: the **Listener** collects every outcome and ingests it
    into its own `DataRegistry`, so a reasoner's view of its results is built on its own side
    of the socket and the executor never reaches into a reasoner at all. That is
    `policy/driver.py`'s own ruling about who collects an outcome, surviving the driver's
    deletion - so this test asserts the same property against the mechanism that holds it.
    """
    s = _spec("t-remote-ingest", tmp_path, max_cycles=3)
    mgr = CampaignManager(s, Idle(), reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)
    driver: list = []

    async with ControlPlaneServer(plane) as server:
        async def drive():
            async with ControlPlaneClient(server.base_url) as api:
                pair = _pair()
                d = RolesDriver(goal_from_spec(s), pair.specifier, pair.planner,
                                max_turns=s.max_cycles, max_attempts=s.max_attempts,
                                concurrency=s.concurrency)
                driver.append(d)
                await d.conduct(RemoteSession(api, cid, wait_s=10.0))

        t = asyncio.create_task(_guarded(drive, plane, cid))
        await asyncio.wait_for(mgr.run(), timeout=180)
        await t

    assert driver, "the remote driver never started"
    data = driver[0].data
    assert data.realized, \
        "the remote reasoner ingested nothing - it is not seeing its own results"
    runs = [d.from_run for d in data.realized if d.from_run]
    assert runs, "no datum records which run produced it"
    assert len(set(runs)) == len({r["run"] for r in mgr.prov.read("executions")}), \
        f"the reasoner saw {sorted(set(runs))} of the runs the executor settled"
    assert mgr.executor.policy is not driver[0], \
        "the placeholder, not the reasoner, is what the executor holds - the point of the test"


# -- H8's caller-side half ------------------------------------------------------------------

class _Answering:
    """A reasoner that satisfies every schema it is shown. Model A's two live nodes.

    The twin of `test_reasoner_record._Answering`, and duplicated rather than imported: a
    test that reaches into another test module for its fake couples two files whose only
    real relationship is that both needed a model that answers.
    """

    model_id = "fake-remote-1"

    def __init__(self) -> None:
        self.prompt_tokens = 0
        self.completion_tokens = 0

    async def think(self, node, prompt, schema):
        self.prompt_tokens += 10
        self.completion_tokens += 3
        return {"strategy": "explore", "hypothesis": "nothing is limiting it yet",
                "lineages": 1, "rationale": "a reason"}


async def test_a_remotely_driven_reasoner_writes_its_transcript_to_the_campaign(reg, tmp_path):
    """H8's caller-side half, at the seam: `impress-a control`'s own records reach `provenance/`.

    The in-process twin is
    `test_reasoner_record::test_a_campaign_writes_its_reasoners_decisions_to_provenance`.
    That one passed throughout the period in which a REMOTELY driven arm wrote nothing at
    all, which is the shape H8 keeps recurring in - every test asserted at the half.

    What the four-arm smoke found (asteer backlog 92): arm B wrote 26 transcript records and
    arm C wrote 0, with no degraded events and no directive counts, because `control` had
    nowhere to put them. §8 names "a model-C arm that silently fell back and was reported as
    model C" as one of its two dangerous failure modes and its check is "zero degraded
    events" - unrunnable against an empty file, in the one arm whose whole claim is that an
    external model steered it.

    So this asserts the whole path: a half calls `ask`, `ask` calls the sink, the sink queues,
    the pump drains it over the control plane, and the SERVED executor appends to its own
    `provenance/decisions.jsonl`.
    """
    s = _spec("t-remote-sink", tmp_path, max_cycles=1)
    mgr = CampaignManager(s, Idle(), reg)
    _trust(mgr, reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)
    sink = ReasonerSink()

    async with ControlPlaneServer(plane) as server:
        async def drive():
            async with ControlPlaneClient(server.base_url) as api:
                session = RemoteSession(api, cid, wait_s=10.0)
                opts = reasoners.ReasonerOptions(stages=list(CHAIN), sink=sink,
                                                 max_cycles=1, reasoner=_Answering())
                pair = reasoners.build_roles("A", "A", opts)
                sink.bind_session(session)
                pump = asyncio.create_task(sink.pump(every_s=0.05))
                try:
                    await RolesDriver(goal_from_spec(s), pair.specifier, pair.planner,
                                      max_turns=1, max_attempts=2,
                                      concurrency=1).conduct(session)
                finally:
                    pump.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await pump

        t = asyncio.create_task(_guarded(drive, plane, cid))
        await asyncio.wait_for(mgr.run(), timeout=180)
        await t

    path = tmp_path / "t-remote-sink" / "provenance" / "decisions.jsonl"
    assert path.exists(), (
        "a remotely driven reasoner left no transcript - this is exactly the state arm C "
        "of the four-arm smoke was in, and it is what makes that arm unauditable")
    rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    asked = [r for r in rows if "node" in r]
    assert asked, "nothing recorded what the remote reasoner was asked or answered"
    assert {r["node"] for r in asked} <= {"hypothesize", "select_tasks"}
    for r in asked:
        assert r["model_id"] == "fake-remote-1", \
            "which model answered must survive the socket, or a C arm cannot be told from a D"
        assert "elapsed_s" in r and "prompt" in r and "ts" in r, \
            "compare_arms reads elapsed_s out of decisions for the decision-layer share"
    assert sink.written >= len(asked)
    assert sink.dropped == 0, "nothing may be dropped once the session is bound"
    assert sink.failed == 0 and sink.pending == 0, \
        "every queued record must have been drained before the socket closed"


async def test_a_remote_reasoner_may_not_write_the_campaigns_findings(reg, tmp_path):
    """The executor's refusal survives the socket, and does not take the campaign with it.

    `record_reasoning` takes two kinds. Over the wire the refusal has two jobs rather than
    one: it must still refuse, and it must arrive as a COUNT rather than as an exception in
    the reasoning loop - a reasoner that crashed its own campaign by mis-addressing a log
    line would be a worse failure than the one being prevented.
    """
    mgr = CampaignManager(_spec("t-remote-kinds", tmp_path), Idle(), reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)

    async with ControlPlaneServer(plane) as server:
        async with ControlPlaneClient(server.base_url) as api:
            session = RemoteSession(api, cid, wait_s=10.0)
            await session.record_reasoning("decisions", {"node": "n", "ok": True})
            with pytest.raises(RuntimeError, match="executor"):
                await session.record_reasoning(
                    "results", {"node": "n", "metrics": {"iptm": 0.99}})

            sink = ReasonerSink()
            sink.bind_session(session)
            sink("results", {"node": "n"})          # refused on the far side
            sink("decisions", {"node": "n2"})       # and the next one still lands
            assert await sink.drain() == 1
            assert sink.failed == 1 and sink.pending == 0

    rows = [json.loads(line) for line in
            (tmp_path / "t-remote-kinds" / "provenance" / "decisions.jsonl"
             ).read_text().splitlines() if line.strip()]
    assert [r["node"] for r in rows] == ["n", "n2"]
    assert not (tmp_path / "t-remote-kinds" / "provenance" / "results.jsonl").exists() or \
        all("iptm" not in line for line in
            (tmp_path / "t-remote-kinds" / "provenance" / "results.jsonl").read_text(
            ).splitlines()), "a reasoner's record must never reach the campaign's findings"


async def test_impress_a_control_itself_binds_the_sink_it_builds(reg, tmp_path):
    """The real entry point, not a pair assembled by the test. This is H8's actual lesson.

    The two tests above drive a sink this file bound by hand, so both would still pass if
    `cli.control_campaign` went back to building a sink with nowhere to write - which is
    precisely the state that produced arm C. H8's own post-mortem says why:
    *"every test asserted at the HALF"*. So this one calls `control_campaign` and asserts on
    the served campaign's files, with nothing in between.

    Model B with no `--model-profile`, because the registry then builds `RehearsalOracle` in
    process: a reasoner reached through `reasoning.ask` with no endpoint, no network and no
    profile file to keep in step with this test.

    The campaign it drives declares no `stages`, so that oracle refuses and the half falls
    back to its rule cascade - which makes this the **exact** scenario §8 of the
    pre-registration names: *"a model-C arm that silently fell back and was reported as
    model C"*, which it calls "byte-for-byte a D campaign". §8's check is verbatim *"The
    harness requires zero degraded events"*. Arm C of the smoke could run neither side of
    that check: it showed no evidence of a fallback and equally could not show its absence.
    So both files are asserted here - the refused attempts in `decisions`, and the
    `reasoner_degraded` row in `transitions` that `compare_arms` reads to VOID an arm.
    """
    s = _spec("t-control-binds", tmp_path, max_cycles=1)
    mgr = CampaignManager(s, Idle(), reg)
    _trust(mgr, reg)
    plane = InProcessControlPlane()
    cid = plane.register(mgr)

    async with ControlPlaneServer(plane) as server:
        async def drive():
            assert await control_campaign(server.base_url, cid, model="B") == 0

        t = asyncio.create_task(_guarded(drive, plane, cid))
        await asyncio.wait_for(mgr.run(), timeout=180)
        await t

    prov = tmp_path / "t-control-binds" / "provenance"
    rows = [json.loads(line) for line in
            (prov / "decisions.jsonl").read_text().splitlines() if line.strip()] \
        if (prov / "decisions.jsonl").exists() else []
    assert rows, (
        "`impress-a control` built a sink and left it unbound: a remotely driven arm is "
        "writing no transcript, which is backlog 92 happening again")
    assert any("node" in r or "policy" in r for r in rows)

    transitions = [json.loads(line) for line in
                   (prov / "transitions.jsonl").read_text().splitlines() if line.strip()]
    degraded = [r for r in transitions if r.get("event") == "reasoner_degraded"]
    assert degraded, (
        "the fallback happened and left no trace on the served campaign - this is the "
        "half of \u00a78's void rule that cannot be read as negative evidence")
    assert {r["fallback"] for r in degraded} and all("error" in r for r in degraded), \
        "a degraded event must say what fell back and why, or it cannot void an arm"
    # Written by the CALLER, into the file the executor also writes its own lifecycle rows
    # to. One writer per file is preserved because the caller does not write it: it asks
    # the executor to, over the plane, which is the whole point of the operation.
    assert any(r.get("event") in ("campaign_ended", "terminated") for r in transitions), \
        "the executor's own transitions must still be there beside the reasoner's"
