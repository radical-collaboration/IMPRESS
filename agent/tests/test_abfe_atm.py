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

import copy
import os

import pytest

from impress_a.abfe import atm, box

openmm = pytest.importorskip("openmm", reason="the ATM build needs OpenMM")
unit = pytest.importorskip("openmm.unit", reason="the ATM build needs OpenMM")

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
    """8, 22 and 64 are the spec's min, default and max.

    **REWRITTEN BY ROW 219, AND THE OLD ASSERTIONS WERE RIGHT WHEN WRITTEN.** This test used to
    assert `Lambda1 == Lambda2` on every window, with the comment *"separating them is a second
    decision, not taken here"*. That decision is now taken: ATM's arrangement is two legs whose
    middle states hold the two apart, and holding them equal multiplies the softplus term by
    zero. It also asserted `Lambda1` rising monotonically from 0 to 1, which described a single
    linear leg; the two-leg ladder never exceeds one half and comes back down.

    What survives is what the old test was really protecting -- one entry per window, and the
    ends pinned -- so that is what is asserted, against the new ends.
    """
    schedule = atm.lambda_schedule(windows)
    assert len(schedule) == windows
    # Both ends are now Lambda1 = Lambda2 = 0: the bound state, and via Direction = -1 the
    # unbound one. Neither end carries any softcore at all.
    for end in (schedule[0], schedule[-1]):
        assert end["Lambda1"] == pytest.approx(0.0)
        assert end["Lambda2"] == pytest.approx(0.0)
    # Nothing in either leg exceeds one half; the intermediate is the maximum.
    assert max(e["Lambda1"] for e in schedule) == pytest.approx(0.5)
    assert max(e["Lambda2"] for e in schedule) == pytest.approx(0.5)
    assert {e["Direction"] for e in schedule} == {1.0, -1.0}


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
    # `CustomCentroidBondForce` and `CustomExternalForce` are E4's site and positional
    # restraints, and they belong in the System rather than inside the ATMForce ON PURPOSE:
    # inside, they would see the DISPLACED coordinates and pull the ligand toward the pocket
    # it has just been moved out of. See `abfe/restraints.py`.
    #
    # **This line is here because job `25435318` found it, and the CPU suite could not.** The
    # test only runs with `ABFE_TEST_HOLO_LEG` set, so E4 added two forces to the System and
    # its own read-out never executed the assertion that forbids them -- three failures that
    # first appeared on a GPU node, in a test that had been passing for weeks.
    leftover = [f for f in forces if not isinstance(
        f, (openmm.ATMForce, openmm.MonteCarloBarostat, openmm.CMMotionRemover,
            openmm.CustomCentroidBondForce, openmm.CustomExternalForce))]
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


#: AToM-OpenMM's own ABFE schedule, transcribed from
#: ``examples/ABFE/temoa-g1/temoa-g1_asyncre.cntl`` -- (Direction, Lambda1, Lambda2) for each of
#: its 22 states, in order. **This is an EXTERNAL table and is the point of the test below.**
#: `lambda_schedule` generalises a rule across the spec's 8-64 bound; checking that rule against
#: itself would prove nothing, so it is checked against the numbers ATM publishes.
_ATOM_TEMOA_G1 = [
    (+1, 0.00, 0.00), (+1, 0.00, 0.10), (+1, 0.00, 0.20), (+1, 0.00, 0.30),
    (+1, 0.00, 0.40), (+1, 0.00, 0.50), (+1, 0.10, 0.50), (+1, 0.20, 0.50),
    (+1, 0.30, 0.50), (+1, 0.40, 0.50), (+1, 0.50, 0.50),
    (-1, 0.50, 0.50), (-1, 0.40, 0.50), (-1, 0.30, 0.50), (-1, 0.20, 0.50),
    (-1, 0.10, 0.50), (-1, 0.00, 0.50), (-1, 0.00, 0.40), (-1, 0.00, 0.30),
    (-1, 0.00, 0.20), (-1, 0.00, 0.10), (-1, 0.00, 0.00),
]


def test_the_schedule_reproduces_atoms_own_twenty_two_state_table():
    """S-1 (row 219): the two-leg arrangement, checked against ATM rather than against itself.

    `lambda_schedule` does not hard-code this table -- it generalises a rule, so that the
    spec's 8-64 window bound means something -- and a rule checked against its own output is
    not checked at all. At 22 windows the rule must land on ATM's published numbers.
    """
    schedule = atm.lambda_schedule(22)
    assert len(schedule) == len(_ATOM_TEMOA_G1) == 22
    got = [(int(e["Direction"]), round(e["Lambda1"], 10), round(e["Lambda2"], 10))
           for e in schedule]
    want = [(d, round(a, 10), round(b, 10)) for d, a, b in _ATOM_TEMOA_G1]
    assert got == want, (
        "the generated schedule and AToM's temoa-g1 table disagree; first difference at state "
        f"{next(i for i, (g, w) in enumerate(zip(got, want)) if g != w)}"
    )


