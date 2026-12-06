"""Login-node validation for the real (non-mock) small_molecule_binding toolkits:
rfd3, ligandmpnn, rosetta, boltz.

Exercises registry loading, composition and the five validation gates (including
dry_run, which calls each TaskAgent's generic `parameterize()` for real) WITHOUT
executing any real RFD3/LigandMPNN/PyRosetta/Boltz binary - none of those need to be
installed for this file to pass. That is only possible because every heavy import in the
real agent modules is deferred to inside `run()` (see CLAUDE.md's tool-authoring notes
and each toolkit's SKILL.md Pitfalls).
"""
from __future__ import annotations

import json
import pathlib
from pathlib import Path
from typing import Any

import pytest

from impress_a.compose.composer import Composer
from impress_a.compose.validate import SiteCaps, Validator
from impress_a.core.artifacts import Property, PropertySource
from impress_a.core.budget import BudgetLedger
from impress_a.core.data import DataRegistry
from impress_a.core.decision import CampaignObservation, ExperimentIntent
from impress_a.core.goal import Goal
from impress_a.core.pareto import Direction, Objective
from impress_a.core.qc import QCVerdict
from impress_a.core.results import RunOutcome, RunState, TaskOutcome
from impress_a.core.spec import ObjectiveStatus, SpecRevision
from impress_a.core.tree import DesignNode
from impress_a.core.types import ArtifactType
from impress_a.policy.planner import PlanningContext
from impress_a.policy.planners import AgenticPlanner, ThresholdPlanner
from impress_a.policy.specifier import SpecEvidence
from impress_a.policy.specifiers import ThresholdSpecifier
from impress_a.tools._ensemble import member_index, pair_by_index, select_best
from impress_a.tools.ligandmpnn_agents import _parse_all_confidences, _parse_confidence
from impress_a.tools.registry import Registry
from impress_a.tools.spec import CostModel
from impress_a.tools.view import card_for, view_of

CHAIN = ["rfd3_design", "ligandmpnn_design", "packmin", "fastrelax", "filter_shape",
         "boltz_predict"]


@pytest.fixture(scope="module")
def reg():
    return Registry().load()


def _v(reg, **site):
    caps = SiteCaps(**{"gpu_api": "cuda", "gpus_per_node": 4, **site})
    return Validator(reg, caps, BudgetLedger(limits={"gpu_hours": 100, "cpu_hours": 500}))


def test_real_toolkits_load_cleanly(reg):
    """rfd3/, ligandmpnn/, rosetta/, boltz/ each register with zero errors - proves the
    SKILL.md-section + spec.yaml-validation + entry-resolution path works for real tools
    without any of their science dependencies installed."""
    assert reg.errors == [], reg.errors
    assert set(reg.ids()) >= set(CHAIN)
    for toolkit in ("rfd3", "ligandmpnn", "rosetta", "boltz"):
        assert toolkit in reg.skills, f"{toolkit} toolkit did not register a SKILL.md"


def test_real_chain_passes_all_gates(reg):
    g = Composer(reg).compose(ExperimentIntent(goal="g", stages=CHAIN))
    assert len(g.nodes) == len(CHAIN)
    f = _v(reg).validate(g)
    assert f is None, f


async def test_real_chain_dry_runs_without_executing(reg):
    """Every agent's dry_run() (pre_process + parameterize only) succeeds - proves the
    graph is ready to run for real without invoking apptainer/LigandMPNN/pyrosetta/boltz."""
    g = Composer(reg).compose(ExperimentIntent(goal="g", stages=CHAIN))
    f = await _v(reg).dry_run(g)
    assert f is None, f


def test_real_chain_refuses_unproven_gpu_api(reg):
    """None of rfd3_design/ligandmpnn_design/boltz_predict declare a HIP path."""
    g = Composer(reg).compose(ExperimentIntent(goal="g", stages=CHAIN))
    f = _v(reg, gpu_api="hip").validate(g)
    assert f and f.gate == "resource" and "hip" in f.reason


def test_real_chain_refuses_over_budget(reg):
    caps = SiteCaps(gpu_api="cuda", gpus_per_node=4)
    v = Validator(reg, caps, BudgetLedger(limits={"gpu_hours": 0.001}))
    g = Composer(reg).compose(ExperimentIntent(goal="g", stages=CHAIN))
    f = v.validate(g)
    assert f and f.gate == "budget" and "gpu_hours" in str(f.detail)


def test_campaign_selects_the_real_chain_not_the_mock_one(reg, tmp_path):
    """The headline bug: a real campaign would have run mocks on a GPU allocation.

    `CampaignSpec` had no `stages`, `load_spec` read none, and every reasoner falls back
    to its own default chain - which is the mock one. So `sbatch delta_gpu_run.sh`
    loaded the real toolkits, validated them, and then composed `mock_generate...`.
    """
    from impress_a.cli import build_roles, load_spec
    from impress_a.manager import CampaignManager

    spec = load_spec("campaigns/delta-small-molecule-smoke.yaml")
    assert spec.stages, "the campaign must declare its chain"
    assert spec.params.get("rfd3_design", {}).get("input_spec_path"), \
        "the campaign must be able to configure the design target"

    spec.root = str(tmp_path)
    spec.backend, spec.backend_config = "concurrent", {"workers": 1}
    mgr = CampaignManager(spec, build_roles("D", spec, guard=False), reg)

    intent = ExperimentIntent(goal=spec.goal)          # a reasoner that asks for nothing
    merged = mgr.executor._apply_campaign_defaults(intent)
    assert merged.stages == spec.stages
    assert merged.params["rfd3_design"]["input_spec_path"] == \
        spec.params["rfd3_design"]["input_spec_path"], \
        "campaign params must reach the tool without any policy knowing its names"
    assert not any(s.startswith("mock_") for s in merged.stages)


def test_campaign_params_defer_to_the_reasoner_and_replicas_is_a_cap(reg, tmp_path):
    from impress_a.cli import build_roles, load_spec
    from impress_a.manager import CampaignManager

    spec = load_spec("campaigns/delta-small-molecule-smoke.yaml")
    spec.root = str(tmp_path)
    spec.replicas = 2
    ex = CampaignManager(spec, build_roles("D", spec, guard=False), reg).executor

    asked = ExperimentIntent(goal="g", stages=["rfd3_design"], replicas=9,
                             params={"rfd3_design": {"input_spec_path": "/tmp/other.json"}})
    merged = ex._apply_campaign_defaults(asked)
    assert merged.params["rfd3_design"]["input_spec_path"] == "/tmp/other.json", \
        "the reasoner wins on keys it set"
    assert merged.params["rfd3_design"]["num_designs"] == \
        spec.params["rfd3_design"]["num_designs"], "campaign fills the rest"
    assert merged.replicas == 2, "campaign replicas is a cap on breadth"
    assert ex._apply_campaign_defaults(
        ExperimentIntent(goal="g", stages=["rfd3_design"], replicas=1)).replicas == 1, \
        "a reasoner may still ask for fewer"


def test_real_tools_get_an_independent_reproducible_seed_per_lineage(reg):
    """`replicas: N` means N independent candidates - which for a real stochastic tool
    requires a seed. No spec declared one, so the per-lineage draw was dead code."""
    from impress_a.compose.composer import Composer
    from impress_a.tools.agent import TaskRequest

    g = Composer(reg).compose(
        ExperimentIntent(goal="g", stages=["rfd3_design"], replicas=3), "r0007")
    seeds = []
    for tid, node in sorted(g.nodes.items()):
        agent = reg.agent_for(node.tool)(reg.get(node.tool))
        params = agent.parameterize(TaskRequest(tool=node.tool, params=node.params,
                                                node_id=tid, seed=node.seed))
        seeds.append(params["seed"])
    assert len(set(seeds)) == 3, "replicas would be N copies of one design"

    again = Composer(reg).compose(
        ExperimentIntent(goal="g", stages=["rfd3_design"], replicas=3), "r0007")
    assert [n.seed for _, n in sorted(again.nodes.items())] == \
        [n.seed for _, n in sorted(g.nodes.items())], \
        "the same experiment must replay to the same draws"


def test_boltz_spec_is_valid_yaml():
    """It was not. `msa:` sat one level too deep, under the `sequence:` scalar, so
    `boltz predict` aborted on spec parse before loading a model - which is also the
    clearest evidence the adapter had never been executed."""
    import yaml

    sequences = [{"protein": {"id": ["A"], "sequence": "MKVLAA", "msa": "auto"}},
                 {"ligand": {"id": ["B"], "smiles": "CC(=O)Oc1ccccc1C(=O)O"}}]
    doc = yaml.safe_dump({"version": 1, "sequences": sequences}, sort_keys=False)

    parsed = yaml.safe_load(doc)          # the assertion that used to fail
    assert parsed["version"] == 1
    assert parsed["sequences"][0]["protein"]["msa"] == "auto", \
        "msa must be a sibling of sequence, not nested under it"
    assert parsed["sequences"][1]["ligand"]["smiles"].startswith("CC(=O)")


# -- the affinity head (J13) --------------------------------------------------------------
#
# `boltz` 2.2.1 downloads `boltz2_aff.ckpt` whether or not anything asks for it, and until this
# episode nothing did: no archived `boltz_input.yaml` carries a `properties:` block and no
# archived `confidence_*.json` holds an affinity key. These tests pin the request, the refusal,
# the reader and - first - the promise that a campaign which does not ask is unchanged.

def _affinity_params(reg, **over):
    """Parameters as the agent would resolve them, so a default that moves in the spec moves
    here too rather than being restated."""
    from impress_a.tools.agent import TaskRequest

    agent = reg.agent_for("boltz_predict")(reg.get("boltz_predict"))
    return agent.parameterize(TaskRequest(
        tool="boltz_predict",
        params={"ligand_smiles": "COc1cc(S(=O)(=O)[O-])c(C)cc1/N=N/c1c(O)ccc2cc"
                                 "(S(=O)(=O)[O-])ccc12", **over}))


def test_affinity_off_leaves_the_request_exactly_as_it_was(reg, tmp_path):
    """The compatibility half of J13, and the one worth having a test for: every run this
    project has ever done left `predict_affinity` unset, so with it unset the document and the
    argv must be what they were before the parameter existed - not merely equivalent."""
    from impress_a.tools.boltz_agents import boltz_command, boltz_input

    params = _affinity_params(reg)
    assert params["predict_affinity"] is False, "the default is the compatibility contract"

    doc = boltz_input(params, "MKVLAA")
    assert set(doc) == {"version", "sequences"}, \
        "an affinity-free input must carry no `properties:` key at all, not an empty one"
    assert [next(iter(s)) for s in doc["sequences"]] == ["protein", "ligand"]

    cmd = boltz_command(params, input_yaml="in.yaml", out_dir="out", cache="cache")
    assert not [a for a in cmd if "affinity" in a], \
        f"affinity flags leaked into an affinity-free command: {cmd}"


def test_affinity_on_asks_for_the_ligand_chain_the_document_actually_declares(reg):
    """`properties: [{affinity: {binder: B}}]`, with `binder` a bare string. Upstream refuses
    a non-string binder ("Binder must be a single chain.") and a binder naming no ligand chain
    in the same document, so the id here and the ligand's own `id` have to agree."""
    from impress_a.tools.boltz_agents import LIGAND_CHAIN, boltz_command, boltz_input

    params = _affinity_params(reg, predict_affinity=True)
    doc = boltz_input(params, "MKVLAA")

    assert doc["properties"] == [{"affinity": {"binder": LIGAND_CHAIN}}]
    ligand = next(s["ligand"] for s in doc["sequences"] if "ligand" in s)
    assert ligand["id"] == [LIGAND_CHAIN], \
        "the binder must name a ligand chain that exists in this same document"
    assert isinstance(doc["properties"][0]["affinity"]["binder"], str), \
        "a one-element list here is refused upstream, not silently unwrapped"

    cmd = boltz_command(params, input_yaml="in.yaml", out_dir="out", cache="cache")
    assert "--sampling_steps_affinity" in cmd and "--diffusion_samples_affinity" in cmd
    # `is_flag=True` upstream: present or absent, never `--affinity_mw_correction false`.
    assert "--affinity_mw_correction" not in cmd
    assert "--affinity_mw_correction" in boltz_command(
        _affinity_params(reg, predict_affinity=True, affinity_mw_correction=True),
        input_yaml="in.yaml", out_dir="out", cache="cache")


def test_affinity_without_a_ligand_is_refused_here_not_on_the_gpu(reg):
    """An empty `ligand_smiles` does not fail, it models no ligand (backlog A2). Asking for the
    affinity of a ligand that is not in the input is that mistake twice, and `boltz predict`
    would only find it after the task had been scheduled onto a GPU."""
    from impress_a.tools.boltz_agents import AffinityWithoutLigand, boltz_input

    params = _affinity_params(reg, predict_affinity=True, ligand_smiles="")
    with pytest.raises(AffinityWithoutLigand):
        boltz_input(params, "MKVLAA")


def test_the_affinity_reader_omits_what_it_cannot_read(tmp_path):
    """Same rule as `_boltz_metrics`: absent is omitted, never defaulted. A fabricated 0.0 for
    `affinity_pred_value` reads as `log10(IC50/1uM) == 0` - a 1 micromolar binder, plausible
    and entirely invented."""
    from impress_a.tools.boltz_agents import _affinity_metrics

    assert _affinity_metrics({"affinity_pred_value": -0.5,
                              "affinity_probability_binary": 0.77}) == \
        {"affinity_pred_value": -0.5, "affinity_probability_binary": 0.77}
    assert _affinity_metrics({}) == {}
    assert _affinity_metrics({"affinity_pred_value": float("nan")}) == {}
    assert _affinity_metrics({"affinity_pred_value": None}) == {}
    # The two ensemble heads stay out of the corpus: their mean IS the reported value, and a
    # residual fitted against one head and served against the mean is the J11 failure again.
    assert _affinity_metrics({"affinity_pred_value1": -0.5}) == {}


def test_the_affinity_value_says_whether_it_describes_the_reported_co_fold():
    """Boltz scores affinity on ITS rank 0 (`confidence_score`); this adapter carries forward
    the best `complex_plddt`. Those are different numbers, so with `diffusion_samples > 1` the
    two can disagree - and a value silently describing another structure is worse than one
    that says so."""
    from impress_a.tools.boltz_agents import affinity_on_reported_sample

    assert affinity_on_reported_sample("/w/out/boltz_input_model_0.pdb") == 1.0
    assert affinity_on_reported_sample("/w/out/boltz_input_model_3.pdb") == 0.0


def test_the_affinity_metrics_are_declared_but_not_demanded(reg):
    """Declared in `metrics:` so a producer can be found; deliberately NOT in the
    `metrics_reported` integrity gate, because they exist only when `predict_affinity` is set
    and a gate demanding them would fail every ordinary run - manufacturing exactly the
    integrity failure the gate exists to catch."""
    spec = reg.get("boltz_predict")
    affinity_metrics = {"affinity_pred_value", "affinity_probability_binary",
                        "affinity_on_reported_sample"}
    assert affinity_metrics <= set(spec.metrics)

    demanded = {m for g in spec.qc_gates if g.id == "metrics_reported"
                for m in g.params.get("metrics", [])}
    assert not (affinity_metrics & demanded), \
        "a metric produced only under a parameter must not be demanded unconditionally"
    gated = {g.params.get("metric") for g in spec.qc_gates if g.id == "metric_in_range"}
    assert not (affinity_metrics & gated), \
        "nothing may be scored against an affinity threshold before a residual is fitted"


def test_the_affinity_unit_is_recorded_in_words(reg):
    """`affinity_pred_value` is log10(IC50) with the IC50 in micromolar, not a kcal/mol dG. A
    conversion nobody wrote down is how a residual gets fitted in one space and served in
    another, so the unit is a field, checked here, and carried into provenance."""
    units = reg.get("boltz_predict").metric_units
    value = units["affinity_pred_value"].lower()
    assert "log10" in value and ("um" in value or "micromolar" in value), units
    assert "kcal" in value, "the unit must say what it is NOT; readers will assume a dG"
    assert "probability" in units["affinity_probability_binary"].lower()
    # The 0-1 vs 0-100 trap next door, which this project has already paid for once (G4).
    assert "0-1" in units["complex_plddt"]


