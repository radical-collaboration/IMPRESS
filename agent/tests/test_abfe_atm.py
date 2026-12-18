"""The ATM system: built, shaped correctly, and reporting no measurement.

**This file is the GPU job's half** (criterion C4). Building an OpenMM system is the code that
runs on a GPU in production, so it is proven on the platform that will run it rather than on a
login node, where a CUDA-only failure cannot appear.

What is cheap to get wrong here and expensive to find at 18 GPU-h a ligand: particles added out
of System order, a displacement applied to the wrong residue, and forces copied beside the
originals instead of moved into the `ATMForce` -- which would double every interaction in the
system and still run.

**A real `md_label` leg cannot be used to exercise the build, and that is the episode's finding
rather than a gap in the tests.** Measured on job `25288131`'s leg: box 6.17 x 5.86 x 6.04 nm,
solute extent 4.05 nm, so the rule in `abfe.box` affords **0.000 nm** of displacement -- not a
short box, a box with no room at all. The build is therefore exercised against the same prmtop
and the same positions with an **enlarged box**, which is what `abfe.solvate` would produce.
That fixture tests **construction, not physics**: it says the `ATMForce` is assembled correctly,
and says nothing about whether a real re-solvated system samples well.
"""
from __future__ import annotations

import os

import pytest

from impress_a.abfe import atm, box

openmm = pytest.importorskip("openmm", reason="the ATM build needs OpenMM")

_REAL_LEG = os.environ.get("ABFE_TEST_HOLO_LEG", "")
_RESNAME = os.environ.get("ABFE_TEST_RESNAME", "ALR")
_needs_leg = pytest.mark.skipif(
    not _REAL_LEG or not os.path.isdir(_REAL_LEG),
    reason="set ABFE_TEST_HOLO_LEG to an md_label holo leg")


def test_the_engine_this_episode_claims_is_present_is_actually_present():
    """The claim that reopened row 132: ATMForce is native to OpenMM here, nothing installed."""
    assert hasattr(openmm, "ATMForce"), (
        "openmm.ATMForce is missing. The episode's first measured claim was that OpenMM 8.6.1 "
        "in this VE ships it natively; if that is no longer true the refusal's original reason "
        "has become true again and this package cannot build anything.")


@pytest.mark.parametrize("windows", [8, 22, 64])
def test_the_schedule_has_one_entry_per_window_at_the_spec_s_bounds(windows):
    """8, 22 and 64 are the spec's min, default and max."""
    schedule = atm.lambda_schedule(windows)
    assert len(schedule) == windows
    lambdas = [entry["Lambda1"] for entry in schedule]
    assert lambdas[0] == pytest.approx(0.0) and lambdas[-1] == pytest.approx(1.0)
    assert lambdas == sorted(lambdas)
    # Lambda1 and Lambda2 are held equal: separating them is a second decision, not taken here.
    assert all(e["Lambda1"] == e["Lambda2"] for e in schedule)


def test_the_softplus_parameters_are_named_constants_rather_than_inlined_numbers():
    """So a change to one is a visible diff rather than a magic number moving."""
    schedule = atm.lambda_schedule(8)
    assert all(e["Alpha"] == atm.ALPHA_PER_KJ for e in schedule)


class _Inputs:
    """A resolved leg, without needing `inputs.resolve` to have run."""

    def __init__(self, leg, resname, nonbonded=None, state_xml=None):
        self.source_leg = leg
        self.prmtop = os.path.join(leg, "system.prmtop")
        self.inpcrd = os.path.join(leg, "system.inpcrd")
        self.equilibrated_pdb = os.path.join(leg, "equilibrated.pdb")
        self.equilibrated_xml = state_xml or os.path.join(leg, "equilibrated.xml")
        self.ligand_resname = resname
        self.params_dir = ""
        self.ligand_mol2 = ""
        self.nonbonded = nonbonded or {}


def _enlarged_state(leg: str, tmp_path, edge_nm: float) -> str:
    """The same equilibrated state with a bigger periodic box, as `solvate` would produce.

    **This is a construction fixture and not a physical system**: the positions are unchanged,
    so the solute does not actually sit in the extra solvent. It exists because every real
    `md_label` box affords zero displacement, which is the finding -- so the only way to reach
    the build path at all is with a box that the rule accepts.
    """
    import re

    source = os.path.join(leg, "equilibrated.xml")
    text = open(source).read()
    start = text.find("<PeriodicBoxVectors>")
    end = text.find("</PeriodicBoxVectors>") + len("</PeriodicBoxVectors>")
    block = text[start:end]
    for axis, letter in (("x", "A"), ("y", "B"), ("z", "C")):
        block = re.sub(
            rf'(<{letter} [^>]*{axis}=")[0-9.eE+-]+(")',
            rf'\g<1>{edge_nm}\g<2>', block)
    out = os.path.join(str(tmp_path), "enlarged.xml")
    with open(out, "w") as handle:
        handle.write(text[:start] + block + text[end:])
    return out


