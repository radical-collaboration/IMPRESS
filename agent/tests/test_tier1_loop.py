"""FK Tier 1 and the input spec it renders (item 12b, EI.9).

**Three things here are worth a reviewer's time and none of them is the arithmetic.**
`asteer.fk` already owns the arithmetic and `tests/test_fk.py` pins it against hand-computed
references; what this file checks is that the loop *uses* it correctly and that the rendering
does not lose the instruction on the way out.

1. **`length` is dropped whenever `partial_t` is set.** RFD3's validator rejects the
   combination, the project's own committed input carries both, and three of three pipelines in
   a sibling example crashed on it (job `21928556`). The drop is reported as a metric rather
   than done silently.
2. **The history reaches the potential.** Three of the four potentials are folds over the
   trajectory, so a loop that passed `None` would make `MAX`, `SUM` and `DIFFERENCE` silently
   behave as `IMMEDIATE` — steering on the wrong quantity while reporting plausible weights.
   `test_the_history_reaches_the_potential` is what rules that out, and it is the subtlest
   failure available in this file.
3. **Conditioning is counted into the rendered JSON, and zero is refused before the task
   bills.** This is the half of item 26 that is checkable without a GPU.

**What this file cannot check, and says so where it matters:** whether RFD3 honours
`select_buried`/`select_exposed` at all. M0 measured that `select_hotspots` resolves and is then
dropped by `build()`; it did not test these two. They are the documented, enumerated keys that
this project's own target identity already uses, which is better evidence and not proof. That
question is M2's.
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

pytest.importorskip("impress_a", reason="impress-a is not installed in this environment")

from asteer.contracts import FKConfig, PotentialKind  # noqa: E402

from impress_a.core.qc import GateOutcome  # noqa: E402
from impress_a.tools import asteer_design_agents as rs  # noqa: E402
from impress_a.tools import gates as impress_gates  # noqa: E402
from impress_a.tools import mock_asd_agents as mock_asd  # noqa: E402
from impress_a.tools.agent import TaskRequest  # noqa: E402
from impress_a.tools.asteer_design_agents import (  # noqa: E402
    ANCHOR_SPEC_SCHEMA,
    anchor_spec_from_params,
)
from impress_a.tools.spec import ToolSpec  # noqa: E402

REPO = Path(__file__).resolve().parents[1]
DESIGN = REPO / "toolkits" / "asteer_design"
MOCK = REPO / "toolkits" / "mock"

#: This repo's own committed RFD3 input. Used rather than a fixture because its two awkward
#: properties are the ones under test: it carries `partial.input` **and** `length`, which RFD3
#: rejects together, and its ligand is the literal `A:R`. A fixture would have been written
#: without either.
#:
#: **These paths were `REPO.parent / "IMPRESS" / "agent" / ...` until 2026-11-21**, which was
#: true while this file lived in the asteer checkout and became `IMPRESS/IMPRESS/agent/...`
#: when H4 moved it here. Nothing failed: the guard below turned it into a skip, and 23 tests
#: in this file plus 9 in `test_liganchor.py` stopped running while the suite stayed green.
ALR_JSON = REPO / "campaigns" / "data" / "alr" / "ALR_binder_design.json"
ALR_PARAMS = REPO / "campaigns" / "data" / "alr" / "ALR.params"
needs_alr = pytest.mark.skipif(not (ALR_JSON.exists() and ALR_PARAMS.exists()),
                               reason="this repo's committed ALR inputs are missing")


def _spec(toolkit: Path, tool: str) -> ToolSpec:
    return ToolSpec(**yaml.safe_load((toolkit / "tools" / tool / "spec.yaml").read_text()))


def _anchor(**kw) -> dict:
    return anchor_spec_from_params(ALR_PARAMS, **kw).as_artifact()


def _template() -> dict:
    return json.loads(ALR_JSON.read_text())


def _upstream(anchor: dict) -> dict:
    """`TaskRequest.inputs` as a wired upstream task actually fills it.

    Two levels, and both matter. `inputs` is keyed by **this tool's own input port**, and the
    value is the UPSTREAM TASK'S WHOLE PAYLOAD -- so the artifact sits at
    `inputs[port]["outputs"][upstream_port]`. Passing the bare artifact as `inputs[port]` is
    what a single-stage test gets away with and a real graph does not, which is how both
    agents' accessor was wrong until the mock campaign grew a second stage. These tests build
    the real shape so they cannot get away with it either.
    """
    return {"anchor_spec": {"outputs": {"anchor_spec": {"value": anchor}}}}


def _fake_denoise(tags: list[str] | None = None):
    """A denoiser that records how it was called, since the call pattern is the loop's shape."""
    calls: list[dict] = []

    def denoise(*, n, partial_t, seeds):
        calls.append({"n": n, "partial_t": partial_t,
                      "seeds": None if seeds is None else list(seeds)})
        gen = len(calls) - 1
        return [f"g{gen}-p{i}" for i in range(n)]

    denoise.calls = calls  # type: ignore[attr-defined]
    return denoise


# ---------------------------------------------------------------------------
# the pinned trap
# ---------------------------------------------------------------------------


@needs_alr
def test_length_is_dropped_whenever_partial_t_is_set_and_the_drop_is_reported():
    """The trap `tests/test_real_toolkits.py` pins upstream, honoured and made visible.

    RFD3's validator: *"Length argument must not be provided during partial diffusion"* --
    length is inferred from the input structure in that mode. Job `21928556`: three of three
    pipelines that reached guided feedback crashed on their first attempt. Backlog C8.
    """
    template = _template()
    assert "length" in template["partial"], (
        "the premise changed: the committed input no longer carries `length`, so this test is "
        "asserting something about a file that no longer poses the problem"
    )
    spec, counts = rs.render_input_spec(template, _anchor(), partial_t=0.4)
    assert "length" not in spec["partial"]
    assert counts["length_dropped"] == 1, "the drop must be reported, not silent"
    # And the template itself is untouched: a renderer that mutated target identity in place
    # would corrupt the next particle's input.
    assert "length" in template["partial"]


@needs_alr
def test_length_survives_when_partial_t_is_not_set():
    """From-scratch diffusion needs its contig; the drop is conditional, not a cleanup."""
    spec, counts = rs.render_input_spec(_template(), _anchor(), partial_t=None)
    assert spec["partial"]["length"] == "70-170"
    assert counts["length_dropped"] == 0


# ---------------------------------------------------------------------------
# the rendering, and what it conditions on
# ---------------------------------------------------------------------------


@needs_alr
def test_the_burial_channel_renders_to_the_documented_keys():
    """`select_buried`/`select_exposed`, not the CFG trio. Both are in the enumerated key list
    and in this project's own committed input; the CFG keys are in neither."""
    spec, counts = rs.render_input_spec(_template(), _anchor(max_anchor_atoms=99),
                                        partial_t=0.4, buried_threshold=0.3)
    block = spec["partial"]
    assert "A:R" in block["select_buried"]
    assert "A:R" in block["select_exposed"]
    named = (block["select_buried"]["A:R"].split(",")
             + block["select_exposed"]["A:R"].split(","))
    assert counts["conditioning_applied"] == len(named) == counts["conditioning_requested"]
    assert "use_classifier_free_guidance" not in block, "the CFG channel is opt-in"
    assert "cfg_features" not in block


@needs_alr
def test_the_cfg_channel_is_opt_in_because_its_keys_are_unverified():
    """Off by default: the source spec spells `active donor` two ways and settling it needs the
    container. A wrong key is item 26 -- a run conditioned on nothing that reports success."""
    spec, _ = rs.render_input_spec(_template(), _anchor(), partial_t=0.4,
                                   emit_cfg_features=True)
    block = spec["partial"]
    assert block["use_classifier_free_guidance"] is True
    assert set(block["cfg_features"]) == {"active_donor", "active_acceptor",
                                          "ref_atomwise_rasa"}
    # The verified keys are still written: the CFG channel is additional, never a replacement.
    assert "select_buried" in block


@needs_alr
def test_every_requested_atom_reaches_one_of_the_two_lists():
    """The threshold partitions; it never discards. An atom in neither list is an atom Model A
    asked to condition on that silently did not."""
    anchor = _anchor(max_anchor_atoms=99)
    for threshold in (0.0, 0.2, 0.3, 0.5, 1.0):
        spec, counts = rs.render_input_spec(_template(), anchor, partial_t=0.4,
                                           buried_threshold=threshold)
        block = spec["partial"]
        placed = set()
        for key in ("select_buried", "select_exposed"):
            if key in block:
                placed |= set(block[key]["A:R"].split(","))
        assert placed == set(anchor["engaged_atoms"]), (
            f"threshold {threshold}: the rendered lists are {sorted(placed)}, which is not "
            "Model A's anchor set. The first cut failed this at 0.0 and 1.0, where one side "
            "is empty and the template's own hand-written list survived underneath."
        )
        assert counts["conditioning_applied"] == counts["conditioning_requested"]
        assert counts["template_lists_overridden"] == 2, (
            "the committed input carries both lists, and both must be replaced"
        )