def test_a_unit_declared_for_a_metric_nothing_reports_is_refused():
    """The likeliest cause is a typo in one of the two names, which would leave the real metric
    undeclared and the declaration bound to a name nothing produces."""
    from impress_a.tools.spec import ToolSpec

    base = {"id": "t", "toolkit": "tk", "pattern": "P2", "metrics": ["a"]}
    assert ToolSpec(**base, metric_units={"a": "widgets"}).metric_units == {"a": "widgets"}
    with pytest.raises(ValueError, match="metric_units"):
        ToolSpec(**base, metric_units={"affinty_pred_value": "log10(IC50)"})


def test_the_affinity_metrics_declare_the_parameter_that_produces_them(reg):
    """Boltz computes the affinity head only when `predict_affinity` is true.

    Declared, not left to each reader to guard: the qc gate below was hand-guarded and
    `impress-a validate-tasks` was not, so job 24721674 failed the four-arm experiment's own
    prerequisite on three metrics the campaign never asked for.
    """
    spec = reg.get("boltz_predict")
    for metric in ("affinity_pred_value", "affinity_probability_binary",
                   "affinity_on_reported_sample"):
        assert spec.metrics_when.get(metric) == "predict_affinity", metric
    # And the unconditional ones stay unconditional, which is what makes the field useful.
    assert "complex_plddt" not in spec.metrics_when
    assert "ligand_iptm" not in spec.metrics_when


def test_metrics_when_must_name_a_real_metric_and_a_real_parameter():
    """A typo on either side silently makes the metric unconditional again - which is the
    failure the field exists to prevent, and would be invisible until a validation run spent
    an allocation finding it."""
    from impress_a.tools.spec import ToolSpec

    base = {"id": "t", "toolkit": "tk", "pattern": "P2", "metrics": ["a"],
            "parameters": {"flag": {"type": "bool", "default": False}}}
    assert ToolSpec(**base, metrics_when={"a": "flag"}).metrics_when == {"a": "flag"}
    with pytest.raises(ValueError, match="metrics_when"):
        ToolSpec(**base, metrics_when={"typo": "flag"})
    with pytest.raises(ValueError, match="metrics_when"):
        ToolSpec(**base, metrics_when={"a": "flagg"})


def test_the_unit_travels_with_the_value_into_provenance(reg):
    """A corpus outlives the checkout that produced it. A reader who has to find the spec to
    learn that `affinity_pred_value` is not a kcal/mol dG is a reader who will guess.

    Driven through the executor's own method with a stand-in `self`, in the style of
    `test_the_failed_gate_list_is_logged_in_the_shape_failed_actually_returns`: the assertion
    is about what the line carries, and running a whole campaign to see one dict would pin the
    campaign instead.
    """
    from types import SimpleNamespace

    from impress_a.runtime.executor import CampaignExecutor

    written: list[dict[str, Any]] = []
    fake_self = SimpleNamespace(reg=reg, _log=lambda kind, rec: written.append((kind, rec)))
    outcome = RunOutcome(run_id="r1", graph_id="g1", tasks=[TaskOutcome(
        task_id="t1", tool="boltz_predict",
        metrics={"complex_plddt": 0.51, "affinity_pred_value": -0.42,
                 "affinity_on_reported_sample": 1.0})])
    rec = SimpleNamespace(graph=SimpleNamespace(id="g1", nodes={}), turn=0, stage=None)

    CampaignExecutor._log_task_telemetry(fake_self, rec, outcome)

    kind, row = written[0]
    assert kind == "tasks"
    units = row["metric_units"]
    assert "log10" in units["affinity_pred_value"] and "kcal" in units["affinity_pred_value"]
    assert set(units) == {"complex_plddt", "affinity_pred_value",
                          "affinity_on_reported_sample"}, \
        ("only the metrics this task reported - a line must say what it holds, not what the "
         "tool could hold")
    assert "affinity_probability_binary" not in units


async def test_rosetta_reports_a_missing_worker_result_as_qc_failure(reg, tmp_path):
    """A worker can exit 0 and leave no readable JSON. Reading it unconditionally made
    that a FileNotFoundError escaping run() - recorded as an infrastructure crash rather
    than the QC failure it is."""
    from impress_a.tools import rosetta_agents
    from impress_a.tools.agent import TaskRequest

    assert rosetta_agents._read_metrics(tmp_path / "absent.json") is None
    truncated = tmp_path / "truncated.json"
    truncated.write_text('{"total_score":')
    assert rosetta_agents._read_metrics(truncated) is None
    good = tmp_path / "good.json"
    good.write_text('{"total_score": -123.4}')
    assert rosetta_agents._read_metrics(good) == {"total_score": -123.4}

    # ...and the empty result must fail the tool's own gates rather than raise.
    agent = reg.agent_for("packmin")(reg.get("packmin"))
    result = await agent.post_process(TaskRequest(tool="packmin"),
                                      dict(rosetta_agents._NO_RESULT))
    assert result.qc.verdict is QCVerdict.FAIL


def test_work_directory_defaults_to_cwd_and_is_per_task(tmp_path, monkeypatch):
    """Artifacts must be reachable from another node. The adapters used the system temp
    dir, which under Dragon multi-node is local to whichever node produced them."""
    from impress_a.tools._subprocess import workdir_for

    monkeypatch.chdir(tmp_path)

    class Req:
        node_id = "r0001:r0_s0_rfd3_design"
        workdir = None

    a = workdir_for(Req(), "rfd3")
    assert a.is_dir() and tmp_path in a.parents, "must land under the launcher's cwd"
    assert ":" not in a.name, "the run label must be path-safe"

    class Other(Req):
        node_id = "r0002:r0_s0_rfd3_design"

    assert workdir_for(Other(), "rfd3") != a, "concurrent tasks must not share a dir"

    explicit = tmp_path / "shared"
    class Pinned(Req):
        workdir = str(explicit)
    assert explicit in workdir_for(Pinned(), "rfd3").parents


def test_two_campaigns_with_different_roots_do_not_collide(tmp_path):
    """J4's own prescribed test, and the behavioural half of asteer item 151.

    THE NAMES COLLIDE BY CONSTRUCTION, which is why this matters and why the collision was
    systematic rather than unlucky: run labels restart at `r0001` in every process
    (`runtime/executor.py:388`), so `r0003_l0_s1_rfd3_anchored_design` is the name job A and
    job B both produce. The ONLY thing that can separate them is the root, so the root is
    what this pins -- the same node_id under two roots must give two directories, neither
    inside the other.
    """
    from impress_a.tools._subprocess import workdir_for

    a_root, b_root = tmp_path / "job_a", tmp_path / "job_b"

    class Req:
        node_id = "r0003:r0003_l0_s1_rfd3_anchored_design"
        workdir = None

    class A(Req):
        workdir = str(a_root)

    class B(Req):
        workdir = str(b_root)

    a, b = workdir_for(A(), "rfd3"), workdir_for(B(), "rfd3")
    assert a != b, "two jobs' identically-named tasks must not share a directory"
    assert a.name == b.name, "the names SHOULD match -- that is the hazard being contained"
    assert a_root in a.parents and b_root in b.parents
    assert b_root not in a.parents and a_root not in b.parents

    # And the harvest that made this a correctness bug rather than clutter: an adapter globs
    # its own workdir after the run, so a stray file in one must not be visible from the other.
    (a / "backbone_0.pdb").write_text("from the previous job")
    assert not list(b.glob("*.pdb")), (
        "job B can see job A's artifacts, which is how a second job adopts the first's "
        "outputs as its own (item 151)"
    )


def test_the_campaign_hands_its_own_root_to_the_dispatcher():
    """J4 / asteer item 151: a task's workdir is the campaign's, not the process CWD's.

    `workdir_for` falls back to `Path.cwd()` when `TaskRequest.workdir` is None, and the
    executor never passed one -- so under a launcher that does not `cd` into a job-scoped
    directory first, EVERY JOB WROTE INTO THE SAME TASK DIRECTORIES. Measured in job
    24981542: 37 of 37 task directories predated that job and 0 were created by it, with the
    previous job's `backbone_0.pdb` beside this one's `.cif.gz`. Adapters harvest results by
    globbing their own workdir afterwards, so that is a correctness bug and not only clutter.

    Read as source rather than exercised, because the call sits inside `start()` behind a
    live engine. The two halves it rests on are covered behaviourally elsewhere:
    `test_stage_block` drives `StageExecutor(workdir=...)` through to `req.workdir`, and
    `test_work_directory_defaults_to_cwd_and_is_per_task` above pins what `workdir_for` does
    with it. What is left -- and all this guards -- is that the argument is passed at all. It
    was plumbed end to end and simply never supplied.
    """
    import inspect

    from impress_a.runtime.executor import CampaignExecutor

    source = inspect.getsource(CampaignExecutor)
    call = source.split("StageExecutor(", 1)
    assert len(call) == 2, "the executor no longer constructs a StageExecutor"
    head = call[1].split(")", 1)[0]
    assert "workdir=" in head, (
        "CampaignExecutor builds its StageExecutor without a workdir, so every task falls "
        "back to the process CWD and two jobs share one directory tree (item 151)"
    )
    assert "self.root" in head, (
        "the workdir must be the campaign's own root -- the directory ProvenanceLog, "
        "JobLedger and TaskLedger are already given -- and not some other path"
    )


def test_a_campaign_that_never_mentions_replicas_is_not_capped():
    """`replicas` is a cap, so its unset value must mean "no cap" - not 1.

    Defaulting it to 1 silently narrowed every existing campaign to a single lineage
    per experiment, which looks like a policy that stopped exploring.
    """
    from impress_a.cli import load_spec

    spec = load_spec("campaigns/mock-stabilize.yaml")
    assert "replicas" not in pathlib.Path("campaigns/mock-stabilize.yaml").read_text()
    assert spec.replicas == 0, "unset must mean 'the policy decides'"

    smoke = load_spec("campaigns/delta-small-molecule-smoke.yaml")
    assert smoke.replicas == 2, "an explicit width must still bind"


async def test_rfd3_agent_uses_the_real_hydra_contract(reg, tmp_path, monkeypatch):
    """rfd3's real CLI (verified against the installed rfd3.cli:design) takes Hydra
    `key=value` overrides, never `--flag` options - `--config`/`--out` are not real and
    would fail Hydra's override parsing immediately."""
    from impress_a.tools import rfd3_agents
    from impress_a.tools.agent import TaskRequest

    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.chdir(tmp_path)

    captured: dict[str, Any] = {}

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        captured["cmd"], captured["env"] = cmd, env
        return "", ""

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)

    agent = reg.agent_for("rfd3_design")(reg.get("rfd3_design"))
    req = TaskRequest(tool="rfd3_design", node_id="r0001:r0_s0_rfd3_design")
    params = agent.parameterize(TaskRequest(
        tool="rfd3_design", node_id=req.node_id,
        params={"input_spec_path": "/fake/inputs.json", "num_designs": 3,
                "diffusion_steps": 42, "seed": 7}))
    await agent.run(req, params)

    cmd = captured["cmd"]
    # Positions are not asserted: the apptainer flag list is not fixed-width (see the
    # bind test below). What must hold is the order of the three fixed tokens
    # and that every apptainer flag precedes the image.
    assert cmd[0] == "apptainer" and cmd[1] == "exec"
    assert "--nv" in cmd
    sif = cmd.index("/fake/foundry.sif")
    assert cmd[sif + 1:sif + 3] == ["rfd3", "design"], \
        "the image must be the last apptainer argument, followed by the command"
    assert all(a.startswith("-") or a == "exec" or cmd[i - 1].startswith("-")
               for i, a in enumerate(cmd[2:sif], start=2)), \
        "only flags and their values may sit between `exec` and the image"
    overrides = cmd[sif + 3:]
    assert not any(o.startswith(("--config", "--out")) for o in overrides), \
        "these flags do not exist on the real CLI"
    assert "inputs=/fake/inputs.json" in overrides
    assert "skip_existing=False" in overrides
    # False, against the CLI's own default: trajectories were 99.4% of each output dir
    # upstream and nothing here reads them. If this ever flips back, a campaign's
    # footprint goes from ~3.8 GB to ~30 GB with no change in what is measured.
    assert "dump_trajectories=False" in overrides
    assert "prevalidate_inputs=True" in overrides
    assert "diffusion_batch_size=3" in overrides
    assert "inference_sampler.num_timesteps=42" in overrides
    assert "seed=7" in overrides
    assert any(o.startswith("out_dir=") for o in overrides)


async def test_rfd3_resolves_a_relative_design_input_against_its_spec(reg, monkeypatch, tmp_path):
    """The checked-in ALR spec names its scaffold relative to itself. rfd3 runs from the job
    directory, so the agent hands it a resolved copy in the task workdir; the original file
    is not touched."""
    import json

    from impress_a.tools import rfd3_agents
    from impress_a.tools.agent import TaskRequest

    data = tmp_path / "campaigns" / "data"
    data.mkdir(parents=True)
    spec_file = data / "inputs.json"
    spec_file.write_text(json.dumps({"partial": {"input": "pdbs/x.pdb", "length": "70-170"}}))
    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.setenv("WORK_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    captured: dict[str, Any] = {}

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        captured["cmd"] = cmd
        return "", ""

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)
    agent = reg.agent_for("rfd3_design")(reg.get("rfd3_design"))
    req = TaskRequest(tool="rfd3_design", node_id="r0001:r0_s0_rfd3_design",
                      params={"input_spec_path": str(spec_file)})
    await agent.run(req, agent.parameterize(req))

    inputs = next(a for a in captured["cmd"] if a.startswith("inputs="))[len("inputs="):]
    assert inputs != str(spec_file), "a relative input must not reach rfd3 as-is"
    assert json.loads(pathlib.Path(inputs).read_text())["partial"]["input"] == \
        str(data / "pdbs/x.pdb")
    assert json.loads(spec_file.read_text())["partial"]["input"] == "pdbs/x.pdb"


async def test_rfd3_binds_both_trees_into_the_container(reg, monkeypatch, tmp_path):
    """apptainer binds $HOME, /tmp and the CWD - and nothing else.

    Two trees have to reach the container and they are not siblings: `out_dir=` is under
    $WORK_DIR on NVMe, while `inputs=` points into the repo, which stayed on /work/hdd.
    The reference pipeline binds only $WORK_DIR because its checkout moved there too, and
    IMPRESS 3c7c67d is the commit where binding the wrong single tree made every input
    JSON raise FileNotFoundError inside the container. Binding one of ours would
    reproduce that for the other.
    """
    from impress_a.tools import rfd3_agents
    from impress_a.tools.agent import TaskRequest

    work_dir = tmp_path / "nvme"
    repo = tmp_path / "hdd" / "impress_a" / "campaigns"
    repo.mkdir(parents=True)
    (repo / "inputs.json").write_text("{}")
    work_dir.mkdir()

    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.setenv("WORK_DIR", str(work_dir))
    monkeypatch.chdir(work_dir)

    captured: dict[str, Any] = {}

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        captured["cmd"], captured["env"] = cmd, env
        return "", ""

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)

    agent = reg.agent_for("rfd3_design")(reg.get("rfd3_design"))
    req = TaskRequest(tool="rfd3_design", node_id="r0001:r0_s0_rfd3_design")
    params = agent.parameterize(TaskRequest(
        tool="rfd3_design", node_id=req.node_id,
        params={"input_spec_path": str(repo / "inputs.json")}))
    await agent.run(req, params)

    cmd = captured["cmd"]
    bound = {cmd[i + 1].split(":")[0] for i, a in enumerate(cmd) if a == "--bind"}
    assert str(work_dir.resolve()) in bound, "out_dir lives under $WORK_DIR"
    assert str(repo.resolve()) in bound, \
        "the design spec is in the repo, which did NOT move to $WORK_DIR"
    for i, a in enumerate(cmd):
        if a == "--bind":
            host, _, guest = cmd[i + 1].partition(":")
            assert host == guest, "the container path must match the host path"
    assert cmd.index("--bind") < cmd.index("/fake/foundry.sif"), \
        "apptainer flags must precede the image"
    assert "--writable-tmpfs" not in cmd, \
        "deliberately absent - it lets rfd3 exit 0 into a vanishing overlay"

    # A tree already covered by another bind is not bound twice: apptainer accepts it,
    # but a duplicated mount point is the kind of thing that works until it does not.
    assert len(bound) == len([a for a in cmd if a == "--bind"]), "binds must be unique"

    # With no $WORK_DIR set the input tree is still bound - a campaign that is merely
    # misconfigured must not also become unable to read its own input.
    monkeypatch.delenv("WORK_DIR")
    await agent.run(req, params)
    assert str(repo.resolve()) in {
        captured["cmd"][i + 1].split(":")[0]
        for i, a in enumerate(captured["cmd"]) if a == "--bind"}


