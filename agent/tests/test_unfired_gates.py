"""Backlog 108: a gate whose metric was never produced does not fail - it does not exist.

`tools/gates.evaluate` runs a tool's OWN gates over that tool's OWN payload, so a stage that
does not run contributes no gates at all, and `QCReport.verdict` stays at its `PASS` default.
In production, arm B's cycle 19 ran four of a declared six and scored `qc=pass` with
`ss_fraction`, `overall_confidence` and `ligand_confidence` absent. `analysis.tiers` already
scores that lineage **tier 0**; these tests pin the half of the system that disagreed.

The production shape is the regression case: the six stages
`campaigns/delta-small-molecule.yaml:46` declares, against the four `469ab73603b9cc52`
composed.
"""
from __future__ import annotations

import json

import pytest

from impress_a.compose.graph import TaskGraph, TaskNode
from impress_a.compose.interlock import Scrutiny
from impress_a.compose.validate import SiteCaps
from impress_a.core.pareto import Direction, Objective
from impress_a.core.qc import GateOutcome, GateResult, QCReport, QCVerdict
from impress_a.core.types import Pattern
from impress_a.exec.dispatch import ExecutionResults
from impress_a.manager import CampaignSpec
from impress_a.runtime.executor import CampaignExecutor
from impress_a.tools.agent import TaskResult
from impress_a.tools.gates import acceptance_bars_not_run
from impress_a.tools.registry import Registry
from impress_a.tools.spec import GateSpec, ParameterSpec, ToolSpec

#: `campaigns/delta-small-molecule.yaml:46`, verbatim.
DECLARED = ["rfd3_design", "ligandmpnn_design", "packmin", "fastrelax",
            "filter_shape", "boltz_predict"]
#: The sub-chain arm B composed at cycle 19, pattern `469ab73603b9cc52`.
CYCLE_19 = ["packmin", "fastrelax", "filter_shape", "boltz_predict"]
#: What those four reported, which is why nothing noticed: the node had metrics.
MEASURED = {"total_score": -312.0, "fa_rep": 41.0, "interaction_energy": -11.2,
            "shape_complementarity": 0.61, "complex_plddt": 0.81, "ligand_iptm": 0.55}


@pytest.fixture(scope="module")
def reg():
    return Registry().load()


# -- the pure function, over the real specs -----------------------------------------------

def test_the_production_shape_names_both_dropped_stages_and_their_three_bars(reg):
    """The exact finding 108 was opened on, as a test over the shipped specs."""
    absent = [reg.get(t) for t in DECLARED if t not in CYCLE_19]
    assert acceptance_bars_not_run(absent, MEASURED) == {
        "rfd3_design": ["ss_fraction"],
        "ligandmpnn_design": ["ligand_confidence", "overall_confidence"]}


def test_a_full_chain_claims_nothing(reg):
    """Nothing absent, nothing to say - and no cost when the common case runs."""
    assert acceptance_bars_not_run([], MEASURED) == {}


def test_a_bar_whose_metric_arrived_anyway_is_not_a_missing_bar(reg):
    """The claim is that the bar was never FACED. A present metric was faceable.

    Whoever produced it: a chain that measures `ss_fraction` by another route has not
    skipped the question, and warning about it would make this a nuisance rather than a
    diagnostic.
    """
    assert acceptance_bars_not_run([reg.get("rfd3_design")],
                                   {**MEASURED, "ss_fraction": 0.62}) == {}


def test_a_stage_that_gates_nothing_is_not_suspicious(reg):
    """`packmin` declares `total_score` and gates on it for INTEGRITY only.

    This is the vocabulary ruling as a test: an objective-driven Planner choosing a
    sub-chain is correct behaviour, and dropping a stage that holds no design to any bar
    costs the campaign nothing to know.
    """
    assert acceptance_bars_not_run([reg.get("packmin")], {}) == {}


def test_a_conditional_metric_is_never_a_missing_bar():
    """A `metrics_when` metric was never promised unconditionally, so its absence proves
    nothing - `boltz_predict`'s affinity figures are the case that field exists for."""
    spec = ToolSpec(
        id="conditional", toolkit="t", pattern=Pattern.P2,
        metrics=["sometimes"], metrics_when={"sometimes": "ask_for_it"},
        parameters={"ask_for_it": ParameterSpec(type="bool", default=False)},
        qc_gates=[GateSpec(id="metrics_reported", role="integrity",
                           params={"metrics": ["sometimes"]}),
                  GateSpec(id="metric_in_range", role="acceptance",
                           params={"metric": "sometimes", "min": 1.0})])
    assert acceptance_bars_not_run([spec], {}) == {}


def test_no_acceptance_gate_in_the_shipped_toolkits_rides_a_conditional_metric(reg):
    """What the guard above costs today, measured rather than assumed: nothing."""
    riders = [(s.id, m) for s in reg.specs.values() for g in s.qc_gates
              if g.role == "acceptance" and (m := (g.params or {}).get("metric"))
              and m in s.metrics_when]
    assert riders == []


# -- `_absorb`, which is where the verdict moves ------------------------------------------

def _executor(tmp_path, reg, stages=DECLARED):
    spec = CampaignSpec(
        campaign_id="t-108", goal="stabilize", stages=list(stages),
        objectives=[Objective(name="total_score", direction=Direction.MIN)],
        budget={"gpu_hours": 1.0}, site=SiteCaps(gpu_api="cuda", gpus_per_node=1),
        backend="concurrent", backend_config={"workers": 1}, root=str(tmp_path))
    return CampaignExecutor(spec, policy=None, registry=reg)


