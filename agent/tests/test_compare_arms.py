"""The scoring harness, checked before it scores a real run.

Every figure a comparison publishes is exactly the code that must not be wrong, and the
sibling example's harness is the evidence: two of its bugs flattered multi-node arms and
neither was visible in the output. Both are regression tests here.

The fixtures are a synthetic run directory per arm, built from the same provenance shapes the
executor writes, with every published figure asserted against a hand-computed value.
"""
from __future__ import annotations

import json
import math
import re
from datetime import UTC
from pathlib import Path

import pytest

from impress_a.analysis.compare_arms import (
    CO_RESIDENCY_H,
    co_residency,
    compare,
    load_arm,
    mde,
    one_variable_guard,
    score,
)
from impress_a.analysis.tiers import (
    Design,
    cluster,
    holm,
    identity,
    rate_ratio,
    tier_of,
)

CHAIN = ("rfd3_design", "ligandmpnn_design", "packmin", "fastrelax", "filter_shape",
         "boltz_predict")

#: A design that clears every T2 and T3 threshold. Each test perturbs one number.
PASSING = {"ss_fraction": 0.84, "total_score": -318.2, "fa_rep": 92.0,
           "interaction_energy": -14.6, "shape_complementarity": 0.67,
           "complex_plddt": 0.82, "ligand_iptm": 0.61}

#: Job 22692304's real metrics - this project's best run, `6/6 tasks ok`, admitted first
#: attempt with every stage passing its gates. It must land T1 and NOT T2: `fa_rep` 109.4
#: against 100, and `interaction_energy` was never computed at all.
JOB_22692304 = {"ss_fraction": 0.84, "total_score": -272.0, "fa_rep": 109.4,
                "shape_complementarity": 0.591, "complex_plddt": 0.507,
                "ligand_iptm": 0.752}


def _task(run, lineage, tool, metrics=None, qc="pass", started=0.0, finished=1.0,
          cost=None, measured=None, failed_gates=()):
    """One `tasks` provenance line, in the shape `_log_task_telemetry` writes."""
    from datetime import datetime

    def stamp(offset):
        return datetime.fromtimestamp(1_800_000_000 + offset, UTC).isoformat()

    return {"run": run, "cycle": int(run[1:]), "task": f"{run}_{lineage}_{tool}",
            "tool": tool, "lineage": lineage, "metrics": metrics or {}, "qc": qc,
            "failed_gates": list(failed_gates),
            "cost_estimated": cost or {}, "cost_measured": measured or {},
            "started_at": stamp(started), "finished_at": stamp(finished),
            "wall_s": finished - started, "phases": {"run": finished - started}}