async def test_rfd3_does_not_leak_this_pythons_packages_into_the_container(
        reg, monkeypatch, tmp_path):
    """apptainer passes the whole environment through and bind-mounts $HOME.

    Without an explicit env the container imports THIS campaign's Python on top of its
    own: `PYTHONPATH` carries the editable install of this repo, and `$HOME`'s user
    site-packages carry a second torch/numpy. The image ships a pinned stack; layering
    another over it is how a container that works interactively fails under a campaign.
    """
    from impress_a.tools import rfd3_agents
    from impress_a.tools.agent import TaskRequest

    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.setenv("PYTHONPATH", "/home/someone/exdrive/rad/impress-a/src")
    monkeypatch.setenv("PYTHONUSERBASE", "/home/someone/.local")
    monkeypatch.setenv("KEEP_ME", "yes")
    monkeypatch.chdir(tmp_path)

    captured: dict[str, Any] = {}

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        captured["env"] = env
        return "", ""

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)

    agent = reg.agent_for("rfd3_design")(reg.get("rfd3_design"))
    req = TaskRequest(tool="rfd3_design", node_id="r0001:r0_s0_rfd3_design")
    params = agent.parameterize(TaskRequest(
        tool="rfd3_design", node_id=req.node_id,
        params={"input_spec_path": "/fake/inputs.json"}))
    await agent.run(req, params)

    env = captured["env"]
    assert env is not None, "no env passed: the container inherits ours wholesale"
    assert "PYTHONPATH" not in env
    assert "PYTHONUSERBASE" not in env
    assert env["PYTHONNOUSERSITE"] == "1", \
        "set, not unset - it is read for presence, so even '0' would disable user site"
    assert env["KEEP_ME"] == "yes", \
        "only the Python-resolution variables are stripped; $FOUNDRY_SIF_PATH, " \
        "$WORK_DIR and the SLURM/CUDA variables must still reach the container"


async def test_ligandmpnn_passes_absolute_checkpoints_and_runs_in_the_checkout(
        reg, monkeypatch, tmp_path):
    """`run.py` defaults both checkpoints to `./model_params/...` - relative to the CWD.

    A campaign's CWD is its own root, not the LigandMPNN checkout, so left implicit every
    invocation fails on a missing checkpoint. This pins both halves of the fix: absolute
    paths, and cwd set to the checkout.
    """
    from impress_a.core.artifacts import ArtifactRef
    from impress_a.tools import ligandmpnn_agents
    from impress_a.tools.agent import TaskRequest

    mpnn = tmp_path / "LigandMPNN"
    (mpnn / "model_params").mkdir(parents=True)
    monkeypatch.setenv("MPNN_DIR", str(mpnn))
    monkeypatch.chdir(tmp_path)

    captured: dict[str, object] = {}

    async def fake_run_cmd(cmd, cwd=None, env=None, timeout_s=None):
        captured["cmd"], captured["cwd"], captured["env"] = cmd, cwd, env
        return "", ""

    monkeypatch.setattr(ligandmpnn_agents, "run_cmd", fake_run_cmd)

    agent = reg.agent_for("ligandmpnn_design")(reg.get("ligandmpnn_design"))
    # Keyed by this tool's own DECLARED input port, with the upstream output port recorded -
    # which is what `exec/dispatch.node_task` builds from the composer's typed wiring. The
    # `dep0` form this replaces was the positional keying that made a two-input node mis-wire.
    req = TaskRequest(
        tool="ligandmpnn_design", node_id="r0001:r0_s1_ligandmpnn_design",
        input_ports={"backbone": "backbone"},
        inputs={"backbone": {"outputs": {
            "backbone": ArtifactRef(type="Backbone", path="/fake/bb.pdb")}}})
    await agent.run(req, agent.parameterize(TaskRequest(tool="ligandmpnn_design")))

    cmd = captured["cmd"]
    for flag, name in (("--checkpoint_ligand_mpnn", "ligandmpnn_v_32_010_25.pt"),
                       ("--checkpoint_path_sc", "ligandmpnn_sc_v_32_002_16.pt")):
        assert flag in cmd, f"{flag} must be explicit - the default is CWD-relative"
        value = cmd[cmd.index(flag) + 1]
        assert value == str(mpnn / "model_params" / name)
        assert pathlib.Path(value).is_absolute()

    assert captured["cwd"] == mpnn, \
        "must run inside the checkout - other relative paths resolve the same way"


def test_ligandmpnn_passes_fixed_residues_through(reg):
    """`--fixed_residues` is a real LigandMPNN flag (confirmed: `run.py --help`) - it must
    only be added when the campaign actually sets one, since an empty string is not a
    valid residue selection."""
    from impress_a.tools.agent import TaskRequest

    agent = reg.agent_for("ligandmpnn_design")(reg.get("ligandmpnn_design"))
    with_residues = agent.parameterize(TaskRequest(
        tool="ligandmpnn_design", params={"fixed_residues": "A16"}))
    assert with_residues["fixed_residues"] == "A16"

    without = agent.parameterize(TaskRequest(tool="ligandmpnn_design", params={}))
    assert without.get("fixed_residues", "") == ""


def test_rosetta_toolkits_accept_a_ligand_params_path(reg):
    """A real ALR-ligand PDB needs `-extra_res_fa <ligand>.params` or pose_from_pdb()
    raises on the unrecognized HETATM residue (confirmed: old IMPRESS's packmin.py,
    fastrelax.py, filter_shape.py all pass this unconditionally)."""
    from impress_a.tools.agent import TaskRequest

    for tool in ("packmin", "fastrelax", "filter_shape"):
        agent = reg.agent_for(tool)(reg.get(tool))
        resolved = agent.parameterize(TaskRequest(
            tool=tool, params={"ligand_params_path": "/fake/ALR.params"}))
        assert resolved["ligand_params_path"] == "/fake/ALR.params"


async def test_boltz_agent_passes_no_kernels(reg, tmp_path, monkeypatch):
    """cuequivariance_ops_torch's fused kernel needs cublasGemmGroupedBatchedEx, absent
    from the nvidia-cublas-cu12 version torch pins - the import fails every time without
    `--no_kernels` (verified, reproduced with no GPU present, in old IMPRESS's boltz.sh)."""
    from impress_a.tools import boltz_agents
    from impress_a.tools.agent import TaskRequest

    monkeypatch.setenv("BOLTZ_CACHE", str(tmp_path / "cache"))
    monkeypatch.chdir(tmp_path)

    pdb = tmp_path / "in.pdb"
    pdb.write_text("ATOM      1  N   ALA A   1      11.104  13.207   2.100  1.00 20.00"
                   "           N\n"
                    "END\n")

    captured: dict[str, list[str]] = {}

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        captured["cmd"], captured["env"] = cmd, env
        return "", ""

    monkeypatch.setattr(boltz_agents, "run_cmd", fake_run_cmd)

    agent = reg.agent_for("boltz_predict")(reg.get("boltz_predict"))
    req = TaskRequest(tool="boltz_predict", input_ports={"structure": "structure"},
                      inputs={"structure": {"outputs": {"structure": str(pdb)}}})
    params = agent.parameterize(TaskRequest(
        tool="boltz_predict", params={"ligand_smiles": "CC(=O)Oc1ccccc1C(=O)O"}))
    await agent.run(req, params)

    assert "--no_kernels" in captured["cmd"]


def test_check_ligand_smiles_catches_the_silent_wrong_answer():
    """An empty ligand_smiles doesn't fail - it silently models no ligand. Backlog A2."""
    from impress_a.cli import _check_ligand_smiles
    from impress_a.core.pareto import Direction, Objective
    from impress_a.manager import CampaignSpec

    base = {"campaign_id": "c", "goal": "g",
           "objectives": [Objective(name="x", direction=Direction.MIN)]}

    blank = CampaignSpec(**base, stages=["boltz_predict"],
                         params={"boltz_predict": {"ligand_smiles": ""}})
    assert _check_ligand_smiles(blank) is not None

    filled = CampaignSpec(**base, stages=["boltz_predict"],
                          params={"boltz_predict": {"ligand_smiles": "CCO"}})
    assert _check_ligand_smiles(filled) is None

    no_boltz = CampaignSpec(**base, stages=["rfd3_design"], params={})
    assert _check_ligand_smiles(no_boltz) is None


def test_the_boltz_cache_guard_serialises_once_then_gets_out_of_the_way(tmp_path):
    """`download_boltz2()` checks the CCD directory's PRESENCE, not its completeness,
    so a second lineage starting mid-extraction reads a half-populated cache and dies
    on `CCD component ... not found!`. Backlog C8, measured upstream.

    The guard must also be a one-time cost: once a run has proven the cache, later
    lineages take the fast path and predict in parallel.
    """
    import os as _os

    from impress_a.tools.boltz_agents import _CACHE_COMPLETE, _claim_cache

    cache = tmp_path / "boltz"
    fd = _claim_cache(cache)
    assert fd is not None, "an unproven cache must be claimed exclusively"
    assert cache.exists(), "and created if absent"
    _os.close(fd)

    # Nothing wrote the marker, so the cache is still unproven - a run that crashed
    # must not leave the next one thinking the extraction completed.
    assert _claim_cache(cache) is not None

    (cache / _CACHE_COMPLETE).write_text("proven\n")
    assert _claim_cache(cache) is None, \
        "a proven cache must not be locked, or replicas would serialise forever"


def test_the_boltz_cache_guard_never_deletes_a_cache_it_cannot_refetch(tmp_path):
    """Where this departs from upstream, deliberately.

    Upstream repairs a partial cache by removing it and re-downloading. Compute nodes
    have no egress - which is why the warm-up runs on a login node at all - so deleting
    a cache that turned out to be fine would end the campaign with no way back. An
    unproven-but-populated cache is left exactly as found; `impress-a preflight` is
    what catches it, on a node that can still repair it.
    """
    import os as _os

    from impress_a.tools.boltz_agents import _claim_cache

    cache = tmp_path / "boltz"
    (cache / "mols").mkdir(parents=True)
    (cache / "mols" / "ALR.pkl").write_text("payload")
    (cache / "boltz2_conf.ckpt").write_text("weights")

    fd = _claim_cache(cache)
    assert fd is not None
    _os.close(fd)

    assert (cache / "mols" / "ALR.pkl").read_text() == "payload"
    assert (cache / "boltz2_conf.ckpt").exists()


@pytest.mark.parametrize("args", [
    (["ligandmpnn", "--pdb", "x.pdb"], 2, "partial out", "Traceback: boom"),
    (["boltz", "predict"], -1, "", "timed out after 60.0s"),
])
def test_subprocess_error_survives_the_worker_boundary(args):
    """Dragon pickles a worker's exception into its results DDict. An exception that
    cannot be unpickled does not surface as FAILED: rhapsody's monitor loop drops the
    completion and the run sits in flight until walltime (job 22536706)."""
    import pickle

    from impress_a.tools._subprocess import SubprocessError

    cloudpickle = pytest.importorskip("cloudpickle")
    err = SubprocessError(*args)
    for dumps, loads in ((pickle.dumps, pickle.loads), (cloudpickle.dumps, cloudpickle.loads)):
        back = loads(dumps(err))
        assert type(back) is SubprocessError
        assert (back.cmd, back.returncode, back.stdout, back.stderr) == args
        assert str(back) == str(err)


async def test_rfd3_never_hands_downstream_a_trajectory(reg, monkeypatch, tmp_path):
    """The out_dir listing from job 22536706, verbatim.

    RFD3 writes its trajectories as `.cif.gz` too and they carry no sidecar JSON, so a
    bare `sorted(glob("*.cif.gz"))[0]` picked `..._denoised_model_0` - a multi-frame
    trajectory, 1.7 MB against the real design's 19 KB - converted it, measured
    `ss_fraction` on the stack and handed it to LigandMPNN as the backbone.

    `dump_trajectories=False` (G3) hides this by never writing those files. That is luck,
    not a fix: this asserts the selection is right even when they are present.
    """
    from impress_a.tools import _pdbtools, rfd3_agents
    from impress_a.tools.agent import TaskRequest

    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.chdir(tmp_path)
    stem = "ALR_binder_design_partial_0"

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        work = pathlib.Path(next(a.split("=", 1)[1] for a in cmd if a.startswith("out_dir=")))
        for name in (f"{stem}_denoised_model_0.cif.gz", f"{stem}_noisy_model_0.cif.gz",
                     f"{stem}_model_0.cif.gz"):
            (work / name).write_bytes(b"x")
        (work / f"{stem}_model_0.json").write_text("{}")
        return "", ""

    converted: dict[str, Any] = {}

    def fake_convert(src, dst):
        converted["src"] = pathlib.Path(src)
        pathlib.Path(dst).write_text("PDB")

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(_pdbtools, "cif_gz_to_pdb", fake_convert)
    monkeypatch.setattr(_pdbtools, "secondary_structure_fraction", lambda p: 0.7)

    agent = reg.agent_for("rfd3_design")(reg.get("rfd3_design"))
    req = TaskRequest(tool="rfd3_design", node_id="r0001:r0_s0_rfd3_design")
    params = agent.parameterize(TaskRequest(
        tool="rfd3_design", node_id=req.node_id,
        params={"input_spec_path": "/fake/inputs.json"}))
    out = await agent.run(req, params)

    assert converted["src"].name == f"{stem}_model_0.cif.gz", \
        "the design is the model with a sidecar JSON, not whatever sorts first"
    assert out["count"] == out["metrics"]["num_models"] == 1, \
        "trajectories are not candidates; counting them would also inflate num_models"


async def test_rfd3_refuses_an_out_dir_it_cannot_identify_a_design_in(reg, monkeypatch,
                                                                     tmp_path):
    """Structures with no metadata beside them. Which one is a design is a guess, and a
    confident guess is the failure mode this project exists to refuse - so this raises
    rather than converting one. An out_dir with no `.cif.gz` at all is a different case:
    that stays the quiet `count: 0` the `output_present` gate is written to catch
    (`tests/empty_out_dir.bad.json`)."""
    from impress_a.tools import rfd3_agents
    from impress_a.tools.agent import TaskRequest

    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.chdir(tmp_path)

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        work = pathlib.Path(next(a.split("=", 1)[1] for a in cmd if a.startswith("out_dir=")))
        (work / "orphan_model_0.cif.gz").write_bytes(b"x")
        return "", ""

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)

    agent = reg.agent_for("rfd3_design")(reg.get("rfd3_design"))
    req = TaskRequest(tool="rfd3_design", node_id="r0001:r0_s0_rfd3_design")
    params = agent.parameterize(TaskRequest(
        tool="rfd3_design", node_id=req.node_id,
        params={"input_spec_path": "/fake/inputs.json"}))

    with pytest.raises(RuntimeError, match="sidecar"):
        await agent.run(req, params)


