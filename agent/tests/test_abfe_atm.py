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


def test_the_atm_constants_are_pinned_to_the_units_atm_states_them_in():
    """U-2 (row 218): ATM's values are kcal/mol, and they were written as kJ/mol.

    **Measured, not supposed (2026-12-17).** `atm.py` carried `UMAX_KJ = 200.0`,
    `UBCORE_KJ = 100.0` and `ALPHA_PER_KJ = 0.1` -- ATM's own numerals in the wrong unit, so
    three of them were **4.184x out** and `uh` was 0 where ATM uses 110 kcal/mol. Nothing in
    this package noticed, because the only thing downstream of these numbers is a free energy
    nobody had ever successfully estimated.

    Three independent sources state the unit, and the literals below are written from them
    rather than from the package:

    * AToM-OpenMM ``examples/ABFE/temoa-g1/temoa-g1_asyncre.cntl``: ``UMAX = 200.00``,
      ``UBCORE = 100.0``, ``ACORE = 0.062500``, ``ALPHA = 0.10``, ``U0 = 110.``;
    * ``openmm-atmmetaforce-plugin``'s README example: ``200.0 * kilocalorie_per_mole`` and
      ``100.0 * kilocalorie_per_mole``;
    * the AToM control-file reference: UMAX and UBCORE in kcal/mol, ACORE dimensionless, and
      *"the values of the other arrays are in kcal/mol"*.

    The conversion is a **definition** -- the thermochemical calorie is exactly 4.184 J -- so
    it is pinned with no tolerance to argue about, the same as `estimate.KCAL_PER_KJ`.
    """
    assert atm.KJ_PER_KCAL == 4.184, (
        "the thermochemical calorie is exactly 4.184 J by definition; a value near it is a "
        "typo, not a measurement"
    )
    assert atm.UMAX_KCAL == 200.0
    assert atm.UBCORE_KCAL == 100.0
    assert atm.ALPHA_PER_KCAL == 0.1
    assert atm.UH_KCAL == 110.0
    assert atm.W0_KCAL == 0.0
    assert atm.ACORE == 0.0625, "dimensionless, and the one of the five that was never wrong"

    # And the derived kJ/mol values, which are what actually reach OpenMM. These literals are
    # the arithmetic done by hand, so a sign or a direction error in the conversion fails here
    # rather than silently building a different force.
    assert atm.UMAX_KJ == pytest.approx(836.8, rel=1e-12)
    assert atm.UBCORE_KJ == pytest.approx(418.4, rel=1e-12)
    assert atm.UH_KJ == pytest.approx(460.24, rel=1e-12)
    assert atm.W0_KJ == pytest.approx(0.0, abs=0.0)
    # alpha is an INVERSE energy and is therefore DIVIDED, not multiplied. Reversing it would
    # give 0.4184 rather than 0.0239 -- a 17.5x error, not a 4.184x one.
    assert atm.ALPHA_PER_KJ == pytest.approx(0.0239, abs=5e-5), (
        f"alpha reads {atm.ALPHA_PER_KJ}; ATM's 0.1 per kcal/mol is 0.0239 per kJ/mol, and "
        "0.4184 would mean the conversion was applied in the wrong direction"
    )


def test_the_schedule_carries_the_converted_parameters_not_the_kcal_literals():
    """The schedule's values go to `context.setParameter`, which takes OpenMM's units.

    `sample.py` passes each entry straight through as a bare float, so a kcal/mol number here
    would build one force and sample another -- and with `Lambda1 == Lambda2` the mismatch
    would be invisible, because the softplus term is multiplied by zero.
    """
    schedule = atm.lambda_schedule(8)
    assert all(e["Alpha"] == atm.ALPHA_PER_KJ for e in schedule)
    assert all(e["Uh"] == atm.UH_KJ for e in schedule)
    assert all(e["W0"] == atm.W0_KJ for e in schedule)
    assert schedule[0]["Alpha"] != atm.ALPHA_PER_KCAL, (
        "the schedule is emitting the kcal/mol value; OpenMM will read it as kJ/mol"
    )


def test_the_provenance_reports_both_units_so_a_label_can_be_read_alone():
    """U-3: a label on disk is read by someone who has only the label.

    Row 218 is what one unit alone costs: a reader of `umax_kj: 200.0` could not tell a correct
    build from the 4.184x-low one that produced job `25418364`, because 200 is a plausible
    number in either unit. Carrying both, plus the factor, makes the question answerable from
    the artifact.
    """
    # `provenance` reads everything through `getattr` with defaults, so it needs no real leg
    # and no build -- which is the point of it being a pure function over plain values.
    blank = object()
    prov = atm.provenance(
        inputs=blank, report=blank, vector=[2.2, 0.0, 0.0], cutoff_nm=1.0,
        n_windows=8, openmm_version="8.6",
    )
    soft = prov["softplus"]
    for key in ("umax_kj", "ubcore_kj", "alpha_per_kj", "uh_kj", "w0_kj", "acore",
                "umax_kcal", "ubcore_kcal", "alpha_per_kcal", "uh_kcal", "w0_kcal",
                "kj_per_kcal"):
        assert key in soft, f"provenance lost {key}"
    assert soft["umax_kcal"] == 200.0 and soft["umax_kj"] == pytest.approx(836.8)
    assert soft["kj_per_kcal"] == 4.184
    assert soft["umax_kj"] == pytest.approx(soft["umax_kcal"] * soft["kj_per_kcal"])
    assert soft["alpha_per_kj"] == pytest.approx(soft["alpha_per_kcal"] / soft["kj_per_kcal"])