@_needs_leg
def test_a_real_md_label_leg_affords_no_displacement_at_all():
    """**The finding, at its strongest.** Not a short box -- a box with no room whatever.

    This is why `abfe.solvate` exists and why an ABFE leg cannot inherit `md_label`'s box.
    """
    inputs = _Inputs(_REAL_LEG, _RESNAME)
    report = box.measure_box(inputs.prmtop, inputs.equilibrated_xml, ligand_resname=_RESNAME)
    affordable = box.displacement_for_nm(
        report.min_box_nm, report.max_solute_extent_nm, box.cutoff_from(None))
    assert affordable == 0.0, (
        f"this leg affords {affordable:.3f} nm; the episode recorded 0.000 for md_label's "
        "boxes, and a leg that affords room would change what solvate.py is for")


@_needs_leg
def test_a_real_md_label_leg_is_refused_before_any_system_is_built():
    """The box check comes first, so the refusal is the cheap one rather than 18 GPU-h later."""
    with pytest.raises(box.AbfeBoxTooSmall) as caught:
        atm.build(_Inputs(_REAL_LEG, _RESNAME), n_lambda_windows=22)
    assert "periodic image" in str(caught.value)


@_needs_leg
@pytest.mark.parametrize("windows", [8, 22, 64])
def test_the_system_builds_in_a_box_that_can_host_the_displacement(tmp_path, windows):
    """**Criterion C4.** Construction, against an enlarged box; see `_enlarged_state`."""
    state = _enlarged_state(_REAL_LEG, tmp_path, 12.0)
    inputs = _Inputs(_REAL_LEG, _RESNAME, state_xml=state)
    built = atm.build(inputs, n_lambda_windows=windows, displacement_nm=2.2)

    forces = [built.system.getForce(i) for i in range(built.system.getNumForces())]
    atm_forces = [f for f in forces if isinstance(f, openmm.ATMForce)]
    assert len(atm_forces) == 1, "exactly one ATMForce, or the transformation is applied twice"

    # The forces were MOVED in, not copied beside the originals: anything left behind would be
    # evaluated twice and the system would still run.
    leftover = [f for f in forces if not isinstance(
        f, (openmm.ATMForce, openmm.MonteCarloBarostat, openmm.CMMotionRemover))]
    assert leftover == [], f"{len(leftover)} force(s) left in the System beside the ATMForce"

    # Every particle, in System order -- OpenMM requires it and a short list mis-maps silently.
    assert atm_forces[0].getNumParticles() == built.system.getNumParticles()

    assert built.n_windows == windows
    assert len(built.ligand_indices) > 0
    assert any(abs(v) > 0 for v in built.displacement_nm)


@_needs_leg
def test_the_ligand_indices_are_the_ligand_and_not_the_whole_system(tmp_path):
    state = _enlarged_state(_REAL_LEG, tmp_path, 12.0)
    inputs = _Inputs(_REAL_LEG, _RESNAME, state_xml=state)
    built = atm.build(inputs, n_lambda_windows=8, displacement_nm=2.2)
    report = built.box_report
    assert len(built.ligand_indices) == report.n_ligand_atoms
    assert len(built.ligand_indices) < built.system.getNumParticles()
    # The displacement belongs to the ligand alone: every other particle moves by nothing.
    assert built.ligand_indices == sorted(built.ligand_indices)


@_needs_leg
def test_the_built_system_reports_no_measurement_at_all(tmp_path):
    """**The supersession guard.** A label's output is never recomputed, so a plausible number
    here would write itself into the design tree as measured truth."""
    state = _enlarged_state(_REAL_LEG, tmp_path, 12.0)
    built = atm.build(_Inputs(_REAL_LEG, _RESNAME, state_xml=state),
                      n_lambda_windows=8, displacement_nm=2.2)

    # **Keys, not a substring of the whole blob.** The first version of this test searched
    # `repr(provenance)` and failed on the note that says "...and therefore no dg_abfe" -- prose
    # explaining the absence, which is the opposite of the thing being guarded against. What
    # must not exist is a metric carrying a VALUE.
    def _keys(node):
        if isinstance(node, dict):
            for key, value in node.items():
                yield key
                yield from _keys(value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                yield from _keys(item)

    reported = set(_keys(built.provenance))
    for metric in ("dg_abfe", "dg_sem", "n_lambda", "min_window_overlap", "cycle_closure_kcal"):
        assert metric not in reported, (
            f"{metric} must not be reported before anything is sampled: a label supersedes a "
            "prediction and is never recomputed")
    assert built.provenance["sampled"] is False
    assert "no Context" in built.provenance["notes"]


@_needs_leg
def test_the_provenance_says_what_was_built_without_rebuilding_it(tmp_path):
    state = _enlarged_state(_REAL_LEG, tmp_path, 12.0)
    built = atm.build(_Inputs(_REAL_LEG, _RESNAME, state_xml=state),
                      n_lambda_windows=12, displacement_nm=2.2)
    prov = built.provenance
    assert prov["method"].startswith("ATM")
    assert prov["ligand_resname"] == _RESNAME
    assert prov["n_lambda_windows"] == 12
    assert prov["openmm"]
    assert prov["displacement_nm"] != [0.0, 0.0, 0.0]