async def test_ligandmpnn_runs_run_py_through_the_numpy_alias_shim(reg, monkeypatch,
                                                                   tmp_path):
    """`run.py` cannot import under this venv's numpy, so invoking it directly is a bug.

    Job 22669509: LigandMPNN died in its module-level imports, before parsing an argument
    - first on a missing `ml_collections`, then on `np.int`, removed in numpy 1.24. The
    venv carries numpy 2.x because Boltz needs it. The shim restores the aliases and
    hands off via runpy; this pins that the adapter goes through it, and that the
    interpreter is `sys.executable` rather than whatever a Dragon worker's PATH resolves
    `python` to.
    """
    import sys

    from impress_a.core.artifacts import ArtifactRef
    from impress_a.tools import ligandmpnn_agents
    from impress_a.tools.agent import TaskRequest

    mpnn = tmp_path / "LigandMPNN"
    (mpnn / "model_params").mkdir(parents=True)
    monkeypatch.setenv("MPNN_DIR", str(mpnn))
    monkeypatch.chdir(tmp_path)

    captured: dict[str, Any] = {}

    async def fake_run_cmd(cmd, cwd=None, env=None, timeout_s=None):
        captured["cmd"], captured["cwd"], captured["env"] = cmd, cwd, env
        return "", ""

    monkeypatch.setattr(ligandmpnn_agents, "run_cmd", fake_run_cmd)

    agent = reg.agent_for("ligandmpnn_design")(reg.get("ligandmpnn_design"))
    # Keyed by this tool's own DECLARED input port, with the upstream output port recorded -
    # which is what `exec/dispatch.node_task` builds from the composer's typed wiring. The
    # `dep0` form this replaces was the positional keying that made a two-input node mis-wire.
    req = TaskRequest(
        tool="ligandmpnn_design", node_id="r0001:r0_s1_ligandmpnn_design",
        input_ports={"backbone": "backbone"},
        inputs={"backbone": {"outputs": {
            "backbone": ArtifactRef(type="Backbone", path="/fake/bb.pdb")}}})
    await agent.run(req, agent.parameterize(TaskRequest(tool="ligandmpnn_design")))

    cmd = captured["cmd"]
    assert cmd[0] == sys.executable, \
        "PATH happened to be right on job 22669509 because the launcher activates the " \
        "venv; this removes the dependency on that staying true"
    shim = pathlib.Path(cmd[1])
    assert shim.name == "mpnn_run.py" and shim.exists(), \
        "the shim must be written to disk before it can be run"
    text = shim.read_text()
    assert "setattr(np, _alias, _builtin)" in text
    assert "-P" not in cmd, \
        "-P is 3.11+ and this package supports 3.10, where it is a hard Unknown option"
    assert "sys.path[:] = [p for p in sys.path" in text, \
        "so the shim scrubs its own directory itself - CPython otherwise prepends it, " \
        "a LigandMPNN output dir, to sys.path ahead of the stdlib"
    assert cmd[2] == str(mpnn), "the shim takes mpnn_dir as its first argument"
    assert str(mpnn / "run.py") not in cmd, \
        "run.py must never be invoked directly - it cannot import under numpy 2.x"
    assert cmd[3:5] == ["--model_type", "ligand_mpnn"], \
        "everything after the shim's own argument is run.py's argv, unchanged"


def test_the_mpnn_shim_restores_the_aliases_openfold_needs(tmp_path):
    """The shim, run for real against a fake checkout. No torch, no GPU, no LigandMPNN.

    `np.int` and `np.object` are what the vendored openfold actually uses and what numpy
    1.24 removed. `np.bool` is deliberately not forced - numpy 2.x defines it as its own
    bool scalar, which is a valid dtype, and the only `np.bool` site in the checkout is
    off the import path. This also pins the three things a wrapper silently gets wrong:
    argv forwarding, the working directory, and the child's exit code.
    """
    import json
    import subprocess
    import sys

    from impress_a.tools.ligandmpnn_agents import MPNN_SHIM

    mpnn = tmp_path / "LigandMPNN"
    mpnn.mkdir()
    (mpnn / "run.py").write_text(
        "import json, os, sys\n"
        "import numpy as np\n"
        "assert np.int is int, np.int\n"
        "assert np.object is object, np.object\n"
        "assert np.zeros([2, 2], dtype=np.int).dtype == np.int64\n"
        "assert hasattr(np, 'bool'), 'numpy 2 defines this one itself'\n"
        "print(json.dumps({'argv': sys.argv, 'cwd': os.getcwd(), 'path': sys.path}))\n"
        "sys.exit(7)\n")
    shim = tmp_path / "mpnn_run.py"
    shim.write_text(MPNN_SHIM)

    out = subprocess.run([sys.executable, str(shim), str(mpnn), "--seed", "11"],
                         capture_output=True, timeout=120, check=False, cwd=tmp_path)

    assert out.returncode == 7, \
        f"the child's exit code must survive runpy, got {out.returncode}: {out.stderr.decode()}"
    assert not out.stderr, \
        f"probing np.object emits a FutureWarning; stderr is the diagnostic: {out.stderr.decode()}"
    payload = json.loads(out.stdout.decode().strip().splitlines()[-1])
    assert payload["argv"] == [str(mpnn / "run.py"), "--seed", "11"], \
        "run.py must see its own name as argv[0] and nothing of the shim's"
    assert pathlib.Path(payload["cwd"]).resolve() == mpnn.resolve(), \
        "run.py resolves its bundled resources relative to the checkout"
    assert str(tmp_path) not in payload["path"], \
        ("the shim must scrub its own directory off sys.path. CPython prepends it, which "
         "puts a LigandMPNN *output* directory ahead of the stdlib for the whole run - "
         "invisible until something writes a .py-named file in there. `-P` is the "
         "interpreter's own answer to this, but it is 3.11+ and the floor here is 3.10")


def test_the_mpnn_shim_does_not_launder_a_failure(tmp_path):
    """A wrapper is the easiest place to lose the diagnostic G6 just finished restoring.

    Three ways that happens: swallowing the exit code, swallowing the traceback, and
    losing `__file__` so the frames no longer name run.py. The shim's own frames staying
    on top is deliberate - when the shim is the bug, those frames are the evidence.
    """
    import subprocess
    import sys

    from impress_a.tools.ligandmpnn_agents import MPNN_SHIM

    shim = tmp_path / "mpnn_run.py"
    shim.write_text(MPNN_SHIM)

    mpnn = tmp_path / "LigandMPNN"
    mpnn.mkdir()
    (mpnn / "run.py").write_text("raise RuntimeError('boom')\n")
    out = subprocess.run([sys.executable, str(shim), str(mpnn)],
                         capture_output=True, timeout=120, check=False)
    err = out.stderr.decode()
    assert out.returncode != 0, "a raising run.py must not report success"
    assert "boom" in err, "the real exception has to reach SubprocessError's stderr"
    assert "run.py" in err, "runpy must set __file__, or the traceback names no source"

    # argparse exits 2 on a usage error; laundering that into 0 or 1 would mean a
    # malformed invocation reads as something else entirely.
    (mpnn / "run.py").write_text("import sys\nsys.exit(2)\n")
    out = subprocess.run([sys.executable, str(shim), str(mpnn)],
                         capture_output=True, timeout=120, check=False)
    assert out.returncode == 2, f"exit code must pass through runpy, got {out.returncode}"


def test_the_mpnn_shim_says_so_when_mpnn_dir_is_not_a_checkout(tmp_path):
    """Otherwise a mis-set $MPNN_DIR is a bare FileNotFoundError three frames inside
    runpy, which reads like a LigandMPNN bug rather than a configuration one."""
    import subprocess
    import sys

    from impress_a.tools.ligandmpnn_agents import MPNN_SHIM

    shim = tmp_path / "mpnn_run.py"
    shim.write_text(MPNN_SHIM)
    empty = tmp_path / "not-a-checkout"
    empty.mkdir()

    out = subprocess.run([sys.executable, str(shim), str(empty)],
                         capture_output=True, timeout=120, check=False)
    assert out.returncode != 0
    assert "no run.py under" in out.stderr.decode()


def test_ligandmpnn_walltime_covers_the_measured_import_cost(reg):
    """A magic number that is a bug report, per CLAUDE.md - so here is the report.

    Job 22669509: `task.000002` went RUNNING at 23:09:51 and FAILED at 23:14:27. That is
    276s to reach a ModuleNotFoundError in run.py's module-level imports, before a single
    tensor was allocated - ~280s of it `import torch` paging off Lustre. The old
    `walltime_s: 300` left 24s for the actual work, so the next run would have died as
    `timed out after 300s`: indistinguishable from a hang, and blamed on LigandMPNN.
    """
    spec = reg.get("ligandmpnn_design")
    assert spec.resources.walltime_s >= 900, \
        ("the measured import alone is ~280-360s; anything under 900s is a budget that "
         "cannot cover it plus inference")


@pytest.mark.parametrize("tool,dim,measured_s", [
    ("rfd3_design", "gpu_hours", 145.7),
    ("ligandmpnn_design", "gpu_hours", 18.1),
    ("packmin", "cpu_hours", 15.9),
    ("fastrelax", "cpu_hours", 25.9),
    ("filter_shape", "cpu_hours", 10.2),
    # Job 24469400 (J13), with the affinity head ON and at the spec's own 8 diffusion samples:
    # 110.2s, against 86.9s for the same design with it off. It replaces job 22692304's 57.8s,
    # which measured ONE diffusion sample and so priced a tool this spec no longer describes.
    ("boltz_predict", "gpu_hours", 110.2),
])
def test_cost_models_are_within_an_order_of_magnitude_of_measurement(
        reg, tool, dim, measured_s):
    """A magic number that is a bug report, per CLAUDE.md.

    These were literature guesses, and on job 22675512 the gpu ones summed to 0.65
    against an interlock cap of 0.60 - so the six-stage chain was refused three times
    and the policy truncated `boltz_predict`, the only producer of two of the campaign's
    four objectives, off the end. The run was then incapable of producing a front and
    said so nowhere.

    Job 22684607 measured five; 22692304 added boltz_predict. The bound here is
    deliberately loose in BOTH directions: an estimate feeding a refusal gate should err
    high, but being 50x high is how a budget gate starts refusing work that would have fit.

    It is loose for a second reason. These are single samples and wall time is not
    stable: rfd3_design took 145.7s in 22684607 and 45.0s in 22692304 - same campaign,
    same allocation shape, same parameters, 3.2x apart. A cost model pinned to a fast
    observation starts rejecting graphs the first time a slow one shows up, so the
    declared figures deliberately sit a few multiples above what was measured and this
    test must not tighten toward equality.
    """
    # CPU-HOURS ARE WALL x CORES. This line read `measured_s / 3600` and so carried the same
    # units error as the specs it was checking - which is why it passed while
    # `impress-a validate-tasks` on job 23670171 failed `fastrelax` at measured/declared =
    # 2.38. The executor has always measured the ratio the right way; the spec comments, and
    # this test, were the two places that did not, so they agreed with each other and with
    # nothing that runs. GPU dimensions stay wall-based: the declared figure is device-time,
    # and `cores` is the CPU request.
    spec = reg.get(tool)
    cores = spec.resources.cores if dim == "cpu_hours" else 1
    measured_h = measured_s * cores / 3600
    declared = spec.cost_model.cost[dim]
    assert declared >= measured_h, \
        f"{tool} declares {declared} {dim} but measured {measured_h:.4f} " \
        f"({measured_s}s x {cores} cores) - an estimate below the real cost makes gate 5 " \
        "and the untrusted-pattern cap refuse work that fits"
    assert declared <= measured_h * 10, \
        f"{tool} declares {declared} {dim} against {measured_h:.4f} measured " \
        f"({declared / measured_h:.0f}x). Over-estimating by this much is what got " \
        "boltz_predict dropped in job 22675512"


def test_the_six_stage_chain_fits_the_untrusted_pattern_cap(reg):
    """The whole point of the cost-model correction.

    An untrusted pattern is capped at 10% of available budget (`TrustLedger.
    provisional_budget_fraction`). The smoke campaign budgets 6.0 gpu-h / 10.0 cpu-h, so
    a first run of the full chain has 0.60 / 1.00 to fit inside. It did not, and the
    correction that followed was silently destructive.
    """
    stages = ["rfd3_design", "ligandmpnn_design", "packmin", "fastrelax",
              "filter_shape", "boltz_predict"]
    est: dict[str, float] = {}
    for tool in stages:
        for dim, value in reg.get(tool).cost_model.cost.items():
            est[dim] = est.get(dim, 0.0) + value

    assert est["gpu_hours"] <= 6.0 * 0.10, \
        f"gpu estimate {est['gpu_hours']:.3f} exceeds the 0.600 provisional cap - the " \
        "first run of the full chain would be refused and a stage truncated away"
    assert est["cpu_hours"] <= 10.0 * 0.10, \
        f"cpu estimate {est['cpu_hours']:.3f} exceeds the 1.000 provisional cap"


def test_the_offer_for_the_six_stage_campaign_fits_the_untrusted_pattern_cap(reg, tmp_path):
    """The same arithmetic as the test above, asked of the offer a caller actually reads.

    The test above does the sum by hand and proves the figures are sound. This one proves the
    offer REPORTS that soundness - including the cap itself, which is the number that decided
    job 22675512: the chain's estimate exceeded 10% of available budget, the graph was refused
    three times, and the policy truncated `boltz_predict` - the only producer of two of four
    objectives - off the end. A caller handed this offer can see that before it launches.
    """
    from impress_a.runtime.executor import CampaignSpec
    from impress_a.runtime.offer import offer_for_spec

    spec = CampaignSpec(campaign_id="smoke", goal="bind", objectives=[],
                        stages=list(CHAIN), budget={"gpu_hours": 6.0, "cpu_hours": 10.0},
                        root=str(tmp_path / "runs"))
    offer = offer_for_spec(spec, reg)

    assert offer.chain.trusted is False and offer.chain.cost_cap_fraction == 0.10
    cap = offer.chain.cost_cap_fraction
    for dim in ("gpu_hours", "cpu_hours"):
        allowed = offer.cost[dim].ceiling * cap
        assert offer.cost[dim].expected <= allowed, (
            f"the offer prices one cycle at {offer.cost[dim].expected:.3f} {dim} against a "
            f"provisional cap of {allowed:.3f} - a caller sizing to this offer would be "
            f"refused before a task ran")


def test_the_offered_wall_ceiling_covers_every_measured_task_time(reg, tmp_path):
    """A wall figure below reality makes a caller's proration exceed 100% and cancel us.

    An enclosing campaign manager prorates an unreported spend against the declared wall
    time, so `wall_hours` too SMALL is the dangerous direction - it reads as a workflow over
    its budget rather than one running normally. Checked against the measured per-task
    seconds this file already records, summed along the chain, because that is the closest
    thing to a real campaign's wall time that exists without an allocation.
    """
    from impress_a.runtime.executor import CampaignSpec
    from impress_a.runtime.offer import offer_for_spec

    measured_s = {"rfd3_design": 145.7, "ligandmpnn_design": 18.1, "packmin": 15.9,
                  "fastrelax": 25.9, "filter_shape": 10.2, "boltz_predict": 57.8}
    spec = CampaignSpec(campaign_id="walled", goal="bind", objectives=[],
                        stages=list(CHAIN), max_cycles=1, root=str(tmp_path / "runs"))
    offer = offer_for_spec(spec, reg)

    assert offer.resources.walltime_s_per_cycle >= sum(measured_s.values()), (
        f"one cycle is offered {offer.resources.walltime_s_per_cycle}s against "
        f"{sum(measured_s.values()):.0f}s measured along the chain")
    assert offer.cost["wall_hours"].expected == offer.cost["wall_hours"].ceiling, (
        "wall_hours must not be offered as a range: a caller prorates against the expected "
        "figure, and anything below the ceiling invites a false over-budget cancel")


def test_packmin_does_not_gate_on_a_relaxed_score(reg):
    """Whether a pose blew up is fastrelax's call, made by whether it converges.

    Both bounds packmin ever had were wrong the same way. `max: 0.0` was upstream's
    fastrelax threshold on the wrong stage (job 22684607: +145.3 here, -322.6 from
    fastrelax). `max: 1000.0` replaced it and, as an integrity gate, demoted a trusted
    pattern on its first trip: job 22726105 r0004 scored +1064.5 and relaxed to -336.0.
    Upstream (`small_molecule_binding.py:678`) gates nothing on packmin either.
    """
    def bounds(tool):
        # Keyed by (metric, role), not by metric. One metric now carries two gates with
        # different roles and different bounds - which is decision 0013's whole point - and
        # keying on the metric alone let the acceptance gate shadow the divergence bound this
        # test exists to protect.
        return {(g.params["metric"], g.role): g.params.get("max")
                for g in reg.get(tool).qc_gates if g.id == "metric_in_range"}

    assert not [m for m, _ in bounds("packmin") if m == "total_score"], \
        "a bound inside the normal spread of a pre-relax score carries no information"
    assert any(g.id == "metrics_reported" and "total_score" in g.params["metrics"]
               and g.role == "integrity" for g in reg.get("packmin").qc_gates), \
        "packmin must still REPORT a score - a worker that exits without one has broken"

    relax = bounds("fastrelax")
    assert relax[("total_score", "integrity")] == 0.0
    assert relax[("fa_rep", "integrity")] == 500.0, \
        "fastrelax converging is still the only judgement of an exploded pose, so the WIDE " \
        "divergence bounds must stay integrity whatever the acceptance thresholds are"
    assert relax[("total_score", "acceptance")] == -250.0
    assert relax[("fa_rep", "acceptance")] == 168.0, \
        "this one is no longer upstream's: backlog 160 moved it 100.0 -> 168.0 on 2026-12-06"
    assert relax[("interaction_energy", "acceptance")] == -8.0, \
        "upstream's own calibrated PROD values, as acceptance gates (backlog G4)"