@pytest.mark.parametrize("n", [8, 10, 12, 22, 32, 64])
def test_both_legs_are_equal_and_mirror_each_other(n):
    """S-2: the structure the arrangement depends on, at every width the spec allows."""
    schedule = atm.lambda_schedule(n)
    assert len(schedule) == n
    half = n // 2
    leg1, leg2 = schedule[:half], schedule[half:]
    assert len(leg1) == len(leg2) == half, "the two legs must carry the same number of states"
    assert all(e["Direction"] == 1.0 for e in leg1)
    assert all(e["Direction"] == -1.0 for e in leg2)

    # Leg 2 is leg 1 reversed. If this ever fails the ladder is no longer a cycle and
    # `cycle_closure_kcal` is measuring two different things.
    for a, b in zip(leg1, reversed(leg2)):
        assert a["Lambda1"] == pytest.approx(b["Lambda1"])
        assert a["Lambda2"] == pytest.approx(b["Lambda2"])

    # The ends are the real Hamiltonians: Lambda1 = Lambda2 = 0 zeroes both the softplus term
    # and `Lambda2 * usc`, leaving u0 at one end and -- via Direction = -1 -- u1 at the other.
    for end in (schedule[0], schedule[-1]):
        assert end["Lambda1"] == 0.0 and end["Lambda2"] == 0.0
    # And the junction: both intermediate states sit at one half.
    for mid in (schedule[half - 1], schedule[half]):
        assert mid["Lambda1"] == pytest.approx(0.5)
        assert mid["Lambda2"] == pytest.approx(0.5)


def test_an_odd_window_count_refuses_rather_than_rounding():
    """S-6: two legs cannot be equal at an odd count, and rounding would be a silent rename.

    Determination 2 of this project is that a silent rename is a defect and a declared
    transcode is not. Quietly sampling 21 windows when 22 were asked for, or the reverse, is
    the same shape: the artifact would say one thing and the run would have done another.
    """
    with pytest.raises(atm.AtmBuildFailed) as excinfo:
        atm.lambda_schedule(21)
    message = str(excinfo.value)
    assert "EVEN" in message
    assert "20" in message and "22" in message, "the refusal should name the counts that work"
    # And the lower bound still refuses, now at two states per leg rather than two in total.
    with pytest.raises(atm.AtmBuildFailed):
        atm.lambda_schedule(3)