def _ran(tools, qc=None, metrics=None):
    """One lineage that ran `tools`, with results good enough to absorb."""
    graph, results = TaskGraph(), ExecutionResults(graph_id="g-108")
    for i, tool in enumerate(tools):
        tid = f"r0_s{i}_{tool}"
        graph.add(TaskNode(id=tid, tool=tool, lineage=0))
        results.per_task[tid] = TaskResult(
            tool=tool, metrics=(metrics if metrics is not None else MEASURED) if i == 0 else {},
            qc=qc() if qc else QCReport())
    return graph, results


def _absorb(ex, graph, results):
    nodes = ex._absorb(results, graph, parent=None,
                       scrutiny=Scrutiny(trusted=True, force_dry_run=False,
                                         mark_suspect=False),
                       decision_id="d-108", turn=0)
    assert len(nodes) == 1
    return nodes[0]


def test_a_narrowed_lineage_is_suspect_and_says_which_bars_nobody_judged(tmp_path, reg):
    """108's Q1, as the user answered it: SUSPECT, with the stages and bars named."""
    node = _absorb(_executor(tmp_path, reg), *_ran(CYCLE_19))

    assert node.qc.verdict is QCVerdict.SUSPECT
    not_run = [g for g in node.qc.gates if g.outcome is GateOutcome.NOT_RUN]
    assert {g.gate for g in not_run} == {"metric_in_range[ss_fraction]",
                                         "metric_in_range[overall_confidence]",
                                         "metric_in_range[ligand_confidence]"}
    assert all(g.role == "acceptance" for g in not_run)
    assert {g.detail for g in not_run} == {"rfd3_design not in this lineage",
                                           "ligandmpnn_design not in this lineage"}
    note = "\n".join(node.qc.notes)
    assert "rfd3_design" in note and "ligandmpnn_design" in note
    assert "ss_fraction" in note and "never judged" in note


def test_the_trust_ledger_counts_exactly_what_it_counted_before(tmp_path, reg):
    """`integrity_ok` is what a clean run means to the interlock (decision 0013).

    A skipped stage is not a tool that broke, so a narrowed-but-clean lineage must still
    read clean to the ledger - otherwise this diagnostic would silently cost every
    narrowing pattern its warm-up.
    """
    node = _absorb(_executor(tmp_path, reg), *_ran(CYCLE_19))
    assert node.qc.integrity_ok is True
    assert node.qc.failed() == [], "a bar that never ran is not a failed gate"


def test_a_narrowed_design_stays_rankable_and_carries_its_flag(tmp_path, reg):
    """`eligible_for_front` is `verdict is not FAIL`, and SUSPECT keeps that contract.

    108's Q2 - whether a flagged design also leaves `pareto.feasible` - is deliberately
    NOT answered here and stays the user's: changing it would change what SUSPECT means
    for the trust interlock too, which marks every provisional pattern's results the same
    way. This test pins the behaviour that was NOT changed, so changing it later is a
    decision rather than a drift.
    """
    ex = _executor(tmp_path, reg)
    node = _absorb(ex, *_ran(CYCLE_19))
    assert node.qc.eligible_for_front is True
    assert node in ex.tree.live()


def test_a_full_chain_is_untouched(tmp_path, reg):
    node = _absorb(_executor(tmp_path, reg), *_ran(DECLARED))
    assert node.qc.verdict is QCVerdict.PASS
    assert [g for g in node.qc.gates if g.outcome is GateOutcome.NOT_RUN] == []
    assert node.qc.notes == []


def test_a_campaign_that_declared_no_chain_makes_no_claim(tmp_path, reg):
    """No declared chain, no baseline. Inferring one from whatever ran is how a
    diagnostic starts inventing its own evidence."""
    node = _absorb(_executor(tmp_path, reg, stages=[]), *_ran(CYCLE_19))
    assert node.qc.verdict is QCVerdict.PASS


def test_a_failed_lineage_that_also_narrowed_stays_failed(tmp_path, reg):
    """FAIL is never rankable, and `mark_suspect` must not promote one to merely flagged."""
    def failed():
        return QCReport().add(GateResult(gate="output_present",
                                         outcome=GateOutcome.FAIL, role="integrity"))

    node = _absorb(_executor(tmp_path, reg), *_ran(CYCLE_19, qc=failed))
    assert node.qc.verdict is QCVerdict.FAIL
    assert node.qc.eligible_for_front is False


def test_the_provenance_line_carries_the_bars_nobody_judged(tmp_path, reg):
    """`failed()` reports FAIL rows only, and a bar that never ran is not one - so the
    run's own jsonl would otherwise hold no record of the disagreement (backlog 114)."""
    ex = _executor(tmp_path, reg)
    _absorb(ex, *_ran(CYCLE_19))
    _absorb(ex, *_ran(DECLARED))

    lines = [json.loads(ln) for ln in
             (tmp_path / "t-108" / "provenance" / "results.jsonl").read_text().splitlines()]
    assert len(lines) == 2
    assert lines[0]["not_run"] == {"rfd3_design": ["ss_fraction"],
                                   "ligandmpnn_design": ["ligand_confidence",
                                                         "overall_confidence"]}
    assert lines[0]["qc"] == "suspect"
    assert "not_run" not in lines[1], "a full chain writes no such key"