async def test_run_cmd_keeps_what_a_timed_out_process_already_said():
    """A timeout used to raise with "" for both streams.

    Job 22675512's packmin died that way: 300s, an empty work dir, and a message that
    named no cause - indistinguishable from a hang. The workers print phase timings to
    stderr precisely so a kill still leaves evidence, which only works if run_cmd drains
    the pipes instead of discarding them.
    """
    import sys

    from impress_a.tools._subprocess import SubprocessError, run_cmd

    script = ("import sys, time\n"
              "sys.stderr.write('[phase] import pyrosetta  471.0s\\n'); sys.stderr.flush()\n"
              "sys.stdout.write('partial stdout\\n'); sys.stdout.flush()\n"
              "time.sleep(30)\n")
    with pytest.raises(SubprocessError) as exc:
        await run_cmd([sys.executable, "-c", script], timeout_s=2.0)

    err = exc.value
    assert err.returncode == -1
    assert "timed out after 2.0s" in err.stderr
    assert "[phase] import pyrosetta" in err.stderr, \
        "the phase timings are the whole diagnostic; losing them is the old bug"
    assert "partial stdout" in err.stdout


# ---------------------------------------------------------------------------
# The ToolkitView and the model-D Specifier (phase 2 of plans/control-plane-refactor.md).
# ---------------------------------------------------------------------------

def test_a_card_carries_the_cost_terms_its_spec_declares(reg):
    """`burn_rate` and `max_commitment` reach the card, which they did not for a year.

    `card_for` passed both to a `TaskCard` that declared neither field, and pydantic's
    default `extra` is `ignore`, so both were discarded in silence. No shipped spec sets
    either key - which is why nothing broke, and why the behaviour had to be checked against
    a spec written for the purpose rather than against the toolkit on disk.

    `max_commitment` is the one with a consumer waiting: `core/budget.Commitment` states the
    rule `min(goal.budget[d], card.max_commitment[d])`, and until now the right-hand side
    could not be read. `tests/test_layering.py` guards the general case mechanically.
    """
    spec = reg.get("rfd3_design").model_copy(update={
        "cost_model": CostModel(unit="invocation",
                                cost={"gpu_hours": 0.1},
                                burn={"gpu_hours": 0.00003},
                                max_commitment={"gpu_hours": 0.4})})
    card = card_for(spec)
    assert card.declared_cost == {"gpu_hours": 0.1}
    assert card.burn_rate == {"gpu_hours": 0.00003}
    assert card.max_commitment == {"gpu_hours": 0.4}

    # None rather than {} when a spec declares neither, so "not declared" and "declared
    # empty" stay distinguishable to a reader deciding whether a cap exists at all.
    bare = card_for(reg.get("rfd3_design"))
    assert bare.burn_rate is None and bare.max_commitment is None


def test_the_view_exposes_every_declared_parameter_with_its_range(reg):
    """A reasoner given bare tool ids cannot choose, so it guesses - which is backlog H3.

    Every policy emitted params keyed to `mock_generate` and `mock_design`, the composer
    dropped them because no such tool was in the graph, and no policy could vary a real tool's
    parameter at all. The view is what makes that choosable: typed ports, ranges, and the one
    sentence the spec gives about what a parameter trades.
    """
    view = view_of(reg)
    assert set(view.ids) == set(reg.ids())
    for tool_id in view.ids:
        card, spec = view.tools[tool_id], reg.get(tool_id)
        # `operator_only` is the third state: the campaign may declare it, a reasoner may
        # not propose it. It stays in `ToolSpec.parameters`, so gate 3 and the campaign's
        # own `params:` are untouched, and arrives on the card under `frozen`, which is
        # what every reader of the card already honours.
        operator = {n for n, p in spec.parameters.items() if p.operator_only}
        assert set(card.parameters) == set(spec.parameters) - operator, tool_id
        assert set(card.frozen) == set(spec.frozen_parameters) | operator, tool_id
        assert set(card.parameters).isdisjoint(card.frozen), (
            f"{tool_id}: a frozen parameter must not be proposable")
        for name in operator:
            assert card.frozen[name] == spec.parameters[name].operator_only, (
                f"{tool_id}.{name}: a reasoner is told WHY, not just refused")
        for name, p in spec.parameters.items():
            if name in operator:
                continue
            assert card.parameters[name].min == p.min
            assert card.parameters[name].max == p.max
            assert card.parameters[name].trades == p.trades
    assert view.tools["rfd3_design"].parameters["diffusion_steps"].trades, \
        "`trades` is the only prose a reasoner gets about cost; it must survive projection"


def test_the_view_carries_the_skill_documents(reg):
    """`Registry.toolkit_skills()` had no caller at all (backlog H4).

    The guidance written for an agent had therefore never reached one.
    """
    view = view_of(reg)
    toolkits = {reg.get(t).toolkit for t in reg.ids()}
    assert set(view.skills) == {t for t in toolkits if t in reg.skills}
    assert all(view.skills.values()), "an empty skill document is a load error, not a blank"


def test_the_view_narrows_to_the_campaigns_own_stages(reg):
    """A Specifier shown the mock toolkit on a real campaign can propose mocks on a GPU.

    `plans/done/02-real-toolkit.md` records that as the headline bug of that work: the
    documented real run loaded the real toolkits, validated them, and executed mock tools on an
    allocation. Narrowing is the cheap half of preventing it; the `tool_delivery` gate is the
    other.
    """
    view = view_of(reg, CHAIN)
    assert view.ids == sorted(CHAIN)
    assert "mock" not in set(view.skills), "no mock guidance reaches a real campaign's reasoner"


def test_the_view_answers_by_output_type_and_by_metric(reg):
    """The two questions a Planner and a Specifier actually ask."""
    view = view_of(reg, CHAIN)
    assert [t.id for t in view.reporting("complex_plddt")] == ["boltz_predict"]
    assert "rfd3_design" in [t.id for t in view.producers_of(ArtifactType.BACKBONE)]
    # The unification rule applies here exactly as it does in gate 1: a Complex satisfies a
    # Backbone requirement, never the reverse.
    assert view.tools["boltz_predict"].produces(ArtifactType.BACKBONE)
    assert not view.tools["rfd3_design"].produces(ArtifactType.COMPLEX)
    assert view.tools["boltz_predict"].acceptance_metrics == ["complex_plddt", "ligand_iptm"]


def _evidence(view, goal, spec, front=()):
    obs = CampaignObservation(campaign_id="c", cycle=1, goal=goal.text,
                              objectives=goal.objectives, toolkit=view, spec=spec,
                              pareto_front=list(front))
    return SpecEvidence(obs, DataRegistry())


def _real_goal():
    return Goal(text="design a small-molecule binder", objectives=[
        Objective(name="total_score", direction=Direction.MIN),
        Objective(name="shape_complementarity", direction=Direction.MAX, min=0.55),
        Objective(name="complex_plddt", direction=Direction.MAX, min=0.75),
        Objective(name="ligand_iptm", direction=Direction.MAX, min=0.4)])


async def test_the_specifier_gives_an_unbounded_objective_a_measurement_rule(reg):
    """`total_score: minimize` has no finish line, so what the campaign owes it is a number.

    A `metric_in_range` with no range expresses no condition, so using one here would leave an
    objective that can never be satisfied and a Spec that can never complete. `metric_present`
    is the honest requirement: without a measurement the front cannot order anything by it.
    """
    sp = ThresholdSpecifier()
    spec = await sp.initial_spec(_real_goal())
    rules = {o.targets[0]: o.satisfied_when.kind for o in spec.objectives.values()}
    assert rules == {"total_score": "metric_present",
                     "shape_complementarity": "metric_in_range",
                     "complex_plddt": "metric_in_range",
                     "ligand_iptm": "metric_in_range"}
    assert not spec.complete()


async def test_the_specifier_names_an_objective_no_enabled_task_can_produce(reg):
    """Job 22675512, caught at specification instead of never.

    There, a budget correction removed the only producer of two of four objectives; nothing
    noticed, and the admitted graph recorded `rejected: null`. An objective the Toolkit cannot
    report is left OPEN and named, so the coverage gate sees it rather than the campaign
    quietly optimising three quarters of what it was for.
    """
    goal = _real_goal()
    goal.objectives.append(Objective(name="nonexistent_metric", direction=Direction.MAX,
                                     min=1.0))
    sp = ThresholdSpecifier()
    spec = await sp.initial_spec(goal)
    ev = _evidence(view_of(reg, CHAIN), goal, spec)

    bad = sp.unproducible(spec, ev)
    assert [spec.objectives[b].targets for b in bad] == [["nonexistent_metric"]]
    assert await sp.failed(spec, ev) == bad, "unproducible is the one thing retrying cannot fix"
    # And narrowing matters: with boltz dropped, its two objectives become unproducible too.
    ev_narrow = _evidence(view_of(reg, CHAIN[:-1]), goal, spec)
    targets = {spec.objectives[b].targets[0] for b in sp.unproducible(spec, ev_narrow)}
    assert {"complex_plddt", "ligand_iptm"} <= targets


async def test_the_specifier_exploits_by_adding_a_refinement_objective(reg):
    """Exploitation as a Spec change, which is what `parent_node` is for.

    The legacy cascade raised `diffusion_steps` - asking for the same draw again, harder. A
    refinement objective names the design to improve on, which keeps ADR 0004's backtracking
    reachable from the Spec and is the thing phase 8 makes executable by feeding a parent's
    artifacts into a child chain.
    """
    goal = _real_goal()
    sp = ThresholdSpecifier()
    spec = await sp.initial_spec(goal)

    assert (await sp.revise(spec, _evidence(view_of(reg, CHAIN), goal, spec))).is_empty, \
        "with an empty front there is nothing to refine, and inventing work from the absence " \
        "of evidence is not specification"

    node = DesignNode()
    for name, value in (("shape_complementarity", 0.56), ("complex_plddt", 0.95),
                        ("ligand_iptm", 0.9), ("total_score", -300.0)):
        node.properties[name] = Property(name=name, value=value,
                                         source=PropertySource(name="t"))
    ev = _evidence(view_of(reg, CHAIN), goal, spec, front=[node])

    rev = await sp.revise(spec, ev)
    assert len(rev.new_objectives) == 1
    added = rev.new_objectives[0]
    assert added.parent_node == node.id
    assert added.targets == ["shape_complementarity"], (
        "the weakest objective by normalised margin: 0.56 clears 0.55 by 1.8%, where "
        "complex_plddt clears 0.75 by 27%")

    spec.apply(rev)
    assert (await sp.revise(spec, ev)).is_empty, \
        "one open refinement at a time, or the Spec grows without bound and never completes"


async def test_a_refinement_objective_is_not_satisfied_by_its_parents_own_measurement(reg):
    """Bound to NEW evidence, or it satisfies itself the moment it exists.

    `DataRegistry.satisfies` counts hits against everything realized so far, and the parent's
    measurement is by definition already among them - so a default `n=1` rule is met at
    creation. That also defeats the open-refinement cap, because an objective satisfied
    immediately is not an open one, so the next signal adds another and the Spec grows every
    cycle. `n = hits + 1` is what "one MORE design over the threshold" has to mean.
    """
    goal = _real_goal()
    sp = ThresholdSpecifier()
    spec = await sp.initial_spec(goal)

    node = DesignNode()
    for name, value in (("shape_complementarity", 0.56), ("complex_plddt", 0.95),
                        ("ligand_iptm", 0.9), ("total_score", -300.0)):
        node.properties[name] = Property(name=name, value=value,
                                         source=PropertySource(name="t"))
    obs = CampaignObservation(campaign_id="c", cycle=1, goal=goal.text,
                              objectives=goal.objectives, toolkit=view_of(reg, CHAIN),
                              spec=spec, pareto_front=[node])
    # The parent's own numbers are on the record, exactly as they would be in a real campaign.
    data = DataRegistry()
    data.ingest(RunOutcome(run_id="r1", graph_id="g1", state=RunState.DONE, nodes=[node.id],
                           tasks=[TaskOutcome(task_id="t1", tool="filter_shape",
                                              metrics={"shape_complementarity": 0.56})]))
    ev = SpecEvidence(obs, data)

    rev = await sp.revise(spec, ev)
    added = rev.new_objectives[0]
    assert added.satisfied_when.n == 2, (
        "one existing hit, so satisfaction needs a second - otherwise the objective is met "
        "before any new work runs")
    spec.apply(rev)
    assert not data.satisfies(added.satisfied_when), \
        "the parent's measurement alone must not satisfy a refinement of it"
    assert [o.id for o in spec.open_objectives() if o.parent_node] == [added.id], \
        "and it stays OPEN, so the one-at-a-time cap actually binds"


# ---------------------------------------------------------------------------
# Ensemble selection (phase 8 of plans/control-plane-refactor.md).
# ---------------------------------------------------------------------------

def test_the_mpnn_parser_reads_every_candidate_not_the_first():
    """Real LigandMPNN writes every candidate for a design into ONE file.

    So a parser that stops at the first header reads one candidate out of `num_seqs` and the
    rest are computed, charged for and discarded. The reference pipeline recorded exactly this:
    `analysis_sequence` "silently never compared MPNN candidates against each other", and
    fixing it there is what made `mpnn_ensemble_size` mean anything.
    """
    text = (">design, id=1, overall_confidence=0.5100, ligand_confidence=0.4000\nMKT\n"
            ">design, id=2, overall_confidence=0.8200, ligand_confidence=0.7100\nMKV\n"
            ">design, id=3, overall_confidence=0.6300, ligand_confidence=0.5500\nMKW\n")
    every = _parse_all_confidences(text)
    assert [c["overall_confidence"] for c in every] == [0.51, 0.82, 0.63]
    assert _parse_confidence(text)["overall_confidence"] == 0.82, \
        "the BEST candidate, not the first - 0.82 is what the acceptance gate reads"


def test_an_unreadable_header_is_skipped_rather_than_scored_zero():
    """A parser failure must not be indistinguishable from a genuinely bad design.

    Omitted, the integrity gate `metrics_reported` catches it; reported as 0.0 it reads as a
    weak design and an acceptance gate takes the blame for a broken tool (decision 0013).
    """
    text = (">design, id=1, confidence=unparseable\nMKT\n"
            ">design, id=2, overall_confidence=0.7000, ligand_confidence=0.6000\nMKV\n")
    assert len(_parse_all_confidences(text)) == 1
    assert _parse_confidence(text)["overall_confidence"] == 0.7
    assert _parse_confidence(">no confidences here\nMKT\n") == {}


def test_a_member_index_is_absent_rather_than_zero_when_the_name_carries_none():
    """"This is member zero" and "this filename does not say" must not be the same answer.

    Only one of them is safe to pair on, and pairing on the wrong one attributes a confidence
    to another member's structure.
    """
    assert member_index("confidence_abc_model_3.json") == 3
    assert member_index("abc_model_0.pdb") == 0
    assert member_index("backbone_0_packed_1_2.pdb") == 2, "the LAST integer in the stem"
    assert member_index("structure.pdb") is None


def test_pairing_refuses_rather_than_falls_back_to_position():
    """Two independently sorted globs agree only by luck.

    `rfd3_agents` already states the principle for its trajectory bug: a confident guess is
    worse than a loud failure. A caller that gets `None` here must say it could not pair, which
    is what `ensemble_paired: 0` records.
    """
    conf = [Path("confidence_x_model_0.json"), Path("confidence_x_model_1.json")]
    pdbs = [Path("x_model_0.pdb"), Path("x_model_1.pdb")]
    paired = pair_by_index(conf, pdbs)
    assert paired is not None
    assert [(c.name, p.name) for c, p in paired] == [
        ("confidence_x_model_0.json", "x_model_0.pdb"),
        ("confidence_x_model_1.json", "x_model_1.pdb")]

    # Counts differ, indices differ, or a name carries no index: all unpairable.
    assert pair_by_index(conf, pdbs[:1]) is None
    assert pair_by_index(conf, [Path("x_model_0.pdb"), Path("x_model_7.pdb")]) is None
    assert pair_by_index(conf, [Path("a.pdb"), Path("b.pdb")]) is None