def test_the_two_ends_of_the_ladder_are_the_exact_bound_and_unbound_hamiltonians():
    """S-3: what the single linear leg could not express, on a system small enough to assert.

    **The old schedule's far end was never the unbound state.** At `Lambda1 = Lambda2 = 1` and
    `Direction = +1` the potential is `u0 + usc(u1 - u0)`, and `usc` saturates at `Umax` -- so
    the terminal Hamiltonian was a CAPPED STAND-IN that differed from the true `u1` by whatever
    the cap discarded. On job `25418364`'s own frame that difference is 1.75e10 kJ/mol.

    Two particles are enough to show it, and are the system OpenMM's own `ATMForce`
    documentation uses. The displaced particle's interaction is the whole perturbation, so
    `u0` and `u1` are known independently of the force being tested.

    Note for anyone extending this: **`getPerturbationEnergy` returns `(u1, u0, energy)`**, in
    that order. Reading it as `(u0, u1, ...)` silently swaps the bound and unbound states and
    makes every number here look wrong in a way that is hard to attribute.
    """
    system = openmm.System()
    system.addParticle(1.0)
    system.addParticle(1.0)
    bond = openmm.CustomBondForce("100.0*r^2")
    bond.addBond(0, 1, [])
    system.addForce(bond)

    force = openmm.ATMForce(
        0.0, 0.0, atm.ALPHA_PER_KJ / unit.kilojoule_per_mole,
        atm.UH_KJ * unit.kilojoule_per_mole, atm.W0_KJ * unit.kilojoule_per_mole,
        atm.UMAX_KJ * unit.kilojoule_per_mole, atm.UBCORE_KJ * unit.kilojoule_per_mole,
        atm.ACORE, 1.0,
    )
    zero = openmm.Vec3(0.0, 0.0, 0.0) * unit.nanometer
    force.addParticle(zero, zero)
    force.addParticle(openmm.Vec3(2.0, 0.0, 0.0) * unit.nanometer, zero)
    force.addForce(copy.deepcopy(bond))
    system.removeForce(0)
    system.addForce(force)

    integrator = openmm.VerletIntegrator(1.0 * unit.femtosecond)
    context = openmm.Context(system, integrator, openmm.Platform.getPlatformByName("Reference"))
    context.setPositions([openmm.Vec3(0, 0, 0), openmm.Vec3(0.5, 0, 0)] * unit.nanometer)

    def energy(params):
        for name, value in params.items():
            context.setParameter(name, float(value))
        return (context.getState(getEnergy=True).getPotentialEnergy()
                .value_in_unit(unit.kilojoule_per_mole))

    u1, u0, _ = force.getPerturbationEnergy(context)
    u1 = u1.value_in_unit(unit.kilojoule_per_mole)
    u0 = u0.value_in_unit(unit.kilojoule_per_mole)
    # r = 0.5 bound, r = 2.5 displaced, under 100 r^2: 25 and 625. The 600 kJ/mol
    # perturbation is deliberately ABOVE `Ubcore` (418.4), because below it the softcore is
    # the identity and the old linear form reaches u1 exactly -- measured, and the reason this
    # test carries the assertion at the end.
    assert u0 == pytest.approx(25.0, abs=1e-6)
    assert u1 == pytest.approx(625.0, abs=1e-6)
    assert u1 - u0 > atm.UBCORE_KJ, "below Ubcore the softcore does not cap and proves nothing"

    schedule = atm.lambda_schedule(22)
    assert energy(schedule[0]) == pytest.approx(u0, rel=1e-9), "window 0 must BE the bound state"
    assert energy(schedule[-1]) == pytest.approx(u1, rel=1e-9), (
        "the last window must BE the unbound state, which is what Direction = -1 buys"
    )

    # And the single linear leg's terminal state, which is what this replaces. The softcore
    # caps a 200 kJ/mol perturbation well below itself, so it lands on neither endpoint.
    old_end = energy({"Lambda1": 1.0, "Lambda2": 1.0, "Alpha": atm.ALPHA_PER_KJ,
                      "Uh": atm.UH_KJ, "W0": atm.W0_KJ, "Direction": 1.0})
    assert old_end != pytest.approx(u1, rel=1e-6), (
        f"the old terminal state reads {old_end}, and if that equals u1 = {u1} this test has "
        "stopped demonstrating anything -- pick a perturbation that exceeds Ubcore"
    )


# ---------------------------------------------------------------------------------------
# E7 / asteer row 228: the displacement is chosen on occupancy, with geometry as fallback.
# ---------------------------------------------------------------------------------------


class _Report:
    """A measured box, with the two fields the axis rules read."""

    def __init__(self, box_nm, extent_nm, centroid_nm):
        self.box_nm = list(box_nm)
        self.solute_extent_nm = list(extent_nm)
        self.ligand_centroid_nm = list(centroid_nm)


def test_the_ranking_puts_clearance_first_and_breaks_ties_on_room():
    """S-5. Among axes with room, most clearance wins; a tie falls back to the old rule."""
    from impress_a.abfe import box as bx

    # A cube, so every axis has identical room and ONLY occupancy can separate them. One
    # water sits very close to the +x displaced point and nothing else is near anything.
    report = _Report([8.0, 8.0, 8.0], [2.0, 2.0, 2.0], [4.0, 4.0, 4.0])
    positions = [
        [4.0, 4.0, 4.0],          # 0: the ligand, one atom, at the centre
        [6.21, 4.0, 4.0],         # 1: water 0.01 nm from the +x displaced point
        [4.0, 1.5, 4.0],          # 2: water, far from every displaced point
    ]
    ranked = bx.rank_displacement_axes(
        report, positions, ligand_indices=[0], water_oxygens=[1, 2],
        displacement_nm=2.2, cutoff_nm=1.0)

    assert [c["axis"] for c in ranked][0] != "+x", "the clashed axis must not rank first"
    assert all(c["accepted"] for c in ranked), "an 8 nm cube hosts 2.2 nm on every axis"
    worst = [c for c in ranked if c["axis"] == "+x"][0]
    assert worst["min_contact_nm"] == pytest.approx(0.01, abs=1e-6)
    assert ranked == sorted(ranked, key=lambda c: -c["min_contact_nm"]), "not best-first"

    # Deterministic: the same box ranks the same way twice.
    again = bx.rank_displacement_axes(
        report, positions, ligand_indices=[0], water_oxygens=[1, 2],
        displacement_nm=2.2, cutoff_nm=1.0)
    assert [c["axis"] for c in again] == [c["axis"] for c in ranked]