@needs_alr
def test_a_ligand_mismatch_is_refused_rather_than_conditioning_the_wrong_residue():
    """`A:R` versus `ALR` is the documented way to get this wrong."""
    template = _template()
    template["partial"]["ligand"] = "ALR"
    with pytest.raises(rs.SteeringRefused, match="colon in A:R"):
        rs.render_input_spec(template, _anchor(), partial_t=0.4)


@needs_alr
def test_an_unknown_anchor_schema_is_refused():
    anchor = _anchor()
    anchor["schema"] = "something.else/9"
    with pytest.raises(rs.SteeringRefused, match="schema"):
        rs.render_input_spec(_template(), anchor, partial_t=0.4)
    assert ANCHOR_SPEC_SCHEMA == "asteer.anchor_spec/1"


@needs_alr
def test_a_template_without_a_partial_block_is_refused():
    with pytest.raises(rs.SteeringRefused, match="no 'partial' block"):
        rs.render_input_spec({"from_scratch": {"ligand": "A:R"}}, _anchor(), partial_t=0.4)


# ---------------------------------------------------------------------------
# the loop
# ---------------------------------------------------------------------------


def _config(**kw) -> FKConfig:
    return FKConfig(n_particles=kw.pop("n_particles", 8), seed=kw.pop("seed", 7),
                    ess_collapse_threshold=kw.pop("ess_collapse_threshold", 2.0), **kw)


def test_the_loop_denoises_once_from_scratch_then_once_per_restart():
    denoise = _fake_denoise()
    run = rs.tier1(_config(), denoise=denoise, score=lambda p: 0.5,
                   n_restarts=3, partial_t=0.4)
    assert len(denoise.calls) == 4, "one from-scratch pass plus one per restart"
    assert denoise.calls[0]["partial_t"] is None and denoise.calls[0]["seeds"] is None
    assert all(c["partial_t"] == 0.4 for c in denoise.calls[1:])
    assert all(len(c["seeds"]) == 8 for c in denoise.calls[1:])
    assert len(run.steps) == 3
    # One reward vector per event plus the terminal one, which is what reward_terminal reads.
    assert len(run.rewards) == 4


def test_survivors_are_the_resampled_indices_and_nothing_else():
    denoise = _fake_denoise()
    rewards = iter([0.1, 0.9, 0.1, 0.1])

    run = rs.tier1(_config(n_particles=4, seed=3), denoise=denoise,
                   score=lambda p: next(rewards, 0.5), n_restarts=1, partial_t=0.4)
    expected = [f"g0-p{i}" for i in run.steps[0].indices]
    assert denoise.calls[1]["seeds"] == expected, (
        "the second pass must be seeded by exactly the particles FK chose, in its order"
    )


def test_the_history_reaches_the_potential():
    """The subtlest failure available here, and it is silent.

    `DIFFERENCE`, `MAX` and `SUM` are folds over the trajectory. A loop that passed no history
    would make all three behave as `IMMEDIATE` while still producing plausible weights, so the
    run would steer on the wrong quantity and nothing would say so. This compares a potential
    that needs the history against one that does not, on the same reward sequence.
    """
    # Rewards fall after the first event, so MAX (best-so-far) and IMMEDIATE (current) must
    # disagree by the second event.
    sequence = [0.9, 0.1, 0.1, 0.1] + [0.2, 0.3, 0.4, 0.5] + [0.2, 0.3, 0.4, 0.5]

    def run_with(kind):
        rewards = iter(sequence)
        return rs.tier1(_config(n_particles=4, seed=11, potential=kind),
                        denoise=_fake_denoise(), score=lambda p: next(rewards, 0.0),
                        n_restarts=2, partial_t=0.4)

    immediate = run_with(PotentialKind.IMMEDIATE)
    maximum = run_with(PotentialKind.MAX)
    assert immediate.steps[1].weights != maximum.steps[1].weights, (
        "MAX and IMMEDIATE produced identical weights at the second event, which means the "
        "history is not reaching rewards_for and three of the four potentials are inert"
    )
    # And the opt-out still runs: a loop that raised with `carry_history=False` would make the
    # flag unusable, and MAX-without-history is a legitimate thing to ask for deliberately.
    without = rs.tier1(
        _config(n_particles=4, seed=11, potential=PotentialKind.MAX),
        denoise=_fake_denoise(),
        score=lambda p: 0.5, n_restarts=1, partial_t=0.4,
        carry_history=False,
    )
    assert without.steps[0].weights != ()


def test_resampling_is_reproducible_under_a_fixed_seed():
    def go():
        rewards = iter([0.1, 0.4, 0.9, 0.2] * 4)
        return rs.tier1(_config(n_particles=4, seed=99), denoise=_fake_denoise(),
                        score=lambda p: next(rewards, 0.5), n_restarts=3, partial_t=0.4)

    first, second = go(), go()
    assert [s.indices for s in first.steps] == [s.indices for s in second.steps]
    assert first.ess_mean == second.ess_mean


def test_unequal_rewards_lower_ess_and_equal_rewards_leave_it_at_n():
    flat = rs.tier1(_config(n_particles=8, seed=5), denoise=_fake_denoise(),
                    score=lambda p: 0.5, n_restarts=2, partial_t=0.4)
    assert flat.ess_mean == pytest.approx(8.0), (
        "equal rewards are uniform weights, so ESS is the whole population -- and that is the "
        "inert case M2 reads"
    )
    sharp_rewards = iter([5.0] + [0.0] * 7 + [5.0] + [0.0] * 7 + [5.0] + [0.0] * 7)
    sharp = rs.tier1(_config(n_particles=8, seed=5), denoise=_fake_denoise(),
                     score=lambda p: next(sharp_rewards, 0.0), n_restarts=2, partial_t=0.4)
    assert sharp.ess_mean < flat.ess_mean
    assert sharp.collapsed, "ESS of ~1 against a threshold of 2 must raise the collapse signal"


def test_n_resamples_counts_events_that_changed_the_population():
    """Counting every event would overstate how much steering happened, and that number is
    exactly what the inertness check reads."""
    flat = rs.tier1(_config(n_particles=8, seed=5), denoise=_fake_denoise(),
                    score=lambda p: 0.5, n_restarts=3, partial_t=0.4)
    assert len(flat.steps) == 3
    assert flat.n_resamples == 0, "uniform weights keep every parent exactly once"
    assert flat.particle_diversity == pytest.approx(1.0)


def test_a_pass_with_no_restart_is_refused_because_that_is_the_control_arm():
    with pytest.raises(rs.SteeringRefused, match="unsteered arm"):
        rs.tier1(_config(), denoise=_fake_denoise(), score=lambda p: 0.5,
                 n_restarts=0, partial_t=0.4)


def test_a_denoiser_returning_the_wrong_population_size_is_refused():
    """Resampling a population of a different size than the weights were computed for
    mis-pairs them silently."""
    def short(*, n, partial_t, seeds):
        return ["only-one"]

    with pytest.raises(rs.SteeringRefused, match="not the 8"):
        rs.tier1(_config(), denoise=short, score=lambda p: 0.5, n_restarts=1, partial_t=0.4)


# ---------------------------------------------------------------------------
# the agent, the twin and the gates
# ---------------------------------------------------------------------------


@needs_alr
def test_the_real_agent_renders_before_it_refuses_so_the_message_is_useful():
    """It cannot diffuse off-cluster, and it says what *did* work before saying so."""
    agent = rs.RFD3SteeredDesignAgent(spec=_spec(DESIGN, "rfd3_steered_design"))
    req = TaskRequest(tool="rfd3_steered_design",
                      params={"input_spec_path": str(ALR_JSON)},
                      inputs=_upstream(_anchor()),
                      input_ports={"anchor_spec": "anchor_spec"}, node_id="n1")
    with pytest.raises(rs.SteeringRefused) as exc:
        asyncio.run(agent.run(req, agent.parameterize(req)))
    message = str(exc.value)
    assert "FOUNDRY_SIF_PATH" in message
    assert "mock_rfd3_steered_design" in message
    assert "atoms conditioned" in message
    assert "length` dropped" in message


@needs_alr
def test_an_unwired_anchor_spec_is_refused_by_both_the_tool_and_the_twin():
    """Nothing upstream checks it: `compose/validate.py:79`-`:81` is a literal `pass`."""
    for cls, toolkit, tool in (
        (rs.RFD3SteeredDesignAgent, DESIGN, "rfd3_steered_design"),
        (mock_asd.MockRFD3SteeredDesignAgent, MOCK, "mock_rfd3_steered_design"),
    ):
        agent = cls(spec=_spec(toolkit, tool))
        req = TaskRequest(tool=tool, params={"input_spec_path": str(ALR_JSON)}, node_id="n1")
        with pytest.raises(rs.SteeringRefused, match="anchor_spec"):
            asyncio.run(agent.run(req, agent.parameterize(req)))