def test_select_best_skips_a_member_whose_metric_cannot_be_read():
    """The same rule the gates use: an unreadable value is an omission, not a zero."""
    members = [{"plddt": None}, {"plddt": 0.4}, {}, {"plddt": 0.9}, {"plddt": 0.6}]
    chosen = select_best(members, lambda m: m.get("plddt"))
    assert chosen == (3, {"plddt": 0.9})
    assert select_best(members, lambda m: m.get("plddt"), higher_is_better=False) \
        == (1, {"plddt": 0.4})
    assert select_best([{}, {"plddt": None}], lambda m: m.get("plddt")) is None


def test_mpnn_prefers_one_wide_batch_over_several_narrow_ones(reg):
    """The one place the preference is mechanical rather than a comment.

    `--batch_size` is candidates per forward pass and `--number_of_batches` is passes, so the
    old form - batches set to `num_seqs` with `--batch_size` left at its default of 1 - asked
    for N sequential batches of one. For a model tuned for batched output that is the worse of
    the two options: linear in N where a single wide batch is close to sublinear.
    """
    spec = reg.get("ligandmpnn_design")
    assert spec.parameters["batch_size"].default == 8
    assert spec.parameters["number_of_batches"].default == 1
    # And the declared sampling must be reachable: a width the spec forbids is a width the
    # Planner cannot ask for.
    assert spec.parameters["batch_size"].max >= 8


def test_the_sampled_tools_declare_what_the_adapter_reports(reg):
    """`ensemble_size`/`ensemble_paired` come from the adapter, not the tool - and must still
    be declared, or a reasoner cannot see that the campaign is measuring them."""
    for tool in ("ligandmpnn_design", "boltz_predict"):
        declared = set(reg.get(tool).metrics)
        assert {"ensemble_size", "ensemble_paired"} <= declared, tool


def test_rfd3_sampling_stays_at_one_with_its_reason_recorded(reg):
    """The honest exception: rfd3's adapter still keeps `cif_models[0]`.

    Selecting among its designs needs the sidecar `*_model_*.json`'s metric names confirmed
    against a real out_dir, which is backlog G2's remaining half. Raising it before that pays N
    times for one design - which is precisely what the comment there used to describe as a
    design principle.
    """
    assert reg.get("rfd3_design").parameters["num_designs"].default == 1
    assert reg.get("boltz_predict").parameters["diffusion_samples"].default == 8, \
        "the tools whose adapters DO select are the ones raised"


# ---------------------------------------------------------------------------
# Model D's Planner half, against the REAL specs. The point of testing it here rather than
# only on mocks is backlog H3: the defect was that no reasoner could vary a real tool's
# parameter, and a planner exercised only against `mock_generate` is exactly how that went
# unnoticed - the shipped policy's hardcoded params named two mock tools and were silently
# dropped on every real campaign.
# ---------------------------------------------------------------------------

def _planning_context(view, goal, spec, stages, front=()):
    obs = CampaignObservation(campaign_id="c", cycle=1, goal=goal.text,
                              objectives=goal.objectives, toolkit=view, spec=spec,
                              stages=list(stages), pareto_front=list(front))
    return PlanningContext(goal, obs)


async def _refined_spec(reg, goal, sp):
    """A Spec mid-campaign: the declared objectives met, one refinement objective open.

    The four declared objectives are closed with an explicit revision rather than through
    `Specifier.satisfied`, which would need a populated `DataRegistry` - this fixture is for
    testing the *Planner*, and the Specifier's satisfaction rules have their own tests above.
    What matters here is the shape of the Spec a Planner is handed on an exploit cycle.
    """
    spec = await sp.initial_spec(goal)
    node = DesignNode()
    for name, value in (("shape_complementarity", 0.56), ("complex_plddt", 0.95),
                        ("ligand_iptm", 0.9), ("total_score", -300.0)):
        node.properties[name] = Property(name=name, value=value,
                                         source=PropertySource(name="t"))
    ev = _evidence(view_of(reg, CHAIN), goal, spec, front=[node])
    spec.apply(SpecRevision(status_changes={
        oid: ObjectiveStatus.SATISFIED for oid in spec.objectives}))
    spec.apply(await sp.revise(spec, ev))
    return spec, node


async def test_a_planner_can_vary_a_real_tools_parameter(reg):
    """Backlog H3, which blocks any claim about decision quality.

    `ThresholdPolicy` emitted `params={"mock_generate": {...}, "mock_design": {...}}` on every
    arm. Against this chain those keys name tools that are not in the graph, so the composer
    dropped them without a word and no real tool's parameter was ever varied by any reasoner -
    which means the four models differed in no parameter at all, and a comparison between them
    could not have been measuring what it claimed.

    The value has to be real on three counts, so all three are asserted: the tool is one of
    this chain's own, the parameter is one that tool declares, and the number is inside the
    declared range rather than merely different.
    """
    goal, sp = _real_goal(), ThresholdSpecifier()
    spec, node = await _refined_spec(reg, goal, sp)
    planner = ThresholdPlanner(stages=CHAIN)
    stage = await planner.plan(spec, _planning_context(view_of(reg, CHAIN), goal, spec,
                                                       CHAIN, front=[node]))

    varied = {t.tool: t.params for t in stage.runs if t.params}
    assert varied, "the planner varied nothing on a refinement, which is H3 unfixed"
    for tool, params in varied.items():
        assert tool in CHAIN, f"{tool} is not in this campaign's chain"
        declared = reg.get(tool).parameters
        for name, value in params.items():
            assert name in declared, f"{tool}.{name} is not a declared parameter"
            card = declared[name]
            assert card.min is None or value >= card.min, f"{tool}.{name}={value} below min"
            assert card.max is None or value <= card.max, f"{tool}.{name}={value} above max"
            assert value != card.default, f"{tool}.{name} was not actually varied"

    assert "diffusion_steps" in varied.get("rfd3_design", {}), (
        "rfd3's `diffusion_steps` trades 'quality vs wall-clock', which is the refinement "
        "axis this chain offers")


async def test_the_planner_leaves_breadth_and_identity_parameters_alone(reg):
    """Escalating `num_designs` or `seed` would cost GPU-hours or break the lineages.

    `rfd3_design`'s spec says `num_designs` stays at 1 because its adapter still keeps index
    0, so a planner reading "coverage vs GPU-hours" as an improvement axis pays N times for
    one design. `seed` is lineage identity: moving it would break the independence of the
    replicas the arm is being credited for. Both are declared, tunable and in range - so
    nothing but the `trades` sentence distinguishes them from the knob above.
    """
    goal, sp = _real_goal(), ThresholdSpecifier()
    spec, node = await _refined_spec(reg, goal, sp)
    planner = ThresholdPlanner(stages=CHAIN)
    stage = await planner.plan(spec, _planning_context(view_of(reg, CHAIN), goal, spec,
                                                       CHAIN, front=[node]))

    asked = {name for t in stage.runs for name in t.params}
    for forbidden in ("num_designs", "seed", "batch_size", "number_of_batches",
                      "diffusion_samples", "nstruct"):
        assert forbidden not in asked, (
            f"{forbidden} is breadth or identity, not quality - raising it is either an "
            f"N-times bill for one design or a broken replica")


async def test_the_planner_escalates_toward_the_declared_maximum(reg):
    """One step per refinement, not a jump to the limit.

    The declared max is a limit, not a target: arriving there on the first refinement leaves
    nothing to escalate and no record of which step helped. It must also never exceed the
    max, because gate 3 refuses a parameter outside its declared range and a planner whose
    only move is refused has no moves.
    """
    goal, sp = _real_goal(), ThresholdSpecifier()
    spec, node = await _refined_spec(reg, goal, sp)
    planner = ThresholdPlanner(stages=CHAIN)
    ctx = _planning_context(view_of(reg, CHAIN), goal, spec, CHAIN, front=[node])
    card = reg.get("rfd3_design").parameters["diffusion_steps"]

    seen = []
    for _ in range(8):
        stage = await planner.plan(spec, ctx)
        steps = next(t.params["diffusion_steps"] for t in stage.runs
                     if t.tool == "rfd3_design")
        seen.append(steps)
    assert seen == sorted(seen), f"escalation must be monotonic, got {seen}"
    assert seen[0] > card.default and seen[0] < card.max, (
        f"the first step must move off {card.default} without reaching {card.max}: {seen[0]}")
    assert max(seen) == card.max, f"escalation must reach the declared max: {seen}"


async def test_the_planner_wires_the_real_chain_by_declared_port(reg):
    """Typed wiring over the real specs, and the chain in the campaign's own order.

    Nearest-preceding by type is the rule `Composer.compose` applies to a linear chain, so a
    Stage this planner wires explicitly and a chain the composer wires by position describe
    the same graph. Asserted against the real ports because the mock chain is uniform and
    would hide a type error that this one would not.
    """
    goal, sp = _real_goal(), ThresholdSpecifier()
    spec = await sp.initial_spec(goal)
    planner = ThresholdPlanner(stages=CHAIN, base_replicas=1)
    stage = await planner.plan(spec, _planning_context(view_of(reg, CHAIN), goal, spec, CHAIN))

    assert [t.tool for t in stage.runs] == CHAIN, "the campaign's order, not id order"
    for task in stage.runs:
        spec_ = reg.get(task.tool)
        required = {name for name, p in spec_.inputs.items() if p.required}
        assert required <= set(task.inputs), (
            f"{task.tool} left required port(s) {sorted(required - set(task.inputs))} unwired")
        for port, ref in task.inputs.items():
            src_id, out_port = ref.split(".", 1)
            src = next(t for t in stage.runs if t.task_id == src_id)
            want = spec_.inputs[port].type
            assert reg.get(src.tool).outputs[out_port].type.unifies_with(want), (
                f"{task.tool}.{port} wired to {src.tool}.{out_port}, which cannot satisfy "
                f"{want}")


async def test_a_refinement_stage_still_measures_every_campaign_objective(reg):
    """The minimal chain for one objective makes a child nobody can compare.

    Planning only `filter_shape`'s producers for a `shape_complementarity` refinement
    produced a node measured on that alone - incomparable with every design on the front, and
    refused outright by the executor's A8 check, so the refinement was unwinnable from the
    moment it was planned. That is job 22675512's defect reached by the opposite route: there
    a chain was truncated to fit a budget, here it was never built.
    """
    goal, sp = _real_goal(), ThresholdSpecifier()
    spec, node = await _refined_spec(reg, goal, sp)
    ready = spec.ready()
    assert [o.parent_node for o in ready] == [node.id], "precondition: one refinement objective"

    planner = ThresholdPlanner(stages=CHAIN, base_replicas=1)
    stage = await planner.plan(spec, _planning_context(view_of(reg, CHAIN), goal, spec,
                                                       CHAIN, front=[node]))
    assert stage.parent_node == node.id
    reported = {m for t in stage.runs for m in reg.get(t.tool).metrics}
    missing = sorted({o.name for o in goal.objectives} - reported)
    assert missing == [], f"the refinement cannot be ranked on {missing}"


def test_every_real_adapter_recovers_its_inputs_by_port(reg):
    """No adapter may scan the dependency payloads for an artifact.

    `first_dep_output` searched them for one whose `outputs` happened to contain the name it
    wanted, which is right only while a node has exactly one upstream dependency: with two
    typed inputs it returned whichever came first, and that type-checks at composition and
    mis-wires at runtime. Worse, an adapter asked for an upstream *output* port while
    declaring an *input* port, and the two coincided here by luck - `ligandmpnn_design`
    consumes `backbone` and rfd3 emits `backbone`, so nothing ever disagreed.

    Checked two ways, because the mechanical one alone would pass a scan written by hand:
    every port name an adapter asks `input_path` for must be a port that tool DECLARES, and
    the scanning helper must be gone from the package entirely.
    """
    import ast

    src = pathlib.Path(impress_a_tools_dir())
    offenders, checked = [], 0
    for path in sorted(src.glob("*_agents.py")):
        tree = ast.parse(path.read_text(), filename=str(path))
        declared: set[str] = set()
        for tool_id in reg.ids():
            spec = reg.get(tool_id)
            if spec.entry.rsplit(".", 2)[-2] == path.stem:
                declared |= set(spec.inputs)
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)):
                continue
            if node.func.id == "first_dep_output":
                offenders.append(f"{path.name}:{node.lineno}: still scans")
            if node.func.id == "input_path" and len(node.args) == 2:
                port = node.args[1]
                if isinstance(port, ast.Constant):
                    checked += 1
                    if port.value not in declared:
                        offenders.append(
                            f"{path.name}:{node.lineno}: asks for {port.value!r}, which no "
                            f"tool in this module declares as an input port "
                            f"({sorted(declared)})")
    assert offenders == [], "\n".join(offenders)
    assert checked == 5, f"{checked} port lookups found; the real adapters have five"


def impress_a_tools_dir() -> str:
    import impress_a.tools
    return str(pathlib.Path(impress_a.tools.__file__).parent)


async def test_model_a_also_varies_a_real_tools_parameter(reg):
    """H3 for model A, which had the same defect and a different shape of it.

    `FourNodePolicy` asked for `diffusion_steps: 170` and `temperature: 0.35` keyed to
    `mock_generate` and `mock_design`. Against this chain those keys name nothing in the
    graph, so the composer dropped them silently; and even keyed correctly, 170 is a literal
    that happens to be inside rfd3's declared range and would be a gate-3 rejection on a tool
    whose range is narrower. The planner half asks for the same *fractions* of each tool's own
    declared range, which is the only form in which those numbers survive a chain nobody wrote
    them for.
    """
    goal, sp = _real_goal(), ThresholdSpecifier()
    spec = await sp.initial_spec(goal)
    stage = await AgenticPlanner(stages=CHAIN).plan(
        spec, _planning_context(view_of(reg, CHAIN), goal, spec, CHAIN))

    varied = {t.tool: t.params for t in stage.runs if t.params}
    assert varied, "model A varied nothing on the real chain, which is H3 unfixed for A"
    for tool, params in varied.items():
        assert tool in CHAIN
        for name, value in params.items():
            card = reg.get(tool).parameters[name]
            assert card.min <= value <= card.max, f"{tool}.{name}={value} outside its range"
            assert name not in reg.get(tool).frozen_parameters, \
                f"{tool}.{name} is frozen; gate 3 refuses a graph that proposes it"

    steps = varied["rfd3_design"]["diffusion_steps"]
    assert steps == 169, (
        "FourNodePolicy's exploring 170 as a fraction of the 20-200 range it was written "
        f"against (0.83), rounded to the declared int type; got {steps}")
    assert varied["ligandmpnn_design"]["temperature"] == 0.35


def _without_comments(worker: str) -> str:
    """A worker's code with its comments removed.

    Every rule asserted against a worker's source is about what it DOES, and these workers
    carry comments naming the defect each fix replaced - `jump="1"`, `scores.get("fa_rep",
    0.0)` - so a naive text match trips over the explanation of the thing it is checking for.
    Both of these tests caught their own documentation on the first run.
    """
    return "\n".join(line.split("#", 1)[0] for line in worker.splitlines())


def test_the_fastrelax_worker_computes_interaction_energy_by_selector(reg):
    """Backlog G4's missing metric, and the one choice in it that could be silently wrong.

    `interaction_energy` is the only number this stage reports that measures BINDING rather
    than geometry, and it was not computed at all: a converged, well-packed pose that does not
    bind was indistinguishable from a real binder by anything the campaign measured.

    The port is **selector-based**, matching upstream's own `scripts/fastrelax.py`:
    `ResiduePropertySelector(LIGAND)` against its complement. A chain-based split
    (`jump="1"`, or `chains="A"/"B"`) would be correct only if the ligand were its own chain,
    which is a property of the input rather than of the tool - and wrong silently, by
    measuring the energy between two halves of the protein.

    Asserted against the worker source because pyrosetta is not installed in the local tier
    and the real call needs a pose. That is a weaker test than running it, and it is the part
    that can be checked without hardware: `impress-a validate-tasks` is what proves the
    number arrives.
    """
    from impress_a.tools import rosetta_agents

    worker = _without_comments(rosetta_agents._FASTRELAX_WORKER)
    assert "InteractionEnergyMetric" in worker
    assert "ResiduePropertySelector(ResidueProperty.LIGAND)" in worker, \
        "the selector pair must be upstream's own, not a chain or jump split"
    assert "NotResidueSelector(ligand_sel)" in worker
    assert "jump" not in worker, \
        "a jump-based interface is right only if the ligand is its own chain"
    assert "no LIGAND-property residue in the pose" in worker, \
        "an empty ligand selection must omit the metric, not compute a confident zero"