def test_an_axis_without_room_is_never_chosen_however_clear_it_is():
    """S-5. Clearance cannot buy a displacement the box has no room for.

    A ligand interacting with its own periodic image is the failure `abfe.box` exists to
    refuse, and it would be a silent one -- the leg runs and the free energy is simply wrong.
    """
    from impress_a.abfe import atm, box as bx

    # z is far too short for 2.2 nm + 2 x 1.0 nm cutoff + 2.0 nm extent; x and y are not.
    report = _Report([8.0, 8.0, 4.5], [2.0, 2.0, 2.0], [4.0, 4.0, 2.25])
    positions = [
        [4.0, 4.0, 2.25],         # ligand
        [4.01, 4.0, 2.25],        # water right on top of it -- near every in-plane choice
    ]
    ranked = bx.rank_displacement_axes(
        report, positions, ligand_indices=[0], water_oxygens=[1],
        displacement_nm=2.2, cutoff_nm=1.0)

    accepted = [c["axis"] for c in ranked if c["accepted"]]
    assert "+z" not in accepted and "-z" not in accepted
    assert set(accepted) == {"+x", "-x", "+y", "-y"}
    # Rejected candidates sort last whatever their clearance.
    assert all(not c["accepted"] for c in ranked[len(accepted):])

    chosen = atm._displacement_vector(report, displacement_nm=2.2, candidates=ranked)
    assert chosen[2] == 0.0, "a z displacement was chosen on a box with no z room"


def test_without_a_ranking_the_geometry_rule_still_answers():
    """S-5. The fallback is kept: a caller with no frame in hand still gets a displacement."""
    from impress_a.abfe import atm

    report = _Report([10.951, 11.953, 10.65], [3.309, 4.289, 3.478], [5.009, 5.374, 4.972])
    # The roomiest axis is y (7.664 against 7.643 and 7.172) and the centroid is below centre.
    assert atm._displacement_vector(report, displacement_nm=2.2) == [0.0, 2.2, 0.0]
    assert atm._displacement_vector(report, displacement_nm=2.2, candidates=[]) == [0.0, 2.2, 0.0]

    # And an occupancy ranking OVERRIDES it -- this is the whole point of row 228.
    ranked = [{"axis": "-y", "vector_nm": [0.0, -2.2, 0.0], "accepted": True}]
    assert atm._displacement_vector(
        report, displacement_nm=2.2, candidates=ranked) == [0.0, -2.2, 0.0]


def test_closest_water_wraps_across_the_periodic_boundary():
    """S-5. The displaced point routinely leaves the primary cell; the wrap is not optional.

    Pinned separately from the ranking because the ranking's own fixtures happen not to need
    it -- removing the minimum-image line left every other test in this file green, which
    makes this the only thing standing between a wrong distance and a silent bad displacement.
    """
    from impress_a.abfe import box as bx

    box_nm = [8.0, 8.0, 8.0]
    # Probe at x = 9.2, i.e. OUTSIDE the cell, and a water at x = 1.25: 0.05 nm apart through
    # the boundary and 7.95 nm apart without it.
    nearest, count = bx.closest_water([[1.25, 4.0, 4.0]], [[9.2, 4.0, 4.0]], box_nm,
                                      cutoff_nm=bx.CLASH_NM)
    assert nearest == pytest.approx(0.05, abs=1e-6)
    assert count == 1


def test_a_rejected_candidate_is_refused_even_when_it_is_offered_first():
    """S-5. The guard, pinned independently of the sort that usually makes it redundant.

    `rank_displacement_axes` sorts rejected candidates last, so in practice the first entry is
    always acceptable -- which means dropping the `accepted` check changes nothing and the
    mutation does not bite. It would bite the day the ranking is reordered, reused, or
    hand-built, so the guard is tested against a list that puts a rejected axis first.
    """
    from impress_a.abfe import atm

    report = _Report([8.0, 8.0, 4.5], [2.0, 2.0, 2.0], [4.0, 4.0, 2.25])
    candidates = [
        {"axis": "+z", "vector_nm": [0.0, 0.0, 2.2], "accepted": False},
        {"axis": "-y", "vector_nm": [0.0, -2.2, 0.0], "accepted": True},
    ]
    assert atm._displacement_vector(
        report, displacement_nm=2.2, candidates=candidates) == [0.0, -2.2, 0.0]

    # Every candidate rejected: fall through to geometry rather than take an unusable one.
    none_usable = [dict(c, accepted=False) for c in candidates]
    fallback = atm._displacement_vector(report, displacement_nm=2.2, candidates=none_usable)
    assert fallback == atm._displacement_vector(report, displacement_nm=2.2)