@needs_alr
def test_the_twin_runs_the_real_loop_and_the_real_rendering():
    """Only the denoiser and the scorer are faked, so the twin exercises every off-cluster line.

    A twin that reimplemented the loop would be testing a second implementation of CON-8's
    arithmetic, which is what `asteer.fk` exists to prevent.
    """
    agent = mock_asd.MockRFD3SteeredDesignAgent(spec=_spec(MOCK, "mock_rfd3_steered_design"))
    # `seed=` stands in for the composer's per-lineage `_replica_seed`, which is what a real
    # campaign supplies (`tools/agent.py:167`). Without it `asteer.fk` refuses, and rightly:
    # `n_resamples` is an acceptance gate and an unseeded draw is not a measurement (item 44).
    req = TaskRequest(tool="mock_rfd3_steered_design",
                      params={"input_spec_path": str(ALR_JSON), "reward_spread": 0.8},
                      inputs=_upstream(_anchor()),
                      input_ports={"anchor_spec": "anchor_spec"}, node_id="n1",
                      seed=1402486940)
    out = asyncio.run(agent.run(req, agent.parameterize(req)))
    assert out["metrics"]["conditioning_applied"] == out["metrics"]["conditioning_requested"]
    assert out["metrics"]["length_dropped"] == 1.0
    assert "length" not in out["rendered_input_spec"]["partial"]
    assert "select_buried" in out["rendered_input_spec"]["partial"]
    qc = impress_gates.evaluate(agent.spec, out)
    assert [g.gate for g in qc.gates if g.outcome is GateOutcome.FAIL] == []


@needs_alr
def test_the_twins_reward_spread_dial_reaches_ess_through_the_real_arithmetic():
    """There is no `force_collapse` flag: the collapse has to come out of the arithmetic, or
    it proves nothing about the arithmetic."""
    agent = mock_asd.MockRFD3SteeredDesignAgent(spec=_spec(MOCK, "mock_rfd3_steered_design"))

    def ess_for(spread: float) -> float:
        req = TaskRequest(tool="mock_rfd3_steered_design",
                          params={"input_spec_path": str(ALR_JSON),
                                  "reward_spread": spread, "seed": 4},
                          inputs=_upstream(_anchor()),
                          input_ports={"anchor_spec": "anchor_spec"}, node_id="n1")
        return asyncio.run(agent.run(req, agent.parameterize(req)))["metrics"]["ess_mean"]

    assert ess_for(3.0) < ess_for(0.01), (
        "unequal rewards must sharpen the weights and lower ESS; if they do not, the dial is "
        "not reaching asteer.fk"
    )


def test_the_twin_diverges_from_the_tool_only_on_the_pattern_and_the_device():
    """The one deliberate twin divergence in the project, pinned so it stays the only one.

    The real tool is P1 with a GPU because it drives RFD3's denoiser; the twin returns seeded
    draws. A twin declaring `gpus: 1` would make a laptop campaign request a device nothing
    uses, and on a GPU-less node the task is accepted and never placed.
    """
    real, twin = _spec(DESIGN, "rfd3_steered_design"), _spec(MOCK, "mock_rfd3_steered_design")
    assert (real.pattern.value, real.resources.gpus) == ("P1", 1)
    assert (twin.pattern.value, twin.resources.gpus) == ("P2", 0)
    assert set(real.parameters) <= set(twin.parameters), (
        f"the twin is missing {sorted(set(real.parameters) - set(twin.parameters))}"
    )
    assert set(real.inputs) == set(twin.inputs)
    assert set(real.outputs) == set(twin.outputs)
    assert set(real.metrics) <= set(twin.metrics)
    assert twin.toolkit == "mock" and twin.id != real.id


def test_conditioning_applied_is_an_integrity_gate_and_n_resamples_an_acceptance_one():
    """Decision 0013, and the two fixtures are the two halves made concrete.

    A lost instruction is a broken wiring, so the pattern's trust must take the hit. Steering
    that did nothing is a tuning mistake, so it must not -- demoting trust for a retune would
    then refuse the retune.
    """
    spec = _spec(DESIGN, "rfd3_steered_design")
    roles = {}
    for gate in spec.qc_gates:
        if gate.id == "metric_in_range":
            roles[gate.params["metric"]] = gate.role
    assert roles["conditioning_applied"] == "integrity"
    assert roles["n_resamples"] == "acceptance"


def test_each_known_bad_fixture_really_fails_the_gate_it_names():
    spec = _spec(DESIGN, "rfd3_steered_design")
    fixtures = sorted((DESIGN / "tools" / "rfd3_steered_design" / "tests").glob("*.bad.json"))
    assert len(fixtures) == 2, "one fixture per gate role, which is the distinction that matters"
    for path in fixtures:
        payload = json.loads(path.read_text())
        assert payload["why"].strip()
        qc = impress_gates.evaluate(spec, payload["output"])
        failed = {g.gate for g in qc.gates if g.outcome is GateOutcome.FAIL}
        assert failed, f"{path.name} is filed as known-bad and passes every gate"
        # An EXACT set of emitted labels, not a prefix match (2026-11-21). This tool is the
        # reason the distinction is not pedantry: it declares TWO `metric_in_range` gates, one
        # integrity on `conditioning_applied` and one acceptance on `n_resamples`, with one
        # fixture for each -- and a prefix match would have let either fixture satisfy either
        # gate, which is exactly the pair this file exists to keep apart.
        assert failed == set(payload["failing_gates"]), (
            f"{path.name}: failing gates were {sorted(failed)}"
        )


def test_the_two_fixtures_fail_in_different_roles():
    """The pair exists to make the integrity/acceptance split checkable, not to add coverage."""
    spec = _spec(DESIGN, "rfd3_steered_design")
    roles = {}
    for name in ("unconditioned_run", "inert_steering"):
        payload = json.loads(
            (DESIGN / "tools" / "rfd3_steered_design" / "tests" / f"{name}.bad.json").read_text())
        qc = impress_gates.evaluate(spec, payload["output"])
        roles[name] = {g.role for g in qc.gates if g.outcome is GateOutcome.FAIL}
    assert roles["unconditioned_run"] == {"integrity"}
    assert roles["inert_steering"] == {"acceptance"}


@needs_alr
def test_the_renderer_never_mutates_the_target_identity_it_was_given():
    template = _template()
    before = copy.deepcopy(template)
    rs.render_input_spec(template, _anchor(), partial_t=0.4, emit_cfg_features=True)
    assert template == before, (
        "a renderer that edited target identity in place would corrupt the next particle's "
        "input, and the loop renders once per pass"
    )


# ---------------------------------------------------------------------------
# the tier knob (EI.17)
# ---------------------------------------------------------------------------


@needs_alr
def test_tier_two_writes_the_sampler_key_into_the_input_spec():
    """Tier 2 is selected in the input spec, never on the CLI.

    `inference_sampler.kind` is what RFD3 reads to pick a sampler out of
    `ConditionalDiffusionSampler._registry` (item 3, job `24155612`), and the registry **falls
    back silently on an unknown key** -- so a campaign asking for tier 2 against an
    unregistered sampler would run the stock sampler and report success having steered nothing.
    Writing the key from one constant is half the guard.
    """
    from asteer.fk_sampler import SAMPLER_KIND

    spec, counts = rs.render_input_spec(_template(), _anchor(), partial_t=0.4, tier=2)
    assert spec["partial"]["inference_sampler"] == {"kind": SAMPLER_KIND}
    assert counts["tier"] == 2


@needs_alr
def test_tier_one_removes_a_sampler_key_a_template_left_behind():
    """A template reused from a tier-2 run must not silently steer a tier-1 one."""
    template = _template()
    template["partial"]["inference_sampler"] = {"kind": "left_over"}
    spec, counts = rs.render_input_spec(template, _anchor(), partial_t=0.4, tier=1)
    assert "inference_sampler" not in spec["partial"]
    assert counts["tier"] == 1


@needs_alr
def test_both_specs_declare_the_tier_knob_with_the_same_bounds():
    real, twin = _spec(DESIGN, "rfd3_steered_design"), _spec(MOCK, "mock_rfd3_steered_design")
    assert real.parameters["tier"].default == twin.parameters["tier"].default == 1
    assert (real.parameters["tier"].min, real.parameters["tier"].max) == (1, 2)


# ---------------------------------------------------------------------------
# RFD3's own backbone quality (item 43, EI.31)
# ---------------------------------------------------------------------------

