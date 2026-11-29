"""The control plane as roles: Listener, Specifier, Planner, Deployer.

One `conduct(session)` implementation, so the manager needs no new wiring: it already races a
reasoner's `conduct` against the executor's pump, and a role pipeline is a reasoner that happens
to be four cooperating responsibilities rather than one.

**Written against `CampaignSession`, never against the executor.** That is the whole reason
phase 1 builds this in-process: the same code runs across a socket in phase 7, where the Spec
Loop and Planning Loop move into a control process with their own event loop. The one engine
stays on the execution process's loop - `WorkflowEngine.__init__` captures the loop it is built
on, and an engine built elsewhere dispatches nothing while looking healthy (jobs 22328172,
22328262, two full allocations) - but nothing here touches an engine, so nothing here is
constrained by that.

The four responsibilities, and where each one lives in `conduct`:

* **Listener** - `_listen`: collect finished runs, ingest them into the `DataRegistry`, ask the
  Specifier which objectives are now satisfied, apply that, and stop the campaign when the Spec
  is complete. It *asks* to stop; the executor decides whether the campaign has actually ended,
  because budget, stagnation and repeated failure are facts about state a reasoner cannot see.
* **Specifier** - `_respecify`: one `revise` per signal, applied through the session so the
  executor remains the only writer and `specs` provenance is executor-written.
* **Planner** - `plan`/`replan`, with bounded retry per experiment.
* **Deployer** - `_deploy`: submit, and hold at most `concurrency` experiments open.

Both pieces of phase 1's scaffolding are gone (phase 11). `_intent_for` rendered a Stage back
into an `ExperimentIntent` because the executor had no other submit path; `submit_stage` is that
path now. And the `LegacyPlanner` overflow attributes carried the three non-planning members of
the old `Decision` union - Stop, Backtrack, RequestHuman - which have no equivalent here because
in this design they are not decisions a planner makes: stopping is the Listener's request and the
executor's call, and branching from an earlier node is a `SpecObjective.parent_node`.

So a Planner that returns no Stage has exactly one meaning, and `conduct` acts on it directly:
there is nothing left to plan. A Specifier that wants the campaign to end says so by leaving no
objective open, which makes `Spec.complete()` true - the designed path, with no special case.
"""
from __future__ import annotations

import logging
from typing import Any

from ..core.data import DataRegistry, TaskFuture
from ..core.goal import Goal
from ..core.session import CampaignSession, CampaignStopped, SubmissionRejected
from ..core.spec import ObjectiveStatus, Spec, SpecRevision, Stage
from ..policy.planner import PlanningContext
from ..policy.specifier import SpecEvidence

log = logging.getLogger(__name__)