def _arm(tmp_path, name, *, designs, nodes=1, elapsed_h=4.0, gpus=4, model="D",
         git_sha="abc123", seed_salt="exp-1", campaign_path="campaigns/arms.yaml",
         prereg_sha="pre1", transitions=(), extra_tasks=(), sacct=True, sequences=None,
         job_id=None, start_epoch=None, sacct_jobs=None):
    """A synthetic arm directory. `designs` is `{(run, lineage): metrics}`.

    `job_id` goes in the manifest **and** in the single `sacct` record, which is the shape
    the launcher writes. `sacct_jobs` replaces the record list outright, for the array case
    where one arm's file holds every task of the array (backlog 109).
    """
    root = tmp_path / name
    (root / "provenance").mkdir(parents=True)
    (root / "jobs").mkdir(parents=True)
    manifest = {"model": model, "nodes": nodes, "gpus_per_node": gpus, "git_sha": git_sha,
                "git_dirty": False, "seed_salt": seed_salt, "campaign_path": campaign_path,
                "prereg_sha": prereg_sha}
    if job_id:
        manifest["job_id"] = str(job_id)
    (root / "manifest.json").write_text(json.dumps(manifest))
    if sacct:
        if sacct_jobs is None:
            record = {"allocation_nodes": nodes,
                      "time": {"elapsed": int(elapsed_h * 3600)}}
            if job_id:
                record["job_id"] = int(job_id)
            if start_epoch:
                record["time"]["start"] = float(start_epoch)
            sacct_jobs = [record]
        (root / "sacct.json").write_text(json.dumps({"jobs": sacct_jobs}))

    rows, ledger = [], []
    for i, ((run, lineage), metrics) in enumerate(sorted(designs.items())):
        for tool in CHAIN:
            rows.append(_task(run, lineage, tool,
                              metrics=metrics if tool == "boltz_predict" else {},
                              started=float(i * 100), finished=float(i * 100 + 60),
                              cost={"gpu_hours": 0.1}, measured={"gpu_hours": 0.03}))
        if sequences and (run, lineage) in sequences:
            fa = root / f"{run}_{lineage}.fa"
            fa.write_text(f">cand, overall_confidence=0.5\n{sequences[(run, lineage)]}\n")
            ledger.append({"job_id": run, "outcome": {
                "run_id": run,
                "tasks": [{"task_id": f"{run}_{lineage}_ligandmpnn_design",
                           "outputs": {"sequences": {"path": str(fa)}}}]}})
    rows.extend(extra_tasks)
    (root / "provenance" / "tasks.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows))
    (root / "provenance" / "transitions.jsonl").write_text(
        "".join(json.dumps(t) + "\n" for t in transitions))
    (root / "jobs" / "ledger.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in ledger))
    return root


# ---------------------------------------------------------------------------
# 1. Every figure against a hand-computed value.
# ---------------------------------------------------------------------------

def test_every_published_figure_matches_a_hand_computed_value(tmp_path):
    """The whole harness on one arm, with each number worked out by hand in the comments."""
    designs = {("r0001", 0): PASSING, ("r0001", 1): PASSING,
               ("r0002", 0): JOB_22692304}
    root = _arm(tmp_path, "D", designs=designs, nodes=1, elapsed_h=4.0, gpus=4,
                sequences={("r0001", 0): "AAAA", ("r0001", 1): "CCCC",
                           ("r0002", 0): "GGGG"})
    f = score(load_arm(root), CHAIN)

    assert f.draws == 3, "three (run, lineage) pairs"
    assert f.t1 == 2, "22692304 never computed interaction_energy, so it is not even T1"
    assert f.exact_sequences == 2, (
        "AAAA and CCCC - the exact count is over the SAME population as the cluster count, "
        "which is what makes it the upper bound of that count. GGGG belongs to the design "
        "that is not even T1, and including it would make the two figures incomparable")
    assert f.t2 == 2 and f.t3 == 2, "the two passing designs clear both tiers"
    assert f.distinct_t2 == 2, "AAAA and CCCC are 0% identical, so two clusters"
    assert f.gpu_hours == 16.0, "1 node x 4 GPUs x 4 h, charging the whole node"
    assert f.gpu_hours_per_t2 == 8.0, "16 GPU-h / 2 distinct designs"
    assert f.t2_per_node_hour == 0.5, "2 designs / (1 node x 4 h)"
    assert f.cost_ratio["boltz_predict.gpu_hours"] == 0.3, "0.03 measured / 0.10 declared"
    assert f.mpnn_per_fold == 1.0, "one MPNN task per fold: no screening, which is the finding"
    assert f.mock_tasks == 0 and f.degraded_events == 0 and f.publishable


# ---------------------------------------------------------------------------
# 2 and 3. The sibling harness's two bugs, as regressions.
# ---------------------------------------------------------------------------

def test_an_arm_is_charged_for_every_node_it_held(tmp_path):
    """The sibling charged every arm for one node, understating a 2-node arm's cost by 2x.

    Always charge the model's node to the experiment. Two arms with IDENTICAL output, one on
    one node and one on two, must differ by exactly 2x in cost per design - and the two-node
    arm must look WORSE, which is the direction the bug reversed.
    """
    designs = {("r0001", 0): PASSING, ("r0001", 1): PASSING}
    seqs = {("r0001", 0): "AAAA", ("r0001", 1): "CCCC"}
    one = score(load_arm(_arm(tmp_path, "one", designs=designs, nodes=1, sequences=seqs)),
                CHAIN)
    two = score(load_arm(_arm(tmp_path, "two", designs=designs, nodes=2, sequences=seqs)),
                CHAIN)

    assert one.distinct_t2 == two.distinct_t2 == 2, "identical science"
    assert two.gpu_hours == 2 * one.gpu_hours
    assert two.gpu_hours_per_t2 == 2 * one.gpu_hours_per_t2, \
        "the arm that used twice the hardware for the same output must read twice the cost"
    assert two.t2_per_node_hour == one.t2_per_node_hour / 2


def test_a_tool_count_is_not_divided_by_a_hardcoded_pipeline_count(tmp_path):
    """The sibling divided rfd3 tasks by a hardcoded 4, reading 126.2/pipeline-h for 15.8.

    Seven rfd3 tasks is seven. Any per-pipeline figure has to come from the run's own width.
    """
    rows = [_task("r0001", i % 2, "rfd3_design") for i in range(7)]
    rows += [_task("r0001", 0, "boltz_predict", metrics=PASSING)]
    root = _arm(tmp_path, "arm", designs={}, extra_tasks=rows)
    arm = load_arm(root)

    rfd3 = sum(1 for r in arm.tasks if r.get("tool") == "rfd3_design")
    assert rfd3 == 7, f"seven tasks must read as seven, got {rfd3}"
    assert score(arm, CHAIN).mpnn_per_fold == 0.0, "no MPNN tasks, one fold: 0.0, not 1/4"


# ---------------------------------------------------------------------------
# 4. Distinctness.
# ---------------------------------------------------------------------------

def test_distinctness_depends_on_theta_and_merges_structurally():
    """G7 measured the over-count this exists to remove: ~3x, from same-seed re-draws.

    At 0.90 two designs differing in one residue of ten are one cluster; at 0.99 they are two.
    And the structural merge collapses a pair the identity test kept apart, which is what
    makes draw-collapse visible rather than counted as yield.
    """
    a = Design(run="r1", lineage=0, sequence="AAAAAAAAAA")
    b = Design(run="r1", lineage=1, sequence="AAAAAAAAAC")      # 90% identical
    assert identity(a.sequence, b.sequence) == 0.9

    assert cluster([a, b], theta=0.90).distinct == 1
    assert cluster([a, b], theta=0.99).distinct == 2

    # Single linkage: a chain of near-identical designs merges even where no single pair
    # would reach the threshold against the first.
    c = Design(run="r1", lineage=2, sequence="AAAAAAAACC")
    assert cluster([a, b, c], theta=0.90).distinct == 1

    # Structural: two unrelated sequences that folded to the same backbone.
    same = [(float(i), 0.0, 0.0) for i in range(8)]
    x = Design(run="r1", lineage=0, sequence="AAAAAAAA", ca=same)
    y = Design(run="r1", lineage=1, sequence="CCCCCCCC", ca=same)
    merged = cluster([x, y], theta=0.99)
    assert merged.distinct == 1, "identical structures are one design"
    assert "ca_rmsd" in merged.criterion, \
        "the criterion must say it merged on RMSD, not on TM - they are not the same measure"
    assert cluster([x, y], theta=0.99, structural=lambda p, q: False).distinct == 2


# ---------------------------------------------------------------------------
# 5. Tier assignment against the project's own best run.
# ---------------------------------------------------------------------------

def test_job_22692304_lands_t1_and_not_t2():
    """This project's best run - `6/6 tasks ok`, every stage passing its gates - is T1.

    `fa_rep` 109.4 against upstream's 100, `complex_plddt` 0.507 against 0.75, and
    `interaction_energy` never computed at all. A harness that scored it T2 would be measuring
    this project's own gates rather than the thresholds the comparison is judged on.
    """
    design = Design(run="r0001", lineage=0, metrics=dict(JOB_22692304), tools=CHAIN)
    assert tier_of(design, CHAIN) == 0, (
        "NOT EVEN T1: `interaction_energy` was computed by nothing, and T1 is 'every tool "
        "ran, no integrity gate failed, every declared metric reported'. Scoring it T1 would "
        "report the chain as plumbed while the metric that measures binding was absent")

    with_energy = Design(run="r0001", lineage=0, tools=CHAIN,
                         metrics={**JOB_22692304, "interaction_energy": -9.0})
    assert tier_of(with_energy, CHAIN) == 1, "T1 now, and fa_rep 109.4 still fails T2"

    fixed = Design(run="r0001", lineage=0, tools=CHAIN,
                   metrics={**JOB_22692304, "interaction_energy": -9.0, "fa_rep": 92.0})
    assert tier_of(fixed, CHAIN) == 2, "T2 now, and T3 needs the fold"
    assert tier_of(Design(run="r", lineage=0, tools=CHAIN, metrics=PASSING), CHAIN) == 3


def test_a_truncated_lineage_cannot_reach_t1(tmp_path):
    """T1 is "every tool ran". A lineage that ran three stages cleanly has not passed T1.

    Job 22675512 is the case: a budget correction truncated the chain, and the three stages
    that did run passed every gate they had.
    """
    short = Design(run="r0001", lineage=0, metrics=PASSING, tools=CHAIN[:3])
    assert tier_of(short, CHAIN) == 0
    assert tier_of(Design(run="r", lineage=0, metrics=PASSING, tools=CHAIN), CHAIN) == 3


# ---------------------------------------------------------------------------
# 6. Censoring.
# ---------------------------------------------------------------------------

def test_time_to_the_tenth_design_is_censored_not_nulled(tmp_path):
    """"No tenth design" and "the tenth arrived instantly" are opposite findings.

    A null or a zero would be read as either, and the pre-registration says the figure is
    reported as `> 3.25 h (censored)`.
    """
    few = {("r0001", i): PASSING for i in range(3)}
    f = score(load_arm(_arm(tmp_path, "few", designs=few,
                            sequences={k: f"{'ACGT'[i % 4] * 8}" for i, k in
                                       enumerate(sorted(few))})), CHAIN)
    assert f.time_to_tenth_h is None
    assert f.censored_at_h == pytest.approx(3.25)

    many = {("r0001", i): PASSING for i in range(12)}
    arm = load_arm(_arm(tmp_path, "many", designs=many,
                        sequences={k: f"{chr(65 + i) * 8}" for i, k in
                                   enumerate(sorted(many))}))
    g = score(arm, CHAIN)
    assert g.distinct_t2 == 12
    assert g.time_to_tenth_h is not None and g.censored_at_h is None


# ---------------------------------------------------------------------------
# 7 and 8. What the harness refuses to publish.
# ---------------------------------------------------------------------------

def test_a_mock_task_stops_the_arm_being_published(tmp_path):
    """A mock chain completes `6/6 tasks ok` with plausible metrics and invented designs.

    `mock_noodle` goes further: it reports a confident `designability` for a structure with no
    secondary structure. So a mock arm does not merely fail to inform - it produces numbers a
    reader would act on, and the harness must not print them as a yield.
    """
    rows = [_task("r0001", 0, "mock_generate", metrics={"designability": 0.9})]
    f = score(load_arm(_arm(tmp_path, "mocky", designs={("r0001", 0): PASSING},
                            extra_tasks=rows)), CHAIN)
    assert f.mock_tasks == 1
    assert not f.publishable
    assert any("MOCK" in n for n in f.notes)


def test_a_degraded_decision_voids_the_arm(tmp_path):
    """A fallen-back arm is byte-for-byte a model-D campaign, and invisible in the log.

    Every degraded path writes one of three events, named the same way on purpose so that one
    query finds them all whatever model made the decision.
    """
    for event in ("oracle_degraded", "reasoner_degraded", "caller_timeout"):
        f = score(load_arm(_arm(tmp_path, f"arm_{event}",
                                designs={("r0001", 0): PASSING},
                                transitions=[{"event": event}])), CHAIN)
        assert f.degraded_events == 1, event
        assert not f.publishable, event
        assert any("degraded" in n for n in f.notes), event


# ---------------------------------------------------------------------------
# 9. A missing input is reported as missing.
# ---------------------------------------------------------------------------

def test_an_unavailable_sacct_is_reported_rather_than_divided_by(tmp_path):
    """The sibling printed "at most nan% of the billed GPU time had a GPU task running".

    It had no `sacct`, divided anyway, and published a `nan` as a finding. A figure that
    depends on an input nobody has is not reported at all, and the note says why.
    """
    f = score(load_arm(_arm(tmp_path, "nosacct", designs={("r0001", 0): PASSING},
                            sacct=False)), CHAIN)
    assert f.gpu_hours is None
    assert f.gpu_hours_per_t2 is None and f.t2_per_node_hour is None
    assert any("allocation unknown" in n for n in f.notes)
    assert not any(isinstance(v, float) and math.isnan(v)
                   for v in (f.gpu_hours, f.gpu_hours_per_t2, f.t2_per_node_hour)
                   if v is not None)


# ---------------------------------------------------------------------------
# 10. The one-variable guard.
# ---------------------------------------------------------------------------

def test_the_comparison_is_refused_when_the_arms_are_not_comparable(tmp_path):
    """Every one of these is held identical by design, so a difference is not a caveat.

    It means the figures measure two things at once - the reasoner and something else - and
    the exit code is what stops a script publishing them anyway.
    """
    designs = {("r0001", 0): PASSING}
    seqs = {("r0001", 0): "AAAA"}
    base = load_arm(_arm(tmp_path, "d", designs=designs, model="D", sequences=seqs))

    for field_, value in (("git_sha", "deadbeef"), ("seed_salt", "other"),
                          ("campaign_path", "campaigns/other.yaml"),
                          ("prereg_sha", "pre2")):
        other = load_arm(_arm(tmp_path, f"a_{field_}", designs=designs, model="A",
                              sequences=seqs, **{field_: value}))
        blocked = one_variable_guard([base, other])
        assert blocked and field_.split("_")[0] in " ".join(blocked).lower(), field_
        assert not compare([base, other], CHAIN).publishable

    clean = load_arm(_arm(tmp_path, "a_ok", designs=designs, model="A", sequences=seqs))
    assert one_variable_guard([base, clean]) == []
    assert compare([base, clean], CHAIN).publishable


def test_a_comparison_without_the_control_is_refused(tmp_path):
    """The control is what every other arm's cost is justified against.

    Three arms and no baseline is three numbers with nothing to compare them to, and A/B/C are
    all more expensive than D by construction.
    """
    designs = {("r0001", 0): PASSING}
    a = load_arm(_arm(tmp_path, "a", designs=designs, model="A",
                      sequences={("r0001", 0): "AAAA"}))
    result = compare([a], CHAIN)
    assert not result.publishable
    assert any("control" in r for r in result.blocked)


# ---------------------------------------------------------------------------
# 11. Robustness and reproducibility.
# ---------------------------------------------------------------------------

def test_a_truncated_ledger_is_survived_and_rescoring_is_byte_identical(tmp_path):
    """A campaign killed by a wall clock leaves a half-written line.

    A harness that raised on it could not score the run that most needs scoring - and a
    rescoring must reproduce the first one exactly, or no published figure can be checked.
    """
    root = _arm(tmp_path, "trunc", designs={("r0001", 0): PASSING, ("r0001", 1): PASSING},
                sequences={("r0001", 0): "AAAA", ("r0001", 1): "CCCC"})
    tasks = root / "provenance" / "tasks.jsonl"
    tasks.write_text(tasks.read_text() + '{"run": "r0002", "tool": "rfd3_desi')

    first = score(load_arm(root), CHAIN)
    second = score(load_arm(root), CHAIN)
    assert first.draws == 2, "the truncated record is skipped, not guessed at"
    assert first == second, "rescoring must be byte-identical"


def test_an_arm_directory_with_nothing_in_it_scores_zero_rather_than_raising(tmp_path):
    """A job that died before writing provenance still has to be reportable."""
    empty = tmp_path / "empty"
    (empty / "provenance").mkdir(parents=True)
    f = score(load_arm(empty), CHAIN)
    assert f.draws == 0 and f.t2 == 0 and f.gpu_hours is None
    assert f.publishable, "nothing ran, which is not the same as something being wrong"


# ---------------------------------------------------------------------------
# 12. The contrast, against hand-computed tables.
# ---------------------------------------------------------------------------

def test_the_poisson_contrast_and_holm_adjustment_are_hand_checkable():
    """No scipy, so the arithmetic is three lines and can be verified on paper.

    10 against 5 over equal exposure: RR = 2.0, se = sqrt(1/10 + 1/5) = 0.5477,
    CI = exp(ln2 +- 1.96 x 0.5477) = (0.684, 5.851), p = 2 x Phi(-1.2656) = 0.2057.
    Holm over three contrasts multiplies the smallest p by 3: 0.617.
    """
    r = rate_ratio("A", 10, 4.0, 5, 4.0)
    assert r.ratio == pytest.approx(2.0)
    assert r.low == pytest.approx(0.6836, abs=1e-3)
    assert r.high == pytest.approx(5.8513, abs=1e-3)
    assert r.p == pytest.approx(0.2057, abs=1e-3)

    adjusted = holm([rate_ratio("A", 10, 4, 5, 4), rate_ratio("B", 6, 4, 5, 4),
                     rate_ratio("C", 5, 4, 5, 4)])
    by_arm = {x.arm: x for x in adjusted}
    assert by_arm["A"].p_holm == pytest.approx(3 * by_arm["A"].p, abs=1e-6)
    assert by_arm["B"].p_holm >= by_arm["A"].p_holm, "Holm's values must be monotone"
    assert by_arm["C"].p_holm == pytest.approx(1.0)


def test_the_decision_rule_needs_the_interval_and_not_just_the_point_estimate():
    """An arm wins iff the Holm-adjusted interval is entirely above 1.3 AND the point
    estimate is at least 1.5. Stated once, applied in one place.

    A point estimate of 3.0 whose interval reaches below 1.3 is what this experiment produces
    at its own counts, and calling that a win is the mistake the pre-registration exists to
    prevent.
    """
    small = rate_ratio("A", 6, 4.0, 2, 4.0)
    assert small.ratio == pytest.approx(3.0)
    assert small.low < 1.3 and not holm([small])[0].wins

    large = rate_ratio("A", 120, 4.0, 40, 4.0)
    assert large.ratio == pytest.approx(3.0)
    assert large.low > 1.3 and holm([large])[0].wins


def test_the_smallest_detectable_difference_is_reported(tmp_path):
    """The design's own analysis says this must be stated, so the harness states it.

    At an expected `C_T2` near 14 the interval spans roughly x/÷ 2.0, so only a >= 2.2x
    difference is detectable here - which is why the honest claim is the interval rather than
    the p-value.
    """
    assert mde([14, 14]) == pytest.approx(2.098, abs=1e-3)
    assert mde([0, 0]) is None, "no counts, no detectable difference"
    assert mde([100, 100]) < mde([14, 14]), "more counts, a smaller detectable difference"


def test_the_report_names_every_arm_and_marks_the_censored_figures(tmp_path):
    """The table is what gets read, so it has to carry the caveats rather than the JSON."""
    designs = {("r0001", 0): PASSING}
    seqs = {("r0001", 0): "AAAA"}
    arms = [load_arm(_arm(tmp_path, "d", designs=designs, model="D", sequences=seqs)),
            load_arm(_arm(tmp_path, "a", designs=designs, model="A", sequences=seqs))]
    text = compare(arms, CHAIN).report()

    assert "cens" in text, "an unreached tenth design must be marked censored in the table"
    assert "rate ratio" in text
    for arm in ("d", "a"):
        assert arm in text


# ---------------------------------------------------------------------------
# The experiment's own artifacts: the specs, the pre-registration, the launcher.
# A defect in any of them costs an allocation to find.
# ---------------------------------------------------------------------------

def test_the_smoke_and_the_arms_spec_differ_only_in_how_long_they_run():
    """"Identical science" has to be checked, not asserted in a comment.

    A smoke that differs in the science proves nothing about the run it is a smoke for - and
    the difference would be invisible, because both would complete and both would produce
    plausible numbers. Only the fields below may differ: how many cycles, what may be spent,
    and the id that keeps the output trees apart.
    """
    import yaml

    repo = Path(__file__).resolve().parents[1]
    arms = yaml.safe_load((repo / "campaigns/delta-small-molecule-arms.yaml").read_text())
    smoke = yaml.safe_load(
        (repo / "campaigns/delta-small-molecule-arms-smoke.yaml").read_text())

    may_differ = {"campaign_id", "max_cycles", "stagnation_limit", "budget"}
    assert set(arms) == set(smoke), (
        f"the two specs declare different keys: {set(arms) ^ set(smoke)}")
    differ = {k for k in arms if arms[k] != smoke[k]}
    assert differ <= may_differ, (
        f"the smoke differs from the arms spec in {sorted(differ - may_differ)}, which is "
        f"science rather than scale - a smoke that differs in the science proves nothing")

    # And the science itself, named rather than left to the set comparison above.
    for key in ("stages", "params", "objectives", "replicas", "concurrency", "site",
                "tool_delivery", "target_front", "goal"):
        assert arms[key] == smoke[key], key


def test_both_arm_specs_declare_what_the_one_variable_guard_needs():
    """An arm whose manifest cannot be compared is an arm that cannot be published.

    `tool_delivery: real` because a mock chain on a GPU allocation produces numbers a reader
    would act on; `target_front: 10` because the default of 3 is a demo's number and would
    stop a campaign asked for ten; `stagnation_limit > max_cycles` because the front will
    likely stay empty and at the shipped limit an arm would end fifteen minutes into four
    hours. Each is in the pre-registration and each is checkable here.
    """
    from impress_a.cli import load_spec

    repo = Path(__file__).resolve().parents[1]
    for name in ("delta-small-molecule-arms", "delta-small-molecule-arms-smoke"):
        spec = load_spec(str(repo / "campaigns" / f"{name}.yaml"))
        assert spec.tool_delivery == "real", name
        assert spec.target_front == 10, name
        assert spec.stagnation_limit > spec.max_cycles, (
            f"{name}: stagnation must not be the stopping rule - it is a dependent variable")
        assert spec.replicas == 4 and spec.concurrency == 1, name
        assert dict(spec.params["fastrelax"]).get("nstruct") == 1, (
            f"{name}: nstruct is 8 SERIAL cpu trajectories, so its declared cost would sit "
            f"below measurement and validate-tasks would fail the Task. Re-derive the cost "
            f"model from a measurement first")
        plddt = next(o for o in spec.objectives if o.name == "complex_plddt")
        assert plddt.min == 0.75, (
            f"{name}: an arm must steer by the threshold it is judged on, or the front's "
            f"feasibility filter is slacker than the acceptance gate")


def test_the_launcher_derives_the_arm_from_the_array_index():
    """One submission, one submit time, one priority - and the arm must not be guessable.

    An index past the end of `IMPRESS_A_ARMS` would silently run the default arm and be
    scored as whichever letter the reader assumed, which is the quietest possible way to
    publish the wrong comparison.
    """
    launcher = (Path(__file__).resolve().parents[1]
                / "scripts/delta_gpu_run.sh").read_text()
    assert "SLURM_ARRAY_TASK_ID" in launcher
    assert 'IMPRESS_A_ARMS="${IMPRESS_A_ARMS:-A,B,C,D}"' in launcher
    assert "array index ${SLURM_ARRAY_TASK_ID} with only" in launcher, \
        "an index past the end must fail rather than fall back to a default arm"
    for recorded in ("prereg_sha", "spec_sha", "seed_salt", "trust_dir", "experiment",
                     "gpus_per_node", "array_task"):
        assert recorded in launcher, f"the manifest must record {recorded}"
    assert "_trust_arms/${IMPRESS_A_EXPERIMENT}/${MODEL}" in launcher, \
        "four concurrent arms sharing one trust ledger break one-instance-in-flight"
    assert 'sacct -j "${SLURM_JOB_ID}" --json' in launcher, \
        "sacct must be written INSIDE the job; a figure queried afterwards cannot be " \
        "reproduced, and the harness charges every node from it"
    assert "nvidia-smi" in launcher and "gpusample.csv" in launcher
    assert 'impress-a preflight --quick "${CAMPAIGN}"' in launcher


def test_the_preregistration_exists_and_states_what_it_must():
    """Its sha goes in every manifest, so it has to be a file and it has to say the rules.

    Each string below is a rule the comparison cannot be run without, and one that would
    otherwise be chosen after the numbers arrived.
    """
    raw = (Path(__file__).resolve().parents[1]
           / "plans/arms-preregistration.md").read_text()
    # Matched against whitespace-normalised text, so a rule cannot pass or fail this guard on
    # where a line happened to wrap. Re-wrapping a paragraph is not a change to a rule, and a
    # guard that treats it as one teaches people to edit the test.
    #
    # Blockquote markers come off FIRST, and that is not cosmetic: every amendment is a
    # blockquote, so a rule stated in one carried a stray `>` at each line break and the
    # normalisation stopped working exactly where the newest rules live.
    text = " ".join(re.sub(r"(?m)^\s*>\s?", "", raw).split())
    for rule in (
        "Distinct T2 designs per billed node-hour",   # the endpoint
        "entirely above 1.3",                         # the decision rule
        "2.2x",                                       # the MDE, stated before the numbers
        "expectation of 0",                           # what C_T3 is expected to be
        # How distinctness is computed. This read "95th percentile" until Amendment 3, which
        # withdrew the sequence stage that number set: it merged ZERO pairs in all five arms
        # ever scored, and the same-seed and different-seed identity distributions overlap, so
        # no threshold separates them. The entry is replaced rather than deleted - the guard's
        # job is that the rule is STATED before the numbers arrive, and there is still a rule.
        "structural merge alone",
        "no threshold separates them",                # and why the stage is off, not retuned
        "Cα RMSD, not TM-score",                      # the honest substitution
        "INTEGRITY rows",                             # Amendment 3: what §9's gate may cite
        # Amendment 4. The endpoint is a rate, so what ends an arm is part of the rule and not
        # an implementation detail: an arm that hands its allocation back early has a
        # different denominator, and in the shakedown two of four did.
        "What ends an arm is the allocation",
        "stop_on_satisfaction: false",
        # Amendment 5. Which graph shapes are trusted before the run is a rule, not an
        # operational detail: the shakedown's one deviating shape was admitted untrusted
        # under the scrutiny cap, which taxes an arm for varying its graph.
        "Every shape a Planner can reach is asserted",
        "11724f84f2ae9ad3",
        "void",                                       # what disqualifies an arm
        "do not retune the cost models",              # A11
        # Amendment 7. The one rule this document needed AFTER the numbers arrived: the shared
        # `fastrelax` spec's `fa_rep` acceptance bar moved 100.0 -> 168.0 on 2026-12-06 for a
        # different campaign, and T2 is defined by it. Every figure here was computed at 100.0.
        # Re-judging these 912 nodes at 168.0 takes acceptance from 144 to 385 - that is a
        # DIFFERENT endpoint, not a correction, and a comparison mixing the two compares two
        # definitions of T2. The guard exists so the bar a figure was judged by cannot go
        # unstated once the file no longer carries it.
        "stands at 100.0",
        "no-go on the yield comparison",              # the escape hatch
    ):
        assert rule in text, f"the pre-registration does not state: {rule!r}"


# ---------------------------------------------------------------------------
# The ledger contract these fixtures assume, asserted against the REAL specs.
# ---------------------------------------------------------------------------

def test_a_real_tool_publishes_the_fasta_this_module_reads(tmp_path):
    """`_arm` synthesises a `sequences` port, so every clustering test above passes whether
    or not any real tool writes one. For the whole of this project's history none did.

    `ligandmpnn_design` published its packed `.pdb` and nothing else, so
    `_sequence_and_structure` found no `.fa` in the ledger, every sequence read as `""`,
    `identity("", "")` is `0.0`, nothing merged, and `distinct` was the exact count at any
    `theta`. Measured on the four-arm smoke (job array `24732075`): `--theta 0.05`, which
    would collapse every design into one cluster, left `distinct` at `0/2/2/3` - identical
    to `0.90`. Published distinct counts were over-counts by roughly the 3x G7 measured.
    See asteer backlog row 100.

    Asserted at the SEAM - the real spec against the port name this module reads - because
    asserting at the half is exactly what hid it. The same lesson as H8.
    """
    from impress_a.analysis.compare_arms import Arm, _sequence_and_structure
    from impress_a.core.types import ArtifactType
    from impress_a.tools.registry import Registry

    spec = Registry().load().get("ligandmpnn_design")
    ports = [p for p, s in spec.outputs.items() if s.type is ArtifactType.PROTEIN_SEQUENCE]
    assert ports, (
        "ligandmpnn_design declares no ProteinSequence output, so its FASTA never reaches "
        f"the job ledger and no design has a sequence to cluster. Declared: "
        f"{ {p: s.type.value for p, s in spec.outputs.items()} }")

    # The port NAME is half the contract: `_sequence_and_structure` walks every output of a
    # matching task and takes whichever is a `.fa`, so what actually has to hold is that the
    # declared port carries a readable FASTA path. Prove it end to end rather than by name.
    fa = tmp_path / "backbone_0.fa"
    fa.write_text(">tpl\nAAAA\n>cand, overall_confidence=0.9\nWYWY\n")
    arm = Arm(name="x", root=tmp_path, manifest={},
              tasks=[{"run": "r0001", "lineage": 0, "task": "l0_s1_ligandmpnn_design"}],
              results=[], graphs=[], stages=[], transitions=[], decisions=[],
              ledger=[{"job_id": "r0001", "outcome": {"run_id": "r0001", "tasks": [
                  {"task_id": "l0_s1_ligandmpnn_design",
                   "outputs": {ports[0]: {"path": str(fa)}}}]}}])
    design = Design(run="r0001", lineage=0, metrics={}, tools=set(CHAIN))
    sequence, _ = _sequence_and_structure(arm, design)
    assert sequence == "WYWY", (
        "the declared ProteinSequence port did not yield the FASTA's best record; "
        f"got {sequence!r}")


# ---------------------------------------------------------------------------
# The LAUNCHER's layout, which §12's first row had never been run against.
# ---------------------------------------------------------------------------
#
# `scripts/delta_gpu_run.sh` makes one directory per job and puts the campaign one level
# inside it:
#
#     <jobid>_<campaign>/              manifest.json  sacct.json  campaign.log  slurm.out
#     <jobid>_<campaign>/<cid>-<M>/    provenance/  jobs/
#
# No single path satisfies both halves, and `load_arm` read whichever half it was handed.
# Against the four smoke arms as they sat on disk that produced FIVE blocking failures -
# "no arm records its git commit / seed salt / campaign spec / pre-registration" and "no arm
# ran the control model 'D'" - with every one of those facts recorded in a file one level up.
# The one-variable guard, whose job is to stop two things being measured at once, failed OPEN
# into a block: the right direction for the wrong reason, and indistinguishable from a
# genuinely unlabelled run. See asteer backlog 99.


def _delta_job(tmp_path, job_id, *, model, campaign_dir=None, **kw):
    """One arm in the launcher's own layout: manifest in the job dir, provenance below it."""
    inner = _arm(tmp_path, f"{job_id}_inner", model=model, **kw)
    job = tmp_path / f"{job_id}_delta-small-molecule-arms"
    campaign = job / (campaign_dir or f"delta-small-molecule-arms-{model}")
    campaign.parent.mkdir(parents=True, exist_ok=True)
    inner.rename(campaign)
    for moved in ("manifest.json", "sacct.json"):
        if (campaign / moved).is_file():
            (campaign / moved).rename(job / moved)
    # What the launcher also leaves beside the campaign, and what must not be mistaken for it.
    (job / "runinfo").mkdir()
    (job / "work").mkdir()
    (job / "campaign.log").write_text("...\n")
    manifest = json.loads((job / "manifest.json").read_text())
    manifest["job_id"] = job_id
    (job / "manifest.json").write_text(json.dumps(manifest))
    return job


def test_an_arm_in_the_launchers_own_layout_is_read_whole(tmp_path):
    """The defect, as one assertion: the manifest is one level up from the provenance."""
    job = _delta_job(tmp_path, "24737216", model="B",
                     designs={("r0001", 0): PASSING, ("r0001", 1): PASSING})

    assert not (job / "provenance").exists(), "the fixture is not the launcher's layout"
    assert (job / "manifest.json").is_file()

    arm = load_arm(job)
    assert arm.model == "B", (
        "the model read as '?', so the control arm cannot be identified and the "
        "one-variable guard blocks a comparison whose facts are all on disk")
    assert arm.manifest["git_sha"] and arm.manifest["seed_salt"]
    assert arm.tasks, "provenance one level down was not found"
    assert arm.allocation.source == "sacct", "sacct.json sits beside the manifest, not below"
    assert arm.allocation.nodes == 1


def test_either_handle_reads_the_same_arm(tmp_path):
    """Pointed at the campaign dir OR the job dir, the figures must not move.

    Resolving rather than relocating is what keeps runs already on disk readable - the smoke's
    four arms among them - and a resolver that answered differently depending on which half
    you named would be two readers of one run.
    """
    job = _delta_job(tmp_path, "24737448", model="C",
                     designs={("r0001", 0): PASSING, ("r0001", 1): PASSING})
    campaign = next(d for d in job.iterdir() if (d / "provenance").is_dir())

    from_job, from_campaign = score(load_arm(job)), score(load_arm(campaign))
    assert from_job.model == from_campaign.model == "C"
    assert (from_job.draws, from_job.t2, from_job.distinct_t2) == \
           (from_campaign.draws, from_campaign.t2, from_campaign.distinct_t2)
    assert from_job.t2_per_node_hour == from_campaign.t2_per_node_hour


def test_arm_c_is_identified_although_its_directory_does_not_say_so(tmp_path):
    """`impress-a serve` names its tree `<campaign_id>` with NO `-C` suffix.

    So arm C's model is not in any path, and the manifest is the only thing that says which
    arm it was - which is why this is fixed by finding the manifest and not by parsing a
    directory name. A run named after its campaign is still a named arm.
    """
    job = _delta_job(tmp_path, "24737448", model="C",
                     campaign_dir="delta-small-molecule-arms-smoke",
                     designs={("r0001", 0): PASSING})

    arm = load_arm(job)
    assert "-C" not in str(arm.root), "the fixture is not arm C's real layout"
    assert arm.model == "C"


def test_four_arms_in_the_launchers_layout_publish(tmp_path):
    """End to end, and the guard that used to block now passes for the right reason."""
    jobs = [_delta_job(tmp_path, f"2473700{i}", model=m,
                       campaign_dir="delta-small-molecule-arms-smoke" if m == "C" else None,
                       designs={("r0001", n): PASSING for n in range(k)})
            for i, (m, k) in enumerate((("A", 1), ("B", 2), ("C", 2), ("D", 3)))]

    result = compare([load_arm(j) for j in jobs])
    assert result.blocked == [], f"still blocked: {result.blocked}"
    assert result.publishable
    assert {f.model for f in result.figures} == {"A", "B", "C", "D"}
    assert [f.job_id for f in result.figures] == [
        "24737000", "24737001", "24737002", "24737003"], \
        "the report names a run by its job id; four arms of one array share a dir prefix"
    assert any(c.arm for c in result.contrasts), "no contrast against the control"

    # And the report says which arm is which, which it could not when every row read `2473`.
    report = result.report()
    assert "24737000" in report and "24737003" in report


def test_a_directory_that_is_neither_half_is_still_read_and_still_blocks(tmp_path):
    """An unlabelled run must stay distinguishable from a layout we failed to resolve.

    This is the case the old behaviour could not tell apart from the smoke's: a run with no
    manifest anywhere really does fail the one-variable guard, and it must keep failing it.
    """
    empty = tmp_path / "nothing-here"
    empty.mkdir()
    arm = load_arm(empty)
    assert arm.manifest == {} and arm.model == "?"
    assert one_variable_guard([arm]), "a run with no manifest must still block"


# ---------------------------------------------------------------------------
# Backlog 109 and 110: the allocation belongs to the arm, and the arms' starts
# are a number the harness owes the reader. Both found while packaging the
# production export, and both fixed BEFORE the next run rather than after.
# ---------------------------------------------------------------------------

#: The four arms' real elapsed times, job array `24782594`, from each arm's own `sacct.json`
#: (the export episode's table). The control is the arm whose `SLURM_JOB_ID` **is** the
#: array's base id, so its file holds all four records and `jobs[0]` is arm A's.
PROD_ELAPSED = {"24783094": 14413, "24783468": 14430, "24788238": 14402, "24782594": 14402}

#: Starts as recorded: 21:25:38 / 21:40:39 / 23:14:38 / 23:15:38 CST on 2026-11-29, as unix
#: epochs. A and B together, then C and D together 1 h 49 m after A - so the END-TO-END
#: spread section 6 reads against is A to D, 1 h 50 m.
PROD_STARTS = {"24783094": 1_796_009_138, "24783468": 1_796_010_039,
               "24788238": 1_796_015_678, "24782594": 1_796_015_738}


def _prod_records():
    """`sacct --json`'s shape for the array, every task in one file."""
    return [{"job_id": int(jid), "allocation_nodes": 1,
             "time": {"elapsed": elapsed, "start": PROD_STARTS[jid]}}
            for jid, elapsed in PROD_ELAPSED.items()]


def _distinct(n):
    """`n` designs with pairwise-dissimilar sequences, so each is its own T2 cluster."""
    alphabet = "ACDEFGHIKLMNPQRSTVWY"
    return {("r0001", i): "".join(alphabet[(i * 7 + j * 3) % 20] for j in range(40))
            for i in range(n)}


def test_an_arm_is_not_scored_on_another_arms_allocation(tmp_path):
    """The array's base id returns every task, and `jobs[0]` was another arm's record.

    `sacct -j ${SLURM_JOB_ID}` is written inside the job, and for exactly one task per array
    - the one whose id is the array's base - it returns the whole array. In production that
    was the control: four records, `jobs[0]` arm A's `gpub085` at 14413 s, against D's own
    14402 s. The figure moved 0.08% and no verdict with it, which is luck: the four arms ran
    within 28 s of each other and promotion cycles will not.
    """
    seqs = _distinct(22)
    root = _arm(tmp_path, "arms-prod", designs={k: PASSING for k in seqs},
                sequences=seqs, nodes=1, job_id="24782594",
                sacct_jobs=_prod_records())
    arm = load_arm(root)

    assert arm.allocation.source == "sacct"
    assert arm.allocation.elapsed_h == pytest.approx(14402 / 3600, abs=1e-6), \
        "the control must be scored on its own 14402 s, not on arm A's 14413 s"

    f = score(arm, CHAIN)
    assert f.distinct_t2 == 22, "22 pairwise-distinct designs is 22 clusters"
    # 22 / 4.00056 h = 5.4992, against 22 / 4.00361 h = 5.4951 read from the wrong record.
    assert f.t2_per_node_hour == pytest.approx(5.4992, abs=5e-4)
    assert f.t2_per_node_hour != pytest.approx(5.4951, abs=5e-4)


def test_several_sacct_records_and_no_match_is_reported_rather_than_guessed(tmp_path):
    """An unknown allocation is `None`, which is this module's own standing rule.

    Picking one of four records is what backlog 109 was; picking none and saying so is the
    fix. The message has to name the id looked for, or the next reader cannot tell this from
    a missing file.
    """
    arm = load_arm(_arm(tmp_path, "mismatch", designs={("r0001", 0): PASSING},
                        job_id="24999999", sacct_jobs=_prod_records()))

    assert arm.allocation.gpu_hours is None, "four records, none ours: no figure"
    assert "24999999" in arm.allocation.source and "no record" in arm.allocation.source
    f = score(arm, CHAIN)
    assert f.gpu_hours_per_t2 is None and f.t2_per_node_hour is None


def test_one_sacct_record_is_still_read_with_no_id_to_match(tmp_path):
    """Every single-job run, and three arms of every array, have exactly one record.

    The file is written inside the job, so a lone record cannot be a different job's - the
    array case is precisely the case with more than one. This is the fixture every other test
    in this file uses, and it must not have become unreadable.
    """
    arm = load_arm(_arm(tmp_path, "single", designs={("r0001", 0): PASSING}, elapsed_h=4.0))

    assert arm.allocation.source == "sacct"
    assert arm.allocation.elapsed_h == pytest.approx(4.0)
    assert arm.allocation.gpu_hours == pytest.approx(16.0), "1 node x 4 gpus x 4 h"


def test_the_co_residency_spread_is_printed_and_flagged_past_thirty_minutes(tmp_path):
    """Section 6's flag row, computed instead of worked by hand a day later.

    Production's starts were 1 h 49 m apart. The flag fires, the spread is printed in the
    report in hours and minutes - because 1.82 h is not what a pre-registered +/- 30 min
    reads against - and the line names each arm's offset from the earliest.
    """
    seqs = {("r0001", 0): "AAAA"}
    arms = [
        load_arm(_arm(tmp_path, "a", designs={("r0001", 0): PASSING}, sequences=seqs,
                      model="A", job_id="24783094", start_epoch=PROD_STARTS["24783094"])),
        load_arm(_arm(tmp_path, "d", designs={("r0001", 0): PASSING}, sequences=seqs,
                      model="D", job_id="24782594", start_epoch=PROD_STARTS["24782594"])),
    ]
    co = co_residency(arms)
    assert co.unknown == []
    assert co.spread_h == pytest.approx(6600 / 3600, abs=1e-6), "1 h 50 m, A to D"
    assert co.flagged, f"a spread of {co.spread_h:.2f} h is past the {CO_RESIDENCY_H} h row"

    result = compare(arms)
    report = result.report()
    assert "1 h 50 m" in report, report
    assert any("not co-resident" in flag for flag in result.flagged)
    assert "FLAGGED:" in report and "BLOCKED:" not in report


def test_arms_that_shared_a_window_are_not_flagged(tmp_path):
    """29 minutes apart is inside the pre-registered band, and must stay unflagged.

    The bound is the pre-registration's, not this module's judgement, so the test pins both
    sides of it rather than only the firing side.
    """
    seqs = {("r0001", 0): "AAAA"}
    arms = [
        load_arm(_arm(tmp_path, "a2", designs={("r0001", 0): PASSING}, sequences=seqs,
                      model="A", job_id="1", start_epoch=1_796_009_138)),
        load_arm(_arm(tmp_path, "d2", designs={("r0001", 0): PASSING}, sequences=seqs,
                      model="D", job_id="2", start_epoch=1_796_009_138 + 29 * 60)),
    ]
    result = compare(arms)

    assert not co_residency(arms).flagged
    assert not any("not co-resident" in flag for flag in result.flagged)
    assert "co-residency: start spread 29 m" in result.report()


def test_a_flag_is_not_a_block(tmp_path):
    """Section 6 says *flagged*; `blocked` means unpublishable. Merging them loses both.

    A flagged comparison still publishes - with the flag beside the verdicts - and the two
    rows of section 6 that really do void an arm are the ones already in `blocked`.
    """
    seqs = {("r0001", 0): "AAAA"}
    arms = [
        load_arm(_arm(tmp_path, "a3", designs={("r0001", 0): PASSING}, sequences=seqs,
                      model="A", job_id="1", start_epoch=1_796_009_138)),
        load_arm(_arm(tmp_path, "d3", designs={("r0001", 0): PASSING}, sequences=seqs,
                      model="D", job_id="2", start_epoch=1_796_009_138 + 3 * 3600)),
    ]
    result = compare(arms)

    assert result.flagged, "three hours apart is flagged"
    assert result.publishable, "a flag must not void a publishable comparison"
    assert result.blocked == []


def test_an_arm_with_no_start_is_named_rather_than_silently_dropped(tmp_path):
    """A spread over two of four arms is not the experiment's spread.

    An arm whose record has no start is listed, and the report says so, because a flag that
    narrowed its own input without saying would be worse than no flag at all.
    """
    seqs = {("r0001", 0): "AAAA"}
    arms = [
        load_arm(_arm(tmp_path, "a4", designs={("r0001", 0): PASSING}, sequences=seqs,
                      model="A", job_id="1", start_epoch=1_796_009_138)),
        load_arm(_arm(tmp_path, "d4", designs={("r0001", 0): PASSING}, sequences=seqs,
                      model="D", job_id="2")),
    ]
    co = co_residency(arms)
    result = compare(arms)

    assert co.spread_h is None and co.unknown == ["d4"]
    assert any("unchecked" in flag for flag in result.flagged)
    assert "no start for d4" in result.report()