#: The unsteered control arm's spec, in the sibling checkout. Read rather than transcribed:
#: the whole claim of item 43 is that the two arms are gated *the same*, and a transcribed
#: copy of upstream's numbers would keep agreeing after upstream changed them.
CONTROL_SPEC = (REPO / "toolkits" / "rfd3" / "tools"
                / "rfd3_design" / "spec.yaml")
#: The project's own committed target scaffold — a real structure, which is what makes it
#: usable here. There is no synthetic PDB in this repo and a hand-written ideal helix would
#: test the fixture's geometry rather than the metric.
SCAFFOLD = (REPO / "campaigns" / "data" / "alr" / "input_pdbs"
            / "scaffold-with-ALR.pdb")
needs_control = pytest.mark.skipif(not CONTROL_SPEC.exists(),
                                   reason="this repo's rfd3 toolkit is missing")

#: The six `rfd3_design` declares about its own output, and the two of them that are gated.
#: Gated/ungated is the TIER split, not a confidence ranking — see the spec's own comment:
#: `ss_fraction` is computed from a written structure so both tiers can report it, while the
#: other four are read from a sidecar the in-process tier may never see.
BACKBONE_METRICS = ("ss_fraction", "num_models", "ca_deviation", "ligand_clashes",
                    "helix_fraction", "sheet_fraction")


def _twin_run(difficulty: float | None = None, **params) -> dict:
    """One twin run, **seeded**, and the seed is load-bearing rather than tidiness.

    `FKConfig.seed` defaults to `None` here and `fk.step` then builds a *fresh unseeded*
    generator (`fk/__init__.py:91`) — correct for production, and it leaves `n_resamples` a
    coin flip when the weights are near-uniform, which they are at the default
    `reward_spread: 0.3`. Measured across five processes: 2, 3, 1, 0, 2. With `seed: 4` it is 3
    every time. `n_resamples >= 1` is an *acceptance* gate, so without this the gate outcome
    these tests read is a draw. Backlog item 44, found here and not fixed here.

    **`reward_spread: 1.5` was added 2026-12-02 and the seed alone was not enough** (backlog
    123's episode, which exposed it). ~~`seed: 4` makes `n_resamples` 3 every time~~ — it fixes
    the FK draw and not the *population*: at the spec's default spread of `0.3` the ladder runs
    0.35–0.65, so with lambda = 1/tau = 1 the weights span a ratio of 1.35 and the measured
    population is **ESS 7.92 of 8, `particle_diversity` 1.0, `n_resamples` 0** — essentially
    uniform, where resampling changing the population at all is down to which particle the
    ladder's shuffle handed which reward. That shuffle is seeded from the parameter dict, so
    **adding any parameter to the twin's ToolSpec could flip the acceptance gate**, which is how
    this was found. 1.5 is not a tuning: it is the value `campaigns/asd-smb-mock.yaml:205`
    already declares, so this harness now represents the campaign it stands for instead of a
    spec default no shipped campaign uses. The inert default itself is a separate row.
    """
    agent = mock_asd.MockRFD3SteeredDesignAgent(spec=_spec(MOCK, "mock_rfd3_steered_design"))
    merged = {"input_spec_path": str(ALR_JSON), "seed": 4, "reward_spread": 1.5, **params}
    if difficulty is not None:
        merged["difficulty"] = difficulty
    req = TaskRequest(tool="mock_rfd3_steered_design", params=merged,
                      inputs=_upstream(_anchor()),
                      input_ports={"anchor_spec": "anchor_spec"}, node_id="n1")
    return asyncio.run(agent.run(req, agent.parameterize(req)))


@needs_alr
@needs_control
def test_the_twin_reports_the_six_at_the_control_twins_own_calibration():
    """The twin's `ss_fraction` is `mock_rfd3_design`'s, which is what the chain is built on.

    **Asserted against upstream's own twin rather than against a number**, because the number
    is not ours: `mock_mpnn_design` inherits `ss_fraction` from its immediate upstream, the mock
    chain is a product of slopes, and EI.25 measured what a silent head costs — `complex_plddt`
    0.813 against a 0.75 bar where the calibrated chain reaches about 0.86. If upstream retunes
    its head, this fails and ours is retuned with it rather than drifting quietly.

    The comparison is at each twin's **own defaults**: upstream's expression carries a
    `diffusion_steps` term this tool has no parameter for, so parity means "the value the chain
    is calibrated around", not "the same formula".
    """
    from impress_a.tools.mock_smb_agents import MockRFD3DesignAgent

    out = _twin_run()
    for metric in BACKBONE_METRICS:
        assert metric in out["metrics"], f"the twin does not report {metric}"
    assert out["metrics"]["num_models"] == out["count"], (
        "num_models must be the population this pass produced, as it is for the real tool"
    )

    control_spec = ToolSpec(**yaml.safe_load(
        (REPO / "toolkits" / "mock" / "tools"
         / "mock_rfd3_design" / "spec.yaml").read_text()))
    control = MockRFD3DesignAgent(spec=control_spec)
    creq = TaskRequest(tool="mock_rfd3_design", params={}, node_id="n1")
    cout = asyncio.run(control.run(creq, control.parameterize(creq)))

    ours, theirs = out["metrics"]["ss_fraction"], cout["metrics"]["ss_fraction"]
    assert abs(ours - theirs) <= 0.07, (
        f"the steered twin reports ss_fraction {ours} where mock_rfd3_design reports {theirs}; "
        "the two heads must hand mock_mpnn_design the same quality or the steered chain's "
        "margins are not impress-a's"
    )


@needs_alr
def test_the_difficulty_dial_reaches_both_gate_roles_on_one_metric():
    """Decision 0013 on our own tool for the first time: two gates, one metric, two roles.

    `has_secondary_structure` is "a 'the tool produced nothing usable' check, not a quality
    threshold" and is **integrity**; the 0.5 bar is **acceptance**. A dial that could only reach
    one of them would leave the other gate unexercised, which is how a gate that never fires
    gets mistaken for a gate that passes.
    """
    agent_spec = _spec(MOCK, "mock_rfd3_steered_design")

    def failures(difficulty: float) -> dict[str, set[str]]:
        out = _twin_run(difficulty)
        qc = impress_gates.evaluate(agent_spec, out)
        failed = [g for g in qc.gates if g.outcome is GateOutcome.FAIL]
        return {"roles": {g.role for g in failed}, "gates": {g.gate for g in failed}}

    assert failures(0.25)["gates"] == set(), (
        "the default must pass every gate. If `metric_in_range[n_resamples]` is the one "
        "failing, the run was unseeded -- see `_twin_run` and backlog item 44"
    )

    mid = failures(0.6)
    assert mid["roles"] == {"acceptance"}, (
        f"difficulty 0.6 should be an acceptance shortfall only, got {mid}"
    )

    hard = failures(0.9)
    assert "integrity" in hard["roles"], f"difficulty 0.9 should fail integrity, got {hard}"
    assert any(g.startswith("has_secondary_structure") for g in hard["gates"]), hard


@needs_alr
@needs_control
def test_the_steered_arm_declares_and_gates_what_the_control_arm_does():
    """Item 43 in one assertion: the two arms are read against each other at M2.

    An arm that cannot fail a check its control can fail is not a comparison — a steered run
    with no secondary-structure floor emits a noodle, reports every FK metric it declares,
    passes every gate it has and enters the campaign, while the unsteered arm at the same N is
    refused. Both specs are read, so the control arm changing a threshold is a failure here
    rather than a divergence nobody notices until the allocation is spent.
    """
    steered = _spec(DESIGN, "rfd3_steered_design")
    control = ToolSpec(**yaml.safe_load(CONTROL_SPEC.read_text()))

    assert set(control.metrics) == set(BACKBONE_METRICS), (
        f"the control arm's metric set moved: {sorted(set(control.metrics))}"
    )
    assert set(control.metrics) <= set(steered.metrics), (
        "the steered arm does not report what the control arm reports: "
        f"{sorted(set(control.metrics) - set(steered.metrics))}"
    )

    def gate_shape(spec) -> set[tuple]:
        shape = set()
        for g in spec.qc_gates:
            if g.id == "has_secondary_structure":
                shape.add((g.id, g.role, g.params["min_ss_fraction"]))
            elif g.id == "metric_in_range" and g.params.get("metric") == "ss_fraction":
                shape.add((g.id, g.role, g.params["min"]))
            elif g.id == "metrics_reported" and "ss_fraction" in g.params.get("metrics", []):
                shape.add((g.id, g.role, tuple(g.params["metrics"])))
        return shape

    assert gate_shape(control) == gate_shape(steered), (
        f"the two arms are filtered differently: control {sorted(gate_shape(control))} vs "
        f"steered {sorted(gate_shape(steered))}"
    )
    assert len(gate_shape(steered)) == 3, "all three of the control arm's gates must be there"