def test_no_rosetta_metric_is_defaulted_to_zero(reg):
    """`scores.get("fa_rep", 0.0)` reported a fabricated zero for a term Rosetta had not
    computed - and 0.0 is a *passing* fa_rep, so a broken score function read as a perfectly
    packed structure. The invariant is that an adapter omits what it could not read and
    `metrics_reported` turns that into an integrity failure; a default silently converts "the
    tool broke" into "the design is good".
    """
    from impress_a.tools import rosetta_agents

    for name in ("_PACKMIN_WORKER", "_FASTRELAX_WORKER", "_FILTER_SHAPE_WORKER"):
        code = _without_comments(getattr(rosetta_agents, name))
        assert ", 0.0)" not in code, (
            f"{name}: a metric defaulted to 0.0. Omit it instead - the presence gate is what "
            f"catches an unreadable value, and a fabricated zero PASSES a max-bound gate, so "
            f"a broken score function reads as a perfectly packed structure")


def test_every_calibrated_threshold_is_upstreams_prod_value_or_says_why_not(reg):
    """The four numbers, once, with their source - so a later edit has to argue with it.

    Read off `examples/small_molecule_binding/run_small_molecule_binding.py`'s `PROD`
    instance, which has months of multi-node campaigns behind it:
    `fastrelax_max_fa_rep=100.0`, `fastrelax_max_score=-250.0` (data range -193 to -510),
    `fastrelax_max_interact=-8.0` (p75 = -8.8), `interface_min_sc=0.55`,
    `backbone_min_ss_fraction=0.5`, `fold_min_plddt=75.0`.

    **ONE OF THEM IS NO LONGER UPSTREAM'S, AND THIS TEST IS WHERE THAT IS DECLARED.**
    `fastrelax.fa_rep` moved 100.0 -> 168.0 on 2026-12-06 (backlog 160). The guard did its
    job: it is the thing a later edit had to argue with, so the argument is written down
    rather than lost. At 100.0 the gate rejected every design the steered arm had ever
    produced - 80 nodes over five jobs, 0 `pass`, fa_rep 140.2 to 198.7 - and `tree.live()`
    drops a FAIL, so nothing was ever selectable to label. 168.0 is the first whole number not
    tighter than those designs' median of 167.0006, which is the rule the user set. The test
    name changed with the fact: five of the six still match PROD and the sixth says why not.

    `fold_min_plddt` is the one that needs its rescale stated: it is a 0-100 figure upstream
    and `complex_plddt` here is the 0-1 one, so 75.0 becomes 0.75. And `fold_min_ligand_iptm`
    is **None** in PROD - upstream leaves that gate off - so this project is stricter than the
    reference on exactly one axis, which every T3 figure has to say.
    """
    def acceptance(tool, metric):
        for g in reg.get(tool).qc_gates:
            if (g.role == "acceptance" and g.id == "metric_in_range"
                    and g.params.get("metric") == metric):
                return g.params.get("min"), g.params.get("max")
        raise AssertionError(f"no acceptance gate on {tool}.{metric}")

    assert acceptance("fastrelax", "fa_rep") == (None, 168.0), \
        "backlog 160, 2026-12-06: no tighter than the observed designs' median of 167.0006"
    assert acceptance("fastrelax", "total_score") == (None, -250.0)
    assert acceptance("fastrelax", "interaction_energy") == (None, -8.0)
    assert acceptance("filter_shape", "shape_complementarity")[0] == 0.55
    assert acceptance("rfd3_design", "ss_fraction")[0] == 0.5
    assert acceptance("boltz_predict", "complex_plddt") == (0.75, 1.0), \
        "PROD's fold_min_plddt is 75.0 on a 0-100 scale; complex_plddt is the 0-1 one"
    assert acceptance("boltz_predict", "ligand_iptm")[0] == 0.4, \
        "kept, and stricter than PROD, which leaves this gate off entirely"


def test_filter_shape_measures_the_protein_ligand_interface(reg):
    """Backlog G5: `jump="1"` measures whatever jump 1 happens to be.

    If the ligand is not across jump 1 the number is not wrong in any visible way - it is a
    shape complementarity between two parts of the protein, in exactly the range a real
    interface produces. Upstream splits by chain instead, which is right only when the ligand
    is its own chain, and that is a property of the input rather than of the tool. So the pair
    is the ligand residue PROPERTY against its complement, the same pair the interaction
    energy port uses.

    Asserted against the worker source, like the interaction-energy port and for the same
    reason: pyrosetta is not in the local tier. `impress-a validate-tasks` is what proves it
    builds.

    **The selectors are built through the Python API now, not a RosettaScripts XML string.**
    The XML was rejected outright by the PyRosetta build on Delta - `Element
    'ResidueProperty': This element is not expected` - so `filter_shape` ran 0 of 1 rows on
    job 23670171 and the chain stopped there with `boltz_predict` never reached. The old
    version of this test asserted the XML spelling, which is the one thing it could check and
    was never evidence that the schema would accept it; the previous docstring said as much
    ("the XML is the one part of this that no local test can exercise"). The Python route has
    no schema in it, and it is the same pair of calls the interaction-energy port already
    makes, so the two ports agree by construction instead of by two spellings kept in step.
    Confirmed against job 23670171's own relaxed pose: 1 ligand residue, SC = 0.612.
    """
    from impress_a.tools import rosetta_agents

    worker = rosetta_agents._FILTER_SHAPE_WORKER
    code = _without_comments(worker)
    assert 'jump="1"' not in code, "the interface must not be chosen by jump number"
    assert 'chains="A"' not in code, "nor by chain letter - that is the input's business"
    assert "XmlObjects" not in code, (
        "the RosettaScripts schema rejected this build's selector names; building the filter "
        "in Python removes the schema from the path")
    assert "ResiduePropertySelector(_ResidueProperty.LIGAND)" in code, \
        "the ligand is selected by residue PROPERTY, whatever the chain layout is"
    assert "NotResidueSelector(ligand_sel)" in code, "against its own complement"
    assert "sc_filter.selector1(" in code and "sc_filter.selector2(" in code, \
        "both sides of the interface must be set explicitly"
    assert "sc_filter.quick(False)" in code, \
        "quick mode is a faster, less accurate SC; upstream sets it explicitly and so must we"
    assert "Refusing rather than falling back" in worker, (
        "a fallback to a jump or chain split would keep producing numbers while measuring a "
        "different interface, and nothing downstream could tell")
    assert "sc_selector_mode" in worker, \
        "which interface produced the number must be a reported metric, not a log line"


def test_rfd3_partial_diffusion_would_have_to_drop_length():
    """A guard that abstains today and fires the moment partial diffusion is declared.

    RFD3's `DesignInputSpecification` validator rejects `length` outright whenever
    `partial.input`/`partial_t` are set - length is inferred from the input structure in that
    mode (`ValidationError: ... Length argument must not be provided during partial
    diffusion`). The committed `ALR_binder_design.json` carries BOTH `partial.input` and
    `"length": "70-170"`, and that is correct today only because `rfd3_design` declares no
    `partial_t` and no input port, so partial diffusion cannot be requested.

    The sibling example paid for this: job `21928556`, 3 of 3 pipelines that reached guided
    feedback crashed on their first attempt, fixed with `partial.pop('length', None)`. Our
    `_inputs_with_absolute_paths` rewrites `input` paths and nothing else, so it would carry
    `length` straight through. Backlog C8.

    So this does not assert the fix exists - it asserts that the day someone declares
    `partial_t`, they cannot also leave `length` in place unnoticed.
    """
    import json as _json

    spec_yaml = pathlib.Path("toolkits/rfd3/tools/rfd3_design/spec.yaml").read_text()
    declares_partial = "partial_t" in spec_yaml

    base = pathlib.Path("campaigns/data/alr/ALR_binder_design.json")
    carries_length = any(
        isinstance(entry, dict) and "length" in entry
        for entry in _json.loads(base.read_text()).values())

    if not declares_partial:
        # The abstaining branch, pinned so it cannot quietly become vacuous: `length` is the
        # from-scratch contig and must stay, because from-scratch is the only mode there is.
        assert carries_length, (
            f"{base} no longer carries `length`, and nothing declares `partial_t` - so "
            f"from-scratch diffusion has lost its contig. If partial diffusion was just "
            f"added, this test's other branch is the one to read")
        return

    source = pathlib.Path("src/impress_a/tools/rfd3_agents.py").read_text()
    assert not carries_length or 'pop("length"' in source or "pop('length'" in source, (
        "rfd3_design now declares `partial_t`, so partial diffusion is reachable, and "
        f"{base} still carries `length` - RFD3's validator rejects that combination and every "
        "guided run would fail its input validation. Drop `length` when writing the guided "
        "spec, as examples/small_molecule_binding's _write_guided_rfd3_json does (backlog C8)")


def test_the_rfd3_sidecar_metrics_come_from_the_shape_rfd3_actually_writes(tmp_path):
    """Every declared metric must be readable from a real `*_model_*.json`, at its real depth.

    The spec declared `ca_deviation` and `ligand_clashes` with the key names GUESSED, and said
    so: "the key names are inferred rather than observed ... the gates land when one real
    out_dir confirms the names". Job 23670171 is that out_dir, and it failed the
    `metrics_declared_and_finite` integrity row on exactly those two - while `helix_fraction`
    and `sheet_fraction`, guessed in the same breath, came back fine.

    What the file actually holds, inside one top-level `metrics` object:

        max_ca_deviation            the name was wrong - it is a MAX, not a mean
        n_clashing.ligand_clashes   the name was right, the SPELLING wrong
        helix_fraction              guessed right
        sheet_fraction              guessed right

    **The dot in `n_clashing.ligand_clashes` is part of the key, not a path.** `metrics` is
    flat; there is no `n_clashing` object. That was misread once in the other direction, and
    the fixture below is written from `list(metrics)` on the real file precisely so the
    distinction is pinned: a test built from a nested fixture would pass against a lookup
    that descends and fail against the file that exists.
    """
    import gzip

    from impress_a.tools.rfd3_agents import _sidecar_metrics

    cif = tmp_path / "ALR_binder_design_partial_0_model_0.cif.gz"
    cif.write_bytes(gzip.compress(b"# not read by _sidecar_metrics\n"))
    cif.with_name("ALR_binder_design_partial_0_model_0.json").write_text(json.dumps({
        "metrics": {
            "max_ca_deviation": 0.053571462631225586,
            "n_chainbreaks": 0,
            "n_clashing.interresidue_clashes_w_sidechain": 0,
            "n_clashing.interresidue_clashes_w_backbone": 0,
            "n_clashing.ligand_clashes": 0,
            "n_clashing.ligand_min_distance": 2.9610626697540283,
            "helix_fraction": 0.7112676056338029,
            "sheet_fraction": 0.0,
            "num_residues": 142,
        },
        "seed": 1602315461,
    }))

    got = _sidecar_metrics(cif)
    assert got["ca_deviation"] == pytest.approx(0.0536, abs=1e-4), \
        "ca_deviation must be read from `max_ca_deviation`"
    assert got["ligand_clashes"] == 0.0, \
        "`n_clashing.ligand_clashes` is one key with a dot in it, not a nested lookup"
    assert got["helix_fraction"] == pytest.approx(0.7113, abs=1e-4)
    assert got["sheet_fraction"] == 0.0
    # Every metric the spec declares, so the integrity gate that failed on hardware passes.
    assert {"ca_deviation", "ligand_clashes", "helix_fraction", "sheet_fraction"} <= set(got)


# -- the command each tool runs, pinned ---------------------------------------------------
#
# Every real adapter builds its argv in ONE pure function, so the command can be read in one
# place and checked without a binary. `docs/impress-a/reference/invocation.md` step 4 is the
# prose form of the first test here; if a builder changes, that page changes with it.


class _Reads(dict):
    """A params dict that remembers which keys a command builder asked for."""

    def __init__(self, *a: Any, **kw: Any) -> None:
        super().__init__(*a, **kw)
        self.read: set[str] = set()

    def __getitem__(self, key: str) -> Any:
        self.read.add(key)
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        self.read.add(key)
        return super().get(key, default)


def _defaults(reg, tool: str, **over: Any) -> _Reads:
    """Every declared parameter at its spec default - `null` defaults included, so a builder
    that indexes one it should `.get()` is caught here rather than on an allocation."""
    return _Reads({**{k: p.default for k, p in reg.get(tool).parameters.items()}, **over})


def _build(reg, tool: str, **over: Any) -> tuple[_Reads, list[str], Any]:
    """Run `tool`'s command builder(s) on spec defaults: (params, argv, any config body)."""
    from impress_a.tools import boltz_agents, ligandmpnn_agents, rfd3_agents, rosetta_agents

    p = _defaults(reg, tool, **over)
    if tool == "rfd3_design":
        return p, rfd3_agents.rfd3_command(
            p, image="/img/foundry.sif", inputs="/w/inputs.json", out_dir="/w",
            binds=["--bind", "/w:/w"]), None
    if tool == "ligandmpnn_design":
        return p, ligandmpnn_agents.ligandmpnn_command(
            p, python="/venv/bin/python", shim="/w/mpnn_run.py", mpnn_dir="/opt/LigandMPNN",
            backbone="/in/backbone.pdb", out_dir="/w"), None
    if tool == "boltz_predict":
        body = boltz_agents.boltz_input(p, "MKV")
        return p, boltz_agents.boltz_command(
            p, input_yaml="/w/boltz_input.yaml", out_dir="/w/out", cache="/cache"), body
    args = {
        "packmin": lambda: rosetta_agents.packmin_args(p, structure="/in/s.pdb",
                                                       out_pdb="/w/packmin.pdb"),
        "fastrelax": lambda: rosetta_agents.fastrelax_args(p, structure="/in/s.pdb",
                                                           out_pdb="/w/fastrelax.pdb"),
        "filter_shape": lambda: rosetta_agents.filter_shape_args(p, structure="/in/s.pdb"),
    }[tool]()
    return p, rosetta_agents.worker_command("/venv/bin/python", "/w/worker.py", args,
                                            "/w/result.json"), None


def test_the_command_each_real_tool_runs_at_its_spec_defaults(reg):
    """The golden argv, per tool. This is what the system drives, readable without a run."""
    _, rfd3, _ = _build(reg, "rfd3_design")
    assert rfd3 == [
        "apptainer", "exec", "--nv", "--bind", "/w:/w", "/img/foundry.sif",
        "rfd3", "design", "out_dir=/w", "inputs=/w/inputs.json", "skip_existing=False",
        "dump_trajectories=False", "prevalidate_inputs=True", "diffusion_batch_size=1",
        "inference_sampler.num_timesteps=50"]

    _, mpnn, _ = _build(reg, "ligandmpnn_design")
    assert mpnn == [
        "/venv/bin/python", "/w/mpnn_run.py", "/opt/LigandMPNN",
        "--model_type", "ligand_mpnn",
        "--checkpoint_ligand_mpnn", "/opt/LigandMPNN/model_params/ligandmpnn_v_32_010_25.pt",
        "--checkpoint_path_sc", "/opt/LigandMPNN/model_params/ligandmpnn_sc_v_32_002_16.pt",
        "--pdb_path", "/in/backbone.pdb", "--out_folder", "/w",
        "--temperature", "0.2", "--batch_size", "8", "--number_of_batches", "1",
        "--pack_side_chains", "1", "--pack_with_ligand_context", "1",
        "--number_of_packs_per_design", "1"]

    _, boltz, body = _build(reg, "boltz_predict", ligand_smiles="CCO")
    assert boltz == [
        "boltz", "predict", "/w/boltz_input.yaml", "--out_dir", "/w/out", "--cache", "/cache",
        "--devices", "1", "--accelerator", "gpu", "--diffusion_samples", "8",
        "--output_format", "pdb", "--no_kernels"]
    assert body == {"version": 1, "sequences": [
        {"protein": {"id": ["A"], "sequence": "MKV", "msa": "empty"}},
        {"ligand": {"id": ["B"], "smiles": "CCO"}}]}

    worker = ["/venv/bin/python", "/w/worker.py"]
    assert _build(reg, "packmin")[1] == [
        *worker, "/in/s.pdb", "/w/packmin.pdb", "1", "none", "none", "/w/result.json"]
    assert _build(reg, "fastrelax")[1] == [
        *worker, "/in/s.pdb", "/w/fastrelax.pdb", "3", "1", "none", "none", "/w/result.json"]
    assert _build(reg, "filter_shape")[1] == [
        *worker, "/in/s.pdb", "none", "/w/result.json"]