class RolesDriver:
    """Listener + Specifier + Planner + Deployer over one `CampaignSession`."""

    name = "roles"

    def __init__(self, goal: Goal, specifier: Any, planner: Any, *, max_turns: int = 6,
                 max_attempts: int = 4, concurrency: int = 1,
                 publish: Any = None, stop_on_satisfaction: bool = True) -> None:
        self.goal = goal
        self.specifier = specifier
        self.planner = planner
        # Injected rather than discovered on the session. `publish_spec` is not a
        # `CampaignSession` member yet - it becomes one in phase 3, alongside `submit_stage`,
        # because ADR 0007 forbids an adapter carrying an operation the core protocol lacks and
        # `RemoteSession` cannot honour it until the plane does. Until then the driver declares
        # what it needs and the manager supplies the executor's own applier; duck-typing the
        # session for it would make "which objects answer this" unanswerable, which is the cost
        # `control/plane.py` paid for duck-typing `steer`.
        self.publish = publish
        self.max_turns = max_turns
        self.max_attempts = max_attempts
        self.concurrency = max(1, concurrency)
        #: Whether a satisfied Spec ENDS the campaign. False makes the allocation the thing
        #: that ends an arm, which is what a rate endpoint requires - see
        #: `CampaignSpec.stop_on_satisfaction` and `_respecify` below.
        self.stop_on_satisfaction = stop_on_satisfaction
        self.data = DataRegistry()
        self.spec: Spec = Spec()
        #: Objective ids whose satisfaction rule has already been seen to hold, so the
        #: dependent variable is written once per objective rather than once per cycle.
        self._satisfaction_seen: set[str] = set()

    # -- the loop ------------------------------------------------------------
    async def conduct(self, session: CampaignSession) -> None:
        outstanding: list[str] = []
        turn = 0
        try:
            self.spec = await self.specifier.initial_spec(self.goal)
            await self._publish(session, None)

            while turn < self.max_turns:
                obs = await session.observe()
                ev = SpecEvidence(obs, self.data)

                await self._respecify(session, ev, turn)
                if self.spec.complete() and self.stop_on_satisfaction:
                    return await session.stop("every spec objective satisfied")

                ctx = PlanningContext(self.goal, obs, in_flight=list(outstanding),
                                      last_rejection=obs.last_rejection)
                stage = await self.planner.plan(self.spec, ctx)
                if stage is None:
                    # One meaning, and the Planner contract says it: "I have nothing to plan."
                    # The old union had three other ways to answer - Stop, Backtrack,
                    # RequestHuman - and none of them is a planning decision in this design:
                    # stopping is the executor's call on the Listener's request, and branching
                    # from an earlier node is a `SpecObjective.parent_node`.
                    return await session.stop(
                        f"{getattr(self.planner, 'name', 'planner')} planned nothing at "
                        f"cycle {turn}")

                run_id = await self._deploy(session, stage, ctx, turn)
                if run_id is None:
                    return
                turn += 1
                outstanding.append(run_id)

                # Hold at most `concurrency` experiments open. At the default of 1 this waits
                # for each before asking again, which is the serial cycle the deleted driver
                # held and which every parity test was written against.
                while len(outstanding) >= self.concurrency:
                    await self._listen(session, outstanding.pop(0))

            await session.stop(f"max_cycles={self.max_turns} reached")
        except CampaignStopped:
            return      # the executor ended the campaign; it owns the reason

    # -- Listener ------------------------------------------------------------
    async def _listen(self, session: CampaignSession, run_id: str) -> None:
        """Collect one experiment, ingest it, and let the Planner see it.

        The observation is taken AFTER the outcome lands, so anything reading it sees the state
        the run produced rather than the state it started from.
        """
        outcome = await session.result(run_id)
        self.data.ingest(outcome)
        # No `after_collect` hook. The old `interpret` existed because a `decide` policy
        # accumulated state across runs and the executor had to tell it a result had landed;
        # the Listener owns ingestion now, which is `policy/driver.py`'s own ruling about who
        # collects an outcome, surviving the driver's deletion.

    # -- Specifier -----------------------------------------------------------
    async def _respecify(self, session: CampaignSession, ev: SpecEvidence,
                         turn: int = 0) -> None:
        """Ask the Specifier what holds, record it, and apply what the campaign is allowed to.

        **Satisfaction is always computed and always recorded.** Whether it is APPLIED is the
        campaign's call, and `stop_on_satisfaction: false` is how a rate measurement says no
        (backlog 94). The arms spec asks the allocation to be what ends an arm, and in the
        2026-11-28 smoke it was not: arm A stopped at 3 cycles and arm D at 5, both on "every
        spec objective satisfied", leaving 68% of the authorised GPU-h unspent and giving the
        rate's denominator a spread that is itself an arm effect.

        What is withheld is narrow, and the narrowness is the point. Only a DECLARED
        objective - one with no `parent_node` - stays open; a refinement is marked SATISFIED
        exactly as before. Suppressing those too would freeze `MAX_OPEN_REFINEMENTS` at its
        first refinement, since a satisfied refinement is what frees the slot for the next
        one, and the Specifier would stop being able to escalate - muting half of what the
        arms are comparing in order to measure the other half.

        Declared objectives staying open is not a bar being widened (backlog G1's
        antipattern). The rule is unchanged and so is the count it asks for; the campaign
        simply does not treat meeting it as a reason to hand back its allocation.
        """
        satisfied = await self.specifier.satisfied(self.spec, ev)
        rev = await self.specifier.revise(self.spec, ev)
        if satisfied:
            await self._note_satisfaction(session, satisfied, ev, turn)
            if not self.stop_on_satisfaction:
                satisfied = [oid for oid in satisfied
                             if (o := self.spec.objectives.get(oid)) is not None
                             and o.parent_node is not None]
        if satisfied:
            rev = rev.model_copy(update={
                "status_changes": {**rev.status_changes,
                                   **{oid: ObjectiveStatus.SATISFIED for oid in satisfied}}})
        if not rev.is_empty:
            await self._publish(session, rev)

    async def _note_satisfaction(self, session: CampaignSession, satisfied: list[str],
                                 ev: SpecEvidence, turn: int) -> None:
        """Write the cycle at which each objective's rule first held, once.

        The dependent variable `stop_on_satisfaction: false` buys back. Turning satisfaction
        off as a stopping rule would otherwise destroy the observation as well as the stop -
        and *when* an arm believes it is done is one of the more interesting things four
        reasoners could disagree about, since under the old behaviour it is the only thing
        that decided how much allocation each arm drew.

        Through `record_reasoning`, which is the one operation a reasoner may use to append to
        the campaign's own provenance (backlog H8), and `transitions` because that is where
        the campaign's state changes already live. It reaches a remotely driven arm by the
        same route as an in-process one, which is what ADR 0007's parity of evidence means
        here: arm C records this or the four arms are not measuring the same thing.

        **A lost row may not end an arm.** `RemoteSession.record_reasoning` raises on a refusal
        by design, and the campaign's own ending arrives as `CampaignStopped` - so that one is
        re-raised and everything else is counted as a warning, the same bargain
        `cli.ReasonerSink.drain` and `policy/reasoning._record` already make.
        """
        fresh = [oid for oid in satisfied if oid not in self._satisfaction_seen]
        if not fresh:
            return
        self._satisfaction_seen.update(fresh)
        record = {
            "event": "spec_satisfied",
            "cycle": turn,
            "campaign_cycle": ev.cycle,
            "objectives": sorted(fresh),
            "declared": sorted(
                oid for oid in fresh
                if (o := self.spec.objectives.get(oid)) is not None
                and o.parent_node is None),
            "feasible": len(ev.observation.feasible),
            "front": len(ev.observation.pareto_front),
            "applied": self.stop_on_satisfaction,
        }
        try:
            await session.record_reasoning("transitions", record)
        except CampaignStopped:
            raise
        except Exception as lost:           # noqa: BLE001 - a lost row may not end an arm
            log.warning("could not record spec_satisfied at cycle %s: %s", turn, lost)

    async def _publish(self, session: CampaignSession, rev: SpecRevision | None) -> None:
        """Hand the Spec, or one revision of it, to its only writer - and apply it here too.

        `rev is None` means "this is the initial Spec". The executor is the only writer of the
        APPLIED Spec, which is what the Reviewer's coverage gate reads; this driver keeps its
        own view of it, which is what `conduct` tests for completeness.

        **Both have to be updated, and that is not obvious in one process.** In-process the
        executor's `set_spec` stores the very object this driver holds, so a revision applied
        there mutated this one too - by aliasing, not by design. Across a socket the executor
        holds a deserialized copy, the local view never changed, `spec.complete()` was never
        true, and a campaign whose objectives were all satisfied ran on to its cycle limit.
        The in-process path passed for the wrong reason until the split exposed it.

        The returned generation is compared rather than ignored: two views of the Spec that
        disagree about how many revisions have been applied is the shape of that same bug
        coming back.
        """
        payload = self.spec if rev is None else rev
        if rev is not None:
            self.spec.apply(rev)
        applied = None
        if hasattr(session, "publish_spec"):
            applied = await session.publish_spec(payload)
        elif self.publish is not None:
            applied = self.publish(payload)
        if applied is not None and applied != self.spec.generation:
            log.warning(
                "spec generation diverged: the executor applied %s, this driver holds %s - "
                "the two views of the Spec are no longer the same revision",
                applied, self.spec.generation)

    # -- Deployer ------------------------------------------------------------
    async def _deploy(self, session: CampaignSession, stage: Stage,
                      ctx: PlanningContext, turn: int) -> str | None:
        """Submit one Stage, with bounded retry per experiment.

        Per experiment, not per cycle: that used to coincide because a cycle ran exactly one,
        and "per experiment" is what the rule always meant.
        """
        for _ in range(self.max_attempts):
            try:
                run_id = await session.submit_stage(stage)
            except SubmissionRejected as rejected:
                nxt = await self.planner.replan(stage, rejected.failure, self.spec, ctx)
                if nxt is None:
                    # `None` from `replan` means "I have no better Stage", which ends the
                    # campaign with the gate that refused it named - rather than with
                    # "planned nothing", which would say the planner never tried.
                    await session.stop(
                        f"rejected at {rejected.failure.gate}: {rejected.failure.reason}")
                    return None
                stage = nxt
                continue
            for task in stage.runs:
                self.data.expect(TaskFuture(
                    task_id=f"{run_id}/{task.task_id}", run_id=run_id, stage_id=stage.id,
                    objectives=list(task.objectives)))
            return run_id
        await session.stop(f"{self.max_attempts} attempts all rejected in cycle {turn}")
        return None


def goal_from_spec(spec: Any) -> Goal:
    """Build the caller's `Goal` from a `CampaignSpec`.

    The spec also carries how the campaign is *driven* - backend, concurrency, stagnation,
    cycle bounds - and none of that is the Goal. Keeping them apart is what makes
    `Goal -> Spec` a statement about the science rather than about the engine.
    """
    # `target_front` crosses, because it is success criteria rather than a loop knob - how
    # many designs over the bar the caller asked for, not how the engine gets there. Without
    # it the Specifier marks an objective satisfied on the FIRST design that clears it, and a
    # campaign asked for ten stops at one (backlog G11).
    return Goal(text=spec.goal, objectives=list(spec.objectives),
                budget=dict(spec.budget), target_front=spec.target_front)