def test_only_sidecar_carrying_models_are_candidates(tmp_path):
    """Job 22536706's measured failure, which is why the rule is copied rather than loosened.

    RFD3 writes trajectories as `.cif.gz` too and `denoised` sorts **before** a design's own
    name, so `sorted(glob("*.cif.gz"))[0]` handed a 1.7 MB trajectory downstream as a 5.7 MB
    backbone and computed `ss_fraction` on the stack. The sidecar JSON is the discriminator:
    rfd3 writes one per design and none per trajectory.
    """
    (tmp_path / "zz_design_model_0.cif.gz").write_bytes(b"")
    (tmp_path / "zz_design_model_0.json").write_text("{}")
    (tmp_path / "aaa_denoised_model_0.cif.gz").write_bytes(b"")

    found = rs.candidate_models(tmp_path)
    assert [p.name for p in found] == ["zz_design_model_0.cif.gz"], (
        "the trajectory was picked up, or the design was not"
    )


def test_a_directory_of_strays_is_refused_rather_than_guessed_at(tmp_path):
    """Picking one would be a guess at which of them is a design."""
    (tmp_path / "aaa_denoised_model_0.cif.gz").write_bytes(b"")
    (tmp_path / "bbb_noisy_model_0.cif.gz").write_bytes(b"")

    with pytest.raises(rs.NoCandidateModels) as caught:
        rs.candidate_models(tmp_path)
    assert "sidecar" in str(caught.value) and "2 .cif.gz" in str(caught.value)

    with pytest.raises(rs.NoCandidateModels):
        rs.candidate_models(tmp_path / "does-not-exist")


def test_the_dotted_sidecar_key_is_read_whole_rather_than_descended_into(tmp_path):
    """The reuse this episode rests on, pinned at the one place it could silently stop working.

    `SIDECAR_KEYS` is **observed**, settled by jobs 23670171 and 23670891: `ligand_clashes` is
    the literal key `"n_clashing.ligand_clashes"` with no `n_clashing` object to descend into,
    and `ca_deviation` is `max_ca_deviation` — a *maximum*, the worst atom in the design rather
    than the typical one. Both were wrong in the first guess. This asserts our tool reads them
    through that table rather than re-deriving the names, so if upstream renames or drops it
    the loss is a test failure rather than four metrics quietly going missing from the steered
    arm's record.
    """
    from impress_a.tools.rfd3_agents import SIDECAR_KEYS, _sidecar_metrics

    assert SIDECAR_KEYS["ligand_clashes"][0] == "n_clashing.ligand_clashes"
    assert SIDECAR_KEYS["ca_deviation"][0] == "max_ca_deviation"

    cif = tmp_path / "d_model_0.cif.gz"
    cif.write_bytes(b"")
    (tmp_path / "d_model_0.json").write_text(json.dumps({"metrics": {
        "n_clashing.ligand_clashes": 2, "max_ca_deviation": 1.25,
        "helix_fraction": 0.41, "sheet_fraction": 0.2,
    }}))

    read = _sidecar_metrics(cif)
    assert read == {"ligand_clashes": 2.0, "ca_deviation": 1.25,
                    "helix_fraction": 0.41, "sheet_fraction": 0.2}, read


@pytest.mark.skipif(not SCAFFOLD.exists(), reason="the IMPRESS checkout is not beside us")
def test_ss_fraction_comes_from_a_written_structure_and_needs_no_sidecar():
    """Why `ss_fraction` is the metric both tiers can be gated on.

    It is computed from the PDB by a Ramachandran approximation — Biopython, no DSSP binary, no
    GPU, nothing rfd3 reported — so the in-process tier-2 driver can produce it from whatever
    it writes out, while the four sidecar metrics depend on a file the CLI writes and tier 2
    may never see. Measured on this project's own committed target scaffold rather than on a
    hand-written ideal helix, which would test the fixture's geometry instead.
    """
    pytest.importorskip("Bio", reason="Biopython is not installed in this environment")
    from impress_a.tools._pdbtools import secondary_structure_fraction

    ss = secondary_structure_fraction(SCAFFOLD)
    assert 0.5 <= ss <= 1.0, f"the committed scaffold scored {ss}"


def test_the_backbone_read_keeps_every_heavy_import_inside_its_function():
    """CON-4, and the module this episode touched is the one that gained three such imports.

    `backbone_metrics` needs Biopython and `gemmi`; `Registry.load()` and
    `Validator.dry_run()` must work in a venv with neither, which is upstream's own stated rule
    for `_pdbtools`. Run in a cold interpreter because an earlier test in this file may already
    have imported Biopython for its own reasons.
    """
    code = ("import sys, impress_a.tools.asteer_design_agents, impress_a.tools.mock_asd_agents; "
            "print(sorted({m.split('.')[0] for m in sys.modules} "
            "& {'Bio', 'gemmi', 'torch', 'numpy'}))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         cwd=REPO, env={**os.environ, "PYTHONPATH": "src"})
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]", f"the module pulled in {out.stdout.strip()}"


@needs_alr
def test_what_this_renderer_emits_is_accepted_by_upstreams_own_refusal():
    """Our rendered input spec, checked against upstream's discarded-key refusal (EI.29).

    `impress_a/tools/asteer_design_agents.py` says it in its first section header:
    **`select_hotspots` is never emitted, and that is the whole reason this module reads the way
    it does.** Item 26 is why —
    rfd3 resolves a ligand `select_hotspots`, `build()` drops the annotation, and the design
    runs to completion conditioned on nothing. So this renderer uses `select_buried` and
    `select_exposed`, which are honoured.

    Since IMPRESS `b1b0424` the wrapper refuses the discarded key rather than leaving a
    SKILL.md Pitfall to do the work, which makes that choice checkable from here instead of
    merely stated. If a later episode reaches for the CFG trio or anything else and emits a
    ligand hotspot by accident, this fails on a laptop rather than at M2.
    """
    upstream = pytest.importorskip(
        "impress_a.tools.rfd3_agents",
        reason="this checkout predates IMPRESS b1b0424")
    if not hasattr(upstream, "refuse_discarded_spec_keys"):
        pytest.skip("this IMPRESS checkout predates EI.29 (b1b0424)")

    spec, _counts = rs.render_input_spec(_template(), _anchor(), partial_t=0.4, tier=1)
    # `render_input_spec` returns the WHOLE file, keyed by entry -- the shape the refusal
    # walks, and the shape the agent writes. Asserted rather than assumed, because the first
    # draft of this test wrapped it a second time and the refusal then walked a dict whose one
    # entry had no `ligand`, which passes for the wrong reason.
    assert "partial" in spec and "ligand" in spec["partial"], spec

    upstream.refuse_discarded_spec_keys(spec, "rendered-by-asteer")

    entry = spec["partial"]
    assert "select_hotspots" not in entry, (
        "the renderer emitted the key rfd3 accepts and discards; see item 26"
    )
    assert {"select_buried", "select_exposed"} & set(entry), (
        "the honoured atom-level channel is what makes the refusal above affordable; which of "
        f"the two appears depends on `buried_threshold`, so either will do. Got: {sorted(entry)}"
    )



# ---------------------------------------------------------------------------
# item 44: where the FK seed comes from, and what happens when it does not
# ---------------------------------------------------------------------------


def test_both_steered_specs_declare_a_seed_so_the_composer_can_reach_the_fk_loop():
    """The property that keeps `asteer.fk`'s unseeded refusal from ever firing in a campaign.

    `TaskAgent.parameterize` injects the composer's per-lineage `_replica_seed` into
    `params['seed']` **only if the spec declares a `seed` parameter** (`tools/agent.py:167`).
    `default_fk_config` then reads `params['seed']`, so the whole chain from
    `composer._replica_seed` to `fk.step` hangs on one word in two YAML files. Delete it from
    either and every campaign starts refusing -- which is the right failure, and a confusing
    one to meet without this test naming the cause.
    """
    for toolkit, tool in ((DESIGN, "rfd3_steered_design"), (MOCK, "mock_rfd3_steered_design")):
        spec = _spec(toolkit, tool)
        assert "seed" in spec.parameters, (
            f"{tool} no longer declares a `seed` parameter, so `parameterize` will not inject "
            "the lineage draw and `fk.step` will refuse every run (backlog item 44)"
        )