def test_a_seed_and_the_optional_flags_reach_each_command(reg):
    assert "seed=7" in _build(reg, "rfd3_design", seed=7)[1]
    mpnn = _build(reg, "ligandmpnn_design", seed=7, fixed_residues="A16",
                  pack_side_chains=False)[1]
    assert mpnn[-4:] == ["--seed", "7", "--fixed_residues", "A16"]
    assert "--pack_side_chains" not in mpnn
    _, boltz, body = _build(reg, "boltz_predict", seed=7, use_msa_server=True)
    assert boltz[-3:] == ["--seed", "7", "--use_msa_server"]
    assert body["sequences"][0]["protein"]["msa"] == "auto"
    assert _build(reg, "packmin", seed=7, ligand_params_path="/d/ALR.params")[1][-3:-1] == [
        "7", "/d/ALR.params"]


#: Declared parameters that deliberately reach no command builder, each with its reason. An
#: entry here is a decision somebody made; a parameter missing from here AND from its builder
#: is one a planner can move with no effect, which is what this test exists to refuse.
_NOT_IN_THE_COMMAND = {
    ("rfd3_design", "input_spec_path"):
        "reaches the command as `inputs=`, the staged copy `run()` rewrites with absolute paths",
    ("ligandmpnn_design", "num_seqs"):
        "retained so an old campaign still loads; `batch_size` x `number_of_batches` replaced it",
}


#: What a tool must be ASKED for before the optional half of its command builder is reachable at
#: all. `boltz_predict.predict_affinity` gates three parameters and one `properties:` block:
#: with it false the builder never looks at the affinity sampling sizes, so "declared but not
#: read" would be true of a build nobody runs when they want affinity and false of every build
#: that does. The ligand travels with it because an affinity request naming no ligand chain is
#: refused outright - asserted separately, in
#: `test_affinity_without_a_ligand_is_refused_here_not_on_the_gpu`.
_BUILD_ASKING_FOR = {
    "boltz_predict": {"predict_affinity": True, "ligand_smiles": "CCO"},
}


@pytest.mark.parametrize("tool", CHAIN)
def test_every_declared_parameter_reaches_its_command(reg, tool):
    """A parameter the spec declares and the adapter never reads validates, is offered to a
    planner, lands in provenance - and changes nothing. `ligandmpnn_design.num_seqs` was
    exactly that, unnoticed, because nothing compared the two lists."""
    params, _, _ = _build(reg, tool, **_BUILD_ASKING_FOR.get(tool, {}))
    unread = set(reg.get(tool).parameters) - params.read
    exempt = {k for t, k in _NOT_IN_THE_COMMAND if t == tool}
    assert unread == exempt, (
        f"{tool}: declared but not read by its command builder: {sorted(unread - exempt)}; "
        f"exempted but in fact read: {sorted(exempt - unread)}")


# ---------------------------------------------------------------------------
# the refusals every adapter makes and nothing asserted
# ---------------------------------------------------------------------------
#
# Found by the tool-by-tool audit in `docs/impress-a/reference/tool-coverage.md`. Every
# adapter in this package honours the authoring guide's own rule -- "Check environment
# variables first, and raise: a missing variable should name itself, not surface as a tool's
# own confusing failure" -- and **no test asserted a single one of those refusals**. The whole
# suite set the variables and never removed one: before these tests there was exactly one
# `monkeypatch.delenv` in 2,064 lines, and it was for `WORK_DIR` in a different test.
#
# Two reasons that is worth closing rather than noting. A refusal nobody exercises is a
# refusal that can be deleted or weakened by a refactor with every test still green -- and the
# message is the deliverable here, not the exception: these fire on a login node during a dry
# run, where "FOUNDRY_SIF_PATH is not set" ends the investigation and a bare FileNotFoundError
# three frames into a container starts one.

#: tool -> the environment variable its adapter requires, and the text it must name.
_REQUIRED_ENV = [
    ("rfd3_design", "FOUNDRY_SIF_PATH"),
    ("ligandmpnn_design", "MPNN_DIR"),
    ("boltz_predict", "BOLTZ_CACHE"),
]

#: tool -> the input port whose absence its adapter refuses. `rosetta` holds three of them,
#: and all three refuse by the same rule with their own tool id in the message.
_REQUIRED_PORT = [
    ("ligandmpnn_design", "backbone"),
    ("packmin", "structure"),
    ("fastrelax", "structure"),
    ("filter_shape", "structure"),
    ("boltz_predict", "structure"),
]


@pytest.mark.parametrize("tool,var", _REQUIRED_ENV)
async def test_a_missing_environment_variable_names_itself(reg, tmp_path, monkeypatch,
                                                           tool, var):
    """The adapter contract's rule, asserted for the first time.

    The message matters more than the exception: this fires on a login node in a dry run, and
    naming the variable is what makes it a one-line fix rather than an investigation.
    """
    from impress_a.tools.agent import TaskRequest

    monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    agent = reg.agent_for(tool)(reg.get(tool))
    req = TaskRequest(tool=tool, node_id=f"r0001:r0_s0_{tool}")
    with pytest.raises(RuntimeError, match=var):
        await agent.run(req, agent.parameterize(req))


@pytest.mark.parametrize("tool,port", _REQUIRED_PORT)
async def test_an_unwired_required_input_refuses_and_names_the_port(reg, tmp_path,
                                                                    monkeypatch, tool, port):
    """A required input that never arrived must not be read as an empty one.

    `compose/validate.py` waves an unsatisfied required input through for a node with no
    dependencies ("roots may be satisfied from campaign inputs"), so the adapter is the only
    layer that can catch it -- and until now nothing checked that any of the five do.
    """
    from impress_a.tools.agent import TaskRequest

    for var in ("FOUNDRY_SIF_PATH", "MPNN_DIR", "BOLTZ_CACHE"):
        monkeypatch.setenv(var, str(tmp_path / "fake"))
    (tmp_path / "fake").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path)

    agent = reg.agent_for(tool)(reg.get(tool))
    req = TaskRequest(tool=tool, node_id=f"r0001:r0_s0_{tool}")
    with pytest.raises(RuntimeError, match=port):
        await agent.run(req, agent.parameterize(req))


def test_every_adapter_refusal_in_the_package_is_exercised_by_one_of_the_above():
    """The check that keeps the two tests above honest as adapters gain refusals.

    Greps the four adapter modules for `is not set` and `no upstream` refusals and asserts the
    count matches what the parametrised lists cover. A new refusal added without a case here
    fails this rather than sitting unexercised -- which is how the eight above came to exist.
    """
    import pathlib
    import re

    total = 0
    for name in ("rfd3_agents", "ligandmpnn_agents", "boltz_agents", "rosetta_agents"):
        text = pathlib.Path(f"src/impress_a/tools/{name}.py").read_text()
        total += len(re.findall(r'"[^"]*is not set', text))
        total += len(re.findall(r"no upstream '", text))
    assert total == len(_REQUIRED_ENV) + len(_REQUIRED_PORT), (
        f"{total} adapter refusals in the package against "
        f"{len(_REQUIRED_ENV) + len(_REQUIRED_PORT)} covered above: a refusal was added or "
        "removed without a case here. Add it to _REQUIRED_ENV or _REQUIRED_PORT."
    )


# ---------------------------------------------------------------------------
# rfd3_anchored_design -- one invocation, two callers (E3)
# ---------------------------------------------------------------------------


def _alr_anchor():
    """Model A's artifact for this repo's own ligand, through the real builder."""
    from impress_a.tools.asteer_design_agents import anchor_spec_from_params

    params_file = pathlib.Path(__file__).resolve().parents[1] / "campaigns/data/alr/ALR.params"
    if not params_file.exists():
        pytest.skip("this repo's committed ALR params are missing")
    return anchor_spec_from_params(params_file).as_artifact()


async def test_the_anchored_tool_and_the_control_arm_build_the_same_container_call(
        reg, monkeypatch, tmp_path):
    """**The claim this episode is named for, and the only place it can be made.**

    E3's whole argument is "one invocation, two callers": `rfd3_design` and
    `rfd3_anchored_design` differ in WHICH spec they hand the container and in nothing else.
    EI.31 is why that has to stay literally true rather than approximately -- the steered arm
    was once refused by a floor the control arm did not have, and an arm comparison is readable
    only when one thing differs. Two functions that agree today are not one thing.

    So: run both, strip the two arguments that are allowed to differ (`inputs=`, `out_dir=`),
    and require the rest of the argv to be identical token for token.
    """
    import json

    from impress_a.tools import rfd3_agents
    from impress_a.tools.agent import TaskRequest

    data = tmp_path / "campaigns" / "data"
    data.mkdir(parents=True)
    template = data / "ALR_binder_design.json"
    template.write_text(json.dumps(json.loads(
        (pathlib.Path(__file__).resolve().parents[1]
         / "campaigns/data/alr/ALR_binder_design.json").read_text())))

    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.setenv("WORK_DIR", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    seen: list[list[str]] = []

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        seen.append(list(cmd))
        return "", ""

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)

    shared = {"input_spec_path": str(template), "num_designs": 3, "diffusion_steps": 42,
              "seed": 7}
    anchor = _alr_anchor()
    for tool, inputs, ports in (
        ("rfd3_design", {}, {}),
        ("rfd3_anchored_design",
         {"anchor_spec": {"outputs": {"anchor_spec": {"value": anchor}}}},
         {"anchor_spec": "anchor_spec"}),
    ):
        agent = reg.agent_for(tool)(reg.get(tool))
        req = TaskRequest(tool=tool, node_id=f"r0001:r0_s0_{tool}",
                          inputs=inputs, input_ports=ports)
        params = agent.parameterize(TaskRequest(
            tool=tool, node_id=req.node_id, params=dict(shared),
            inputs=inputs, input_ports=ports))
        await agent.run(req, params)

    assert len(seen) == 2
    def skeleton(cmd):
        return [a for a in cmd
                if not a.startswith(("inputs=", "out_dir=", "--bind"))
                and not a.startswith(str(tmp_path))]

    control, anchored = seen
    assert skeleton(control) == skeleton(anchored), (
        "the anchored arm must reach the container through the control arm's own invocation; "
        "every Hydra override, the image and the apptainer flags are shared"
    )
    assert "diffusion_batch_size=3" in anchored and "seed=7" in anchored


async def test_the_anchored_tool_resolves_its_scaffold_against_the_template_not_the_render(
        reg, monkeypatch, tmp_path):
    """**The defect this seam has and `rfd3_design` cannot.**

    The anchored tool hands over a spec RENDERED into the task workdir, and the template's
    `input` is relative to the TEMPLATE's folder. Resolving it against the render's own parent
    -- which is what `_inputs_with_absolute_paths` does by default, correctly, for every other
    caller -- would silently build an absolute path into a scratch directory holding no
    structures, and the failure would surface from inside rfd3 as a missing file rather than as
    anything about the move. The same mistake in the bind is IMPRESS 3c7c67d exactly: the
    container sees nothing and every input JSON raises FileNotFoundError.
    """
    import json

    from impress_a.tools import rfd3_agents
    from impress_a.tools.agent import TaskRequest

    data = tmp_path / "campaigns" / "data" / "alr"
    (data / "input_pdbs").mkdir(parents=True)
    (data / "input_pdbs" / "scaffold-with-ALR.pdb").write_text("ATOM\n")
    template = data / "ALR_binder_design.json"
    template.write_text(json.dumps(json.loads(
        (pathlib.Path(__file__).resolve().parents[1]
         / "campaigns/data/alr/ALR_binder_design.json").read_text())))

    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.setenv("WORK_DIR", str(tmp_path / "nvme"))
    (tmp_path / "nvme").mkdir()
    monkeypatch.chdir(tmp_path / "nvme")

    captured: dict[str, Any] = {}

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        captured["cmd"] = list(cmd)
        return "", ""

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)

    anchor = _alr_anchor()
    wiring = {"inputs": {"anchor_spec": {"outputs": {"anchor_spec": {"value": anchor}}}},
              "input_ports": {"anchor_spec": "anchor_spec"}}
    agent = reg.agent_for("rfd3_anchored_design")(reg.get("rfd3_anchored_design"))
    req = TaskRequest(tool="rfd3_anchored_design", node_id="r0001:r0_s0_anchored", **wiring)
    params = agent.parameterize(TaskRequest(
        tool="rfd3_anchored_design", node_id=req.node_id,
        params={"input_spec_path": str(template)}, **wiring))
    await agent.run(req, params)

    cmd = captured["cmd"]
    staged = next(a for a in cmd if a.startswith("inputs="))[len("inputs="):]
    rendered = json.loads(pathlib.Path(staged).read_text())
    scaffold = rendered["partial"]["input"]
    assert scaffold == str(data / "input_pdbs" / "scaffold-with-ALR.pdb"), scaffold
    assert pathlib.Path(scaffold).exists(), (
        "resolved against the render's own folder, this path would not exist")

    bound = {cmd[i + 1].split(":")[0] for i, a in enumerate(cmd) if a == "--bind"}
    assert str(data.resolve()) in bound, "the structures' tree has to reach the container"

    # The committed target identity is never edited: the render is a new file beside the run.
    assert json.loads(template.read_text())["partial"]["input"] == \
        "input_pdbs/scaffold-with-ALR.pdb"
    assert pathlib.Path(staged).resolve() != template.resolve()


async def test_the_anchored_tool_writes_the_anchor_into_the_spec_the_container_gets(
        reg, monkeypatch, tmp_path):
    """Rendering it is not enough: the rendered file is what has to reach `inputs=`.

    `length` is asserted present on purpose -- this arm renders at `partial_t=None` so that it
    differs from the control arm (912 production draws on this exact template) in the anchor
    and nothing else. See the episode's decision 3 and backlog C8.
    """
    import json

    from impress_a.tools import rfd3_agents
    from impress_a.tools.agent import TaskRequest

    data = tmp_path / "data"
    (data / "input_pdbs").mkdir(parents=True)
    (data / "input_pdbs" / "scaffold-with-ALR.pdb").write_text("ATOM\n")
    template = data / "ALR_binder_design.json"
    source = json.loads((pathlib.Path(__file__).resolve().parents[1]
                         / "campaigns/data/alr/ALR_binder_design.json").read_text())
    template.write_text(json.dumps(source))

    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    monkeypatch.chdir(tmp_path)

    captured: dict[str, Any] = {}

    async def fake_run_cmd(cmd, env=None, timeout_s=None):
        captured["cmd"] = list(cmd)
        return "", ""

    monkeypatch.setattr(rfd3_agents, "run_cmd", fake_run_cmd)

    anchor = _alr_anchor()
    wiring = {"inputs": {"anchor_spec": {"outputs": {"anchor_spec": {"value": anchor}}}},
              "input_ports": {"anchor_spec": "anchor_spec"}}
    agent = reg.agent_for("rfd3_anchored_design")(reg.get("rfd3_anchored_design"))
    req = TaskRequest(tool="rfd3_anchored_design", node_id="r0001:r0_s0_anchored", **wiring)
    params = agent.parameterize(TaskRequest(
        tool="rfd3_anchored_design", node_id=req.node_id,
        params={"input_spec_path": str(template)}, **wiring))
    out = await agent.run(req, params)

    staged = next(a for a in captured["cmd"]
                  if a.startswith("inputs="))[len("inputs="):]
    rendered = json.loads(pathlib.Path(staged).read_text())["partial"]
    engaged = set(anchor["engaged_atoms"])
    written = {n for key in ("select_buried", "select_exposed", "select_partially_buried")
               for n in str((rendered.get(key) or {}).get("A:R") or "").split(",") if n}
    assert engaged <= written, "Model A's instruction has to be IN the file rfd3 is handed"
    assert rendered["length"] == "70-170", (
        "`partial_t` is None here so `length` survives -- the control arm ran 912 draws on "
        "this template with it (job array 24782594)")

    # An out_dir with no models at all is the quiet `count: 0` the `output_present` gate
    # catches, carried through the extraction unchanged.
    assert out["count"] == 0
    assert out["metrics"]["conditioning_applied"] == float(len(engaged))
