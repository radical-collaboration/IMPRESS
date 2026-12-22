"""The executor: sole owner of campaign state.

Split out of the manager so that the reasoner stops being the loop body and becomes a
peer. The executor owns the tree, the budget, the trust ledger, provenance, the job
ledger, the engine and the table of runs in flight; the reasoner owns nothing and asks
for everything through `CampaignSession`.

ONE WRITER. Every mutation of campaign state happens here, and every mutating block is
free of `await` - so an observation can never be taken half way through absorbing a run.
That property is a discipline, not something the language enforces: adding an `await`
inside `observe` or `_absorb` would reintroduce torn reads, and they are nearly
impossible to diagnose from provenance afterwards.

The executor also DECIDES termination. The reasoner may request a stop; whether the
campaign has actually ended is not its call, because budget, stagnation and repeated
failure are all facts about state the executor alone holds.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..compose.composer import Composer
from ..compose.interlock import Scrutiny, TrustLedger
from ..compose.validate import SiteCaps, Validator
from ..core.artifacts import (
    AUTHORITY_ML_PREDICTOR,
    AUTHORITY_PHYSICS,
    Property,
    PropertySource,
)
from ..core.budget import BudgetLedger
from ..core.decision import (
    CampaignObservation,
    ExperimentIntent,
    PopulationStats,
    RequestHuman,
    ValidationFailure,
)
from ..core.pareto import Objective, feasible, pareto_front
from ..core.provenance import ProvenanceLog
from ..core.qc import GateOutcome, GateResult, QCVerdict
from ..core.results import RunOutcome, RunState, RunStatus
from ..core.session import CampaignStopped, SubmissionRejected
from ..core.spec import (
    Spec,
    SpecRevision,
    Stage,
    StageStatus,
    TaskDirective,
    TaskRecord,
    TaskState,
)
from ..core.tree import CampaignTree, DesignNode, NodeStatus
from ..exec.dispatch import ExecutionResults
from ..exec.ledger import JobLedger
from ..exec.resources import thread_share, warn_if_the_environment_displaced_the_share
from ..exec.stage import StageExecutor, command_slots
from ..exec.task_ledger import TaskLedger
from ..tools.gates import acceptance_bars_not_run
from ..tools.registry import Registry
from ..tools.view import view_of
from .reviewer import StageReviewer

#: Failures that are CONSEQUENCES of another task's failure rather than causes of their own.
#: asyncflow fails a dependent task with one of these as soon as its upstream raises, so a
#: four-stage graph whose second stage raises reports two failures and only one of them says
#: anything. Named rather than inferred, because "the first entry in `failures`" is the right
#: answer only while the dict happens to be in topological order.
CONSEQUENTIAL_FAILURES = ("DependencyFailureError",)


def one_line(text: Any, limit: int = 400) -> str:
    """A failure message as one bounded line, for a record rather than a log.

    Module scope since 2026-12-07 (backlog 163) because `_absorb` needs the same treatment
    for the same reason `why_run_failed` does, and a second copy of a truncation rule is a
    second place for the bound to drift. A raised task's message can carry a whole traceback;
    `provenance/results.jsonl` is a record of what happened, and one row per design node is
    what every analysis of this project reads.
    """
    flat = " ".join(str(text).split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "\u2026"


def why_run_failed(graph: Any, results: ExecutionResults) -> str:
    """One line naming the task, the tool and the reason a run counted as failed.

    **Written because the abort message named none of them.** `CampaignAborted: 3 consecutive
    all-failed runs` was the whole diagnosis a campaign offered, and a downstream report ran it
    through a regex and printed it verbatim. The information was never missing — `_record_evidence`
    has `results` in hand and `results.failures` already carries `"{type}: {message}"` per task —
    it simply was not carried the last four lines to where anyone reads it.

    Three things this says that the old message did not:

    * **Which task and which tool.** `failures` is keyed by node id; the node knows its tool.
    * **The cause rather than its consequences.** A dependent task is failed by asyncflow the
      moment its upstream raises, so the first failing task is the one worth naming and the
      `DependencyFailureError` entries beside it are noise.
    * **The integrity-gate case, which has no exception at all.** A run counts as failed when any
      task raised *or* any integrity gate failed (`_record_evidence`), and in the second case
      `failures` is empty — so a campaign aborting on `has_secondary_structure` used to report a
      count and nothing else. That is the shape of this project's own `hopeless` lab arm.

    "all-failed" also had to go: the measured case that prompted this had **2 of 4 tasks succeed**
    in every one of its runs. The rule is "any failure", not "every task", and a message that
    overstates what failed sends a reader looking at the wrong stage.

    The reason is collapsed to one line and truncated: a task's own message may be multi-line, and
    `analysis/mock_lab.py`'s `ABORT_RE` matches per line, so a newline here would silently throw
    away everything after it in the one report that reads this string.
    """
    def _tool(tid: str) -> str:
        return getattr(getattr(graph, "nodes", {}).get(tid, None), "tool", "?")

    causes = {tid: msg for tid, msg in results.failures.items()
              if not str(msg).startswith(CONSEQUENTIAL_FAILURES)}
    chosen = causes or results.failures
    if chosen:
        tid, msg = next(iter(chosen.items()))
        tail = ("" if causes else " (every failure was a dependency failure, so the cause is "
                                 "upstream of this run)")
        return f"first failing task {tid} ({_tool(tid)}): {one_line(msg)}{tail}"

    for tid, res in results.per_task.items():
        failed = [g for g in res.qc.failed() if g.get("role") == "integrity"]
        if failed:
            g = failed[0]
            return (f"no task raised; integrity gate failed on {tid} ({_tool(tid)}): "
                    f"{g.get('gate')} observed={g.get('observed')!r} "
                    f"threshold={g.get('threshold')!r} {one_line(g.get('detail') or '')}")

    return ("no task failure and no failed integrity gate were recorded, which should be "
            "unreachable: _record_evidence counts a run as failed on one or the other")


class ToolVocabularyRefused(RuntimeError):
    """The campaign cannot reach its goal with the tools it can see, so it never starts.

    **Both shapes of this were measured, and both reported success.** With
    `Registry.search_paths()` returning `[]`, the downstream ASD prototype ran to
    `exit=goals_satisfied`, published a model and promoted it on a corpus of `score: 0.0,
    best: {}` rows; the only signal anywhere was `planned nothing at cycle 0` at INFO, and
    every workflow still exited `rc=0`. A campaign naming a stage no toolkit provides fared no
    better: three cycles, then `CampaignAborted`, naming neither the stage nor the tool.

    Raised from `start()` **before the engine is constructed**, which is the whole point.
    Discovering this at cycle 0 costs a Dragon runtime and a worker pool; discovering it at
    cycle 3 costs an allocation. Nothing is published, because nothing ran.
    """


class CampaignAborted(RuntimeError):
    """Transient infrastructure failure, not a goal or a programming error.

    Adopted from campaign_manager (Phase 3): callers can alert on this differently from
    an unexpected crash.
    """


@dataclass
class CampaignSpec:
    campaign_id: str
    goal: str
    objectives: list[Objective]
    budget: dict[str, float] = field(default_factory=dict)
    max_cycles: int = 10      # runs a decide-style policy is driven through (a Backtrack
                              # is not one); a `conduct` reasoner is bounded by max_runs
    max_runs: int = 0         # submissions; 0 = unbounded. See `max_cycles`.
    # How many Pareto-front members the campaign is asking for. 0 keeps the reasoner's own
    # default, which is 3 - a sensible number for the mock demo and an arbitrary cap on a
    # campaign asked for ten designs. It belongs here rather than being inferred from
    # `objectives`, because `Objective` declares a metric target and says nothing about how
    # many designs satisfying it are wanted; the count is a property of the Goal.
    target_front: int = 0
    # Whether reaching `target_front` ENDS the campaign. True is the historical behaviour and
    # the right one for a campaign whose question is "can this be done at all".
    #
    # **False is what a RATE measurement needs** (backlog 94). The four-arm endpoint is
    # distinct T2 designs per billed node-hour over a common window, and the arms spec states
    # the requirement in its own comment: "What must end an arm is the ALLOCATION, because an
    # arm that stops early has had a different draw budget from one that did not." In the
    # 2026-11-28 smoke it did not hold - arm A stopped at 3 cycles and arm D at 5, both on
    # "every spec objective satisfied", both far inside a one-hour wall, and 32% of the
    # authorised GPU-h went unspent. The denominator of a rate then varies by an amount that
    # is itself an arm effect.
    #
    # This is NOT `stagnation_limit > max_cycles` widening a bar, which backlog G1 forbids.
    # Satisfaction is still COMPUTED every cycle and still recorded: `RolesDriver._respecify`
    # writes a `spec_satisfied` transition the first time each objective's rule holds. What
    # changes is that the finding stops being a stop - the cycle at which an arm first
    # believed itself done becomes a DEPENDENT VARIABLE, which is the treatment `_stagnant`
    # already gets in the same spec file.
    stop_on_satisfaction: bool = True
    # `real` | `mock` | `any`. Gate 6 (backlog E1): refuses a graph whose tools come from the
    # wrong side. `sites/*.yaml` has carried this switch, read by no code, since before the
    # mock-chain-on-a-GPU run it would have prevented; it lives here because `cli.load_spec`
    # reads this file and a key nobody reads is how it stayed inert. `any` keeps every
    # existing campaign working, and a campaign that cares declares it.
    tool_delivery: str = "any"
    concurrency: int = 1      # experiments allowed in flight at once
    stagnation_limit: int = 3
    # Backstop for runs exempted from the stagnation counter. A run that could not reach the
    # front is not evidence of stagnation (backlog G1) - but an exemption with no bound is
    # fail-open, and a campaign whose chain can NEVER produce a constrained objective would
    # then burn its whole allocation at full speed. This is not a search-shaping knob: it sits
    # well above any legitimate run of exploration, and tripping it means the chain is wrong
    # rather than unlucky.
    max_unproductive_runs: int = 8
    # Distinguishes this campaign instance's draws from every other's (backlog G7). Run labels
    # restart at `r0001` in every job, so without a salt every job drew the same designs: 17
    # on record were 5 independent folds sampled about three times each. Empty reproduces the
    # old behaviour exactly; `cli.load_spec` fills it from $IMPRESS_A_SEED_SALT, and it is
    # recorded in `campaign` provenance because a draw nobody can name is one nobody can
    # repeat.
    seed_salt: str = ""
    # How long the execution process will run without a word from the control process before
    # it drains and stops. 0 disables, which is right in-process - the roles are coroutines
    # beside the pump and cannot go silent without the whole process going with them.
    #
    # Across a socket they can, and then the failure is a campaign that silently stops
    # replanning while holding an allocation. Draining rather than aborting is deliberate:
    # in-flight work runs to completion and is absorbed, because cancellation is advisory and
    # throwing away results that are already paid for buys nothing.
    control_liveness_timeout_s: float = 0.0
    max_failed_cycles: int = 3
    max_attempts: int = 4              # bounded retry, for a `decide`-style policy
    max_admission_failures: int = 8    # executor-side cap; binds any reasoner
    site: SiteCaps = field(default_factory=SiteCaps)
    backend: str = "concurrent"
    backend_config: dict[str, Any] = field(default_factory=dict)
    root: str = "campaigns/_runs"
    # Where the SITE-scoped trust ledger lives, independent of `root`. Empty keeps the
    # historical `root/_trust`, which is right wherever CWD is stable - a laptop, the test
    # tier. It is wrong the moment something cds per run: `delta_gpu_run.sh` cds into
    # a per-job dir under $WORK_DIR/impress_a_runs, so a relative path resolved per job
    # and the ledger started empty every time. Promotion counts consecutive clean runs
    # within one file, so it was unreachable on Delta from the first run onward and the
    # trusted code path had never executed. `cli.load_spec` fills this from
    # $IMPRESS_A_TRUST_DIR; the launcher exports it beside MPNN_DIR and BOLTZ_CACHE.
    trust_root: str = ""
    # 0 disables: rhapsody's Dragon backend builds `Batch()` synchronously in its own
    # constructor (worker pool, GPU-affinity policies, telemetry) with no `await` points,
    # so a stall there blocks the event loop entirely - no heartbeat, no timeout, nothing
    # - until the whole allocation's walltime is spent. See `exec.backend.make_engine_bounded`.
    backend_startup_timeout_s: float = 0.0
    backend_startup_heartbeat_s: float = 30.0
    # The mirror image, and measured on the reference pipeline rather than assumed: on
    # IMPRESS job 22491438 `flow.shutdown()` never returned after every pipeline had
    # finished. The job sat 60 minutes and had to be cancelled by hand - ~64 GPU-hours,
    # 37% of its billed total, spent after the science was already done. Teardown is the
    # worst place to hang, because the campaign has its results and is throwing them away
    # by never writing the run to completion. 0 disables, as above.
    backend_shutdown_timeout_s: float = 0.0
    # The engine's own telemetry (asyncflow over rhapsody's TelemetryManager): one span per
    # Stage block with its nodes and their commands under it, task lifecycle events that name
    # the backend each task really ran on, and resource polls - written as JSONL under
    # `<root>/<campaign>/telemetry/` every this-many seconds and at stop. 0 disables, which is
    # the default because it needs the `[telemetry]` extra; a campaign that asks for it without
    # the extra is refused at start rather than run blind.
    telemetry_checkpoint_s: float = 0.0
    # A locally hosted reasoner, served by an `ai` route on this campaign's own engine
    # (`exec/backend.make_ai_backend`). Plain data from a `rhapsody_vllm` model profile - set by
    # the CLI from `--model-profile`, never from the campaign YAML, because which model reasons
    # is the arm, not the campaign. Empty: no `ai` route, and `infer` refuses.
    inference: dict[str, Any] = field(default_factory=dict)
    # WHICH tools this campaign is about. Without it every policy falls back to its own
    # default chain - which is the mock one - so a campaign naming real toolkits would
    # load them, validate them, and then run mocks.
    stages: list[str] = field(default_factory=list)
    # Campaign-level tool parameters: the ligand, the contig, anything that describes
    # the SCIENTIFIC QUESTION rather than the search strategy. Merged beneath whatever
    # a policy asks for, so a policy never has to know a tool's parameter names.
    params: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Ordering-only dependencies: tool id -> the tool ids it must run after, with no typed
    # port between them. A campaign-level declaration because it is a fact about THIS
    # chain -- which stages exist and what they measure -- rather than about the tool, and a
    # tool spec naming other toolkits' tool ids would couple them.
    #
    # Model C's client is what it exists for: `affdelta_score` featurises on ten metrics
    # produced by six different stages, and a `TaskRequest` reaches only the tasks wired
    # directly to it. Without this it saw one stage's metrics and refused the other nine
    # columns by name.
    after: dict[str, list[str]] = field(default_factory=dict)
    replicas: int = 0         # cap on lineages per experiment; 0 = policy decides


@dataclass
class CampaignResult:
    campaign_id: str
    cycles: int               # runs admitted; a Backtrack is not one
    stop_reason: str
    front: list[DesignNode]
    tree: CampaignTree
    corrections: list[str] = field(default_factory=list)
    runs: int = 0             # experiments submitted


@dataclass
class RunRecord:
    """One submitted experiment, from admission through to absorption.

    The signature and scrutiny ride here rather than in a loop variable: interlock
    bookkeeping has to apply to the run that actually finished, which stops being the
    most recently composed one as soon as two are outstanding.
    """

    run_id: str
    graph: Any
    signature: str
    scrutiny: Scrutiny
    intent: ExperimentIntent
    turn: int
    handle: Any = None
    state: RunState = RunState.ADMITTED
    cancel_requested: bool = False
    #: Absorptions visible when this run was admitted. What separates a run that had a
    #: chance to act on the last result from one already in flight when it landed.
    informed_by: int = 0
    #: Whether a node from this run's graph could be front-eligible at all. False for a
    #: chain that cannot produce some constrained objective - an explore chain, or one a
    #: budget correction truncated. Such a run is not evidence of stagnation (backlog G1).
    could_reach_the_front: bool = True
    #: Set when this run was admitted from a Stage rather than an intent. Exactly one of
    #: `intent` and `stage` is meaningful; `parent_node` reads whichever it is.
    stage: Any = None

    @property
    def parent_node(self) -> str | None:
        if self.stage is not None:
            return getattr(self.stage, "parent_node", None)
        return getattr(self.intent, "parent_node", None)


log = logging.getLogger(__name__)


async def engine_routes(spec: CampaignSpec) -> list[Any]:
    """The backends this campaign's engine is built over, for a caller that owns the engine.

    `[compute, local]`, plus `ai` when the reasoner is a locally hosted model - the same
    routes, built the same bounded way, as `CampaignExecutor.start` uses for its own engine.
    """
    from ..exec.backend import make_ai_backend, make_routes_bounded
    ai = await make_ai_backend(spec.inference) if spec.inference else None
    return await make_routes_bounded(spec.backend, spec.backend_config,
                                     spec.backend_startup_timeout_s,
                                     spec.backend_startup_heartbeat_s, ai=ai)


class CampaignExecutor:
    def __init__(self, spec: CampaignSpec, policy: Any = None,
                 registry: Registry | None = None, flow: Any = None):
        self.spec, self.policy = spec, policy
        #: An engine somebody else built and owns - AuCaM's, when this campaign runs as one of
        #: its workflows (CON-1). `start()` then uses it instead of building one, and neither
        #: starts its telemetry nor shuts it down: those are the owner's.
        self._injected_flow = flow
        self.reg = registry or Registry().load()
        self.tree = CampaignTree()
        self.budget = BudgetLedger(limits=dict(spec.budget))
        self.root = Path(spec.root) / spec.campaign_id
        self.prov = ProvenanceLog(self.root / "provenance")
        self.jobs = JobLedger(self.root / "jobs" / "ledger.jsonl")
        # A SECOND file, folded on task_id. Not a re-keying of the run ledger: run-keyed
        # recovery is what `RunService.outcome` depends on, so changing it would trade one
        # missing index for another.
        self.tasks = TaskLedger(self.root / "jobs" / "tasks.jsonl")
        trust_dir = Path(spec.trust_root) if spec.trust_root else Path(spec.root) / "_trust"
        self.trust = TrustLedger.load(trust_dir / f"{spec.site.gpu_api}.jsonl")
        self.composer = Composer(self.reg, seed_salt=spec.seed_salt)
        self.validator = Validator(self.reg, spec.site, self.budget,
                                   tool_delivery=spec.tool_delivery)
        self.reviewer = StageReviewer(self.validator, self.budget)
        self.cycle = 0
        # The APPLIED Spec. A Specifier authors revisions; this is the only writer, so `specs`
        # provenance is executor-written - which is the structural reason an arm's own
        # bookkeeping is never what it gets scored on. The Reviewer's coverage gate (phase 3)
        # reads this replica rather than whatever a Planner asserts is open, because not
        # trusting that assertion is the Reviewer's whole purpose.
        self.spec_state: Spec = Spec(campaign_id=spec.campaign_id)
        # Immutable for the campaign, so built once. Narrowed to the campaign's own stages
        # when it declared any: a Specifier shown the mock toolkit on a real campaign can map
        # the Goal onto outputs that would then execute mocks on a GPU allocation, which
        # plans/done/02-real-toolkit.md records as the headline bug of that work.
        self._toolkit = view_of(self.reg, list(spec.stages) or None)
        # Labels issued vs experiments actually dispatched. A rejected submission still
        # burns a label - the retry is a different graph with a different draw, so it
        # must not reuse one - but it never ran and must not be counted as a run.
        self.run_seq = 0
        self.dispatched = 0
        self.max_attempts = spec.max_attempts
        self.pending_human: RequestHuman | None = None
        #: Everything that wants to see provenance as it is written. A LIST, because it was a
        #: single slot and two things wanted it: `ControlPlane.register` assigns the event
        #: stream and `cli.run_campaign` assigns the log heartbeat, neither checks for the
        #: other, and the loser was evicted in silence - so serving a campaign over HTTP
        #: turned off its own progress log (backlog G18). `prov_sink` remains as a property
        #: over slot 0 so no existing caller moves.
        self._prov_listeners: list[Any] = []
        #: How many listener calls were dropped because a listener raised. Counted rather
        #: than propagated: see `_log`.
        self.prov_dropped: int = 0
        #: Whether a control plane registered this campaign - i.e. whether there IS an
        #: external caller that could go away. Set by `ControlPlane.register`; an
        #: `impress-a run` campaign never has one, and the liveness timeout is meaningless
        #: for it. Deliberately explicit rather than inferred from `prov_sink`, which the
        #: plane also happens to set: a liveness bound that stops campaigns must not rest on
        #: a side effect of provenance mirroring.
        self.under_external_control: bool = False
        self._stagnant = 0
        # Consecutive absorbed runs that could not have reached the front. Reset by any run
        # that could.
        self._unproductive = 0
        # Absorptions counted toward stagnation so far. Runs admitted before this
        # watermark were already in flight when the last counted result landed.
        self._counted_through = 0
        self._failed_runs = 0
        self.flow = None
        #: What the compute backend reports it has, `[{"id", "cores", "gpus"}, ...]`, probed
        #: once at `start()`. `[]` means unknown. Placement reads it; `spec.site` remains the
        #: declaration the validator checks graphs against.
        self.topology: list[dict[str, Any]] = []
        #: rhapsody's TelemetryManager, when `spec.telemetry_checkpoint_s` asks for one.
        self.telemetry: Any = None
        #: Cores this campaign may use, when its caller knows better than the cgroup - under
        #: an enclosing campaign manager the cgroup is shared with every sibling workflow
        #: (`integrations/aucam`). `None` reads the cgroup. Sizes each command's thread caps.
        self.cpu_share: int | None = None
        #: The execution loop: each admitted graph runs as one block on `flow`.
        self.dispatcher: StageExecutor | None = None
        #: Set once `start` has built the dispatcher, so work arriving over the control
        #: plane waits for an engine instead of meeting `dispatcher is None`.
        #:
        #: `serve` publishes `control_plane.url` BEFORE `mgr.run()`, and that file is the
        #: sidecar's go signal -- so a submission can arrive while the engine is still
        #: coming up. Under the concurrent backend that window is too small to hit, which
        #: is why thirteen passing tests never saw it; under Dragon it is seconds, and job
        #: 24728691 landed in it 3 s before `campaign_started`.
        self._started: asyncio.Event = asyncio.Event()
        self.last_rejection: ValidationFailure | None = None
        self._runs: dict[str, RunRecord] = {}
        self._inflight: dict[str, RunRecord] = {}
        self._outcomes: dict[str, RunOutcome] = {}
        self._waiters: dict[str, Any] = {}
        self._completed: asyncio.Queue = asyncio.Queue()
        self._halt = asyncio.Event()
        self._activity = asyncio.Event()
        # Pause gates ADMISSION, not execution: work already dispatched runs to
        # completion, because stopping it would mean cancelling it, and cancellation
        # here is advisory at best. `pause` has been on the control plane since the
        # first prototype and never did anything - nothing awaited it.
        self._paused = asyncio.Event()
        self._paused.set()
        self._stop_reason: str | None = None
        self._rejections = 0
        # Untrusted signatures currently in flight. Promotion counts CONSECUTIVE clean
        # runs, so N concurrent instances of one provisional pattern would promote it on
        # a single draw sampled N times - evidence the interlock never actually gathered.
        self._untrusted_inflight: set[str] = set()
        self._last_front_ids: set[str] = set()
        #: Monotonic time of the last call a control plane made. `None` until the campaign
        #: starts, so a slow startup is never mistaken for a lost planner.
        self._last_contact: float | None = None
        # Node ids in ABSORPTION order. `recent` used to mean "nodes stamped with the
        # previous cycle", which is only meaningful while a cycle absorbs exactly one
        # result. A cursor into this list says "what has landed since you last looked",
        # which stays true however many runs are in flight.
        self._absorbed: list[str] = []
        self._cursor = 0

    # -- provenance ----------------------------------------------------------
    # -- provenance listeners ------------------------------------------------

    @property
    def prov_sink(self) -> Any:
        """The first listener, for every caller written when there could be only one."""
        return self._prov_listeners[0] if self._prov_listeners else None

    @prov_sink.setter
    def prov_sink(self, sink: Any) -> None:
        if sink is None:
            self._prov_listeners.clear()
        elif self._prov_listeners:
            self._prov_listeners[0] = sink
        else:
            self._prov_listeners.append(sink)

    def add_prov_listener(self, sink: Any) -> None:
        """Also mirror provenance to `sink`, without displacing anything already listening."""
        if sink is not None and sink not in self._prov_listeners:
            self._prov_listeners.append(sink)

    def _log(self, kind: str, record: dict[str, Any]) -> None:
        """Write provenance, then mirror it to every listener.

        The plane has always assigned `manager.prov_sink`; nothing ever read it, so
        `events()` could only ever replay the plane's own calls and never saw anything
        the campaign actually did.

        Each listener is guarded. A listener is a bystander and this process is holding an
        allocation, so a broken one must cost a log line and a counter - it used to be able
        to take the campaign down from inside a provenance write, which is the most
        expensive possible place to raise. `policy/reasoning._record` has always guarded its
        sink for exactly this reason; this is the same rule, arriving late.
        """
        self.prov.append(kind, record)
        for sink in list(self._prov_listeners):
            try:
                sink(self.spec.campaign_id, kind, dict(record))
            except Exception as broken:          # noqa: BLE001 - see the docstring
                self.prov_dropped += 1
                log.warning("provenance listener %r failed on %s (%d dropped): %r",
                            getattr(sink, "__name__", type(sink).__name__), kind,
                            self.prov_dropped, broken)

    #: The only provenance streams a REASONER may append to. Both describe the reasoner's
    #: own behaviour and nothing else: what it was asked, what it answered, and whether it
    #: fell back. A reasoner that could write `results` or `tasks` would be writing the
    #: campaign's findings, which is the executor's job and the whole reason
    #: `analysis/compare_arms` scores from these files rather than from an arm's own notes.
    REASONER_KINDS = ("decisions", "transitions")

    def record_reasoning(self, kind: str, record: dict[str, Any]) -> None:
        """Append one record a reasoner authored, through the executor's own writer.

        The reasoner sink (`policy/reasoning.ask`, `policy/reasoning.degraded`) had writers
        throughout `policy/` and no subscriber: `ReasonerOptions.sink` was never passed, so a
        live campaign left no prompt, no reply, no model id, no timing and no degraded event.
        `analysis/compare_arms` has read all four since it was written, which meant the
        pre-registration's "an arm shown to have degraded is void" rule could not fire.

        Routed here rather than letting a half hold a `ProvenanceLog` of its own, so the
        executor stays the single writer of every file under `provenance/` - two writers
        appending to one JSONL is a torn line waiting for a long campaign - and so the
        allowed kinds are enforced in one place.
        """
        if kind not in self.REASONER_KINDS:
            raise ValueError(
                f"a reasoner may write {self.REASONER_KINDS}, not {kind!r}: the campaign's "
                "findings are the executor's to record")
        self._log(kind, record)

    def _authority_of(self, tool_id: str) -> int:
        """The authority band a tool's numbers carry.

        Every real tool here is an ML predictor or a physics score, so `AUTHORITY_ML_PREDICTOR`
        is the honest default and `AUTHORITY_PHYSICS` applies to the Rosetta stages. A measured
        value from an assay arrives through `ingest_measurement`, never from a task, and carries
        `AUTHORITY_ASSAY` - which is what lets it supersede. Guessing higher here would let a
        prediction outrank one.
        """
        if not tool_id:
            return AUTHORITY_ML_PREDICTOR
        try:
            toolkit = self.reg.get(tool_id).toolkit
        except KeyError:
            return AUTHORITY_ML_PREDICTOR
        return AUTHORITY_PHYSICS if toolkit == "rosetta" else AUTHORITY_ML_PREDICTOR

    def _artifacts_of(self, node_id: str | None) -> dict[str, Any]:
        """What one design node produced, for a Stage that refines it.

        Empty for an unknown node rather than an error: a Planner naming a node that no longer
        exists gets a graph with unsatisfied roots, which gate 1 is the right place to refuse -
        the composer is not where identity is checked.
        """
        if not node_id:
            return {}
        try:
            node = self.tree.get(node_id)
        except KeyError:
            # `CampaignTree.get` raises for an unknown id, and that contract is right for its
            # other callers - a campaign asking for a node it created and cannot find has a
            # real problem. Here the id came from a Planner, so a stale reference is ordinary
            # and belongs in a rejection rather than a traceback.
            return {}
        return dict(node.artifacts)

    def _orphan_tasks(self) -> list[str]:
        """Non-terminal tasks whose every objective is now DELETED.

        *Every*, not any - which is why `TaskMapping.objectives` is a list. A task serving one
        live objective among three dead ones is still wanted, and with one objective per task
        the question could not be asked at all.

        Reported rather than acted on: cancelling is the Planner's decision, expressed as
        `Stage.cancels`, and the executor's job is to make the fact visible. That keeps the
        decision with the role the architecture gives it while the data access stays with the
        only component that can see both the registry and the applied Spec.
        """
        if not self.spec_state.objectives:
            return []
        return sorted(r.task_id for r in self.tasks.open_tasks()
                      if r.orphaned_by(self.spec_state))

    # -- the Spec ------------------------------------------------------------
    # Both of these are synchronous and `await`-free, like every other mutating block here.
    # The discipline is not enforced by the language: adding an `await` inside one would let an
    # observation be taken half way through a revision, and a torn Spec is close to
    # undiagnosable from provenance afterwards.
    def set_spec(self, spec: Spec) -> int:
        """Install the initial Spec. Returns the applied generation."""
        spec.campaign_id = self.spec.campaign_id
        self.spec_state = spec
        # The objectives THEMSELVES, not their ids. An id says nothing about what the
        # campaign was trying to achieve, so a record of ids could not be replayed, and the
        # experiment's Specifier attribution - "the objectives emitted at campaign start" -
        # would have nothing to read. Both are the whole reason `specs` provenance exists.
        self._log("specs", {"event": "initial", "generation": spec.generation,
                            "aims": [a.model_dump(mode="json") for a in spec.aims.values()],
                            "objectives": [o.model_dump(mode="json")
                                           for o in spec.objectives.values()]})
        return spec.generation

    def apply_revision(self, rev: SpecRevision) -> int:
        """Apply one revision to the Spec. Returns the applied generation."""
        self.spec_state.apply(rev)
        self._log("specs", {"event": "revision",
                            "generation": self.spec_state.generation,
                            "new_aims": [a.model_dump(mode="json") for a in rev.new_aims],
                            "new_objectives": [o.model_dump(mode="json")
                                               for o in rev.new_objectives],
                            "deleted": list(rev.deleted),
                            "status_changes": {k: v.value
                                               for k, v in rev.status_changes.items()},
                            "rationale": rev.rationale})
        return self.spec_state.generation

    def publish_spec(self, payload: Spec | SpecRevision) -> int:
        """One entry point for a Specifier, whichever side of a process boundary it is on.

        Phase 3 makes this a `CampaignSession` and `CampaignControlPlane` operation so it can
        cross a socket; today the manager hands it to the driver directly.
        """
        self.touch()
        if isinstance(payload, Spec):
            return self.set_spec(payload)
        return self.apply_revision(payload)

    # -- observe -------------------------------------------------------------
    def touch(self) -> None:
        """Record that the control plane is still there.

        Called by every operation a `CampaignSession` exposes. No heartbeat operation is added
        for this: the Listener polls `observe()` on every cycle, so liveness is already
        observable, and inventing an operation to carry it would put ADR 0007 in play for
        something the existing traffic answers.
        """
        self._last_contact = time.monotonic()

    def _control_lost_for(self) -> float | None:
        """Seconds since the last contact, if the timeout is enabled and has expired.

        **Only ever armed for a campaign under EXTERNAL control.** A campaign driven
        in-process has no control plane, so there is none to lose: the "caller" is the role
        driver in this same process, and it is silent precisely when it is busy awaiting the
        tasks it just asked for. Armed everywhere, this killed all three in-process arms of
        the first four-arm smoke - A, B and D, each after one cycle, at 267s/182s/185s of
        "silence" against a 120s bound - while arm C, the only arm that actually had a
        caller, ran to its own stop. The spec's own comment had it backwards, and
        `cli/__init__.py` records that the setting did nothing at all until the loader began
        reading it, so its first real outing was the one that lost three arms.

        **And silence while work is in flight is not evidence either.** A cycle of the real
        chain runs ~180s of tasks with no session traffic, so any bound shorter than a cycle
        converts normal progress into a lost plane - for arm C too, whose caller legitimately
        observes once per cycle. The clock is therefore only consulted when nothing is
        running, which is when a vanished caller is the only thing that would explain silence.
        """
        if not self.spec.control_liveness_timeout_s or self._last_contact is None:
            return None
        if not self.under_external_control or self._inflight:
            return None
        silent = time.monotonic() - self._last_contact
        return silent if silent > self.spec.control_liveness_timeout_s else None

    def observe(self, last_rejection: ValidationFailure | None = None,
                since: int | None = None) -> CampaignObservation:
        """A read-only snapshot. `since` is a watermark into absorption order; the
        default reports what the last consumer saw, so an observer on the control plane
        gets parity of evidence with the policy without disturbing its cursor."""
        self.touch()
        live = self.tree.live()
        # `front` is the non-dominated subset of `viable`, so this is the step `pareto_front`
        # takes internally, hoisted out and reported. The campaign's notion of GOOD ENOUGH,
        # separated from its notion of BEST - which satisfaction needs and the front cannot
        # give it, because front membership moves when a better design arrives.
        viable = feasible(live, self.spec.objectives)
        front = pareto_front(live, self.spec.objectives)
        allnodes = list(self.tree)
        stats = PopulationStats(
            size=len(allnodes), live=len(live),
            failed=sum(1 for n in allnodes if n.qc.verdict is QCVerdict.FAIL),
            suspect=sum(1 for n in allnodes if n.qc.verdict is QCVerdict.SUSPECT),
            metric_means={
                o.name: round(sum(v for n in live if (v := n.metric(o.name)) is not None)
                              / max(1, sum(1 for n in live if n.metric(o.name) is not None)), 3)
                for o in self.spec.objectives},
        )
        cursor = self._cursor if since is None else max(0, min(since, len(self._absorbed)))
        return CampaignObservation(
            campaign_id=self.spec.campaign_id, cycle=self.cycle, goal=self.spec.goal,
            objectives=self.spec.objectives, pareto_front=front, feasible=viable,
            population=stats,
            recent=[self.tree.get(nid) for nid in self._absorbed[cursor:]],
            seq=len(self._absorbed),
            # The NARROWED ids, not the registry's. These go straight into model B's prompt
            # (`policy/oracle.py`), so the full list told a real campaign that the mock
            # toolkit was available - the mock-chain-on-a-GPU hazard surviving in the half
            # `toolkit` did not cover. Two lists describing the same thing disagree eventually;
            # this one is derived from the other.
            budget=self.budget,
            toolkit=self._toolkit, stages=list(self.spec.stages), spec=self.spec_state,
            target_front=self.spec.target_front,
            stop_on_satisfaction=self.spec.stop_on_satisfaction,
            max_cycles=self.spec.max_cycles, max_attempts=self.spec.max_attempts,
            replicas=self.spec.replicas,
            orphan_tasks=self._orphan_tasks(),
            last_rejection=last_rejection)

    # -- update --------------------------------------------------------------
    def _absorb(self, results: ExecutionResults, graph, parent: str | None,
                scrutiny: Scrutiny, decision_id: str, turn: int = 0) -> list[DesignNode]:
        """One DesignNode per replica lineage - N replicas are N candidates, not one.

        Stamped with the turn that SUBMITTED the run, not the current one: the campaign
        moves on while work is outstanding, so `self.cycle` no longer describes the
        experiment a result came from.
        """
        made: list[DesignNode] = []
        for lineage, task_ids in sorted(results.lineages(graph).items()):
            node = DesignNode(parent=parent, cycle=turn,
                              produced_by=graph.id, decision=decision_id)
            qc = results.qc_for(task_ids)
            if scrutiny.mark_suspect and qc.verdict is not QCVerdict.FAIL:
                qc.mark_suspect("provisional composition pattern - not yet trusted")
            # A gate whose metric was never produced does not FAIL - it does not exist, so
            # a lineage that skipped stages scored `pass` on bars nothing had judged
            # (backlog 108). Recorded as `NOT_RUN`, which `add` carries without touching the
            # verdict or `integrity_ok`, so the trust ledger counts exactly what it did
            # before; the verdict moves through `mark_suspect`, which is rankable and
            # flagged. `analysis.tiers` already scores this lineage tier 0 - this is the
            # half of the system that disagreed with it.
            metrics = results.metrics_for(task_ids)
            unjudged = self._acceptance_bars_not_run(
                {graph.nodes[t].tool for t in task_ids}, metrics)
            for tool, bars in sorted(unjudged.items()):
                for m in bars:
                    qc.add(GateResult(gate=f"metric_in_range[{m}]",
                                      outcome=GateOutcome.NOT_RUN, role="acceptance",
                                      observed=None, detail=f"{tool} not in this lineage"))
            if unjudged:
                qc.mark_suspect(
                    "declared stages not in this lineage: "
                    + ", ".join(f"{t} ({', '.join(bars)} never judged)"
                                for t, bars in sorted(unjudged.items())))
            node.qc = qc
            # `DesignNode.artifacts` has existed since the first prototype and was
            # never populated, so there was no way to get from a node on the Pareto
            # front to the structure it is a claim about.
            node.artifacts = results.artifacts_for(task_ids)
            # The PRODUCING tool, with its own authority band - not a hardcoded
            # `mock_toolkit`/10 for every metric from every tool, real or mock, which is what
            # this was and which made the whole predicted-versus-measured machinery
            # unreachable from the normal path. Decision 0012 turns on a property knowing
            # where it came from: `outranks` compares authority, so a later assay can
            # supersede an ML prediction only if the prediction says it is one.
            reporters = results.reporters_for(task_ids)
            for k, v in metrics.items():
                tool = reporters.get(k, "")
                node.properties[k] = Property(
                    name=k, value=v,
                    source=PropertySource(name=tool or "unknown",
                                          authority=self._authority_of(tool)))
            # Named rather than tested inline, because the row below has to report the same
            # set. The verdict `qc_for` stamped for these is FAIL with NO gate behind it, and
            # under the 2026-12-07 decision (backlog 163) that is CORRECT and stays: the
            # verdict is a claim about the RECORD - this lineage is incomplete and unrankable -
            # and `status` is what gates it out of `tree.live()`. What was wrong is that the
            # row said neither, so a lineage whose task RAISED was indistinguishable here from
            # one judged and rejected by nothing. It cost two allocations to read.
            failed_tasks = {t: one_line(results.failures[t])
                            for t in task_ids if t in results.failures}
            if failed_tasks:
                node.status = NodeStatus.FAILED
            self.tree.add(node)
            self._absorbed.append(node.id)
            made.append(node)
            self._log("results", {"node": node.id, "cycle": turn,
                                  "run": decision_id, "lineage": lineage,
                                  "qc": qc.verdict.value, "failed_gates": qc.failed(),
                                  # The two fields that say "did the run complete", beside the
                                  # one that says "was it judged". `status` unconditionally, so
                                  # `live` and `failed` are both readable without inferring
                                  # either from the absence of the other.
                                  "status": node.status.value,
                                  **({"failed_tasks": failed_tasks} if failed_tasks else {}),
                                  # `failed()` reports FAIL rows only, and a bar that never
                                  # ran is not one. Written here because this file is the
                                  # evidence channel for how often the declared chain and
                                  # the composed one disagree, which is 114's measurement.
                                  **({"not_run": unjudged} if unjudged else {}),
                                  "metrics": metrics})
        return made

    def _note_progress(self, rec: RunRecord) -> bool:
        """Update the stagnation counter. Returns True if the campaign has stalled.

        Counts consecutive INFORMED attempts that failed to improve the front - a run
        submitted after the previously counted result had already been absorbed.

        Counting every absorbed run instead is wrong the moment more than one experiment
        is in flight: a four-wide ensemble is launched before any of it reports, so no
        member could have acted on the others' results. Blaming four runs for failing to
        improve on evidence none of them ever saw stopped healthy campaigns within about
        a second of fanning out. It is the same mistake the interlock already refuses to
        make when it rules that concurrent instances of a pattern are one draw sampled
        twice rather than two pieces of evidence.

        At `concurrency: 1` every run is submitted after the previous one was absorbed,
        so every run counts and the behaviour is exactly what it always was.

        **A run that could not have moved the front is not evidence either** (backlog G1).
        The flaw there is the same KIND as the fan-out one and was found the same way: the
        counter was asking "did the front change" when the question it needs answered is "did
        something that could have changed the front fail to". An explore chain emits none of
        the constrained objectives, so `pareto.feasible` rejects its nodes for a missing value,
        the front stays empty, and at concurrency 1 every landing increments - ending a
        campaign whose science is going fine, modelled at t~135 min of a 4 h allocation,
        before the first exploit run lands. Raising `stagnation_limit` would hide that rather
        than fix it; excluding the runs that never had a chance fixes it. Additive by
        construction: a run that can produce every constrained objective counts exactly as
        it did.
        """
        # The exemption's own counter. Tracked separately because the two say different
        # things: `_stagnant` means "work that could have progressed did not", and this means
        # "nothing that could progress has been attempted". They need different stop reasons,
        # or a reader cannot tell a search that stalled from a chain that was never able to
        # score.
        if rec.could_reach_the_front:
            self._unproductive = 0
        else:
            self._unproductive += 1

        ids = {n.id for n in pareto_front(self.tree.live(), self.spec.objectives)}
        if ids != self._last_front_ids:
            self._last_front_ids, self._stagnant = ids, 0
        elif not rec.could_reach_the_front:
            pass    # never had a chance; says nothing about whether progress has stalled
        elif rec.informed_by >= self._counted_through:
            self._stagnant += 1
            self._counted_through = len(self._absorbed)
        # else: already in flight when that result landed - same wave, not new evidence.
        return self._stagnant >= self.spec.stagnation_limit

    # -- admit ---------------------------------------------------------------
    async def _admit_once(self, intent: ExperimentIntent, run_label: str
                          ) -> tuple[RunRecord | None, ValidationFailure | None]:
        """Compose, check and reserve, for ONE attempt. Dispatches nothing.

        The bounded retry used to live here, wrapped around a call back into the policy.
        It belongs to the caller now: a reasoner retries by calling `submit` again, and
        can equally well decide to submit something else instead - which `on_rejected`
        could never express, since it had to return a decision about the same attempt.
        """
        intent = self._apply_campaign_defaults(intent)
        try:
            graph = self.composer.compose(intent, run_label)
        except KeyError as unknown:
            # The composer resolves tool ids before gate 1 ever sees the graph, so an
            # id that does not exist raised out of admission instead of being refused.
            # A caller that mistypes a tool deserves the same answer as one that wires
            # it up wrongly: a rejection naming the gate and the reason.
            return None, ValidationFailure(
                gate="type",
                reason=f"unknown tool {unknown.args[0] if unknown.args else unknown}",
                detail={"stages": list(intent.stages),
                        "available": self.reg.ids()})
        return await self._admit_graph(graph, run_label, intent=intent)

    async def _admit_graph(self, graph, run_label: str, *, intent=None, stage=None,
                           reviewed: bool = False
                           ) -> tuple[RunRecord | None, ValidationFailure | None]:
        """The interlock, the cap and the reservation - shared by both admission paths.

        `reviewed=True` means a `StageReviewer` has already run gate 1-5 and the dry-run, so
        they are not repeated: the dry-run instantiates every task agent in the graph, and
        running it twice per admission would double the cost of the most expensive check for
        no new information.
        """
        sig = graph.pattern_signature()
        self.trust.record_for(sig, [n.tool for n in graph.nodes.values()])
        scrutiny = Scrutiny.for_pattern(self.trust, sig)

        failure = None if reviewed else self.validator.validate(graph)
        if failure is None and not scrutiny.trusted and sig in self._untrusted_inflight:
            failure = ValidationFailure(
                gate="interlock", transient=True,
                reason="an untrusted pattern may have only one instance in flight; "
                       "promotion counts consecutive clean runs, and concurrent "
                       "instances are one draw sampled twice")
        if failure is None and scrutiny.cost_cap_fraction is not None:
            est = self.validator.estimate(graph)
            for dim, c in est.items():
                cap = self.budget.available(dim) * scrutiny.cost_cap_fraction
                if self.budget.limits.get(dim) and c > cap:
                    failure = ValidationFailure(
                        gate="interlock", transient=True,
                        reason=f"provisional pattern capped at "
                               f"{scrutiny.cost_cap_fraction:.0%} of available "
                               f"{dim} ({c:.3f} > {cap:.3f})")
                    break
        if failure is None and scrutiny.force_dry_run and not reviewed:
            failure = await self.validator.dry_run(graph)
        if failure is None:
            # Reserve LAST. dry_run awaits, so the budget gate 5 saw may already have
            # been claimed by another submission; reserve re-checks and is the
            # authoritative admission decision.
            est = self.validator.estimate(graph)
            if blown := self.budget.reserve(est, run_label):
                failure = ValidationFailure(
                    gate="budget", transient=True,
                    reason=f"estimate exceeds AVAILABLE budget in {blown} "
                           f"(work already in flight holds the difference)",
                    detail={"estimate": est,
                            "available": {d: self.budget.available(d) for d in blown}})

        orphaned = self._objectives_without_a_producer(graph) if failure is None else []
        if orphaned:
            log.warning(
                "graph %s is admitted but cannot produce %s - no tool in %s reports "
                "%s. Objectives with a min/max bound count a missing value as a "
                "constraint violation, so every node from this graph is excluded from "
                "the front. The run will cost its full estimate and return nothing "
                "rankable.",
                graph.id, ", ".join(orphaned),
                " -> ".join(n.tool for n in graph.nodes.values()),
                "them" if len(orphaned) > 1 else "it")

        self._log("graphs", {
            "cycle": self.cycle, "graph": graph.id, "run": run_label,
            "signature": sig, "trusted": scrutiny.trusted, "scrutiny": scrutiny.model_dump(),
            "nodes": {k: v.tool for k, v in graph.nodes.items()},
            "estimate": self.validator.estimate(graph),
            "unproducible_objectives": orphaned,
            "rejected": failure.model_dump() if failure else None})

        if failure is not None:
            return None, failure
        if not scrutiny.trusted:
            self._untrusted_inflight.add(sig)
        return RunRecord(run_id=run_label, graph=graph, signature=sig,
                         scrutiny=scrutiny, intent=intent, stage=stage, turn=self.cycle,
                         informed_by=len(self._absorbed),
                         # Answered here, where the graph is in hand. The stagnation counter
                         # is updated much later, by which time it is not.
                         could_reach_the_front=self._could_reach_the_front(graph)), None

    def _producible_metrics(self, graph) -> set[str]:
        """Every metric some tool in this graph declares, or gates on.

        Gate metrics are unioned in because a gated name is by definition reported, which
        keeps a tool honest if its `metrics:` declaration drifts.
        """
        produced: set[str] = set()
        for node in graph.nodes.values():
            spec = self.reg.get(node.tool)
            produced.update(spec.metrics)
            for gate in spec.qc_gates:
                if metric := (gate.params or {}).get("metric"):
                    produced.add(metric)
        return produced

    def _could_reach_the_front(self, graph) -> bool:
        """Whether a node from this graph could be FEASIBLE at all.

        `pareto.feasible` admits a node only if every *constrained* objective - one with a
        min or a max - has a value satisfying it, and `satisfied_by(None)` is False. So a
        graph that cannot produce one of those names cannot produce a front-eligible node,
        whatever the science does.

        That is backlog G1's mechanism, and this is the one question whose answer makes the
        stagnation counter honest: a run that COULD NOT have moved the front is not evidence
        that progress has stalled. Unconstrained objectives are deliberately excluded - they
        rank but never prune, so missing one costs a node nothing.
        """
        constrained = {o.name for o in self.spec.objectives
                       if o.min is not None or o.max is not None}
        return not constrained or constrained <= self._producible_metrics(graph)

    def _objectives_without_a_producer(self, graph) -> list[str]:
        """Campaign objectives no tool in this graph reports a metric for.

        Job 22675512: a budget correction truncated `boltz_predict` off the chain, and
        with it the only producer of `complex_plddt` and `ligand_iptm` - two of that
        campaign's four objectives. Nothing noticed. The composer and the validator never
        receive `spec.objectives` at all, so the graph was type-correct, affordable,
        admitted, and incapable of informing half of what it was for.

        Reads `ToolSpec.metrics`, which every tool now declares. The first version of this
        inferred the set from `metric_in_range` gate params instead, and warned falsely on
        the mock campaign - its tools emit ddg/iptm/sc_rmsd and gate on none of them, so a
        graph that demonstrably produced a four-node front was reported as unable to produce
        anything. Gate metrics are still unioned in, because a gated name is by definition
        reported, and that keeps a tool honest if its declaration drifts.
        """
        wanted = {o.name for o in self.spec.objectives}
        if not wanted:
            return []
        return sorted(wanted - self._producible_metrics(graph))

    def _acceptance_bars_not_run(self, ran: set[str],
                                 measured: dict[str, float]) -> dict[str, list[str]]:
        """Bars the DECLARED chain carries that this lineage never faced. Backlog 108.

        The third question in this group, and the one nothing asked: `_could_reach_the_front`
        and `_objectives_without_a_producer` both read objectives, which prune and rank. An
        acceptance GATE is neither - it is a bar a tool holds its own output to, declared in
        that tool's spec and evaluated only by that tool's agent. A stage that never ran
        therefore judges nothing, and its bars are not failed but absent.

        The baseline is `self.spec.stages`, the campaign's declared chain, which is the same
        baseline `_declared_stages_not_planned` compares a Stage against. No declared chain,
        no claim: a campaign that declared none asked for no particular sequence, and
        inferring one from whatever ran is how a diagnostic starts inventing its own
        evidence. That the declared chain is the only baseline either check has, while three
        objects carry a chain and the one a Specifier revises carries none, is backlog 114 -
        deferred, and this method is its evidence rather than its answer.
        """
        if not (absent := [t for t in self.spec.stages if t not in ran]):
            return {}
        return acceptance_bars_not_run([self.reg.get(t) for t in absent], measured)

    def _apply_campaign_defaults(self, intent: ExperimentIntent) -> ExperimentIntent:
        """Fill in what the campaign declares and the policy did not ask about.

        The ligand and the contig are campaign configuration, not search strategy: a
        policy chooses how to explore, not what molecule the campaign is about. Merging
        here rather than in each policy means an external directive and a `conduct`
        reasoner get them for free, and no policy has to learn a tool's parameter names.

        The policy always wins on any key it did set - this supplies defaults, it does
        not override decisions.
        """
        if not (self.spec.stages or self.spec.params or self.spec.replicas):
            return intent
        merged = dict(intent.params)
        for tool_id, defaults in self.spec.params.items():
            merged[tool_id] = {**defaults, **merged.get(tool_id, {})}
        # `replicas` is a CAP, not a default. Breadth costs GPU-hours, so how wide a
        # campaign may go is the campaign's call; how wide to go within that is the
        # policy's. A policy that shrinks its request after a rejection still shrinks.
        replicas = intent.replicas
        if self.spec.replicas:
            replicas = min(replicas, self.spec.replicas)
        return intent.model_copy(update={
            "stages": intent.stages or list(self.spec.stages),
            "params": merged,
            "replicas": max(1, replicas),
        })

    def _apply_campaign_params(self, stage: Stage) -> None:
        """Merge the campaign's declared parameters into a Stage, and apply the replica cap.

        The Stage equivalent of `_apply_campaign_defaults`, and it was missing - which is a
        silent loss rather than a cosmetic one. `params` is where a campaign puts target
        identity: `boltz_predict.ligand_smiles`, `rfd3_design.input_spec_path`, the contig.
        A roles-driven Delta campaign therefore ran `boltz_predict` with no ligand, which does
        not fail - it models no ligand and the front optimises the wrong objective, which is
        backlog A2 arriving by a new route. `mock-stabilize.yaml` declares no `params` at all,
        which is why no test saw it.

        Merged here rather than in the Planner for the recorded reason: the ligand and the
        contig are campaign configuration, not search strategy, and a reasoner that had to
        learn a tool's parameter names to run a campaign correctly would be one more place for
        a real campaign to execute something it did not declare.

        The Planner wins on any key it set - this supplies defaults. `replicas` is the other
        way round, because it is a CAP: how wide a campaign may go is the campaign's call, and
        a Stage asking wider is trimmed to it. Trimming drops whole lineages, never the tail of
        a chain: a lineage is a complete chain, so removing one cannot change what the Stage
        can measure, while truncating the tail is what took the only producer of two of four
        objectives off job 22675512. It is recorded in `stages` provenance, because a Stage
        that ran narrower than it was planned should say so.
        """
        for task in stage.tasks:
            if defaults := self.spec.params.get(task.tool):
                task.params = {**defaults, **task.params}
        cap = self.spec.replicas
        if cap and stage.lineages > cap:
            dropped = sorted({t.lineage for t in stage.runs if t.lineage >= cap})
            stage.tasks = [t for t in stage.tasks if t.lineage < cap]
            self._log("stages", {"event": "capped", "stage": stage.id,
                                 "replicas_cap": cap, "dropped_lineages": dropped})

    # -- the session surface -------------------------------------------------
    async def submit_stage(self, stage: Stage) -> str:
        """Admit and dispatch one Stage. Synchronous admission, as `submit` is.

        Synchronous because `dry_run` instantiates task agents, so admission has to happen
        where the toolkit is installed - which is also why it stays synchronous over a socket
        in phase 7, and why the Reviewer and Deployer are execution-side rather than part of
        the control process.

        Cancellation is processed BEFORE composition: a Stage that only cancels orphaned work
        is a legitimate Stage with nothing to run, and composing an empty graph to reject it
        would turn housekeeping into a rejection.
        """
        self.touch()
        if self._halt.is_set():
            raise CampaignStopped(self._stop_reason or "campaign has ended")
        # Before `_await_resume`, because an engine that does not exist yet is a different
        # thing from one that is paused, and the caller should wait for it rather than be
        # refused. `start` runs concurrently on this loop and sets the event, so this is a
        # handoff and not a deadlock.
        await self._started.wait()
        await self._await_resume()
        self._apply_cancels(stage)
        self._apply_campaign_params(stage)
        if not stage.runs:
            stage.status = StageStatus.SETTLED
            self._log("stages", {"event": "cancels_only", "stage": stage.id,
                                 "cancels": list(stage.cancels)})
            raise SubmissionRejected(ValidationFailure(
                gate="coverage", transient=True,
                reason="stage has no runnable task (cancels only)",
                detail={"cancels": list(stage.cancels)}))
        if self.spec.max_runs and self.run_seq >= self.spec.max_runs:
            self.request_stop(f"max_runs={self.spec.max_runs} reached")
            raise CampaignStopped(self._stop_reason)

        self.run_seq += 1
        run_label = f"r{self.run_seq:04d}"
        rec, failure = await self._admit_stage(stage, run_label)
        if failure is not None:
            stage.status = StageStatus.REJECTED
            self.last_rejection = failure
            self._rejections += 1
            if self._rejections >= self.spec.max_admission_failures:
                self.request_stop(
                    f"{self._rejections} submissions rejected at admission")
            raise SubmissionRejected(failure)

        stage.status = StageStatus.DEPLOYED
        stage.graph_id = rec.graph.id
        self._dispatch(rec, run_label)
        self._record_stage_tasks(stage, rec, run_label)
        return run_label

    async def _admit_stage(self, stage: Stage, run_label: str
                           ) -> tuple[RunRecord | None, ValidationFailure | None]:
        """Compose the Stage, review it, then admit the graph."""
        try:
            # A refinement Stage starts from the design it names. Resolved here because the
            # composer has no tree, and the tree is the only thing that knows what a node
            # produced.
            graph = self.composer.compose_stage(
                stage, run_label, parent_artifacts=self._artifacts_of(stage.parent_node))
        except KeyError as unknown:
            return None, ValidationFailure(
                gate="type",
                reason=f"unknown tool {unknown.args[0] if unknown.args else unknown}",
                detail={"tools": stage.tools, "available": self._toolkit.ids})
        # Backlog A8, finally a refusal rather than a `log.warning`. On job 22675512 a budget
        # correction truncated `boltz_predict` off the chain, taking the only producer of two
        # of four objectives with it; nothing refused it, the run was unwinnable from the
        # moment it was admitted, and the admitted graph recorded `rejected: null`. A warning
        # in a log nobody reads during an allocation is not a gate.
        #
        # Gated on the Stage path only. The legacy `submit` keeps the warning so that path's
        # behaviour is unchanged - including the truncated-chain characterization test, which
        # runs a sub-chain on purpose - and phase 11 deletes it along with the path.
        if orphaned := self._objectives_without_a_producer(graph):
            failure = ValidationFailure(
                gate="coverage",
                reason=(f"no tool in this stage reports {', '.join(orphaned)}, so no node it "
                        f"produces can be ranked on {'them' if len(orphaned) > 1 else 'it'}"),
                detail={"unproducible_objectives": orphaned,
                        "tools": sorted({n.tool for n in graph.nodes.values()})})
            self._log("stages", {"event": "rejected", "stage": stage.id,
                                 "attempt": stage.attempt, "graph": graph.id,
                                 "rejected": failure.model_dump()})
            return None, failure
        # ITEM 42. Recorded and said out loud, NOT refused -- and the refusal was written
        # first, then measured, then withdrawn. See `_declared_stages_not_planned`.
        if dropped := self._declared_stages_not_planned(stage):
            # DISTINCT tools, which is not what the first version counted: `stage.tools` has
            # one entry per TASK, so two lineages over three tools reported "plans 6 of the 4
            # stages" -- a message that reads as a different defect than the one it describes.
            planned = sorted(set(stage.tools))
            self._log("stages", {
                "event": "stages_not_planned", "stage": stage.id, "attempt": stage.attempt,
                "graph": graph.id,
                "detail": {"declared": list(self.spec.stages), "planned": planned,
                           "not_planned": dropped}})
            log.warning(
                "stage %s plans %d of the %d stages campaign %s declares; NOT PLANNED: %s. "
                "A planner selecting by output type is expected to choose a sub-chain -- but "
                "a mistyped stage id looks identical, so check that every one of these "
                "produces no metric any objective names",
                stage.id, len(planned), len(self.spec.stages), self.spec.campaign_id,
                dropped)
        # Coverage is checked against the APPLIED Spec, never the Stage's claim about what is
        # open: not trusting that claim is the Reviewer's purpose.
        failure = await self.reviewer.review(stage, graph, self.spec_state)
        if failure is not None:
            self._log("stages", {"event": "rejected", "stage": stage.id,
                                 "attempt": stage.attempt, "graph": graph.id,
                                 "rejected": failure.model_dump()})
            return None, failure
        return await self._admit_graph(graph, run_label, stage=stage, reviewed=True)

    def _declared_stages_not_planned(self, stage: Stage) -> list[str]:
        """Stages this campaign declared that this Stage does not plan. Item 42.

        **Measured where it happens, because the first guess was wrong.** With two objectives
        removed from a nine-stage campaign, the PLANNER emitted a Stage naming 2 of the 9
        declared tools and the composer built exactly those 2 -- so the composer is faithful,
        and `spec.stages` is the only surviving record of what the campaign asked for. Hence
        the comparison is against the Stage's own tool list.

        **This warns and records; it does not refuse, and the refusal was written first.**
        Under the explicit policy it looked safe: `ThresholdPlanner` prunes strictly by which
        objectives are open, so a declared stage no objective reaches reads like a campaign
        file contradicting itself. Running the suite with that refusal in place broke five
        tests in `tests/test_planner.py`, and one of them is named
        `test_the_chain_is_the_subset_the_objectives_need` -- *"Selection by output type, not
        by position in a declared list. `mock_score` is the only producer of `ddg`/
        `clashscore`; with neither declared, nothing in the chain needs it and planning it
        would be work nobody asked for."* The stage list is a **vocabulary**, not a manifest,
        and that was decided here before this check existed. A refusal would have been this
        package changing its own documented behaviour to fix a diagnostic gap.

        So what is wrong is only the silence, which is what item 42 said: *"An objective-driven
        planner choosing a sub-chain is correct behaviour. Being unable to tell that from a
        typo in `stages:` is not."* A nine-stage campaign could submit two tasks, report
        `2/2 tasks ok`, `qc=pass` and `every spec objective satisfied`, and mention the other
        seven nowhere. Now it says so, and `stages.jsonl` carries it -- which a log line
        during an allocation does not.
        """
        if not self.spec.stages:
            return []
        planned = set(stage.tools)
        return [s for s in self.spec.stages if s not in planned]

    def _apply_cancels(self, stage: Stage) -> None:
        """Cancel the pending tasks this Stage names, and record what could not be reclaimed.

        Only PENDING work can be reclaimed. Once a callable has started, the concurrent
        backend's `Future.cancel()` returns False and asyncflow discards that answer, so a
        RUNNING task asked to stop is recorded ORPHANED rather than pretended CANCELLED -
        reclaiming a GPU from one is backlog C4 and unsolved.
        """
        if not stage.cancels:
            return
        known = self.tasks.snapshot()
        for task_id in stage.cancels:
            rec = known.get(task_id)
            if rec is None:
                continue
            if rec.state.is_cancellable:
                self.tasks.record_state(task_id, TaskState.CANCELLED)
            elif not rec.state.is_terminal:
                self.tasks.record_state(task_id, TaskState.ORPHANED)
                if rec.run_id:
                    self.cancel(rec.run_id)      # advisory, and recorded as such

    def _record_stage_tasks(self, stage: Stage, rec: RunRecord, run_label: str) -> None:
        """Write one durable TaskRecord per deployed task, keyed campaign-globally."""
        for mapping in stage.runs:
            if mapping.task_id not in rec.graph.nodes:
                continue    # a P6 tool, inlined by the composer rather than scheduled
            self.tasks.record_task(TaskRecord(
                task_id=f"{self.spec.campaign_id}/{stage.id}/{mapping.task_id}",
                campaign_id=self.spec.campaign_id, stage_id=stage.id, run_id=run_label,
                graph_node_id=mapping.task_id, tool=mapping.tool,
                objectives=list(mapping.objectives), state=TaskState.DEPLOYED,
                directive=TaskDirective.RUN,
                deployed_at=datetime.now(UTC),
                commitment=dict(stage.commitment)))
        # `mappings` carries each task's PARAMETERS, lineage, wiring and seed beside the
        # tool id. Without it the parameter vector a Planner chose is recorded nowhere -
        # `graphs` holds `{node: tool}` and nothing else - so the experiment could not
        # attribute anything to the Planner, and a replay would re-run the same chain with
        # different numbers and call it the same experiment. `tasks` and `objectives` stay as
        # they were, because they are the cheap read and something may already depend on them.
        self._log("stages", {"event": "deployed", "stage": stage.id, "run": run_label,
                             "graph": rec.graph.id, "spec_generation": stage.spec_generation,
                             "attempt": stage.attempt,
                             "parent_node": stage.parent_node,
                             "rationale": stage.rationale,
                             "tasks": {m.task_id: m.tool for m in stage.runs},
                             "objectives": {m.task_id: list(m.objectives)
                                            for m in stage.runs},
                             "mappings": [m.model_dump(mode="json") for m in stage.runs],
                             "deferrals": [d.model_dump() for d in stage.deferrals],
                             "cancels": list(stage.cancels)})

    def _dispatch(self, rec: RunRecord, run_label: str) -> None:
        """The shared tail of both submit paths: book the run and hand it to the backend."""
        self._rejections = 0
        self.cycle += 1
        self.dispatched += 1
        self._runs[run_label] = rec
        self._inflight[run_label] = rec
        self._waiters[run_label] = asyncio.get_running_loop().create_future()
        rec.state = RunState.RUNNING
        self.jobs.record(job_id=run_label, status="submitted", graph=rec.graph.id,
                         signature=rec.signature, cycle=self.cycle,
                         estimate=self.validator.estimate(rec.graph))
        # ATOMIC with the bookkeeping above. `handle` defaults to None and `pump` builds
        # its wait set as `rec.handle.gather` over every record in `_inflight`, so a record
        # booked here and never given a handle is a latent crash in the pump - which is
        # exactly what job 24728691 hit. Rolled back rather than guarded at the pump,
        # because a pump that skipped handle-less records would wait forever on work that
        # was never submitted: a silent hang in place of a loud failure.
        try:
            rec.handle = self.dispatcher.submit(rec.graph, run_id=run_label)
        except BaseException:
            self._inflight.pop(run_label, None)
            self._runs.pop(run_label, None)
            waiter = self._waiters.pop(run_label, None)
            if waiter is not None and not waiter.done():
                waiter.cancel()
            self.jobs.record(job_id=run_label, status="failed",
                             error="submission to the execution backend failed")
            raise
        log.info("submitted %s: %s (trusted=%s, estimate=%s)", run_label,
                 {tid: n.tool for tid, n in rec.graph.nodes.items()},
                 rec.scrutiny.trusted, self.validator.estimate(rec.graph))
        self._activity.set()

    async def submit(self, intent: ExperimentIntent) -> str:
        """Admit and dispatch one experiment, without waiting for it."""
        self.touch()
        if self._halt.is_set():
            raise CampaignStopped(self._stop_reason or "campaign has ended")
        # For the reason `submit_stage` gives, and backlog 89 found on hardware: an engine
        # that does not exist yet is a different thing from one that is paused. 89 added
        # `_started` for exactly this and wired it into the Stage path only, so the intent
        # path kept meeting `dispatcher is None` at `_dispatch` - which is three of the nine
        # laptop failures on backlog 113, and 89's reading that the concurrent backend starts
        # too fast to reach the window is simply not true on a loaded machine.
        await self._started.wait()
        await self._await_resume()
        if self.spec.max_runs and self.run_seq >= self.spec.max_runs:
            self.request_stop(f"max_runs={self.spec.max_runs} reached")
            raise CampaignStopped(self._stop_reason)

        self.run_seq += 1
        run_label = f"r{self.run_seq:04d}"
        rec, failure = await self._admit_once(intent, run_label)
        if failure is not None:
            self.last_rejection = failure
            self._rejections += 1
            # The executor caps this independently of any driver. A `conduct` reasoner
            # is under no obligation to honour `max_attempts`, and an unbounded
            # submit/reject loop would spin the campaign forever at no cost to itself.
            if self._rejections >= self.spec.max_admission_failures:
                self.request_stop(
                    f"{self._rejections} submissions rejected at admission")
            raise SubmissionRejected(failure)

        self._dispatch(rec, run_label)
        return run_label

    def status(self, run_id: str) -> RunStatus:
        rec = self._runs[run_id]
        return RunStatus(run_id=run_id, state=rec.state, graph_id=rec.graph.id,
                         signature=rec.signature, trusted=rec.scrutiny.trusted,
                         turn=rec.turn, estimate=self.validator.estimate(rec.graph))

    def inflight(self) -> list[RunStatus]:
        return [self.status(rid) for rid in list(self._inflight)]

    async def result(self, run_id: str) -> RunOutcome:
        """Wait for one run. Raises `CampaignStopped` if the campaign ends first.

        Races the run against the campaign ending. Awaiting the run's future alone would
        hang whenever termination is decided while a reasoner is waiting - which is the
        deadlock this two-coroutine split makes possible, and it is silent.
        """
        self.touch()
        if (done := self._outcomes.get(run_id)) is not None:
            return done
        fut = self._waiters.get(run_id)
        if fut is None:
            raise KeyError(f"unknown run {run_id}")
        halt = asyncio.ensure_future(self._halt.wait())
        try:
            finished, _ = await asyncio.wait({fut, halt},
                                             return_when=asyncio.FIRST_COMPLETED)
            if fut in finished:
                return fut.result()
            raise CampaignStopped(self.stop_reason)
        finally:
            halt.cancel()

    async def next_completed(self) -> RunOutcome:
        """The next run to FINISH, which is not the next one submitted."""
        return await self._completed.get()

    def cancel(self, run_id: str) -> None:
        rec = self._inflight.get(run_id)
        if rec is not None and rec.handle is not None:
            rec.cancel_requested = True
            self.dispatcher.cancel(rec.handle)

    def backtrack(self, node_id: str, rationale: str = "") -> str:
        branch = self.tree.branch_from(node_id)
        branch.cycle = self.cycle
        self.tree.add(branch)
        self._log("decisions", {"cycle": self.cycle, "kind": "backtrack",
                                "from": node_id, "new": branch.id,
                                "rationale": rationale})
        return branch.id

    async def infer(self, node: str, prompt: str) -> str:
        """One reasoner call, as a `prompt_task` on this engine's `ai` route.

        So a locally hosted reasoner's calls are engine tasks like any other - traced under the
        campaign's telemetry, labelled `<campaign>:reason:<node>`, on GPUs the engine placed -
        rather than requests to a server nobody scheduled. Refused when the campaign has no
        `ai` route: a hosted model is reached over its own API, not through here.
        """
        from ..exec.backend import AI
        if self.flow is None:
            raise RuntimeError("infer: the campaign's engine has not started")
        if not prompt:
            raise ValueError("infer: an empty prompt")
        async def reason() -> str:
            return prompt

        # asyncflow names a task from `__name__` when it is decorated, so set it first.
        reason.__name__ = "reason_" + "".join(c if c.isalnum() else "_" for c in node)
        try:
            task = self.flow.prompt_task(backend=AI)(reason)
        except ValueError as exc:
            raise RuntimeError(
                "infer: this campaign has no local model - its reasoner profile is not a "
                "`rhapsody_vllm` one") from exc
        return await task(workflow_id=f"{self.spec.campaign_id}:reason:{node}")

    def request_human(self, question: str, context: dict[str, Any] | None = None) -> None:
        self.pending_human = RequestHuman(question=question, context=context or {})
        self._log("transitions", {"event": "request_human", "question": question})
        self.request_stop(f"awaiting human: {question}")

    def pause(self) -> None:
        self._paused.clear()

    def resume(self) -> None:
        self._paused.set()
        self._activity.set()

    @property
    def paused(self) -> bool:
        return not self._paused.is_set()

    async def _await_resume(self) -> None:
        """Block while paused - but never past the end of the campaign."""
        self.touch()
        if self._paused.is_set():
            return
        resumed = asyncio.ensure_future(self._paused.wait())
        halt = asyncio.ensure_future(self._halt.wait())
        try:
            await asyncio.wait({resumed, halt}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            resumed.cancel()
            halt.cancel()
        if self._halt.is_set():
            raise CampaignStopped(self.stop_reason)

    def request_stop(self, reason: str) -> None:
        """Record the first reason the campaign ended. Later ones are consequences."""
        if not self._halt.is_set():
            log.info("stop requested: %s", reason)
        if self._stop_reason is None:
            self._stop_reason = reason
        self._halt.set()
        self._activity.set()

    @property
    def stop_reason(self) -> str:
        return self._stop_reason or "completed"

    @property
    def stopped(self) -> bool:
        return self._halt.is_set()

    # -- reap ----------------------------------------------------------------
    def _settle(self, run_id: str, rec: RunRecord,
                results: ExecutionResults) -> list[DesignNode]:
        self.budget.settle(run_id, results.cost)
        # Beside the settlement, never instead of it. `settle` works in DECLARED cost because
        # that is what was reserved and what gate 5 refuses against; this is the same work as
        # the tools measured it, accumulated so something outside the campaign can be told
        # what it actually cost rather than what it was charged (backlog G20).
        self.budget.charge_measured(results.cost_measured)
        self._untrusted_inflight.discard(rec.signature)
        self.jobs.record(job_id=run_id,
                         status=(RunState.FAILED if results.failures
                                 else RunState.DONE).value,
                         cost=results.cost, failures=results.failures)
        self._log("executions", {"cycle": rec.turn, "graph": rec.graph.id,
                                 "run": run_id, "cost": results.cost,
                                 "cost_measured": results.cost_measured,
                                 "failures": results.failures})
        log.info("reaped %s: %d/%d tasks ok, cost=%s%s", run_id,
                 len(results.per_task), len(rec.graph.nodes), results.cost,
                 f", failures={results.failures}" if results.failures else "")
        return self._absorb(results, rec.graph, rec.parent_node,
                            rec.scrutiny, run_id, turn=rec.turn)

    def _abandon(self, run_id: str, rec: RunRecord, err: BaseException) -> None:
        log.warning("abandoned %s: %r", run_id, err)
        self.budget.release(run_id)          # never ran; never charge for it
        self._untrusted_inflight.discard(rec.signature)
        self.jobs.record(job_id=run_id,
                         status=(RunState.CANCELLED if rec.cancel_requested
                                 else RunState.FAILED).value,
                         error=str(err))

    def _record_evidence(self, rec: RunRecord, results: ExecutionResults) -> bool:
        """Feed one run's integrity to the interlock. Returns True if it was a failure.

        Kept separate from reaping because a drained run is still evidence: it ran, it
        was paid for, and the pattern either held up or did not. Dropping that at
        teardown would quietly starve the promotion counter.
        """
        sig = rec.signature
        if results.ok and all(r.qc.integrity_ok for r in results.per_task.values()):
            if self.trust.on_clean_run(sig):
                self._log("transitions", {"event": "pattern_promoted",
                                          "signature": sig})
            return False
        if self.trust.on_failure(sig):
            self._log("transitions", {"event": "pattern_demoted", "signature": sig})
        return True

    async def _reap(self, run_id: str) -> None:
        """Fold one finished run into campaign state and wake whoever is waiting."""
        rec = self._inflight.pop(run_id, None)
        if rec is None:
            return
        try:
            results = await self.dispatcher.collect(rec.handle)
        except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001 - see below
            # Any failure to collect still has to release the reservation and resolve
            # the waiter; letting it escape would strand both.
            self._abandon(run_id, rec, e)
            rec.state = RunState.FAILED
            failed_outcome = RunOutcome(run_id=run_id, graph_id=rec.graph.id,
                                        state=RunState.FAILED, signature=rec.signature,
                                        failures={"run": str(e)})
            self._settle_stage_tasks(rec, failed_outcome)
            self._resolve(run_id, failed_outcome)
            return

        nodes = self._settle(run_id, rec, results)
        rec.state = (RunState.CANCELLED if rec.cancel_requested and results.failures
                     else RunState.FAILED if results.failures else RunState.DONE)
        outcome = results.to_outcome(run_id, rec.graph, state=rec.state,
                                     nodes=[n.id for n in nodes],
                                     signature=rec.signature)
        self._settle_stage_tasks(rec, outcome)
        self._log_task_telemetry(rec, outcome)
        # NOTE: `policy.interpret` is deliberately NOT called here. It used to be, which
        # made this the only place the executor reached into the reasoner - and it worked
        # only while the two shared a process. A reasoner driving the campaign through a
        # remote session leaves a placeholder policy behind here, so the hook fired
        # against the wrong object, or not at all. Collecting an outcome is the reasoner's
        # half of the seam; `SequentialPolicyDriver._collect` owns the call, and a
        # `conduct` policy that collects for itself calls it for itself.

        if self._record_evidence(rec, results):
            self._failed_runs += 1
            if self._failed_runs >= self.spec.max_failed_cycles:
                self._resolve(run_id, outcome)
                raise CampaignAborted(
                    f"{self._failed_runs} consecutive failed runs "
                    f"(max_failed_cycles={self.spec.max_failed_cycles}); "
                    f"{why_run_failed(rec.graph, results)}")
        else:
            self._failed_runs = 0

        self._resolve(run_id, outcome)

        stalled = self._note_progress(rec)
        # The dependent variable, written where it is computed. `analysis/compare_arms` has
        # read `stagnation_trace` off `transitions` rows carrying an int `stagnant` since it
        # was written, and nothing ever wrote one - so the trace was empty in all four arms of
        # the 2026-11-28 smoke, in a spec whose own comment says `_stagnant` is "recorded per
        # cycle as a DEPENDENT VARIABLE". A reader exists; this is its writer. One row per
        # reaped run, after the counters have been updated by this run rather than before.
        self._log("transitions", {
            "event": "progress", "cycle": rec.turn, "run": run_id,
            "stagnant": self._stagnant, "unproductive": self._unproductive,
            "front": len(self._last_front_ids),
            "could_reach_the_front": rec.could_reach_the_front})
        if stalled:
            self.request_stop(
                f"stagnation: front unchanged over {self._stagnant} informed attempts")
        elif (self.spec.max_unproductive_runs
                and self._unproductive >= self.spec.max_unproductive_runs):
            # A distinct reason, deliberately. "Stagnation" would say the search stalled;
            # this says nothing capable of scoring was ever attempted, which is a different
            # defect with a different fix - almost always a chain that cannot produce a
            # constrained objective. Exempting these runs from the stagnation counter (G1) is
            # correct, but an exemption with no bound is fail-open, and on an allocation that
            # is measured in GPU-hours.
            self.request_stop(
                f"{self._unproductive} consecutive runs could not produce a constrained "
                f"objective, so none could reach the front")
        elif blown := self.budget.exhausted():
            self.request_stop(f"budget exhausted: {blown}")

    def _log_task_telemetry(self, rec: RunRecord, outcome: RunOutcome) -> None:
        """One `tasks` provenance line per task, with what it measured and what it cost.

        Exists so the scoring harness never has to parse the job ledger's nested `RunOutcome`
        payload to answer a per-task question. The ledger stays the durable record of last
        resort; this is the readable one.

        Both cost figures are written. The ratio is what closes backlog G8, and above 1.0 it
        says a declared figure has fallen below measurement - at which point gate 5 starts
        refusing work that would in fact fit.

        `metric_units` travels WITH the values, every line, rather than being looked up in the
        toolkit afterwards. A corpus outlives the checkout that produced it, and a reader who
        has to go and find the spec to learn that `affinity_pred_value` is `log10(IC50/1uM)`
        and not a kcal/mol dG is a reader who will guess. Only the units for metrics this task
        actually reported, so the line says what it holds rather than what the tool could hold.
        """
        for task in outcome.tasks:
            usage = task.usage or {}
            try:
                declared_units = self.reg.get(task.tool).metric_units
            except KeyError:
                # A tool that has since left the registry. The measurement is still the record;
                # only its gloss is missing.
                declared_units = {}
            units = {m: declared_units[m] for m in task.metrics if m in declared_units}
            self._log("tasks", {
                "run": outcome.run_id, "graph": rec.graph.id, "cycle": rec.turn,
                "stage": getattr(rec.stage, "id", ""), "task": task.task_id,
                "tool": task.tool, "lineage": rec.graph.nodes[task.task_id].lineage
                if task.task_id in rec.graph.nodes else None,
                "seed": rec.graph.nodes[task.task_id].seed
                if task.task_id in rec.graph.nodes else None,
                "metrics": task.metrics,
                # What those numbers mean, in the spec's own words. Absent keys are metrics
                # whose unit nobody has declared - which is a gap, not a dimensionless value.
                "metric_units": units,
                # WHICH WEIGHTS produced them, keyed the same way (backlog 211). Written every
                # line and beside the values for the same reason `metric_units` is: a corpus
                # outlives the checkout, and a reader who has to go and find which version was
                # promoted that week is a reader who will guess. Empty for tools that
                # attribute nothing, which is most of them.
                "provenance": task.provenance,
                "qc": task.qc.verdict.value,
                # `QCReport.failed()` returns provenance-shaped DICTS, not gate objects - its
                # docstring says so, and the other caller (line ~506) records them whole. This
                # read `g.gate` and crashed the executor with `AttributeError: 'dict' object
                # has no attribute 'gate'` the first time a task actually failed a gate.
                #
                # It survived every previous run because the comprehension never dereferences
                # an EMPTY list: `failed_gates: []` is what a passing task logs, and until a
                # real campaign had a gate fail on hardware, nothing else had ever been in it.
                # `impress-a validate-tasks` could not find it either - a validation pass whose
                # Tasks all pass their integrity rows produces exactly the empty case. So the
                # code that reports a QC failure was the thing that could not survive one.
                "failed_gates": [g["gate"] for g in task.qc.failed()],
                "cost_estimated": task.cost, "cost_measured": task.cost_measured,
                "started_at": usage.get("started_at"),
                "finished_at": usage.get("finished_at"),
                "wall_s": usage.get("wall_s"), "phases": usage.get("phases"),
                "host": usage.get("host"), "pid": usage.get("pid"),
                "cuda_visible_devices": usage.get("cuda_visible_devices"),
                # What was actually executed: the argv each of this task's commands was
                # submitted with. `stages` records the parameters a planner chose; this is
                # what they became. Empty for a tool that runs no command.
                "commands": usage.get("commands") or [],
            })
        for tid, err in outcome.failures.items():
            self._log("tasks", {"run": outcome.run_id, "task": tid, "failed": err,
                                "cycle": rec.turn,
                                "commands": getattr(err, "command_records", [])})

    def _settle_stage_tasks(self, rec: RunRecord, outcome: RunOutcome) -> None:
        """Move this run's TaskRecords out of DEPLOYED.

        Per task, from the run's own per-task outcomes - not one verdict for the whole run.
        Without this the registry answers "what was deployed" and never "what is still open",
        which is the question a restart needs and the one that makes a cancel decidable.
        """
        if rec.stage is None:
            return
        failed = set(outcome.failures)
        done = {t.task_id for t in outcome.tasks}
        for mapping in rec.stage.runs:
            if mapping.task_id not in rec.graph.nodes:
                continue
            state = (TaskState.FAILED if mapping.task_id in failed
                     else TaskState.DONE if mapping.task_id in done
                     else TaskState.FAILED)
            self.tasks.record_state(
                f"{self.spec.campaign_id}/{rec.stage.id}/{mapping.task_id}",
                state, run_id=rec.run_id, outcome_ref=outcome.run_id)
        rec.stage.status = StageStatus.SETTLED

    def _resolve(self, run_id: str, outcome: RunOutcome) -> None:
        """Deliver a finished run to whoever asked for it, and write it down.

        The payload goes to the ledger, not just the status: a restart that could only
        learn THAT a run finished would have to re-run it to find out what it produced,
        which on HPC means paying for the allocation twice.
        """
        self._outcomes[run_id] = outcome
        self.jobs.record_outcome(run_id, outcome)
        self._completed.put_nowait(outcome)
        fut = self._waiters.pop(run_id, None)
        if fut is not None and not fut.done():
            fut.set_result(outcome)
        # The same notification, mirrored onto the event stream. `_completed` is an
        # in-memory queue, so a reasoner in another process cannot see it; without this
        # record `as_completed` has no remote equivalent and the far side is back to
        # polling. It is emitted here rather than in `_settle` because this is the one
        # point every finished run passes through - an ABANDONED run never settles, and
        # in-process it still reaches the queue.
        self._log("executions", {"event": "run_finished", "run": run_id,
                                 "state": outcome.state.value,
                                 "nodes": list(outcome.nodes)})

    def _fail_waiters(self, err: BaseException) -> None:
        """Nobody is left waiting on a campaign that has ended.

        A reasoner blocked on `result()` when the executor aborts would otherwise wait on
        a future that will never be set - the deadlock this split makes possible.
        """
        for fut in self._waiters.values():
            if not fut.done():
                fut.set_exception(err)
        self._waiters.clear()
        self._completed.put_nowait(None)          # unblock `as_completed`
        # ... and its remote equivalent. This is the moment after which nothing further
        # will ever be delivered - drain has already resolved everything still in
        # flight - so it is the sentinel a remote `as_completed` stops on, exactly as
        # the `None` above is the one an in-process caller stops on.
        self._log("transitions", {"event": "campaign_ended",
                                  "reason": self.stop_reason})

    # -- lifecycle -----------------------------------------------------------
    def _refuse_a_vocabulary_that_cannot_reach_the_goal(self) -> None:
        """Items 30 and 42's first half: a tool vocabulary that cannot serve this campaign.

        Two conditions, one rule. **No tools at all** is unplannable forever, and the useful
        diagnosis is where the loader looked -- a root that does not exist and a root that
        exists and held nothing are different mistakes, and the default root is relative to
        `tools/registry.py`, so it is present in a source checkout and absent from a wheel.
        **A declared stage no spec provides** is the same condition narrowed to one name,
        which is how a mistyped stage id spends three cycles before `CampaignAborted`.

        `reg.errors` is included because a toolkit is disabled all-or-nothing: one duplicate
        id, or one gate this package does not ship, and every tool in that directory is
        missing with a single line in `errors` and no refusal. An empty registry whose
        `errors` are empty and one whose `errors` explain themselves are not the same
        problem, and the message should not make a reader guess which they have.
        """
        def _where() -> str:
            searched = {str(p) for p in self.reg.searched}
            roots = ", ".join(
                f"{p}{'' if str(p) in searched else ' (does not exist)'}"
                for p in self.reg.attempted) or "nowhere: no root was resolved at all"
            env = os.environ.get("IMPRESS_A_TOOLKITS")
            parts = [f"looked in: {roots}",
                     f"$IMPRESS_A_TOOLKITS={env!r}" if env else
                     "$IMPRESS_A_TOOLKITS is unset"]
            # A root listed twice is its own diagnosis, and a confusing one unless it is
            # named: the second pass over it raises `duplicate tool id` for every spec, which
            # disables that toolkit all-or-nothing. It happens when an explicit root is also
            # in `$IMPRESS_A_TOOLKITS`, which is easy to do and leaves no other trace.
            seen = [str(p) for p in self.reg.attempted]
            if repeats := sorted({r for r in seen if seen.count(r) > 1}):
                parts.append(f"searched more than once, which disables the toolkits in it "
                             f"with `duplicate tool id`: {repeats}")
            if self.reg.errors:
                parts.append("toolkits disabled by a load error (all-or-nothing, so every "
                             f"tool in each is missing): {self.reg.errors}")
            return "; ".join(parts)

        if not self.reg.specs:
            raise ToolVocabularyRefused(
                f"campaign {self.spec.campaign_id!r} has no tools: the registry resolved none, "
                "so nothing can ever be planned and every cycle would report success having "
                f"done nothing. {_where()}")
        if missing := [s for s in self.spec.stages if s not in self.reg.specs]:
            raise ToolVocabularyRefused(
                f"campaign {self.spec.campaign_id!r} names {len(missing)} stage(s) no toolkit "
                f"provides: {missing}. Refused here rather than after three cycles of "
                f"all-failed runs, which is what this used to cost. {_where()}")

    async def start(self) -> None:
        # FIRST, and before any engine exists. See `ToolVocabularyRefused`.
        self._refuse_a_vocabulary_that_cannot_reach_the_goal()
        if self._injected_flow is not None:
            await self._start_on_injected_engine()
        else:
            await self._start_own_engine()
        threads = thread_share(self.cpu_share, self.spec.concurrency, self.spec.replicas)
        log.info("placement: %d thread(s) per CPU-bound command (%s)", threads,
                 f"{self.cpu_share} cores granted" if self.cpu_share else "from the cgroup")
        # ...and say so when that share is not what the children will actually get. Once per
        # campaign, here, because this is the one place that knows the computed number (105).
        warn_if_the_environment_displaced_the_share(threads)
        hosts = tuple(str(n["id"]) for n in self.topology if n.get("id"))
        # A TASK'S WORKING DIRECTORY BELONGS TO THE CAMPAIGN, NOT TO WHATEVER DIRECTORY THE
        # PROCESS HAPPENS TO BE IN (J4, asteer item 151). `workdir_for` falls back to
        # `Path.cwd()` when this is None (`tools/_subprocess.py:175`), and it was None at every
        # caller: the parameter has been plumbed from here to `TaskRequest.workdir` all along
        # and was simply never passed. It stayed invisible because `scripts/delta_gpu_run.sh`
        # `cd`s into a job-scoped directory first -- a launcher that does not, such as AuCaM's
        # `delta_sbatch.sh`, put every job's tasks in the SAME directories.
        #
        # Measured rather than theorised: of the 37 task directories under AuCaM's campaign
        # directory after job 24981542, 37 predated that job and 0 were created by it, with the
        # previous job's `backbone_0.pdb` sitting beside this one's `.cif.gz`. That is worse
        # than untidy, because adapters harvest their results by GLOBBING THIS DIRECTORY after
        # the run (`rfd3_agents.py:362`, `boltz_agents.py:285`, `ligandmpnn_agents.py:222`): a
        # second job can adopt the first's files as its own outputs, and
        # `rfd3_agents.candidate_models` raises `NoCandidateModels` on stray leftovers (it moved
        # back into this module in C3, 2026-12-22; it was in the ASD adapter before that).
        #
        # `self.root` is `spec.root / campaign_id`, already given to `make_engine`,
        # `ProvenanceLog`, `JobLedger` and `TaskLedger`. This was the one consumer left out,
        # which is why a run root held `jobs/` and `provenance/` and no `work/` at all.
        self.dispatcher = StageExecutor(self.flow, self.reg, self.spec.backend,
                                        workdir=str(self.root),
                                        gpus_per_node=self.spec.site.gpus_per_node,
                                        threads=threads, hosts=hosts,
                                        command_slots=command_slots(self.spec.backend,
                                                                    self.spec.backend_config),
                                        gpu_offset=self._model_gpus(),
                                        gpu_base=getattr(self.spec.site, 'gpu_base', 0))
        self._started.set()
        self.jobs.record(event="campaign_started",
                         campaign=self.spec.campaign_id,
                         policy=getattr(self.policy, "name", "?"))
        self._log("campaign", {"spec": self.spec.campaign_id, "goal": self.spec.goal,
                               "seed_salt": self.spec.seed_salt,
                               "policy": getattr(self.policy, "name", "?"),
                               "objectives": [o.model_dump()
                                              for o in self.spec.objectives],
                               "budget": self.spec.budget})

    async def _start_own_engine(self) -> None:
        from ..exec.backend import make_engine_bounded, probe_topology
        # Logged either side because this call is the only stretch of a campaign that
        # precedes its own provenance: rhapsody's Dragon backend builds `Batch()` - the
        # results DDict, the worker pool, telemetry - synchronously in its constructor, so
        # a stall there leaves no campaign.jsonl and no other trace at all. Bounded by
        # `backend_startup_timeout_s` (0 = unbounded, the default) precisely because of
        # that: see `exec.backend.make_engine_bounded`.
        ai = None
        if self.spec.inference:
            from ..exec import backend as _backend_mod
            log.info("engine: starting the local reasoner's model (%s)",
                     (self.spec.inference.get("model") or {}).get("model_name", "?"))
            ai = await _backend_mod.make_ai_backend(self.spec.inference)
        log.info("engine: constructing %s backend (config=%s)",
                 self.spec.backend, self.spec.backend_config or {})
        self.flow, self._backend = await make_engine_bounded(
            self.spec.backend, self.spec.backend_config, self.spec.backend_startup_timeout_s,
            self.spec.backend_startup_heartbeat_s, work_dir=str(self.root), ai=ai)
        log.info("engine: %s backend ready", self.spec.backend)
        self.topology = await probe_topology(self._backend)
        self._check_site_against_topology()
        await self._start_telemetry()

    async def _start_on_injected_engine(self) -> None:
        """Run on the caller's engine: check it has our routes, and probe its compute one."""
        from ..exec.backend import AI, COMPUTE, LOCAL, probe_topology, routes_of
        need = (COMPUTE, LOCAL) + ((AI,) if self.spec.inference else ())
        self.flow = self._injected_flow
        self._backend = routes_of(self.flow, *need)[COMPUTE]
        log.info("engine: running on the caller's engine (routes %s)", ", ".join(need))
        self.topology = await probe_topology(self._backend)
        self._check_site_against_topology()
        if self.spec.telemetry_checkpoint_s > 0:
            log.warning("engine: telemetry_checkpoint_s=%s is ignored - the engine belongs to "
                        "the caller, which starts and stops its telemetry",
                        self.spec.telemetry_checkpoint_s)
    async def pump(self) -> None:
        """Reap runs as they finish, for as long as the campaign runs.

        Waits on whichever run completes FIRST, rather than the oldest. That is the
        difference the reasoner can actually feel: an ensemble comes back in the order
        the science finishes, not the order it was asked for.
        """
        halt = asyncio.ensure_future(self._halt.wait())
        poll = self.spec.control_liveness_timeout_s or 0.0
        try:
            while not self._halt.is_set():
                if (silent := self._control_lost_for()) is not None:
                    # Stop ADMITTING, then let the loop drain what is already running: the
                    # results are paid for, cancellation is advisory, and throwing them away
                    # buys nothing. The reason names the loss rather than saying "stopped",
                    # because a campaign that quietly stopped replanning while holding an
                    # allocation is the failure this exists to make loud.
                    self._log("transitions", {"event": "control_lost",
                                              "silent_s": round(silent, 1)})
                    log.warning("control plane silent for %.1fs (limit %.1fs): draining "
                                "%d in-flight run(s), then stopping",
                                silent, self.spec.control_liveness_timeout_s,
                                len(self._inflight))
                    self.request_stop(
                        f"control plane lost after {silent:.0f}s of silence")
                    if not self._inflight:
                        break
                if not self._inflight:
                    wake = asyncio.ensure_future(self._activity.wait())
                    waits = {wake, halt}
                    timer = (asyncio.ensure_future(asyncio.sleep(poll / 4))
                             if poll else None)
                    if timer is not None:
                        waits.add(timer)
                    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                    wake.cancel()
                    if timer is not None:
                        timer.cancel()
                    self._activity.clear()
                    continue
                pending = {rec.handle.gather: rid
                           for rid, rec in self._inflight.items()}
                done, _ = await asyncio.wait(set(pending) | {halt},
                                             return_when=asyncio.FIRST_COMPLETED)
                for fut in done:
                    if fut is halt:
                        continue
                    await self._reap(pending[fut])
        finally:
            halt.cancel()

    async def drain(self) -> None:
        """Collect whatever is still outstanding before the engine goes away.

        `shutdown()` used to run with nothing in flight, because the loop could only exit
        between graphs. Now any exit can leave work running, and tearing the engine down
        underneath it both races and discards results already paid for.
        """
        while self._inflight:
            run_id = next(iter(self._inflight))
            rec = self._inflight.pop(run_id)
            try:
                results = await self.dispatcher.collect(rec.handle)
            # Keep draining; one bad run must not strand the others' reservations.
            # Deliberately not BaseException: a KeyboardInterrupt during teardown should
            # still get out.
            except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001
                self._abandon(run_id, rec, e)
                self._resolve(run_id, RunOutcome(run_id=run_id, state=RunState.FAILED,
                                                 graph_id=rec.graph.id,
                                                 failures={"run": str(e)}))
                continue
            nodes = self._settle(run_id, rec, results)
            # Evidence, yes; termination checks, no - the campaign is already ending,
            # and stagnation or an abort decided here would only race the real reason.
            self._record_evidence(rec, results)
            rec.state = RunState.FAILED if results.failures else RunState.DONE
            self._resolve(run_id, results.to_outcome(
                run_id, rec.graph, state=rec.state, nodes=[n.id for n in nodes],
                signature=rec.signature))

    async def shutdown(self, err: BaseException | None = None) -> None:
        self._halt.set()
        try:
            await self.drain()
        finally:
            self._fail_waiters(err or CampaignStopped(self.stop_reason))
            if self.flow is not None and self._injected_flow is None:
                await self._shutdown_engine()

    async def _start_telemetry(self) -> None:
        """Turn on the engine's telemetry, if the campaign asked for it.

        Through `WorkflowEngine.start_telemetry`, so every backend on the engine is attached
        and every task and block is traced by the engine itself rather than by us.
        """
        every = self.spec.telemetry_checkpoint_s
        if every <= 0:
            return
        path = self.root / "telemetry"
        path.mkdir(parents=True, exist_ok=True)
        try:
            self.telemetry = await self.flow.start_telemetry(
                checkpoint_interval=every, checkpoint_path=str(path))
        except ImportError as exc:
            raise RuntimeError(
                f"telemetry_checkpoint_s={every} asks for the engine's telemetry, which needs "
                "the `[telemetry]` extra (pip install -e '.[telemetry]'). Install it or set "
                "telemetry_checkpoint_s to 0.") from exc
        log.info("engine: telemetry on, checkpointing to %s every %.0fs", path, every)

    async def _stop_telemetry(self) -> None:
        """Stop telemetry BEFORE the engine goes, bounded like the engine itself.

        `flow.shutdown()` does not stop it, and its `stop()` drains the event backlog and
        writes the final checkpoint - which is the point of having it. Bounded because a stall
        here is the same hazard as a stalled teardown (job 22491438). asyncflow does not
        forward rhapsody's `drain_on_stop=False`, so a bound is the only way to cut it short.
        """
        if self.telemetry is None:
            return
        timeout_s = self.spec.backend_shutdown_timeout_s or None
        try:
            # `asyncio.timeout`, not `wait_for(shield(...))`: those run `stop()` in a new task,
            # and OpenTelemetry then detaches the session's context token in a different
            # Context from the one `start_telemetry` attached it in ("Failed to detach
            # context"). A cancelled `stop()` is retried by the manager, so not shielding it
            # costs nothing.
            async with asyncio.timeout(timeout_s):
                await self.telemetry.stop()
        except TimeoutError:
            log.warning("engine: telemetry did not stop within %.0fs - its final checkpoint "
                        "may be incomplete", timeout_s)
        except Exception as exc:              # noqa: BLE001 - never sink a finished campaign
            log.warning("engine: telemetry stop failed: %r", exc)
        finally:
            self.telemetry = None

    def _model_gpus(self) -> int:
        """GPUs per node the campaign's own model holds, when it shares the tools' node.

        Only for a model on the first node (`node_offset` 0) of a one-node layout - which is
        every allocation run so far. A model given whole nodes of its own takes nothing from
        the tools' nodes.
        """
        hw = (self.spec.inference or {}).get("hardware") or {}
        if not self.spec.inference or int(hw.get("node_offset", 0) or 0) != 0:
            return 0
        if self.spec.site.nodes > 1 and int(hw.get("num_nodes", 1) or 1) < self.spec.site.nodes:
            return 0
        wanted = int(hw.get("num_gpus", 1))
        # -1 is Dragon's "every GPU on the node": then nothing is left for tools, and
        # `StageExecutor._gpu_for` says so rather than pinning a tool onto the model.
        return self.spec.site.gpus_per_node if wanted < 0 else wanted

    def _check_site_against_topology(self) -> None:
        """Say so when the declared site promises more GPUs than the backend can see.

        A warning, not a refusal: the probe is best effort, and a concurrent backend on a
        login node or laptop truthfully sees no GPU while running a mock campaign that
        declares one. But on a real allocation, round-robin pinning to a device that does
        not exist fails inside a science tool rather than anywhere the campaign can read.
        """
        if not self.topology:
            log.info("engine: compute backend reports no topology; placement uses the "
                     "declared site (%d GPU/node)", self.spec.site.gpus_per_node)
            return
        seen = min(int(n.get("gpus") or 0) for n in self.topology)
        log.info("engine: compute topology %s",
                 ", ".join(f"{n.get('id')}: {n.get('cores')} cores/{n.get('gpus')} GPUs"
                           for n in self.topology))
        if seen and seen < self.spec.site.gpus_per_node:
            log.warning("engine: the campaign declares %d GPUs per node but the compute "
                        "backend sees %d on its smallest node", self.spec.site.gpus_per_node,
                        seen)

    async def _shutdown_engine(self) -> None:
        """Tear the engine down, bounded, and never let teardown sink the campaign.

        A hung `flow.shutdown()` holds the allocation open long after the work is done -
        see `backend_shutdown_timeout_s`. Giving up on it is safe in a way that giving up
        on construction is not: every result is already written to provenance and the
        ledger by this point, so the worst case is leaked backend state in a process that
        is about to exit anyway. The timeout is therefore logged, not raised - an
        abandoned teardown must not turn a finished campaign into a failed one.
        """
        await self._stop_telemetry()
        timeout_s = self.spec.backend_shutdown_timeout_s
        if timeout_s <= 0:
            await self.flow.shutdown()
            return
        try:
            await asyncio.wait_for(asyncio.shield(self.flow.shutdown()), timeout_s)
        except TimeoutError:
            log.warning(
                "engine: %s backend did not shut down within %.0fs - abandoning it. "
                "The campaign's results are already durable; this leaks backend state in "
                "an exiting process. See docs/impress-a/limitations.md.",
                self.spec.backend, timeout_s)