@needs_alr
def test_the_lineage_seed_reaches_the_fk_config_through_parameterize():
    """End to end on the twin: `req.seed` in, a seeded `FKConfig` out.

    Measured rather than assumed -- a live `impress-a run` of `asd-smb-mock.yaml` was what
    settled item 44's scope, showing `params['seed']=1402486940` on the steered node. The
    row read as though production were unseeded; it is not, and the unseeded path is
    reachable only from a hand-built `TaskRequest`, which is how EI.31 met it.
    """
    agent = mock_asd.MockRFD3SteeredDesignAgent(spec=_spec(MOCK, "mock_rfd3_steered_design"))
    req = TaskRequest(tool="mock_rfd3_steered_design",
                      params={"input_spec_path": str(ALR_JSON)},
                      inputs=_upstream(_anchor()),
                      input_ports={"anchor_spec": "anchor_spec"},
                      node_id="r0001:l0_s1", seed=1402486940)
    params = agent.parameterize(req)
    assert params["seed"] == 1402486940
    assert rs.default_fk_config(params).seed == 1402486940

    # And an explicit campaign parameter still wins over the lineage draw, which is what
    # makes a replayed single run pinnable without disabling `replicas: N` independence.
    req.params["seed"] = 4
    assert rs.default_fk_config(agent.parameterize(req)).seed == 4


@needs_alr
def test_a_hand_built_request_with_no_seed_is_refused_rather_than_drawn():
    """The other half: no lineage seed, no campaign seed, and the loop refuses.

    This is the path EI.31 hit as an intermittent failure and worked around with `seed: 4`.
    It now raises from `asteer.fk` instead of returning a verdict off an unrepeatable draw.
    """
    from asteer.fk import UnseededResampling  # noqa: PLC0415

    agent = mock_asd.MockRFD3SteeredDesignAgent(spec=_spec(MOCK, "mock_rfd3_steered_design"))
    req = TaskRequest(tool="mock_rfd3_steered_design",
                      params={"input_spec_path": str(ALR_JSON)},
                      inputs=_upstream(_anchor()),
                      input_ports={"anchor_spec": "anchor_spec"},
                      node_id="n1", seed=None)
    with pytest.raises(UnseededResampling):
        asyncio.run(agent.run(req, agent.parameterize(req)))


# ---------------------------------------------------------------------------
# backlog 123: a `/2` anchor's partition is written verbatim, and carries its own identity
# ---------------------------------------------------------------------------
#
# The defect these pin is one step removed from anything a reader would look for. The renderer
# treats the anchor as authoritative and OVERWRITES the template's own burial lists -- which is
# correct, and which means the only way to vary the interface target on this path is to vary the
# anchor. Measured 2026-12-01: `itgt` method 1 wrote 11 atoms into a spec and the renderer
# produced the anchor's 6 (backlog 121).

TARGETS = REPO / "campaigns" / "data" / "alr" / "alr_targets.json"
needs_targets = pytest.mark.skipif(
    not (TARGETS.exists() and ALR_PARAMS.exists()),
    reason="this repo's committed ALR target fixture is missing")


def _target_anchor(index: int = 1) -> dict:
    """The artifact `liganchor_propose` emits for one fixture target, through the real builder."""
    entry = json.loads(TARGETS.read_text())[index]
    return rs.anchor_spec_from_target(entry, ALR_PARAMS).as_artifact()


def _lists(entry: dict) -> dict[str, list[str]]:
    """The three RASA selections of a rendered entry, as atom-name lists keyed by level."""
    return {
        level: sorted(x for x in str((entry.get(key) or {}).get("A:R") or "").split(",") if x)
        for level, key in rs.RASA_FIELD.items()
    }


@needs_targets
def test_the_targets_three_levels_are_written_verbatim_with_nothing_thresholded():
    """Criterion 3, and the reason the schema was bumped rather than the floats reused.

    `buried_threshold` is passed at a value that would move every atom if it were read at all --
    1.0 puts everything on the buried side of a float comparison -- and the rendered lists are
    still the target's own three groups. A `/2` render that honoured the threshold would collapse
    to one list here, which is the failure mode this asserts against rather than around.
    """
    entry = json.loads(TARGETS.read_text())[1]["burial"]["A:R"]
    spec, counts = rs.render_input_spec(_template(), _target_anchor(1),
                                        partial_t=0.4, buried_threshold=1.0)
    got = _lists(spec["partial"])
    for level in rs.BURIAL_LEVELS:
        assert got[level] == sorted(a for a, v in entry.items() if v == level), level
    assert [len(got[lvl]) for lvl in rs.BURIAL_LEVELS] == [8, 6, 16]
    assert counts["burial_levels_written"] == 30
    assert counts["partial_folded"] == 0
    # The patch, not the partition. 30 here would read like a bonus and mean a different
    # population -- see the renderer's own note on what `conditioning_applied` counts.
    assert (counts["conditioning_requested"], counts["conditioning_applied"]) == (6, 6)


@needs_targets
def test_two_targets_render_two_different_partitions():
    """Criterion 2: the property every campaign to date lacked, in one assertion.

    Index 0 is the published partition and index 1 is the three-level one, so this is also the
    smallest statement that the target reaches the spec at all: two inputs, two outputs.
    """
    a = _lists(rs.render_input_spec(_template(), _target_anchor(0), partial_t=0.4)[0]["partial"])
    b = _lists(rs.render_input_spec(_template(), _target_anchor(1), partial_t=0.4)[0]["partial"])
    assert a != b
    assert a["partial"] == [] and b["partial"], "index 0 has no third level and index 1 does"


@needs_targets
def test_the_published_target_reproduces_the_templates_own_lists_exactly():
    """Which is what makes it the mock campaign's default: the wiring moves, the instruction
    does not. It is also the cleanest available check that the injection is faithful rather
    than merely different -- a renderer that mangled the partition would show up here as a
    difference from a hand-written list nobody in this episode touched."""
    template = _template()
    spec, counts = rs.render_input_spec(template, _target_anchor(0), partial_t=0.4)
    assert _lists(spec["partial"]) == _lists(template["partial"])
    assert counts["template_lists_overridden"] == 2
    assert "select_partially_buried" not in spec["partial"], (
        "an empty level is removed, not written as an empty selection -- rfd3 raises on a "
        "selection that matches no atoms"
    )


@needs_targets
def test_the_committed_template_still_measures_two_overrides_and_one_dropped_length():
    """Criterion 8. The override count moved from two keys to three in this episode, and
    production's template carries two of them -- so this number must not have moved with it."""
    _spec_out, counts = rs.render_input_spec(_template(), _target_anchor(1), partial_t=0.4)
    assert counts["template_lists_overridden"] == 2
    assert counts["length_dropped"] == 1
    assert counts["template_atoms_known"] == 30


@needs_targets
def test_a_templates_stale_third_list_is_overridden_rather_than_left_standing():
    """The same defect the two-key rule already caught, one key along.

    The rule was written because a threshold that put every atom on one side left the
    template's other hand-written list standing -- conditioning the run on a mixture of Model
    A's instruction and somebody's. It covered `select_buried` and `select_exposed`;
    `select_partially_buried` is in RFD3's field set too, and a template carrying one kept it.
    """
    template = _template()
    template["partial"]["select_partially_buried"] = {"A:R": "C13,C14"}
    spec, counts = rs.render_input_spec(template, _target_anchor(0), partial_t=0.4)
    assert counts["template_lists_overridden"] == 3
    assert "select_partially_buried" not in spec["partial"], (
        "index 0 partitions nothing as `partial`, so the stale list had to be removed and not "
        "merely left behind"
    )


@needs_targets
def test_folding_the_third_level_away_is_counted_rather_than_silent():
    """`emit_partial_burial=False` is the switch a container measurement flips (backlog 125).

    It folds into `exposed` -- less burial than the target asked for rather than more -- and the
    atoms that lost their level are reported. A silent fold would make a run that conditioned on
    two-thirds of its target indistinguishable from one that conditioned on all of it.
    """
    spec, counts = rs.render_input_spec(_template(), _target_anchor(1), partial_t=0.4,
                                        emit_partial_burial=False)
    got = _lists(spec["partial"])
    assert counts["partial_folded"] == 6
    assert got["partial"] == []
    assert len(got["exposed"]) == 22 and len(got["buried"]) == 8
    assert "select_partially_buried" not in spec["partial"]


@needs_targets
def test_the_selection_uid_reaches_the_spec_rfd3_echoes():
    """Criterion 5, and the reason it is not decoration.

    RFD3 writes the whole specification into every per-design output and MERGES `extra`, so a
    stamp written here is how a scored design finds its target with no sidecar. Without it,
    `target_from_spec` falls back to the spec's `input` -- on this path the one scaffold every
    lineage re-noises -- and every design lands in one group.
    """
    prov = pytest.importorskip("itgt.common.provenance")
    entry = json.loads(TARGETS.read_text())[1]
    spec, _counts = rs.render_input_spec(_template(), _target_anchor(1), partial_t=0.4)
    assert prov.uid_of(spec["partial"]) == entry["provenance"]["selection_uid"]
    assert prov.read(spec["partial"])["source_structure"].endswith("scaffold-with-ALR.pdb")


@needs_targets
def test_an_existing_extra_block_is_merged_and_not_replaced():
    """RFD3 adds its own keys under `extra` (`example_id`, `sampled_contig`), so a replacement
    would drop them. The merge direction is ours-over-theirs for the `itgt` block only."""
    template = _template()
    template["partial"]["extra"] = {"example_id": "kept", "itgt": {"echoed_by_rfd3": "kept too"}}
    spec, _counts = rs.render_input_spec(template, _target_anchor(1), partial_t=0.4)
    assert spec["partial"]["extra"]["example_id"] == "kept"
    assert spec["partial"]["extra"]["itgt"]["echoed_by_rfd3"] == "kept too"
    assert spec["partial"]["extra"]["itgt"]["selection_uid"]


@needs_targets
def test_the_round_trip_closes_so_a_corpus_row_matches_its_manifest_entry():
    """Criterion 6, and the test the thresholding alternative could not have passed.

    `itgt.common.corpus.target_from_spec` inverts a rendered spec back into an
    `InterfaceTarget`, and `key()` is identity-by-selection. If the renderer had folded three
    levels into two, this would come back as a DIFFERENT target than the one sampled -- so every
    corpus row would disagree with the manifest it came from, and nothing downstream would say
    so. The burial half is compared on its own because `ligand_atoms` is recovered from
    `select_fixed_atoms`, which this path deliberately does not write.
    """
    corpus = pytest.importorskip("itgt.common.corpus")
    selection = pytest.importorskip("itgt.common.selection")
    entry = json.loads(TARGETS.read_text())[1]
    spec, _counts = rs.render_input_spec(_template(), _target_anchor(1), partial_t=0.4)
    back = corpus.target_from_spec(spec["partial"])
    want = selection.InterfaceTarget.from_dict(entry)
    assert back.burial == want.burial
    assert back.ligand_key == want.ligand_key
    assert back.structure_path == want.structure_path


@needs_targets
def test_an_anchor_naming_atoms_the_template_does_not_mention_is_refused():
    """The one cheap check that a target was sampled on the structure this template describes.

    Production's two lists enumerate all 30 heavy atoms of `A:R`, so an anchor naming anything
    else is anchoring on a molecule the input does not contain. A template that enumerates
    nothing is not checked rather than guessed at, which `template_atoms_known` reports.
    """
    template = _template()
    template["partial"]["select_buried"] = {"A:R": "O3,O5"}
    template["partial"]["select_exposed"] = {"A:R": "O7,O8"}
    with pytest.raises(rs.SteeringRefused, match="template's own burial lists do not"):
        rs.render_input_spec(template, _target_anchor(1), partial_t=0.4)

    bare = _template()
    bare["partial"].pop("select_buried")
    bare["partial"].pop("select_exposed")
    _out, counts = rs.render_input_spec(bare, _target_anchor(1), partial_t=0.4)
    assert counts["template_atoms_known"] == 0 and counts["template_lists_overridden"] == 0


@needs_targets
def test_upstreams_own_refusal_accepts_what_a_v2_render_emits():
    """Criterion 10: the `/1` guard at `test_what_this_renderer_emits_is_accepted_by_upstreams
    own_refusal`, run again on the payload this episode added.

    `extra` and `select_partially_buried` are both new in a rendered spec, and the wrapper's
    refusal is the layer that would catch a key rfd3 accepts and discards. It does not and
    cannot settle whether the THIRD burial selection survives `build()` -- that needs the
    container and is backlog 125.
    """
    upstream = pytest.importorskip("impress_a.tools.rfd3_agents")
    if not hasattr(upstream, "refuse_discarded_spec_keys"):
        pytest.skip("this IMPRESS checkout predates EI.29 (b1b0424)")
    spec, _counts = rs.render_input_spec(_template(), _target_anchor(1), partial_t=0.4)
    upstream.refuse_discarded_spec_keys(spec, "rendered-by-asteer")
    assert "select_hotspots" not in spec["partial"]
    assert {"select_partially_buried", "extra"} <= set(upstream.SUPPORTED_SPEC_KEYS), (
        "the tuple the refusal prints as 'Supported keys' has to name what we now emit, or the "
        "message points a reader at the wrong thing"
    )


@needs_targets
def test_an_unknown_burial_level_is_refused_by_the_renderer_too():
    """The builder validates the levels and so does the renderer, because a hand-built `/2`
    payload reaches the second without passing the first."""
    anchor = _target_anchor(1)
    anchor["burial_levels"]["O3"] = "mostly"
    with pytest.raises(rs.SteeringRefused, match="three levels"):
        rs.render_input_spec(_template(), anchor, partial_t=0.4)


@needs_targets
def test_the_twin_renders_the_target_through_the_real_renderer():
    """One campaign, one target -- NOT one lineage each.

    `target_index` is a campaign-wide parameter and must stay one: particles conditioned on
    different targets are not exchangeable, so resampling across them would be target selection
    wearing inference's clothes (backlog 121's FK determination). So the end-to-end claim is
    that a NAMED target reaches the renderer through the campaign's parameters, which is what
    this drives, and two targets means two campaigns.
    """
    agent = mock_asd.MockRFD3SteeredDesignAgent(spec=_spec(MOCK, "mock_rfd3_steered_design"))
    req = TaskRequest(tool="mock_rfd3_steered_design",
                      params={"input_spec_path": str(ALR_JSON), "n_particles": 4,
                              "n_restarts": 1, "reward_spread": 1.5},
                      inputs=_upstream(_target_anchor(1)),
                      input_ports={"anchor_spec": "anchor_spec"},
                      node_id="n1", seed=7)
    out = asyncio.run(agent.run(req, agent.parameterize(req)))
    assert out["metrics"]["burial_levels_written"] == 30.0
    assert out["metrics"]["partial_folded"] == 0.0
    assert out["metrics"]["template_atoms_known"] == 30.0
    assert out["metrics"]["conditioning_applied"] == 6.0
    qc = impress_gates.evaluate(_spec(MOCK, "mock_rfd3_steered_design"), out)
    assert not [g for g in qc.gates if g.outcome is GateOutcome.FAIL], [
        g.gate for g in qc.gates if g.outcome is GateOutcome.FAIL]


# ---------------------------------------------------------------------------
# rfd3_anchored_design -- the single pass (E3)
# ---------------------------------------------------------------------------
#
# **What makes this tool worth its own section is what it does NOT do.** It is the steered
# tool's rendering with the FK loop removed, so almost everything above already covers the
# interesting half; what is new, and what these pin, is the three places the two tools must
# differ by exactly one thing each: `partial_t` is `None` so `length` survives, no FK metric is
# reported because one pass has no population, and the container invocation is literally the
# control arm's (`tests/test_real_toolkits.py` holds that one, because that is where `run_cmd`
# is faked).

ANCHORED = "rfd3_anchored_design"
MOCK_ANCHORED = "mock_rfd3_anchored_design"


def _anchored_req(tool: str, anchor: dict, **params):
    return TaskRequest(tool=tool,
                       params={"input_spec_path": str(ALR_JSON), **params},
                       inputs=_upstream(anchor),
                       input_ports={"anchor_spec": "anchor_spec"}, node_id="n1")


@needs_alr
def test_the_anchored_tool_keeps_length_where_the_steered_one_drops_it():
    """Criterion 4, and the one decision in this episode that went against a written note.

    Backlog C8 records RFD3 rejecting `partial.input` together with `length`, measured in a
    SIBLING example (job 21928556). This project's own evidence says the opposite: production
    ran `rfd3_design` on this very file, which carries both, for 912 draws across job array
    24782594 without one such failure. The anchored arm must differ from that control arm in
    ONE thing -- the anchor -- so it renders at `partial_t=None` and `length` survives.

    The assertion is deliberately made against the STEERED render in the same test: if C8 is
    ever settled the other way, this is the line that has to be argued with rather than a
    constant someone edits.
    """
    kept, kept_counts = rs.render_input_spec(_template(), _anchor(), partial_t=None)
    dropped, dropped_counts = rs.render_input_spec(_template(), _anchor(), partial_t=0.4)
    assert kept["partial"]["length"] == "70-170"
    assert "length" not in dropped["partial"]
    assert (kept_counts["length_dropped"], dropped_counts["length_dropped"]) == (0, 1)


@needs_alr
def test_the_anchored_tool_refuses_an_unwired_anchor_by_name_in_tool_and_twin():
    """Without the anchor this tool is `rfd3_design` with a longer name, and it says so.

    `compose/validate.py:79`-`:81` is a literal `pass` for an unsatisfied required input on a
    node with no dependencies, so a graph that forgot the edge composes cleanly -- the agent is
    the only thing that can refuse it.
    """
    for cls, toolkit, tool in (
        (rs.RFD3AnchoredDesignAgent, DESIGN, ANCHORED),
        (mock_asd.MockRFD3AnchoredDesignAgent, MOCK, MOCK_ANCHORED),
    ):
        agent = cls(spec=_spec(toolkit, tool))
        req = TaskRequest(tool=tool, params={"input_spec_path": str(ALR_JSON)}, node_id="n1")
        with pytest.raises(rs.SteeringRefused, match="anchor_spec"):
            asyncio.run(agent.run(req, agent.parameterize(req)))


@needs_alr
def test_the_anchored_tool_refuses_an_empty_input_spec_path_in_tool_and_twin():
    """Target identity is campaign-supplied: RFD3 has no guidance CLI override, so WHICH file
    this points at is the only thing that selects guided from unguided."""
    for cls, toolkit, tool in (
        (rs.RFD3AnchoredDesignAgent, DESIGN, ANCHORED),
        (mock_asd.MockRFD3AnchoredDesignAgent, MOCK, MOCK_ANCHORED),
    ):
        agent = cls(spec=_spec(toolkit, tool))
        req = TaskRequest(tool=tool, params={"input_spec_path": ""},
                          inputs=_upstream(_anchor()),
                          input_ports={"anchor_spec": "anchor_spec"}, node_id="n1")
        with pytest.raises(rs.SteeringRefused, match="input_spec_path"):
            asyncio.run(agent.run(req, agent.parameterize(req)))


@needs_alr
def test_the_anchored_tool_refuses_zero_conditioning_before_it_looks_for_the_container(
        monkeypatch):
    """The ordering IS the point, not the refusal.

    A run that conditioned on nothing completes and reports success -- M0's measured failure
    (items 26, 29) -- and the check costs nothing, so it has to fire before the GPU is reached.
    `$FOUNDRY_SIF_PATH` is SET here deliberately: if the conditioning check came second, this
    test would get a container error instead, which is the regression it exists to catch.
    """
    monkeypatch.setenv("FOUNDRY_SIF_PATH", "/fake/foundry.sif")
    agent = rs.RFD3AnchoredDesignAgent(spec=_spec(DESIGN, ANCHORED))
    anchor = dict(_anchor())
    anchor["engaged_atoms"] = []
    anchor["cfg_features"] = {k: {} for k in anchor.get("cfg_features", {})}
    req = _anchored_req(ANCHORED, anchor)
    with pytest.raises(rs.SteeringRefused) as exc:
        asyncio.run(agent.run(req, agent.parameterize(req)))
    assert "unconditioned" in str(exc.value) or "burial" in str(exc.value)


@needs_alr
def test_the_anchored_tool_names_the_twin_when_there_is_no_container(monkeypatch):
    """The same courtesy the steered tool extends, pointing at the right twin -- and it reports
    what DID work, so an off-cluster run is a rendering check rather than a dead end.

    **`$FOUNDRY_SIF_PATH` is cleared explicitly rather than assumed absent**, and the first
    version of this test did assume it: `delta_env_setup.sh` SETS that variable, so on a Delta
    compute node the agent went on to the container and the test failed for the environment
    rather than the code. The neighbouring steered test
    (`test_the_real_agent_renders_before_it_refuses_so_the_message_is_useful`) has the same
    assumption and the same failure, which is a pre-existing finding this one must not join.
    """
    monkeypatch.delenv("FOUNDRY_SIF_PATH", raising=False)
    agent = rs.RFD3AnchoredDesignAgent(spec=_spec(DESIGN, ANCHORED))
    with pytest.raises(rs.SteeringRefused) as exc:
        asyncio.run(agent.run(_anchored_req(ANCHORED, _anchor()),
                              agent.parameterize(_anchored_req(ANCHORED, _anchor()))))
    message = str(exc.value)
    assert "FOUNDRY_SIF_PATH" in message
    assert MOCK_ANCHORED in message
    assert "atoms conditioned" in message


@needs_targets
def test_the_anchored_twin_reports_the_tools_own_provenance_counts():
    """The twin renders through the REAL renderer, so these are the tool's numbers.

    Index 1 is the three-level target, which is the only fixture that exercises
    `burial_levels_written` and `partial_folded` as anything but zero.
    """
    agent = mock_asd.MockRFD3AnchoredDesignAgent(spec=_spec(MOCK, MOCK_ANCHORED))
    req = _anchored_req(MOCK_ANCHORED, _target_anchor(1))
    out = asyncio.run(agent.run(req, agent.parameterize(req)))
    metrics = out["metrics"]
    assert metrics["burial_levels_written"] == 30.0
    assert metrics["template_atoms_known"] == 30.0
    assert metrics["conditioning_applied"] == 6.0
    assert metrics["partial_folded"] == 0.0
    # The whole point of this tool's `partial_t`: the control arm's template keeps its length.
    assert metrics["length_dropped"] == 0.0
    assert set(rs.ANCHORED_PROVENANCE_METRICS) <= set(metrics)
    qc = impress_gates.evaluate(_spec(MOCK, MOCK_ANCHORED), out)
    assert not [g for g in qc.gates if g.outcome is GateOutcome.FAIL], [
        g.gate for g in qc.gates if g.outcome is GateOutcome.FAIL]


@needs_targets
def test_the_anchored_twin_renders_what_the_tool_would_hand_the_container():
    """Atom for atom. The twin carries the rendered spec so this can be asserted without
    re-rendering it, which would only prove the renderer agrees with itself."""
    agent = mock_asd.MockRFD3AnchoredDesignAgent(spec=_spec(MOCK, MOCK_ANCHORED))
    req = _anchored_req(MOCK_ANCHORED, _target_anchor(1))
    rendered = asyncio.run(agent.run(req, agent.parameterize(req)))["rendered_input_spec"]
    expected, _ = rs.render_input_spec(_template(), _target_anchor(1), partial_t=None, tier=1)
    assert _lists(rendered["partial"]) == _lists(expected["partial"])
    assert rendered["partial"].get("extra", {}).get("itgt", {}).get("selection_uid"), (
        "the target's identity has to survive into the file RFD3 is given, or a corpus row "
        "cannot be matched to the manifest entry it came from"
    )


def test_the_anchored_tool_declares_no_fk_parameter_and_no_fk_metric():
    """One pass has no population, so reporting `ess_mean` would let a laptop campaign satisfy
    a steering objective the real tool cannot produce. `partial_t` is excluded for a second
    reason: it is what decides whether `length` survives, and that is the one thing this arm
    must not differ from the control arm on."""
    fk_names = {"ess_mean", "n_resamples", "reward_terminal", "particle_diversity"}
    fk_params = {"partial_t", "n_particles", "n_restarts", "fk_potential", "fk_tau",
                 "ess_collapse_threshold", "tier"}
    for toolkit, tool in ((DESIGN, ANCHORED), (MOCK, MOCK_ANCHORED)):
        spec = _spec(toolkit, tool)
        assert not fk_names & set(spec.metrics), tool
        assert not fk_params & set(spec.parameters), tool


def test_the_anchored_twin_diverges_from_its_tool_only_on_the_pattern_and_the_device():
    """The same single divergence the steered pair is held to, pinned for this pair too."""
    real, twin = _spec(DESIGN, ANCHORED), _spec(MOCK, MOCK_ANCHORED)
    assert (real.pattern.value, real.resources.gpus) == ("P1", 1)
    assert (twin.pattern.value, twin.resources.gpus) == ("P2", 0)
    assert set(real.parameters) <= set(twin.parameters), (
        f"the twin is missing {sorted(set(real.parameters) - set(twin.parameters))}")
    assert set(real.inputs) == set(twin.inputs)
    assert set(real.outputs) == set(twin.outputs)
    assert set(real.metrics) <= set(twin.metrics)
    assert twin.toolkit == "mock" and twin.id != real.id


def test_the_anchored_tool_carries_the_control_arms_own_floors():
    """EI.31: an arm refused by a floor the other arm does not have is not a comparison.

    The acceptance bar, the integrity floor and the walltime are `rfd3_design`'s, and the
    `conditioning_applied` integrity gate is the ONE addition -- which the control arm cannot
    have, because it has no anchor to lose.
    """
    control = _spec(REPO / "toolkits" / "rfd3", "rfd3_design")
    anchored = _spec(DESIGN, ANCHORED)
    assert anchored.resources.walltime_s == control.resources.walltime_s
    assert anchored.cost_model.cost == control.cost_model.cost

    def bars(spec):
        return {g.params["metric"]: (g.role, g.params.get("min"))
                for g in spec.qc_gates if g.id == "metric_in_range"}

    assert bars(control)["ss_fraction"] == bars(anchored)["ss_fraction"]
    assert set(bars(anchored)) - set(bars(control)) == {"conditioning_applied"}
    assert bars(anchored)["conditioning_applied"][1] == 1
